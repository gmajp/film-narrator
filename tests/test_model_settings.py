import json
import os
from pathlib import Path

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


def test_mimo_plot_profile():
    p = {
        "model": settings.MIMO_MODEL,
        "base": "https://api.xiaomimimo.com/v1",
        "thinking": "default",
        "frames": 170,
        "units": 100,
        "output": 32000,
        "concurrency": 6,
        "budget": 8192,
    }
    args = settings.generation_args(p)
    assert args[args.index("--model") + 1] == settings.MIMO_MODEL
    assert settings.window_args(p)[0] == "--min-frames"


def test_mimo_request_shapes_payload():
    """单元加载脚本模块（stub 掉 requests），验证 MiMo 请求整形是纯函数。"""
    import importlib.util
    import sys
    import types

    sys.modules.setdefault("requests", types.ModuleType("requests"))
    path = Path(__file__).resolve().parents[1] / (
        "src/film_narrator/scriptgen/pipeline/generate_plot.py"
    )
    spec = importlib.util.spec_from_file_location("generate_plot_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    content = [
        {"type": "text", "text": "F1 t=1.2"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"},
         "max_pixels": 128000},
        {"type": "input_audio", "input_audio": {"data": "data:audio/mp3;base64,BBB",
         "format": "mp3"}},
    ]
    body = {"model": mod.MIMO_MODEL, "messages": [{"role": "user", "content": content}],
            "max_tokens": 32000, "temperature": 0, "stream": True,
            "stream_options": {"include_usage": True}}
    headers, shaped = mod.mimo_request("sk-mimo", body, content)

    assert headers == {"api-key": "sk-mimo", "Content-Type": "application/json"}
    assert "max_tokens" not in shaped and shaped["max_completion_tokens"] == 32000
    assert "temperature" not in shaped and "stream_options" not in shaped
    assert shaped["stream"] is True
    assert body["messages"][0] is not shaped["messages"][0]
    assert body["messages"][0]["content"] is content  # 原对象不被改写
    parts = shaped["messages"][-1]["content"]
    assert parts[0] == {"type": "text", "text": "F1 t=1.2"}
    assert parts[1] == {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}}
    assert parts[2] == {"type": "input_audio", "input_audio": {"data": "data:audio/mp3;base64,BBB"}}


@pytest.mark.parametrize(
    "bad",
    [
        {"model": settings.MIMO_MODEL, "thinking": "budget"},
        {"model": settings.MIMO_MODEL, "thinking": "high"},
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
