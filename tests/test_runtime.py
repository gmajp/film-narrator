"""流水线运行时：pid 文件登记/身份校验、存活判断、依赖探测。

分镜/抽帧子进程一旦在 import 阶段崩掉，界面上什么都看不到；这个模块是那条故障链上
唯一的可观测点。这里把"目录=作用域、pid+video 双校验、跨平台存活"钉进测试。
"""

import os
import sys

from film_narrator.core import runtime

# ── pid 文件：登记 / 读回 / 身份校验 ──────────────────────────────────────────

def test_pidfile_roundtrip(tmp_path):
    runtime.write_pidfile(tmp_path, 4242, {"video": "/a/b.mp4", "stem": "b"})
    info = runtime.read_pidfile(tmp_path)
    assert info["pid"] == 4242
    assert info["video"] == "/a/b.mp4"
    assert "started" in info
    # 名字必须点开头且非 .json，否则会污染产物目录的 glob("*.json") 完成判定
    assert (tmp_path / runtime.PIDFILE_NAME).name.startswith(".")
    assert not (tmp_path / runtime.PIDFILE_NAME).suffix == ".json"
    runtime.clear_pidfile(tmp_path)
    assert runtime.read_pidfile(tmp_path) == {}


def test_running_from_pidfile_requires_alive(tmp_path):
    # 一个几乎不可能存在的 pid → 视为不在跑，并顺手清掉登记
    ghost = 2_000_000_000 % (sys.maxsize) + 1234567
    while runtime.pid_alive(ghost):
        ghost += 1
    runtime.write_pidfile(tmp_path, ghost, {"video": "/x.mp4"})
    assert runtime.running_from_pidfile(tmp_path, {"video": "/x.mp4"}) == {}
    assert runtime.read_pidfile(tmp_path) == {}      # 死进程登记被回收


def test_running_from_pidfile_identity_guard(tmp_path):
    # pid 复用防护：pid 虽然活着，但 video 对不上 → 不认作本目录的进程
    runtime.write_pidfile(tmp_path, os.getpid(), {"video": "/real.mp4"})
    assert runtime.running_from_pidfile(tmp_path, {"video": "/real.mp4"})
    assert runtime.running_from_pidfile(tmp_path, {"video": "/other.mp4"}) == {}


# ── 存活判断 ─────────────────────────────────────────────────────────────────

def test_pid_alive_self_and_garbage():
    assert runtime.pid_alive(os.getpid()) is True
    assert runtime.pid_alive(0) is False
    assert runtime.pid_alive(-1) is False


# ── 依赖探测：三种返回 ────────────────────────────────────────────────────────

def test_probe_missing_interpreter():
    out = runtime.probe_interpreter("/nonexistent/python-xyz")
    assert out["ok"] is False
    assert out["error"] == "解释器不存在"


def test_probe_current_python_reports_versions():
    # 当前 venv 里 json/os 一定是标准库；requests 若装了会进 versions，没装进 missing。
    out = runtime.probe_interpreter(sys.executable, modules=["os", "json"])
    assert out["ok"] is True
    assert out["missing"] == []
    assert out["python_version"]
    assert out["exe"]

    bad = runtime.probe_interpreter(sys.executable, modules=["this_module_does_not_exist_xyz"])
    assert bad["ok"] is False
    assert "this_module_does_not_exist_xyz" in bad["missing"]


def test_probe_required_modules_against_current_env():
    # 测试环境若装了 pipeline 依赖，探测当前解释器应全绿；没装则至少不抛异常。
    out = runtime.probe_interpreter(sys.executable)
    assert set(out) >= {"exe", "ok", "missing", "versions", "error", "python_version"}
    assert isinstance(out["ok"], bool)


# ── 终止进程树 ───────────────────────────────────────────────────────────────

def test_terminate_tree_noop_on_dead():
    # 不存在的 pid 直接返回 True（已不在跑，无需终止）
    ghost = 2_000_000_000 % (sys.maxsize) + 7654321
    while runtime.pid_alive(ghost):
        ghost += 1
    assert runtime.terminate_tree(ghost) is True
