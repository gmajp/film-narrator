from __future__ import annotations

import shutil
from pathlib import Path

import cv2
import numpy as np

from app.config import CLEANUP_INTERMEDIATE_FILES, CPU_THREADS
from app.job_store import JobRecord, store
from app.llm_correction import correct_subtitles_with_llm
from app.models import JobOptions, JobStatus
from app.soft_subtitles import extract_first_text_subtitle
from app.subtitles import merge_ocr_results, write_outputs


class JobCancelled(RuntimeError):
    pass


def process_job(job: JobRecord) -> None:
    options = JobOptions(**job.options)
    cv2.setNumThreads(CPU_THREADS)
    job_dir = Path(job.job_dir)
    frames_dir = job_dir / "frames"
    output_dir = job_dir / "output"
    frames_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        _raise_if_canceled(job)
        store.update(
            job.id,
            status=JobStatus.running.value,
            phase="detecting-subtitles",
            progress=0.03,
            message="Checking embedded subtitle tracks",
        )
        subtitle_stream = extract_first_text_subtitle(
            Path(job.input_path),
            output_dir / "subtitles.srt",
            output_dir / "subtitles.txt",
        )
        _raise_if_canceled(job)
        if subtitle_stream is not None:
            store.update(
                job.id,
                status=JobStatus.done.value,
                phase="done",
                progress=1.0,
                message=f"Extracted embedded subtitle track ({subtitle_stream.codec})",
            )
            _cleanup_intermediate_files(job_dir)
            return

        # ── 唯一引擎 = lightocr（node sidecar, PP-OCRv6）；强制 ROI；断点续跑 ──
        _has_roi = all(getattr(options, k, None) is not None
                       for k in ("crop_x", "crop_y", "crop_w", "crop_h"))
        if not _has_roi:
            raise RuntimeError("未框选字幕区域(ROI)：请先在页面把字幕区域框出来再开始 OCR。")
        store.update(
            job.id,
            status=JobStatus.running.value,
            phase="ocr",
            progress=0.06,
            message="light-ocr (PP-OCRv6) 采样识别中…",
        )
        def _tp_emit(message, frac):
            _raise_if_canceled(job)              # 每回调都查取消 → "停止"即时生效
            store.update(job.id, phase="ocr",
                         progress=round(0.06 + 0.84 * max(0.0, min(1.0, frac)), 4),
                         message=message)
        from app import lightocr_backend
        import hashlib as _hl
        # 续跑存档 = 按【稳定指纹】命名（视频绝对路径 + 起 + 止 + ROI，均量化）。
        # 三者任一变化 → 指纹不同 → 落到新文件 = 自动"清0"整段重跑；都没变 → 命中旧档 → 续跑。
        _ip = Path(job.input_path)
        def _q(x):
            try:
                return round(float(x or 0.0), 4)
            except Exception:
                return 0.0
        _fp_src = "|".join([str(_ip.resolve()), str(_q(options.time_start)), str(_q(options.time_end)),
                            str(_q(options.crop_x)), str(_q(options.crop_y)),
                            str(_q(options.crop_w)), str(_q(options.crop_h))])
        _fp = _hl.sha1(_fp_src.encode()).hexdigest()[:16]
        _ckpt_dir = _ip.parent / ".ocr_ckpt"
        try:
            _ckpt_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _ckpt = _ckpt_dir / ("ocr_%s.jsonl" % _fp)
        if getattr(options, "restart", False) and _ckpt.exists():
            try:
                _ckpt.unlink()                   # 显式 restart（API 兼容）也清该指纹档
            except Exception:
                pass
        # 同一视频最多保留 8 份存档，超出的按最旧删除
        try:
            _old = sorted(_ckpt_dir.glob("ocr_*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)[8:]
            for _f in _old:
                if _f != _ckpt:
                    try:
                        _f.unlink()
                    except Exception:
                        pass
        except Exception:
            pass
        samples = lightocr_backend.run(_ip, options, _tp_emit, ckpt_path=_ckpt)
        # 真实 PTS 表：用样本里已有的真实帧时间（流式已按 PTS 记），供下游吸附
        frame_pts: list[float] = [pt for pt, _ in samples if pt is not None]
        samples.sort(key=lambda item: item[0])
        store.update(job.id, phase="merging", progress=0.93, message="Generating subtitles...")
        # 帧跨度用真实 PTS 的中位间隔（VFR 上 1/fps 是错的）
        if len(frame_pts) > 2:
            _d = sorted(frame_pts[i + 1] - frame_pts[i] for i in range(len(frame_pts) - 1))
            frame_span = _d[len(_d) // 2] or (1.0 / options.fps)
        else:
            frame_span = 1.0 / options.fps
        entries = merge_ocr_results(
            samples,
            options.fps,
            options.min_length,
            options.similarity,
            frame_span=frame_span,
        )

        # 吸附：merge 里 end = timestamp + frame_span 是算出来的，可能落在两帧之间。
        # 本项目要求"每个时间戳都必须是一个真实解码帧"，所以统一吸附到最近的采样帧 PTS。
        if frame_pts:
            import bisect as _bs

            def _snap(x):
                if not frame_pts:
                    return x
                a = max(0, _bs.bisect_left(frame_pts, x) - 1)
                b = min(len(frame_pts) - 1, a + 1)
                return frame_pts[a] if abs(x - frame_pts[a]) <= abs(x - frame_pts[b]) else frame_pts[b]

            for _e in entries:
                _e.start = _snap(_e.start)
                _e.end = _snap(_e.end)
                if _e.end <= _e.start:                      # 保持单调，至少跨一帧
                    _i = frame_pts.index(_e.start) if _e.start in frame_pts else 0
                    _e.end = frame_pts[min(_i + 1, len(frame_pts) - 1)]
            for _i in range(len(entries) - 1):              # 相邻条目不得重叠
                if entries[_i].end > entries[_i + 1].start:
                    entries[_i].end = entries[_i + 1].start

        if options.llm_correction and entries:
            _raise_if_canceled(job)
            store.update(job.id, phase="llm-correction", progress=0.96, message="Correcting subtitle text with LLM")
            entries = correct_subtitles_with_llm(entries, options, job.secrets)
        write_outputs(entries, output_dir / "subtitles.srt", output_dir / "subtitles.txt")
        done_message = (
            f"Done, generated {len(entries)} subtitle lines"
            if entries
            else "Done, but no subtitle lines were accepted. Check OCR log."
        )

        store.update(
            job.id,
            status=JobStatus.done.value,
            phase="done",
            progress=1.0,
            message=done_message,
        )
        _cleanup_intermediate_files(job_dir)
    except JobCancelled:
        store.update(
            job.id,
            status=JobStatus.canceled.value,
            phase="canceled",
            progress=1.0,
            message="Task canceled",
        )
        _cleanup_intermediate_files(job_dir)
    except Exception as exc:
        store.update(
            job.id,
            status=JobStatus.failed.value,
            phase="failed",
            message="Processing failed",
            error=str(exc),
        )
        _cleanup_intermediate_files(job_dir)


def _raise_if_canceled(job: JobRecord) -> None:
    if job.cancel_requested:
        raise JobCancelled()


def _cleanup_intermediate_files(job_dir: Path) -> None:
    if not CLEANUP_INTERMEDIATE_FILES:
        return
    for name in ("input", "frames"):
        path = job_dir / name
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
