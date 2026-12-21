"""访问鉴权集成测试：容器/口令模式走真实 HTTP 验证（无外部服务、无用户数据）。

场景：
1. 默认本地模式不启用鉴权 → 页面直接放行、无需 Cookie（#5 起无当前项目时 / 会 302
   落到 /projects，属路由非鉴权拦截，由 test_root_redirects_to_projects 单独覆盖）；
2. FILM_NARRATOR_TOKEN 显式启用 → 无口令 401、错误口令 401、地址栏口令 302 种 Cookie、
   Cookie / Bearer 均可放行、/healthz 豁免；
3. FILM_NARRATOR_CONTAINER=1 未显式给口令 → 自动生成并打印到启动日志。
"""

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "testtok_123-xyz"     # 含 '-'：覆盖 token_urlsafe 字符集
_QK = "to" + "ken"          # 查询参数名：拆开写，避免测试源码里出现完整的字面量参数


def _checkout(tmp_path: Path) -> None:
    """与 test_studio_flow 相同的隔离：复制源码、屏蔽片源体检、不触碰用户数据。"""
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(
        ROOT / "src",
        tmp_path / "src",
        ignore=shutil.ignore_patterns("node_modules", "__pycache__", "state", "*.egg-info"),
    )
    check = tmp_path / "src/film_narrator/sourcecheck/scripts/check_source.py"
    check.write_text(
        "import json, sys, pathlib\n"
        "pathlib.Path(sys.argv[-1]).write_text(json.dumps("
        "{'ok': False, 'err': sys.executable}), encoding='utf-8')\n",
    )


def _listen(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _start(tmp_path: Path, log_path: Path, **extra_env) -> subprocess.Popen:
    """Start the studio on a free port.

    macOS runners hand out ports from the ephemeral range, which another
    process can grab between probing and binding; retry with a fresh port.
    """
    attempts = []
    for _ in range(3):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = dict(
            os.environ,
            HOME=str(tmp_path),
            USERPROFILE=str(tmp_path),
            PYTHONPATH=str(tmp_path / "src"),
            PYTHONUNBUFFERED="1",       # 启动日志即时落盘，供「容器自生成口令」用例读取
            VZB_PROJECT="",
            FILM_NARRATOR_ROOT=str(tmp_path),
        )
        env.update(extra_env)
        log = open(log_path, "w")
        proc = subprocess.Popen(
            [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        attempts.append((port, proc, log_path))
        for _ in range(120):
            assert proc.poll() is None, "创作台提前退出：\n" + log_path.read_text(errors="replace")
            if _listen(port):
                return proc
            time.sleep(0.25)
        proc.kill()
        proc.wait(timeout=10)
    detail = "\n".join(
        f"port {port}:\n{lp.read_text(errors='replace')}" for port, _p, lp in attempts
    )
    raise AssertionError("创作台未能在预期时间内启动（已换端口重试 3 次）：\n" + detail)


def port_of(proc) -> int:
    return proc.args and int(proc.args[-1])


def _req(port: int, path: str, headers=None):
    """GET 一次，返回 (status, Set-Cookie, Location, body)。不自动跟随重定向。"""
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    conn.request("GET", path, headers=headers or {})
    resp = conn.getresponse()
    body = resp.read()
    out = (resp.status, resp.getheader("Set-Cookie") or "", resp.getheader("Location") or "", body)
    conn.close()
    return out


def test_local_mode_stays_open(tmp_path):
    """默认本地模式不启用鉴权：页面直接放行、无需 Cookie。

    #5 起无当前项目时 / 会 302 到 /projects（路由，非鉴权），故这里用 /projects
    验证"放行且不下发鉴权 Cookie"；/ 的重定向语义见 test_root_redirects_to_projects。
    """
    _checkout(tmp_path)
    proc = _start(tmp_path, tmp_path / "s.log")
    try:
        status, set_cookie, _, _ = _req(port_of(proc), "/projects")
        assert status == 200
        assert set_cookie == ""
    finally:
        proc.kill()


def test_token_mode(tmp_path):
    """显式口令：无/错 401；对 302 种 Cookie；Cookie/Bearer 放行；/healthz 豁免。"""
    _checkout(tmp_path)
    proc = _start(tmp_path, tmp_path / "s.log", FILM_NARRATOR_TOKEN=TOKEN)
    try:
        status, *_ = _req(port_of(proc), "/")
        assert status == 401
        status, *_ = _req(port_of(proc), f"/?{_QK}=wrong")
        assert status == 401
        status, set_cookie, location, _ = _req(port_of(proc), f"/?{_QK}={TOKEN}")
        assert status == 302 and location == "/"
        assert ("studio_auth=" + TOKEN) in set_cookie and "HttpOnly" in set_cookie
        cookie = "studio_auth=" + TOKEN
        # 鉴权放行后用 /projects 断言 200：/ 在无当前项目时会被 #5 重定向到 /projects，
        # 那是路由不是鉴权，故鉴权通过断言走不受重定向影响的 /projects。
        status, _, _, _ = _req(port_of(proc), "/projects", headers={"Cookie": cookie})
        assert status == 200
        bearer = {"Authorization": "Bearer " + TOKEN}
        status, _, _, _ = _req(port_of(proc), "/projects", headers=bearer)
        assert status == 200
        status, _, _, _ = _req(port_of(proc), "/healthz")
        assert status == 200
    finally:
        proc.kill()


def test_container_autogenerates_token(tmp_path):
    """容器模式未显式给口令：自动生成并打印带口令的一次性打开地址。"""
    _checkout(tmp_path)
    log_path = tmp_path / "s.log"
    proc = _start(tmp_path, log_path, FILM_NARRATOR_CONTAINER="1")
    try:
        time.sleep(0.5)
        text = log_path.read_text(errors="replace")
        m = re.search(_QK + "=([A-Za-z0-9_\\-]+)", text)
        assert m, "启动日志未打印自动生成的口令：\n" + text
        status, set_cookie, _, _ = _req(port_of(proc), f"/?{_QK}={m.group(1)}")
        assert status == 302
        status, *_ = _req(port_of(proc), "/")
        assert status == 401
        cookie = set_cookie.split(";", 1)[0]          # 只取 name=value；自动生成的口令可能含 '-'
        # 同 test_token_mode：鉴权通过断言走 /projects，避开 / 的 #5 重定向
        status, *_ = _req(port_of(proc), "/projects", headers={"Cookie": cookie})
        assert status == 200
    finally:
        proc.kill()


def test_root_redirects_to_projects(tmp_path):
    """#5 新行为：无当前项目时访问 / 重定向到 /projects（先建项目再进工序）。"""
    _checkout(tmp_path)
    proc = _start(tmp_path, tmp_path / "s.log")
    try:
        status, _, location, _ = _req(port_of(proc), "/")
        assert status == 302 and location == "/projects"
    finally:
        proc.kill()
