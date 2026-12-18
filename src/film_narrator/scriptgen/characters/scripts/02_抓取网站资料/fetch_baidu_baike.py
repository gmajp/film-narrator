import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup


sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")


BAIDU_API = "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi"
DEFAULT_TITLE = ""
DEFAULT_OUTPUT = Path("../../../output/04_角色表/资料/网站资料/baidu_v11.md")
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 10; Mi 10) "
    "AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"
)
NOISE_LINES = {
    "讨论",
    "查看更多",
    "以上内容来自",
    "纠错",
    "展开",
    "目录",
    "分享",
    "编辑",
    "词条讨论",
    "意见反馈",
    "词条内容有误，前往反馈",
}


def fetch_card(title: str, timeout: int = 30) -> dict:
    appid = os.environ.get("BAIDU_BAIKE_APPID", "379020")
    params = {
        "scope": "103",
        "format": "json",
        "appid": appid,
        "bk_key": title,
    }
    response = requests.get(
        BAIDU_API,
        params=params,
        timeout=timeout,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    response.raise_for_status()
    return response.json()


def resolve_wap_url(card: dict, title: str) -> str:
    url = card.get("wapUrl") or card.get("url") or ""
    if not url:
        raise RuntimeError(f"百度百科没有返回词条地址：{title}")
    return url.replace("http://", "https://")


def fetch_soup(url: str, timeout: int = 30) -> BeautifulSoup:
    response = requests.get(
        url,
        timeout=timeout,
        headers={
            "User-Agent": MOBILE_USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def collect_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(collect_text(item) for item in value)
    if isinstance(value, dict):
        if "text" in value:
            return collect_text(value["text"])
        if "content" in value:
            return collect_text(value["content"])
    return ""


def find_role_module(value):
    if isinstance(value, dict):
        if value.get("type") == "role":
            return value
        for child in value.values():
            found = find_role_module(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_role_module(child)
            if found:
                return found
    return None


def parse_role_module(soup: BeautifulSoup) -> list[dict]:
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return []
    try:
        page_data = json.loads(script.string)["props"]["pageProps"]["pageData"]
    except (KeyError, TypeError, json.JSONDecodeError):
        return []
    module = find_role_module(page_data)
    if not module:
        return []
    roles = []
    for item in module.get("content", []):
        role_name = collect_text(item.get("roleName"))
        actor = collect_text(item.get("roleActor"))
        voice = collect_text(item.get("roleVoice"))
        description = collect_text(item.get("roleDesc"))
        if role_name or actor or description:
            roles.append(
                {
                    "name": role_name,
                    "actor": actor,
                    "voice": voice,
                    "description": description,
                }
            )
    return roles


def clean_lines(text: str) -> list[str]:
    text = text.replace("<br>", "\n").replace("<br/>", "\n")
    lines = []
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line or line in NOISE_LINES:
            continue
        lines.append(line)
    return lines


def extract_article_text(soup: BeautifulSoup) -> tuple[str, list[str]]:
    main = soup.find("div", id="before-0")
    if main is None:
        main = soup.find("div", class_=re.compile(r"index_pageContent"))
    if main is None:
        main = soup.body or soup

    headers = {}
    for node in main.select("[data-tag='header']"):
        level = int(node.get("data-level", "1"))
        title = node.get_text(" ", strip=True)
        if title:
            headers[title] = "#" * min(level + 1, 4)

    lines = clean_lines(main.get_text("\n", strip=True))
    markdown_lines = []
    for line in lines:
        if line in headers:
            markdown_lines.append(f"{headers[line]} {line}")
        else:
            markdown_lines.append(line)
    return "\n".join(markdown_lines), lines


def build_role_section(roles: list[dict]) -> str:
    if not roles:
        return ""
    lines = ["## 角色介绍（完整数据）", ""]
    for role in roles:
        if role["name"]:
            lines.append(f"### {role['name']}")
        if role["actor"]:
            lines.append(f"- 演员：{role['actor']}")
        if role["voice"]:
            lines.append(f"- 配音：{role['voice']}")
        if role["description"]:
            lines.append(f"- 简介：{role['description']}")
        lines.append("")
    return "\n".join(lines).strip()


def replace_role_section(markdown: str, role_section: str) -> str:
    if not role_section:
        return markdown
    lines = markdown.splitlines()
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        if line.strip() == "## 角色介绍":
            start = index
            continue
        if start is not None and line.startswith("## "):
            end = index
            break
    if start is None:
        return markdown + "\n\n" + role_section + "\n"
    return "\n".join(lines[:start] + role_section.splitlines() + lines[end:])


def remove_section(markdown: str, title: str) -> str:
    lines = markdown.splitlines()
    heading = f"## {title}"
    start = None
    end = len(lines)
    for index, line in enumerate(lines):
        if line.strip() == heading:
            start = index
            continue
        if start is not None and line.startswith("## "):
            end = index
            break
    if start is None:
        return markdown
    return "\n".join(lines[:start] + lines[end:])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="按片名获取百度百科完整词条正文并保存为 Markdown。"
    )
    parser.add_argument("--title", default=DEFAULT_TITLE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--year", default=None)
    parser.add_argument("--director", default=None, help="已知导演，用于身份校验")
    parser.add_argument("--verify", action="store_true", help="导演/年份至少一项出现于词条，否则退出码4不落盘")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    card = fetch_card(args.title)
    wap_url = resolve_wap_url(card, args.title)
    soup = fetch_soup(wap_url)
    markdown, lines = extract_article_text(soup)
    roles = parse_role_module(soup)
    markdown = replace_role_section(markdown, build_role_section(roles))
    markdown = remove_section(markdown, "词条图册")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    title = card.get("title", args.title)
    abstract = card.get("abstract", "")
    url = card.get("url", wap_url)
    content = f"""# 百度百科：{title}

- 词条标题：{title}
- 来源 URL：{url}
- 移动版 URL：{wap_url}
- 获取时间：{datetime.now(timezone.utc).isoformat()}
- 来源 API：{BAIDU_API}
- 词条简介：{abstract}

---

{markdown}
"""
    if args.verify:
        _toks=[x for x in (args.director, args.year) if x and x.strip()]
        if _toks and not any(t.strip() in content for t in _toks):
            print("百度百科身份校验失败：导演/年份均未现于词条 → 不落盘", file=sys.stderr)
            return 4
    args.output.write_text(content, encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({
            "title": title, "abstract": abstract, "url": url,
            "cast": [{"role": r["name"], "actor": r["actor"], "voice": r["voice"], "desc": r["description"]} for r in roles],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"已保存：{args.output} / 标题：{title} / "
        f"角色介绍：{len(roles)} 条 / 正文行数：{len(lines)}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


