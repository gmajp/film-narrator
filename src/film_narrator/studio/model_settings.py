"""剧情理解（plot）的生成参数档案，以及旧版文本任务档案的只读入口。

文本任务（cast/narration/match）的模型清单已经收进 ~/.film-narrator/config.toml，
读写都走 studio/model_registry.py——同一件事存两处迟早对不上。这里只保留：
plot 的生成参数（frames/units/thinking…），以及一次性迁移用的旧档案读取。"""

import hashlib
import json
import os
from pathlib import Path
import tempfile
from film_narrator.core import model_check

HOME = Path.home() / ".film-narrator"
TASKS = ("plot", "cast", "narration", "match")
TEXT_TASKS = ("cast", "narration", "match")   # 旧档案迁移用；清单本身见 model_registry
PLOT_MODEL = "qwen3.8-omni-flash"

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


def _load(task):
    return _norm(task, _raw(task))


def legacy_rows(task):
    """旧版 <task>.json 的档案行，仅供登记层一次性迁移进 config.toml。"""
    if task not in TEXT_TASKS:
        return []
    return [dict(r) for r in _load(task)["profiles"]]


def legacy_active(task):
    """旧 <task>.json 里 active 指向的模型名——迁移进 config 时保留用户的选择。"""
    if task not in TEXT_TASKS:
        return ""
    item = _load(task)
    hit = next((r for r in item["profiles"] if r["id"] == item["active"]
                or r["label"] == item["active"]), None)
    return str((hit or {}).get("model") or "")


def corrupt(task):
    """旧档案存在但解析不了——迁移前坏了要说得清，不能静默当成没配置。"""
    try:
        json.loads(path(task).read_text(encoding="utf-8"))
        return False
    except FileNotFoundError:
        return False
    except (json.JSONDecodeError, UnicodeError, OSError):
        return True


def read(task):
    """plot 返回生成参数；文本任务返回当前生效的模型档案（无档案则为空 dict）。"""
    item = _load(task)
    if task not in TEXT_TASKS:
        return {k: v for k, v in item.items() if k != "key"}
    for row in item["profiles"]:
        if row["id"] == item["active"]:
            return dict(row)
    return {}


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


# Base URL 与模型 ID 的规则与 CLI 预检共用一份实现，见 core/model_check.py
_check_base = model_check.validate_base
_check_model = model_check.validate_model


def save(data):
    if not isinstance(data, dict):
        raise ValueError("无效配置")
    task = data.get("task")
    if task not in TASKS:
        raise ValueError("未知任务")
    if task in TEXT_TASKS:
        raise ValueError("文本任务的模型清单已统一在 config.toml 里维护，请在设置页编辑")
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
