#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""维基百科正文抓取（墙内直连可用，不需要 VPN、不需要 Tavily）。

关键：被封的只有 `*.wikipedia.org`（DNS 污染），**`api.wikimedia.org` 是通的**：
  ① 定位标题  GET https://api.wikimedia.org/core/v1/wikipedia/{lang}/search/page?q=<片名>&limit=5
  ② 取正文    GET https://api.wikimedia.org/core/v1/wikipedia/{lang}/page/{标题}      → JSON.source (wikitext)
  ③ 程序清洗  去模板/引用/链接语法/表格/图片 → markdown 正文
降级链：api.wikimedia.org(zh) → (en) → zh.wikipedia.org 直连 api.php → Tavily extract → 本地快照。
"""
from __future__ import annotations
import argparse, json, os, re, sys, time, urllib.parse, urllib.request
from wikitext_blocks import drop_bracket_blocks

GATEWAY = "https://api.wikimedia.org/core/v1/wikipedia/{lang}/{path}"
LEGACY_API = "https://{lang}.wikipedia.org/w/api.php"
TAVILY_EXTRACT = "https://api.tavily.com/extract"
UA = "codex-role-table/1.0 (film research pipeline)"


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def search_title(lang, query, limit=5):
    u = GATEWAY.format(lang=lang, path="search/page") + "?" + urllib.parse.urlencode({"q": query, "limit": limit})
    pages = http_json(u).get("pages") or []
    return [(p.get("key") or p.get("title"), p.get("title"), p.get("excerpt", "")) for p in pages]


def fetch_source(lang, title):
    key = urllib.parse.quote(title.replace(" ", "_"), safe="()_,-.")
    u = GATEWAY.format(lang=lang, path=f"page/{key}")
    return (http_json(u).get("source") or "").strip()


def clean_wikitext(w):
    """wikitext → 可读 markdown 正文（模板/引用/链接语法/表格全部剥掉）。"""
    w = re.sub(r"<!--.*?-->", " ", w, flags=re.S)
    w = re.sub(r"<ref[^>/]*/>", " ", w)
    w = re.sub(r"<ref[^>]*>.*?</ref>", " ", w, flags=re.S)
    w = re.sub(r"<(includeonly|onlyinclude|noinclude)[^>]*>.*?</\1>", " ", w, flags=re.S)
    w = re.sub(r"<[^>]{1,120}>", " ", w)
    def drop_template(m):
        """模板不能整块删：{{Lang|en|Malcolm Crowe}} 里的 Malcolm Crowe 是正文要的内容。
        规则：短模板（≤3 参数、末位参数不含 =）保留末位参数，其余整块删（NoteTA/Navbox 等）。"""
        body = m.group(1)
        parts = [x.strip() for x in body.split("|")]
        if len(parts) >= 2 and len(parts) <= 3 and "=" not in parts[-1] and 0 < len(parts[-1]) <= 60:
            return " " + parts[-1] + " "
        return " "
    def drop_template(m):
        body = m.group(1)
        parts = [x.strip() for x in body.split("|")]
        if 2 <= len(parts) <= 3 and "=" not in parts[-1] and 0 < len(parts[-1]) <= 60:
            return " " + parts[-1] + " "          # {{Lang|en|Malcolm Crowe}} → Malcolm Crowe
        return " "                                # NoteTA / Navbox 等整块丢
    for _ in range(8):
        nw = re.sub(r"\{\{([^{}]*)\}\}", drop_template, w)
        if nw == w:
            break
        w = nw
    w = re.sub(r"\{\{[^{}]*\}\}", " ", w)
    # 图片/分类块常跨行（[[File:x|thumb|alt=..|说明]]），先整体删，否则留下孤立 "]]"
    w = drop_bracket_blocks(w)
    w = re.sub(r"\[\[[^\]|]*\|([^\]]*)\]\]", r"\1", w)      # [[a|b]] → b
    w = re.sub(r"\[\[([^\]]*)\]\]", r"\1", w)              # [[a]] → a
    w = re.sub(r"\[(?:https?|www)[^\] ]* ([^\]]*)\]", r"\1", w)   # [url 标签] → 标签
    w = re.sub(r"\[(?:https?|www)[^\]]*\]", " ", w)              # [url] → 删
    w = re.sub(r"^[|#!{-]{2,}.*$", " ", w, flags=re.M)      # 表格行/解析器指令
    w = re.sub(r"''+", "", w)
    w = re.sub(r"\[\[|\]\]", "", w)                      # 残留的链接括号一律清掉
    w = re.sub(r"^={2,6}\s*(.+?)\s*={2,6}$", r"## \1", w, flags=re.M)   # == 标题 == → ##
    cut = len(w)
    for head in ("## 參考資料", "## 参考资料", "## 外部連結", "## 外部链接", "## 參考書目", "## 参考书目",
                 "## 額外資料", "## 另见", "## 參見"):
        i = w.find(head)
        if 0 <= i < cut:
            cut = i
    w = w[:cut]
    w = re.sub(r"[ \t]{2,}", " ", w)
    w = re.sub(r"\n{3,}", "\n\n", w)
    return w.strip()


def legacy_api(lang, title, timeout=8):
    u = LEGACY_API.format(lang=lang) + "?" + urllib.parse.urlencode({
        "action": "query", "format": "json", "formatversion": "2", "prop": "extracts",
        "explaintext": "1", "redirects": "1", "exlimit": "1", "titles": title})
    req = urllib.request.Request(u, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", "ignore"))
    pages = d.get("query", {}).get("pages") or []
    return (pages[0].get("extract") or "").strip() if pages else ""


def via_tavily(lang, title):
    key = os.environ.get("TAVILY_API_KEY", "")
    if not key:
        return ""
    url = f"https://{lang}.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
    req = urllib.request.Request(TAVILY_EXTRACT,
                                 data=json.dumps({"urls": [url]}).encode(),
                                 headers={"Authorization": "Bearer " + key,
                                        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        d = json.loads(r.read().decode("utf-8", "ignore"))
    for it in d.get("results", []):
        if len(it.get("raw_content") or "") > 500:
            return it["raw_content"]
    return ""




def _strip_wiki(x):
    x = x or ""
    x = re.sub(r"\[\[[^\]|]*\|([^\]]+)\]\]", r"\1", x)
    x = re.sub(r"\[\[([^\]]+)\]\]", r"\1", x)
    x = re.sub(r"<ref[^>]*>.*?</ref>", "", x, flags=re.S)
    x = re.sub(r"<ref[^/>]*/>", "", x)
    x = re.sub(r"\{\{[^{}]*\}\}", "", x)
    x = re.sub(r"<[^>]+>", "", x)
    x = x.replace(", ).replace(, ).replace(", "")
    return x.strip(" |!-=\n")

def extract_cast_tables(raw):
    """解析维基表格 → [{actor, role}]（表头需同时含 角色 与 演员/配音/饰演 列）。"""
    out = []
    if not raw:
        return out
    for tbl in re.findall(r"\{\|.*?\|\}", raw, flags=re.S):
        lines = [l.rstrip() for l in tbl.splitlines()]
        header_cols, hi = [], -1
        for i, l in enumerate(lines):
            if "!" in l and any(k in l for k in ("角色","演员","配音","饰演","Role","Actor","Cast","Character","Starring")):
                header_cols = [_strip_wiki(c) for c in re.split(r"!!|!\s*", l) if _strip_wiki(c)]
                hi = i; break
        if hi < 0:
            continue
        def col(*keys):
            for idx, h in enumerate(header_cols):
                if any(k in h for k in keys):
                    return idx
            return -1
        ri, ai = col("角色","Role","Character"), col("演员","配音","饰演","Actor","Cast","Starring")
        if ai < 0 or ri < 0:
            continue
        for l in lines[hi + 1:]:
            ls = l.strip()
            if not ls.startswith("|") or ls.startswith("|+"):
                continue
            cells = [_strip_wiki(c) for c in re.split(r"\n\s*\||\|\|", ls.lstrip("|"))]
            cells = [c for c in cells if c != ""]
            if len(cells) <= max(ri, ai):
                continue
            role, actor = cells[ri], cells[ai]
            if role and actor and role not in ("-", "—"):
                out.append({"actor": actor, "role": role})
    # 去重
    seen, uniq = set(), []
    for e in out:
        k = (e["actor"], e["role"])
        if k not in seen:
            seen.add(k); uniq.append(e)
    return uniq

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True, help="检索用片名（先定位维基标题）")
    ap.add_argument("--title", default=None, help="已知维基标题，跳过检索")
    ap.add_argument("--en-title", default=None, help="英文维基标题（中文取不到时兜底）")
    ap.add_argument("--langs", default="zh,en")
    ap.add_argument("--output", required=True)
    ap.add_argument("--max-chars", type=int, default=30000)
    ap.add_argument("--snapshot", default=None, help="全部通路失败时的兜底文件")
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--year", default=None)
    ap.add_argument("--director", default=None, help="已知导演，用于身份校验")
    ap.add_argument("--verify", action="store_true", help="导演/年份至少一项出现于正文，否则退出码4不落盘")
    a = ap.parse_args()

    errors, text, how, shown, raw_src = [], "", "", "", ""
    for lang in [x.strip() for x in a.langs.split(",") if x.strip()]:
        title = a.title if lang == "zh" else (a.en_title or a.title)
        try:
            if not title:
                hits = search_title(lang, a.query)
                if not hits:
                    errors.append(f"gateway:{lang} 检索无结果")
                    continue
                title, shown = hits[0][0], hits[0][1]
                print(f"[wiki] {lang} 检索命中：{shown}（候选 {[h[1] for h in hits[:3]]}）")
            raw = fetch_source(lang, title)
            if raw:
                raw_src = raw
                text, how = clean_wikitext(raw), f"api.wikimedia.org/{lang}"
                break
            errors.append(f"gateway:{lang} 空正文")
        except Exception as exc:
            errors.append(f"gateway:{lang} {type(exc).__name__} {str(exc)[:60]}")

    if not text:                                          # 兜底：老直连 → Tavily extract
        for lang in [x.strip() for x in a.langs.split(",")]:
            t = a.title or a.query
            for fn, name in ((lambda: legacy_api(lang, t), "legacy"), (lambda: via_tavily(lang, t), "tavily")):
                try:
                    text = fn()
                    if text:
                        how = "直连 api.php" if name == "legacy" else "Tavily extract"
                        break
                except Exception as exc:
                    errors.append(f"{name} {type(exc).__name__} {str(exc)[:50]}")
            if text:
                break
    if not text and a.snapshot and os.path.exists(a.snapshot):
        text, how = open(a.snapshot, encoding="utf-8").read(), f"本地快照 {a.snapshot}"

    if not text:
        for e in errors:
            print("  维基失败 -", e, file=sys.stderr)
        return 4

    text = text[: a.max_chars]
    head = [f"# 维基百科：{shown or a.title or a.query}", "",
            f"- 通路：{how}（api.wikimedia.org 在墙内可直连，被封的只有 *.wikipedia.org）", ""]
    if getattr(a, "verify", False):
        _toks=[x for x in (getattr(a,"director",None), getattr(a,"year",None)) if x and x.strip()]
        if _toks and not any(tk.strip() in text for tk in _toks):
            print("[wiki] 身份校验失败：导演/年份均未现于正文 → 不落盘", file=sys.stderr)
            return 4
    open(a.output, "w", encoding="utf-8").write("\n".join(head) + "\n" + text + "\n")
    if getattr(a, "json_out", None):
        cast = extract_cast_tables(raw_src or text)
        try:
            _d = os.path.dirname(a.json_out)
            if _d: os.makedirs(_d, exist_ok=True)
            json.dump({"title": shown or a.title or a.query, "path": how, "cast": cast},
                      open(a.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            print(f"[wiki] 表格解析 cast {len(cast)} 条 → {a.json_out}")
        except Exception as e:
            print(f"[wiki] json-out 失败: {e}", file=sys.stderr)
    print(f"[wiki] 正文 {len(text)} 字符 → {a.output}（通路 {how}）"
          + (f"；降级记录 {len(errors)} 条" if errors else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
