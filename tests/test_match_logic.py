"""画面匹配核心逻辑单测(routes.py):分批计划/配置三级链/表解析/补配止损/自动快照。
纯计算+临时文件,零网络零密钥。"""
import json
import pathlib
import tempfile
import unittest

from film_narrator.synthesis.editor import routes as R


class PlanBatchesTest(unittest.TestCase):
    def test_even_split(self):
        self.assertEqual(R._plan_batches(240, 120), (2, 120))   # 整除不加刀
        self.assertEqual(R._plan_batches(480, 120), (4, 120))
        self.assertEqual(R._plan_batches(241, 120), (3, 81))    # 241→3批均分
        self.assertEqual(R._plan_batches(100, 120), (1, 100))   # 不足一批不切
        self.assertEqual(R._plan_batches(61, 120), (1, 61))
        self.assertEqual(R._plan_batches(0, 120), (1, 0))
        self.assertEqual(R._plan_batches(1, 120), (1, 1))

    def test_no_batch_lost(self):
        for n in (1, 59, 60, 119, 120, 121, 239, 240, 999):
            k, size = R._plan_batches(n, 120)
            self.assertGreaterEqual(k * size, n, f"n={n} 覆盖不住")
            self.assertLessEqual((k - 1) * size, n, f"n={n} 出现空批")
            self.assertLessEqual(size, 120, f"n={n} 批超上限")


class ParseTableTest(unittest.TestCase):
    def test_basic(self):
        got = R.parse_table("1|句子甲|g=89-100\n2\t句子乙\tg=120\n垃圾行没有g\n3|x|g=1,5")
        self.assertEqual(got, {1: "g=89-100", 2: "g=120", 3: "g=1,5"})

    def test_markdown_pipe_rejected(self):
        self.assertEqual(R.parse_table("| 1 | 句子 | g=89-100 |"), {})  # 行首竖线=非数字,拒收

    def test_dup_key_last_wins(self):
        self.assertEqual(R.parse_table("1|a|g=1\n1|b|g=2"), {1: "g=2"})


class MatchCfgTest(unittest.TestCase):
    """画面匹配的配置链：项目 matching_model.json → config.toml → 空（由调用方报错）。

    config 指到临时目录：否则会读到开发者机器的真实配置，本机有密钥就通过、
    CI 干净环境就失败，测试结果随环境漂移。
    """

    DASH = "https://dashscope.aliyuncs.com/compatible-mode/v1"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fp = pathlib.Path(self.tmp.name) / "matching_model.json"
        self._old_fp = R.MATCH_MODEL_FP
        R.MATCH_MODEL_FP = self.fp
        from film_narrator.core import config as C
        from film_narrator.studio import model_settings as MS
        self._C, self._MS = C, MS
        self._old_path, self._old_home = C.CONFIG_PATH, MS.HOME
        home = pathlib.Path(self.tmp.name) / "home"
        home.mkdir()
        C.CONFIG_PATH = home / "config.toml"
        MS.HOME = home
        C._cache.update(sig=None, data={}, error="")
        self._cfg("qwen-plus")

    def tearDown(self):
        R.MATCH_MODEL_FP = self._old_fp
        self._C.CONFIG_PATH = self._old_path
        self._MS.HOME = self._old_home
        self._C._cache.update(sig=None, data={}, error="")
        self.tmp.cleanup()

    def _cfg(self, *models, active="qwen-plus", extra=""):
        lines = ["[providers.dashscope]", 'api_key = "sk-test"',
                 f'base_url = "{self.DASH}"', ""]
        for m in models:
            lines += ["[[models]]", 'provider = "dashscope"', f'model = "{m}"', ""]
        lines += ["[match]", f'model = "{active}"', extra, ""]
        self._C.CONFIG_PATH.write_text("\n".join(lines), encoding="utf-8")
        self._C._cache.update(sig=None, data={}, error="")

    def test_project_override_wins_and_extras(self):
        self.fp.write_text(json.dumps({"model": "qwen-plus", "label": "x", "batch_cap": 80,
                                       "max_tokens_per_row": 90, "enable_thinking": False}),
                           encoding="utf-8")
        self.assertEqual(R._match_model(), "qwen-plus")
        self.assertEqual(R._match_opt("batch_cap", 120), 80)
        self.assertEqual(R._match_extra(), {"enable_thinking": False})  # 控制键不外注入 body

    def test_config_chain_and_alias(self):
        self.fp.write_text(json.dumps({"batch_cap": 80}), encoding="utf-8")
        self._cfg("qwen-plus", active="")                       # 项目没选 → config 的 model
        self.assertEqual(R._match_model(), "")
        self.assertEqual(R._match_opt("tok_per_row", 120), 120)  # 项目没写 → 默认
        self._cfg("qwen-max", active="qwen-max", extra="max_tokens_per_row = 90")
        self.assertEqual(R._match_model(), "qwen-max")           # 生效项来自 config
        self.assertEqual(R._match_opt("tok_per_row", 120), 90)   # 长名 max_tokens_per_row 互认

    def test_broken_project_file_falls_back_to_config(self):
        self.fp.write_text("{坏json", encoding="utf-8")
        self.assertEqual(R._match_model(), "qwen-plus")
        self.assertEqual(R._match_extra(), {})

    def test_no_selection_yields_empty_not_a_hardcoded_default(self):
        """没选模型时返回空，由调用方报错——静默兜底会让界面显示与实际不一致。"""
        self._cfg(active="")
        self.assertEqual(R._match_model(), "")

    def test_snapshot_freezes_the_model_for_the_whole_batch(self):
        """开工后改配置，正在跑的那一批仍用开工瞬间的模型。"""
        R.job.pop("mdl", None)
        self.assertEqual(R._match_snapshot()[0], "qwen-plus")
        self._cfg("qwen-max", active="qwen-max")
        self.assertEqual(R._match_model(), "qwen-max")      # 界面/下一次点开始是新模型
        self.assertEqual(R.job["mdl"], "qwen-plus")          # 本批仍用锁定值


class AutobakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fp = pathlib.Path(self.tmp.name) / "match_session.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_once(self):
        sess = {"res": {"1": "g=9"}, "texts": {"1": "句"}, "ssig": "abc123", "usage": {"calls": 2}}
        bk = R._autobak(sess, self.fp)
        self.assertTrue(bk and bk.exists() and "abc123" in bk.name)
        self.assertEqual(json.loads(bk.read_text(encoding="utf-8"))["res"], {"1": "g=9"})
        self.assertIsNone(R._autobak(sess, self.fp))               # 同签名不重复落

    def test_skip_when_empty_or_unsigned(self):
        self.assertIsNone(R._autobak({"res": {}, "ssig": "a"}, self.fp))
        self.assertIsNone(R._autobak({"res": {"1": "g=1"}, "ssig": ""}, self.fp))


class BatchMatchTest(unittest.TestCase):
    def setUp(self):
        self._old = (R.L, R.SESS, R.job, R.one_call)
        R.L = [{"idx": i, "text": f"句{i}", "cid": i} for i in range(1, 6)]
        R.SESS = {"res": {}, "texts": {}}
        R.job = {}
        self.calls = []

    def tearDown(self):
        R.L, R.SESS, R.job, R.one_call = self._old

    def _fake(self, ret_by_round):
        def f(msg2, maxtok=None, prog=None, raw_name=""):
            self.calls.append(msg2)
            return ret_by_round[min(len(self.calls) - 1, len(ret_by_round) - 1)]
        R.one_call = f

    def test_all_hit_single_call(self):
        self._fake([{i: f"g={i}" for i in range(1, 6)}])
        got = R.batch_match(R.L)
        self.assertEqual(len(got), 5)
        self.assertEqual(len(self.calls), 1)                        # 全中不补配

    def test_zero_hit_stops_after_one_retry(self):
        # 首轮0行+补配0行 → 止损,不再第3次
        self._fake([{}, {}, {}])
        got = R.batch_match(R.L)
        self.assertEqual(got, {})
        self.assertEqual(len(self.calls), 2)                        # 止损生效:恰好2次

    def test_partial_retry_and_range_filter(self):
        self._fake([{1: "g=1", 99: "g=2"}, {2: "g=2", 3: "g=3", 4: "g=4", 5: "g=5"}])
        got = R.batch_match(R.L)
        self.assertEqual(len(got), 5)
        self.assertNotIn(99, got)                                   # 越界行号被 want 过滤


if __name__ == "__main__":
    unittest.main(verbosity=2)


class VoiceEffectiveTest(unittest.TestCase):
    """音色：界面显示的必须就是实际用来合成的那一个。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (R.voice_sel, R.VOICE)
        R.VOICE = "zh-CN-YunxiNeural"

    def tearDown(self):
        R.voice_sel, R.VOICE = self._old
        self.tmp.cleanup()

    def test_edge_without_choice_resolves_to_real_voice(self):
        """edge 且未指定音色时，要报出实际回退到的音色，而不是空值让界面显示"未选择"。"""
        R.voice_sel = lambda: {"mode": "edge", "voice_id": "", "label": "旁白(默认)"}
        got = R._voice_effective()
        self.assertEqual(got["mode"], "edge")
        self.assertEqual(got["voice_id"], "zh-CN-YunxiNeural")
        self.assertTrue(got["label"])

    def test_edge_explicit_choice_is_kept(self):
        R.voice_sel = lambda: {"mode": "edge", "voice_id": "zh-CN-XiaoxiaoNeural", "label": ""}
        self.assertEqual(R._voice_effective()["voice_id"], "zh-CN-XiaoxiaoNeural")

    def test_clone_without_voice_stays_unselected(self):
        """克隆引擎没注册音色时保持空值：这是真的未选，不能伪装成已选、也不能改用 edge。"""
        R.voice_sel = lambda: {"mode": "moss", "voice_id": "", "label": ""}
        got = R._voice_effective()
        self.assertEqual(got["mode"], "moss")
        self.assertEqual(got["voice_id"], "")
        self.assertEqual(got["label"], "")

    def test_baidu_zero_voice_id_not_treated_as_empty(self):
        self._old = (R.voice_sel, R.VOICE)
        R.voice_sel = lambda: {"mode": "baidu", "voice_id": 0, "label": "度小美 · 标准女声"}
        got = R._voice_effective()
        self.assertEqual(str(got["voice_id"]), "0")
        self.assertTrue(got["label"])
