"""core.secrets 的单测：env 命中 / 文件读取 / 缺失 / 脱敏。"""
from film_narrator.core import secrets


def test_key_from_env(monkeypatch):
    monkeypatch.setenv("FN_TEST_KEY", "hello123")
    assert secrets.key("FN_TEST_KEY") == "hello123"


def test_key_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("FN_ABSENT", raising=False)
    monkeypatch.setattr(secrets, "SECRETS", tmp_path / "nope.env")
    monkeypatch.setattr(secrets, "_cache", {})
    assert secrets.key("FN_ABSENT") == ""


def test_key_from_file(monkeypatch, tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text("# comment\nFOO_KEY=bar42\n", encoding="utf-8")
    monkeypatch.delenv("FOO_KEY", raising=False)
    monkeypatch.setattr(secrets, "SECRETS", f)
    monkeypatch.setattr(secrets, "_cache", {})
    assert secrets.key("FOO_KEY") == "bar42"


def test_masked_empty(monkeypatch):
    monkeypatch.delenv("FN_NONE", raising=False)
    monkeypatch.setattr(secrets, "_cache", {})
    assert secrets.masked("FN_NONE") == "(空)"


def test_masked_long(monkeypatch):
    monkeypatch.setenv("FN_LONG", "sk-" + "x" * 30)
    out = secrets.masked("FN_LONG")
    assert "…" in out and not out.endswith("x" * 30)
