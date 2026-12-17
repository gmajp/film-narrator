"""film-narrator 命令行入口：一条命令启动整个应用。

子命令：
  studio   启动创作台 (:8800)，并按需拉起剪辑台 (:8765)
           ——剪辑台是创作台 ③ 的内部服务，不需要也不建议单独使用
  all      等同 studio（兼容保留）

多项目隔离模式见 docs/getting-started.md 的网关说明。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time

from film_narrator.paths import find_repo_root

STUDIO_REL = "src/film_narrator/studio/studio_server.py"
EDITOR_REL = "src/film_narrator/synthesis/剪辑工作台/editor_server.py"
# 兼容旧引用名
_STUDIO, _EDITOR = STUDIO_REL, EDITOR_REL
STUDIO_PORT, EDITOR_PORT = 8800, 8765


def _script(root, rel: str):
    p = root / rel
    if not p.is_file():
        raise SystemExit(f"找不到入口脚本：{p}")
    return p


def _listening(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def _wait_up(port: int, timeout: float = 30.0) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _listening(port):
            return True
        time.sleep(0.2)
    return False


def _spawn(root, rel: str, port: int, env=None) -> subprocess.Popen:
    script = _script(root, rel)
    cmd = [sys.executable, str(script), str(port)]
    print("+", " ".join(cmd), flush=True)
    # 与网关一致：各服务在其自身目录为 cwd 启动，脚本内的相对路径才成立
    return subprocess.Popen(cmd, cwd=str(script.parent), env=env)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="film-narrator", description="电影解说生产线 本地服务启动器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_studio = sub.add_parser("studio", help="启动创作台（自动拉起剪辑台）")
    p_studio.add_argument("--port", type=int, default=STUDIO_PORT, help="创作台端口（默认 8800）")
    p_studio.add_argument(
        "--editor-port", type=int, default=EDITOR_PORT, help="剪辑台端口（默认 8765，仅内部使用）"
    )
    p_studio.add_argument(
        "--no-editor", action="store_true", help="不自动拉起剪辑台（已有外部实例/网关托管时用）"
    )
    sub.add_parser("all", help="等同 studio（兼容保留）")
    args = ap.parse_args(argv)

    root = find_repo_root()
    eport = getattr(args, "editor_port", EDITOR_PORT)

    owned = None
    if not getattr(args, "no_editor", False) and not _listening(eport):
        owned = _spawn(root, EDITOR_REL, eport)
        if not _wait_up(eport):
            owned.terminate()
            raise SystemExit(f"剪辑台未能在 :{eport} 就绪，创作台 ③ 视频合成不可用")

    env = dict(os.environ, EDITOR_PORT=str(eport))
    try:
        proc = _spawn(root, STUDIO_REL, getattr(args, "port", STUDIO_PORT), env=env)
        return proc.wait()
    finally:
        if owned and owned.poll() is None:
            owned.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
