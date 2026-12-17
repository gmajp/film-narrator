#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""1905 电影网（CCTV6）资料抓取 —— 必须用真实浏览器内核。

为什么 curl/requests 不行（2026-10-24 实测）：网宿 CDN + WAF 按**连接级指纹**（TLS ClientHello/JA3、
TCP 指纹）判客户端，不看 Header。首页/检索/详情/m 站对 curl(HTTP1.1|HTTP2)、requests 一律 403，
返回体恒为同一个 6072 字节拦截页；换 UA、补全套 sec-* 头、加 Referer 均无效。
Playwright chromium 打开同一页 HTTP=200。

通路：
  检索  https://www.1905.com/search/index-p-type-film-q-<片名>.html
        （注意 /mdb/search/?keyword= 是占位页，无论关键词都返回同一组热门卡，不能用）
  详情  https://www.1905.com/mdb/film/<id>/            -> 基本信息 + 前 16 条演职人员
  全表  https://www.1905.com/mdb/film/<id>/performer/  -> 按职务分组的完整演职员表

依赖：pip install playwright && playwright install chromium
      国内可加 PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
"""
from __future__ import annotations
import argparse, difflib, json, os, re, sys, time, urllib.parse

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")
SEARCH = "https://www.1905.com/search/index-p-type-film-q-{kw}.html"
DETAIL = "https://www.1905.com/mdb/film/{fid}/"
PERFORMER = "https://www.1905.com/mdb/film/{fid}/performer/"

# 结果卡：<h2 class="title-mv">…<a href="…/mdb/film/<id>/" title="第六感 The Sixth Sense">
#            高亮片段(带 <font>) <b>(1999)</b></a></h2>
CARD = re.compile(
    r'<h2 class="title-mv"[^>]*>\s*<a href="[^"]*?/mdb/film/(\d+)/"[^>]*?title="([^"]*)"[^>]*>(.*?)</a>',
    re.S)
# 详情首页演职块：<h3 class="cnName">…</h3><p class="enName">…</p><p class="actorPosition">…</p>
DETAIL_ITEM = re.compile(
    r'class="cnName">.*?>([^<]+)</a>\s*</h3>\s*<p class="enName"[^>]*>([^<]*)</p>\s*<p class="actorPosition"[^>]*>([^<]*)</p>',
    re.S)
# 演职员全表：<h3 class="title-common">职务</h3> … <a class="left-actor">人名</a><em>外文名</em>
# 职务分组标题：<h3 class="title-common">演员</h3>
SEC = re.compile(r'<h3 class="title-common">([^<]{1,12})</h3>', re.S)
# 每个演职员项：<a href="/mdb/star/<id>/">…<img alt="中文名">…
#   <li class="proList-conts-name"><a class="left-actor">人名</a><em>外文名</em></li>
#   <li class="proList-conts-gray"><p class="roles"><span>饰</span><i>角色名</i></p></li>
BLOCK = re.compile(r'class="actors-proList-conts[^"]*"(.*?)(?=<div class="actors-proList-conts|<h3 class="title-common|\Z)', re.S)
STAR_ID = re.compile(r'/mdb/star/(\d+)/')
CN_NAME = re.compile(r'<img[^>]*alt="([^"]{1,40})"')
NM = re.compile(r'class="left-actor"[^>]*>([^<]{1,60})</a>\s*(?:<em>([^<]{0,60})</em>)?', re.S)
RL = re.compile(r'class="roles"[^>]*><span>饰</span><i>([^<]{1,80})</i>', re.S)
INFO_ITEM = re.compile(r'<li><span>([^<]{2,12}?)</span><em>(.*?)</em></li>', re.S)


def norm(s: str) -> str:
    return re.sub(r"[\s·・．.\-—_:|/()（）【】\[\]\"'’‘]", "", s or "").lower()


def strip_tags(html: str) -> str:
    html = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", html)
    txt = (txt.replace("&nbsp;", "").replace("&amp;", "&").replace("&quot;", '"')
              .replace("&#39;", "'").replace("&gt;", ">").replace("&lt;", "<"))
    return re.sub(r"\s+", " ", txt).strip()


def parse_search(html: str) -> list[dict]:
    """结果卡 → (id, 中文/外文名, 年份)。attr_title 是干净全名，inner 里的 <font> 只是关键词高亮。"""
    out, seen = [], set()
    for fid, attr_title, inner in CARD.findall(html):
        if fid in seen:
            continue
        seen.add(fid)
        name = strip_tags(attr_title)
        if not re.search(r"[A-Za-z]", name):                      # attr 只有中文时，从 inner 补外文
            tail = strip_tags(re.sub(r"\((?:19|20)\d{2}\)", "", inner))
            latin = " ".join(re.findall(r"[A-Za-z][A-Za-z .&'-]{2,}", tail))
            if latin and latin.replace(" ", "") not in name.replace(" ", ""):
                name = f"{name} {latin}".strip()
        yr = re.search(r"\((19\d{2}|20\d{2})\)", strip_tags(inner)) or re.search(r"\b(19\d{2}|20\d{2})\b", name)
        base = re.sub(r"\s*\((?:19|20)\d{2}\)\s*", " ", name).strip()
        m = re.match(r"^([^A-Za-z]*?)\s*((?:[A-Za-z][^A-Za-z]*){2,})$", base)
        cn, en = (m.group(1).strip(), m.group(2).strip()) if (m and m.group(1)) else (base, "")
        out.append({"id": fid, "cn": cn[:40], "en": en[:60],
                    "year": yr.group(1) if yr else "", "raw": base[:70]})
    return out


def pick(cands: list[dict], query: str, year: str | None, en_query: str | None) -> dict | None:
    if not cands:
        return None
    qs = [norm(query)] + ([norm(en_query)] if en_query else [])
    MIN_TITLE = 0.82   # 纯标题相似度下限：1905 只作译名桥，宁缺毋滥，避免抓成同含关键词的另一部片（如"你的名字"）
    scored = []
    for c in cands:
        ts = max([difflib.SequenceMatcher(None, q, norm(n)).ratio() for q in qs for n in (c["cn"], c["en"])] or [0])
        s = ts + (0.3 if (year and c["year"] == year) else 0)
        scored.append((s, ts, c))
    scored.sort(key=lambda x: -x[0])
    best_s, best_ts, bc = scored[0]
    if best_ts < MIN_TITLE:          # 标题本身不够像 → 判为误配，放弃（年份相同也不能救）
        return None
    return bc


def parse_performer(html: str) -> list[dict]:
    """按职务分组遍历演职员项，同一 star 主键去重，保留中文人名 + 外文名 + 饰演角色。"""
    marks = [(m.start(), m.group(1).strip()) for m in SEC.finditer(html)]
    if not marks:
        return []
    cast = []
    for i, (pos, role) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(html)
        seg = html[pos:end]
        for blk in BLOCK.findall(seg):
            sid_m = STAR_ID.search(blk)
            nm_m = NM.search(blk)
            if not nm_m:
                continue
            person = strip_tags(nm_m.group(1))[:40]
            foreign = strip_tags(nm_m.group(2) or "")[:60]
            if not re.search(r"[\u4e00-\u9fff]", person):
                alt = CN_NAME.search(blk)
                if alt and re.search(r"[\u4e00-\u9fff]", alt.group(1)):
                    foreign = foreign or person
                    person = alt.group(1)
            if not person:
                continue
            rl = RL.search(blk)
            cast.append({"person": person, "foreign": foreign,
                         "kind": role, "role": strip_tags(rl.group(1))[:60] if rl else "",
                         "star_id": sid_m.group(1) if sid_m else ""})
    seen, uniq = set(), []
    for c in cast:
        k = (c["star_id"] or c["person"], c["kind"], c["role"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(c)
    return uniq


def parse_detail(html: str) -> tuple[list[dict], dict]:
    info = {}
    for k, v in INFO_ITEM.findall(html):
        key = norm(k)
        val = strip_tags(v)[:60]
        if key and val and key not in info:
            info[key] = val
    items = []
    ROLES_OK = {"导演", "编剧", "演员", "主演", "制片人", "制片", "原创音乐", "摄影", "剪辑",
                "艺术指导", "美术设计", "动作指导", "造型设计", "视觉特效", "音效", "其它"}
    for cn, fr, kind in DETAIL_ITEM.findall(html):
        if strip_tags(kind) not in ROLES_OK:      # 详情摘要里会把多个职务挤成一行，丢弃
            continue
        items.append({"person": strip_tags(cn), "foreign": strip_tags(fr),
                      "kind": strip_tags(kind), "role": "", "star_id": ""})
    return items, info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True, help="中文片名")
    ap.add_argument("--en-title", default=None, help="外文片名，辅助消歧")
    ap.add_argument("--year", default=None)
    ap.add_argument("--director", default=None, help="已知导演，用于身份校验")
    ap.add_argument("--verify", action="store_true", help="详情页导演/年份对不上则退出码4且不落盘")
    ap.add_argument("--film-id", default=None)
    ap.add_argument("--output", required=True)
    ap.add_argument("--json-out", default=None)
    ap.add_argument("--top", type=int, default=8)
    a = ap.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError:
        print("[1905] 缺依赖：pip install playwright && playwright install chromium", file=sys.stderr)
        return 4

    t0 = time.time()
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        ctx = b.new_context(user_agent=UA, locale="zh-CN", viewport={"width": 1366, "height": 800})
        pg = ctx.new_page()
        picked, page_title = a.film_id, a.query
        if not picked:
            u = SEARCH.format(kw=urllib.parse.quote(a.query))
            r = pg.goto(u, wait_until="domcontentloaded", timeout=25000)
            pg.wait_for_timeout(1200)
            cands = parse_search(pg.content())
            print(f"[1905] 检索 HTTP={r.status if r else '?'} {len(cands)} 条候选", file=sys.stderr)
            for c in cands[: a.top]:
                print(f"    - id={c['id']} {c['cn']} {c['en']} ({c['year']})", file=sys.stderr)
            sel = pick(cands, a.query, a.year, a.en_title)
            if not sel:
                print("[1905] 无可信候选，放弃", file=sys.stderr)
                b.close()
                return 3
            picked, page_title = sel["id"], f"{sel['cn']}{('（'+sel['en']+'）') if sel['en'] else ''}({sel['year']})"
            print(f"[1905] 选中 id={picked} {page_title}", file=sys.stderr)

        t1 = time.time()
        r = pg.goto(DETAIL.format(fid=picked), wait_until="domcontentloaded", timeout=25000)
        pg.wait_for_timeout(1200)
        det_html = pg.content()
        title = pg.title()
        print(f"[1905] 详情 HTTP={r.status if r else '?'} {time.time()-t1:.1f}s", file=sys.stderr)
        t2 = time.time()
        perf_items = []
        try:
            r2 = pg.goto(PERFORMER.format(fid=picked), wait_until="domcontentloaded", timeout=25000)
            pg.wait_for_timeout(1200)
            perf_items = parse_performer(pg.content())
            print(f"[1905] 演职员全表 HTTP={r2.status if r2 else '?'} {time.time()-t2:.1f}s {len(perf_items)} 条",
                  file=sys.stderr)
        except Exception as e:
            print(f"[1905] 演职员页失败({type(e).__name__})→只用详情首页", file=sys.stderr)
        b.close()

    if r is None or (r.status and r.status != 200) or len(det_html) < 9000:
        print("[1905] 详情被拦或异常，放弃", file=sys.stderr)
        return 3

    det_items, info = parse_detail(det_html)
    # 合并：全表优先（职务更全），不足用详情首页补
    cast, seen = [], set()
    for c in perf_items + det_items:
        k = (c["person"], c["kind"])
        if k in seen:
            continue
        seen.add(k)
        cast.append(c)

    out = [f"# 1905电影网资料：{page_title}", "",
           f"- 来源: www.1905.com/mdb/film/{picked}/（Playwright 真实浏览器内核，绕 TLS 指纹 WAF）", ""]
    if info:
        out.append("## 基本信息")
        out.append("")
        for k, v in info.items():
            out.append(f"- {v}" if len(k) <= 2 else f"- {k}: {v}")
        out.append("")
    out += [f"## 演职人员（共 {len(cast)} 条）", ""]
    for c in cast:
        nm = c["person"] + (f"（{c['foreign']}）" if c["foreign"] else "")
        if c["kind"] == "演员" and c["role"]:
            out.append(f"- {nm} 饰 {c['role']}")
        else:
            out.append(f"- {nm} {c['kind']}")
    # 简介取 <meta name="description">，正文拼接里混着演职摘要和花絮，不能用
    desc = ""
    m_desc = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]{40,})"', det_html)
    if not m_desc:
        m_desc = re.search(r'<meta[^>]*property="og:description"[^>]*content="([^"]{40,})"', det_html)
    if m_desc:
        desc = strip_tags(m_desc.group(1)).strip()
        if len(desc) >= 40:
            out += ["", "## 剧情简介（1905）", "", desc, ""]

    if a.verify:
        _bad=[]
        if a.director and a.director.strip() and a.director.strip() not in det_html: _bad.append("导演「%s」未现于详情页"%a.director)
        if a.year and a.year.strip() and a.year.strip() not in det_html: _bad.append("年份「%s」未现于详情页"%a.year)
        if _bad:
            print("[1905] 身份校验失败：%s → 不落盘" % "；".join(_bad), file=sys.stderr)
            return 4
    os.makedirs(os.path.dirname(a.output) or ".", exist_ok=True)
    open(a.output, "w", encoding="utf-8").write("\n".join(out))
    if a.json_out:
        json.dump({"id": picked, "title": title, "info": info, "cast": cast,
                  "synopsis": desc},
                  open(a.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"[1905] 演职 {len(cast)} 条 → {a.output}（合计 {time.time()-t0:.1f}s）", file=sys.stderr)
    return 0 if cast else 3


if __name__ == "__main__":
    sys.exit(main())
