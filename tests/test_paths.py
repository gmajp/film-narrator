"""find_repo_root 的单测：命中哨兵 / 环境变量 / 找不到报错。"""
from pathlib import Path

import pytest

from film_narrator import paths
from film_narrator.paths import find_repo_root

ROOT = Path(__file__).resolve().parents[1]


def test_find_from_path_inside_repo():
    assert find_repo_root(ROOT / "创作台") == ROOT


def test_env_override(monkeypatch, tmp_path):
    (tmp_path / "创作台").mkdir()
    (tmp_path / "创作台" / "studio_server.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("FILM_NARRATOR_ROOT", str(tmp_path))
    assert find_repo_root(tmp_path) == tmp_path


def test_missing_raises(monkeypatch, tmp_path):
    # 屏蔽哨兵与 git，使任何路径都不命中 → 应抛 RuntimeError
    monkeypatch.delenv("FILM_NARRATOR_ROOT", raising=False)
    monkeypatch.setattr(paths, "_SENTINELS", (Path("nope/__never__.py"),))
    monkeypatch.setattr(paths, "_git_root", lambda s: None)
    with pytest.raises(RuntimeError):
        find_repo_root(tmp_path)
