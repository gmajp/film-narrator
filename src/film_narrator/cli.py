"""film-narrator local studio commands."""
from __future__ import annotations

import argparse
import os
import runpy
import sys
from pathlib import Path

from film_narrator.paths import find_repo_root

STUDIO_REL = "src/film_narrator/studio/studio_server.py"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="film-narrator")
    commands = parser.add_subparsers(dest="cmd", required=True)
    studio = commands.add_parser("studio", aliases=["all"], help="启动创作台")
    studio.add_argument("--port", type=int, default=8800)
    studio.add_argument("--skip-check", action="store_true",
                        help="跳过启动前环境检查（不推荐：缺依赖/密钥时仍会启动）")
    doctor_cmd = commands.add_parser("doctor", help="离线检查运行环境")
    doctor_cmd.add_argument("--models", action="store_true",
                        help="同时探测 ~/.film-narrator 里已配置的文本模型")
    setup = commands.add_parser("setup", help="安装可选组件")
    setup.add_argument("component", choices=["ocr"])
    args = parser.parse_args(argv)
    root = find_repo_root()
    if args.cmd in ("doctor", "setup"):
        from film_narrator.environment import doctor, setup_ocr

        return doctor(args.models) if args.cmd == "doctor" else setup_ocr()
    # 首次启动自动生成 config.toml 模板
    from film_narrator.core.config import ensure_config
    if ensure_config():
        print("📝 已生成配置文件：~/.film-narrator/config.toml")
        print("   请填入 API Key 即可使用全部功能（未填的功能会自动跳过）\n")

    if not args.skip_check and os.environ.get("FILM_NARRATOR_SKIP_CHECK") != "1":
        from film_narrator.environment import preflight

        _blocking, _warn = preflight()
        for _w in _warn:
            print("⚠ " + _w)
        if _blocking:
            print("启动前检查未通过，以下必需项缺失：")
            for _m in _blocking:
                print("  ✗ " + _m)
            print("\n请补齐后重试；确认要在不完整环境下启动可加 --skip-check。")
            return 1
    os.environ["FILM_NARRATOR_SKIP_CHECK"] = "1"   # 本入口已检查，下游 studio/gateway 不再重复
    script = Path(root) / STUDIO_REL
    if not script.is_file():
        parser.error(f"找不到创作台入口 {script}")
    if not 1 <= args.port <= 65535:
        parser.error("端口范围为 1–65535")
    os.chdir(script.parent)
    os.environ.setdefault("PYTHONUTF8", "1")
    if os.name == "nt":
        # Windows execv replaces the process with a different PID.
        sys.path.insert(0, str(script.parent))
        sys.argv = [str(script), str(args.port)]
        runpy.run_path(str(script), run_name="__main__")
    else:
        os.execv(sys.executable, [sys.executable, str(script), str(args.port)])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
