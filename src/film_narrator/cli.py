"""film-narrator 命令行入口：启动本地服务。

子命令：
  studio   启动 创作台 (:8800)
  editor   启动 剪辑工作台 (:8765)
  all      同时启动两者（editor 先起，studio 依赖其端口）
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from film_narrator.paths import find_repo_root

_STUDIO = "src/film_narrator/studio/studio_server.py"
_EDITOR = "src/film_narrator/synthesis/剪辑工作台/editor_server.py"


def _script(root, rel: str):
    p = root / rel
    if not p.is_file():
        raise SystemExit(f"找不到入口脚本：{p}")
    return p


def _launch(root, rel: str, port: int) -> int:
    cmd = [sys.executable, str(_script(root, rel)), str(port)]
    print("+", " ".join(cmd), flush=True)
    return subprocess.call(cmd)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="film-narrator", description="电影解说生产线 本地服务启动器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, port in (("studio", 8800), ("editor", 8765), ("all", None)):
        sp = sub.add_parser(name)
        if port:
            sp.add_argument("--port", type=int, default=port)
    args = ap.parse_args(argv)
    root = find_repo_root()

    if args.cmd == "studio":
        return _launch(root, _STUDIO, args.port)
    if args.cmd == "editor":
        return _launch(root, _EDITOR, args.port)
    # all：先起 editor，再起 studio（前台跟随 studio 退出）
    proc = subprocess.Popen([sys.executable, str(_script(root, _EDITOR)), "8765"])
    try:
        return _launch(root, _STUDIO, 8800)
    finally:
        proc.terminate()
    return 0
