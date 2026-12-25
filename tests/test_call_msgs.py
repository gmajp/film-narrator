"""call_msgs 契约测试:SSE解析/usage累计/空回复重试/HTTP退避/stop掐流。全 mock,零网络。"""
import json
import pathlib
import tempfile
import unittest
import urllib.error
from unittest import mock

from film_narrator.core import config as CFG
from film_narrator.synthesis.editor import routes as R


def sse(*objs):
    return [b"data: " + json.dumps(o).encode() + b"\n\n" for o in objs] + [b"data: [DONE]\n\n"]


class _Resp:
    """可迭代 SSE 行的假响应(with+for 协议齐备)。lines 为 bytes 列表。"""
    def __init__(self, lines): self._lines = list(lines)
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def __iter__(self): return iter(self._lines)


class _GenResp(_Resp):
    """迭代过程中可注入副作用(模拟 stop)。"""
    def __init__(self, gen): self._gen = gen
    def __iter__(self): return self._gen


class Base(unittest.TestCase):
    def setUp(self):
        from film_narrator.studio import model_settings as MS
        self._MS = MS
        self._old = (R.SESS, R.job, R.keysrc, R.MATCH_MODEL_FP, MS.HOME)
        R.SESS = {"res": {}, "texts": {},
                  "usage": {"calls": 0, "prompt": 0, "cached": 0, "compl": 0}}
        R.job = {}
        R.keysrc = mock.Mock(key=mock.Mock(return_value="testkey"))
        self.tmp = tempfile.TemporaryDirectory()
        home = pathlib.Path(self.tmp.name)
        R.MATCH_MODEL_FP = home / "matching_model.json"
        R.MATCH_MODEL_FP.write_text('{"model":"test-model"}', encoding="utf-8")
        # 端点与密钥来自唯一的存储 config.toml：测试环境必须自带一份，
        # 否则会读到开发者机器上的真实配置——本机有 key 就通过、CI 就失败。
        self._CFG = CFG
        self._old_cfg = CFG.CONFIG_PATH
        CFG.CONFIG_PATH = home / "config.toml"
        self._config('[[models]]\nmodel = "test-model"\n'
                     'base_url = "https://example.test/v1"\napi_key = "testkey"\n'
                     '[match]\nmodel = "test-model"\n')
        self.p_sleep = mock.patch("time.sleep")
        self.p_sleep.start()

    def _config(self, text):
        CFG.CONFIG_PATH.write_text(text, encoding="utf-8")
        CFG._cache.update(sig=None, data={}, error="")

    def tearDown(self):
        self.p_sleep.stop()
        R.SESS, R.job, R.keysrc, R.MATCH_MODEL_FP, self._MS.HOME = self._old
        self._CFG.CONFIG_PATH = self._old_cfg
        self._CFG._cache.update(sig=None, data={}, error="")
        self.tmp.cleanup()

    def _urlopen(self, seq):
        """seq 每项: dict 列表(自动组 SSE) 或 Exception(抛出)"""
        calls = []
        def fake(req, timeout=None):
            calls.append(json.loads(req.data))
            item = seq[min(len(calls) - 1, len(seq) - 1)]
            if isinstance(item, Exception):
                raise item
            return _Resp(sse(*item))
        return fake, calls


class CallMsgsTest(Base):
    def test_success_parses_sse_and_counts_usage(self):
        objs = [{"choices": [{"delta": {"content": "1|句|g=9\n"}}]},
                {"choices": [{"delta": {"reasoning_content": "思考不该计入正文"}}]},
                {"choices": [], "usage": {"prompt_tokens": 137000, "completion_tokens": 2600,
                                          "prompt_tokens_details": {"cached_tokens": 131072}}}]
        fake, calls = self._urlopen([objs])
        with mock.patch("urllib.request.urlopen", fake):
            out = R.call_msgs([{"role": "user", "content": "x"}], maxtok=7200)
        self.assertEqual(out, "1|句|g=9\n")                     # reasoning 不进正文
        self.assertEqual(calls[0]["model"], "test-model")
        self.assertEqual(calls[0]["max_tokens"], 7200)
        self.assertEqual(R.SESS["usage"],
                       {"calls": 1, "prompt": 137000, "cached": 131072, "compl": 2600})

    def test_empty_reply_retries_then_raises(self):
        fake, calls = self._urlopen([[{"choices": [{"delta": {"reasoning_content": "嗯"}}],
                                       "usage": {"prompt_tokens": 1, "completion_tokens": 1}}]])
        with mock.patch("urllib.request.urlopen", fake):
            with self.assertRaises(RuntimeError) as cm:
                R.call_msgs([{"role": "user", "content": "x"}])
        self.assertIn("LLM调用失败", str(cm.exception))
        self.assertEqual(len(calls), 3)                          # 恰好3次,不多烧
        self.assertEqual(R.SESS["usage"]["calls"], 0)            # 失败不计 usage

    def test_http_error_backoff_then_success(self):
        ok = [{"choices": [{"delta": {"content": "done"}}]},
              {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}]
        fake, calls = self._urlopen([urllib.error.HTTPError("u", 429, "throttle", None, None), ok])
        with mock.patch("urllib.request.urlopen", fake):
            self.assertEqual(R.call_msgs([{"role": "user", "content": "x"}]), "done")
        self.assertEqual(len(calls), 2)

    def test_stop_returns_partial(self):
        def gen():
            payload = {"choices": [{"delta": {"content": "1|a|g=1\n2|b|g=2\n"}}]}
            yield b"data: " + json.dumps(payload).encode() + b"\n\n"
            R.job["stop"] = True
            yield b"data: [DONE]\n\n"
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: _GenResp(gen())):
            out = R.call_msgs([{"role": "user", "content": "x"}], prog=(0, 5))
        self.assertIn("1|a|g=1", out)                            # 已收部分仍交回

    def test_missing_key_raises_before_network(self):
        """档案没带 key、环境变量与 config 也取不到时，必须在发请求前失败。"""
        self._config('[[models]]\nmodel = "test-model"\n'
                     'base_url = "https://example.test/v1"\n'
                     '[match]\nmodel = "test-model"\n')
        R.keysrc = mock.Mock(key=mock.Mock(return_value=""))
        with mock.patch("film_narrator.core.secrets.key_for_base", return_value=""), \
             mock.patch("urllib.request.urlopen") as u:
            with self.assertRaises(RuntimeError):
                R.call_msgs([{"role": "user", "content": "x"}])
            u.assert_not_called()

    def test_unregistered_model_raises_before_network(self):
        """项目覆盖里写了个没登记的模型名：不得静默打到某个默认端点。"""
        R.MATCH_MODEL_FP.write_text('{"model":"ghost-model"}', encoding="utf-8")
        with mock.patch("urllib.request.urlopen") as u:
            with self.assertRaises(RuntimeError) as cm:
                R.call_msgs([{"role": "user", "content": "x"}])
            u.assert_not_called()
        self.assertIn("ghost-model", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
