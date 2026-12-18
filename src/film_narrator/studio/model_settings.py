"""Local, per-task Chat Completions overrides shared by studio workers."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

HOME = Path.home() / ".film-narrator"
TASKS = ("plot", "cast", "narration", "match")
PLOT_MODEL = "qwen3.8-omni-flash"
MIMO_MODEL = "mimo-v2.6-flash"
MIMO_BASE = "https://api.xiaomimimo.com/v1"
DEFAULT = dict(frames=170, units=100, output=32000, concurrency=6, thinking="budget", budget=8192)
LIMITS = {
    "frames": (22, 10000),
    "units": (8, 10000),
    "output": (1, 1000000),
    "concurrency": (1, 32),
    "budget": (1, 1000000),
}


def path(task):
    if task not in TASKS:
        raise ValueError("未知任务")
    return HOME / (task + ".json")


def read(task):
    try:
        return json.loads(path(task).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def public():
    result = {}
    for task in TASKS:
        item = read(task)
        result[task] = {k: v for k, v in item.items() if k != "key"}
    return result


def save(data):
    if not isinstance(data, dict):
        raise ValueError("无效配置")
    task = data.get("task")
    target = path(task)
    if data.get("reset") is True:
        target.unlink(missing_ok=True)
        return
    model, base, key = (data.get(k, "") for k in ("model", "base", "key"))
    if not all(isinstance(v, str) for v in (model, base, key)):
        raise ValueError("请检查模型配置")
    if task == "plot":
        model = model.strip()
        if model not in (PLOT_MODEL, MIMO_MODEL):
            raise ValueError(f"剧情理解仅支持 {PLOT_MODEL} 和 {MIMO_MODEL}")
        mode = data.get("thinking", "default")
        if mode not in ("default", "off", "budget", "low", "medium", "high"):
            raise ValueError("未知思考模式")
        if model == MIMO_MODEL and mode not in ("default", "off"):
            raise ValueError("MiMo 仅支持开启或关闭思考")
        item = dict(model=model, thinking=mode)
        for k, (lo, hi) in LIMITS.items():
            if k == "budget" and mode != "budget":
                continue
            value = data.get(k, DEFAULT[k])
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{k} 需要 {lo} 到 {hi} 之间的整数")
            item[k] = value
        HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=HOME, delete=False, mode="w", encoding="utf-8") as f:
            json.dump(item, f)
        os.replace(f.name, target)
        return
    base = base.strip().rstrip("/")
    model = model.strip()
    try:
        url = urlsplit(base)
        local = url.hostname in ("localhost", "127.0.0.1", "::1")
        valid = url.hostname and (url.scheme == "https" or (local and url.scheme == "http"))
        valid = (
            valid and url.port != 0 and url.username is None and not url.query and not url.fragment
        )
    except ValueError:
        valid = False
    if (
        not valid
        or "\\" in base
        or any(c.isspace() for c in base)
        or base.endswith("/chat/completions")
    ):
        raise ValueError(
            "请填写 HTTPS Base URL，本机可用 HTTP，请勿包含认证信息、查询串或 /chat/completions"
        )
    if not model or model.startswith("-") or any(ord(c) < 32 for c in model):
        raise ValueError("请填写模型 ID")
    old = read(task)
    if not key and old.get("base") == base:
        key = old.get("key")
    if not key or not key.isascii() or not key.isprintable() or key.strip() != key:
        raise ValueError("请填写 API Key，更换地址后需重新填写")
    item = dict(model=model, base=base, key=key)
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=HOME, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(item, f)
    os.replace(f.name, target)


def fingerprint(profile):
    params = {k: v for k, v in profile.items() if k not in ("key", "concurrency")}
    return hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()


def window_args(p):
    return [
        "--min-frames",
        str(min(120, p["frames"])),
        "--max-frames",
        str(p["frames"]),
        "--max-units",
        str(p["units"]),
    ]


def generation_args(p, disable=False):
    mode = "off" if disable else p["thinking"]
    args = [
        "--model",
        p["model"],
        "--api-base",
        p["base"],
        "--api-key-env",
        "SCRIPT_API_KEY",
        "--max-output-tokens",
        str(p["output"]),
        "--thinking-budget",
        str(p["budget"]) if mode == "budget" else "0",
    ]
    if mode == "off":
        args.append("--no-thinking")
    elif mode in ("low", "medium", "high"):
        args.extend(["--reasoning-effort", mode])
    return args
