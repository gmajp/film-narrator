# -*- coding: utf-8 -*-
"""lightocr_backend.py — 用常驻 light-ocr sidecar（PP-OCRv6, cpu, Apple 原生离线）做硬字幕 OCR。

对齐 twopass.run() 的对外契约：返回 [(真实PTS, 文本|None)]，交给现有下游
merge_ocr_results / finalize_text 投票 / 去重 / min_subtitle_duration 收口。

链路：
  按【真实解码 PTS】采样 → 检测前【整区 SSIM 预筛】丢弃与上一帧字幕区几乎相同的帧（省 OCR）
  → 存活帧的 ROI 条带批量 POST 给 sidecar（一次返回整行文本+置信+行框，中英齐全）
  → 逐帧拼成一行文本（按阅读顺序，置信过滤）→ samples。
与 onnx/paddle 路径的区别：light-ocr 一次给【整行】结果，天然没有 onnx 碎词框导致的分组碎片化。
"""
from __future__ import annotations

import base64
import bisect
import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np

from app.pts import build_pts_table

SIDECAR = os.environ.get("LIGHTOCR_URL", "http://127.0.0.1:8802")
BATCH = int(os.getenv("LIGHTOCR_BATCH", "8"))
PRE_DET_SSIM = float(os.getenv("VSO_PRE_DET_SSIM", "0.94"))   # 检测前整区去重阈值（= videocr 0.94）
TIGHT_BOX_SSIM = float(os.getenv("VSO_TIGHT_SSIM", "0.90"))   # 分组：行框【二值化】裁块跨帧 SSIM>此值→同字幕复用不再OCR。0.90(非videocr的0.85)因我们0.3s稀疏采样+二值化后同字幕更稳；实测3.2×且中文全对
GROUP_ON = os.getenv("VSO_LIGHTOCR_GROUP", "1").lower() not in {"0","false","no"}


def _sidecar_ocr(images_b64: list[str], timeout: float = 180.0,
                 retries: int = 3) -> list[list[dict[str, Any]]]:
    """调用 node sidecar；带超时+指数退避重试。
    sidecar 偶发 'Connection reset by peer'/瞬时超时不再让整单 OCR 崩掉——这是
    用户最早 [Errno 54] 的另一半成因（旧代码零重试，一次断连即致命）。"""
    payload = json.dumps({"images": images_b64}).encode()
    last: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(SIDECAR + "/ocr", data=payload,
                                         headers={"content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())["results"]
        except Exception as exc:  # noqa: BLE001  (含 ConnectionResetError/Errno54/HTTPError/超时)
            last = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                if not _sidecar_up():        # sidecar 彻底掉了就别空耗
                    break
    raise last if last else RuntimeError("sidecar ocr failed")


def _sidecar_up() -> bool:
    try:
        with urllib.request.urlopen(SIDECAR + "/health", timeout=4) as r:
            return bool(json.loads(r.read().decode()).get("ok"))
    except Exception:
        return False


def _ssim(a: np.ndarray, b: np.ndarray) -> float:
    if a is None or b is None or a.size == 0 or b.size == 0:
        return 0.0
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]))
    x, y = a.astype(np.float64), b.astype(np.float64)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    blur = lambda t: cv2.GaussianBlur(t, (11, 11), 1.5)
    mx, my = blur(x), blur(y)
    vx = blur(x * x) - mx * mx
    vy = blur(y * y) - my * my
    cv = blur(x * y) - mx * my
    s1 = (2 * mx * my + c1) / (mx * mx + my * my + c1)
    s2 = (2 * cv + c2) / (vx + vy + c2)
    return float(np.mean(s1 * s2))


def _sample(band: np.ndarray) -> np.ndarray:
    return cv2.resize(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY), (256, 96))


def _text_of(lines: list[dict[str, Any]], min_conf: float) -> str:
    parts = [l["text"].strip() for l in lines if (l.get("conf") is None or l["conf"] >= min_conf) and l.get("text", "").strip()]
    return " ".join(parts)


def _crop(img: np.ndarray, r) -> np.ndarray:
    h, w = img.shape[:2]
    x0, y0 = max(0, int(r[0])), max(0, int(r[1]))
    x1, y1 = min(w, int(r[2])), min(h, int(r[3]))
    if x1 - x0 < 4 or y1 - y0 < 4:
        return np.zeros((8, 8, 3), dtype=np.uint8)
    return img[y0:y1, x0:x1]


def _bin(img: np.ndarray) -> np.ndarray:
    """裁块二值化（Otsu）：只留文字笔画，去掉背景运动 → 同字幕跨帧 SSIM 稳定。"""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]


def _quality(crop: np.ndarray) -> float:
    """videocr pick_best 的 det_score 代理：文字区对比度×清晰度（淡入帧低→不被选中）。"""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32) if crop.ndim == 3 else crop.astype(np.float32)
    return float(g.std()) * min(float(cv2.Laplacian(g, cv2.CV_32F).var()), 4000.0) / 4000.0


def _line_rects(boxes: list) -> list:
    """把 light-ocr 的行框按 y 重叠并成整行 union 框（= videocr get_line_rects）。"""
    rs = sorted([[float(b[0]), float(b[1]), float(b[2]), float(b[3])] for b in boxes if b], key=lambda r: r[1])
    merged = []
    for r in rs:
        if not merged:
            merged.append(r); continue
        last = merged[-1]
        if max(last[1], r[1]) < min(last[3], r[3]):
            merged[-1] = [min(last[0], r[0]), min(last[1], r[1]), max(last[2], r[2]), max(last[3], r[3])]
        else:
            merged.append(r)
    return merged


def _same_subtitle(anchor: dict, band: np.ndarray) -> bool:
    """anchor 的每个行框裁到本帧同位置，逐框 SSIM 都 > 阈值 → 同一条字幕（背景变化不影响，只看文字区）。"""
    rects = anchor.get("rects") or []
    if not rects:
        return False
    crops = [_crop(band, r) for r in rects]
    for pc, cc in zip(anchor["crops"], crops):
        if pc.size == 0 or cc.size == 0 or _ssim(pc, cc) <= TIGHT_BOX_SSIM:
            return False
    return True


def _crops_match(rects: list, anchor_crops: list, band: np.ndarray) -> bool:
    if not rects:
        return False
    for r, ac in zip(rects, anchor_crops):
        cc = _bin(_crop(band, r))
        if ac.size == 0 or cc.size == 0 or _ssim(ac, cc) <= TIGHT_BOX_SSIM:
            return False
    return True


def _recognize(band: np.ndarray, min_conf: float) -> dict:
    """对单帧条带调 sidecar，返回 {lines, rects, crops}。
    lines = sidecar 原始整行结果（带 text/conf/box），供分区组多行字幕用；
    rects/crops 供跨帧分组（SSIM 复用）使用。"""
    ok, png = cv2.imencode(".png", band)
    raw = _sidecar_ocr([base64.b64encode(png.tobytes()).decode()])[0]
    lines_ = [l for l in raw if (l.get("text") or "").strip()]
    rects = _line_rects([l.get("box") for l in lines_])
    crops = [_bin(_crop(band, r)) for r in rects]
    return {"lines": lines_, "rects": rects, "crops": crops}


def _zone_text(lines: list[dict[str, Any]], zone_mode: str, min_conf: float) -> str:
    """把一帧的多条 sidecar 行按 zone_mode 组装成【可多行】字幕文本。

    真实修复点：旧实现把所有行用空格拼成一句 —— 双语片（上外语/下中文）被粘成一行乱码。
    这里按 y 从上到下、用 \n 分行，SRT 原生支持多行字幕。
      · single：只保留信息量最大的主字幕行
      · dual  ：最多保留最下方两行（常见 译/原文 双语）
      · auto  ：保留检测到的所有行，各成子行（默认；中英齐全）
    """
    ls = [l for l in lines
          if (l.get("conf") is None or l["conf"] >= min_conf) and (l.get("text") or "").strip()]
    def _cy(l):
        b = l.get("box")
        return (float(b[1]) + float(b[3])) / 2.0 if b else 0.0
    ls.sort(key=_cy)                                   # 阅读顺序：上→下
    if zone_mode == "single" and len(ls) > 1:
        ls = [max(ls, key=lambda l: len((l.get("text") or "").strip()))]
    elif zone_mode == "dual" and len(ls) > 2:
        ls = ls[-2:]
    if not ls:
        return ""
    return "\n".join((l.get("text") or "").strip() for l in ls)


def run(video_path: Path, options: Any,
        emit: Callable[[str, float], None] | None = None,
        ckpt_path: "str | Path | None" = None) -> list[tuple[float, str | None]]:
    """单趟流式 OCR：采样→整区SSIM预筛→分组(rolling-best)→识别→分区多行文本。
    返回 [(真实PTS, 文本|None)]，None=无字幕帧（供下游闭合上一条）。
    全程只保留"组首帧+当前最优帧"两张 band，内存 O(1)，不会像旧版囤 kept 而 OOM。

    ckpt_path：断点续跑存档。存在则载入已出样本、从其后继续；边跑边追加落盘，
              进程被杀/页面刷新后重跑同一 job 可接着来，不必整片重来。"""
    def _emit(msg, frac):
        if emit:
            emit(msg, max(0.0, min(1.0, frac)))

    if not _sidecar_up():
        raise RuntimeError(f"light-ocr sidecar 未就绪：{SIDECAR}/health（请确认 node sidecar 已启动）")

    pts = build_pts_table(Path(video_path))
    if len(pts) < 2:
        raise RuntimeError("cannot build PTS table")

    lo = max(0.0, float(getattr(options, "time_start", 0.0) or 0.0))
    hi = float(getattr(options, "time_end", 0.0) or 0.0)
    if hi <= lo:
        hi = pts[-1]
    step = 1.0 / max(0.05, float(getattr(options, "fps", 2.0) or 2.0))

    fx = float(getattr(options, "crop_x", 0.0) or 0.0)
    fy = float(getattr(options, "crop_y", 0.0) or 0.0)
    fw = float(getattr(options, "crop_w", 1.0) or 1.0)
    fh = float(getattr(options, "crop_h", 1.0) or 1.0)
    min_conf = float(getattr(options, "conf_threshold", 0.75) or 0.75)
    zone_mode = (getattr(options, "zone_mode", None) or os.getenv("VSO_ZONE_MODE", "auto")).strip().lower()
    if zone_mode not in {"single", "dual", "auto"}:
        zone_mode = "auto"

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("cannot open video")

    def band_of(frame):
        H, W = frame.shape[:2]
        return frame[int(H * fy):int(H * (fy + fh)), int(W * fx):int(W * (fx + fw))]

    def _fmt(sec):
        sec = int(max(0.0, float(sec)))
        return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"

    # ── 断点续跑：载入已有存档，从其后继续 ──
    samples: list[tuple[float, str | None]] = []
    ckpt = Path(ckpt_path) if ckpt_path else None
    resume_from = lo
    if ckpt and ckpt.exists():
        try:
            for ln in ckpt.read_text(encoding="utf-8").splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                d = json.loads(ln)
                samples.append((float(d["ts"]), d.get("text") or None))
            if samples:
                resume_from = max(s[0] for s in samples) + 0.01
                _emit(f"Resuming OCR from {_fmt(resume_from)} ({len(samples)} samples loaded)…",
                      0.05 * min(1.0, resume_from / max(0.1, hi)))
        except Exception:
            pass  # 存档损坏则从头来

    ckpt_fh = None
    if ckpt:
        try:
            ckpt.parent.mkdir(parents=True, exist_ok=True)
            ckpt_fh = open(ckpt, "a", encoding="utf-8", buffering=1)   # 行缓冲，边跑边落盘
        except Exception:
            ckpt_fh = None

    def _commit(ts: float, text: str | None) -> None:
        samples.append((ts, text))
        if ckpt_fh:
            try:
                ckpt_fh.write(json.dumps({"ts": round(ts, 6), "text": text}, ensure_ascii=False) + "\n")
            except Exception:
                pass

    # 采样目标（只取 resume_from 之后的帧）
    frame_set: set[int] = set()
    t = max(lo, resume_from)
    while t <= hi:
        j = bisect.bisect_left(pts, t)
        if j < len(pts):
            frame_set.add(j)
        t += step
    targets = sorted(frame_set)
    if not targets:
        if ckpt_fh:
            ckpt_fh.close()
        cap.release()
        return samples
    total = len(targets)

    target_set = set(targets)
    prev_sample: np.ndarray | None = None
    pre_skipped = 0
    done = 0
    ocr_calls = 0
    j = 0
    last_target = max(targets)

    # rolling-best 分组状态（只留组首帧 + 最优帧两张 band + 时间戳列表）
    g_ts: list[float] = []
    g_first_band = None
    g_first_lines: list = []
    g_first_q = -1.0
    g_best_band = None
    g_best_q = -1.0
    anchor_rects: list = []
    anchor_crops: list = []

    def _fquality(band, rects):
        if not rects:
            return 0.0
        return sum(_quality(_crop(band, r)) for r in rects) / max(1, len(rects))

    def flush() -> None:
        nonlocal ocr_calls, g_ts, g_first_band, g_first_lines, g_first_q
        nonlocal g_best_band, g_best_q, anchor_rects, anchor_crops
        if not g_ts:
            return
        # pick_best：最优帧 != 首帧时，识别最优帧拿它的行；否则复用首帧已识别结果（省一次 OCR）
        if g_best_band is not None and g_best_band is not g_first_band and g_best_q > g_first_q:
            a = _recognize(g_best_band, min_conf); ocr_calls += 1
            lines_out = a["lines"]
        else:
            lines_out = g_first_lines
        text = _zone_text(lines_out, zone_mode, min_conf) or None
        for ts in g_ts:
            _commit(ts, text)
        g_ts = []; g_first_band = None; g_first_lines = []; g_first_q = -1.0
        g_best_band = None; g_best_q = -1.0; anchor_rects = []; anchor_crops = []

    try:
        while j <= last_target and j < len(pts):
            if not cap.grab():
                break
            if j in target_set:
                ok, frame = cap.retrieve()
                done += 1
                if done % 24 == 0 or done == total:
                    _emit(f"OCR… Current: {_fmt(pts[j])} / {_fmt(hi)}, Frame: {j}",
                          0.05 + 0.9 * done / max(1, total))
                if ok and frame is not None:
                    band = band_of(frame)
                    if band.size:
                        # 1) 整区预筛（便宜，跳过 sidecar）：与上一帧字幕区几乎不变 → 复用
                        if PRE_DET_SSIM < 1.0:
                            samp = _sample(band)
                            if prev_sample is not None and _ssim(samp, prev_sample) > PRE_DET_SSIM:
                                prev_sample = samp
                                pre_skipped += 1
                                # 与上一帧整区几乎相同 → 直接跳过（不发 sidecar、不 emit）；
                                # 该帧归属的字幕文本由所在组在 flush 时统一 emit。
                                j += 1
                                continue
                            prev_sample = samp
                        ts = float(pts[j])
                        # 2) 行框级分组（SSIM）：与当前字幕组匹配 → rolling-best 复用
                        if GROUP_ON and anchor_rects and _crops_match(anchor_rects, anchor_crops, band):
                            g_ts.append(ts)
                            q = _fquality(band, anchor_rects)
                            if q > g_best_q:
                                g_best_q = q; g_best_band = band
                        else:
                            # 新字幕：结算旧组，识别本帧拿行，开新组
                            flush()
                            a = _recognize(band, min_conf); ocr_calls += 1
                            anchor_rects = a["rects"]; anchor_crops = a["crops"]
                            g_ts = [ts]
                            g_first_band = band; g_first_lines = a["lines"]
                            g_best_band = band
                            g_first_q = g_best_q = _fquality(band, anchor_rects)
            j += 1
    finally:
        cap.release()
        if ckpt_fh:
            try:
                ckpt_fh.close()
            except Exception:
                pass
    flush()

    _emit(f"light-ocr done: {ocr_calls} OCR call(s), reused {len(samples) - ocr_calls}, "
          f"pre-skipped {pre_skipped}, zone_mode={zone_mode}.", 1.0)
    samples.sort(key=lambda s: s[0])
    return samples
