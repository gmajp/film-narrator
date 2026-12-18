import os
import sys
from pathlib import Path

import pytest

from film_narrator.studio import platform_tasks as tasks
from film_narrator.studio.videocr_backend import bounds, normalize_tsv, stamp


def test_region_and_clock():
    assert bounds("10,70,80,30", 1000, 500) == (100, 350, 900, 500)
    assert stamp(3599.9999) == "01:00:00,000"
    assert tasks.SAMPLE_SECONDS == 0.3
    with pytest.raises(ValueError):
        bounds("0,0,0,10", 1000, 500)


def test_tesseract5():
    row = "header\n" + "1\t" * 10 + "95.234\t字幕"
    assert normalize_tsv(row).endswith("\t95\t字幕")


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


@pytest.mark.skipif(os.getenv("RUN_VIDEOCR_TEST") != "1", reason="requires Tesseract + eng")
def test_videocr_worker(tmp_path, monkeypatch):
    import cv2
    import numpy as np

    monkeypatch.setenv("VIDEOCR_LANG", "eng")
    video = str(tmp_path / "clip.avi")
    writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*"MJPG"), 10, (640, 360))
    assert writer.isOpened()
    frame = np.full((360, 640, 3), 255, np.uint8)
    cv2.putText(frame, "HELLO WORLD", (75, 288), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4)
    for _ in range(24):
        writer.write(frame)
    writer.release()
    state = {"log": [], "cues": 0}
    output = tmp_path / "字幕.srt"
    tasks.run_videocr(sys.executable, video, "0,50,100,50", 1, 2, output, state)
    assert state["samples"] == 10
    assert "00:00:01,000 --> 00:00:02,000\nHELLO WORLD" in output.read_text(encoding="utf-8")
