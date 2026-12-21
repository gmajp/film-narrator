"""cli 入口脚本存在性与参数校验（不真正起服务）。"""
from pathlib import Path

import pytest

from film_narrator import cli

ROOT = Path(__file__).resolve().parents[1]


def test_scripts_exist():
    assert (ROOT / cli.STUDIO_REL).is_file()
    assert (ROOT / "src/film_narrator/synthesis/editor/editor.html").is_file()


def test_requires_subcommand():
    with pytest.raises(SystemExit):
        cli.main([])
