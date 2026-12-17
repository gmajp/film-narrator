#!/usr/bin/env python3
"""向后兼容 shim：真实实现见 film_narrator.core.secrets。

保留根模块名 `keysrc`，使既有 `import keysrc` 无需改动即可继续工作。
shortcut: 过渡期垫片；待各调用方改用 `from film_narrator.core.secrets import key` 后删除。
"""
import os as _os
import sys as _sys

_src = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "src")
if _src not in _sys.path:
    _sys.path.insert(0, _src)

from film_narrator.core.secrets import SECRETS, key, masked  # noqa: E402,F401

__all__ = ["key", "masked", "SECRETS"]
