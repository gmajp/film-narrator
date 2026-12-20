import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests


sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")


API_BASE = os.environ.get("LLM_API_BASE") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
API_KEY_ENV = "LLM_API_KEY"
DEFAULT_MODEL = "qwen-plus"
DEFAULT_TRANSCRIPT = Path("台词本.txt")   # 仅作占位；实际由管线/调用方显式传 --transcript
DEFAULT_WIKIPEDIA = Path("中间产物/网站资料/wiki_v13.md")
DEFAULT_BAIDU = Path("中间产物/网站资料/baidu_v11.md")
DEFAULT_PROMPT_TEMPLATE = Path("prompts/character_table_prompt.md")
DEFAULT_OUTPUT = Path("最终产物/role_table_latest.md")
DEFAULT_RAW_OUTPUT = Path("中间产物/生成/role_table_latest_response.json")
DEFAULT_MOVIE = ""
TAVILY_API_KEY_ENV = "TAVILY_API_KEY"
TAVILY_API_BASE = os.environ.get("TAVILY_API_BASE", "https://api.tavily.com/search")
WEB_TOOL_NAME = "tavily_search"
WEB_TOOL_INSTRUCTIONS = """
## 联网检索规则

只有在片尾 CAST、维基百科和百度百科无法确认某个必要事实时，才调用 tavily_search。

1. 优先使用角色名、演员名、剧本、官方演职员表等检索词。
2. 对准备写入角色表的人物弧光、职业或关系，先调用 tavily_search 核验；如果搜索也不能形成高置信度证据，人物弧光字段严格写“未形成人物弧光”。
3. 不要搜索泛泛的电影剧情来替代本地证据。
4. 搜索结果只能作为补充资料，不能覆盖片尾演职表中的明确证据。
5. 网页没有明确说明时，不得据此确定某事实属于哪个角色；不得仅依靠单条信息判断人物弧光。
6. 搜索不到可靠资料时，不要继续推测。
7. 搜索次数有限，完成必要补充后直接输出最终角色表。
"""

REQUIRED_WEB_INSTRUCTIONS = """
## 强制检索要求

本次运行启用了强制检索。最终输出前必须至少调用一次 tavily_search。

优先选择以下高风险事实进行核验：

1. 角色是否参与某个主要或重要事件；
2. 事件中的角色、地点或动作是否能可靠归属；
3. 次要角色的职业、关系和人物弧光；
4. 片尾 CAST、维基百科和百度百科之间存在冲突的信息。

如果搜索结果仍然不能证明某项事实，必须写“资料中未明确”，不得把搜索结果扩写成确定事实。
"""


EXTRA_ROLES = (
    ("cast", "片尾演职员表（权威种子）｜★有名单权：逐条纳入、不改顺序，作为名单主干"),
    ("roster", "★名单主干（程序生成·权威）｜行数/顺序/演员/角色名原值以此为准，不得增删改行"),
    ("maoyan", "猫眼演职员表｜★有名单权：cast 的 role 字段非空即为角色名（空才回填），可另补主干没有的角色；synopsis 为剧情简介"),
    ("1905", "1905电影网｜✗无名单权：只能为已有行回填角色名、补字段（人名后括注＝该演员外文名）"),
    ("tmdb", "TMDB｜✗无名单权：只能为已有行回填角色名、补字段"),
    ("wiki", "维基百科｜✗无名单权：角色背景与回填参考"),
    ("baidu", "百度百科｜✗无名单权：角色背景与回填参考"),
    ("外部资料｜✗无名单权：仅供回填与补字段",),
)


def label_extra(text: str, path: Path) -> str:
    name = str(path).lower()
    hint = "外部资料｜可参与名单整理与补全"
    for entry in EXTRA_ROLES:
        if entry[0] in name:
            hint = entry[1]
            break
    return f"### 外部资料 · {hint}\n\n{text}"


def read_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"找不到输入文件：{path}")
    return path.read_text(encoding="utf-8")


def read_text_opt(path) -> str:
    """可选输入：不存在/为空则返回空串（维基/百度已改由 --extra 统一注入）。"""
    try:
        p = Path(path) if path else None
        return p.read_text(encoding="utf-8") if (p and p.exists()) else ""
    except Exception:
        return ""


def strip_code_fence(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:markdown|md|text)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()



def build_fact_cards(roles: list[dict], sources: list[tuple[str, str]]) -> str:
    """用权威名单外文名在外部资料原文逐行精确匹配，命中行原样制成逐行对照卡。

    通用规则：只认外文名字面命中（去括号注后、撇号归一），不猜译名、不做模糊匹配。
    """
    lines = []
    seen = set()
    for role_item in roles:
        role = (role_item.get("role") or "").strip()
        anchor = re.sub(r"\s*\([^)]*\)\s*$", "", role)
        anchor = anchor.replace("\u2019", "'").strip()
        if not re.search(r"[A-Za-z]", anchor):
            continue
        key = anchor.lower()
        akey = (role_item.get("actor") or "").replace("配音：", "").replace("\u2019", "'").strip().lower()
        for label, text in sources:
            for raw_line in (text or "").splitlines():
                t = raw_line.strip()
                if not t or t.startswith("|"):
                    continue
                norm = t.replace("\u2019", "'").lower()
                norm2 = re.sub(r"\s+", " ", norm)
                # 通用闸：角色介绍行=短行+含"饰/配音/诠释"，长段落多为简介/花絮/影评
                if len(t) > 180 or not re.search(r"饰|飾|配音|诠释|詮釋", t):
                    continue
                if re.match(r'^[《“"]', t) or "是一部" in t:
                    continue
                role_hit = key in norm2 or (key + " ") in norm2 or (" " + key) in norm2
                if not role_hit:
                    rtoks = [w for w in re.split(r"[^a-z0-9']+", key) if w]
                    for frag in re.findall(r"[（(]\s*([A-Za-z][A-Za-z '\u2019.\-]*)\s*[）)]", t):
                        ftoks = [w for w in re.split(r"[^a-z0-9']+", frag.lower()) if w]
                        if ftoks and rtoks and ftoks[0] == rtoks[0] and set(ftoks) <= set(rtoks):
                            role_hit = True
                            break
                hit = role_hit
                if not role_hit and akey and re.search(r"饰演|飾演|扮演|配音", t):
                    # 演员名锚点只在角色介绍行生效（饰/飾演/扮演/配音 同行），避开花絮/影评
                    if akey in norm2 or any(
                        len(tok) >= 6 and re.search(r"(?<![a-z])" + re.escape(tok) + r"(?![a-z])", norm2)
                        for tok in akey.split()
                    ):
                        hit = True
                if hit:
                    # 只保留有叙事内容的行：去掉锚点词后仍需有句子标点或足够长度
                    residue = norm2.replace(key, "").replace(akey, "")
                    if not (any(ch in residue for ch in "。！？；，") or len(residue) >= 15):
                        continue
                    dedup_key = (key, t)
                    if dedup_key in seen:
                        continue
                    seen.add(dedup_key)
                    body_t = re.sub(r"^[*#> ]+", "", t)
                    # 剪掉"演员（组） 饰/飾演 角色名（英文名）[，|。]"选角前缀，只留角色侧陈述
                    body_t = re.sub(
                        r"^. {0,60}? (?:飾演|饰演|饰|詮釋的角色為|诠释的角色为) [^，,。]{0,40}? (?:[，,。]|$) ",
                        "", body_t, flags=re.X)
                    body_t = body_t.strip("，,。；; ")
                    if not body_t:
                        continue
                    lines.append("- " + anchor + ": " + body_t)   # 不打印来源；label 仅用于内部分组
    if not lines:
        return ""
    return (
        "\n\n## 名单角色·外部资料对照卡\n"
        "以下卡片由程序用名单外文名在外部资料原文中逐行抽取，每行都是某角色的直接陈述。"
        "填写该角色行时必须核对对应卡片：卡片中的事实逐字保留、全部落入对应字段（逐字只针对事实本身，提及人名时改用本表既定中文规范译名，不照抄资料里的异体译名）"
        "（人物属性归入职业/关系/性格，**“做了什么/经历了什么/卷入了哪件事”一律归入「参与事件/经历」**），不得弱化、不得遗漏；"
        "卡片没有列出的角色，按外部资料规则自行处理，不在此额外设限。\n\n" + "\n".join(lines)
    )

def build_event_cards(roles, sources):
    """从各站「角色介绍」结构化块（### 角色名 / - 简介：…）抽每角色的剧情正文，
    产出「参与事件/经历」专用对照料；与 build_fact_cards 互补（后者只认含饰/配音的行）。"""
    if not roles:
        return ""
    wanted = {}
    for it in roles:
        cn = re.sub(r"\s*[（(].*$", "", (it.get("role") or "").strip()).strip()
        if re.search(r"[\u4e00-\u9fff]", cn) and len(cn) >= 2:
            wanted.setdefault(cn, True)
    if not wanted:
        return ""
    out, seen = [], set()
    for label, text in sources:
        blocks = re.split(r"(?m)^[#*\s]*([\u4e00-\u9fff]{2,12})\s*$", text or "")
        for i in range(1, len(blocks) - 1, 2):
            nm = blocks[i].strip()
            body = blocks[i + 1]
            if nm not in wanted or nm in seen:
                continue
            m = re.search(r"简[介少]?[：:]\s*([\s\S]+?)(?=\n\s*[-*#]|\n\s*$|参[考见]资料|\Z)", body)
            plot = (m.group(1) if m else body)
            plot = re.sub(r"\s+", "", plot).strip("：:；;。 ")
            if len(plot) < 12:
                continue
            seen.add(nm)
            out.append("- %s: %s" % (nm, plot[:360]))
    if not out:
        return ""
    return (
        "\n\n## 名单角色·剧情事件对照料（程序从「角色介绍/剧情」抽取）\n"
        "下面每行是某角色在资料「角色介绍」里被明确记述的经历/剧情，**全部为事实**：\n"
        "填写该角色的「参与事件/经历」列时，必须把对应行里写到本角色的具体事件**逐条收纳**（可分号连写、可压缩冗词，但事实不得丢），\n"
        "不得因「人物弧光」已写就留空、不得只写一句概括、不得填“无”。\n\n" + "\n".join(out)
    )


def _load_skeleton_roles(cast_path: Path | None) -> list[dict] | None:
    if not cast_path:
        return None
    for cand in (cast_path.with_suffix(".json"),):
        if cand.exists():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                return None
            if isinstance(data, list) and data and isinstance(data[0], dict):
                return data
    return None


def _render_skeleton(roles: list[dict]) -> str:
    header = ("| 角色名 | 层级 | 性别 | 年龄 | 职业 | 与其他角色的关系 | 性格 | 人物弧光 | 其他明确信息 |",
              "|---|---|---|---|---|---|---|---|---|")
    rows = []
    for item in roles:
        role = (item.get("role") or "").strip()
        if not role:
            continue
        rows.append("| 【中文译名】" + role + " | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 | 【待填】 |")
    if not rows:
        return ""
    return "\n".join([*header, *rows])

def build_prompt(
    transcript: str,
    wikipedia: str,
    baidu: str,
    cast_reference: str | None,
    movie: str,
    prompt_template: Path,
    web_enabled: bool = False,
    search_mode: str = "auto",
    no_cast: bool = False,
    glossary: str | None = None,
    extras: list[str] | None = None,
    skeleton_roles: list[dict] | None = None,
    extras_pairs: list[tuple[str, str]] | None = None,
    roster_json: list[dict] | None = None,
) -> str:
    template = read_text(prompt_template)
    if cast_reference:
        cast_text = cast_reference
    elif not transcript:
        cast_text = (
            "未提供片尾演职表。请根据维基百科和百度百科生成角色名单；"
            "角色名单可能不完整，不得编造资料中没有明确列出的角色。"
        )
    else:
        cast_text = (
            "未提供单独演职表文件。请根据维基百科和百度百科整理片尾 CAST；"
            "如仍不明确，请在输出前注明角色名单可能不完整。"
        )

    skeleton_section = ""
    if cast_reference and skeleton_roles:
        skeleton_section = (
            "\n\n## 输出骨架（名单即结构，填表不得改动）\n"
            "下表行结构由权威名单程序化生成，是你最终输出的唯一合法形态："
            "行数、顺序、每行括号内英文角色名均固定，不得增行、删行、换序或改写英文名；"
            "你只能把每行方括号【】内的占位替换为内容（无法确认的写\u201c未明确\u201d），"
            "并在英文名前补该角色的中文译名。最终输出 = 把下表逐行填好后原样发出，"
            "此外不输出任何别的内容。\n\n" + _render_skeleton(skeleton_roles)
        )

    replacements = {
        "{{电影名称}}": movie,
        "{{单独演职表}}": cast_text,
        "{{电影字幕}}": transcript,
        "{{维基百科资料}}": wikipedia,
        "{{百度百科资料}}": baidu,
    }
    prompt = template
    for key, value in replacements.items():
        prompt = prompt.replace(key, value)
    # 模板若缺 {{电影字幕}} 占位，字幕不会进入 prompt；这里兜底追加，确保真的进入（幂等：模板已含占位则不重复加）
    if transcript and "{{电影字幕}}" not in template:
        prompt += "\n\n## 电影字幕（OCR，无说话人标注）\n\n" + transcript
    if extras:
        prompt += (
            "\n\n## 外部资料（以下均为原始抓取资料，可能含 URL/评分/页面导航等噪声：请只取其中真正的演职员/角色信息，"
            "自行按人名去重、合并、回填缺失角色、并新增资料明确记载但名单未列的角色；忽略一切无关内容。"
            "名单与事实以片尾演职表(若提供)为权威主干、其余资料为辅；人名译法按统一规则自译，不照抄外部资料译名）\n\n"
            + "\n\n".join(extras)
        )
    if glossary:
        prompt += (
            "\n\n## 译名规范\n"
            "片内译法表（仅列片内实际出现过的译名）：\n"
            + glossary + "\n"
            "角色中文译名按优先级取：上表片内译法 > 百度百科 > 维基百科；"
            "上表未列出的角色再依据资料自行翻译。"
            "全表（含关系、性格、弧光等栏的提及）同一角色必须使用完全相同的写法。"
        )
    if skeleton_section:
        prompt += skeleton_section
        cards = build_fact_cards(
            skeleton_roles or [],
            [("维基百科", wikipedia), ("百度百科", baidu)]
            + [(x.split("·", 1)[-1].split("｜", 1)[0].strip(), y) for x, y in (extras_pairs or [])],
        )
        if cards:
            prompt += cards
    # 剧情事件卡：不依赖 --cast / 骨架——只要有「名单主干 roster.json」就强制生成，
    # 把资料「角色介绍/剧情」里写到各角色的经历原样喂给模型并钉进「参与事件/经历」列（261214 修复剧情漏收）
    _evt_roles = roster_json if roster_json else skeleton_roles
    if _evt_roles:
        evt = build_event_cards(
            _evt_roles,
            [("维基百科", wikipedia), ("百度百科", baidu)]
            + [(x.split("·", 1)[-1].split("｜", 1)[0].strip(), y) for x, y in (extras_pairs or [])],
        )
        if evt:
            prompt += evt
    if no_cast:
        prompt += (
            "\n\n## 本次运行特别限制\n"
            "本次不使用片尾演职员表（CAST），不要把片尾演职表中的替身或制作人员当作角色名单依据。"
            "请根据维基百科和百度百科自行整理角色名单，并注明角色名单可能不完整；"
            "不要为了凑齐片尾名单而添加资料中没有明确证据的角色。"
        )
    if web_enabled:
        prompt += "\n\n" + WEB_TOOL_INSTRUCTIONS
        if search_mode == "required":
            prompt += "\n\n" + REQUIRED_WEB_INSTRUCTIONS
    return prompt


def build_tool_schema() -> list[dict]:
    return [
        {
            "type": "function",
            "name": WEB_TOOL_NAME,
            "description": "搜索公开网页，用于补充本地材料中缺失的角色背景、演员对应或剧本资料。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "精确检索词，优先使用角色名、演员名、剧本或资料关键词。",
                    },
                    "max_results": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 8,
                        "description": "返回结果数量，默认 5。",
                    },
                },
                "required": ["query"],
            },
        }
    ]


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", query.strip().lower())


def format_tavily_results(data: dict, max_results: int) -> str:
    results = data.get("results") or []
    if not results:
        return "未找到可靠结果。"

    sections = []
    for index, result in enumerate(results[:max_results], 1):
        title = result.get("title") or "无标题"
        url = result.get("url") or ""
        content = result.get("content") or result.get("raw_content") or ""
        content = re.sub(r"\s+", " ", content).strip()
        if len(content) > 5000:
            content = content[:5000] + "……"
        sections.append(f"[{index}] {title}\nURL: {url}\n摘要: {content}")
    return "\n\n".join(sections)


def tavily_search(query: str, max_results: int = 5) -> str:
    api_key = os.environ.get(TAVILY_API_KEY_ENV)
    if not api_key:
        return (
            f"未配置环境变量 {TAVILY_API_KEY_ENV}，无法搜索。"
            "请将该网页信息视为未获取，不要继续推测。"
        )

    max_results = max(1, min(int(max_results or 5), 8))
    payload = {
        "query": query,
        "max_results": max_results,
        "search_depth": os.environ.get("TAVILY_SEARCH_DEPTH", "advanced"),
        "include_answer": False,
        "include_raw_content": False,
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    for attempt in range(4):
        try:
            response = requests.post(
                TAVILY_API_BASE,
                headers=headers,
                json=payload,
                timeout=90,
            )
            if response.status_code == 200:
                return format_tavily_results(response.json(), max_results)
            if response.status_code in (401, 403) and "api_key" not in payload:
                payload["api_key"] = api_key
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                wait = min(5 * (2**attempt), 30)
                print(f"Tavily HTTP {response.status_code}，{wait}s 后重试", flush=True)
                time.sleep(wait)
                continue
            return f"Tavily 请求失败：HTTP {response.status_code} {response.text[:1000]}"
        except requests.RequestException as exc:
            wait = min(5 * (2**attempt), 30)
            print(f"Tavily 请求失败，{wait}s 后重试：{exc}", flush=True)
            time.sleep(wait)
    return "Tavily 搜索失败，无法获得网页资料。"


def extract_response_text(data: dict) -> str:
    output_text = data.get("output_text", "")
    if output_text:
        return output_text

    texts = []
    for item in data.get("output", []):
        if item.get("type") not in {"message", "output_text"}:
            continue
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"}:
                texts.append(content.get("text", ""))
    return "".join(texts)


def extract_function_calls(data: dict) -> list[dict]:
    calls = []
    for item in data.get("output", []):
        if item.get("type") != "function_call":
            continue
        raw_arguments = item.get("arguments") or "{}"
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError:
            arguments = {"_raw": raw_arguments}
        calls.append(
            {
                "call_id": item.get("call_id"),
                "name": item.get("name"),
                "arguments": arguments,
            }
        )
    return calls


def _thinking_disabled(model) -> bool:
    """角色表是固定 12 列表格任务：一律【默认关思考】并走 /chat/completions。
    原因①思考会把 max_output_tokens 顶满、正文一个字不吐（261207 空表事故）；
    原因②qwen-plus 等非 flash 模型若被判定为"不关思考"会落到 /responses，
    该接口对整张大表生成极慢、单次非流式阻塞、撞满 600s 读超时且不重试（261214 超时事故）。
    enable_thinking 开关只有 /chat/completions 有，所以关思考必须走 chat 接口。
    需要临时保留思考：显式设 LLM_DISABLE_THINKING=0（会退回 /responses，自担超时风险）。"""
    flag = (os.environ.get("LLM_DISABLE_THINKING") or "").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    return True   # 默认关思考（含 flash 与非 flash）


def _chat_mode(model) -> bool:
    """智谱 GLM 等只提供 Chat Completions(/chat/completions)，不支持 Responses(/responses)。
    自动判定：显式 LLM_API_STYLE 优先，否则 base 含 bigmodel 或模型以 glm 开头走 chat。"""
    style = os.environ.get("LLM_API_STYLE", "").lower()
    if style in ("chat", "completions"):
        return True
    if style in ("responses", "llm"):
        return False
    if _thinking_disabled(model):          # 关思考只有 chat 接口能做到
        return True
    b = API_BASE.lower()
    return ("bigmodel" in b) or str(model or "").lower().startswith("glm")


def _to_chat_payload(payload: dict) -> dict:
    msgs = []
    for it in payload.get("input", []):
        role = it.get("role", "user")
        c = it.get("content")
        if isinstance(c, list):
            txt = "".join(seg.get("text", "") for seg in c if isinstance(seg, dict))
        else:
            txt = str(c or "")
        msgs.append({"role": role, "content": txt})
    cp = {"model": payload.get("model"), "messages": msgs,
          "temperature": payload.get("temperature", 0)}
    if _thinking_disabled(payload.get("model")):
        cp["enable_thinking"] = False      # 百炼思考档：false=不思考，输出预算全给正文
    if payload.get("max_output_tokens"):
        cp["max_tokens"] = payload["max_output_tokens"]
    return cp


def _chat_to_responses(data: dict) -> dict:
    """把 Chat Completions 响应规范化成 Responses 形状，下游 extract_response_text/extract_function_calls 无需改。"""
    try:
        ch0 = data["choices"][0]
        txt = (ch0.get("message").get("content") or "").strip()
        finish = ch0.get("finish_reason")
    except Exception:
        txt, finish = "", None
    usage = dict(data.get("usage") or {})
    if finish == "length":
        usage.setdefault("output_tokens_details",
                         (data.get("usage") or {}).get("completion_tokens_details") or {})
    out = {"status": "incomplete" if finish == "length" else "completed",
           "output_text": txt, "output": [], "usage": usage}
    if finish == "length":
        out["incomplete_details"] = {"reason": "max_output_tokens"}
    return out


def post_llm(payload: dict) -> dict:
    api_key = os.environ.get("LLM_API_KEY", "")
    if not api_key:                                   # 命令行直跑：从统一密钥处取
        try:
            import sys as _s
            _s.path.insert(0, str(next(_a for _a in [Path(__file__).resolve(), *Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())))
            import keysrc
            api_key = keysrc.key("LLM_API_KEY", "DASHSCOPE_API_KEY", "QWEN_API_KEY")
        except Exception:
            api_key = ""
    if not api_key:
        raise RuntimeError("缺少大模型密钥：请设 LLM_API_KEY / DASHSCOPE_API_KEY，或写 config.toml 的 [providers.dashscope]")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    # 各家模型 max_tokens 上限不同(qwen-plus≤32768)；统一夹到 32000 防 HTTP400
    if isinstance(payload, dict) and payload.get("max_output_tokens"):
        payload = dict(payload); payload["max_output_tokens"] = min(int(payload["max_output_tokens"]), 32000)
    chat = _chat_mode(payload.get("model"))
    url = f"{API_BASE}/chat/completions" if chat else f"{API_BASE}/responses"
    body = _to_chat_payload(payload) if chat else payload
    # 不自动重试：单次请求（读超时放宽到 600s，避免"慢但能完成"被误杀）；
    # 失败即抛错，由用户在页面重新点"生成角色表"来重试。
    t0 = time.time()
    try:
        response = requests.post(url, headers=headers, json=body, timeout=(15, 600))
    except requests.RequestException as exc:
        raise RuntimeError(f"模型请求失败（未自动重试，请在页面重新点击生成）：{exc}")
    print(f"[llm] HTTP{response.status_code} {time.time() - t0:.0f}s", flush=True)
    if response.status_code != 200:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:1500]}")
    data = response.json()
    return _chat_to_responses(data) if chat else data


def call_llm(
    prompt: str,
    model: str,
    max_output_tokens: int,
    web_enabled: bool = False,
    max_searches: int = 8,
    min_searches: int = 0,
) -> tuple[str, dict]:
    if min_searches < 0:
        raise ValueError("min_searches 不能小于 0")
    if web_enabled and max_searches < min_searches:
        raise ValueError("max_searches 不能小于 min_searches")

    input_messages = [
        {
            "role": "user",
            "content": [{"type": "input_text", "text": prompt}],
        }
    ]
    tools = build_tool_schema() if web_enabled else []
    seen_queries: set[str] = set()
    steps: list[dict] = []
    search_count = 0
    max_steps = max_searches + max(min_searches, 1) + 1

    for step_number in range(max_steps):
        payload = {
            "model": model,
            "input": input_messages,
            "max_output_tokens": max_output_tokens,
            "temperature": 0,
        }
        if tools:
            payload["tools"] = tools

        data = post_llm(payload)
        function_calls = extract_function_calls(data)
        steps.append(
            {
                "step": step_number + 1,
                "status": data.get("status"),
                "search_count": search_count,
                "function_calls": [
                    {
                        "name": call.get("name"),
                        "arguments": call.get("arguments"),
                    }
                    for call in function_calls
                ],
            }
        )

        if not function_calls:
            output_text = extract_response_text(data)
            if web_enabled and search_count < min_searches:
                if output_text:
                    input_messages.append(
                        {
                            "role": "assistant",
                            "content": [
                                {"type": "output_text", "text": output_text}
                            ],
                        }
                    )
                input_messages.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "你尚未完成最低搜索次数。请针对本地材料没有直接证据的"
                                    "高风险事实至少调用一次 tavily_search，然后继续输出最终角色表。"
                                    "搜索不到可靠资料时写“资料中未明确”。"
                                ),
                            }
                        ],
                    }
                )
                continue
            data["_agent_steps"] = steps
            data["_search_count"] = search_count
            return output_text, data

        if not web_enabled:
            raise RuntimeError("模型返回了工具调用，但当前未启用联网检索。")

        for call in function_calls:
            call_id = call.get("call_id")
            name = call.get("name")
            arguments = call.get("arguments") or {}
            input_messages.append(
                {
                    "type": "function_call",
                    "call_id": call_id,
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                }
            )

            if name == WEB_TOOL_NAME:
                query = str(arguments.get("query", "")).strip()
                max_results = int(arguments.get("max_results") or 5)
                if not query:
                    result = "搜索词为空，无法检索。"
                elif normalize_query(query) in seen_queries:
                    result = "该检索词已经查询过，请直接使用之前的搜索结果，不要重复搜索。"
                else:
                    seen_queries.add(normalize_query(query))
                    search_count += 1
                    print(f"Tavily 搜索：{query}", flush=True)
                    result = tavily_search(query, max_results)
            else:
                result = f"未知工具：{name}"

            input_messages.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": result,
                }
            )

        if search_count >= max_searches:
            break

    raise RuntimeError(
        f"已达到最大搜索次数 {max_searches}，模型仍未输出最终结果。"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="调用大模型，根据片尾名单、维基百科和百度百科生成角色表。"
    )
    parser.add_argument("--transcript", type=Path, default=DEFAULT_TRANSCRIPT)
    parser.add_argument(
        "--no-transcript",
        action="store_true",
        help="不使用台词转录文件，仅使用维基百科、百度百科和可选演职表生成角色表。",
    )
    parser.add_argument("--wikipedia", type=Path, default=DEFAULT_WIKIPEDIA)
    parser.add_argument("--baidu", type=Path, default=DEFAULT_BAIDU)
    parser.add_argument(
        "--cast",
        type=Path,
        default=None,
        help="可选的单独演职表文件；没有时让模型从维基百科和百度百科整理片尾 CAST。",
    )
    parser.add_argument(
        "--prompt-template",
        type=Path,
        default=DEFAULT_PROMPT_TEMPLATE,
        help=f"提示词模板，默认 {DEFAULT_PROMPT_TEMPLATE}",
    )
    parser.add_argument("--no-cast", action="store_true", help="不使用片尾演职员表，仅根据百科资料整理角色表。")
    parser.add_argument("--roster-json", type=Path, default=None, help="程序生成的名单主干 json（[{role,actor}]）；有则据此生成「参与事件/经历」剧情对照料，不依赖 --cast。")
    parser.add_argument("--movie", default=DEFAULT_MOVIE)
    parser.add_argument("--extra", type=Path, action="append", default=[],
                        help="附加资料（可多次：TMDB/tavily 等），以补充参考注入")
    parser.add_argument("--glossary", type=Path, default=None,
                        help="片内译名表 json（extract_cast_from_srt.py --glossary-out 产物）")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--raw-output", type=Path, default=DEFAULT_RAW_OUTPUT)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-output-tokens", type=int, default=32000)
    parser.add_argument(
        "--enable-web",
        action="store_true",
        help="允许模型在信息不足时调用 Tavily 搜索。",
    )
    parser.add_argument(
        "--disable-web",
        action="store_true",
        help="禁止联网搜索；即使配置了 TAVILY_API_KEY 也不调用。",
    )
    parser.add_argument(
        "--search-mode",
        choices=["auto", "required", "off"],
        default="auto",
        help="搜索模式：auto 由模型判断，required 强制至少搜索，off 禁止搜索。",
    )
    parser.add_argument(
        "--max-searches",
        type=int,
        default=8,
        help="一次生成过程中最多允许的 Tavily 搜索次数。",
    )
    parser.add_argument(
        "--min-searches",
        type=int,
        default=0,
        help="最终输出前至少执行的 Tavily 搜索次数；仅在启用联网时有效。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只生成运行时提示词并保存，不调用大模型。",
    )
    parser.add_argument(
        "--prompt-output",
        type=Path,
        default=None,
        help="dry-run 时保存运行时提示词的路径；不指定则不保存。",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    transcript = "" if args.no_transcript else read_text(args.transcript)
    wikipedia = read_text_opt(args.wikipedia)
    baidu = read_text_opt(args.baidu)
    cast_reference = read_text(args.cast) if args.cast else None
    roster_json = None
    if getattr(args, "roster_json", None) and Path(args.roster_json).exists():
        try:
            roster_json = json.loads(Path(args.roster_json).read_text(encoding="utf-8"))
            if not isinstance(roster_json, list):
                roster_json = None
        except Exception:
            roster_json = None
    glossary_text = None
    if args.glossary:
        gl = json.loads(read_text(args.glossary))
        glossary_text = "\n".join(f"- {en} → {zh if zh else '（片内字幕未提及）'}" for en, zh in gl.items())

    if args.search_mode == "off" or args.disable_web:
        web_enabled = False
    elif args.search_mode == "required":
        if not os.environ.get(TAVILY_API_KEY_ENV):
            raise RuntimeError(
                f"--search-mode required 需要环境变量 {TAVILY_API_KEY_ENV}"
            )
        web_enabled = True
    else:
        web_enabled = args.enable_web or bool(os.environ.get(TAVILY_API_KEY_ENV))
        if args.enable_web and not os.environ.get(TAVILY_API_KEY_ENV):
            raise RuntimeError(f"--enable-web 需要环境变量 {TAVILY_API_KEY_ENV}")

    effective_min_searches = args.min_searches
    if args.search_mode == "required" and effective_min_searches < 1:
        effective_min_searches = 1

    prompt = build_prompt(
        transcript=transcript,
        wikipedia=wikipedia,
        baidu=baidu,
        cast_reference=cast_reference,
        glossary=glossary_text,
        extras=[label_extra(read_text(x), x) for x in args.extra] if args.extra else None,
        skeleton_roles=_load_skeleton_roles(args.cast),
        extras_pairs=[(str(x), read_text(x)) for x in args.extra] if args.extra else None,
        roster_json=roster_json,
        movie=args.movie,
        prompt_template=args.prompt_template,
        web_enabled=web_enabled,
        search_mode=args.search_mode,
        no_cast=args.no_cast,
    )
    print(
        f"输入字符数：台词本 {len(transcript)}；维基百科 {len(wikipedia)}；"
        f"百度百科 {len(baidu)}；运行时提示词 {len(prompt)}；"
        f"联网检索 {'启用' if web_enabled else '禁用'}；"
        f"搜索模式 {args.search_mode}；最低搜索 {effective_min_searches}",
        flush=True,
    )

    if args.dry_run:
        if args.prompt_output:
            args.prompt_output.parent.mkdir(parents=True, exist_ok=True)
            args.prompt_output.write_text(prompt, encoding="utf-8")
            print(f"已保存运行时提示词：{args.prompt_output}", flush=True)
        else:
            print("dry-run 完成；未指定 --prompt-output，因此不保存运行时提示词。", flush=True)
        return 0

    output_text, raw_response = call_llm(
        prompt,
        args.model,
        args.max_output_tokens,
        web_enabled=web_enabled,
        max_searches=max(0, args.max_searches),
        min_searches=max(0, effective_min_searches),
    )
    output_text = strip_code_fence(output_text)

    # 正文必须有表格；否则宁可乐倒报错，也不写空表让页面显示"完成"（261207 空表事故）
    if sum(1 for ln in output_text.splitlines() if ln.strip().startswith("|")) < 2:
        usage = (raw_response or {}).get("usage") or {}
        ud = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
        reason = ((raw_response or {}).get("incomplete_details") or {}).get("reason")
        bits = []
        if reason:
            bits.append(f"未完成原因 {reason}")
        if ud.get("reasoning_tokens"):
            bits.append(f"思考烧掉 {ud['reasoning_tokens']} tokens、正文 {ud.get('text_tokens', 0)} tokens")
        raise RuntimeError(
            "模型未返回角色表正文" + ("（" + "，".join(bits) + "）" if bits else "")
            + "；已中止，不写空表。请重试，或在配置里改用 qwen-plus（非思考模型）"
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(output_text + "\n", encoding="utf-8")

    args.raw_output.parent.mkdir(parents=True, exist_ok=True)
    args.raw_output.write_text(
        json.dumps(raw_response, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"已保存角色表：{args.output}", flush=True)
    print(f"已保存原始响应：{args.raw_output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
