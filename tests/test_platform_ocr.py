from pathlib import Path

import pytest

from film_narrator.studio import platform_tasks as tasks
from film_narrator.studio.videocr_backend import bounds, stamp


def test_region_and_clock():
    assert bounds("10,70,80,30", 1000, 500) == (100, 350, 900, 500)
    assert stamp(3599.9999) == "01:00:00,000"
    assert tasks.SAMPLE_SECONDS == 0.3
    with pytest.raises(ValueError):
        bounds("0,0,0,10", 1000, 500)


def test_stop_windows_tree(monkeypatch):
    calls = []
    monkeypatch.setattr(tasks, "WINDOWS", True)
    monkeypatch.setattr(tasks.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    tasks.stop_tree(123)
    assert calls == [["taskkill", "/PID", "123", "/T", "/F"]]


def test_fixed_interval(monkeypatch):
    from film_narrator.studio import upstream

    assert upstream.UP_DIR == Path(__file__).resolve().parents[1] / "第三方" / "Video-Subtitle-OCR"
    fields = {}
    monkeypatch.setattr(upstream, "ensure", lambda: True)
    monkeypatch.setattr(upstream, "ensure_lightocr", lambda: True)

    def submit(data, *args):
        fields.update(data)
        return {"id": "mock"}

    monkeypatch.setattr(upstream, "_multipart", submit)
    upstream.submit("test.mp4", "0,50,100,50", sample=tasks.SAMPLE_SECONDS)
    assert fields["fps"] == 3.3333
    assert fields["crop_y"] == 0.5
