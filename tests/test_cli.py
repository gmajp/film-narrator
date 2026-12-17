"""cli 入口脚本存在性与参数校验（不真正起服务）。"""
from pathlib import Path

import pytest

from film_narrator import cli

ROOT = Path(__file__).resolve().parents[1]


def test_scripts_exist():
    assert (ROOT / cli._STUDIO).is_file()
    assert (ROOT / cli._EDITOR).is_file()


def test_requires_subcommand():
    with pytest.raises(SystemExit):
        cli.main([])
