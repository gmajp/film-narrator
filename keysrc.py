#!/usr/bin/env python3
"""向后兼容 shim：真实实现见 film_narrator.core.secrets。

保留根模块名 `keysrc`，使既有 `import keysrc` 无需改动即可继续工作。
密钥唯一入口是 ~/.film-narrator/config.toml（能力块结构），进程环境变量可临时覆盖。
"""
import os as _os
import sys as _sys

_src = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "src")
if _src not in _sys.path:
    _sys.path.insert(0, _src)

from film_narrator.core.secrets import key, masked  # noqa: E402,F401

__all__ = ["key", "masked"]
