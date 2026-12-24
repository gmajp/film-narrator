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
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fp = pathlib.Path(self.tmp.name) / "matching_model.json"
        self._old_fp, self._old_block = R.MATCH_MODEL_FP, R._cfg.block
        R.MATCH_MODEL_FP = self.fp
        # 模型档案也要指到临时目录：否则读到开发者机器的真实配置，
        # 本机有密钥就通过、CI 干净环境就失败，测试结果随环境漂移。
        from film_narrator.studio import model_settings as MS
        self._MS = MS
        self._old_home = MS.HOME
        MS.HOME = pathlib.Path(self.tmp.name) / "profile-home"
        MS.HOME.mkdir(parents=True, exist_ok=True)
        self._profiles("qwen-plus")

    def tearDown(self):
        R.MATCH_MODEL_FP = self._old_fp
        R._cfg.block = self._old_block
        self._MS.HOME = self._old_home
        self.tmp.cleanup()

    def _profiles(self, *models, active=""):
        rows = [{"id": m, "label": m, "model": m,
                 "base": "https://dashscope.aliyuncs.com/compatible-mode/v1", "key": ""}
                for m in models]
        (self._MS.HOME / "match.json").write_text(json.dumps(
            {"v": 1, "active": active or (rows[0]["id"] if rows else ""),
             "profiles": rows}), encoding="utf-8")

    def test_profile_wins_and_extras(self):
        self.fp.write_text(json.dumps({"model": "qwen-plus", "label": "x", "batch_cap": 80,
                                       "max_tokens_per_row": 90, "enable_thinking": False}),
                        encoding="utf-8")
        self.assertEqual(R._match_model(), "qwen-plus")
        self.assertEqual(R._match_opt("batch_cap", 120), 80)
        self.assertEqual(R._match_opt("tok_per_row", 120), 120)   # profile 里没写短名 → 回退默认
        self.assertEqual(R._match_extra(), {"enable_thinking": False})  # 控制键不外注入 body

    def test_config_chain_and_alias(self):
        R._cfg.block = lambda t: {"model": None, "max_tokens_per_row": 90} if t == "match" else {}
        self.assertEqual(R._match_model(), "qwen-plus")            # 项目文件无 model → 取档案生效项
        self.assertEqual(R._match_opt("tok_per_row", 120), 90)     # 长名 max_tokens_per_row 互认
        R._cfg.block = lambda t: {}
        self.assertEqual(R._match_model(), "qwen-plus")            # 档案优先于 config
        self.assertEqual(R._match_opt("batch_cap", 120), 120)

    def test_broken_profile_falls_back(self):
        self.fp.write_text("{坏json", encoding="utf-8")
        self.assertEqual(R._match_model(), "qwen-plus")            # 坏文件 → 退回档案
        self.assertEqual(R._match_extra(), {})

    def test_no_profile_yields_empty_not_a_hardcoded_default(self):
        """没有可用档案时返回空，由调用方报错——静默兜底会让界面显示与实际不一致。"""
        self._profiles()
        self.assertEqual(R._match_model(), "")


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
