"""plot 生成参数档案（<task>.json 仅剩这一个用途）与旧文本档案的迁移读取。

文本任务的模型清单已收进 config.toml，见 tests/test_model_registry.py。"""

import json
import os

import pytest

from film_narrator.studio import model_settings as settings


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    return dict(task="plot", model=settings.PLOT_MODEL, base="https://example.org/v1", key="dummy")


def test_local_storage(profile):
    settings.save(dict(profile, task="plot"))
    if os.name != "nt":
        assert settings.path("plot").stat().st_mode & 0o777 == 0o600
    settings.save(dict(profile, frames=50))
    plot = settings.read("plot")
    assert plot["frames"] == 50 and "key" not in plot and "base" not in plot
    settings.save(dict(task="plot", reset=True))
    assert not settings.read("plot")


@pytest.mark.parametrize(
    "bad",
    [
        {"model": "other-model"},
        {"frames": 0},
        {"units": -1},
        {"concurrency": True},
        {"thinking": "unknown"},
        {"task": "../invalid"},
    ],
)
def test_invalid(profile, bad):
    with pytest.raises(ValueError):
        settings.save(dict(profile, **bad))


def test_text_tasks_are_no_longer_stored_here(profile):
    """模型清单的唯一存储在 config.toml，这里再写就该报错，不能留第二条路径。"""
    for task in settings.TEXT_TASKS:
        with pytest.raises(ValueError):
            settings.save(dict(profile, task=task, model="custom"))


def test_resume_and_windows(profile):
    settings.save(dict(profile, frames=50, units=12))
    p = settings.read("plot")
    assert settings.window_args(p) == [
        "--min-frames", "50", "--max-frames", "50", "--max-units", "12",
    ]
    assert settings.fingerprint(p) == settings.fingerprint(dict(p, concurrency=2, key="changed"))
    for field in ("frames", "units", "model", "base", "output", "thinking"):
        assert settings.fingerprint(p) != settings.fingerprint(dict(p, **{field: "changed"}))


@pytest.mark.parametrize("mode", ["default", "off", "low", "medium", "high", "budget"])
def test_generation_args(profile, mode):
    settings.save(dict(profile, thinking=mode))
    args = settings.generation_args(dict(settings.read("plot"), base=profile["base"]))
    assert "dummy" not in args
    assert args[args.index("--thinking-budget") + 1] == ("8192" if mode == "budget" else "0")
    assert ("--no-thinking" in args) == (mode == "off")
    assert ("--reasoning-effort" in args) == (mode in ("low", "medium", "high"))


# ── 旧文本档案：只为迁移而读，形状要兼容 ──────────────────────────────────
def test_legacy_rows_normalizes_multi_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    rows = [{"id": "p1", "label": "a-pro", "model": "a-pro",
             "base": "https://api.example.org/v1", "key": "k1"},
            {"id": "p2", "label": "B 旗舰", "model": "b-max",
             "base": "https://api.example.org/v1", "key": ""}]
    (tmp_path / "narration.json").write_text(
        json.dumps({"v": 1, "active": "p2", "profiles": rows}), encoding="utf-8")
    got = settings.legacy_rows("narration")
    assert [r["model"] for r in got] == ["a-pro", "b-max"]
    assert got[0]["key"] == "k1"
    assert settings._load("narration")["active"] == "p2"


def test_legacy_rows_accepts_single_profile_format(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    legacy = {"model": "legacy", "base": "https://l.example/v1", "key": "kl"}
    (tmp_path / "cast.json").write_text(json.dumps(legacy), encoding="utf-8")
    got = settings.legacy_rows("cast")
    assert [r["model"] for r in got] == ["legacy"] and got[0]["label"] == "legacy"


def test_legacy_rows_tolerates_broken_file(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    (tmp_path / "cast.json").write_text("{坏json", encoding="utf-8")
    assert settings.legacy_rows("cast") == []
    assert settings.corrupt("cast") is True
