# -*- coding: utf-8 -*-
"""原声块定位（切点 + 段内字幕时间戳）的回归测试。

覆盖 261215 修的通用问题：
  · 旧 ne() 用 [^a-z0-9 ] 过滤，把中文整段删空 → 华语片台词键恒为空串 → 乱匹配、时间戳是编出来的
  · 繁体字幕/剧本 与 简体稿子 对不上
  · 稿子里「说话人: 台词（译文）」混进匹配键
  · 匹配不上时不得伪造原片绝对时间（必须留 0 表示未对位）

测试跑的是 studio_server 里那段真代码（按标记截取后 dedent），不复制实现。
台词全部为中性合成内容。运行：python3 test_line_match.py
"""
import json
import pathlib
import re
import sys
import textwrap
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import profile as _pf

_rr=next(_a for _a in [pathlib.Path(__file__).resolve(),*pathlib.Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())
STUDIO = _rr / "src/film_narrator/studio" / "studio_server.py"
_pipe = None


def pipeline():
    """从 studio_server /api/load_rows 抽出原声定位逻辑，包成可调用函数。"""
    global _pipe
    if _pipe:
        return _pipe
    src = STUDIO.read_text(encoding="utf-8")
    a = src.index("            rows=[]; idx=0; unmatched=0; CUR=[0]")
    b = src.index("            if not rows:")
    body = textwrap.dedent(src[a:b])
    wrapped = ("def _pipe(txt, SL, re, Path, json):\n"
               "    def ne(s): return _pf.norm(s)\n"
               "    merged=lambda: {'scenes':[]}; PR={}\n"
               "    " + body.replace("\n", "\n    ") + "\n    return rows, SUBQ, unmatched, ts_ok, ts_miss, ts_rev, ts_gap\n")
    g = {"_pf": _pf, "re": re, "Path": pathlib.Path, "json": json}
    exec(compile(wrapped, "<load_rows>", "exec"), g)
    _pipe = g["_pipe"]
    return _pipe


def locate_full(script_lines, draft_lines):
    """script_lines: [(t0, t1, 台词原文)]；draft_lines: 稿子里的行。
       → (rows, SUBQ, unmatched, ts_ok, ts_miss, ts_rev)"""
    SL = [(_pf.norm(t), a, b, t, i + 1) for i, (a, b, t) in enumerate(script_lines)]
    return pipeline()("\n".join(draft_lines), SL, re, pathlib.Path, json)


def locate(script_lines, draft_lines):
    r = locate_full(script_lines, draft_lines)
    return r[0], r[1], r[2]


class StampTest(unittest.TestCase):
    """模型照抄 t= 的路径：照抄优先，编造/漏抄退回文本匹配，倒序必须被发现。"""
    SCRIPT = [(10.0, 12.0, "今天天氣不錯"), (20.0, 22.0, "我們出發吧"), (30.0, 32.0, "到了再說")]

    def test_copied_stamp_is_authoritative(self):
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            self.SCRIPT, ["【原声】t=10-12 今天天气不错", "【原声】t=20-22 我们出发吧"])
        self.assertEqual((rows[0][2], rows[0][3]), (10.0, 22.0))
        self.assertEqual([round(c[0], 1) for c in sq[1]], [10.0, 20.0])
        self.assertEqual((ok, m2, miss, rev), (2, 0, 0, 0))

    def test_stamp_with_s_suffix_and_decimals(self):
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            [(33.9, 42.7, "唱针落下")], ["【原声】t=33.9-42.7s 唱针落下"])
        self.assertEqual((rows[0][2], rows[0][3]), (33.9, 42.7))
        self.assertEqual((ok, m2), (1, 0))

    def test_stamp_inside_quotes_form(self):
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            [(44.0, 46.0, "你有一點變了")], ['【原声】t=44-46 <欧神父: "你有一点变了">'])
        self.assertEqual((rows[0][2], rows[0][3]), (44.0, 46.0))
        self.assertEqual(ok, 1)

    def test_fabricated_stamp_falls_back_to_text(self):
        """剧本里不存在的秒点＝幻觉，不得采信；退回文本匹配，且计入 ts_miss。"""
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            self.SCRIPT, ["【原声】t=999.9-1001.5 今天天气不错"])
        self.assertEqual(ok, 0, "编造秒点不能被当作权威")
        self.assertEqual(m2, 1)
        self.assertEqual((rows[0][2], rows[0][3]), (10.0, 12.0), "应退回文本匹配拿到真秒点")

    def test_missing_stamp_falls_back(self):
        rows, sq, miss, ok, m2, rev, _gap = locate_full(self.SCRIPT, ["【原声】我们出发吧"])
        self.assertEqual((ok, m2), (0, 1))
        self.assertEqual((rows[0][2], rows[0][3]), (20.0, 22.0))

    def test_reversed_stamps_flagged(self):
        """两句秒点抄反了（同场景相邻句最容易犯）→ 必须报倒序，而不是静默生成倒挂块。"""
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            self.SCRIPT, ["【原声】t=20-22 我们出发吧", "【原声】t=10-12 今天天气不错"])
        self.assertEqual(rev, 1)

    def test_same_stamp_repeated_for_split_line(self):
        """同一句拆多行时照抄同一个 t=，块跨度不应被撑大。"""
        rows, sq, miss, ok, m2, rev, _gap = locate_full(
            self.SCRIPT, ["【原声】t=30-32 到了再说", "【原声】t=30-32 再说一遍"])
        self.assertEqual((rows[0][2], rows[0][3]), (30.0, 32.0))
        self.assertEqual(rev, 0)


class NormTest(unittest.TestCase):
    def test_cjk_is_not_erased(self):
        self.assertEqual(_pf.norm("今天天气不错"), "今天天气不错")

    def test_trad_simplified_same_key(self):
        self.assertEqual(_pf.norm("總統令 中華民國七十六年"), _pf.norm("总统令 中华民国七十六年"))

    def test_fullwidth(self):
        self.assertEqual(_pf.norm("ＡＢＣ１２３"), "abc123")

    def test_punct_dropped(self):
        self.assertEqual(_pf.norm("你好，世界！"), _pf.norm("你好世界"))

    def test_quote_strips_speaker_and_gloss(self):
        self.assertEqual(_pf.norm(_pf.quote('露易丝·班克斯: Oh my God.（天啊）')), "ohmygod")
        self.assertEqual(_pf.norm(_pf.quote('**【原声】到了再说**')), "到了再说")
        self.assertEqual(_pf.norm(_pf.quote('<Louis: "You are the only one">')), "youaretheonlyone")

    def test_match_score_no_short_english_containment(self):
        self.assertEqual(_pf.match_score("the", "other"), 0.0)

    def test_match_score_cjk_exact(self):
        self.assertEqual(_pf.match_score(_pf.norm("我们出发吧"), _pf.norm("我們出發吧")), 1.0)


class LocateTest(unittest.TestCase):
    SCRIPT = [(10.0, 12.0, "今天天氣不錯"), (20.0, 22.0, "我們出發吧"), (30.0, 32.0, "到了再說")]

    def test_trad_script_simplified_draft_locates_block(self):
        rows, subq, miss = locate(self.SCRIPT, ["【原声】今天天气不错", "【原声】我们出发吧", "【原声】到了再说"])
        self.assertEqual(len(rows), 1, "连续三句应并成一个单元")
        _, _, s0, s1, note, _ = rows[0]
        self.assertEqual((s0, s1), (10.0, 32.0), "切点＝首句入/末句出")
        self.assertEqual(note, "原声")
        self.assertEqual([round(c[0], 1) for c in subq[1]], [10.0, 20.0, 30.0])
        self.assertEqual(miss, 0)

    def test_unmatched_block_not_fabricated(self):
        rows, subq, miss = locate(self.SCRIPT, ["【原声】这句话剧本里根本没有啊"])
        self.assertEqual(rows[0][2], 0.0, "定位不了必须 start=0，不能编一个原片时间")
        self.assertEqual(rows[0][4], "原声?")
        self.assertEqual(subq, {})

    def test_partial_match_span_from_matched_only(self):
        rows, subq, miss = locate(self.SCRIPT, ["【原声】今天天气不错", "【原声】查无此句XYZQ"])
        self.assertEqual((rows[0][2], rows[0][3]), (10.0, 12.0), "未命中句不得把块撑大或拖回 0")
        self.assertEqual(rows[0][4], "原声?")
        self.assertEqual(subq, {}, "部分未命中→交编辑器按 SRT 重取，不登记插值秒点")

    def test_narration_splits_blocks(self):
        rows, _, _ = locate(self.SCRIPT, ["解说：先说一段旁白", "【原声】今天天气不错", "【原声】我们出发吧",
                                          "解说：再来一段", "【原声】到了再说"])
        blocks = [r for r in rows if r[4].startswith("原声")]
        self.assertEqual([(b[2], b[3]) for b in blocks], [(10.0, 22.0), (30.0, 32.0)])

    def test_speaker_prefixed_script_line_matches(self):
        rows, _, miss = locate([(15.0, 17.0, "班克斯: 我们出发吧（Let us go）")], ["【原声】我们出发吧"])
        self.assertEqual((rows[0][2], rows[0][3]), (15.0, 17.0))
        self.assertEqual(miss, 0)

    def test_english_still_works(self):
        rows, subq, miss = locate([(5.0, 7.0, "It was never an accident"), (7.2, 9.0, "I saw his face")],
                                  ["【原声】It was never an accident", "【原声】I saw his face"])
        self.assertEqual((rows[0][2], rows[0][3]), (5.0, 9.0))
        self.assertEqual(miss, 0)

    def test_big_time_gap_is_not_a_miss(self):
        """戏本就隔很久（u 连续）：时间大间隙不得误判为漏抄——时间不可作判据。"""
        rows, subq, miss, ok, m2, rev, gap = locate_full(
            [(5.0, 7.0, "It was never an accident"), (40.0, 42.0, "I saw his face")],
            ["【原声】It was never an accident", "【原声】I saw his face"])
        blocks = [r for r in rows if r[4].startswith("原声")]
        self.assertEqual([(b[2], b[3]) for b in blocks], [(5.0, 42.0)], "应保持为一个完整块，不自动拆")
        self.assertEqual(gap, 0, "两句 u 连续（u=1,u=2），中间没台词，不该报漏抄")

    def test_skipped_unit_reported_by_u(self):
        """块内跳过了剧本里的一个台词单元（u 1→3，缺 2）＝稿子写错，程序只报不拆。"""
        rows, subq, miss, ok, m2, rev, gap = locate_full(
            [(5.0, 7.0, "第一句话内容"), (20.0, 22.0, "被跳过的中间句"), (40.0, 42.0, "第三句话内容")],
            ["【原声】第一句话内容", "【原声】第三句话内容"])
        blocks = [r for r in rows if r[4].startswith("原声")]
        self.assertEqual(len(blocks), 1, "不得自动拆块（那是掩盖生成侧的错）")
        self.assertEqual(gap, 1, "必须按 u 不连续报出漏抄")

    def test_copied_u_is_authoritative_for_skip(self):
        """稿子里照抄了 u=（u 1→3 缺 2）：即使秒点都合法，也按照抄 u 判漏抄，不靠秒点回查。"""
        rows, subq, miss, ok, m2, rev, gap = locate_full(
            [(5.0, 7.0, "第一句话内容"), (20.0, 22.0, "被跳过的中间句"), (40.0, 42.0, "第三句话内容")],
            ["【原片】u=1 t=5-7 第一句话内容", "【原片】u=3 t=40-42 第三句话内容"])
        self.assertEqual(gap, 1, "照抄 u 出现缝隙必须报漏抄")
        self.assertEqual(len([r for r in rows if r[4].startswith("原声")]), 1, "仍不得自动拆块")

    def test_small_gap_stays_one_block(self):
        """对白之间的正常停顿不拆块。"""
        rows, subq, miss = locate([(5.0, 7.0, "第一句话内容"), (8.5, 10.0, "第二句话内容")],
                                  ["【原声】第一句话内容", "【原声】第二句话内容"])
        self.assertEqual(len([r for r in rows if r[4].startswith("原声")]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
