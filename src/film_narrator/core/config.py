"""单一配置文件 ~/.film-narrator/config.toml 的读取（NarratoAI 风格）。

把"密钥"和"每个任务用哪个模型"收进一个文件，用户只编辑这一处。不存在时一切
回落到旧的 secrets.env + <task>.json，老配置继续可用——这是渐进迁移，不是替换。

结构：
    [keys]                 # 各服务商密钥，留空即不启用
    dashscope = ""
    tavily    = ""
    ...
    [models]               # 每个任务的默认模型（plot 固定 qwen3.8-omni-flash）
    plot      = "qwen3.8-omni-flash"
    cast      = "qwen-plus"
    narration = "kimi-k3.1-pro"
    match     = "deepseek-v4-pro"
    [models.alternatives]  # 可选·比稿备选，下拉里额外出现的模型名
    narration = ["deepseek-v4.1-flash", "qwen4-max"]
    [models.bases]         # 可选·非默认服务商的接口地址；不写则 doubao*→方舟，其余→百炼
    "doubao-seed-2.1-pro" = "https://ark.cn-beijing.volces.com/api/v3"
"""

from __future__ import annotations

import pathlib

try:
    import tomllib as _toml  # Python 3.11+
except ModuleNotFoundError:                       # pragma: no cover - 3.9/3.10
    import tomli as _toml

CONFIG_PATH = pathlib.Path.home() / ".film-narrator" / "config.toml"

# [keys] 里的短名 → 代码统一使用的环境变量名（与 secrets.key 对齐）
KEY_ENV = {
    "dashscope": "DASHSCOPE_API_KEY",
    "qwen": "QWEN_API_KEY",
    "llm": "LLM_API_KEY",
    "script": "SCRIPT_API_KEY",
    "narration": "NARRATION_API_KEY",
    "match": "MATCH_API_KEY",
    "ark": "ARK_API_KEY",
    "tavily": "TAVILY_API_KEY",
    "baidu_api_key": "BAIDU_API_KEY",
    "baidu_secret_key": "BAIDU_SECRET_KEY",
    "moss": "MOSS_API_KEY",
    "baidu_baike_appid": "BAIDU_BAIKE_APPID",
}

DASHSCOPE_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK_BASE = "https://ark.cn-beijing.volces.com/api/v3"

_cache: dict = {"sig": None, "data": {}, "error": ""}


def _sig():
    try:
        st = CONFIG_PATH.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load() -> dict:
    """解析 config.toml；缺失或损坏返回 {}（损坏原因见 error()）。按 mtime 缓存。"""
    sig = _sig()
    if sig is None:
        _cache.update(sig=None, data={}, error="")
        return {}
    if sig == _cache["sig"]:
        return _cache["data"]
    try:
        with CONFIG_PATH.open("rb") as f:
            data = _toml.load(f)
        err = ""
    except Exception as exc:                          # 语法错也不崩，交给 doctor 报告
        data, err = {}, f"{type(exc).__name__}: {exc}"
    _cache.update(sig=sig, data=data, error=err)
    return data


def error() -> str:
    load()
    return _cache["error"]


def exists() -> bool:
    return CONFIG_PATH.is_file()


def keys() -> dict:
    """[keys] → {环境变量名: 值}，只含非空项。"""
    raw = load().get("keys") or {}
    out = {}
    for short, envname in KEY_ENV.items():
        v = raw.get(short)
        if v not in (None, ""):
            out[envname] = str(v).strip()
    return out


def key_for_env(env_name: str) -> str:
    return keys().get(env_name, "")


def _infer_base(model: str, bases: dict) -> str:
    if model in bases:
        return str(bases[model]).strip()
    m = model.lower()
    return ARK_BASE if (m.startswith("doubao") or "seed" in m) else DASHSCOPE_BASE


def models() -> dict:
    """[models] → {task: {"active": 模型名, "profiles": [{model, base}, ...]}}。

    profiles = 默认模型 + alternatives 备选，按 model 名去重；base 由 [models.bases]
    覆盖，否则 doubao*→方舟、其余→百炼。
    """
    m = load().get("models") or {}
    alts = m.get("alternatives") or {}
    bases = m.get("bases") or {}
    out = {}
    for task in ("plot", "cast", "narration", "match"):
        active = m.get(task)
        extra = alts.get(task) or []
        names = []
        if active:
            names.append(str(active).strip())
        for x in extra:
            x = str(x).strip()
            if x and x not in names:
                names.append(x)
        profiles = [{"model": n, "base": _infer_base(n, bases)} for n in names]
        out[task] = {"active": (str(active).strip() if active else ""), "profiles": profiles}
    return out

def tts_engine() -> str:
    """[tts] engine：剪辑台的默认配音引擎，取 edge / moss / baidu（默认 edge）。

    只是默认值；实际引擎与克隆音色仍可在剪辑台里切换覆盖。音色 ID 在剪辑台选，
    不在此配置（每个角色可不同）。"""
    t = load().get("tts") or {}
    eng = str(t.get("engine") or "edge").strip().lower()
    return eng if eng in ("edge", "moss", "baidu") else "edge"

# 已知字段白名单：出现未知键时报错，避免拼错静默失效（专业配置的基本盘）
KNOWN_TOP = {"keys", "models", "tts", "advanced"}
KNOWN_KEYS = set(KEY_ENV)
KNOWN_MODEL_TASKS = {"plot", "cast", "narration", "match", "alternatives", "bases"}
KNOWN_TTS = {"engine"}


def warnings() -> list:
    """返回配置里的未知字段提示（不致命，供 doctor 显示）。解析失败另有 error()。"""
    if error():
        return []
    d = load()
    out = []
    for k in d:
        if k not in KNOWN_TOP:
            out.append(f"未知配置段 [{k}]")
    for k in (d.get("keys") or {}):
        if k not in KNOWN_KEYS:
            out.append("未知密钥项 keys." + k)
    for k in (d.get("models") or {}):
        if k not in KNOWN_MODEL_TASKS:
            out.append(f"未知模型项 models.{k}（任务：plot/cast/narration/match）")
    for k in (d.get("tts") or {}):
        if k not in KNOWN_TTS:
            out.append(f"未知配音项 tts.{k}（可用：engine）")
    return out


def advanced() -> dict:
    """[advanced] 段：少量安全的调优项，缺省即用代码内置值。"""
    a = load().get("advanced") or {}
    out = {}
    if a.get("tavily_search_depth"):
        out["TAVILY_SEARCH_DEPTH"] = str(a["tavily_search_depth"]).strip()
    if a.get("baike_appid"):
        out["BAIDU_BAIKE_APPID"] = str(a["baike_appid"]).strip()
    return out
