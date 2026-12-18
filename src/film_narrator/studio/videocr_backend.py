"""Windows OCR worker. Keep videocr's frame filtering and subtitle grouping,
but use source PTS for variable-rate videos and crop before recognition.
"""

import json
import os
import shutil
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def bounds(roi, width, height):
    x, y, w, h = (float(v) / 100 for v in roi.split(","))
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1):
        raise ValueError("请重新框选识别区域")
    return (
        int(x * width),
        int(y * height),
        min(width, round((x + w) * width)),
        min(height, round((y + h) * height)),
    )


def normalize_tsv(data):
    # Tesseract 5 returns decimal confidence. videocr 0.1.6 expects integers.
    rows = data.splitlines()
    for i in range(1, len(rows)):
        row = rows[i].split("\t", 11)
        if len(row) == 12:
            row[10] = str(int(float(row[10])))
            rows[i] = "\t".join(row)
    return "\n".join(rows)


def stamp(seconds):
    h, rem = divmod(round(seconds * 1000), 3600000)
    m, rem = divmod(rem, 60000)
    sec, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{sec:02},{ms:03}"


def recognize(video, roi, start, end):
    import av
    import pytesseract
    from videocr.models import PredictedFrame
    from videocr.video import Video

    lang = os.getenv("VIDEOCR_LANG", "chi_sim+eng")
    missing = set(lang.split("+")) - set(pytesseract.get_languages())
    if missing:
        raise RuntimeError("Tesseract 缺少语言包 " + ", ".join(sorted(missing)))
    workers = min(4, os.cpu_count() or 1)
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    times, predictions = [], []
    pending = deque()

    def read_frame():
        predictions.append(
            PredictedFrame(len(predictions), normalize_tsv(pending.popleft().result()), 65)
        )

    with av.open(video) as source, ThreadPoolExecutor(max_workers=workers) as pool:
        stream = source.streams.video[0]
        origin = stream.start_time or 0
        fps = float(stream.average_rate or 25)
        duration = (
            float((stream.duration or 0) * stream.time_base)
            or (source.duration or 0) / av.time_base
        )
        limit = end or duration
        if start:
            source.seek(origin + int(start / stream.time_base), stream=stream)
        last_pct = -1
        for frame in source.decode(stream):
            if frame.pts is None:
                continue
            t = float((frame.pts - origin) * stream.time_base)
            if t < start:
                continue
            if end and t >= end:
                break
            x, y, r, b = bounds(roi, frame.width, frame.height)
            crop = frame.to_ndarray(format="rgb24")[y:b, x:r].copy()
            times.append(t)
            pending.append(pool.submit(pytesseract.image_to_data, crop, lang=lang, timeout=45))
            if len(pending) >= workers * 2:
                read_frame()
            pct = min(99, int(100 * (t - start) / (limit - start))) if limit > start else 0
            if pct != last_pct:
                print(json.dumps({"pct": pct, "samples": len(predictions)}), flush=True)
                last_pct = pct
        while pending:
            read_frame()
    if not times:
        raise ValueError("选定范围没有可识别的画面")
    times.append(min(end or float("inf"), times[-1] + 1 / fps))

    # videocr normally reads the entire clip via OpenCV, losing variable frame times.
    class Timeline(Video):
        def __init__(self):
            self.fps = fps
            self.pred_frames = predictions

    timeline = Timeline()
    timeline._generate_subtitles(90)
    rows = []
    for sub in timeline.pred_subs:
        a, b = times[sub.index_start], times[sub.index_end + 1]
        rows.append(f"{len(rows) + 1}\n{stamp(a)} --> {stamp(b)}\n{sub.text}\n")
    if not rows:
        raise RuntimeError("未识别到文字，请检查框选区域、时间范围和语言包")
    return "\n".join(rows), len(rows), len(predictions)


if __name__ == "__main__":
    try:
        if not shutil.which("tesseract"):
            raise RuntimeError("请安装 Tesseract 并加入 PATH，或直接上传 SRT")
        video, roi, start, end, output = sys.argv[1:]
        text, count, samples = recognize(video, roi, float(start), float(end))
        Path(output).write_text(text, encoding="utf-8")
        print(json.dumps({"cues": count, "samples": samples}))
    except ImportError as exc:
        sys.exit(f'缺少 {exc.name}，请运行 python -m pip install -e ".[pipeline,ocr-windows]"')
    except Exception as exc:
        sys.exit(str(exc))
