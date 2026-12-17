"""定位仓库根目录。

创作台/剪辑工作台 是仓库内的本地服务（依赖 gitignore 掉的数据与独立 venv），
因此入口不假设代码被打包安装到别处，而是回到 checkout 根运行。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

# 仓库根特征文件（存在其一即认定命中根目录）
_SENTINELS = (
    Path("创作台") / "studio_server.py",
    Path("视频合成") / "剪辑工作台" / "editor_server.py",
)
_ENV = "FILM_NARRATOR_ROOT"


def _has_root_marker(d: Path) -> bool:
    return any((d / s).is_file() for s in _SENTINELS)


def _git_root(start: Path) -> Path | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
    except Exception:
        return None
    return Path(out) if out else None


def find_repo_root(start: Path | None = None) -> Path:
    """返回仓库根 Path；找不到则抛 RuntimeError（面向用户的一行话）。"""
    env = os.environ.get(_ENV)
    if env and _has_root_marker(Path(env)):
        return Path(env).resolve()
    base = (start or Path.cwd()).resolve()
    for cand in (base, *base.parents):
        if _has_root_marker(cand):
            return cand
    g = _git_root(base)
    if g is not None and _has_root_marker(g):
        return g
    here = Path(__file__).resolve()
    for cand in (*here.parents,):
        if _has_root_marker(cand):
            return cand
    raise RuntimeError(
        "未找到 film-narrator 仓库根目录：请在项目 checkout 内运行，"
        f"或设置环境变量 {_ENV}=<仓库绝对路径>。"
    )
