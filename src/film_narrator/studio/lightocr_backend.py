"""Read sampled, cropped frames via the local LightOCR Node binding."""

import base64
import json
import subprocess
import sys
from pathlib import Path

from platform_tasks import SAMPLE_SECONDS
from videocr_backend import bounds, stamp


def recognize(video, roi, start, end, output):
    import av
    import cv2

    worker = Path(__file__).with_name("lightocr") / "read.mjs"
    rows = []
    with (
        av.open(video) as source,
        subprocess.Popen(
            ["node", str(worker)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as proc,
    ):
        stream = source.streams.video[0]
        origin = stream.start_time or 0
        limit = (
            end
            or float((stream.duration or 0) * stream.time_base)
            or (source.duration or 0) / av.time_base
        )
        if start:
            source.seek(origin + int(start / stream.time_base), stream=stream)
        count, last, deadline = 0, "", start
        for frame in source.decode(stream):
            if frame.pts is None:
                continue
            t = float((frame.pts - origin) * stream.time_base)
            if end and t >= end:
                break
            if t + 1e-6 < deadline:
                continue
            deadline = start + (int((t - start + 1e-6) / SAMPLE_SECONDS) + 1) * SAMPLE_SECONDS
            x, y, r, b = bounds(roi, frame.width, frame.height)
            crop = frame.to_ndarray(format="bgr24")[y:b, x:r]
            ok, image = cv2.imencode(".png", crop)
            if not ok:
                raise RuntimeError("字幕区域编码失败")
            proc.stdin.write(base64.b64encode(image).decode() + "\n")
            proc.stdin.flush()
            reply = proc.stdout.readline()
            if not reply:
                raise RuntimeError("LightOCR 未启动，请运行 film-narrator setup ocr")
            text = json.loads(reply).strip()
            stop = min(limit or deadline, deadline)
            if text and text == last:
                rows[-1][1] = stop
            elif text:
                rows.append([t, stop, text])
            last = text
            count += 1
            if count % 5 == 1:
                pct = min(99, int(100 * (t - start) / (limit - start))) if limit > start else 0
                print(json.dumps(dict(pct=pct, samples=count, cues=len(rows))), flush=True)
        proc.stdin.close()
        if proc.wait():
            raise RuntimeError("LightOCR 异常退出")
    if not rows:
        raise RuntimeError("未识别到文字，请检查区域和起止时间")
    output.write_text(
        "\n".join(
            f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n" for i, (a, b, text) in enumerate(rows, 1)
        ),
        encoding="utf-8",
    )
    print(json.dumps(dict(samples=count, cues=len(rows))))


if __name__ == "__main__":
    video, roi, start, end, output = sys.argv[1:]
    recognize(video, roi, float(start), float(end), Path(output))
