"""单一配置文件 ~/.film-narrator/config.toml 的读取（NarratoAI 风格·能力块结构）。

结构按"能力"组织，每块自包含（provider 名引用服务商，密钥只注册一次）：

    [providers.dashscope]     # 服务商注册表：api_key 在这里填一次
    api_key = "sk-..."
    [providers.zhipu]         # 任意 OpenAI 兼容端点照此新增
    base_url = "https://open.bigmodel.cn/api/paas/v4"
    api_key  = "..."

    [plot]                    # 剧情理解（模型固定，块内可带生成参数）
    provider = "dashscope"
    model    = "qwen3.8-omni-flash"
    [cast] / [narration] / [match]   # 文本任务：provider/model/行内 key/alternatives
    [tavily]                  # 联网搜索
    [tts]                     # 配音引擎与密钥
    [advanced]                # 少量调优

优先级：进程环境变量 > config.toml > 内置默认。缺失或损坏一律按"未配置"处理，
错误原因经 error() 交给 doctor 报告。

旧版 [keys]/[models]/[models.using]/[models.bases] 不再解析——新项目，无历史用户。
"""

from __future__ import annotations

import os
import pathlib
import tempfile

try:
    import tomllib as _toml  # Python 3.11+
except ModuleNotFoundError:                       # pragma: no cover - 3.9/3.10
    import tomli as _toml

CONFIG_PATH = pathlib.Path.home() / ".film-narrator" / "config.toml"

# ── 写入侧护栏 ──────────────────────────────────────────────────────────
# 界面上的模型名、API Key、Base URL 都会被拼进 TOML 语句。引号/反斜杠/换行会
# 提前闭合字符串并拼出新语句，让整份配置解析失败——所有密钥一起读不出来。
_UNSAFE_CHARS = ('"', "\\", "\n", "\r")


def safe_scalar(value, what="值"):
    """写盘前的字符校验：拦住会破坏 TOML 结构的输入。"""
    v = str(value or "")
    if any(ch in v for ch in _UNSAFE_CHARS):
        raise ValueError(
            f"{what} 含有会破坏配置文件的字符（引号、反斜杠或换行），"
            "请确认没有把首尾引号一起粘贴进来")
    return v


def save_text(text):
    """config.toml 的唯一写入通道：先验证能解析，再原子替换。

    解析不过就放弃写入并抛错——宁可拒绝这一次保存，也不能把用户已有的一整份
    配置写成不可解析的半截文件。
    """
    try:
        _toml.loads(text)
    except Exception as exc:
        raise ValueError(f"配置写入已中止：新内容不是合法 TOML（{str(exc)[:120]}）") from exc
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(CONFIG_PATH.parent), delete=False,
                                        mode="w", encoding="utf-8", suffix=".tmp") as fh:
            fh.write(text)
            tmp = fh.name
        os.chmod(tmp, 0o600)          # 里面有密钥，临时文件也不能是全局可读
        os.replace(tmp, CONFIG_PATH)
        tmp = None
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    _cache.update(sig=None, data={}, error="")

DASHSCOPE_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
ARK_BASE = "ark.cn-beijing"                       # 前缀匹配，完整地址见 _BUILTIN

# 内置服务商：块里只写 provider 名即可，端点不用重复填
_BUILTIN: dict = {
    "dashscope": {"base_url": DASHSCOPE_BASE,
                  "env": ("DASHSCOPE_API_KEY", "QWEN_API_KEY", "LLM_API_KEY")},
    "ark": {"base_url": "https://ark.cn-beijing.volces.com/api/v3", "env": ("ARK_API_KEY",)},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "env": ("GEMINI_API_KEY",)},
    "glm": {"base_url": "https://open.bigmodel.cn/api/paas/v4",
            "env": ("GLM_API_KEY", "ZHIPU_API_KEY")},
    "minimax": {"base_url": "https://api.minimaxi.chat/v1", "env": ("MINIMAX_API_KEY",)},
    "hunyuan": {"base_url": "https://api.hunyuan.cloud.tencent.com/v1",
                "env": ("HUNYUAN_API_KEY",)},
    "siliconflow": {"base_url": "https://api.siliconflow.cn/v1",
                    "env": ("SILICONFLOW_API_KEY",)},
    "xai": {"base_url": "https://api.x.ai/v1", "env": ("XAI_API_KEY",)},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "env": ("GROQ_API_KEY",)},
    "mistral": {"base_url": "https://api.mistral.ai/v1", "env": ("MISTRAL_API_KEY",)},
}
BUILTIN_BASE = {k: v["base_url"] for k, v in _BUILTIN.items()}

CAPABILITIES = ("plot", "cast", "narration", "match")
PLOT_MODEL = "qwen3.8-omni-flash"
THINKING_MODES = ("default", "off", "budget", "low", "medium", "high")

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


def _s(v) -> str:
    return str(v).strip() if v not in (None, "") else ""


def providers() -> dict:
    """[providers.<name>] → {name: {base_url, api_key}}，内置商自动补端点。"""
    raw = load().get("providers") or {}
    out = {}
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        nm = _s(name)
        base = _s(cfg.get("base_url")) or BUILTIN_BASE.get(nm, "")
        out[nm] = {"base_url": base.rstrip("/"), "api_key": _s(cfg.get("api_key"))}
    return out


def block(task: str) -> dict:
    """取某个能力块（providers 之外的顶层表），非 dict 或空值一律归一成 {}。"""
    v = load().get(task)
    return {str(k): v[k] for k in v} if isinstance(v, dict) else ({} if v is None else v)


def _block_rows(task: str) -> list:
    """能力块 → [{model, base, key}]。base 优先级：行内 base_url > provider 端点 > 按名推断。"""
    b = block(task)
    if not isinstance(b, dict):
        return []
    provs = providers()
    pname = _s(b.get("provider"))
    base = _s(b.get("base_url"))
    if not base:
        if pname in provs and provs[pname]["base_url"]:
            base = provs[pname]["base_url"]
        else:
            m0 = _s(b.get("model")).lower()
            who = "ark" if (m0.startswith("doubao") or "-seed" in m0) else "dashscope"
            base = BUILTIN_BASE[who]
    key = _s(b.get("api_key"))
    if not key and pname in provs:
        key = provs[pname]["api_key"]

    names, seen = [], set()
    active = _s(b.get("model"))
    if active:
        names.append(active)
        seen.add(active)
    for x in (b.get("alternatives") or []):
        x = _s(x)
        if x and x not in seen:
            names.append(x)
            seen.add(x)
    return [{"model": n, "base": base.rstrip("/"), "key": (key if n == active else "")}
            for n in names]


def capability_blocks() -> dict:
    """{task: {"active": 模型名, "profiles": [{model, base, key}, ...]}}，四个能力。"""
    out = {}
    for task in CAPABILITIES:
        rows = _block_rows(task)
        active = rows[0]["model"] if rows else ""
        out[task] = {"active": active, "profiles": rows}
    return out


# 兼容旧调用名：seed() 等只需要 {task: {active, profiles:[{model, base}]}}
def models() -> dict:
    out = capability_blocks()
    for v in out.values():
        for p in v["profiles"]:
            p.pop("key", None)
    return out


def key_for_base_url(base: str) -> str:
    """按接口地址命中已登记的密钥（[providers] 与能力块行内 key 都算）。"""
    b = (base or "").strip().rstrip("/")
    if not b:
        return ""
    for prov in providers().values():
        if prov["base_url"] == b and prov["api_key"]:
            return prov["api_key"]
    for task in CAPABILITIES:
        for row in _block_rows(task):
            if row["base"] == b and row["key"]:
                return row["key"]
    return ""


def keys() -> dict:
    """拍平成 {环境变量名: 值}，供 core.secrets 兜底使用。只含非空项。"""
    out = {}
    for name, prov in providers().items():
        envs = _BUILTIN.get(name, {}).get("env") or ()
        if not envs:                                   # 第三方商名→按 provider 名大写猜测无意义，
            envs = (f"{name.upper()}_API_KEY",)        # 留给 key_for_base_url 精确命中
        if prov["api_key"]:
            out[envs[0]] = prov["api_key"]
    p = block("plot")
    if isinstance(p, dict) and _s(p.get("api_key")):
        out["SCRIPT_API_KEY"] = _s(p["api_key"])
    t = block("tavily")
    if isinstance(t, dict) and _s(t.get("api_key")):
        out["TAVILY_API_KEY"] = _s(t["api_key"])
    tt = block("tts")
    if isinstance(tt, dict):
        if _s(tt.get("api_key")):
            out["MOSS_API_KEY"] = _s(tt["api_key"])
        if _s(tt.get("baidu_api_key")):
            out["BAIDU_API_KEY"] = _s(tt["baidu_api_key"])
        if _s(tt.get("baidu_secret_key")):
            out["BAIDU_SECRET_KEY"] = _s(tt["baidu_secret_key"])
    return out


def tts_engine() -> str:
    """[tts] engine：剪辑台的默认配音引擎（edge/moss/baidu，默认 edge，UI 仍可覆盖）。"""
    t = block("tts")
    eng = _s(t.get("engine")).lower() if isinstance(t, dict) else ""
    return eng if eng in ("edge", "moss", "baidu") else "edge"


def plot_params() -> dict:
    """[plot] 块里的生成参数 → {thinking, budget, frames, units, output, concurrency}。

    只返回用户显式写了且合法的项，键名与 model_settings.DEFAULT 对齐，
    供 plot.json 首次落盘作首值；界面与 save() 仍可覆盖。
    端点恒为百炼（该模型只在百炼提供），[plot] 的 provider/api_key 只决定取哪把密钥。"""
    p = block("plot")
    out: dict = {}
    if not isinstance(p, dict):
        return out
    think = _s(p.get("thinking"))
    if think:
        out["thinking"] = think if think in THINKING_MODES else "default"
    _lim = {"thinking_budget": ("budget", 1, 1000000), "frames": ("frames", 22, 10000),
            "units": ("units", 8, 10000), "max_output_tokens": ("output", 1, 1000000),
            "concurrency": ("concurrency", 1, 32)}
    for k, (dst, lo, hi) in _lim.items():
        if k in p and type(p[k]) is int and lo <= p[k] <= hi and not isinstance(p[k], bool):
            out[dst] = p[k]
        elif k in p:
            out.setdefault("_bad", []).append(k)
    return {k: v for k, v in out.items() if k != "_bad"}


# 已知结构白名单：出现未知段/键即告警，避免拼错静默失效
KNOWN_BLOCKS = {"providers", "plot", "cast", "narration", "match", "tavily", "tts", "advanced"}
KNOWN_BLOCK_FIELDS = {
    "plot": {"provider", "model", "api_key", "base_url", "frames", "units",
             "max_output_tokens", "thinking", "thinking_budget", "concurrency"},
    "cast": {"provider", "model", "api_key", "base_url", "alternatives"},
    "narration": {"provider", "model", "api_key", "base_url", "alternatives"},
    "match": {"provider", "model", "api_key", "base_url", "alternatives",
              "batch_cap", "max_tokens_per_row"},
    "tavily": {"api_key", "depth"},
    "tts": {"engine", "api_key", "baidu_api_key", "baidu_secret_key"},
    "advanced": {"baike_appid"},
    "providers": {"base_url", "api_key"},
}


def warnings() -> list:
    """配置里的未知段/键与明显误配提示（不致命，供 doctor 显示）。"""
    if error():
        return []
    d = load()
    out = []
    for k in d:
        if k not in KNOWN_BLOCKS:
            hint = "" if k not in ("keys", "models") else \
                   "（新版结构：密钥在 [providers.*]，模型在能力块）"
            out.append(f"未知配置段 [{k}]{hint}")
    for task in CAPABILITIES:
        b = block(task)
        for k in b:
            if k not in KNOWN_BLOCK_FIELDS[task]:
                out.append(f"未知配置项 {task}.{k}")
        if task == "plot" and _s(b.get("model")) and _s(b["model"]) != PLOT_MODEL:
            out.append(f"plot.model 固定为 {PLOT_MODEL}，配置被忽略")
        if task == "plot" and _s(b.get("provider")) not in ("", "dashscope", "qwen", "llm"):
            out.append("plot 固定走百炼端点，provider 只决定取哪把密钥")
        if task == "plot" and "thinking" in b and _s(b.get("thinking")) not in THINKING_MODES:
            out.append(f"plot.thinking 取值无效（{'/'.join(THINKING_MODES)}）")
        rows = _block_rows(task)
        if rows and rows[0]["base"] and not rows[0]["key"]:
            b2 = block(task)
            if isinstance(b2, dict) and _s(b2.get("base_url")) and not _s(b2.get("api_key")):
                out.append(f"{task} 填了 base_url 但缺 api_key/provider")
    for sec in ("tavily", "tts", "advanced"):
        b = block(sec)
        for k in b:
            if k not in KNOWN_BLOCK_FIELDS[sec]:
                out.append(f"未知配置项 {sec}.{k}")
    provs = providers()
    for name, cfg in provs.items():
        for k in (load().get("providers", {}).get(name) or {}):
            if k not in KNOWN_BLOCK_FIELDS["providers"]:
                out.append(f"未知配置项 providers.{name}.{k}")
        if cfg["api_key"] and not cfg["base_url"]:
            out.append(f"providers.{name} 填了 api_key 但缺 base_url")
    used = {_s(block(t).get("provider")) for t in CAPABILITIES if isinstance(block(t), dict)}
    used_bases = {p["base"] for t in CAPABILITIES for p in _block_rows(t)}
    for name, cfg in provs.items():
        if name in BUILTIN_BASE:
            continue   # 内置商（百炼/方舟）的密钥全局可用：doubao* 等模型名自动路由，不经能力块引用
        if name not in used and cfg["base_url"] not in used_bases:
            out.append(f"providers.{name} 已注册、未被引用（可删，或让某能力块 provider 指向它）")
    return out


def advanced() -> dict:
    """跨进程注入的少量调优项（TAVILY_* 来自 [tavily]，其余来自 [advanced]）。"""
    a = load().get("advanced") or {}
    t = block("tavily")
    out = {}
    depth = _s(t.get("depth")) if isinstance(t, dict) else ""
    if depth:
        out["TAVILY_SEARCH_DEPTH"] = depth
    if isinstance(a, dict) and _s(a.get("baike_appid")):
        out["BAIDU_BAIKE_APPID"] = _s(a["baike_appid"])
    return out


# ── 首次启动自动生成模板 ──────────────────────────────────────────────────────

CONFIG_TEMPLATE = '''\
# film-narrator 配置
# 首次启动自动生成。填一个服务商的 api_key 即可跑通，未填的自动跳过。
# 修改后保存即可生效，无需重启。

# ═══════════════════════════════════════════════════════
# 服务商密钥（填一个就够，多填备用）
# ═══════════════════════════════════════════════════════

[providers.dashscope]
# 百炼（推荐，剧本生成必须用这个）
# 注册：https://dashscope.console.aliyun.com/apiKey
api_key = ""
base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# [providers.openai]
# # 注册：https://platform.openai.com/api-keys
# api_key = ""
# base_url = "https://api.openai.com/v1"

# [providers.moonshot]
# # 注册：https://platform.moonshot.cn/console/api-keys
# api_key = ""
# base_url = "https://api.moonshot.cn/v1"

# [providers.deepseek]
# # 注册：https://platform.deepseek.com/api_keys
# api_key = ""
# base_url = "https://api.deepseek.com"

# [providers.ark]
# # 注册：https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey
# api_key = ""
# base_url = "https://ark.cn-beijing.volces.com/api/v3"

# ═══════════════════════════════════════════════════════
# 能力分配（provider 选上面哪个服务商，model 选模型）
# ═══════════════════════════════════════════════════════

[plot]
# 剧本生成（固定 qwen3.9-omni-flash，只能走百炼）
provider = "dashscope"
model = "qwen3.9-omni-flash"

[cast]
# 角色识别
provider = "dashscope"
model = "qwen-plus"

[narration]
# 解说文案（可换 openai/deepseek/moonshot 等）
provider = "dashscope"
model = "qwen-plus"

[match]
# 画面匹配
provider = "dashscope"
model = "deepseek-v4-pro"

# ═══════════════════════════════════════════════════════
# TTS 配音（默认 edge，免费无需 key）
# ═══════════════════════════════════════════════════════

[tts]
engine = "edge"
# 可选：edge / moss / baidu
#
# moss（声音克隆，复用百炼 key）：
# engine = "moss"
# api_key = ""          # 留空则用 [providers.dashscope] 的 key
#
# baidu（需单独注册）：
# engine = "baidu"
# baidu_api_key = ""
# baidu_secret_key = ""

# ═══════════════════════════════════════════════════════
# 联网搜索（可选，不填跳过搜索）
# ═══════════════════════════════════════════════════════

[tavily]
# 注册：https://app.tavily.com
api_key = ""
'''


def ensure_config() -> bool:
    """首次启动时生成带注释的 config.toml 模板。返回 True 表示新建了。"""
    if CONFIG_PATH.exists():
        return False
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    return True
