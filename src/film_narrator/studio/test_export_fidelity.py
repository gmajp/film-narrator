# -*- coding: utf-8 -*-
"""定稿导出保真回归测试：导出必须等于 combine 原文 + 人工修改，不得有任何其它差异。

锁死 261215 修的那类事故：导出走「解析→重新渲染」时，解析器不认识的字段/行会静默消失
（unit_id 被写成 0、sub 整个丢失、--> 后多一个空格、匹配不上的台词行被丢弃）。
改成拼接式导出后，未改动的行原样回吐，因此「无编辑 → 逐字节一致」是可断言的硬性质。

运行：python3 test_export_fidelity.py
"""
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
import studio_server as SS
sys.path.insert(0, str(ROOT / "src/film_narrator/synthesis" / "脚本"))
import profile as _realpf

# 合成 combine：覆盖全部行形态，含 unit_id 与 t= 之间的额外属性、非数字 unit_id、文件头说明
FIXTURE = "\n".join([
    "<!-- 坐标口径：g= 全局帧号；t= 秒点 -->",
    "",
    "1.场景：日 内 欧神父房间",
    "出场人物：欧神父、张家汉",
    '<!--g=34-38 t=32.6-33.7s-->▲ 一双手从唱片封套中抽出黑胶唱片',
    '<!--unit_id=101 sub=2 t=38.7-39.9-->欧神父: "你有一點變了"（你有一点变了）',
    '<!--unit_id=x18 sub=3 t=41.1-42.6--> 张家汉: "開始吧"（开始吧）',
    "<!--t=41.1-42.6--> 【音效】唱片针落下的轻微咔嗒声",
    "",
    "2.场景：夜 外 操场",
    '<!--unit_id=102 t=100.0-101.5-->张家汉: "走吧"',
    "",
])

COMBINE_LINES = sum(1 for l in FIXTURE.split("\n") if "unit_id=" in l)


def load_from(text, edits=None):
    """把合成 combine 写进临时目录，跑真实 parse_script→merged→render_export。"""
    d = pathlib.Path(tempfile.mkdtemp())
    sm = d / "marked.txt"
    sm.write_text(text, encoding="utf-8")
    SS.PR = {"name": "测试片", "ver": "v99", "script_marked": str(sm), "script_json": "", "out_dir": str(d)}
    SS.EDITS = d / "edits.json"
    if edits:
        SS.EDITS.write_text(json.dumps(edits, ensure_ascii=False), encoding="utf-8")
    else:
        SS.EDITS = d / "nonexistent.json"
    SS.RSTATE = d / "nonexistent.json"
    return sm


class ParseTest(unittest.TestCase):
    def test_extra_attrs_between_unit_id_and_t(self):
        """unit_id 与 t= 之间的 sub= 等属性不得让整行解析失败（旧正则正是栽在这里，华语片丢 96% 台词）。"""
        sm = load_from(FIXTURE)
        scenes = SS.parse_script()
        lines = [i for sc in scenes for i in sc["items"] if i["kind"] == "line"]
        self.assertEqual(len(lines), COMBINE_LINES, "全部台词行都应被解析")
        self.assertEqual(lines[0]["unit"], 101)
        self.assertEqual(lines[0]["attrs"].get("sub"), "2")
        self.assertEqual(lines[0]["who"], "欧神父")
        self.assertEqual(lines[0]["orig"], "你有一點變了")
        self.assertEqual(lines[0]["cn"], "你有一点变了")

    def test_non_numeric_unit_id_survives(self):
        sm = load_from(FIXTURE)
        scenes = SS.parse_script()
        units = [i.get("unit") for sc in scenes for i in sc["items"] if i["kind"] == "line"]
        self.assertIn("x18", units, "非数字 unit_id 不得让该行丢失")

    def test_unknown_line_kept_as_raw(self):
        sm = load_from(FIXTURE)
        scenes = SS.parse_script()
        kinds = [i["kind"] for sc in scenes for i in sc["items"]]
        self.assertIn("shot", kinds)
        self.assertIn("sfx", kinds)


class CacheTest(unittest.TestCase):
    def test_stale_cache_without_raw_is_ignored(self):
        """旧 studio_view.json 缓存里的 item 没有 raw —— 若照用，拼接式导出会退回旧模板丢字段。"""
        sm = load_from(FIXTURE)
        good = SS.parse_script()
        d = pathlib.Path(sm).parent
        cache = d / "studio_view.json"
        stale = json.loads(json.dumps(good))
        for sc in stale:
            for it in sc.get("items", []):
                it.pop("raw", None); it.pop("attrs", None)
        cache.write_text(json.dumps(stale, ensure_ascii=False), encoding="utf-8")
        SS.PR["script_json"] = str(cache)
        back = SS.parse_script()
        self.assertTrue(all("raw" in i for sc in back for i in sc.get("items", [])
                            if str(i.get("id", "")).startswith("L")), "旧缓存必须被忽略并重新解析")

    def test_fresh_cache_is_used(self):
        sm = load_from(FIXTURE)
        good = SS.parse_script()
        cache = pathlib.Path(sm).parent / "studio_view.json"
        cache.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
        SS.PR["script_json"] = str(cache)
        self.assertEqual(len(SS.parse_script()), len(good))


class FidelityTest(unittest.TestCase):
    def test_no_edits_is_byte_identical(self):
        """无人工编辑时，定稿必须与 combine 逐字节相同。"""
        sm = load_from(FIXTURE)
        src = sm.read_text(encoding="utf-8")
        out = SS.render_export(SS.merged(), src.split("\n")) + "\n"
        self.assertEqual(out, src)

    def test_edited_line_keeps_attrs_and_format(self):
        """改过的行只改那个字段：unit_id / sub / 引号风格 / 空格必须原样保留。"""
        for k in ("orig", "cn", "who"):
            sm = load_from(FIXTURE, {("L%d" % next(
                i for i, l in enumerate(FIXTURE.split("\n"), 1) if "unit_id=101" in l)): {k: "改后内容"}})
            src = sm.read_text(encoding="utf-8")
            out = SS.render_export(SS.merged(), src.split("\n")) + "\n"
            S, O = src.split("\n"), out.split("\n")
            self.assertEqual(len(S), len(O), "%s 修改不应增删行数" % k)
            ch = [i for i, (x, y) in enumerate(zip(S, O)) if x != y]
            ln = next(i for i, l in enumerate(S) if "unit_id=101" in l)
            self.assertEqual(ch, [ln], "%s 修改应只影响那一行" % k)
            self.assertIn("unit_id=101", O[ln], "%s 修改后 unit_id 不能丢" % k)
            self.assertIn("sub=2", O[ln], "%s 修改后 sub 不能丢" % k)
            self.assertIn("改后内容", O[ln])

    def test_delete_removes_only_that_line(self):
        ln = next(i for i, l in enumerate(FIXTURE.split("\n"), 1) if "unit_id=101" in l)
        sm = load_from(FIXTURE, {("L%d" % ln): {"del": True}})
        src = sm.read_text(encoding="utf-8")
        out = SS.render_export(SS.merged(), src.split("\n")) + "\n"
        self.assertEqual(len(out.split("\n")), len(src.split("\n")) - 1)
        self.assertNotIn(src.split("\n")[ln - 1], out)


@unittest.skipUnless(all((ROOT / "projects" / p / "profile.json").is_file() for p in ("p002", "p008")),
                     "需要真实项目数据")
class RelinkTest(unittest.TestCase):
    """根治：编辑锚 = 内容指纹（profile.anchor），不再用 combine 行号。
       重生成后行号平移不再是问题——内容不变→锚不变→编辑自动对上；内容被改→锚消失→报孤儿，绝不贴错。"""

    SRC = "1.场景：日 内 房\n出场人物：甲\n<!--unit_id=101 sub=2 t=38.7-39.9-->甲: \"原话\"（原话）\n"
    SHIFTED = "<!-- 说明 -->\n" + SRC                                   # 行号整体 +1，但台词内容没变

    def setUp(self):
        SS._pf = _realpf                                    # 用真实 profile（前序用例 mock 过 _pf）
    GONE = "1.场景：日 内 房\n<!--unit_id=101 sub=2 t=38.7-39.9-->甲: \"完全换了一句\"（x）\n"

    def setup_source(self, text, edits):
        d = pathlib.Path(tempfile.mkdtemp())
        sm = d / "marked.txt"
        sm.write_text(text, encoding="utf-8")
        SS.PR = {"name": "T", "ver": "v9", "script_marked": str(sm), "script_json": "", "out_dir": str(d)}
        SS.EDITS = d / "edits.json"
        SS.EDITS.write_text(json.dumps(edits, ensure_ascii=False), encoding="utf-8")
        SS.RSTATE = d / "none.json"
        return sm

    def _anchor_of(self, text):
        """取该 marked 里那句台词的内容锚（与 parse_script 同一算法）。"""
        sm = self.setup_source(text, {})
        return next(it["id"] for sc in SS.merged()["scenes"] for it in sc["items"] if it["kind"] == "line")

    def test_edit_survives_line_shift(self):
        a = self._anchor_of(self.SRC)
        sm = self.setup_source(self.SHIFTED, {a: {"orig": "改后"}})   # 行号平移了一位
        st = SS.merged()["stats"]["relink"]
        self.assertEqual((st["applied"], st["orphan"]), (1, 0), "行号平移但内容没变→编辑仍对上")
        out = SS.render_export(SS.merged(), sm.read_text(encoding="utf-8").split("\n"))
        hit = [l for l in out.split("\n") if "改后" in l]
        self.assertEqual(len(hit), 1)
        self.assertIn("unit_id=101", hit[0], "重定位后仍要保住 unit_id/sub")

    def test_orphan_reported_not_guessed(self):
        a = self._anchor_of(self.SRC)
        self.setup_source(self.GONE, {a: {"orig": "改后"}})          # 目标台词被模型改写了
        st = SS.merged()["stats"]["relink"]
        self.assertEqual((st["applied"], st["orphan"]), (0, 1), "台词内容变了锚对不上→报孤儿")
        out = SS.render_export(SS.merged(), pathlib.Path(SS.PR["script_marked"]).read_text(encoding="utf-8").split("\n"))
        self.assertNotIn("改后", out, "对不上绝不把修改贴到别的句子上")

    def test_legacy_line_key_migrates_to_anchor(self):
        """历史 edits 键是 "L<行号>"：加载时按行号找该行的内容锚重挂，迁完旧键消失、编辑不丢。"""
        a = self._anchor_of(self.SRC)
        d = self.setup_source(self.SRC, {"L3": {"orig": "改后"}})
        st = SS.merged()["stats"]["relink"]
        self.assertEqual((st["applied"], st["orphan"]), (1, 0), "旧行号键应迁移到内容锚并生效")
        saved = json.loads(SS.EDITS.read_text(encoding="utf-8"))
        self.assertNotIn("L3", saved, "迁移后旧行号键必须消失")
        self.assertIn(a, saved, "迁移后应存为内容锚")

    def test_edit_keyed_by_content_not_time(self):
        """锚只认内容，不认模型秒点：秒点被重排（t 变了）但台词文字没变→编辑仍对上。"""
        a = self._anchor_of(self.SRC)
        ret = "1.场景：日 内 房\n出场人物：甲\n<!--unit_id=101 sub=2 t=55.0-56.2-->甲: \"原话\"（原话）\n"
        self.setup_source(ret, {a: {"orig": "改后"}})
        st = SS.merged()["stats"]["relink"]
        self.assertEqual(st["orphan"], 0, "秒点漂移不该让编辑失联（锚不看 t）")


class RegenGuardTest(unittest.TestCase):
    """重新生成剧本会让行号平移、下游定稿/稿子/成片脱钩 —— 有下游产物时必须先确认。"""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        (self.d / "state").mkdir(parents=True)
        (self.d / "v.mp4").write_text("x", encoding="utf-8")
        (self.d / "s.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\na\n", encoding="utf-8")
        (self.d / "m.txt").write_text("1.场景：日 内 房\n", encoding="utf-8")
        SS.PR = {"name": "T", "ver": "v9", "src_video": str(self.d / "v.mp4"), "ocr_srt": str(self.d / "s.srt"),
                 "role_table": str(self.d / "NOPE.json"), "out_dir": str(self.d),
                 "script_marked": str(self.d / "m.txt"), "script_json": ""}
        SS.EDITS = self.d / "state" / "edits.json"; SS.RSTATE = self.d / "state" / "rs.json"
        SS.EDITS.write_text("{}", encoding="utf-8")
        SS._fenjing_view = lambda: {"done": True, "outdir": str(self.d)}
        SS._srt_health = lambda *a: {"dur": 1, "ratio": 1.0}
        self.empty = pathlib.Path(tempfile.mkdtemp())
        SS.out_write = lambda k: self.empty
        SS._pf = type("M", (object,), {"rows_fp": staticmethod(lambda: self.empty / "rows.tsv"),
                                       "out_dir": staticmethod(lambda: self.empty)})

    def test_no_downstream_not_blocked(self):
        self.assertNotEqual(SS.start_script().get("confirm"), "regen_script")

    def test_downstream_requires_confirm(self):
        (self.empty / "a.txt").write_text("x", encoding="utf-8")
        r = SS.start_script()
        self.assertEqual(r.get("confirm"), "regen_script")
        self.assertIn("定稿", r.get("downstream", ""))

    def test_confirmed_proceeds(self):
        (self.empty / "a.txt").write_text("x", encoding="utf-8")
        self.assertNotEqual(SS.start_script(regen_ok=True).get("confirm"), "regen_script")


class RealProjectTest(unittest.TestCase):
    def test_real_projects_roundtrip(self):
        seen = False
        for pid in ("p002", "p008"):
            pf = ROOT / "projects" / pid / "profile.json"
            if not pf.is_file():          # projects/ 为本机数据，CI/新环境无 → 跳过而非报错
                continue
            seen = True
            pr = json.loads(pf.read_text(encoding="utf-8"))
            sm = pathlib.Path(pr.get("script_marked", ""))
            if not sm.is_file():
                continue
            SS.PR = dict(pr); SS.PR["script_json"] = ""
            SS.EDITS = pathlib.Path("/nonexistent"); SS.RSTATE = pathlib.Path("/nonexistent")
            src = sm.read_text(encoding="utf-8")
            out = SS.render_export(SS.merged(), src.split("\n")) + "\n"
            self.assertEqual(out, src, "%s：无编辑时定稿应与 combine 逐字节一致" % pid)
        if not seen:
            self.skipTest("需要真实项目数据")


if __name__ == "__main__":
    unittest.main(verbosity=2)
