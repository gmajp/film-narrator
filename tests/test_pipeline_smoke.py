"""端到端冒烟：真实起服务，上传一段两镜头小片，跑完分镜抽帧并断言产物。

test_first_run 走的是"合成假上传 + 假体检脚本"，证明的是 HTTP 面能起来；这个测试
专门补流水线那条从没被执行过的路径：分镜子进程用哪个解释器、pid 文件登记、日志派生
进度、汇总 json 落盘。以前把解释器硬编码改成回落链后，launchd 里缺
FILM_NARRATOR_PYTHON → 子进程 import cv2 就崩、界面毫无反应——这个测试就是那种
"CI 拦不住的沉默故障"的拦网。

只在具备 pipeline 依赖（numpy/opencv/av/scenedetect）且装了 ffmpeg 时跑，否则跳过：
默认 dev 环境没装这些，硬跑会把 CI 的 dev 矩阵搞挂；真正跑它的地方是 ci.yml 的
smoke job（装 .[pipeline]）和本机带依赖的解释器。
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from film_narrator.core import runtime

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    not runtime.probe_interpreter(sys.executable).get("ok")
    or not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="需要 pipeline 依赖（numpy/opencv/av/scenedetect）与 ffmpeg",
)


def _make_two_shot_video(path: Path) -> None:
    """造一段 ~4s、两个明显不同镜头、带音轨的样片，供分镜切出 >=1 段。

    第一帧红、第二帧蓝，硬切，scenedetect 会判成新镜头；有音轨才过得去片源体检
    的"无音频轨"准入闸（_source_check）。
    """
    ffmpeg = shutil.which("ffmpeg")
    # 所有输入必须排在 -filter_complex / -map 之前，否则 ffmpeg 会把 -map 当成
    # 下一个 -i 的输入选项而报错。红/蓝两个纯色 lavfi 输入硬切，再配一路 sine 音轨。
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2:r=15",
        "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2:r=15",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-filter_complex", "[0:v]setsar=1[a];[1:v]setsar=1[b];[a][b]concat=n=2:v=1:a=0[v]",
        "-map", "[v]", "-map", "2:a",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)


def test_upload_then_storyboard_smoke(tmp_path):
    for name in ("pyproject.toml", "keysrc.py"):
        if (ROOT / name).exists():
            shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(
        ROOT / "src",
        tmp_path / "src",
        ignore=shutil.ignore_patterns("node_modules", "__pycache__", "state", "*.egg-info"),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    env = dict(
        os.environ,
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        PYTHONPATH=str(tmp_path / "src"),
        VZB_PROJECT="",
        FILM_NARRATOR_PYTHON=sys.executable,
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)],
        cwd=tmp_path,
        env=env,
    )
    base = f"http://127.0.0.1:{port}"

    def get(path):
        with urlopen(base + path, timeout=20) as r:
            return json.loads(r.read().decode())

    def post(path, data: bytes, ctype="application/json"):
        req = Request(base + path, data=data, method="POST")
        req.add_header("Content-Type", ctype)
        try:
            with urlopen(req, timeout=180) as r:
                return json.loads(r.read().decode())
        except HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            try:
                return json.loads(body)
            except ValueError:
                raise AssertionError(f"{path} -> HTTP {e.code}: {body[:200]}") from None

    try:
        for _ in range(200):
            assert proc.poll() is None, "服务启动即退出"
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.1)

        post("/api/project_create", json.dumps({"name": "冒烟片"}).encode())

        sample = tmp_path / "two_shot.mp4"
        _make_two_shot_video(sample)
        raw = sample.read_bytes()
        up = post("/api/upload_video?name=two_shot.mp4", raw, ctype="application/octet-stream")
        assert up.get("ok"), f"上传失败：{up}"

        deadline = time.time() + 180
        done = None
        while time.time() < deadline:
            st = get("/api/fenjing_status")
            assert not (st.get("running") and st.get("err")), f"running 与 err 同时为真：{st}"
            if st.get("done"):
                done = st
                break
            if st.get("err"):
                raise AssertionError("分镜失败：" + str(st.get("err")))
            time.sleep(2)

        assert done is not None, "超时仍未完成分镜"
        outdir = Path(done["outdir"])
        kfs = [p for p in outdir.glob("keyframes_*.json")]
        assert kfs, f"分镜完成但没有汇总 json：{sorted(q.name for q in outdir.iterdir())}"
        assert runtime.running_from_pidfile(outdir) == {}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
