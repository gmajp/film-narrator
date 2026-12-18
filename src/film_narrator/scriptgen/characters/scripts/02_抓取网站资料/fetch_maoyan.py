#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""猫眼电影资料抓取（纯 HTTP，无需签名/cookie）。

通路（2026-10-24 实测）：
  1) 检索  GET https://m.maoyan.com/ajax/search?kw=<片名>&cityId=1&stype=-1
     -> JSON {"movies":{"list":[{id,nm,enm,dir,act,fra,dur,...}]}}
  2) 详情  GET https://m.maoyan.com/asgard/movie/<id>?_v_=yes
     -> SSR HTML，含"演职人员"全量块：人名 + "饰: 角色名 外文角色名" / 导演 / 编剧 ...
注意：www.maoyan.com 走美团 verify（spiderindefence）不要用；m 站这两端点不校验签名。
"""
from __future__ import annotations
import argparse, difflib, json, os, re, sys, time, urllib.parse, urllib.request

UA_IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
SEARCH_API = "https://m.maoyan.com/ajax/search"
DETAIL_URL = "https://m.maoyan.com/asgard/movie/{mid}?_v_=yes"
TIMEOUT = 15
STAFF_ROLES = {"导演", "编剧", "主演", "演员", "制片人", "制片", "原创音乐", "摄影", "剪辑", "艺术指导", "动作指导"}


def http_get(url: str, referer: str | None = None) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": UA_IPHONE,
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": referer or "https://m.maoyan.com/",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read()
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def strip_tags(html: str) -> list[str]:
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", "\n", html)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&quot;", '"'), ("&#39;", "'"), ("&gt;", ">"), ("&lt;", "<")):
        txt = txt.replace(a, b)
    return [ln.strip() for ln in txt.split("\n") if ln.strip()]


def norm(s: str) -> str:
    return re.sub(r"[\s·・．.\-—_:|/()（）【】\[\]《》“”\"'']", "", s or "").lower()


def search_candidates(kw: str) -> list[dict]:
    url = SEARCH_API + "?" + urllib.parse.urlencode({"kw": kw, "cityId": 1, "stype": -1})
    data = json.loads(http_get(url, referer="https://m.maoyan.com/apollo/search"))
    out = []
    for m in (data.get("movies") or {}).get("list") or []:
        if not m.get("id"):
            continue
        out.append({"id": m.get("id"), "name": m.get("nm") or "", "en": m.get("enm") or "",
                    "alias": m.get("movieAlias") or "", "year": (m.get("rt") or m.get("pubDesc") or "")[:4],
                    "region": m.get("fra") or "", "dur": m.get("dur") or "", "director": m.get("dir") or "",
                    "actors": m.get("act") or "", "score": m.get("sc") or "", "type": m.get("movieTypeDesc") or ""})
    return out


def pick(cands: list[dict], query: str, year: str | None, director: str | None = None) -> dict:
    q = norm(query); scored = []
    for c in cands:
        names = [c["name"], c["alias"], c["en"]]
        s = max([difflib.SequenceMatcher(None, q, norm(n)).ratio() for n in names if n] or [0.0])
        if year and str(year) == str(c.get("year", "")):
            s += 0.30
        if director and director in str(c.get("director", "")):
            s += 0.30
        scored.append((s, c))
    scored.sort(key=lambda x: -x[0])
    return scored[0][1]


def _name_hit(query: str, cands_name: str) -> bool:
    q = norm(query); n = norm(cands_name)
    if not q or not n:
        return False
    if q == n:
        return True
    if (q in n or n in q) and min(len(q), len(n)) >= 2:
        return True
    return difflib.SequenceMatcher(None, q, n).ratio() >= 0.82


def identity_ok(query: str, year: str | None, director: str | None, chosen: dict) -> bool:
    """电影身份校验：名称 / 上映年份 / 导演 三项，能提供的里【至少对上 2 项】才判为同一部。
    只给了片名时，片名必须命中（min(2, 可判定项数) 规则）。"""
    signals = 1 + (1 if (year and str(year).strip()) else 0) + (1 if (director and str(director).strip()) else 0)
    matched = 0
    names = [chosen.get("name", ""), chosen.get("alias", ""), chosen.get("en", "")]
    if any(_name_hit(query, nm) for nm in names):
        matched += 1
    if year and str(year).strip() and str(year).strip() == str(chosen.get("year", "")):
        matched += 1
    if director and str(director).strip() and str(director).strip() in str(chosen.get("director", "")):
        matched += 1
    need = min(2, signals)
    return matched >= need


def parse_cast(lines: list[str]) -> list[dict]:
    try:
        i0 = next(k for k, l in enumerate(lines) if "演职人员" in l)
    except StopIteration:
        return []
    stop = ("视频", "剧照", "短评", "长评", "相关推荐", "票房", "获奖", "奖项", "最新动态")
    i1 = next((k for k in range(i0 + 1, len(lines)) if lines[k] in stop), min(i0 + 500, len(lines)))
    seg = [l for l in lines[i0:i1] if l not in ("全部", "展开", "更多")]
    cast, j = [], 0
    while j < len(seg):
        cur = seg[j]; nxt = seg[j + 1] if j + 1 < len(seg) else ""
        if re.match(r"^饰[:：]", nxt):
            cast.append({"person": cur, "kind": "演员", "role": re.sub(r"^饰[:：]\s*", "", nxt)}); j += 2; continue
        if nxt in STAFF_ROLES:
            cast.append({"person": cur, "kind": nxt, "role": ""}); j += 2; continue
        j += 1
    seen, uniq = set(), []
    for c in cast:
        k = (c["person"], c["kind"], c["role"])
        if k not in seen:
            seen.add(k); uniq.append(c)
    return uniq


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True); ap.add_argument("--year", default=None)
    ap.add_argument("--director", default=None); ap.add_argument("--verify", action="store_true", help="身份不符(名称/年份/导演<2项对上)时退出码4且不落盘")
    ap.add_argument("--movie-id", default=None); ap.add_argument("--output", required=True)
    ap.add_argument("--json-out", default=None); ap.add_argument("--top", type=int, default=5)
    a = ap.parse_args()
    t0 = time.time()

    if a.movie_id:
        chosen = {"id": a.movie_id, "name": a.query, "en": "", "alias": "", "year": a.year or "",
                  "region": "", "dur": "", "director": "", "actors": "", "score": ""}
    else:
        # 多关键词检索：裸片名命中不到时(如“一一”只返回新片)，用【片名+导演】兜底；合并候选
        queries = [a.query]
        if a.director and str(a.director).strip():
            queries.append(f"{a.query} {a.director}".strip())
        cands, seen_id = [], set()
        for q in queries:
            try:
                for c in search_candidates(q):
                    if c.get("id") and c["id"] not in seen_id:
                        seen_id.add(c["id"]); cands.append(c)
            except Exception:
                pass
        if not cands:
            print(f"[maoyan] 检索无结果：{queries}", file=sys.stderr); return 2
        # 若开启 --verify：优先选【通过身份校验】的候选(按相似度打分排序)；否则取最高分
        if a.verify:
            verified = [c for c in cands if identity_ok(a.query, a.year, a.director, c)]
            if verified:
                chosen = max(verified, key=lambda c: _name_hit(a.query, c["name"]))
            else:
                chosen = pick(cands, a.query, a.year, a.director)   # 交后面统一校验→不过则丢弃
        else:
            chosen = pick(cands, a.query, a.year, a.director)
        print(f"[maoyan] 命中 id={chosen['id']} 《{chosen['name']}》{chosen['en']} {chosen['year']} (共{len(cands)}候选)", file=sys.stderr)
        for c in cands[:a.top]:
            print(f"    - id={c['id']} {c['name']} / {c['en']} {c['year']}", file=sys.stderr)

    html = http_get(DETAIL_URL.format(mid=chosen["id"]))
    lines = strip_tags(html)
    cast = parse_cast(lines)
    t1 = time.time()
    joined = "\n".join(lines)
    m_dur = re.search(r"(\d{2,3})分钟", joined)
    m_sc = re.search(r"猫眼综合评分\s*(\d[.,]\d)", joined)
    m_imdb = re.search(r"IMDb\s*(\d[.,]\d)", joined)

    out = [f"# 猫眼电影资料：《{chosen['name']}》", "",
           f"- 来源: m.maoyan.com/asgard/movie/{chosen['id']}（无签名直连）"]
    for line in (f"- 外文名: {chosen['en']}" if chosen.get("en") else None,
                 f"- 别名: {chosen['alias']}" if chosen.get("alias") else None,
                 f"- 上映: {chosen.get('year','')} {chosen.get('region','')}".strip() or None,
                 f"- 时长: {m_dur.group(1)}分钟" if m_dur else None,
                 (f"- 评分: 猫眼 {m_sc.group(1)}" + (f" / IMDb {m_imdb.group(1)}" if m_imdb else "")) if m_sc else None,
                 f"- 导演: {chosen['director']}" if chosen.get("director") else None):
        if line and line != "- 上映:":
            out.append(line)
    out += ["", f"## 演职人员（共 {len(cast)} 条）", ""]
    for c in cast:
        out.append(f"- {c['person']} 饰 {c['role']}" if c["kind"] == "演员" and c["role"]
                   else (f"- {c['person']} 演员" if c["kind"] == "演员" else f"- {c['person']} {c['kind']}"))
    # 剧情简介：只取「简介」板块内的段落（板块边界＝下一个板块标题），
    # 原先"全取长段落"会把影评/营销文一并卷进来（261208 实测混入 6/8 段）
    STOP = ("演职人员", "剧照", "短评", "长评", "影片资料", "幕后花絮", "相关推荐", "票房", "最新动态", "剧情 / ")
    try:
        i0 = next(k for k, l in enumerate(lines) if l.strip() in ("简介", "剧情简介", "剧情"))
    except StopIteration:
        i0 = -1
    if i0 >= 0:
        i1 = next((k for k in range(i0 + 1, len(lines))
                   if lines[k].strip() in STOP or lines[k].strip().startswith("剧情 / ")), i0 + 12)
        syn_paras = [l.strip() for l in lines[i0 + 1:i1]
                     if len(l.strip()) >= 40 and not l.strip().isdigit()]
    else:                                   # 无「简介」锚点 → 兜底取开头自然段落（保守，宁缺毋滥）
        syn_paras = [l for l in lines if len(l) > 60 and re.search(r"[\u4e00-\u9fff]", l)
                     and "var " not in l and "function" not in l and "window." not in l][:2]
    syn = "\n\n".join(syn_paras)[:2000]
    if syn:
        out += ["", "## 剧情简介（猫眼）", "", syn, ""]

    if a.verify and not a.movie_id and not identity_ok(a.query, a.year, a.director, chosen):
        print(f"[maoyan] 身份校验不通过：命中《{chosen.get('name')}》{chosen.get('year')} 导演:{chosen.get('director')} ≠ 目标({a.query}/{a.year}/{a.director}) → 丢弃，不作为名单", file=sys.stderr)
        return 4
    os.makedirs(os.path.dirname(a.output) or ".", exist_ok=True)
    open(a.output, "w", encoding="utf-8").write("\n".join(out))
    if a.json_out:
        # 剧情简介同样入库（原先只写进 md，json 里没有 → 换源喂 json 时就丢了）
        json.dump({"match": chosen, "cast": cast, "synopsis": syn},
                  open(a.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"[maoyan] 演职 {len(cast)} 条 → {a.output}（detail {t1-t0:.1f}s / 合计 {time.time()-t0:.1f}s）", file=sys.stderr)
    return 0 if cast else 3


if __name__ == "__main__":
    sys.exit(main())
