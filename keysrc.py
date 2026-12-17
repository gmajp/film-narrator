#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""密钥统一读取：环境变量 → ~/.codex/secrets.env（唯一真值，0600，仓库外）。

用法：from keysrc import key
      k = key("DASHSCOPE_API_KEY", "LLM_API_KEY", "QWEN_API_KEY")
原则：**代码/仓库/配置里都不再存明文密钥，也不再有第二份副本**；取不到返回空串，由调用方明确报错。
"""
import os, pathlib

SECRETS = pathlib.Path.home() / ".codex" / "secrets.env"
_cache = {}


def _load_file():
    if SECRETS in _cache:
        return _cache[SECRETS]
    d = {}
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


def key(*names):
    """按给定名字依次找：环境变量 → secrets.env → 旧落盘位置。都没有 → ""。"""
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    d = _load_file()
    for n in names:
        if d.get(n):
            return d[n]
    return ""


def masked(*names):
    v = key(*names)
    return (v[:10] + "…" + v[-4:]) if len(v) > 18 else ("(空)" if not v else "***")
