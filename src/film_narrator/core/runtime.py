"""流水线运行时：解释器解析、依赖探测、子进程登记与终止。

创作台只用标准库，分镜/抽帧/合成却要 numpy/opencv/av/scenedetect，所以存在"用哪个
Python 跑子进程"的问题。以前它靠一条隐式回落链解决，落空时子进程会在 import 阶段
立刻崩掉，而界面上什么都看不到——故障沉默、难查、CI 也拦不住。

这个模块把三件事显式化：
  1. 解析解释器，并说明是从哪一级解析出来的；
  2. 探测该解释器是否真的具备依赖（启动时或 doctor 里调用，失败即明确报错）；
  3. 用 pid 文件登记子进程，跨平台判断存活与终止整棵进程树，
     不再依赖 pgrep/killpg（Windows 上它们不存在，会静默失效）。
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

# 分镜/抽帧子进程真正需要的模块。缺任何一个，子进程都会在 import 阶段退出。
REQUIRED_MODULES: tuple[str, ...] = ("numpy", "cv2", "PIL", "av", "scenedetect")
PROBE_TIMEOUT = 120
PIDFILE_NAME = ".fn_child"
STILL_ACTIVE = 259


# ── 解释器解析 ────────────────────────────────────────────────────────────────

def venv_python(root) -> Path:
    root = Path(root)
    name = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return root / ".venv" / name


def pipeline_python(root, names: Sequence[str] = ()) -> tuple[str, str]:
    """返回 (解释器路径, 来源说明)。

    顺序：调用方指定的环境变量名 → FILM_NARRATOR_PYTHON → 仓库 .venv → 当前解释器。
    仓库里不写任何个人路径；README 的 venv 流程会自然命中第三级。
    """
    for n in tuple(names) + ("FILM_NARRATOR_PYTHON",):
        v = (os.environ.get(n) or "").strip()
        if v:
            return v, f"环境变量 {n}"
    venv = venv_python(root)
    if venv.is_file():
        return str(venv), "仓库 .venv"
    return sys.executable, "当前进程解释器"


def _probe_snippet(modules: Sequence[str]) -> str:
    lines = ["import sys, json", "have = {}", f"mods = {list(modules)!r}"]
    lines.append("for m in mods:")
    lines.append("    try:")
    lines.append("        mod = __import__(m)")
    lines.append("        have[m] = getattr(mod, '__version__', 'ok')")
    lines.append("    except Exception:")
    lines.append("        have[m] = ''")
    lines.append("print(json.dumps({'exe': sys.executable,")
    lines.append("  'version': '.'.join(map(str, sys.version_info[:3])),")
    lines.append("  'have': have}))")
    return "\n".join(lines)


def probe_interpreter(python: str, modules: Sequence[str] = REQUIRED_MODULES,
                      timeout: int = PROBE_TIMEOUT) -> dict:
    """用目标解释器自己报告依赖情况。解释器不存在时不抛异常，返回 ok=False。"""
    out = {"exe": python, "ok": False, "missing": list(modules), "versions": {}, "error": ""}
    if not python or not Path(python).is_file():
        out["error"] = "解释器不存在"
        return out
    try:
        r = subprocess.run([python, "-c", _probe_snippet(modules)], capture_output=True,
                           text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        out["error"] = f"无法执行：{exc}"
        return out
    if r.returncode != 0:
        out["error"] = (r.stderr or r.stdout or "").strip()[:200] or f"退出码 {r.returncode}"
        return out
    try:
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        out["error"] = "探测输出无法解析"
        return out
    have = info.get("have") or {}
    out["versions"] = {k: v for k, v in have.items() if v}
    out["missing"] = [m for m in modules if not have.get(m)]
    out["exe"] = info.get("exe") or python
    out["python_version"] = info.get("version", "")
    out["ok"] = not out["missing"]
    return out


# ── 子进程登记（pid 文件） ─────────────────────────────────────────────────────

def write_pidfile(directory, pid: int, meta: dict | None = None) -> Path:
    """把子进程身份写进它的输出目录：目录即作用域，天然按视频隔离，不需要扫全局进程。"""
    d = Path(directory)
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    fp = d / PIDFILE_NAME
    payload = {"pid": int(pid), "started": int(time.time())}
    payload.update(meta or {})
    try:
        fp.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass
    return fp


def read_pidfile(directory) -> dict:
    fp = Path(directory) / PIDFILE_NAME
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) and data.get("pid") else {}
    except (OSError, ValueError):
        return {}


def clear_pidfile(directory) -> None:
    try:
        (Path(directory) / PIDFILE_NAME).unlink()
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    """跨平台存活判断。Windows 上不能用 os.kill(pid, 0)——它会把信号当退出码终止进程。"""
    pid = int(pid or 0)
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32                       # type: ignore[attr-defined]
            h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def terminate_tree(pid: int, grace: float = 5.0) -> bool:
    """终止进程及其子进程（分镜下面挂着 ffmpeg）。返回是否确认已退出。"""
    pid = int(pid or 0)
    if pid <= 0 or not pid_alive(pid):
        return True
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass
        return not pid_alive(pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not pid_alive(pid):
            return True
        try:
            os.killpg(os.getpgid(pid), sig)
        except OSError:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        deadline = time.time() + grace
        while time.time() < deadline and pid_alive(pid):
            time.sleep(0.2)
    return not pid_alive(pid)


def running_from_pidfile(directory, expect: dict | None = None) -> dict:
    """按 pid 文件判断该目录对应的子进程是否还活着；死掉或身份不符就顺手清掉登记。

    expect 用于校验身份（如 video 路径），避免 pid 复用导致误判。
    """
    info = read_pidfile(directory)
    if not info:
        return {}
    if not pid_alive(info.get("pid", 0)):
        clear_pidfile(directory)
        return {}
    if expect:
        for k, v in expect.items():
            if info.get(k) and v and str(info[k]) != str(v):
                clear_pidfile(directory)
                return {}
    return info
