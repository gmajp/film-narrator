# -*- coding: utf-8 -*-
"""连续原片并段不变式的回归测试（纯函数，不启服务、不碰 ffmpeg）。

根本不变式：原片在源片里连续的一块 = 一个独立单元（一刀切、一次切片），
段内每句 = 字幕轨条目（带时间戳，双击可逐句微调出现时间）。

用中性合成台词，不含任何项目实稿。运行：python3 test_coalesce.py
"""
import pathlib
import re
import json
import unittest

WANT = ("def _is_orig(", "def _timed(", "def _own_cues(", "def _touch(", "def _contig(",
        "def _dlg(", "def _relayout(", "def save_subs(", "def shift_cues(", "def _join_dlg(", "def coalesce_runs(",
        "def renum(", "ORIG_RUN_GAP=")


def load_helpers():
    """把 editor_server.py 里的并段相关纯函数抽到干净命名空间执行。

    editor_server 模块级会解析项目路径/起 ffmpeg，不适合直接 import；
    这些函数只依赖 L/SUBS/SUBWIN/MANUAL/CLIPS/cues_for/save，全部桩化。
    """
    src = (pathlib.Path(__file__).parent / "editor_server.py").read_text(encoding="utf-8")
    lines = src.split("\n")
    block = []
    i = 0
    while i < len(lines):
        if lines[i].startswith(WANT):
            block.append(lines[i])
            i += 1
            while i < len(lines) and (lines[i].startswith(" ") or lines[i].strip() == ""):
                block.append(lines[i])
                i += 1
            continue
        i += 1
    self_check = "\n".join(block)
    ns = {"re": re, "pathlib": pathlib, "json": json}
    exec(
        "SUBS={};SUBWIN={};MANUAL=set();L=[];CLIPS=pathlib.Path('/tmp/_vb_test')\n"
        "PR={'ver':'t'}\n"
        "class _P:\n"
        "    def mid_dir(self): return CLIPS\n"
        "    def subs_fp(self,v): return CLIPS/'subs.json'\n"
        "_pf=_P()\n"
        "def cues_for(a,b): return []\n"
        "def save(): pass\n",
        ns,
    )
    exec(self_check, ns)
    missing = [w for w in WANT if w.rstrip("(=) ") not in "".join(block)]
    assert not missing, "抽取失败，缺: %s" % missing
    return ns


def orig(idx, start, end, cues=None):
    return {"idx": idx, "cid": idx, "text": "【原声】%.1f-%.1f" % (start, end),
            "start": start, "end": end, "note": "原声", "mtxt": "【原声】台词%d" % idx,
            "cues": cues}


def narr(idx, start, end):
    return {"idx": idx, "cid": idx, "text": "旁白解说", "start": start, "end": end,
            "note": "", "mtxt": "旁白解说", "cues": None}


def load_cue_funcs():
    """抽 editor_server 里真实的 load_cues + cues_for，喂含英文的中文行，验证不再在英文处截断。"""
    src=(pathlib.Path(__file__).parent/"editor_server.py").read_text(encoding="utf-8")
    lines=src.split("\n"); block=[]; i=0
    for want in ("def load_cues(", "def cues_for("):
        j=next(k for k,l in enumerate(lines) if l.startswith(want))
        block.append(lines[j]); k=j+1
        while k<len(lines) and (lines[k].startswith(" ") or lines[k].strip()==""):
            block.append(lines[k]); k+=1
    ns={"re":re,"pathlib":pathlib}
    exec("CUES=[]\nSRT_FP=''\n",ns)
    exec("\n".join(block),ns)
    return ns

class CueTextTest(unittest.TestCase):
    def test_cjk_line_with_latin_not_truncated(self):
        ns=load_cue_funcs()
        import tempfile
        d=pathlib.Path(tempfile.mkdtemp()); srt=d/"t.srt"
        srt.write_text("1\n00:03:51,000 --> 00:03:53,400\n旁白「Birdy」是一首歌\n\n",encoding="utf-8")
        ns["SRT_FP"]=str(srt)
        ns["load_cues"]()
        cues=ns["CUES"]
        self.assertEqual(len(cues),1)
        txt=cues[0][2]
        # 旧实现会在第一个英文字母处砍成"旁白「"；修复后应保留整行
        self.assertIn("Birdy",txt)
        self.assertIn("是一首歌",txt)
        self.assertEqual(txt,"旁白「Birdy」是一首歌")

    def test_cues_for_returns_all_in_range(self):
        ns=load_cue_funcs()
        import tempfile
        d=pathlib.Path(tempfile.mkdtemp()); srt=d/"t.srt"
        srt.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\n第一句\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\n第二句\n\n"
            "3\n00:00:10,000 --> 00:00:11,000\n范围外\n\n",encoding="utf-8")
        ns["SRT_FP"]=str(srt); ns["load_cues"]()
        got=ns["cues_for"](0.5,5.0)
        self.assertEqual([t for a,b,t in got],["第一句","第二句"])

class CoalesceTest(unittest.TestCase):
    def setUp(self):
        self.ns = load_helpers()

    def boot(self, rows, manual=()):
        ns = self.ns
        ns["SUBS"].clear(); ns["SUBWIN"].clear(); ns["MANUAL"].clear(); ns["L"].clear()
        for r in rows:
            cs = r.pop("cues")
            ns["L"].append(r)
            if cs:
                ns["SUBS"][r["idx"]] = cs
                ns["SUBWIN"][r["idx"]] = [r["start"], r["end"]]
        ns["MANUAL"].update(manual)

    def go(self):
        self.ns["coalesce_runs"]("test")

    def spans(self):
        return [(r["start"], r["end"]) for r in self.ns["L"]]

    # ── 一块 = 一个独立单元 ────────────────────────────────
    def test_adjacent_timed_rows_become_one_unit(self):
        self.boot([orig(1, 88.5, 97.8, [[88.5, 97.8, "A"]]),
                   orig(2, 97.8, 102.3, [[97.8, 102.3, "B"]])])
        self.go()
        self.assertEqual(len(self.ns["L"]), 1)
        self.assertEqual(self.spans(), [(88.5, 102.3)])

    def test_small_gap_still_one_block(self):
        self.boot([orig(1, 10.0, 12.0), orig(2, 12.5, 14.0)])
        self.go()
        self.assertEqual(self.spans(), [(10.0, 14.0)])

    def test_far_apart_not_merged(self):
        """源片相隔几分钟的两句本是两个片段，各自一刀，不得并成超长切片。"""
        self.boot([orig(1, 10.0, 12.0), orig(2, 510.0, 513.0)])
        self.go()
        self.assertEqual(self.spans(), [(10.0, 12.0), (510.0, 513.0)])

    def test_narration_breaks_block(self):
        self.boot([orig(1, 20.0, 23.0), orig(2, 23.0, 26.0), narr(3, 100.0, 103.0),
                   orig(4, 40.0, 43.0)])
        self.go()
        self.assertEqual(self.spans(), [(20.0, 26.0), (100.0, 103.0), (40.0, 43.0)])

    def test_two_blocks_keep_their_own_units(self):
        self.boot([orig(1, 88.5, 97.8, [[88.5, 97.8, "A"]]),
                   orig(2, 97.8, 102.3, [[97.8, 102.3, "B"]]),
                   narr(3, 100.0, 103.0),
                   orig(4, 200.0, 203.0, [[200.0, 203.0, "C"]]),
                   orig(5, 203.0, 206.0, [[203.0, 206.0, "D"]])])
        self.go()
        self.assertEqual(self.spans(), [(88.5, 102.3), (100.0, 103.0), (200.0, 206.0)])
        self.assertEqual(self.ns["SUBS"][self.ns["L"][0]["idx"]],
                         [[88.5, 97.8, "A"], [97.8, 102.3, "B"]])
        self.assertEqual(self.ns["SUBS"][self.ns["L"][2]["idx"]],
                         [[200.0, 203.0, "C"], [203.0, 206.0, "D"]])

    def test_unlocated_adjacent_rows_merge_by_table_adjacency(self):
        """全部未对位(0-0.5)：表内相邻即同一块，仍须并成一个单元且台词不丢。"""
        self.boot([orig(1, 0.0, 0.5), orig(2, 0.0, 0.5), orig(3, 0.0, 0.5)])
        self.go()
        self.assertEqual(len(self.ns["L"]), 1)
        cs = self.ns["SUBS"][self.ns["L"][0]["idx"]]
        self.assertEqual([str(c[2]) for c in cs], ["台词1", "台词2", "台词3"])

    def test_lone_unlocated_not_swallowed_by_neighbour(self):
        self.boot([orig(1, 400.0, 404.0), narr(2, 100.0, 103.0), orig(3, 0.0, 0.5)])
        self.go()
        self.assertEqual(len(self.ns["L"]), 3)

    # ── 段内字幕：保序、不丢、不覆盖手改 ────────────────────
    def test_cue_union_keeps_order(self):
        self.boot([orig(1, 300.0, 303.0, [[300.0, 301.5, "甲"]]),
                   orig(2, 303.0, 306.0, [[303.0, 305.0, "乙"]])])
        self.go()
        self.assertEqual(self.ns["SUBS"][self.ns["L"][0]["idx"]],
                         [[300.0, 301.5, "甲"], [303.0, 305.0, "乙"]])

    def test_manual_edit_survives_merge(self):
        self.boot([orig(1, 300.0, 303.0, [[300.0, 301.5, "手改版"]]),
                   orig(2, 303.0, 306.0, [[303.0, 305.0, "乙"]])], manual=[1])
        self.go()
        head = self.ns["L"][0]["idx"]
        self.assertEqual(self.ns["SUBS"][head][0][2], "手改版")
        self.assertIn(head, self.ns["MANUAL"])

    def test_unlocated_block_cues_staggered_and_ordered(self):
        self.boot([orig(1, 0.0, 0.5), orig(2, 0.0, 0.5), orig(3, 0.0, 0.5)])
        self.go()
        cs = self.ns["SUBS"][self.ns["L"][0]["idx"]]
        self.assertEqual([str(c[2]) for c in cs], ["台词1", "台词2", "台词3"])   # 台词顺序不乱
        self.assertTrue(all(cs[i][1] <= cs[i + 1][0] + 1e-6 for i in range(len(cs) - 1)),
                        "字幕不应重叠: %s" % cs)
        row = self.ns["L"][0]
        self.assertLessEqual(cs[0][0], row["start"] + 1e-6)                     # 窗口须覆盖字幕
        self.assertGreaterEqual(cs[-1][1], row["end"] - 1e-6)

    def test_unlocated_does_not_merge_with_located(self):
        """未对位 × 已定时：位置未知，不得互并（也不得把已定时块污染成 0 起点）。"""
        self.boot([orig(1, 700.0, 704.0), orig(2, 0.0, 0.5)])
        self.go()
        self.assertEqual(self.spans(), [(700.0, 704.0), (0.0, 0.5)])

    def test_merged_unlocated_block_stays_unlocated(self):
        """整块未对位：并段后仍须保持 start=0（显示「未对位」），不得伪造成片头切片。"""
        self.boot([orig(1, 0.0, 0.5), orig(2, 0.0, 0.5)])
        self.go()
        r = self.ns["L"][0]
        self.assertEqual(r["start"], 0.0)
        cs = self.ns["SUBS"][r["idx"]]
        self.assertTrue(all(c[0] >= 0.0 for c in cs))
        self.assertEqual(r["end"], max(c[1] for c in cs))      # 窗口覆盖字幕，渲染不丢句

    def test_shift_cues_follow_block_move(self):
        """手改过时间戳的块整体挪位 → 段内字幕必须随块平移，否则静默丢字幕。"""
        self.boot([orig(1, 100.0, 104.0, [[100.0, 102.0, "甲"], [102.0, 104.0, "乙"]])], manual=[1])
        self.ns["shift_cues"](1, 250.0)
        self.assertEqual(self.ns["SUBS"][1], [[350.0, 352.0, "甲"], [352.0, 354.0, "乙"]])
        self.assertEqual(self.ns["SUBWIN"][1], [350.0, 354.0])

    def test_three_way_merge_keeps_all_lines_in_text(self):
        """多步合并：mtxt/text 必须由字幕并集反推，否则第二句会被未更新的 mtxt 挤掉。"""
        self.boot([orig(1, 0.0, 0.5), orig(2, 0.0, 0.5), orig(3, 0.0, 0.5)])
        self.go()
        h = self.ns["L"][0]
        cs = self.ns["SUBS"][h["idx"]]
        self.assertEqual([str(c[2]) for c in cs], ["台词1", "台词2", "台词3"])
        for want in ("台词1", "台词2", "台词3"):
            self.assertIn(want, h["text"])          # text 保住三句
            self.assertIn(want, h["mtxt"])          # mtxt 同步保住三句

    def test_idempotent(self):
        self.boot([orig(1, 20.0, 23.0), orig(2, 23.0, 26.0), orig(3, 26.0, 29.0)])
        self.go()
        first = self.spans()
        self.go()
        self.assertEqual(self.spans(), first)


class RenumberTest(unittest.TestCase):
    def setUp(self):
        self.ns = load_helpers()

    def test_subs_and_manual_keys_follow_position(self):
        """renum 改号后，以 idx 为键的字幕条目/手改标记必须跟着行走，否则逐句时间戳集体错位。"""
        ns = self.ns
        ns["L"].clear(); ns["SUBS"].clear(); ns["SUBWIN"].clear(); ns["MANUAL"].clear()
        ns["L"].extend([{"idx": 9, "cid": 9, "text": "【原声】0.0-1.0", "start": 0.0, "end": 1.0,
                         "note": "原声", "mtxt": "【原声】甲"},
                        {"idx": 8, "cid": 8, "text": "旁白", "start": 5.0, "end": 6.0,
                         "note": "", "mtxt": "旁白"}])
        ns["SUBS"][9] = [[0.0, 1.0, "甲"]]
        ns["SUBWIN"][9] = [0.0, 1.0]
        ns["MANUAL"].add(9)
        ns["renum"]()
        self.assertIn(1, ns["SUBS"])
        self.assertNotIn(9, ns["SUBS"])
        self.assertIn(1, ns["MANUAL"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
