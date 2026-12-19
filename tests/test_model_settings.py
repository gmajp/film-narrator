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
