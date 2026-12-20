"""core.secrets 的单测：env 命中 / config.toml 兜底 / 缺失 / 脱敏。"""
from film_narrator.core import config, secrets


def test_key_from_env(monkeypatch):
    monkeypatch.setenv("FN_TEST_KEY", "hello123")
    assert secrets.key("FN_TEST_KEY") == "hello123"


def test_key_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("FN_ABSENT", raising=False)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "absent.toml")
    config._cache.update(sig=None, data={}, error="")
    assert secrets.key("FN_ABSENT") == ""


def test_key_from_config(monkeypatch, tmp_path):
    # config.toml 的 [providers.*] 应被 secrets.key 读取（env 之后兜底）
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.dashscope]\napi_key = "cfg-val-1234"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    config._cache.update(sig=None, data={}, error="")
    assert secrets.key("DASHSCOPE_API_KEY") == "cfg-val-1234"


def test_env_overrides_config(monkeypatch, tmp_path):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "env-wins")
    cfg = tmp_path / "config.toml"
    cfg.write_text('[providers.dashscope]\napi_key = "cfg-loses"\n', encoding="utf-8")
    monkeypatch.setattr(config, "CONFIG_PATH", cfg)
    config._cache.update(sig=None, data={}, error="")
    assert secrets.key("DASHSCOPE_API_KEY") == "env-wins"


def test_masked_empty(monkeypatch, tmp_path):
    monkeypatch.delenv("FN_NONE", raising=False)
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "absent.toml")
    config._cache.update(sig=None, data={}, error="")
    assert secrets.masked("FN_NONE") == "(空)"


def test_masked_long(monkeypatch):
    monkeypatch.setenv("FN_LONG", "sk-" + "x" * 30)
    out = secrets.masked("FN_LONG")
    assert "…" in out and not out.endswith("x" * 30)
