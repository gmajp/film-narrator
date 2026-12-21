#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Standalone variant: motion veto and motion gap rescan are intentionally omitted.
"""
内容自适应关键帧抽取器 (PySceneDetect 分镜 + 帧级精确抽帧)
==========================================================

输出 JSON 与 ``keyframes_<ms>_<rand>.json`` 完全同构：

* ``metadata`` —— 视频信息、抽帧参数、概览图清单
* ``shots``    —— 分镜列表，每个镜头内含自己的 ``keyframes``
* ``frames``   —— 全部关键帧的扁平副本（内容与 ``shots[].keyframes`` 一致）

三步流水线
----------

1. 分镜：PySceneDetect ``ContentDetector`` 找硬切，得到每个镜头的首帧帧号。
   时间戳优先按逐帧 PTS 计算；没有 PTS 时才回退 ``帧号 / fps``，
   因此 VFR 视频不会产生随片长累积的秒级漂移。
   镜头尾帧 = **下一个镜头首帧 - 1**；最后一个镜头尾帧 = 视频最后一帧。

2. 分析采样（raw 帧）：按 ``fps_floor``（默认 4 帧/秒）顺序解码采样，
   对每个采样帧计算灰度、HSV 直方图、分块(tile)均值、边缘密度、清晰度。
   只有当画面相对"上一个 raw 帧"的变化超过 ``raw_min_change``，
   或距上一个 raw 帧超过 ``max_gap_seconds`` 时，才把它保留为 raw 候选帧。
   于是静态镜头稀疏、动作镜头密集 —— 即"按场景切换采样"而不是逐帧。

3. 关键帧选择（内容自适应）：每个镜头以首帧为起点，维护"上一个已选关键帧"：

   * **强变化**：与上一个关键帧差异 >= ``strong_min`` → 收帧；
     并在 ±``peak_window_seconds`` 邻域内取信息峰值（清晰度加权，避开运动模糊帧）。
   * **保底采样**：距上一个关键帧 >= ``max_gap_seconds`` → 收窗口内信息量最大的帧，
     保证长时间静态镜头也有信息点。
   * **代表性中间帧**：镜头内没有中间帧时，补一个"与首尾都最不同"的帧；
     若整段几乎无变化（黑场等），退回时间中点帧。
   * **去重**：与最近 ``dedup_window`` 个已选帧都过于相似（< ``dedup_threshold``）的帧丢弃。
   * **断点补帧**：相邻已选关键帧差异过大（>= ``chain_gap_threshold``）时中间补一帧。

   每个关键帧的 ``segment_start/segment_end`` 取它与相邻关键帧时间的中点，
   即"这一帧代表的时间区间"，便于后续把描述映射回时间轴。

用法
----
::

    python extract_keyframes.py -i <片名>.mp4                    # 输出 outputs/<片名>/content
    python extract_keyframes.py -i movie.mp4 -o out/content --scene-threshold 0.22
    python extract_keyframes.py -i movie.mp4 --limit-seconds 120  # 先试跑前 2 分钟
    python extract_keyframes.py -i movie.mp4 --shots-cache movie_shots.json --skip-overviews
    python extract_keyframes.py -i movie.mp4 --print-plan         # 只看分镜

依赖: ``pip install scenedetect opencv-python-headless numpy pillow``
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import json
import math
import os
import random
import string
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

try:
    from scenedetect import AdaptiveDetector, ContentDetector, FrameTimecode
except ImportError:  # pragma: no cover
    sys.stderr.write("缺少 PySceneDetect：pip install scenedetect opencv-python-headless\n")
    raise

try:  # 0.6.3+ 才有 FlashFilter（切点合并/抑制策略）
    from scenedetect.detector import FlashFilter
except ImportError:  # pragma: no cover
    FlashFilter = None

try:  # 复刻 PySceneDetect 的自动降采样，保证判分口径一致
    from scenedetect.scene_manager import compute_downscale_factor as _sd_downscale
except ImportError:  # pragma: no cover
    _sd_downscale = None


# --------------------------------------------------------------------------------------
# 词表：与参考实现保持一致（下游可能按这些字符串判断）
# --------------------------------------------------------------------------------------

ROLE_FIRST = "shot_first_frame"
ROLE_MIDDLE = "shot_middle_frame"
ROLE_LAST = "shot_last_frame"

REASON_FIRST = "shot_first_frame"
REASON_MIDDLE = "shot_middle_frame"
REASON_LAST = "shot_last_frame"
REASON_VISUAL_CHANGE = "visual_change_frame"
REASON_FLOOR = "floor_frame"

SEL_FIRST = "shot_first_frame"
SEL_LAST = "shot_last_frame"
SEL_MIDDLE = "shot_middle_frame"
SEL_FORCED_MIDDLE = "forced_best_middle_frame"
SEL_VISUAL_CHANGE = "visual_change_keyframe"
SEL_LOCAL_ACTION = "local_action_breakthrough"
SEL_CHAIN_DISTINCT = "chain_distinct_keyframe"

_REASON_ORDER = [REASON_FIRST, REASON_LAST, REASON_MIDDLE, REASON_VISUAL_CHANGE, REASON_FLOOR]

# 内部固定常量（可用同名 CLI 覆盖；不进 JSON 的 canonical 参数块）
RAW_MIN_CHANGE_DEFAULT = 6.0
CHAIN_GAP_THRESHOLD_DEFAULT = 55.0
PEAK_WINDOW_SECONDS_DEFAULT = 0.6
SOFT_MIN_DEFAULT = 0.0
LOCAL_GAIN_DEFAULT = 0.0        # shot detection: global only
FFMPEG_DETECTOR_FPS_MODE = "passthrough"  # preserve decoder frame order/PTS for detector indices
KEYFRAME_LOCAL_GAIN = 1.6      # keyframe extraction: global + local
    # 局部变化在综合差异里的放大系数（小物体移动的关键）
LOCAL_TOP_K_DEFAULT = 4         # 取变化最大的前 K 个分块求均值（比 max 稳健、比均值敏感）

# 调参用：KEYFRAME_TRACE=1 时打印每个镜头内部的选择决策
TRACE = bool(os.environ.get("KEYFRAME_TRACE"))


def format_timecode(seconds: float) -> str:
    """秒 -> HH:MM:SS.mmm（毫秒四舍五入，与参考文件一致）。"""
    if seconds < 0:
        seconds = 0.0
    total_ms = int(round(seconds * 1000.0))
    hours, rem = divmod(total_ms, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return "%02d:%02d:%02d.%03d" % (hours, minutes, secs, millis)


def _round_floats(obj, ndigits: int = 9):
    """浮点统一保留 ndigits 位：既压缩体积，又保证 round(t*fps) 仍精确落到帧号。"""
    if isinstance(obj, float):
        return round(obj, ndigits)
    if isinstance(obj, dict):
        return {k: _round_floats(v, ndigits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_floats(v, ndigits) for v in obj]
    return obj


# --------------------------------------------------------------------------------------
# 参数
# --------------------------------------------------------------------------------------


@dataclass
class Params:
    """抽帧参数。前 11 个构成写进 JSON ``metadata.parameters`` 的 canonical 参数块。"""

    scene_threshold: float = 0.30      # 归一化分镜阈值，×100 后传给 ContentDetector
    fps_floor: float = 4.0             # 分析采样率下限（帧/秒），同时作为保底采样间隔（秒）
    image_width: int = 640             # 保存的关键帧宽度
    dedup_threshold: float = 12.0      # 0-100，低于此差异视为"近似重复帧"
    dedup_window: int = 4              # 去重时回溯比较的已选关键帧个数
    strong_min: float = 28.0           # 0-100，相对上一个关键帧的强变化阈值
    max_frames: int = 0                # 全局关键帧上限，0 = 不限
    overview_rows: int = 6             # 概览图行数
    overview_cols: int = 5             # 概览图列数
    text_anchors: bool = False         # 字幕锚点（预留）
    anchor_count: int = 0              # 字幕锚点数量（预留）

    # 内部可调项（不写入 canonical 参数块，可用 CLI 覆盖）
    analysis_width: int = 320          # 分析用图宽度（越小越快，只影响打分精度）
    jpeg_quality: int = 92             # 关键帧 JPEG 质量
    min_shot_seconds: float = 0.4      # 最短镜头时长 -> ContentDetector.min_scene_len
    max_gap_seconds: float = 4.0       # 保底采样最大间隔（秒），默认取 fps_floor
    fade_split: bool = False           # 把“淡入/淡出造成的长时间黑场”当成镜头边界切开
    fade_dark_threshold: float = 1.25  # 判定黑场的亮度阈值（BGR 均值 0-255，越小越严格）
    fade_min_seconds: float = 0.6      # 黑场持续超过该时长才切分（避免把单帧/短闪切开）
    fade_visible_threshold: float = 8.0  # “黑场前后必须有可见画面”的亮度下限（防止片头/片尾黑场被切成几段）
    fade_visible_needed_seconds: float = 2.0  # 黑/白场前后各至少要有这么多秒的可见画面
    fade_shot_ratio: float = 0.7       # 黑/白场占所在镜头比例超过该值时视为整段压黑，不切
    fade_white_threshold: float = 250.0  # 判定白场的亮度阈值（BGR 均值 0-255，越低越宽松）
    fade_white_min_seconds: float = 0.6   # 白场持续超过该时长才作为淡入/淡出边界候选
    max_keyframes_per_shot: int = 0    # 单镜头关键帧上限，0 = 不限
    min_keyframe_interval: float = 0.8  # 单镜头关键帧的最小平均间隔（秒）-> 密度上限
    raw_min_change: float = RAW_MIN_CHANGE_DEFAULT
    chain_gap_threshold: float = CHAIN_GAP_THRESHOLD_DEFAULT
    peak_window_seconds: float = PEAK_WINDOW_SECONDS_DEFAULT
    soft_min: float = SOFT_MIN_DEFAULT
    local_gain: float = LOCAL_GAIN_DEFAULT
    middle_frame_policy: str = "always"   # always=每镜头必有中间帧(与参考实现一致) | if-informative=静态镜头不硬塞
    detector: str = "content"          # content | adaptive
    frame_skip: int = 0                # PySceneDetect 跳帧（0 = 不跳，保证切点精确）
    flash_filter: str = "merge"        # merge | suppress | off（PySceneDetect 切点合并策略）
    boundary_refine_window: int = 3    # 切点局部重定位窗口（帧），0 = 关闭
    boundary_backoff_ratio: float = 0.5  # 回溯比例：向前找到最早仍达到"峰值×该比例"的帧
    boundary_backoff_max_frames: int = 2  # 回溯最多退几帧（防止退进闪光/频闪里）
    merge_scene_threshold: float = 0.75  # scene merge: HSV corr threshold (0-1), 0 = off
    global_only: bool = False  # shot detection: only use global diff, skip local
    auto_downscale: bool = True        # 是否像 PySceneDetect 默认那样自动降采样后再判分
    capture_backend: str = "auto"      # auto | ffmpeg | avfoundation（解码后端）
    decoder: str = "auto"              # auto | opencv | pyav（PyAV 能正确处理中途分辨率变化的文件）
    detector_pipeline: str = "pyav"    # pyav | ffmpeg-scale（FFmpeg C 层缩放，需验证 VFR PTS）
    show_decoder_warnings: bool = False  # 是否把 ffmpeg 底层告警原样打到终端
    clean_output: bool = False         # 写入前清掉上次运行留下的关键帧/概览图/JSON
    shots_cache: Optional[str] = None   # 分镜结果缓存文件；None = 不启用
    skip_overviews: bool = False        # 跳过关键帧概览拼图

    def canonical(self) -> Dict[str, object]:
        # 与参考文件的取值类型保持一致（strong_min 在参考文件里是整数）
        strong_min = self.strong_min
        if float(strong_min).is_integer():
            strong_min = int(strong_min)
        return {
            "scene_threshold": self.scene_threshold,
            "fps_floor": self.fps_floor,
            "image_width": self.image_width,
            "dedup_threshold": self.dedup_threshold,
            "dedup_window": self.dedup_window,
            "strong_min": strong_min,
            "max_frames": self.max_frames,
            "overview_rows": self.overview_rows,
            "overview_cols": self.overview_cols,
            "text_anchors": self.text_anchors,
            "anchor_count": self.anchor_count,
        }

    def analysis_step(self, fps: float) -> int:
        """分析采样间隔（帧）。取奇数，避免与 2 帧周期的频闪/闪烁混叠。"""
        step = max(1, int(round(fps / max(self.fps_floor, 0.05))))
        if step > 1 and step % 2 == 0:
            step -= 1
        return step


# --------------------------------------------------------------------------------------
# 视频探测
# --------------------------------------------------------------------------------------


def _ffprobe_streams(path: str) -> Optional[dict]:
    """用 ffprobe（可选）判断音轨/字幕；没装就返回 None。"""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=120,
        )
        if out.returncode != 0 or not out.stdout:
            return None
        return json.loads(out.stdout)
    except (OSError, ValueError):
        return None


_CAPTURE_BACKENDS = {
    "auto": cv2.CAP_ANY,
    "ffmpeg": cv2.CAP_FFMPEG,
    "avfoundation": cv2.CAP_AVFOUNDATION,
}


def ffprobe_get_frame_pts(path: str) -> List[float]:
    """用 ffprobe 提取逐帧 PTS（秒），仅保留作诊断参考。

    H.264 B 帧文件的 ffprobe 输出顺序不一定等于 OpenCV/PyAV 的显示顺序，
    因此不能把它按“解码帧号”直接套回关键帧时间戳；主流程使用解码器当前帧自己的 PTS。
    """
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "frame=pts_time",
             "-of", "csv=p=0:s=|", path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=600,
        )
        if out.returncode != 0 or not out.stdout:
            return []
        pts_list: List[float] = []
        for line in out.stdout.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line:
                continue
            # ffprobe CSV 会给带 side data 的行追加分隔符，例如
            # ``0.000000|``；只取第一列，避免丢行导致 PTS 表整体错位。
            value = line.split("|", 1)[0].strip()
            try:
                pts_list.append(float(value))
            except ValueError:
                # 丢行会让后续帧号整体错位；宁可回退帧号换算，也不要产出错位 PTS。
                return []
        return pts_list
    except (OSError, subprocess.TimeoutExpired):
        return []


def open_capture(path: str, params: Optional[Params] = None) -> cv2.VideoCapture:
    """按 --capture-backend 打开视频。

    某些 OpenCV/ffmpeg 组合在解码时会报 "[swscaler] Slice parameters ... are invalid"
    这类底层告警（尺寸信息串了）。换后端（ffmpeg / avfoundation）通常能绕开。
    """
    name = getattr(params, "capture_backend", "auto") if params is not None else "auto"
    api = _CAPTURE_BACKENDS.get(name, cv2.CAP_ANY)
    if api == cv2.CAP_ANY:
        return cv2.VideoCapture(path)
    return cv2.VideoCapture(path, api)


def probe_video(path: str, params: Optional[Params] = None) -> Dict[str, object]:
    """读取 fps / 帧数 / 分辨率 / 音轨 / 字幕。"""
    cap = open_capture(path, params)
    if not cap.isOpened():
        raise SystemExit("无法打开视频: %s" % path)
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    counted = 0
    if not frame_count:
        # 元数据里没有帧数（某些容器/编码会出现）：用 grab() 快速数一遍
        while cap.grab():
            counted += 1
        frame_count = counted
    cap.release()

    # 解码自检：单独开一次、只读第一帧，确认解码真的能出图、尺寸和声明一致
    # （"[swscaler] Slice parameters ... are invalid" 这类告警会体现在这里）
    decoded_size = None
    probe_cap = open_capture(path, params)
    if probe_cap.isOpened():
        ok, first_frame = probe_cap.read()
        if ok and first_frame is not None:
            decoded_size = (int(first_frame.shape[1]), int(first_frame.shape[0]))
    probe_cap.release()

    if not fps or fps != fps or fps <= 0:
        raise SystemExit("读不到有效 fps: %s" % path)

    has_audio, has_subtitle = False, False
    probe = _ffprobe_streams(path)
    if probe:
        for stream in probe.get("streams", []):
            if stream.get("codec_type") == "audio":
                has_audio = True
            elif stream.get("codec_type") == "subtitle":
                has_subtitle = True
    if not frame_count and probe:
        try:
            frame_count = int(probe["streams"][0]["nb_frames"])
        except (KeyError, IndexError, ValueError, TypeError):
            pass

    return {
        "path": path,
        "fps": fps,
        "frame_count": frame_count,
        "duration_seconds": (frame_count / fps) if frame_count else 0.0,
        "width": width,
        "height": height,
        "has_audio": has_audio,
        "has_subtitle": has_subtitle,
        "counted_frames": counted,
        "decoded_size": decoded_size,
        "declared_size": (width, height),
    }


# --------------------------------------------------------------------------------------
# 1) 分镜：PySceneDetect
# --------------------------------------------------------------------------------------


@dataclass
class Shot:
    shot_id: int
    start_frame: int
    end_frame: int              # 含尾帧（= 下一个镜头首帧 - 1）
    raw_frame_count: int = 0
    keyframes: List[dict] = field(default_factory=list)

    def duration(self, fps: float) -> float:
        """镜头时长（秒，按帧数计）。"""
        return (self.end_frame - self.start_frame + 1) / fps


def _frame_time(frame_times: Sequence[float], fps: float, frame_idx: int) -> float:
    """帧号 -> 真实播放秒：优先用 PTS 映射表，缺失时回退 帧号 / 平均帧率。"""
    try:
        t = frame_times[frame_idx]
    except (IndexError, TypeError):
        return frame_idx / fps
    return t if t is not None else frame_idx / fps


def _frame_time_frac(frame_times: Sequence[float], fps: float, x: float) -> float:
    """小数帧位置 -> 真实播放秒：在前后两帧 PTS 之间线性插值（用于关键帧区间中点）。"""
    lo = int(math.floor(x))
    t_lo = _frame_time(frame_times, fps, lo)
    hi = lo + 1
    t_hi = _frame_time(frame_times, fps, hi) if hi < len(frame_times) else None
    if t_hi is None:
        t_hi = hi / fps
    return t_lo + (t_hi - t_lo) * (x - lo)


def _shot_duration(frame_times: Sequence[float], fps: float,
                   start_frame: int, end_frame: int) -> float:
    """镜头时长（秒）：真实时间线取 尾帧PTS - 首帧PTS；退化时回退按帧数计。"""
    dur = _frame_time(frame_times, fps, end_frame) - _frame_time(frame_times, fps, start_frame)
    if dur <= 0.0:
        dur = (end_frame - start_frame + 1) / fps
    return dur


def build_detector(params: Params, fps: float):
    """构造 PySceneDetect 检测器。scene_threshold 是归一化阈值，×100 后传入。"""
    min_scene_len = max(1, int(round(params.min_shot_seconds * fps)))
    threshold = max(0.01, float(params.scene_threshold)) * 100.0
    filter_mode = None
    if FlashFilter is not None:
        if params.flash_filter == "suppress":
            filter_mode = FlashFilter.Mode.SUPPRESS
        elif params.flash_filter == "off":
            # 关掉最小镜头长度约束（等价于不做任何合并/抑制），
            # 由 --boundary-refine-window 与去重来兜底，切点位置最"原始"
            min_scene_len = 1
            filter_mode = FlashFilter.Mode.SUPPRESS
        else:
            filter_mode = FlashFilter.Mode.MERGE
    if params.detector == "adaptive":
        try:
            return AdaptiveDetector(
                adaptive_threshold=3.0, min_scene_len=min_scene_len, min_content_val=threshold,
            )
        except TypeError:  # 老版本参数名不同
            return AdaptiveDetector()
    from scenedetect.detectors.content_detector import ContentDetector as _CD
    _edge_weights = _CD.Components(delta_hue=1.0, delta_sat=1.0, delta_lum=1.0, delta_edges=0.3)
    kwargs = {"threshold": threshold, "min_scene_len": min_scene_len, "weights": _edge_weights}
    if filter_mode is not None:
        kwargs["filter_mode"] = filter_mode
    try:
        return ContentDetector(**kwargs)
    except TypeError:            # 老版本没有 filter_mode
        return ContentDetector(threshold=threshold, min_scene_len=min_scene_len)


def _prog(stage, idx, total=0, done=False):
    """独立进度心跳文件：原子覆盖写 progress.json，体积恒定，供 studio 服务 1s 实时读取。

    路径来自环境变量 FJ_PROGRESS_FILE；未设置（命令行独立运行）时静默跳过。
    只前进不倒退；同阶段 0.5s 内不重复落盘，写盘开销可忽略。"""
    path = os.environ.get("FJ_PROGRESS_FILE")
    if not path:
        return
    try:
        idx = int(idx or 0)
        total = int(total or 0)
        prev = _FJ_PROG.get(stage)
        if prev and idx <= prev[0] and not done and not prev[2]:
            return
        if not done:
            now = time.time()
            if now - _FJ_PROG_T.get(stage, -9) < 0.5:
                if prev:
                    _FJ_PROG[stage] = (max(idx, prev[0]), max(total, prev[1]), False)
                return
            _FJ_PROG_T[stage] = now
        _FJ_PROG[stage] = (idx, total, bool(done))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({k: list(v) for k, v in _FJ_PROG.items()}, fh)
        os.replace(tmp, path)
    except Exception:
        pass


_FJ_PROG = {}
_FJ_PROG_T = {}


def _ffprobe_frame_times(path: str, limit_seconds: Optional[float]) -> List[Optional[float]]:
    """读取 ffprobe 的逐帧 PTS；失败时返回空列表，由上层回退 fps 换算。"""
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "frame=pts_time", "-of", "csv=p=0", path,
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError:
        return []
    if result.returncode != 0:
        return []
    frame_times: List[Optional[float]] = []
    for line in result.stdout.splitlines():
        value = line.strip().rstrip(",")
        if not value or value.upper() in {"N/A", "AVERROR"}:
            frame_times.append(None)
            continue
        try:
            timestamp = float(value)
        except ValueError:
            frame_times.append(None)
            continue
        if limit_seconds is not None and timestamp >= limit_seconds:
            break
        frame_times.append(timestamp)
    return frame_times


def _pyav_frame_times(path: str, limit_seconds: Optional[float]) -> List[Optional[float]]:
    """用 PyAV 只读取逐帧 PTS，不做 ndarray 转换，供 FFmpeg 检测管道使用。"""
    try:
        import av
        frame_times: List[Optional[float]] = []
        with av.open(path) as container:
            stream = container.streams.video[0]
            start_pts = getattr(stream, "start_time", None)
            time_base = getattr(stream, "time_base", None)
            start_seconds = 0.0
            if start_pts is not None and time_base is not None:
                try:
                    start_seconds = float(start_pts * time_base)
                except (TypeError, ValueError):
                    start_seconds = 0.0
            total = int(getattr(stream, "frames", 0) or 0)
            if not total:
                try:
                    tb = getattr(stream, "time_base", None); dur = getattr(stream, "duration", None)
                    ar = stream.average_rate
                    if tb and dur and ar:
                        total = int(float(dur * tb) * float(ar))
                except Exception:
                    total = 0
            _dbg = bool(os.environ.get("DETECTOR_PROGRESS"))
            for i, frame in enumerate(container.decode(stream)):
                if _dbg and total and i and i % 2000 == 0:
                    print("[ffmpeg-scale] pts=%d total=%d" % (i, total), flush=True)
                if total:
                    _prog("scan", i, total)   # 每帧都问，由 _prog 内部按时间节流
                timestamp = getattr(frame, "time", None)
                if timestamp is None:
                    frame_times.append(None)
                else:
                    timestamp = float(timestamp) - start_seconds
                    if limit_seconds is not None and timestamp >= limit_seconds:
                        break
                    frame_times.append(timestamp)
        return frame_times
    except Exception:
        return []


def _detect_scene_starts_ffmpeg_scale(path: str, params: Params, fps: float,
                                      limit_seconds: Optional[float]):
    """用 FFmpeg 的 C 层缩放生成检测帧；仅用于 ``detector_pipeline=ffmpeg-scale``。"""
    decoder = open_decoder(path, params)
    wide, high = (float(x) for x in decoder.frame_size)
    decoder.close()
    downscale = 1.0
    if params.auto_downscale and _sd_downscale is not None and wide and high:
        try:
            downscale = float(_sd_downscale(max(wide, high)))
        except (TypeError, ValueError):
            downscale = 1.0
    downscale = max(1.0, downscale)
    target_w = max(1, int(round(wide / downscale)))
    target_h = max(1, int(round(high / downscale)))
    frame_bytes = target_w * target_h * 3
    skip = max(0, int(params.frame_skip))
    limit_frames = int(round(limit_seconds * fps)) if limit_seconds else None
    debug_progress = bool(os.environ.get("DETECTOR_PROGRESS"))
    if debug_progress:
        print("[ffmpeg-scale] target=%dx%d frame_bytes=%d limit=%s"
              % (target_w, target_h, frame_bytes, limit_frames), flush=True)
    frame_times = _pyav_frame_times(path, limit_seconds)
    if debug_progress:
        print("[ffmpeg-scale] frame_times=%d" % len(frame_times), flush=True)
    detector = build_detector(params, fps)
    cuts: List[int] = []
    fade_boundaries: List[Dict[str, int]] = []
    fade_lum_samples: List[Tuple[int, float]] = []
    dark_start: Optional[int] = None
    white_start: Optional[int] = None
    fade_min_frames = max(1, int(round(params.fade_min_seconds * fps)))
    fade_dark = float(params.fade_dark_threshold)
    fade_white = float(params.fade_white_threshold)
    fade_white_min = max(1, int(round(params.fade_white_min_seconds * fps)))
    cmd = [
        "ffmpeg", "-v", "error", "-ss", "0", "-i", path,
        "-fps_mode", FFMPEG_DETECTOR_FPS_MODE,
        "-vf", "scale=%d:%d:flags=neighbor" % (target_w, target_h),
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    if limit_frames is not None:
        cmd[-3:-3] = ["-frames:v", str(limit_frames)]
    index = 0
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          bufsize=10 ** 8) as proc:
        while proc.stdout is not None and (limit_frames is None or index < limit_frames):
            data = proc.stdout.read(frame_bytes)
            if not data or len(data) < frame_bytes:
                break
            image = np.frombuffer(data, dtype=np.uint8).reshape((target_h, target_w, 3))
            if debug_progress and index % 1000 == 0:
                print("[ffmpeg-scale] frame=%d cuts=%d" % (index, len(cuts)), flush=True)
            if index:
                _prog("detect", index, limit_frames or 0)   # 按时间节流，非按帧数节拍
            lum = float(cv2.mean(image)[0])
            if params.fade_split:
                if lum <= fade_dark and dark_start is None:
                    dark_start = index
                elif dark_start is not None and index - dark_start >= fade_min_frames:
                    fade_boundaries.append({"start": dark_start, "end": index - 1, "kind": "black"})
                    dark_start = None
                if lum >= fade_white and white_start is None:
                    white_start = index
                elif white_start is not None and index - white_start >= fade_white_min:
                    fade_boundaries.append({"start": white_start, "end": index - 1, "kind": "white"})
                    white_start = None
            if not (skip and (index % (skip + 1))):
                for cut in detector.process_frame(FrameTimecode(index, fps), image):
                    frame_num = getattr(cut, "frame_num", None)
                    cuts.append(int(frame_num if frame_num is not None else cut.get_frames()))
            index += 1
        proc.stdout.close()
        proc.wait()
    if debug_progress:
        print("[ffmpeg-scale] decoded=%d cuts=%d" % (index, len(cuts)), flush=True)
    _prog("detect", index, limit_frames or 0, done=True)
    if params.fade_split and dark_start is not None and index - dark_start >= fade_min_frames:
        fade_boundaries.append({"start": dark_start, "end": index - 1, "kind": "black"})
    if params.fade_split and white_start is not None and index - white_start >= fade_white_min:
        fade_boundaries.append({"start": white_start, "end": index - 1, "kind": "white"})
    dedup: Dict[int, Dict[str, int]] = {}
    for fb in fade_boundaries:
        dedup.setdefault(fb["start"], fb)
    return sorted(set(cuts)), [dedup[k] for k in sorted(dedup)], fade_lum_samples, frame_times


def _detect_scene_starts(path: str, params: Params, fps: float,
                         limit_seconds: Optional[float],
                         total_frames: int = 0):
    """跑一遍基于 ContentDetector 的检测，返回切点帧号（= 解码序号，帧级精确）。

    返回 ``(cuts, fade_boundaries, fade_lum_samples, frame_times)``：
    * ``cuts``：ContentDetector 报告的硬切点；
    * ``fade_boundaries``：淡入/淡出黑场段的起始帧（仅当 ``params.fade_split`` 开启时收集）；
    * ``fade_lum_samples``：(帧号, 亮度) 样本序列，给合并阶段做“真实可见画面”校验用。
    * ``frame_times``：每个解码序号的真实播放秒（PTS）；VFR 视频用它做时间戳，
      避免“帧号 ÷ 名义帧率”的累积漂移。

    这里刻意**不用** ``SceneManager.detect_scenes``：它的帧号来自容器 PTS 时间
    （``video.position``），而很多 mp4 的 PTS 时间基和帧序号并不一致，帧号会随片长漂移
    （实测某 1h48m 片子：第 1000 帧漂 +2、3458 帧漂 +6、片尾漂到约 +280 帧）。
    改成自己顺序解码、用解码序号构造 timecode 喂给检测器：
    检测器返回的切点帧号就是解码序号，与抽出的关键帧图片、时间戳严格对齐。
    """
    if getattr(params, "detector_pipeline", "pyav") == "ffmpeg-scale" and not params.fade_split:
        return _detect_scene_starts_ffmpeg_scale(path, params, fps, limit_seconds)
    decoder = open_decoder(path, params)
    detector = build_detector(params, fps)
    wide, high = (float(x) for x in decoder.frame_size)
    downscale = 1.0
    if params.auto_downscale and _sd_downscale is not None and wide and high:
        try:
            downscale = float(_sd_downscale(max(wide, high)))
        except (TypeError, ValueError):
            downscale = 1.0
    if downscale <= 1.0:
        downscale = 1.0
    skip = max(0, int(params.frame_skip))
    limit_frames = int(round(limit_seconds * fps)) if limit_seconds else None

    cuts: List[int] = []
    fade_boundaries: List[Dict[str, int]] = []
    fade_lum_samples: List[Tuple[int, float]] = []   # (帧号, BGR均值亮度)，供合并时做“真实可见画面”校验
    frame_times: List[float] = []      # 解码序号 -> 该帧自带的真实播放秒（无 PTS 时回退帧号换算）
    index = 0
    progress_every = max(1, int(round(fps * 2)))
    target_size = None      # 统一判分尺寸（文件中途换分辨率时用，见下）
    dark_start: Optional[int] = None    # 当前连续黑场的起点（帧号）
    white_start: Optional[int] = None   # 当前连续白场的起点（帧号）
    fade_min_frames = max(1, int(round(params.fade_min_seconds * fps)))
    fade_dark = float(params.fade_dark_threshold)
    fade_white = float(params.fade_white_threshold)
    fade_white_min = max(1, int(round(params.fade_white_min_seconds * fps)))
    while True:
        if limit_frames is not None and index >= limit_frames:
            break
        frame = decoder.get(index)
        if frame is False or frame is None:
            break
        frame_times.append(decoder.frame_time(index))
        if params.fade_split:
            lum = float(cv2.mean(frame)[0])   # BGR 通道均值，0-255（跳帧前也算，保证可见性样本完整）
            fade_lum_samples.append((index, lum))
        if skip and (index % (skip + 1)):
            index += 1
            continue
        if downscale > 1.0:
            frame = cv2.resize(frame, None, fx=1.0 / downscale, fy=1.0 / downscale,
                               interpolation=cv2.INTER_NEAREST)
        # ContentDetector 要求相邻帧尺寸一致；有些片子中途插了不同分辨率的片段
        # （例如正片 1080x536 里插 1920x1080 的广告），这里统一到第一帧的尺寸。
        if target_size is None:
            target_size = (frame.shape[1], frame.shape[0])
        elif (frame.shape[1], frame.shape[0]) != target_size:
            frame = cv2.resize(frame, target_size, interpolation=cv2.INTER_AREA)
        if params.fade_split:
            if lum <= fade_dark:
                if dark_start is None:
                    dark_start = index
            elif dark_start is not None:
                if index - dark_start >= fade_min_frames:
                    fade_boundaries.append({"start": dark_start, "end": index - 1, "kind": "black"})
                    dark_start = None
            if lum >= fade_white:
                if white_start is None:
                    white_start = index
            elif white_start is not None:
                if index - white_start >= fade_white_min:
                    fade_boundaries.append({"start": white_start, "end": index - 1, "kind": "white"})
                white_start = None
        for cut in detector.process_frame(FrameTimecode(index, fps), frame):
            frame_num = getattr(cut, "frame_num", None)
            cuts.append(int(frame_num if frame_num is not None else cut.get_frames()))
        if index % progress_every == 0:
            print(
                f"[kf-detect] progress={index} total={total_frames or index} cuts={len(cuts)}",
                flush=True,
            )
        if index:
            _prog("detect", index, total_frames or 0)   # 按时间节流
        index += 1
    if params.fade_split and dark_start is not None and index - dark_start >= fade_min_frames:
        fade_boundaries.append({"start": dark_start, "end": index - 1, "kind": "black"})
    if params.fade_split and white_start is not None and index - white_start >= fade_white_min:
        fade_boundaries.append({"start": white_start, "end": index - 1, "kind": "white"})
    decoder.close()
    dedup: Dict[int, Dict[str, int]] = {}
    for fb in fade_boundaries:
        dedup.setdefault(fb["start"], fb)
    return (sorted(set(cuts)), [dedup[k] for k in sorted(dedup)],
            fade_lum_samples, frame_times)


REFINE_MIN_SCORE = 6.0     # 重定位时要求的最小帧间差异分（0-100），低于此保留原切点


class _SeqDecoder:
    """顺序解码器：只在目标帧 retrieve()，中间帧用 grab() 跳过（不做 seek，帧号绝对准确）。"""

    def __init__(self, cap: cv2.VideoCapture) -> None:
        self.cap = cap
        self.current = -1
        self.current_time: Optional[float] = None   # OpenCV 后端不提供可靠逐帧 PTS，保持 None 回退帧号换算
        self.frame_size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0),
                           int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0))

    def get(self, target: int):
        while self.current < target:
            if not self.cap.grab():
                return None
            self.current += 1
        ok, frame = self.cap.retrieve()
        return frame if ok else None

    def frame_time(self, index: int) -> Optional[float]:
        """OpenCV 后端不提供可靠的逐帧 PTS，交由上层按帧号/fps 兜底。"""
        return None

    def close(self) -> None:
        self.cap.release()


class _PyAvDecoder:
    """PyAV 顺序解码。

    相比 OpenCV，PyAV 能正确处理**中途改变分辨率**的文件（例如正片里插了不同尺寸的广告段）：
    OpenCV 会一直用第一帧的尺寸做颜色转换，遇到尺寸变化就报
    ``[swscaler] Slice parameters ... are invalid`` 并反复返回同一帧（画面冻结）。
    """

    def __init__(self, path: str) -> None:
        import av  # 可选依赖：pip install av
        self._av = av
        self.container = av.open(path)
        self.stream = self.container.streams.video[0]
        # 帧级多线程软解：PyAV 对 H.264 的默认 SLICE 模式实测与单线程同速（切片并行
        # 在多数码流上没生效），改 AUTO 后 FFmpeg 自行选帧/片级并行，本机 8 核实测
        # 解码吞吐约 3.7x（见提交说明）。这是纯解码器内部并行，不改变 decode() 交
        # 出来的帧顺序——解码序号严格对齐（本项目绕开 detect_scenes 的立身之本）不受
        # 影响。失败不影响功能，故吞掉异常退回库默认。
        try:
            self.stream.codec_context.thread_type = "AUTO"
        except Exception:
            pass
        self._iter = self.container.decode(self.stream)
        self.current = -1
        self._frame = None
        self.current_time: Optional[float] = None   # 当前帧 PTS 对应的真实播放秒（VFR 时间基准）
        self._start_seconds = 0.0
        start_pts = getattr(self.stream, "start_time", None)
        time_base = getattr(self.stream, "time_base", None)
        if start_pts is not None and time_base is not None:
            try:
                self._start_seconds = float(start_pts * time_base)
            except (TypeError, ValueError):
                self._start_seconds = 0.0
        width = int(getattr(self.stream.codec_context, "width", 0) or 0)
        height = int(getattr(self.stream.codec_context, "height", 0) or 0)
        self.frame_size = (width, height)
        # 解码容错计数：遇到坏包跳过的帧数，供 run() 末尾汇总告警
        self.skipped_frames = 0

    def get(self, target: int):
        # 逐包容错：偶发坏 GOP 只跳过个别帧，不中断整段解码（详见下方 except）。
        _consecutive = 0
        while self.current < target:
            try:
                self._frame = next(self._iter)
            except StopIteration:
                self._frame = None
                return None
            except self._av.error.InvalidDataError:
                # 坏包：不再让异常冒泡杀掉整个进程（退出码1、[3/3]汇总json根本不写、
                # 之前采样到的几千帧全部作废）。实测 PyAV 的 decode 是 Cython 生成器，
                # 抛异常后该迭代器即耗尽——所以这里的语义是“优雅收敛”：跳过坏包并把帧号
                # 推进一格，若下一包已不可解则 StopIteration 自然结束，run() 照常写出已采到的
                # 关键帧并返回0。坏包在片尾时只损失尾部极少数帧，对分镜墙/剧本几乎无影响。
                self.skipped_frames += 1
                self.current += 1          # 坏包同样推进帧计数，保持与目标帧索引对齐
                _consecutive += 1
                self._frame = None
                if _consecutive > 50:      # 连续坏包过多：判定尾部不可解码，按到末尾处理
                    return None
                continue
            _consecutive = 0
            self.current += 1
        if self._frame is None:
            self.current_time = None
            return None
        self.current_time = self._frame_time_from_frame(self._frame)
        return self._frame.to_ndarray(format="bgr24")

    def _frame_time_from_frame(self, frame) -> Optional[float]:
        pts = getattr(frame, "pts", None)
        if pts is not None:
            time_base = getattr(self.stream, "time_base", None)
            if time_base is not None:
                try:
                    return float(pts * time_base) - self._start_seconds
                except (TypeError, ValueError):
                    pass
        # PyAV 的个别后端没有 pts，但提供 float 秒；仍优先使用帧自带时间。
        frame_time = getattr(frame, "time", None)
        if frame_time is not None:
            try:
                return float(frame_time) - self._start_seconds
            except (TypeError, ValueError):
                pass
        return None

    def frame_time(self, index: int) -> Optional[float]:
        if index == self.current:
            return self.current_time
        return None

    def close(self) -> None:
        try:
            self.container.close()
        except Exception:  # pragma: no cover
            pass


def open_decoder(path: str, params: Optional[Params] = None):
    """按 --decoder 打开顺序解码器（opencv 或 pyav）。"""
    name = getattr(params, "decoder", "opencv") if params is not None else "opencv"
    if name in ("auto", "pyav"):
        try:
            return _PyAvDecoder(path)
        except ImportError:
            if name == "pyav":
                raise SystemExit("未安装 PyAV（pip install av）；--decoder pyav 不允许回退到 OpenCV")
        except Exception as exc:  # pragma: no cover
            if name == "pyav":
                raise SystemExit("PyAV 打不开该文件（%s）；--decoder pyav 不允许回退到 OpenCV" % exc)
    cap = open_capture(path, params)
    if not cap.isOpened():
        raise SystemExit("无法打开视频: %s" % path)
    return _SeqDecoder(cap)


_DECODER_LOGS: List[str] = []      # 收集 ffmpeg 底层告警（跨解码 pass 汇总）
_DECODER_LOG_FILE = None           # 正在写入的告警临时文件（供运行中查询）


@contextlib.contextmanager
def capture_decoder_stderr(collector: Optional[List[str]] = None):
    """临时把 C 层 stderr（ffmpeg 告警）收进缓冲区，避免刷屏；结束后汇总。"""
    global _DECODER_LOG_FILE
    collector = _DECODER_LOGS if collector is None else collector
    tmp = tempfile.TemporaryFile()
    saved = os.dup(2)
    _DECODER_LOG_FILE = tmp
    try:
        os.dup2(tmp.fileno(), 2)
        yield tmp
    finally:
        os.dup2(saved, 2)
        os.close(saved)
        _DECODER_LOG_FILE = None
        tmp.seek(0)
        collector.append(tmp.read().decode("utf-8", "replace"))
        tmp.close()


def decoder_warning_count(chunks: Optional[Sequence[str]] = None) -> int:
    """统计 ffmpeg 底层解码告警条数（swscale slice / 解码错误等）。"""
    if _DECODER_LOG_FILE is not None:          # 运行中：直接读临时文件当前内容
        pos = _DECODER_LOG_FILE.tell()
        _DECODER_LOG_FILE.seek(0)
        text = _DECODER_LOG_FILE.read().decode("utf-8", "replace")
        _DECODER_LOG_FILE.seek(pos)
    else:
        text = "\n".join(chunks if chunks is not None else _DECODER_LOGS)
    keys = ("swscaler", "Slice parameters", "Invalid", "error while decoding")
    return sum(1 for line in text.splitlines() if any(k in line for k in keys))


def refine_boundaries(path: str, starts: Sequence[int], params: Params, fps: float,
                      verbose: bool = True) -> List[int]:
    """把每个切点重新定位到"画面真正切换的那一帧"。

    PySceneDetect 报告的帧号是"帧间 content 分越过阈值的那一帧"，并不总是新镜头首帧：

    * 新镜头首帧与上一镜头尾帧很像（同场景换角度、淡入、编码重复帧）时，
      分数会在第 2 帧才越线 -> 报告帧偏大 1；
    * 切点前有闪白/快速运动/单帧转场时，分数提前越线 -> 报告帧偏小 1~5；
    * FlashFilter 的 MERGE 策略在相邻切点很近时会返回"最后一个超阈值帧" -> 也可能偏大。

    这里在报告帧 ±window 帧内按"相邻两帧差异最大"重新定位，把切点钉回画面实际切换处。
    """
    window = int(params.boundary_refine_window)
    if window <= 0 or len(starts) < 2:
        return list(starts)

    try:
        decoder = open_decoder(path, params)
    except SystemExit:
        return list(starts)
    refined: List[int] = [starts[0]]
    for start in starts[1:]:
        lo, hi = max(1, start - window), start + window
        feats: Dict[int, Sample] = {}
        for idx in range(max(0, lo - 1), hi + 1):
            frame = decoder.get(idx)
            if frame is None:
                break
            feats[idx] = extract_features(frame, params)
        jump = {i: step_score(feats[i - 1], feats[i], params.local_gain)
                for i in range(lo, hi + 1) if i - 1 in feats and i in feats}
        if not jump:
            refined.append(start)
            continue

        peak = max(jump.values())
        # 变化最大的那一帧；数值接近时优先靠近 PySceneDetect 原报告的位置
        best = max(jump, key=lambda i: (jump[i], -abs(i - start)))
        if peak < REFINE_MIN_SCORE:
            refined.append(start)
            continue
        # 滞后回溯：阈值"晚一帧越线"时（相邻两镜头长得很像、新镜头首帧偏暗/偏糊），
        # 向前退到最早的、帧间跳变仍达到『峰值×ratio』的那一帧，即画面开始切换的位置。
        bar = max(REFINE_MIN_SCORE, params.boundary_backoff_ratio * peak)
        candidate = best
        max_back = max(0, int(params.boundary_backoff_max_frames))
        while (max_back > 0 and candidate - 1 >= lo
               and jump.get(candidate - 1, 0.0) >= bar):
            candidate -= 1
            max_back -= 1
        refined.append(candidate)
    decoder.close()

    out: List[int] = [refined[0]]
    for frame in refined[1:]:
        if frame > out[-1] + 1:            # 保证镜头非空
            out.append(frame)
    return out




def filter_false_cuts(path, starts, params, fps, verbose=True):
    threshold = float(getattr(params, 'merge_scene_threshold', 0.0))
    if threshold <= 0 or len(starts) < 3:
        return list(starts)
    try:
        decoder = open_decoder(path, params)
    except SystemExit:
        return list(starts)
    def _hist_corr(a, b):
        h, w = a.shape[:2]
        sw = params.analysis_width
        sh = max(1, int(round(h * sw / w)))
        ha = cv2.cvtColor(cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        hb = cv2.cvtColor(cv2.resize(b, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        ha = cv2.calcHist([ha], [0, 1], None, [30, 32], [0, 180, 0, 256]).astype(np.float32)
        hb = cv2.calcHist([hb], [0, 1], None, [30, 32], [0, 180, 0, 256]).astype(np.float32)
        cv2.normalize(ha, ha)
        cv2.normalize(hb, hb)
        return float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL))
    def _pHash(frame, hash_size=8):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        resized = cv2.resize(gray, (hash_size * 4, hash_size * 4), interpolation=cv2.INTER_AREA)
        dct = cv2.dct(np.float32(resized))
        dct_low = dct[:hash_size, :hash_size]
        median = np.median(dct_low)
        return (dct_low > median).flatten()
    def _pHash_corr(h1, h2):
        return 1.0 - float(np.mean(h1 != h2))
    removed = []
    i = 1
    while i < len(starts):
        cut_frame = starts[i]
        f_before = decoder.get(cut_frame - 1)
        f_after = decoder.get(cut_frame)
        if f_before is None or f_after is None:
            i += 1
            continue
        hsv_corr = _hist_corr(f_before, f_after)
        phash_corr = _pHash_corr(_pHash(f_before), _pHash(f_after))
        if hsv_corr >= threshold and phash_corr >= threshold:
            starts.pop(i)
            removed.append((cut_frame, hsv_corr, phash_corr))
        else:
            i += 1
    decoder.close()
    if verbose and removed:
        print('      global filter: %d false cuts removed (threshold=%.2f), e.g. %s'
              % (len(removed), threshold,
                 [(f, round(h, 3), round(p, 3)) for f, h, p in removed[:5]]))
    return starts


def merge_similar_shots(path: str, starts: List[int], params: Params,
                      fps: float, verbose: bool = True) -> List[int]:
    threshold = float(getattr(params, 'merge_scene_threshold', 0.0))
    if threshold <= 0 or len(starts) < 3:
        return list(starts)
    try:
        decoder = open_decoder(path, params)
    except SystemExit:
        return list(starts)
    def _hist_corr(a, b):
        h, w = a.shape[:2]
        sw = params.analysis_width
        sh = max(1, int(round(h * sw / w)))
        ha = cv2.cvtColor(cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        hb = cv2.cvtColor(cv2.resize(b, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        ha = cv2.calcHist([ha], [0, 1], None, [30, 32], [0, 180, 0, 256]).astype(np.float32)
        hb = cv2.calcHist([hb], [0, 1], None, [30, 32], [0, 180, 0, 256]).astype(np.float32)
        cv2.normalize(ha, ha)
        cv2.normalize(hb, hb)
        return float(cv2.compareHist(ha, hb, cv2.HISTCMP_CORREL))
    def _struct_diff(a, b):
        h, w = a.shape[:2]
        sw = params.analysis_width
        sh = max(1, int(round(h * sw / w)))
        ga = cv2.cvtColor(cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(cv2.resize(b, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        ea = cv2.Canny(ga, 60, 160).astype(np.float32) / 255.0
        eb = cv2.Canny(gb, 60, 160).astype(np.float32) / 255.0
        return float(np.mean(np.abs(ea - eb)))
    merged = []
    kept_s = []
    i = 0
    while i < len(starts) - 1:
        s1, s2 = starts[i], starts[i + 1]
        # Compare LAST frame of shot1 with FIRST frame of shot2
        f1, f2 = decoder.get(s2 - 1), decoder.get(s2)
        if f1 is None or f2 is None:
            i += 1
            continue
        corr = _hist_corr(f1, f2)
        if corr >= threshold:
            struct = _struct_diff(f1, f2)
            if struct < 0.040:
                starts.pop(i + 1)
                merged.append((s1, s2, corr))
            else:
                kept_s.append((s1, s2, corr, struct))
                i += 1
        else:
            i += 1
    decoder.close()
    if verbose and (merged or kept_s):
        print('      scene merge: %d merged, %d kept (structural)' % (len(merged), len(kept_s)))
    return starts

def detect_shots(path: str, params: Params, video_info: Dict[str, object],
                 limit_seconds: Optional[float] = None,
                 verbose: bool = True) -> Tuple[List[Shot], List[float]]:
    """分镜，并把每个镜头规整成 [首帧, 尾帧] 的闭区间。

    返回 ``(shots, frame_times)``：frame_times 是解码序号对应的真实播放秒
    （PTS 映射），供后续输出时间戳使用。
    """
    fps = float(video_info["fps"])
    total_frames = int(video_info["frame_count"] or 0)
    detector_starts, fade_starts, fade_lum_samples, frame_times = _detect_scene_starts(
        path, params, fps, limit_seconds, total_frames)
    starts = sorted(set(detector_starts))
    if not starts:
        starts = [0]
    if starts[0] != 0:
        starts.insert(0, 0)
    # [PSD-ONLY] 跳过淡入/淡出检测和切点重定位
    # (fade detection and refine_boundaries disabled)

    # (stages 2-4 disabled)

    if total_frames:
        starts = [s for s in starts if 0 <= s < total_frames]
    last_allowed = total_frames
    if limit_seconds:
        capped = int(round(limit_seconds * fps))
        last_allowed = min(total_frames, capped) if total_frames else capped
        starts = [s for s in starts if s < last_allowed]
    if not last_allowed:
        raise SystemExit("读不到视频帧数，无法确定最后一个镜头的尾帧；"
                         "可用 --limit-seconds 指定处理范围")

    shots: List[Shot] = []
    for i, start in enumerate(starts):
        end = (starts[i + 1] - 1) if i + 1 < len(starts) else (last_allowed - 1)
        if end < start:
            continue
        shots.append(Shot(shot_id=len(shots) + 1, start_frame=start, end_frame=end))
    return shots, frame_times


_SHOTS_CACHE_VERSION = 3


def _shots_cache_signature(video_path: str, params: Params,
                           video_info: Dict[str, object]) -> Dict[str, object]:
    """分镜缓存签名：视频内容或影响切点/PTS 的参数变化都会失效。"""
    stat = os.stat(video_path)
    return {
        "version": _SHOTS_CACHE_VERSION,
        "video_path": os.path.abspath(video_path),
        "video_size": int(stat.st_size),
        "video_mtime_ns": int(getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1_000_000_000))),
        "fps": round(float(video_info["fps"]), 9),
        "frame_count": int(video_info.get("frame_count") or 0),
        "detector": params.detector,
        "scene_threshold": round(float(params.scene_threshold), 9),
        "min_shot_seconds": round(float(params.min_shot_seconds), 9),
        "frame_skip": int(params.frame_skip),
        "flash_filter": params.flash_filter,
        "fade_split": bool(params.fade_split),
        "auto_downscale": bool(params.auto_downscale),
        "decoder": params.decoder,
        "detector_pipeline": params.detector_pipeline,
        "ffmpeg_fps_mode": FFMPEG_DETECTOR_FPS_MODE,
        "capture_backend": params.capture_backend,
    }


def _load_shots_cache(cache_path: str, signature: Dict[str, object],
                      verbose: bool = True) -> Optional[Tuple[List[Shot], List[Optional[float]]]]:
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            cached = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(cached, dict) or cached.get("signature") != signature:
        return None
    raw_shots = cached.get("shots")
    frame_times = cached.get("frame_times")
    if not isinstance(raw_shots, list) or not isinstance(frame_times, list):
        return None
    if signature["frame_count"] and len(frame_times) != signature["frame_count"]:
        return None
    shots: List[Shot] = []
    for item in raw_shots:
        if not isinstance(item, dict):
            return None
        try:
            shot = Shot(
                shot_id=int(item["shot_id"]),
                start_frame=int(item["start_frame"]),
                end_frame=int(item["end_frame"]),
            )
        except (KeyError, TypeError, ValueError):
            return None
        if shot.shot_id != len(shots) + 1 or shot.start_frame < 0 or shot.end_frame < shot.start_frame:
            return None
        if signature["frame_count"] and shot.end_frame >= signature["frame_count"]:
            return None
        shots.append(shot)
    if not shots:
        return None
    if verbose:
        print("[1/3] 使用分镜缓存：%s（%d 个镜头）" % (cache_path, len(shots)))
    return shots, [None if value is None else float(value) for value in frame_times]


def _save_shots_cache(cache_path: str, signature: Dict[str, object],
                      shots: Sequence[Shot], frame_times: Sequence[Optional[float]]) -> None:
    payload = {
        "signature": signature,
        "shots": [
            {
                "shot_id": shot.shot_id,
                "start_frame": shot.start_frame,
                "end_frame": shot.end_frame,
            }
            for shot in shots
        ],
        "frame_times": list(frame_times),
    }
    cache_dir = os.path.dirname(os.path.abspath(cache_path))
    os.makedirs(cache_dir, exist_ok=True)
    tmp_path = cache_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, allow_nan=False)
    os.replace(tmp_path, cache_path)


# --------------------------------------------------------------------------------------
# 2) 采样帧特征 + 差异度量
# --------------------------------------------------------------------------------------

_TILE_N = 16                       # 分块数（16x16）：足够细，小物体移动也能被看见
_FEATURE_W, _FEATURE_H = 128, 72   # 跨帧两两比较用的紧凑灰度特征尺寸


@dataclass(eq=False)
class Sample:
    """一个分析采样帧。紧凑特征常驻内存；原图 JPEG 只对 raw 候选帧保留。"""

    frame_index: int
    timestamp_seconds: Optional[float] = None
    is_raw: bool = False
    raw_index: int = 0
    jpeg: Optional[bytes] = None
    sharpness: float = 0.0
    gray: Optional[np.ndarray] = None      # (H, W) uint8，紧凑灰度
    hist: Optional[np.ndarray] = None      # HSV 2D 直方图（L1 归一化）
    tiles: Optional[np.ndarray] = None     # (N, N) float32，块均值 / 255
    edges: Optional[np.ndarray] = None     # (N, N) float32，块边缘密度 / 255
    step: Dict[str, float] = field(default_factory=dict)   # 与上一个采样帧的差异


def extract_features(frame_bgr: np.ndarray, params: Params) -> Sample:
    """把一帧压成打分用的紧凑特征。"""
    h, w = frame_bgr.shape[:2]
    if w > params.analysis_width:
        scale = params.analysis_width / float(w)
        frame_small = cv2.resize(
            frame_bgr, (params.analysis_width, max(1, int(round(h * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        frame_small = frame_bgr

    gray = cv2.cvtColor(frame_small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    hsv = cv2.cvtColor(frame_small, cv2.COLOR_BGR2HSV)

    hist = cv2.calcHist([hsv], [0, 1], None, [30, 32], [0, 180, 0, 256]).astype(np.float32)
    total = float(hist.sum())
    if total > 0:
        hist /= total

    tiles = cv2.resize(gray, (_TILE_N, _TILE_N), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    edges = cv2.resize(cv2.Canny(gray, 60, 160), (_TILE_N, _TILE_N),
                       interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    gray_feat = cv2.resize(gray, (_FEATURE_W, _FEATURE_H), interpolation=cv2.INTER_AREA)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())

    return Sample(frame_index=-1, sharpness=sharpness, gray=gray_feat,
                  hist=hist, tiles=tiles, edges=edges)


def _diff(a: Sample, b: Sample) -> Dict[str, float]:
    """两个采样帧的差异分量，全部 0-1。

    * ``gray_diff`` / ``tile_diff`` / ``edge_diff`` / ``hist_diff`` 是全局量（均值口径）
    * ``local_diff`` 是局部量：取变化最大的前 K 个分块的均值，
      这样"小物体入画/移动"这类只影响局部但信息量很大的事件不会被全局平均稀释掉。
    """
    hist = float(0.5 * np.abs(a.hist - b.hist).sum())
    gray = float(np.abs(a.gray.astype(np.int16) - b.gray.astype(np.int16)).mean() / 255.0)
    tile_parts = np.abs(a.tiles - b.tiles)
    edge_parts = np.abs(a.edges - b.edges)
    edge = float(edge_parts.mean())
    k = LOCAL_TOP_K_DEFAULT
    local_tile = float(np.sort(tile_parts.ravel())[-k:].mean())
    local_edge = float(np.sort(edge_parts.ravel())[-k:].mean())
    return {
        "hist_diff": min(hist, 1.0),
        "gray_diff": min(gray, 1.0),
        "tile_diff": min(float(tile_parts.mean()), 1.0),
        "edge_diff": min(edge, 1.0),
        "local_diff": min(max(local_tile, local_edge), 1.0),
    }


def _weighted(d: Dict[str, float]) -> float:
    """全局综合变化量 0-1（参考 PySceneDetect 的权重思路）。"""
    return (0.45 * d.get("hist_diff", 0.0) + 0.30 * d.get("gray_diff", 0.0)
            + 0.15 * d.get("tile_diff", 0.0) + 0.10 * d.get("edge_diff", 0.0))


def _distance01(d: Dict[str, float], local_gain: float = LOCAL_GAIN_DEFAULT) -> float:
    """综合差异 0-1 = max(全局变化, 放大后的局部变化)。

    关键帧抽取的全部阈值（strong_min / dedup_threshold / raw_min_change）都作用在这个量上。
    """
    return float(min(1.0, max(_weighted(d), local_gain * d.get("local_diff", 0.0))))


def pair_distance(a: Sample, b: Sample, local_gain: float = LOCAL_GAIN_DEFAULT) -> Dict[str, float]:
    """两帧的差异分量 + 综合差异分(0-100)。"""
    d = _diff(a, b)
    d["score"] = 100.0 * _distance01(d, local_gain)
    return d


def step_score(a: Sample, b: Sample, local_gain: float = LOCAL_GAIN_DEFAULT) -> float:
    """两帧综合差异分，0-100。"""
    return 100.0 * _distance01(_diff(a, b), local_gain)


def global_score(a: Sample, b: Sample) -> float:
    """只看全局变化（不含局部放大）的差异分 0-100。

    局部放大量在"小物体移动"时很快就饱和，不适合用来做"最有代表性的中间帧"这类
    需要单调性的判断，所以这里单独保留一个全局口径。
    """
    return 100.0 * min(1.0, _weighted(_diff(a, b)))


def visual_change_score(d: Dict[str, float]) -> float:
    """单帧"变化活跃度" 0-1（综合变化 + 局部变化），供下游按剧烈程度筛选。"""
    return float(min(1.0, 1.8 * _weighted(d) + 0.35 * d.get("local_diff", 0.0)))


def action_score(d: Dict[str, float]) -> int:
    """单帧动作/运动强度 0-1024（整型，用于排序与阈值）。"""
    raw = 0.6 * d.get("gray_diff", 0.0) + 0.4 * d.get("local_diff", 0.0)
    return int(round(1024.0 * min(1.0, raw)))


def _sharpness_norm(sharp: float) -> float:
    """清晰度归一化到 0-1：越大越锐利（用于避开运动模糊/转场帧）。"""
    return float(min(1.0, max(0.0, (sharp - 20.0) / 480.0)))




# --------------------------------------------------------------------------------------
# 3) 关键帧选择
# --------------------------------------------------------------------------------------


@dataclass(eq=False)
class Picked:
    sample: Sample
    reasons: set
    selection_reason: str
    role: str = ""
    forced_middle: bool = False


def _is_duplicate(cand: Sample, picked: Sequence[Picked], params: Params) -> bool:
    """与"时间上最近的若干已选关键帧"里任意一个近似相同 -> 信息已被覆盖，视为重复帧。

    * 比较对象取时间上最近的 dedup_window 个（而不是最后加入的）：
      这样镜头尾帧不会把中间新出现的事件误判成"已经拍过"。
    * 用"任意一个"而不是"全部"：2 帧周期频闪、来回摇镜、回到同一画面等
      周期性内容不会每来一次就多收一帧。
    """
    # Chain dedup: compare only against the last picked frame before cand
    prev_picked = [p.sample for p in picked if p.sample.frame_index < cand.frame_index]
    if not prev_picked:
        return False
    prev = prev_picked[-1]
    return step_score(cand, prev, params.local_gain) < params.dedup_threshold


def _prune_to_budget(picked: List[Picked], budget: int, params: Params) -> List[Picked]:
    """帧数超过预算时，反复丢掉"最冗余"的中间帧。

    冗余度 = 该帧与相邻保留帧中较近那个的差异；越小说明它的信息已被邻居覆盖。
    首帧、尾帧和被指定为"代表性中间帧"的帧不参与丢弃。
    """
    head, tail = picked[0], picked[-1]
    interior = list(picked[1:-1])
    while len(interior) + 2 > budget:
        removable = [i for i, p in enumerate(interior) if not p.forced_middle]
        if not removable:
            break
        worst_idx, worst_score = removable[0], None
        for i in removable:
            left = interior[i - 1].sample if i > 0 else head.sample
            right = interior[i + 1].sample if i + 1 < len(interior) else tail.sample
            score = min(step_score(interior[i].sample, left, params.local_gain),
                        step_score(interior[i].sample, right, params.local_gain))
            if worst_score is None or score < worst_score:
                worst_idx, worst_score = i, score
        interior.pop(worst_idx)
    return [head] + interior + [tail]


def select_keyframes(shot: Shot, samples: Sequence[Sample], params: Params,
                     fps: float, budget: Optional[int] = None) -> List[Picked]:
    """在一个镜头的 raw 候选帧上做内容自适应选择。"""
    if not samples:
        return []

    if budget is None:
        budget = params.max_keyframes_per_shot or 0

    first, last = samples[0], samples[-1]
    # 先只放首帧；尾帧等扫描结束后再补，避免"时间在后面的尾帧"把中途新出现的事件判成重复
    picked: List[Picked] = [
        Picked(sample=first, reasons={REASON_FIRST}, selection_reason=SEL_FIRST, role=ROLE_FIRST),
    ]

    interior: List[Sample] = list(samples[1:-1]) if last is not first else []
    position = {s.frame_index: i for i, s in enumerate(interior)}
    window_frames = max(1, int(round(params.peak_window_seconds * fps)))

    ref = first
    i = 0
    while i < len(interior):
        cur = interior[i]
        chain = step_score(cur, ref, KEYFRAME_LOCAL_GAIN)
        gap_seconds = (cur.frame_index - ref.frame_index) / fps
        if TRACE:
            print("    [trace] cur=%-6d ref=%-6d chain=%6.1f gap=%5.2fs"
                  % (cur.frame_index, ref.frame_index, chain, gap_seconds))

        if chain >= params.strong_min:
            trigger = REASON_VISUAL_CHANGE
        elif params.soft_min > 0 and chain >= params.soft_min:
            trigger = REASON_VISUAL_CHANGE
        else:
            i += 1
            continue

        # 触发点邻域内取信息峰值：变化大 + 画面清晰（避开运动模糊/转场帧）
        neighborhood = [
            s for s in interior
            if abs(s.frame_index - cur.frame_index) <= window_frames
            and s.frame_index > ref.frame_index
        ] or [cur]
        best = max(
            neighborhood,
            key=lambda s: (0.85 * step_score(s, ref, KEYFRAME_LOCAL_GAIN)
                           + 0.15 * 100.0 * _sharpness_norm(s.sharpness),
                           -abs(s.frame_index - cur.frame_index)),
        )

        if _is_duplicate(best, picked, params):
            if TRACE:
                print("    [trace]   -> dup, skip best=%d (ref:=%d)"
                      % (best.frame_index, best.frame_index))
            ref = best                      # 与已选帧近似重复 -> 只推进参考点
            i = position[best.frame_index] + 1
            continue

        action_like = bool(
            best.step and best.step.get("local_diff", 0.0) > 0.05
            and best.step.get("gray_diff", 0.0) > 0.03
        )
        selection_reason = SEL_LOCAL_ACTION if action_like else SEL_VISUAL_CHANGE
        reasons = {trigger}
        if step_score(best, ref, KEYFRAME_LOCAL_GAIN) >= params.strong_min:
            reasons.add(REASON_VISUAL_CHANGE)     # 保底触发、但真正选中的是强变化帧
        if selection_reason == SEL_MIDDLE:
            reasons.add(REASON_MIDDLE)            # 作为"代表性中间帧"收下的保底帧
        picked.append(Picked(sample=best, reasons=reasons, selection_reason=selection_reason))
        if TRACE:
            print("    [trace]   -> PICK best=%d (%s, d_ref=%.1f)"
                  % (best.frame_index, selection_reason, step_score(best, ref, KEYFRAME_LOCAL_GAIN)))
        ref = best
        i = position[best.frame_index] + 1

    if last is not first:
        picked.append(Picked(sample=last, reasons={REASON_LAST}, selection_reason=SEL_LAST,
                             role=ROLE_LAST))

    # --- 代表性中间帧：镜头中段必须有信息点（否则视觉模型看不到中间发生了什么） --------
    if interior:
        center = (first.frame_index + last.frame_index) / 2.0

        def _mid_key(s: Sample):
            # "与首尾都最不相同"的帧即最有代表性的中间帧；画面几乎不变时退化为时间中点
            return (min(global_score(s, first), global_score(s, last)),
                    -abs(s.frame_index - center))

        best_mid = max(interior, key=_mid_key)
        boundary_min = min(global_score(best_mid, first), global_score(best_mid, last))
        mid_lo = first.frame_index + (last.frame_index - first.frame_index) / 3.0
        mid_hi = first.frame_index + (last.frame_index - first.frame_index) * 2.0 / 3.0
        interior_picks = picked[1:-1] if last is not first else picked[1:]
        has_center = any(mid_lo <= p.sample.frame_index <= mid_hi for p in interior_picks)

        if not interior_picks:
            if boundary_min < params.dedup_threshold and params.middle_frame_policy == "always":
                # 整段几乎没变化（黑场/静止画面）-> 取时间中点作为代表帧
                mid_frame = (first.frame_index + last.frame_index) // 2
                best_mid = min(interior, key=lambda s: abs(s.frame_index - mid_frame))
                picked.append(Picked(sample=best_mid, reasons={REASON_MIDDLE},
                                     selection_reason=SEL_MIDDLE, role=ROLE_MIDDLE,
                                     forced_middle=True))
            elif boundary_min >= params.dedup_threshold:
                picked.append(Picked(sample=best_mid, reasons={REASON_MIDDLE},
                                     selection_reason=SEL_FORCED_MIDDLE, role=ROLE_MIDDLE,
                                     forced_middle=True))
        elif not has_center:
            # 这一帧可能已经被当作变化帧收过了：那就把它提升为"代表性中间帧"。
            # 绝不能再插一条指向同一帧的关键帧（会出现两个 _id 指向同一张图，图片只写出一份）
            existing = next((p for p in picked if p.sample.frame_index == best_mid.frame_index),
                            None)
            if existing is not None:
                existing.reasons = existing.reasons | {REASON_MIDDLE}
                existing.forced_middle = True
                existing.role = ROLE_MIDDLE
            elif not _is_duplicate(best_mid, picked, params):
                # 中途有收帧但都在两端 -> 补一个中段信息点
                picked.append(Picked(sample=best_mid, reasons={REASON_MIDDLE},
                                     selection_reason=SEL_FORCED_MIDDLE, role=ROLE_MIDDLE,
                                     forced_middle=True))

    # --- 断点补帧：链上相邻关键帧跳变过大时中间补一帧 --------------------------------
    if params.chain_gap_threshold > 0 and len(picked) > 2:
        extras: List[Picked] = []
        ordered = sorted(picked, key=lambda p: p.sample.frame_index)
        for left, right in zip(ordered, ordered[1:]):
            if step_score(left.sample, right.sample, KEYFRAME_LOCAL_GAIN) < params.chain_gap_threshold:
                continue
            between = [
                s for s in interior
                if left.sample.frame_index < s.frame_index < right.sample.frame_index
            ]
            if not between:
                continue
            bridge = max(between,
                         key=lambda s: min(step_score(s, left.sample, KEYFRAME_LOCAL_GAIN),
                                           step_score(s, right.sample, KEYFRAME_LOCAL_GAIN)))
            # 只在"桥梁帧本身有信息量"时才补：否则只是无意义地插帧
            informative = min(step_score(bridge, left.sample, KEYFRAME_LOCAL_GAIN),
                              step_score(bridge, right.sample, KEYFRAME_LOCAL_GAIN))
            if informative < params.dedup_threshold or _is_duplicate(bridge, picked, params):
                continue
            extras.append(Picked(sample=bridge, reasons={REASON_VISUAL_CHANGE},
                                 selection_reason=SEL_CHAIN_DISTINCT))
        picked.extend(extras)

    picked.sort(key=lambda p: p.sample.frame_index)

    # 兜底去重：同一帧只能有一条关键帧记录（否则会出现两个 _id 指向同一张图，
    # 第二张图因为 JPEG 已释放而落不了盘）
    seen_frames = set()
    unique_picks: List[Picked] = []
    for item in picked:
        if item.sample.frame_index in seen_frames:
            continue
        seen_frames.add(item.sample.frame_index)
        unique_picks.append(item)
    picked = unique_picks

    # --- 密度治理：超过预算时丢掉最冗余的中间帧 --------------------------------------
    if budget and len(picked) > budget:
        picked = _prune_to_budget(picked, budget, params)

    # --- 角色/原因收尾（词表与参考文件一致） -----------------------------------------
    for idx, p in enumerate(picked):
        if idx == 0:
            p.role, p.reasons, p.selection_reason = ROLE_FIRST, {REASON_FIRST}, SEL_FIRST
        elif idx == len(picked) - 1:
            p.role, p.reasons, p.selection_reason = ROLE_LAST, {REASON_LAST}, SEL_LAST
        else:
            if p.forced_middle:
                p.reasons = p.reasons | {REASON_MIDDLE}
            p.role = ROLE_MIDDLE if REASON_MIDDLE in p.reasons else ""
    return picked


# --------------------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------------------


def _decode_at(source, targets: Sequence[int]):
    """顺序解码：只对目标帧取图，其余帧跳过（很快）。

    ``source`` 可以是 cv2.VideoCapture，也可以已经是一个顺序解码器。
    """
    decoder = source if hasattr(source, "get") else _SeqDecoder(source)
    for target in targets:
        if target <= decoder.current:
            continue
        frame = decoder.get(target)
        if frame is None:
            return
        yield target, frame, decoder.frame_time(target)


def _resize_to_width(frame: np.ndarray, width: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if w <= width:
        return frame
    scale = width / float(w)
    return cv2.resize(frame, (width, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)


def encode_jpeg(frame_bgr: np.ndarray, quality: int, width: int) -> Optional[bytes]:
    """把一帧编码成 JPEG；cv2 偶发失败时用连续内存重试、再用 Pillow 兜底。"""
    img = _resize_to_width(frame_bgr, width)
    for attempt in range(2):
        ok, buf = cv2.imencode(
            ".jpg", img if attempt == 0 else np.ascontiguousarray(img),
            [int(cv2.IMWRITE_JPEG_QUALITY), int(quality) if attempt == 0 else max(60, quality - 25)],
        )
        if ok and buf is not None:
            return buf.tobytes()
    try:
        from PIL import Image
        import io
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        out = io.BytesIO()
        Image.fromarray(rgb).save(out, format="JPEG", quality=int(quality))
        return out.getvalue()
    except Exception:
        return None


_OUTPUT_PATTERNS = ("keyframes/keyframe_*.jpg",
                    "keyframe_overviews/keyframe_overview_*.jpg",
                    "keyframes_*.json")


def inspect_output_dir(out_dir: str) -> Dict[str, int]:
    """看看目标目录里是不是已经有上一次运行留下的文件。"""
    return {
        "keyframes": len(glob.glob(os.path.join(out_dir, _OUTPUT_PATTERNS[0]))),
        "overviews": len(glob.glob(os.path.join(out_dir, _OUTPUT_PATTERNS[1]))),
        "json": len(glob.glob(os.path.join(out_dir, _OUTPUT_PATTERNS[2]))),
    }


def clean_output_dir(out_dir: str) -> int:
    """删掉上一次运行写下的关键帧/概览图/JSON（只删本工具自己命名的文件）。"""
    removed = 0
    for pattern in _OUTPUT_PATTERNS:
        for path in glob.glob(os.path.join(out_dir, pattern)):
            try:
                os.remove(path)
                removed += 1
            except OSError:
                pass
    return removed


def _rel(path: str, root: str) -> str:
    """生成写入 JSON 的相对路径（统一用 /，Windows 上也能被下游拼接）。"""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    except ValueError:
        return path.replace("\\", "/")
    return rel.replace("\\", "/")


def run(video_path: str, out_dir: str, params: Params, *, project_root: str,
        limit_seconds: Optional[float] = None, json_name: Optional[str] = None,
        print_plan: bool = False, verbose: bool = True, write_raw: bool = False,
        write_run_config: bool = False) -> dict:
    """完整跑一遍：分镜 -> 采样打raw标签 -> 选关键帧 -> 写图 -> 写 JSON。"""
    started = time.time()
    video_info = probe_video(video_path, params)
    fps = float(video_info["fps"])
    if limit_seconds:
        capped = int(round(limit_seconds * fps))
        video_info["frame_count"] = min(int(video_info["frame_count"]), capped) \
            if video_info["frame_count"] else capped
        video_info["duration_seconds"] = video_info["frame_count"] / fps

    shots: Optional[List[Shot]] = None
    frame_times: Optional[List[Optional[float]]] = None
    detect_started = time.time()
    cache_path = os.path.abspath(params.shots_cache) if params.shots_cache else None
    if cache_path:
        signature = _shots_cache_signature(video_path, params, video_info)
        cached = _load_shots_cache(cache_path, signature, verbose=verbose)
        if cached is not None:
            shots, frame_times = cached
    if shots is None or frame_times is None:
        if verbose:
            print("[1/3] 分镜检测 (PySceneDetect %s, threshold %.3f -> %.1f, min_shot %.2fs)"
                  % (params.detector, params.scene_threshold, params.scene_threshold * 100,
                     params.min_shot_seconds))
        shots, frame_times = detect_shots(video_path, params, video_info,
                                          limit_seconds=limit_seconds,
                                          verbose=verbose)
        if cache_path:
            try:
                if os.environ.get("DETECTOR_PROGRESS"):
                    print("[cache] saving shots=%d frame_times=%d"
                          % (len(shots), len(frame_times)), flush=True)
                _save_shots_cache(cache_path, signature, shots, frame_times)
                if os.environ.get("DETECTOR_PROGRESS"):
                    print("[cache] saved", flush=True)
                if verbose:
                    print("      已保存分镜缓存：%s" % cache_path)
            except OSError as exc:
                if verbose:
                    sys.stderr.write("      分镜缓存写入失败：%s\n" % exc)
    detect_elapsed = time.time() - detect_started
    if os.environ.get("DETECTOR_PROGRESS"):
        print("[cache] detect_elapsed=%.1fs" % detect_elapsed, flush=True)
    if frame_times and video_info["frame_count"]:
        video_info["duration_seconds"] = _frame_time(
            frame_times, fps, int(video_info["frame_count"]) - 1)
    if verbose:
        print("      %d 个镜头 | %.4f fps | %d 帧 | %s"
              % (len(shots), fps, video_info["frame_count"],
                 format_timecode(video_info["duration_seconds"])))
    if print_plan:
        for s in shots:
            print("  #%-4d %s -> %s  (%.2fs, %d 帧)"
                  % (s.shot_id,
                     format_timecode(_frame_time(frame_times, fps, s.start_frame)),
                     format_timecode(_frame_time(frame_times, fps, s.end_frame)),
                     _shot_duration(frame_times, fps, s.start_frame, s.end_frame),
                     s.end_frame - s.start_frame + 1))
        return {"shot_count": len(shots)}

    step = params.analysis_step(fps)
    keyframes_dir = os.path.join(out_dir, "keyframes")
    overview_dir = os.path.join(out_dir, "keyframe_overviews")
    os.makedirs(keyframes_dir, exist_ok=True)
    os.makedirs(overview_dir, exist_ok=True)

    # 输出目录卫生：同一个目录多次跑会把同名 id、不同时间戳的图片混在一起
    # （列表里就会出现"id 重复、时间不连续"的假象）。
    existing = inspect_output_dir(out_dir)
    if params.clean_output and any(existing.values()):
        removed = clean_output_dir(out_dir)
        if verbose:
            print("      已清理上一次输出的 %d 个文件（关键帧/概览图/JSON）" % removed)
    elif any(existing.values()) and verbose:
        print("      注意：%s 里已有上一次运行的文件（关键帧 %d、概览图 %d、JSON %d）。"
              % (out_dir, existing["keyframes"], existing["overviews"], existing["json"]))
        print("      本次会追加写入：同一个 id 会出现多份不同时间戳的图片。"
              "建议加 --timestamped（每次新建 run_日期_时间/ 目录）或 --clean-output。")
    raw_dir = os.path.join(out_dir, "raw_frames")
    if write_raw:
        os.makedirs(raw_dir, exist_ok=True)

    # 所有需要分析的采样帧（按时间顺序）；每个镜头额外强制一个"中点采样"，
    # 保证再怎么静态的镜头也至少有 3 个候选帧（首/中/尾）。
    schedule: List[Tuple[int, int]] = []
    forced_frames = set()
    for idx, shot in enumerate(shots):
        pts = list(range(shot.start_frame, shot.end_frame + 1, step))
        if not pts or pts[-1] != shot.end_frame:
            pts.append(shot.end_frame)
        mid = shot.start_frame + ((shot.end_frame - shot.start_frame) // 2 // step) * step
        pts.append(mid)
        forced_frames.add(mid)
        for f in pts:
            schedule.append((idx, f))
    schedule = sorted(set(schedule))
    shot_of_target = {f: idx for idx, f in schedule}

    if verbose:
        print("[2/3] 分析采样 + 关键帧选择（每 %d 帧一个采样点，保底间隔 %.1fs）..."
              % (step, params.max_gap_seconds))
    sample_started = time.time()

    total_len = max(1, sum(s.end_frame - s.start_frame + 1 for s in shots))
    all_keyframes: List[dict] = []
    raw_counter = 0
    sampled = 0
    next_id = 1
    prev_sample: Optional[Sample] = None
    prev_shot_idx = -1
    bucket: List[Sample] = []
    shot_raw_counts: Dict[int, int] = {}
    shot_boundary_samples: Dict[int, Tuple[Sample, Sample]] = {}
    missing_images = 0
    encode_failures = 0

    def flush(shot_idx: int) -> None:
        nonlocal next_id, bucket, missing_images
        if shot_idx < 0 or not bucket:
            bucket = []
            return
        shot = shots[shot_idx]
        shot_raw_counts[shot_idx] = len(bucket)
        shot_boundary_samples[shot_idx] = (bucket[0], bucket[-1])

        # 单镜头关键帧预算：按"最小平均间隔"给密度上限，再受全局/单镜头上限约束
        shot_len = shot.end_frame - shot.start_frame + 1
        duration = shot_len / fps
        budget = max(3, int(math.ceil(duration / max(0.05, params.min_keyframe_interval))))
        if params.max_frames > 0:
            budget = min(budget, max(3, int(round(params.max_frames * shot_len / total_len))))
        if params.max_keyframes_per_shot:
            budget = min(budget, max(3, params.max_keyframes_per_shot))

        emitted_frames = set()
        for pick in select_keyframes(shot, bucket, params, fps, budget=budget):
            s = pick.sample
            if s.frame_index in emitted_frames:      # 同一帧只写一条（兜底）
                continue
            emitted_frames.add(s.frame_index)
            t = s.timestamp_seconds
            if t is None:
                t = _frame_time(frame_times, fps, s.frame_index)
            fname = "keyframe_%04d_t_%010dms.jpg" % (next_id, int(round(t * 1000)))
            if s.jpeg is not None:
                with open(os.path.join(keyframes_dir, fname), "wb") as fh:
                    fh.write(s.jpeg)
                s.jpeg = None          # 已落盘，及时释放内存（长片可有几千帧）
            else:
                missing_images += 1
            all_keyframes.append({
                "_id": next_id,
                "shot_id": shot.shot_id,
                "_frame": s.frame_index,
                "_sample": s,
                "_reasons": pick.reasons,
                "_selection_reason": pick.selection_reason,
                "_role": pick.role,
                "_image_filename": fname,
            })
            next_id += 1
        bucket = []

    decoder = open_decoder(video_path, params)
    for frame_index, frame_bgr, frame_timestamp in _decode_at(decoder, [f for _i, f in schedule]):
        sampled += 1
        if sampled % 50 == 0:
            print(
                f"[kf-sample] progress={sampled} total={len(schedule)} sampled={sampled} candidates={raw_counter}",
                flush=True,
            )
        _prog("sample", sampled, len(schedule))
        shot_idx = shot_of_target[frame_index]
        if shot_idx != prev_shot_idx:
            flush(prev_shot_idx)
            prev_shot_idx = shot_idx

        sample = extract_features(frame_bgr, params)
        sample.frame_index = frame_index
        sample.timestamp_seconds = frame_timestamp
        sample.step = _diff(prev_sample, sample) if prev_sample is not None else {}

        # raw 候选帧：相对上一个 raw 帧变化够大，或间隔太久（保底）
        keep_raw = not bucket
        if not keep_raw:
            last_raw = bucket[-1]
            change = step_score(sample, last_raw, params.local_gain)
            gap = (frame_index - last_raw.frame_index) / fps
            keep_raw = change >= params.raw_min_change or gap >= params.max_gap_seconds
        if frame_index == shots[shot_idx].end_frame or frame_index in forced_frames:
            keep_raw = True

        if keep_raw:
            raw_counter += 1
            sample.is_raw = True
            sample.raw_index = raw_counter
            jpeg_bytes = encode_jpeg(frame_bgr, params.jpeg_quality, params.image_width)
            if jpeg_bytes is not None:
                sample.jpeg = jpeg_bytes
                if write_raw:
                    with open(os.path.join(raw_dir, "raw_%05d.jpg" % raw_counter), "wb") as fh:
                        fh.write(sample.jpeg)
            else:
                encode_failures += 1
            bucket.append(sample)
        prev_sample = sample

    flush(prev_shot_idx)
    decoder.close()
    sample_elapsed = time.time() - sample_started

    if verbose:
        print("      采样 %d 帧 -> raw 候选 %d 帧 -> 关键帧 %d 个 (%.1fs)"
              % (sampled, raw_counter, len(all_keyframes), time.time() - started))
        print("      分镜阶段 %.1fs | 采样阶段 %.1fs"
              % (detect_elapsed, sample_elapsed))

    # --- 覆盖率 / 警告 ----------------------------------------------------------------
    issues: List[str] = []      # 影响完整性的问题
    notes: List[str] = []       # 只是提示
    if video_info.get("counted_frames"):
        notes.append("容器未提供帧数，已解码计数 %d 帧" % video_info["counted_frames"])
    decoded_size = video_info.get("decoded_size")
    declared_size = video_info.get("declared_size")
    if decoded_size and declared_size and tuple(decoded_size) != tuple(declared_size):
        issues.append("解码尺寸 %sx%s 与容器声明 %sx%s 不一致（解码器可能有问题）"
                      % (decoded_size[0], decoded_size[1], declared_size[0], declared_size[1]))
    if not decoded_size:
        issues.append("首帧解码失败，请检查解码器/后端（可试 --capture-backend ffmpeg）")
    decoder_warnings = decoder_warning_count()
    if decoder_warnings:
        notes.append("ffmpeg 解码告警 %d 条（常见于片子里插了不同分辨率/尺寸的片段；"
                     "OpenCV 解码会在这些片段卡住并重复返回同一帧，"
                     "建议加 --decoder pyav，或把片子重新编码成统一尺寸）" % decoder_warnings)
    if video_info["frame_count"] and shots and shots[-1].end_frame < int(video_info["frame_count"]) - 1:
        issues.append("解码在最后一帧之前结束：尾部 %d 帧未覆盖"
                      % (int(video_info["frame_count"]) - 1 - shots[-1].end_frame))
    if missing_images:
        issues.append("%d 个关键帧 JPEG 编码失败" % missing_images)
    if encode_failures:
        notes.append("%d 帧 JPEG 编码失败（已用 Pillow 兜底重试，最终仍失败的帧不会影响其它帧）"
                     % encode_failures)
    # PyAV 逐包容错：统计因坏包跳过的帧。少量跳过=偶发坏 GOP，不影响整体；
    # 比例过高才当作完整性问题报出来，提示源文件可能严重损坏。
    skipped = getattr(decoder, "skipped_frames", 0)
    if skipped:
        total_target = sampled or 1
        if skipped >= 200 or skipped >= total_target * 0.05:
            issues.append("源文件疑似损坏：解码容错跳过 %d 帧（占采样目标 %.1f%%），"
                          "建议用 ffmpeg 重封装/重新编码后再抽" % (skipped, 100.0*skipped/total_target))
        else:
            notes.append("解码容错跳过 %d 个坏帧（源文件个别 GOP 损坏，已自动跳过，不影响抽帧）" % skipped)
    if not all_keyframes:
        issues.append("没有抽到任何关键帧")
    warning = "；".join(issues + notes)

    last_frame_index = all_keyframes[-1]["_frame"] if all_keyframes else 0
    coverage_seconds = _frame_time(frame_times, fps, last_frame_index)
    coverage_complete = bool(all_keyframes) and not issues

    # --- segment：与相邻关键帧时间的中点 = 该关键帧代表的时间区间 ----------------------
    for i, kf in enumerate(all_keyframes):
        start_f = 0.0 if i == 0 else (all_keyframes[i - 1]["_frame"] + kf["_frame"]) / 2.0
        end_f = (kf["_frame"] + 0.5) if i == len(all_keyframes) - 1 else \
            (kf["_frame"] + all_keyframes[i + 1]["_frame"]) / 2.0
        kf["_segment_start"] = _frame_time_frac(frame_times, fps, start_f)
        kf["_segment_end"] = _frame_time_frac(frame_times, fps, end_f)

    rel_keyframe_dir = _rel(keyframes_dir, project_root)
    rel_overview_dir = _rel(overview_dir, project_root)
    per_sheet = max(1, params.overview_rows * params.overview_cols)

    # --- 逐帧记录 --------------------------------------------------------------------
    frames_out: List[dict] = []
    by_shot: Dict[int, List[dict]] = {}
    for i, kf in enumerate(all_keyframes):
        shot = shots[kf["shot_id"] - 1]
        first_sample, last_sample = shot_boundary_samples[kf["shot_id"] - 1]
        prev_kf = all_keyframes[i - 1] if i > 0 else None
        next_kf = all_keyframes[i + 1] if i + 1 < len(all_keyframes) else None
        rec = build_frame_record(
            kf=kf, sample=kf["_sample"], shot=shot, fps=fps, params=params,
            frame_times=frame_times,
            first_sample=first_sample, last_sample=last_sample,
            chain_d=_diff(prev_kf["_sample"], kf["_sample"]) if prev_kf else None,
            tail_d=_diff(next_kf["_sample"], kf["_sample"]) if next_kf else None,
            keyframes_dir=rel_keyframe_dir, per_sheet=per_sheet,
            coverage_seconds=coverage_seconds, coverage_complete=coverage_complete,
        )
        frames_out.append(rec)
        by_shot.setdefault(shot.shot_id, []).append(rec)

    for shot in shots:
        shot.keyframes = by_shot.get(shot.shot_id, [])
        shot.raw_frame_count = shot_raw_counts.get(shot.shot_id - 1, 0)

    # --- 概览拼图 --------------------------------------------------------------------
    overview_started = time.time()
    if params.skip_overviews:
        sheet_count, sheets = 0, []
        if verbose:
            print("      跳过概览图生成（--skip-overviews）")
    else:
        sheet_count, sheets = build_overviews(
            all_keyframes, keyframes_dir, overview_dir, params, fps,
            frame_times=frame_times,
            project_root=project_root, verbose=verbose,
        )
    overview_elapsed = time.time() - overview_started

    result = {
        "metadata": {
            "stage": "keyframe_extraction",
            "video_path": video_path,
            "source_video_name": os.path.basename(video_path),
            "video_info": {
                "path": video_info["path"],
                "fps": round(float(video_info["fps"]), 10),
                "frame_count": int(video_info["frame_count"]),
                "duration_seconds": round(float(video_info["duration_seconds"]), 9),
                "width": int(video_info["width"]),
                "height": int(video_info["height"]),
                "has_audio": bool(video_info["has_audio"]),
                "has_subtitle": bool(video_info["has_subtitle"]),
            },
            "raw_frame_count": raw_counter,
            "shot_count": len(shots),
            "keyframe_count": len(frames_out),
            "extraction_coverage_seconds": round(coverage_seconds, 9),
            "extraction_coverage_formatted": format_timecode(coverage_seconds),
            "extraction_complete": coverage_complete,
            "warning": warning,
            "time_base": ("pts" if any(t is not None for t in frame_times)
                          else "frame_rate"),
            "parameters": params.canonical(),
            "overview_dir": rel_overview_dir,
            "overview_sheet_count": sheet_count,
            "overview_sheets": sheets,
        },
        "shots": [_shot_record(s, fps, frame_times) for s in shots],
        "frames": frames_out,
    }

    if json_name is None:
        json_name = "keyframes_%d_%s.json" % (
            int(time.time() * 1000),
            "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4)),
        )
    json_path = os.path.join(out_dir, json_name)
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(_round_floats(result), fh, ensure_ascii=False, indent=2)
    _prog("sample", 10 ** 9, 10 ** 9)

    if write_run_config:
        cfg = dict(params.__dict__)
        cfg["_video_path"] = video_path
        cfg["_out_dir"] = out_dir
        with open(json_path[:-5] + ".params.json", "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)

    if verbose:
        print("[3/3] 已写出 %s" % json_path)
        print("      镜头 %d | 关键帧 %d | 概览图 %d | 总用时 %.1fs"
              % (len(shots), len(frames_out), sheet_count, time.time() - started))
        print("      分镜 %.1fs | 采样 %.1fs | 概览 %.1fs"
              % (detect_elapsed, sample_elapsed, overview_elapsed))
    result["_json_path"] = json_path
    return result


def build_frame_record(*, kf: dict, sample: Sample, shot: Shot, fps: float, params: Params,
                       frame_times: Sequence[float],
                       first_sample: Sample, last_sample: Sample,
                       chain_d: Optional[Dict[str, float]], tail_d: Optional[Dict[str, float]],
                       keyframes_dir: str, per_sheet: int, coverage_seconds: float,
                       coverage_complete: bool) -> dict:
    """把内部结果翻译成与参考文件同构的一条关键帧记录。"""
    frame_index = kf["_frame"]
    t = sample.timestamp_seconds
    if t is None:
        t = _frame_time(frame_times, fps, frame_index)
    shot_start = _frame_time(frame_times, fps, shot.start_frame)
    shot_end = _frame_time(frame_times, fps, shot.end_frame)
    shot_duration = _shot_duration(frame_times, fps, shot.start_frame, shot.end_frame)
    role = kf["_role"]
    step_d = sample.step or {}

    diff_score = 100.0 * _distance01(step_d, params.local_gain)
    act = action_score(step_d)

    # 链上差异只在本镜头内计算：镜头首帧没有"上一个关键帧"，尾帧没有"下一个关键帧"（同参考实现）
    chain_score = (0.0 if role == ROLE_FIRST or not chain_d
                   else 100.0 * _distance01(chain_d, params.local_gain))
    tail_score = (0.0 if role == ROLE_LAST or not tail_d
                  else 100.0 * _distance01(tail_d, params.local_gain))
    first_diff = 0.0 if frame_index == shot.start_frame else \
        step_score(sample, first_sample, params.local_gain)
    last_diff = 0.0 if frame_index == shot.end_frame else \
        step_score(sample, last_sample, params.local_gain)

    page = (kf["_id"] - 1) // per_sheet + 1
    pos_index = (kf["_id"] - 1) % per_sheet

    return {
        "_id": kf["_id"],
        "shot_id": shot.shot_id,
        "shot_role": role,
        "shot_start_seconds": shot_start,
        "shot_start": format_timecode(shot_start),
        "shot_end_seconds": shot_end,
        "shot_end": format_timecode(shot_end),
        "shot_duration_seconds": shot_duration,
        "timestamp_seconds": t,
        "timestamp_formatted": format_timecode(t),
        "image_path": keyframes_dir.rstrip("/") + "/" + kf["_image_filename"],
        "image_filename": kf["_image_filename"],
        "source_raw_frame": "raw_%05d.jpg" % sample.raw_index,
        "source_raw_index": sample.raw_index,
        "diff_score": diff_score,
        "action_score": act,
        "visual_change_score": visual_change_score(step_d),
        "hist_diff": step_d.get("hist_diff", 0.0),
        "tile_diff": step_d.get("tile_diff", 0.0),
        "edge_diff": step_d.get("edge_diff", 0.0),
        "gray_diff": step_d.get("gray_diff", 0.0),
        "first_boundary_diff": first_diff,
        "last_boundary_diff": last_diff,
        "boundary_min_diff": min(first_diff, last_diff),
        "chain_diff": chain_score,
        "chain_action_score": int(round(chain_score * 10.24)),
        "tail_chain_diff": tail_score,
        "tail_chain_action_score": int(round(tail_score * 10.24)),
        "extraction_reason": "+".join(r for r in _REASON_ORDER if r in kf["_reasons"]),
        "selection_reason": kf["_selection_reason"],
        "visual_analysis": {},
        "visual_description": {},
        "overview_page": page,
        "overview_position": {"row": pos_index // params.overview_cols + 1,
                              "col": pos_index % params.overview_cols + 1},
        "segment_start_seconds": kf["_segment_start"],
        "segment_end_seconds": kf["_segment_end"],
        "segment_start": format_timecode(kf["_segment_start"]),
        "segment_end": format_timecode(kf["_segment_end"]),
        "segment_duration_seconds": kf["_segment_end"] - kf["_segment_start"],
        "extraction_coverage_complete": coverage_complete,
        "extraction_coverage_seconds": coverage_seconds,
    }


def _shot_record(shot: Shot, fps: float, frame_times: Sequence[float]) -> dict:
    start_t = _frame_time(frame_times, fps, shot.start_frame)
    end_t = _frame_time(frame_times, fps, shot.end_frame)
    return {
        "shot_id": shot.shot_id,
        "start_time_seconds": start_t,
        "start_time": format_timecode(start_t),
        "end_time_seconds": end_t,
        "end_time": format_timecode(end_t),
        "duration_seconds": max(0.0, end_t - start_t),
        "raw_frame_count": shot.raw_frame_count,
        "keyframe_count": len(shot.keyframes),
        "keyframes": shot.keyframes,
    }


# --------------------------------------------------------------------------------------
# 概览拼图
# --------------------------------------------------------------------------------------


def build_overviews(keyframes: List[dict], keyframes_dir: str, overview_dir: str,
                    params: Params, fps: float, *, frame_times: Sequence[float],
                    project_root: str,
                    verbose: bool = True) -> Tuple[int, List[dict]]:
    """按 rows x cols 生成概览拼图（keyframe_overview_001.jpg ...）与清单。"""
    if not keyframes:
        return 0, []
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        if verbose:
            print("      (未安装 Pillow，跳过概览图)")
        return 0, []

    rows, cols = params.overview_rows, params.overview_cols
    per_sheet = max(1, rows * cols)
    cell_w, cell_h, cap_h, pad = 320, 180, 20, 4
    total_pages = (len(keyframes) + per_sheet - 1) // per_sheet
    sheets: List[dict] = []

    for page in range(total_pages):
        chunk = keyframes[page * per_sheet:(page + 1) * per_sheet]
        sheet = Image.new("RGB", (cols * (cell_w + pad) + pad,
                                  rows * (cell_h + cap_h + pad) + pad), (16, 16, 16))
        draw = ImageDraw.Draw(sheet)
        for i, kf in enumerate(chunk):
            r, c = divmod(i, cols)
            x = pad + c * (cell_w + pad)
            y = pad + r * (cell_h + cap_h + pad)
            try:
                with Image.open(os.path.join(keyframes_dir, kf["_image_filename"])) as im:
                    im = im.convert("RGB")
                    im.thumbnail((cell_w, cell_h))
                    sheet.paste(im, (x + (cell_w - im.width) // 2, y + (cell_h - im.height) // 2))
            except OSError:
                pass
            caption = "#%d %s shot%d %s" % (
                kf["_id"], format_timecode(_frame_time(frame_times, fps, kf["_frame"])),
                kf["shot_id"],
                kf["_selection_reason"] or "",
            )
            draw.text((x, y + cell_h + 4), caption[:54], fill=(220, 220, 220))
        fname = "keyframe_overview_%03d.jpg" % (page + 1)
        sheet.save(os.path.join(overview_dir, fname), quality=88)
        sheets.append({
            "page": page + 1,
            "total_pages": total_pages,
            "image_path": _rel(os.path.join(overview_dir, fname), project_root),
            "image_filename": fname,
            "frame_ids": [kf["_id"] for kf in chunk],
            "start_timestamp": format_timecode(
                _frame_time(frame_times, fps, chunk[0]["_frame"])),
            "end_timestamp": format_timecode(
                _frame_time(frame_times, fps, chunk[-1]["_frame"])),
        })
        if verbose and (page + 1) % 20 == 0 and page + 1 < total_pages:
            print("      概览图 %d/%d" % (page + 1, total_pages))
    return total_pages, sheets


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="PySceneDetect 分镜 + 内容自适应关键帧抽取（输出结构与 keyframes_*.json 一致）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("-i", "--input", required=True, help="输入视频")
    p.add_argument("-o", "--outdir", default=None,
                   help="输出目录（默认 <project-root>/outputs/<视频名>/content）")
    p.add_argument("--project-root", default=None,
                   help="JSON 中相对路径的基准目录（默认当前工作目录）")
    p.add_argument("--json-name", default=None, help="输出 JSON 文件名")
    p.add_argument("--detector", choices=["content", "adaptive"], default="content",
                   help="PySceneDetect 检测器：content=硬切（推荐）/ adaptive=自适应")
    p.add_argument("--scene-threshold", type=float, default=0.30,
                   help="分镜阈值（归一化；×100 传给 ContentDetector，默认 0.30 -> 30）")
    p.add_argument("--min-shot-seconds", type=float, default=0.4,
                   help="最短镜头时长（秒）-> min_scene_len")
    p.add_argument("--analysis-fps", type=float, default=4.0,
                   help="分析采样率下限（帧/秒），即 JSON 中的 fps_floor")
    p.add_argument("--max-gap-seconds", type=float, default=None,
                   help="保底采样最大间隔（秒）：长镜头每隔这么久至少留一个信息点")
    p.add_argument("--default-max-gap", type=float, default=3.0,
                   help="--max-gap-seconds 未指定时使用的默认保底间隔（秒）")
    p.add_argument("--fade-split", action="store_true",
                   help="把明显的淡出→黑场→淡入当作镜头边界切分（ContentDetector 会漏这类转场）")
    p.add_argument("--fade-dark-threshold", type=float, default=1.25,
                   help="判断黑场的亮度阈值（BGR 均值 0-255，越低越严格）")
    p.add_argument("--fade-min-seconds", type=float, default=0.6,
                   help="黑场至少持续多少秒才切分（避免误切单帧闪光）")
    p.add_argument("--fade-visible-seconds", type=float, default=2.0,
                   help="黑白场前后各需至少多少秒的可见画面，才判定为转场")
    p.add_argument("--fade-shot-ratio", type=float, default=0.7,
                   help="黑白场占所在镜头时长比例超过该值时视为整段压黑/压白，不切")
    p.add_argument("--fade-white-threshold", type=float, default=250.0,
                   help="判定白场的亮度阈值（BGR 均值 0-255，越低越宽松）")
    p.add_argument("--fade-white-min-seconds", type=float, default=0.6,
                   help="白场持续超过该时长才作为淡出/淡入边界候选")
    p.add_argument("--image-width", type=int, default=640, help="保存的关键帧宽度")
    p.add_argument("--analysis-width", type=int, default=320, help="分析用图宽度（越小越快）")
    p.add_argument("--jpeg-quality", type=int, default=92)
    p.add_argument("--strong-min", type=float, default=28.0,
                   help="0-100，强变化阈值（相对上一个关键帧）")
    p.add_argument("--soft-min", type=float, default=SOFT_MIN_DEFAULT,
                   help="0-100，附加的中等变化阈值，0=关闭")
    p.add_argument("--local-gain", type=float, default=LOCAL_GAIN_DEFAULT,
                   help="局部变化在综合差异里的放大系数（小物体移动/入画的关键）")
    p.add_argument("--middle-frame-policy", choices=["always", "if-informative"],
                   default="always",
                   help="always=每个镜头都保留一个中间帧（与参考实现一致）；"
                        "if-informative=完全静态的镜头不再硬塞中间帧")
    p.add_argument("--dedup-threshold", type=float, default=12.0,
                   help="0-100，低于此差异视为重复帧")
    p.add_argument("--dedup-window", type=int, default=4,
                   help="去重时回溯比较的已选关键帧个数")
    p.add_argument("--raw-min-change", type=float, default=RAW_MIN_CHANGE_DEFAULT,
                   help="0-100，raw 候选帧保留阈值")
    p.add_argument("--chain-gap-threshold", type=float, default=CHAIN_GAP_THRESHOLD_DEFAULT,
                   help="0-100，链上跳变补帧阈值，0=关闭")
    p.add_argument("--peak-window-seconds", type=float, default=PEAK_WINDOW_SECONDS_DEFAULT,
                   help="信息峰值搜索窗口（秒）")
    p.add_argument("--max-frames", type=int, default=0, help="全局关键帧上限，0=不限")
    p.add_argument("--max-keyframes-per-shot", type=int, default=0,
                   help="单镜头关键帧上限，0=不限")
    p.add_argument("--min-keyframe-interval", type=float, default=0.8,
                   help="单镜头关键帧的最小平均间隔（秒），用于限制动作镜头密度")
    p.add_argument("--overview-rows", type=int, default=6)
    p.add_argument("--overview-cols", type=int, default=5)
    p.add_argument("--frame-skip", type=int, default=0,
                   help="PySceneDetect 跳帧数（>0 会牺牲切点精确性）")
    p.add_argument("--flash-filter", choices=["merge", "suppress", "off"], default="merge",
                   help="PySceneDetect 切点合并策略：merge=默认(可能把切点并到靠后帧) / "
                        "suppress=不合并只抑制 / off=完全不做最短镜头约束")
    p.add_argument("--boundary-refine-window", type=int, default=3,
                   help="切点局部重定位窗口（帧）：在 ±N 帧内把切点钉回画面真正切换的一帧，0=关闭")
    p.add_argument("--boundary-backoff-ratio", type=float, default=0.5,
                   help="切点回溯比例：向前退到最早仍达到『峰值×该比例』的帧（0=不回溯）")
    p.add_argument("--boundary-backoff-max-frames", type=int, default=2,
                   help="切点回溯最多退几帧")
    p.add_argument("--no-auto-downscale", action="store_true",
                   help="不做 PySceneDetect 那样的自动降采样（判分用全分辨率，更慢）")
    p.add_argument("--capture-backend", choices=["auto", "ffmpeg", "avfoundation"],
                   default="auto",
                   help="解码后端。遇到 swscale/Slice parameters 之类底层告警时换一个试试")
    p.add_argument("--decoder", choices=["auto", "opencv", "pyav"], default="auto",
                   help="解码器实现：auto（优先 PyAV，失败时回退 OpenCV）/ opencv / pyav（严格使用 PyAV，不回退）")
    p.add_argument("--detector-pipeline", choices=["pyav", "ffmpeg-scale"], default="pyav",
                   help="分镜检测帧管道：pyav（默认）/ ffmpeg-scale（FFmpeg C 层缩放，需验证 VFR PTS）")
    p.add_argument("--show-decoder-warnings", action="store_true",
                   help="把 ffmpeg 底层告警原样打到终端（默认收起来并在 JSON 里汇总）")
    p.add_argument("--clean-output", action="store_true",
                   help="写入前清掉目标目录里上一次运行的关键帧/概览图/JSON（只删本工具命名的文件）")
    p.add_argument("--shots-cache", default=None,
                   help="分镜结果缓存 JSON；视频文件或分镜参数变化时自动失效")
    p.add_argument("--skip-overviews", action="store_true",
                   help="跳过关键帧概览拼图，只输出关键帧和 JSON")
    p.add_argument("--timestamped", action="store_true",
                   help="在输出目录下再建 run_YYYYMMDD_HHMMSS/ 子目录，每次运行互不干扰")
    p.add_argument("--limit-seconds", type=float, default=None,
                   help="只处理前 N 秒（调试用）")
    p.add_argument("--write-raw", action="store_true", help="同时保存 raw 候选帧图片")
    p.add_argument("--write-run-config", action="store_true",
                   help="额外写出完整运行参数 <json>.params.json")
    p.add_argument("--print-plan", action="store_true", help="只打印分镜，不抽帧")
    p.add_argument("--selftest", action="store_true",
                   help="只做解码自检：打印 cv2 版本/后端、能否解码、解码尺寸，不抽帧")
    p.add_argument("-q", "--quiet", action="store_true")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    video_path = os.path.abspath(args.input)
    if not os.path.exists(video_path):
        raise SystemExit("输入视频不存在: %s" % video_path)

    project_root = os.path.abspath(args.project_root or os.getcwd())
    now = time.localtime()
    out_dir_raw = args.outdir or os.path.join(
        "outputs", os.path.splitext(os.path.basename(video_path))[0], "content")
    # -o 里可以用占位符自己拼目录，例如 -o "outputs/<片名>/runs/{date}/{time}"
    out_dir_raw = (out_dir_raw.replace("{datetime}", time.strftime("%Y%m%d_%H%M%S", now))
                               .replace("{date}", time.strftime("%Y-%m-%d", now))
                               .replace("{time}", time.strftime("%H%M%S", now))
                               .replace("{video}", os.path.splitext(os.path.basename(video_path))[0]))
    out_dir = os.path.abspath(os.path.join(project_root, out_dir_raw)
                             if not os.path.isabs(out_dir_raw) else out_dir_raw)
    if args.timestamped:
        # 每次运行一个独立子目录，避免同一目录里多次结果互相混杂
        out_dir = os.path.join(out_dir, "run_" + time.strftime("%Y%m%d_%H%M%S", now))
    if not args.print_plan:
        if not args.selftest:
            os.makedirs(out_dir, exist_ok=True)

    params = Params(
        scene_threshold=args.scene_threshold,
        fps_floor=args.analysis_fps,
        image_width=args.image_width,
        dedup_threshold=args.dedup_threshold,
        dedup_window=args.dedup_window,
        strong_min=args.strong_min,
        max_frames=args.max_frames,
        overview_rows=args.overview_rows,
        overview_cols=args.overview_cols,
        analysis_width=args.analysis_width,
        jpeg_quality=args.jpeg_quality,
        min_shot_seconds=args.min_shot_seconds,
        max_gap_seconds=(args.max_gap_seconds if args.max_gap_seconds is not None
                         else args.default_max_gap),
        fade_split=args.fade_split,
        fade_dark_threshold=args.fade_dark_threshold,
        fade_min_seconds=args.fade_min_seconds,
        fade_visible_needed_seconds=args.fade_visible_seconds,
        fade_shot_ratio=args.fade_shot_ratio,
        fade_white_threshold=args.fade_white_threshold,
        fade_white_min_seconds=args.fade_white_min_seconds,
        max_keyframes_per_shot=args.max_keyframes_per_shot,
        min_keyframe_interval=args.min_keyframe_interval,
        raw_min_change=args.raw_min_change,
        chain_gap_threshold=args.chain_gap_threshold,
        peak_window_seconds=args.peak_window_seconds,
        soft_min=args.soft_min,
        local_gain=args.local_gain,
        middle_frame_policy=args.middle_frame_policy,
        detector=args.detector,
        frame_skip=args.frame_skip,
        flash_filter=args.flash_filter,
        boundary_refine_window=args.boundary_refine_window,
        boundary_backoff_ratio=args.boundary_backoff_ratio,
        boundary_backoff_max_frames=args.boundary_backoff_max_frames,
        auto_downscale=not args.no_auto_downscale,
        capture_backend=args.capture_backend,
        decoder=args.decoder,
        detector_pipeline=args.detector_pipeline,
        show_decoder_warnings=args.show_decoder_warnings,
        clean_output=args.clean_output,
        shots_cache=args.shots_cache,
        skip_overviews=args.skip_overviews,
    )
    if args.selftest:
        info = probe_video(video_path, params)
        decoded = info.get("decoded_size")
        declared = info.get("declared_size")
        ok = bool(decoded) and tuple(decoded) == tuple(declared)
        print(json.dumps({
            "视频": video_path,
            "python_cv2": cv2.__version__,
            "capture_backend": params.capture_backend,
            "fps": info["fps"],
            "declared_frame_count": info["frame_count"],
            "declared_size": list(declared),
            "decoded_first_frame_size": list(decoded) if decoded else None,
            "decode_ok": ok,
            "提示": "" if ok else "解码异常：换 --capture-backend 或换 opencv 版本/环境",
        }, ensure_ascii=False, indent=2))
        return 0
    kwargs = dict(project_root=project_root, limit_seconds=args.limit_seconds,
                  json_name=args.json_name, print_plan=args.print_plan,
                  verbose=not args.quiet, write_raw=args.write_raw,
                  write_run_config=args.write_run_config)
    if args.show_decoder_warnings:
        run(video_path, out_dir, params, **kwargs)
    else:
        # 默认把 ffmpeg 的底层告警收进缓冲区，避免刷屏；结束时会汇总进 JSON 的 warning 字段
        _DECODER_LOGS.clear()
        with capture_decoder_stderr():
            run(video_path, out_dir, params, **kwargs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
