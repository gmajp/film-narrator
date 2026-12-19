"""Read environment variables, then local configuration and legacy credentials."""
from __future__ import annotations

import os
import pathlib

LEGACY = pathlib.Path.home() / ".codex" / "secrets.env"
SECRETS = pathlib.Path.home() / ".film-narrator" / "secrets.env"
_cache: dict = {}


def _load_file(path: pathlib.Path) -> dict:
    if path in _cache:
        return _cache[path]
    d: dict = {}
    try:
        for ln in path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    _cache[path] = d
    return d


def key(*names: str) -> str:
    """按给定名字依次找：环境变量 → config.toml [keys] → secrets.env。都没有 → ""。

    config.toml 是新的单一入口；没有它时行为与旧版完全一致（仍读 secrets.env）。"""
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    from film_narrator.core import config
    ck = config.keys()
    for n in names:
        if ck.get(n):
            return ck[n]
    d = {**_load_file(LEGACY), **_load_file(SECRETS)}
    for n in names:
        if d.get(n):
            return d[n]
    return ""


BASE_SECRET = {"ark": ("ARK_API_KEY",),
               "dashscope": ("DASHSCOPE_API_KEY", "QWEN_API_KEY", "LLM_API_KEY")}


def key_for_base(base: str) -> str:
    """模型档案没填 key 时，按接口地址取密钥：先内置服务商，再 config [providers] 的第三方。"""
    from film_narrator.core.model_check import provider

    names = BASE_SECRET.get(provider(base))
    if names:
        return key(*names)
    from film_narrator.core import config
    return config.key_for_base_url(base)


def masked(*names: str) -> str:
    v = key(*names)
    if len(v) > 18:
        return v[:10] + "…" + v[-4:]
    return "(空)" if not v else "***"
