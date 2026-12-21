"""Read credentials from the process environment, then config.toml."""
from __future__ import annotations

import os


def key(*names: str) -> str:
    """按给定名字依次找：进程环境变量 → config.toml（[providers.*]/能力块行内 key）。都没有 → ""。

    config.toml 是唯一配置文件；环境变量优先级更高，便于临时覆盖。"""
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    from film_narrator.core import config
    ck = config.keys()
    for n in names:
        if ck.get(n):
            return ck[n]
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
