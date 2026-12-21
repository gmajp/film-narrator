# -*- coding: utf-8 -*-
"""真实解码 PTS 表。

为什么需要它：上游原本用 `ffmpeg -vf fps=R` 抽帧，时间戳是
`(frame_index-1)/fps` —— 一条均匀网格。对本项目这类 VFR / 被变速过的源，
网格既会漂（实测与真实帧时间差最大 0.02s），也可能让一条只在两格之间出现的
短字幕根本没被采样到。这里改成【按真实 PTS 选帧、按真实 PTS 记时间】。

策略与本项目原实现一致：packet 级 PTS 优先（ffprobe，快），失败退回解码级；
结果按 (路径, 大小, mtime) 指纹缓存到视频旁的 .pts_cache/。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path


def _cache_path(video: Path) -> Path:
    st = video.stat()
    key = hashlib.sha1(("%s|%d|%d" % (str(video.resolve()), st.st_size, int(st.st_mtime))).encode()).hexdigest()[:16]
    return video.parent / ".pts_cache" / (key + ".json")


def _ffprobe_pts(video: Path):
    """packet 级 PTS：只读时间戳不解码，108 分钟约 5~8 秒。"""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True).stdout
    pts = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            pts.append(float(line))
        except ValueError:
            pass
    return pts


def _decoded_pts(video: Path):
    import cv2
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return []
    pts = []
    while True:
        t = cap.get(cv2.CAP_PROP_POS_MSEC)
        if not cap.grab():
            break
        pts.append(t / 1000.0)
    cap.release()
    return pts


def build_pts_table(video: Path):
    """返回该视频每一帧的真实 PTS（秒，升序）。带磁盘缓存。"""
    video = Path(video)
    cp = _cache_path(video)
    try:
        if cp.exists():
            d = json.loads(cp.read_text(encoding="utf-8"))
            if d.get("n") and len(d["n"]) > 1:
                return [float(x) for x in d["n"]]
    except Exception:
        pass
    pts = _ffprobe_pts(video)
    src = "packet"
    if len(pts) < 2:
        pts = _decoded_pts(video)
        src = "frame"
    pts = sorted(p for p in pts if p is not None)
    if len(pts) > 1:
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"n": pts, "src": src}), encoding="utf-8")
        except Exception:
            pass
    return pts
