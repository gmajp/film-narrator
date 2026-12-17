"""core.paths.repo_root 的单测：命中哨兵 / 环境变量 / 找不到报错。"""
from pathlib import Path

import pytest

from film_narrator.core import paths
from film_narrator.core.paths import repo_root

ROOT = Path(__file__).resolve().parents[1]


def test_find_from_path_inside_repo():
    assert repo_root(ROOT / "创作台") == ROOT


def test_env_override(monkeypatch, tmp_path):
    (tmp_path / "src" / "film_narrator").mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv("FILM_NARRATOR_ROOT", str(tmp_path))
    assert repo_root(tmp_path) == tmp_path


def test_missing_raises(monkeypatch, tmp_path):
    monkeypatch.delenv("FILM_NARRATOR_ROOT", raising=False)
    monkeypatch.setattr(paths, "_MARK", ("nope_x", "nope_y"))
    with pytest.raises(RuntimeError):
        repo_root(tmp_path)
