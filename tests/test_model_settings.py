import json
import os

import pytest

from film_narrator.studio import model_settings as settings


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    return dict(task="plot", model=settings.PLOT_MODEL, base="https://example.org/v1", key="dummy")


def test_local_storage(profile):
    for task in settings.TASKS:
        settings.save(
            dict(profile, task=task, model=settings.PLOT_MODEL if task == "plot" else "custom")
        )
        if os.name != "nt":
            assert settings.path(task).stat().st_mode & 0o777 == 0o600
        assert "dummy" not in json.dumps(settings.public())
    settings.save(dict(profile, frames=50))
    plot = settings.read("plot")
    assert plot["frames"] == 50 and "key" not in plot and "base" not in plot
    with pytest.raises(ValueError):
        settings.save(dict(profile, task="cast", key="", base="https://other.example/v1"))
    settings.save(dict(task="plot", reset=True))
    assert not settings.read("plot")
    assert settings.read("cast")["model"] == "custom"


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


@pytest.mark.parametrize(
    "base",
    ["http://example.org", "https://user@example.org", "https://example.org/v1?secret=value"],
)
def test_invalid_text_task_base(profile, base):
    with pytest.raises(ValueError):
        settings.save(dict(profile, task="cast", base=base))


def test_resume_and_windows(profile):
    settings.save(dict(profile, frames=50, units=12))
    p = settings.read("plot")
    assert settings.window_args(p) == [
        "--min-frames",
        "50",
        "--max-frames",
        "50",
        "--max-units",
        "12",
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


# ── 文本任务：多模型档案（用户在网页里配了什么就显示什么）───────────────────
def test_text_profiles_are_a_list(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    base = "https://api.example.org/v1"
    add = {"task": "narration", "action": "add", "base": base}
    settings.save(dict(add, model="a-pro", key="k1"))
    settings.save(dict(add, model="b-max", key="k2", label="B 旗舰"))
    active, rows = settings.options("narration")
    assert [r["model"] for r in rows] == ["a-pro", "b-max"]
    assert active == rows[1]["id"] and rows[1]["label"] == "B 旗舰"
    assert settings.read("narration")["model"] == "b-max"
    blob = json.dumps(settings.public())
    assert "k1" not in blob and "k2" not in blob and "key" not in blob
    assert settings.has("narration", rows[0]["id"]) and not settings.has("narration", "nope")

    settings.save({"task": "narration", "action": "select", "id": rows[0]["id"]})
    assert settings.read("narration")["model"] == "a-pro"
    with pytest.raises(ValueError):
        settings.save({"task": "narration", "action": "select", "id": "missing"})

    settings.save({"task": "narration", "action": "remove", "id": rows[0]["id"]})
    assert settings.read("narration")["model"] == "b-max"
    settings.save({"task": "narration", "action": "remove", "id": rows[1]["id"]})
    assert settings.read("narration") == {} and settings.options("narration")[1] == []


def test_text_profile_same_model_and_base_updates_key(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    body = {"task": "match", "action": "add", "model": "m", "base": "https://a.example/v1"}
    settings.save(dict(body, key="old"))
    settings.save(dict(body, key="new"))
    _, rows = settings.options("match")
    assert len(rows) == 1
    assert settings.resolve("match", rows[0]["id"])["key"] == "new"
    settings.save(dict(body, key=""))
    assert settings.resolve("match", rows[0]["id"])["key"] == "new"


def test_text_profile_legacy_format(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    legacy = {"model": "legacy", "base": "https://l.example/v1", "key": "kl"}
    (tmp_path / "cast.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert settings.read("cast")["model"] == "legacy"
    assert settings.options("cast")[1][0]["label"] == "legacy"


def test_text_profile_rejects_bad_input(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "HOME", tmp_path)
    good = {"task": "cast", "action": "add", "model": "m",
            "base": "https://a.example/v1", "key": "k"}
    for bad in ({"key": ""}, {"model": ""}, {"base": "https://a.example/v1/chat/completions"},
                {"base": "https://user:pw@a.example/v1"}, {"action": "nope"}):
        with pytest.raises(ValueError):
            settings.save(dict(good, **bad))
    for n in range(settings.MAX_PROFILES):
        settings.save(dict(good, model=f"m{n}"))
    with pytest.raises(ValueError):
        settings.save(dict(good, model="overflow"))


def test_text_profile_active_semantics(tmp_path, monkeypatch):
    """active 写空串＝用回内置默认；缺字段或 id 失效才回落到第一个档案。"""
    monkeypatch.setattr(settings, "HOME", tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    row = {"model": "m", "base": "https://a.example/v1", "key": "k"}
    pid = settings._pid("m", "https://a.example/v1")
    for active, want in (("", ""), ("stale-id", pid), (None, pid), (pid, pid)):
        doc = {"profiles": [dict(row, id=pid)]}
        if active is not None:
            doc["active"] = active
        (tmp_path / "cast.json").write_text(json.dumps(doc), encoding="utf-8")
        assert settings.options("cast")[0] == want, active
