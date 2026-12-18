"""Process lifecycle and optional OCR execution for Studio."""

import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path

WINDOWS = os.name == "nt"
SAMPLE_SECONDS = 0.3


def stop_tree(pid):
    if WINDOWS:
        subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            capture_output=True,
            timeout=10,
            check=True,
        )
    else:
        os.killpg(os.getpgid(pid), signal.SIGTERM)


def run_videocr(python, video, roi, start, end, output, state, backend="videocr"):
    if (
        backend == "lightocr"
        and not (Path(__file__).parent / "lightocr/node_modules/@arcships/light-ocr").is_dir()
    ):
        raise RuntimeError("请运行 film-narrator setup ocr 或直接上传 SRT")
    with tempfile.TemporaryDirectory(dir=Path(output).parent) as folder:
        tmp = Path(folder) / "result.srt"
        cmd = [
            python,
            "-X",
            "utf8",
            str(Path(__file__).with_name(backend + "_backend.py")),
            video,
            roi,
            str(start),
            str(end),
            str(tmp),
        ]
        with subprocess.Popen(
            cmd,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as proc:
            state["ocr_pid"] = proc.pid
            try:
                if state.get("stopped"):
                    stop_tree(proc.pid)
                    return
                for line in proc.stdout:
                    try:
                        update = json.loads(line)
                    except ValueError:
                        state["log"] = (state["log"] + [line.strip()])[-50:]
                        continue
                    for field in ("pct", "samples", "cues"):
                        if field in update:
                            state[field] = update[field]
                code = proc.wait()
            finally:
                state.pop("ocr_pid", None)
        if state.get("stopped"):
            return
        if code or not tmp.exists() or not state["cues"]:
            raise RuntimeError((state["log"] or ["videocr 识别失败"])[-1])
        os.replace(tmp, output)
