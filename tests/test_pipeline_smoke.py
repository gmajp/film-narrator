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

        # #5 起 film 必填：只传 name 会被后端静默拒绝(ok:false)，导致没真建项目、
        # 后续走了无项目 legacy 回落路径。补 film 让它真正在"项目内"跑端到端。
        pc = post("/api/project_create", json.dumps({"name": "冒烟片", "film": "冒烟片"}).encode())
        assert pc.get("ok"), f"建项目失败（应已含 film）：{pc}"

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

def _load_extract_module():
    """按文件路径加载 extract_keyframes（它是脚本不是常规包），注册进 sys.modules
    以满足 dataclass 在 exec 时的模块解析。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_ek_under_test",
        ROOT / "src/film_narrator/storyboard/scripts/extract_keyframes.py",
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_ek_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_pyav_decoder_survives_invalid_data(tmp_path):
    """回归：_PyAvDecoder.get() 遇 InvalidDataError 不得冒泡杀进程。

    用可控迭代器精确复现"零星坏包后继续"与"持续坏包提前收敛"，不依赖真实损坏文件，
    确定性、不 flaky。这正是修复"上传片尾含坏 GOP → 抽帧 98.5% 整体崩溃、退出码 1、
    汇总 json 不写、已采帧全废"的那段逻辑。
    """
    import types
    from fractions import Fraction
    ek = _load_extract_module()
    import av

    class Frame:
        def __init__(self, i):
            self.pts = i

        def to_ndarray(self, **k):
            return ("bgr", self.pts)

    class RaisingIter:
        """bad 命中的解码序号抛 InvalidDataError，其余正常产出递增帧号。"""
        def __init__(self, bad, maxf):
            self.bad = set(bad)
            self.i = 0
            self.max = maxf

        def __next__(self):
            if self.i > self.max:
                raise StopIteration
            pos = self.i
            self.i += 1
            if pos in self.bad:
                raise av.error.InvalidDataError(1094995529, "bad", "")
            return Frame(pos)

    class AlwaysBad:
        def __next__(self):
            raise av.error.InvalidDataError(1094995529, "bad", "")

    def mk(it):
        d = ek._PyAvDecoder.__new__(ek._PyAvDecoder)
        d._av = av
        d.current = -1
        d._frame = None
        d.current_time = None
        d._start_seconds = 0.0
        d.skipped_frames = 0
        d.stream = types.SimpleNamespace(time_base=Fraction(1, 1000))
        d._iter = it
        return d

    # 零星坏包：跳过仍能到达目标帧，坏包计入 skipped_frames
    d = mk(RaisingIter([2], 20))
    assert d.get(4) == ("bgr", 4)
    assert d.skipped_frames == 1
    # 多段坏包：全部跳过并抵达目标
    d = mk(RaisingIter([2, 5, 8], 30))
    assert d.get(10) == ("bgr", 10)
    assert d.skipped_frames == 3
    # 持续坏包：超上限(50)优雅收敛为 None，绝不无限空转
    d = mk(AlwaysBad())
    assert d.get(100) is None
    assert d.skipped_frames == 51
    # 无坏包：行为与改动前完全一致
    d = mk(RaisingIter([], 20))
    assert d.get(5) == ("bgr", 5)
    assert d.skipped_frames == 0


def test_pyav_decoder_sets_multithread(tmp_path):
    """回归：_PyAvDecoder 应把解码器设为帧级多线程(AUTO)，锁住 ~3.7x 提速改动。"""
    ek = _load_extract_module()
    v = tmp_path / "v.mp4"
    _make_two_shot_video(v)
    d = ek._PyAvDecoder(str(v))
    try:
        assert "AUTO" in str(d.stream.codec_context.thread_type)
    finally:
        d.close()
