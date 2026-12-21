"""导入项目时的 JSON 绝对路径改写（无重依赖，可跨平台独立单测）。"""
from __future__ import annotations

import json
import os
from pathlib import Path


def rewrite_imported_json(dst, prefixes, newroot):
    """把 dst 下各 *.json 里以 prefixes 任一项为前缀的绝对路径改写为 newroot。

    必须在 json.loads 之后的字符串值上做，不能对原始文本 replace：Windows 路径的
    反斜杠在 JSON 文本里是转义双写，文本级前缀匹配不上。分隔符同时认 os.sep、
    反斜杠、正斜杠，使本函数在任意平台都能正确处理两种风格路径。返回改写的文件数。
    """
    seps = (os.sep, "\\", "/")

    def _rw(v):
        if isinstance(v, str):
            for pre in prefixes:
                if not pre:
                    continue
                if v == pre or any(v.startswith(pre + sp) for sp in seps):
                    return newroot + v[len(pre):]
            return v
        if isinstance(v, dict):
            return {k: _rw(x) for k, x in v.items()}
        if isinstance(v, list):
            return [_rw(x) for x in v]
        return v

    n = 0
    for jf in Path(dst).rglob("*.json"):
        try:
            data = json.loads(jf.read_text(encoding="utf-8"))
            nd = _rw(data)
            if nd != data:
                jf.write_text(json.dumps(nd, ensure_ascii=False, indent=1), encoding="utf-8")
                n += 1
        except Exception:
            pass
    return n
