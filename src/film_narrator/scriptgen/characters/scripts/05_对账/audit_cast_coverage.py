#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""片尾 CAST ↔ 角色表 覆盖率对账（确定性检查，不交给模型）。

输入：extract_cast_from_srt.py 的 --json-out（[{role,actor,line}]）+ 角色表 md
输出：CAST 有而表内没有的英文名（漏收）、表内有而 CAST 没有的（多出，多为资料补入），
      以及双方都有但中文写法不同的（供人工确认）。
退出码：0=报告完成；3=CAST 漏收比例 > --max-miss（默认 0，即有漏收即报警）。
"""
from __future__ import annotations
import argparse, json, re, sys


def norm_en(s: str) -> str:
    s = re.sub(r"\(as .*\)", "", s or "", flags=re.I)
    s = re.sub(r"#\d+", "", s)
    s = re.sub(r"\b(Mr|Mister|Mrs|Ms|Miss|Dr|Prof)\.?\b", "", s, flags=re.I)
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return " ".join(s.split())


def names_from_table(md: str) -> dict[str, str]:
    """表内 {英文规范名: 中文写法}：取角色名列的尾部括号组（允许嵌套，如 (Restaurant Patron (uncredited))）。"""
    out = {}
    for line in md.splitlines():
        t = line.strip()
        if not t.startswith("|"):
            continue
        cell = t.strip("|").split("|")[0].strip()
        m = re.search(r"[（(]([^（）()]*[A-Za-z][^（）()]*(?:\([^)]*\))?[^()）]*?)[）)]\s*$", cell)
        if not m:
            continue
        en, zh = m.group(1), cell[: m.start()].strip()
        key = norm_en(re.sub(r"\d", "", en))
        if key:
            out.setdefault(key, zh)
    return out


def _d(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cast", required=True, help="cast_*.json")
    ap.add_argument("--table", required=True, help="role_table_*.md")
    ap.add_argument("--max-miss", type=float, default=0.0,
                    help="允许的 CAST 漏收比例（仅统计有姓+名两段的正式角色）")
    a = ap.parse_args()
    cast = json.load(open(a.cast, encoding="utf-8"))
    table_md = open(a.table, encoding="utf-8").read()
    tbl = names_from_table(table_md)

    # 全部片尾角色名都查（含单名），单名的子串误配风险由分级报告体现
    named = [c for c in cast if norm_en(c.get("role", ""))]
    missing, loose, near, hit = [], [], [], 0
    for c in named:
        k = norm_en(c["role"])
        if k in tbl:
            hit += 1
        elif any(k in t or t in k for t in tbl):
            loose.append(c)          # 只靠子串对上，需人工确认不是错配
        elif any(_d(k, t2) <= 2 for t2 in tbl):
            near.append(c)            # 拼写漂移（如 Grey vs Gray）：不是漏收，但必须改
        else:
            missing.append(c)
    extra = [t for t in tbl if not any(norm_en(c.get("role", "")) in t or t in norm_en(c.get("role", "")) for c in cast)]

    total = len(named) or 1
    ratio = len(missing) / total
    print(f"[coverage] 片尾角色 {total} 个：精确 {hit} | 拼写近似 {len(near)} | 子串 {len(loose)} | 漏收 {len(missing)}（{ratio:.1%}）")
    for c in near:
        got = next(t2 for t2 in tbl if _d(norm_en(c["role"]), t2) <= 2)
        print(f"   拼写漂移: 片尾 {c['role']} ≠ 表内 {tbl[got]}({got})")
    for c in missing:
        print(f"   漏收: {c.get('role')}  ({c.get('actor')})")
    for c in loose:
        print(f"   子串命中(需复核): {c.get('role')}  ({c.get('actor')})")
    if extra:
        print(f"[coverage] 表内非片尾来源 {len(extra)} 个（资料补入，正常）: {', '.join(sorted(set(tbl[k] for k in extra))[:12])}")
    # 格式闸：以表头列数为准（缺列会让下游按列取数错位）
    expected = None
    for line in table_md.split("\n"):
        t = line.strip()
        if t.startswith("|") and t.endswith("|"):
            expected = len(t.strip("|").split("|"))
            break
    malformed = []
    for i, line in enumerate(table_md.split("\n"), 1):
        t = line.strip()
        if not t.startswith("|") or set(t) <= set("|-: "):
            continue
        n = len(t.strip("|").split("|"))
        if expected and n != expected:
            malformed.append((i, n, t[:46]))
    if malformed:
        print(f"[format] 列数异常 {len(malformed)} 行（表头为 {expected} 列）：")
        for i, n, t in malformed[:8]:
            print(f"   行{i} {n}列: {t}")
    else:
        print(f"[format] 列数全部为 {expected}，OK")

    # 表内自查：归一后完全同名却列两行 = 补漏没去重（片尾本来就重名的除外）。
    # 不能用近似拼写当重复信号：Young Man/Young Woman、上吊男性/上吊女性、
    # Anna's father/mother 都是差 1~2 个字母的不同角色，会误报。
    from collections import Counter
    cast_counts = Counter(norm_en(c.get("role", "")) for c in cast)
    by_key = {}                     # 按行统计：dict 会把重复行折叠，查不出重复
    for zh, en in re.findall(r"^\|\s*([^|（(]+?)\s*[（(]\s*([^)）]+?)\s*[)）]\s*\|", table_md, re.M):
        kk = norm_en(re.sub(r"\d", "", en))
        if kk:
            by_key.setdefault(kk, []).append(zh.strip())
    dup_exact = [(v, kk) for kk, v in by_key.items() if len(v) > 1 and cast_counts.get(kk, 0) < 2]
    if dup_exact:
        print("[dup] 表内重复 " + str(len(dup_exact)) + " 组（同一角色列了两行，补漏未去重）：")
        for names, kk in dup_exact[:10]:
            print("   " + kk + ": " + " | ".join(names))
    else:
        print("[dup] 表内无重复")
    print(f"[coverage] 表内中文写法与片尾英文名对齐的条目 {len(tbl)} 个")
    return 0 if (ratio <= a.max_miss and not near and not dup_exact and not malformed) else 3


if __name__ == "__main__":
    sys.exit(main())
