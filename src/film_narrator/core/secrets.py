"""密钥统一读取：环境变量 → ~/.codex/secrets.env（唯一真值，0600，仓库外）。

原则：代码/仓库/配置里都不再存明文密钥，也不再有第二份副本；取不到返回空串，由调用方明确报错。
"""
from __future__ import annotations

import os
import pathlib

SECRETS = pathlib.Path.home() / ".codex" / "secrets.env"
_cache: dict = {}


def _load_file() -> dict:
    if SECRETS in _cache:
        return _cache[SECRETS]
    d: dict = {}
    try:
        for ln in SECRETS.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                d[k.strip()] = v.strip()
    except Exception:
        pass
    _cache[SECRETS] = d
    return d


def key(*names: str) -> str:
    """按给定名字依次找：环境变量 → secrets.env。都没有 → ""。"""
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    d = _load_file()
    for n in names:
        if d.get(n):
            return d[n]
    return ""


def masked(*names: str) -> str:
    v = key(*names)
    if len(v) > 18:
        return v[:10] + "…" + v[-4:]
    return "(空)" if not v else "***"
