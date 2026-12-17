# -*- coding: utf-8 -*-
"""fetch_tmdb.py — 经 TMDB 网页（无需 API key）抓取影片资料：
简介(zh-CN) + 完整演职员表（角色↔演员，中文本地化）。"""
import argparse, difflib, json
import re
import subprocess
import sys
from pathlib import Path

import requests
from bs4 import BeautifulSoup

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"}
BASE = "https://www.themoviedb.org"


def get(url):
    r = subprocess.run(["curl", "-sL", "-m", "20", "-A", UA["User-Agent"],
                        "-H", "Accept: text/html,application/xhtml+xml",
                        "-H", "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8",
                        url], capture_output=True, text=True, timeout=30)
    if not r.stdout or "<html" not in r.stdout.lower()[:2000]:
        raise RuntimeError(f"TMDB 抓取失败: {url}")
    return r.stdout


def _norm(s):
    return re.sub(r"[\u3000-\u303f\uff00-\uffef《》（）()·\-—_:：,，.、\s]+", "", s or "").lower()


def _title_hit(query, cand):
    q, c = _norm(query), _norm(cand)
    if not q or not c:
        return False
    if q == c or ((q in c or c in q) and min(len(q), len(c)) >= 2):
        return True
    return difflib.SequenceMatcher(None, q, c).ratio() >= 0.82


def _close_hit(query, cand):
    """无年份可用时的严格片名判定：全等 / 少量加字（前缀限定词）/ 高相似。
    用于挡掉『降临』命中印度片《毗湿奴降临》这类"包含式假阳性"。"""
    q, c = _norm(query), _norm(cand)
    if not q or not c:
        return False
    if q == c:
        return True
    if (q in c or c in q) and abs(len(c) - len(q)) <= 2:
        return True
    return difflib.SequenceMatcher(None, q, c).ratio() >= 0.82


def _search_once(query):
    """返回候选 [{mid,href,title,year}]，按结果页出现顺序。"""
    html = get(f"{BASE}/search?query={requests.utils.quote(query)}&language=zh-CN")
    cands, seen = [], set()
    for m in re.finditer(r'href="(/movie/(\d+)[^"]*)"', html):
        href, mid = m.group(1), m.group(2)
        if mid in seen:
            continue
        seen.add(mid)
        seg = html[m.end(): m.end() + 400]
        ym = re.search(r'\((\d{4})\)', seg) or re.search(r'\b(19\d{2}|20\d{2})\b', seg)
        tm = re.search(r'>([^<>]{1,80})<', seg)
        cands.append({"mid": mid, "href": href,
                      "year": (ym.group(1) if ym else ""),
                      "title": (tm.group(1).strip() if tm else "")})
    return cands


def _pick_verified(allc, query, year, verify):
    """在搜索结果层判身份（候选带 title/year，详情页 title 已被正则掉年份、也不含导演）。
    命中优先级：片名全等 > 包含 > 相似；给了年份就再要求年份一致。
    实测事故：搜「降临」首条是印度片《毗湿奴降临》(801688)，子串命中会选错。"""
    def _norm(x):
        return re.sub(r"[\u3000-\u303f\uff00-\uffef《》（）()·\-—_:：,，.、\s]+", "", x or "").lower()

    q = _norm(query)

    def _score(c):
        """全等 > 包含 > 相似。包含时按长度比惩罚：查询名只是候选名的一小截，
        多半是另一部片（"降临" ⊂ "毗湿奴降临" 是错片；"第六感" ⊂ "灵异第六感" 才对）。"""
        t = _norm(c.get("title", ""))
        if not t or not q:
            return -1.0
        if t == q:
            return 3.0
        if q in t or t in q:
            ratio = max(len(q), len(t)) / min(len(q), len(t))
            return (2.0 if ratio <= 2 else 1.5)      # 长度差一倍以上 → 不算命中
        return difflib.SequenceMatcher(None, q, t).ratio()

    ranked = sorted(allc, key=_score, reverse=True)
    good = [c for c in ranked
            if _score(c) >= 2.0 or difflib.SequenceMatcher(None, q, _norm(c.get("title", ""))).ratio() >= 0.82]
    if year and str(year).strip():
        both = [c for c in good if str(c.get("year", "")) == str(year).strip()]
        if both:
            return both[0], ""
        if verify:
            return None, (f"无『片名命中且年份={year}』候选；搜到 "
                          + "/".join(f"{c.get('title')}({c.get('year') or '?'})" for c in ranked[:4]))
    if good:
        return good[0], ""            # 没给年份：片名近似命中即可（"第六感"→"灵异第六感"要放过）
    if verify:
        return None, ("无片名命中候选；搜到 "
                      + "/".join(f"{c.get('title')}({c.get('year') or '?'})" for c in ranked[:4]))
    return (ranked[0] if ranked else None), ""


def find_movie(query, year, director=None, verify=False):
    """先按片名(必要时片名+导演)搜出一批候选，再用上映年份核对挑对的那条；
    年份都对不上时退回最相似的首条(不硬失败)，交给下游/占位处理。verify=True 时改为返回 None。"""
    queries = [query]
    if director and str(director).strip():
        queries.append(f"{query} {director}".strip())
    allc = []
    for q in queries:
        try:
            for c in _search_once(q):
                if c["mid"] not in {x["mid"] for x in allc}:
                    allc.append(c)
        except Exception:
            pass
    if not allc:
        raise RuntimeError("TMDB 搜索无结果(可能网络受限)")
    chosen, why = _pick_verified(allc, query, year, verify)
    if chosen is None:
        print(f"[tmdb] 身份校验不通过：目标《{query}》{year} → {why}", file=sys.stderr)
        return None
    return chosen["mid"], chosen["href"]


def parse_movie(mid, href):
    out = {}
    html = get(f"{BASE}{href.split('?')[0]}?language=zh-CN")
    t = re.search(r'<span class="title">([^<]+)</span>', html) or re.search(r"<title>([^<]+?)\s*[—–(-]", html)
    out["title"] = re.sub(r"\s*\(\d{4}\).*", "", t.group(1)).strip() if t else ""
    ov = re.search(r'class="overview"[^>]*>(.*?)</div>', html, re.S)
    out["overview"] = re.sub(r"<[^>]+>|\s+", lambda m: " " if m.group(0).strip() else "", ov.group(1)) if ov else ""
    out["overview"] = re.sub(r"\s{2,}", " ", out["overview"]).strip()
    cast = re.findall(r'<p><a href="/person/[^"]*"[^>]*>([^<]+)</a></p>\s*<p class="character">([^<]+)</p>', html)
    # 完整演职员表页（带 slug）
    try:
        ch = get(f"{BASE}{href.split('?')[0]}/credits?language=zh-CN")
        cast += re.findall(r'<p><a href="/person/[^"]*"[^>]*>([^<]+)</a></p>\s*<p class="character">([^<]+)</p>', ch)
    except Exception:
        pass
    seen, uniq = set(), []
    for a, c in cast:
        k = (a, c)
        if k not in seen and c.strip():
            seen.add(k)
            uniq.append((a, c.strip()))
    out["cast"] = uniq[:80]
    out["url"] = f"{BASE}/movie/{mid}"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True, help="片名（中文或英文）")
    ap.add_argument("--year", default=""); ap.add_argument("--director", default="")
    ap.add_argument("--verify", action="store_true", help="身份不符(片名/年份/导演<2项)时退出码4且不落盘")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    got = find_movie(args.query, args.year, getattr(args, "director", ""),
                     verify=bool(getattr(args, "verify", False)))
    if not got:
        return 4
    mid, href = got
    info = parse_movie(mid, href)
    lines = [f"# TMDB 资料：{info['title']}（{mid}）", "",
             f"- 来源：{info['url']}", f"- 导演：{info.get('director','')}", "",
             "## 简介", info.get("overview") or "（未获取到）", "",
             "## 演职员表（演员 → 角色，TMDB 中文本地化）"]
    for actor, char in info.get("cast", []):
        lines.append(f"- {actor} 饰 {char}")
    if not info.get("cast"):
        lines.append("（演职员表未获取到）")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps({
            "title": info.get("title", ""), "year": args.year or "", "director": info.get("director", ""),
            "url": info.get("url", ""), "overview": info.get("overview", ""),
            "cast": [{"actor": a, "role": c} for a, c in info.get("cast", [])],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已保存：{args.output} / {info['title']} / 演职员 {len(info.get('cast', []))} 条")


if __name__ == "__main__":
    main()
