"""Local, per-task Chat Completions overrides shared by studio workers."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from film_narrator.core import model_check

HOME = Path.home() / ".film-narrator"
TASKS = ("plot", "cast", "narration", "match")
TEXT_TASKS = ("cast", "narration", "match")
MAX_PROFILES = 20
PLOT_MODEL = "qwen3.8-omni-flash"
# 配置是模型的唯一来源：首次启动按这张表生成 ~/.film-narrator/<task>.json，
# 之后界面只读文件，不再内置任何模型名。key 留空表示用 config.toml 里该服务商的密钥。
DASHSCOPE_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK_BASE = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_MODELS = {
    "cast": [("qwen-plus", DASHSCOPE_BASE), ("qwen3.7-flash", DASHSCOPE_BASE)],
    "narration": [("kimi-k3.1-pro", DASHSCOPE_BASE), ("deepseek-v4.1-flash", DASHSCOPE_BASE),
                  ("qwen3.8-max", DASHSCOPE_BASE), ("qwen3.8-flash", DASHSCOPE_BASE),
                  ("qwen4-max", DASHSCOPE_BASE), ("doubao-seed-evolving", ARK_BASE),
                  ("doubao-seed-2.1-lite", ARK_BASE), ("doubao-seed-2.1-pro", ARK_BASE),
                  ("doubao-seed-2.1-turbo", ARK_BASE)],
    "match": [("qwen-plus", DASHSCOPE_BASE),           # 默认：26tok/行、95%前缀缓存，实测性价比最优
              ("qwen3.7-flash", DASHSCOPE_BASE)],      # 省钱档：需 profile 写 {"model":"qwen3.7-flash","enable_thinking":false}，缓存与质量待验证
}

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


def _write(target, item):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=HOME, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(item, f)
    os.replace(f.name, target)


def _pid(model, base):
    return hashlib.sha1(f"{model}\n{base}".encode()).hexdigest()[:8]


def _raw(task):
    try:
        return json.loads(path(task).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError, OSError):
        return {}


def _norm(task, raw):
    """统一成 {active, profiles:[{id,label,model,base,key}]}；旧版单档案自动迁移。"""
    if task not in TEXT_TASKS:
        return raw
    rows = raw.get("profiles")
    if not isinstance(rows, list):
        if raw.get("model") and raw.get("base"):
            rows = [dict(raw)]
        else:
            rows = []
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not row.get("model") or not row.get("base"):
            continue
        model, base = str(row["model"]), str(row["base"])
        pid = str(row.get("id") or _pid(model, base))
        if pid in seen:
            continue
        seen.add(pid)
        out.append({"id": pid, "label": str(row.get("label") or model), "model": model,
                    "base": base, "key": str(row.get("key") or "")})
    # active 显式写空串＝用户选回了内置模型，要尊重；
    # 缺字段或指向不存在的 id 才回落到第一个档案（手改文件时少踩坑）。
    raw_active = raw.get("active", None)
    ids = {r["id"] for r in out}
    if isinstance(raw_active, str) and not raw_active.strip():
        active = ""
    else:
        active = str(raw_active or "")
        if active not in ids:
            active = out[0]["id"] if out else ""
    return {"active": active, "profiles": out}


def corrupt(task):
    """文件存在但解析不了。读接口会静默当成没配置，诊断时要能说清是哪种情况。"""
    try:
        json.loads(path(task).read_text(encoding="utf-8"))
        return False
    except FileNotFoundError:
        return False
    except (json.JSONDecodeError, UnicodeError, OSError):
        return True


def _load(task):
    return _norm(task, _raw(task))


def read(task):
    """plot 返回生成参数；文本任务返回当前生效的模型档案（无档案则为空 dict）。"""
    item = _load(task)
    if task not in TEXT_TASKS:
        return {k: v for k, v in item.items() if k != "key"}
    for row in item["profiles"]:
        if row["id"] == item["active"]:
            return dict(row)
    return {}


def entries(task):
    """含密钥的完整档案列表，仅供本机 CLI 探测使用，绝不经过 HTTP。"""
    return [dict(r) for r in _load(task)["profiles"]], _load(task)["active"]


def resolve(task, pid):
    """按档案 id 取完整配置；id 为空返回当前生效档案。"""
    item = _load(task)
    if task not in TEXT_TASKS:
        return read(task)
    for row in item["profiles"]:
        if row["id"] == (pid or item["active"]):
            return dict(row)
    return {}


def seed(task, key_ok=None):
    """首次落盘用的 [(model, base, key)] 列表。有 config.toml 且能力块声明了该任务
    就用它声明的（尊重显式配置，行内 api_key 一并带上，不按密钥过滤）；
    否则回落到内置默认表，并按 key_ok(base) 去掉没密钥的服务商。"""
    from film_narrator.core import config
    if config.exists():
        profs = (config.capability_blocks().get(task) or {}).get("profiles") or []
        if profs:
            return [(x["model"], x["base"], x.get("key") or "") for x in profs]
    pairs = DEFAULT_MODELS.get(task, [])
    return [(m, b, "") for m, b in pairs if (key_ok(b) if key_ok else True)]


def plot_defaults():
    """config.toml 的 [plot] 块 → save() 入参形式，供 plot.json 首次落盘作首值。
    未配置返回 {}。界面改过 plot.json 后以文件为准（ensure 语义：已存在不动）。"""
    from film_narrator.core import config
    pp = config.plot_params()
    if not pp:
        return {}
    d = {"model": PLOT_MODEL}
    for k in ("thinking", "budget", "frames", "units", "output", "concurrency"):
        if k in pp:
            d[k] = pp[k]
    return d


def ensure(task, pairs, extra=None):
    """首次使用时按默认表落盘，让配置文件成为唯一可读来源。已存在则不动。
    extra 是给非文本档案（如 plot 生成参数）的首值字段。"""
    target = path(task)
    if target.exists():
        return
    rows = [{"id": _pid(m, b), "label": m, "model": m, "base": b, "key": k}
            for m, b, k in pairs]
    if rows:
        _write(target, {"v": 1, "active": rows[0]["id"], "profiles": rows})
    elif extra:
        _write(target, dict(extra))
    else:
        return
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def has(task, pid):
    """pid 是否属于该任务的档案（用于区分「选自配模型」与「选内置模型」）。"""
    if task not in TEXT_TASKS or not pid:
        return False
    return any(r["id"] == pid for r in _load(task)["profiles"])


def options(task):
    """给界面用的档案列表（不含密钥）。"""
    item = _load(task)
    return item["active"], [
        {k: row[k] for k in ("id", "label", "model", "base")} for row in item["profiles"]
    ]


def public():
    result = {}
    for task in TASKS:
        if task in TEXT_TASKS:
            active, rows = options(task)
            result[task] = {"active": active, "profiles": rows}
        else:
            result[task] = {k: v for k, v in read(task).items() if k != "key"}
    return result


# Base URL 与模型 ID 的规则与 CLI 预检共用一份实现，见 core/model_check.py
_check_base = model_check.validate_base
_check_model = model_check.validate_model


def _save_text(task, data):
    target = path(task)
    if data.get("reset") is True:
        target.unlink(missing_ok=True)
        return
    item = _load(task)
    rows, active = item["profiles"], item["active"]
    action = str(data.get("action") or "add")
    if action == "remove":
        pid = str(data.get("id") or "")
        rows = [r for r in rows if r["id"] != pid]
        if active not in {r["id"] for r in rows}:
            active = rows[0]["id"] if rows else ""
    elif action == "select":
        pid = str(data.get("id") or "")
        if pid and pid not in {r["id"] for r in rows}:
            raise ValueError("模型档案不存在")
        active = pid
    elif action == "add":
        base = _check_base(str(data.get("base") or ""))
        model = _check_model(str(data.get("model") or ""))
        key = str(data.get("key") or "")
        label = str(data.get("label") or "").strip()[:40] or model
        pid = _pid(model, base)
        old = next((r for r in rows if r["id"] == pid), None)
        if not key:
            key = (old or {}).get("key", "")
        if not key or not key.isascii() or not key.isprintable() or key.strip() != key:
            raise ValueError("请填写 API Key")
        row = {"id": pid, "label": label, "model": model, "base": base, "key": key}
        rows = [row if r["id"] == pid else r for r in rows]
        if old is None:
            if len(rows) >= MAX_PROFILES:
                raise ValueError(f"每个任务最多 {MAX_PROFILES} 个模型档案")
            rows.append(row)
        active = pid
    else:
        raise ValueError("未知操作")
    _write(target, {"v": 1, "active": active, "profiles": rows})


def save(data):
    if not isinstance(data, dict):
        raise ValueError("无效配置")
    task = data.get("task")
    if task not in TASKS:
        raise ValueError("未知任务")
    if task in TEXT_TASKS:
        _save_text(task, data)
        return
    target = path(task)
    if data.get("reset") is True:
        target.unlink(missing_ok=True)
        return
    model, base = data.get("model", ""), data.get("base", "")
    if not isinstance(model, str) or not isinstance(base, str):
        raise ValueError("请检查模型配置")
    if task == "plot":
        model = model.strip()
        if model != PLOT_MODEL:
            raise ValueError(f"剧情理解仅支持 {PLOT_MODEL}")
        mode = data.get("thinking", "default")
        if mode not in ("default", "off", "budget", "low", "medium", "high"):
            raise ValueError("未知思考模式")
        item = dict(model=model, thinking=mode)
        for k, (lo, hi) in LIMITS.items():
            if k == "budget" and mode != "budget":
                continue
            value = data.get(k, DEFAULT[k])
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError(f"{k} 需要 {lo} 到 {hi} 之间的整数")
            item[k] = value
        _write(target, item)
        return
    raise ValueError("未知任务")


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
