#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通用「分镜剧本 -> 电影解说稿」生成器（火山方舟 OpenAI 兼容接口，流式）。

示例：
  python3 generate.py \
    --movie 灵异第六感 \
    --input  /abs/path/raw_plot_combined.txt \
    --model  doubao-seed-2.1-lite \
    --genre  "悬疑 / 剧情 / 惊悚" \
    --duration "短视频解说｜建议 5-8 分钟" \
    --out-dir  /abs/path/output/06_解说稿/run_doubao-lite_v1

API Key 优先级：--key > 环境变量 ARK_API_KEY。
"""
import argparse, json, os, pathlib, sys, time, urllib.request, urllib.error

URL = "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
# 友好别名 -> 方舟模型 id
ALIASES = {
    "doubao-seed-2.1-lite":  "doubao-seed-2-1-lite-260915",
    "doubao-seed-2.1-pro":   "doubao-seed-2-1-pro-260915",
    "doubao-seed-2.1-turbo": "doubao-seed-2-1-turbo-260628",
    "kimi-k3.1-pro":         "kimi-k3-1-pro-261024",
    "doubao-seed-evolving":    "doubao-seed-evolving",
}

def resolve_model(m):
    return ALIASES.get(m, m)  # 也可直接传真实 id

DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
_DS_PREFIX = ("qwen", "deepseek")
_DS_EXACT = {"kimi-k3.1-pro"}
def _is_dashscope(m): return str(m).startswith(_DS_PREFIX) or m in _DS_EXACT
def _has_keysrc():
    try:
        sys.path.insert(0, str(next(_a for _a in [pathlib.Path(__file__).resolve(),*pathlib.Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())))
        import keysrc  # noqa: F401
        return True
    except Exception:
        return False


def _ds_key():
    k = os.getenv("DASHSCOPE_API_KEY", "")
    if not k:
        try:
            sys.path.insert(0, str(next(_a for _a in [pathlib.Path(__file__).resolve(),*pathlib.Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())))
            import keysrc
            k = keysrc.key("DASHSCOPE_API_KEY", "QWEN_API_KEY", "LLM_API_KEY")
        except Exception:
            k = ""
    return k

def build_prompt(prompt_md, script_text, movie, genre, duration, extra_vars):
    t = pathlib.Path(prompt_md).read_text(encoding="utf-8")
    has_slot = "{{粘贴剧本}}" in t
    repl = {
        "{{片名}}": movie, "{{类型}}": genre,
        "{{平台/时长}}": duration, "{{粘贴剧本}}": script_text,
    }
    for k, v in extra_vars.items():
        repl["{{" + k + "}}"] = v
    for k, v in repl.items():
        t = t.replace(k, v)
    # 未被替换的已知槽位兜底：否则会把这些字面量原样喂给模型（{{字数区间}} 就属于这类）
    t = t.replace("{{字数区间}}", "见文末《任务单·篇幅》")
    if not has_slot:                       # 通用指令型 prompt(如第一人称 v2.3)无占位符：把剧本作为素材附在末尾
        t = t.rstrip() + "\n\n---\n# 剧本素材（据此创作，勿改写上方指令）\n\n" + script_text + "\n"
    return t

def call(api_key, model, full_prompt, max_tokens, thinking, effort, timeout, url=None, extra=None):
    payload = {"model": model,
               "messages": [{"role": "user", "content": full_prompt}],
               "max_tokens": max_tokens, "stream": True,
               "stream_options": {"include_usage": True}}
    if thinking:
        payload["thinking"] = {"type": "enabled"}
        if effort:
            payload["effort"] = effort
    if extra:
        payload.update(extra)
    req = urllib.request.Request(url or URL, data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    reasoning, content, usage = [], [], {}
    t0 = time.time(); lastp = t0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "ignore").strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if data == "[DONE]":
                break
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices", []):
                d = ch.get("delta", {}) or {}
                if d.get("reasoning_content"):
                    reasoning.append(d["reasoning_content"])
                if d.get("content"):
                    content.append(d["content"])
            now = time.time()
            if now - lastp >= 2:
                lastp = now
                print("[progress] 正文%d字 · 思考%d字 · 用时%ds" % (
                    sum(len(x) for x in content), sum(len(x) for x in reasoning), int(now - t0)),
                    file=sys.stderr, flush=True)
    return "".join(content), "".join(reasoning), usage, time.time() - t0

def main():
    p = argparse.ArgumentParser(description="通用解说稿生成器")
    p.add_argument("--movie", required=True, help="片名（用于{{片名}}与输出文件名）")
    p.add_argument("--input", required=True, help="剧本全文 txt 的绝对路径")
    p.add_argument("--prompt", default=str(pathlib.Path(__file__).parent / "prompt.md"),
                   help="提示词 md 路径（默认同目录 prompt.md）")
    p.add_argument("--model", default="doubao-seed-2.1-lite", help="别名或方舟真实模型 id")
    p.add_argument("--out-dir", required=True, help="产物输出目录（建议 output/06_解说稿/<run_tag>）")
    p.add_argument("--genre", default="", help="类型（{{类型}}，可空）")
    p.add_argument("--duration", default="", help="平台/时长（{{平台/时长}}，可空）")
    p.add_argument("--var", action="append", default=[], metavar="K=V",
                   help="额外占位符替换，可重复，如 --var 导演=M·N")
    p.add_argument("--key", default=os.getenv("ARK_API_KEY", "") or (__import__("keysrc").key("ARK_API_KEY") if _has_keysrc() else ""),
                    help="API Key（或环境变量 ARK_API_KEY / config.toml 的 [providers.ark]）")
    p.add_argument("--max-tokens", type=int, default=32000)
    p.add_argument("--thinking", default="on", choices=["on", "off"])
    p.add_argument("--effort", default="", help="可选：low/high/max 等（按模型支持）")
    p.add_argument("--timeout", type=int, default=1800)
    a = p.parse_args()

    extra = {}
    for kv in a.var:
        if "=" not in kv:
            sys.exit(f"--var 需要 K=V 形式，收到：{kv}")
        k, v = kv.split("=", 1); extra[k] = v

    script_text = pathlib.Path(a.input).read_text(encoding="utf-8")
    full_prompt = build_prompt(a.prompt, script_text, a.movie, a.genre, a.duration, extra)
    if os.getenv("NARRATION_API_BASE"):
        key = os.environ.get("NARRATION_API_KEY")
        if not key:
            sys.exit("缺少 NARRATION_API_KEY")
        base = os.environ["NARRATION_API_BASE"].rstrip("/")
        url = base + "/chat/completions"
        low = base.lower()
        # 走自定义地址时仍按服务商语义发参数：方舟要 thinking 开关与真实模型 id，
        # 百炼要 enable_thinking；其它端点不发送思考字段，免得被严格校验拒掉。
        model, thinking, effort, extra = a.model, False, "", None
        if "volces" in low or "/ark" in low:
            model, thinking, effort = resolve_model(a.model), (a.thinking == "on"), a.effort
        elif "dashscope" in low or "aliyuncs" in low:
            extra = {"enable_thinking": (a.thinking == "on")}
    elif _is_dashscope(a.model):
        dskey = _ds_key()
        if not dskey:
            sys.exit("缺少百炼密钥：~/.film-narrator/config.toml 的 [providers.dashscope] 或环境变量 DASHSCOPE_API_KEY")
        url = DASHSCOPE_URL; key = dskey; model = a.model; thinking = False; effort = ""
        extra = {"enable_thinking": (a.thinking == "on")}
    else:
        if not a.key:
            sys.exit("缺少 API Key：用 --key 或设置环境变量 ARK_API_KEY")
        url = URL; key = a.key; model = resolve_model(a.model); thinking = (a.thinking == "on"); effort = a.effort
        extra = None

    try:
        content, reasoning, usage, dt = call(key, model, full_prompt, a.max_tokens,
                                             thinking, effort, a.timeout, url, extra)
    except urllib.error.HTTPError as e:
        sys.exit(f"API 错误 HTTP {e.code}: {e.read().decode('utf-8', 'ignore')[:300]}")

    out = pathlib.Path(a.out_dir); out.mkdir(parents=True, exist_ok=True)
    (out / f"解说稿_{a.movie}.md").write_text(content, encoding="utf-8")
    (out / f"解说稿_{a.movie}_reasoning.txt").write_text(reasoning, encoding="utf-8")

    u = usage or {}
    cd = (u.get("completion_tokens_details") or {})
    print(f"✅ {out / f'解说稿_{a.movie}.md'}")
    print(f"   模型={model} · 耗时={dt:.1f}s · 正文{len(content)}字 思考{len(reasoning)}字 "
          f"· token in/out={u.get('prompt_tokens')}/{u.get('completion_tokens')}"
          f"（思考{cd.get('reasoning_tokens')}）")

if __name__ == "__main__":
    main()
