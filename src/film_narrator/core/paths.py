"""仓库根与关键目录定位（唯一事实来源）。

用哨兵(pyproject.toml + src/film_narrator)向上查找，不依赖文件深度——
这样后续把代码搬进 src/ 包时，根定位仍成立。
"""
from __future__ import annotations

import os
from pathlib import Path

_ENV = "FILM_NARRATOR_ROOT"
_MARK = ("pyproject.toml", "src/film_narrator")


def _hit(d: Path) -> bool:
    return all((d / m).exists() for m in _MARK)


def repo_root(start: Path | None = None) -> Path:
    env = os.environ.get(_ENV)
    if env and _hit(Path(env)):
        return Path(env).resolve()
    base = (start or Path.cwd()).resolve()
    for c in (base, *base.parents):
        if _hit(c):
            return c
    here = Path(__file__).resolve()
    for c in here.parents:
        if _hit(c):
            return c
    raise RuntimeError("找不到 film-narrator 仓库根（需含 pyproject.toml 与 src/film_narrator）")


def synthesis_dir() -> Path:
    """兼容旧引用：视频合成子系统已迁入包内。"""
    return repo_root() / "src" / "film_narrator" / "synthesis"
