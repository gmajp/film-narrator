# -*- coding: utf-8 -*-
"""角色表译名一致性后处理：角色名列对齐片内字幕译法表；全表变体机械替换。"""
import argparse, json, re


def _pinyin(s: str):
    try:
        from pypinyin import lazy_pinyin
        return tuple(lazy_pinyin(s))
    except Exception:
        return None


def _dist(a: str, b: str) -> int:
    """Levenshtein，短字符串够用。"""
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _add_index_col(md: str) -> str:
    """在所有译名归一之后，给表格加“序号”首列（1..N）。程序加号，不靠模型。"""
    out, idx, seen_header, seen_sep = [], 0, False, False
    for line in md.split("\n"):
        st = line.strip()
        if st.startswith("|"):
            cells = st.split("|")            # 形如 ['', ' 角色名 ', ..., '']
            if not seen_header:
                out.append("| 序号 " + st); seen_header = True; continue
            if not seen_sep and set(st.replace("|", "").strip()) <= set("-: "):
                out.append("|---" + st); seen_sep = True; continue
            if seen_header and seen_sep:
                idx += 1
                out.append("|%d" % idx + st); continue
            out.append(st)                    # 罕见：无分隔行，原样
        else:
            # 表结束（出现非表格行），下一段若是新表则重置计数
            if seen_header and st == "":
                seen_header, seen_sep, idx = False, False, 0
            out.append(line)
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", required=True)
    ap.add_argument("--glossary", default=None, help="可选：外部译法 json；缺省以表内列名为规范")
    ap.add_argument("--cast-json", default=None,
                    help="可选：extract_cast_from_srt 的 json；用于把表内英文注对齐片尾写法")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    gl = json.load(open(args.glossary, encoding="utf-8")) if args.glossary else {}
    text = open(args.table, encoding="utf-8").read()
    # 无外部译法时：以每个英文名首次出现的列名写法为规范
    for zh, en in re.findall(r"^\|\s*([^|（(]+?)\s*[（(]\s*([^)）]+?)\s*[)）]\s*\|", text, re.M):
        gl.setdefault(en.strip(), zh.strip())
    rows = re.findall(r"^\|\s*([^|（(]+?)\s*[（(]\s*([^)）]+?)\s*[)）]\s*\|", text, re.M)
    def norm_en(e: str) -> str:
        return " ".join(re.sub(r"[^a-z0-9 ]", " ", e.lower()).split())
    variants, fixed = {}, []
    for zh, en in rows:
        en = en.strip(); zh = zh.strip()
        canon = gl.get(en)
        if canon and zh != canon:
            text = re.sub(r"\|\s*" + re.escape(zh) + r"\s*[（(]" + re.escape(en) + r"[）)]\s*\|", f"| {canon} ({en}) |", text)
            variants.setdefault(en, set()).add(zh)
            fixed.append(f"{en}: 列名 {zh} → {canon}") if zh != canon else None
        if canon:
            variants.setdefault(en, set()).discard(canon)
    # 变体替换：仅替换长度≥2 且不与任何规范名互为子串的变体
    canon_all = set(gl.values())
    for en, vs in variants.items():
        canon = gl.get(en)
        for v in vs:
            if len(v) < 2 or any(v in c or c in v for c in canon_all if c):
                continue
            n = text.count(v)
            if n:
                text = text.replace(v, canon)
                fixed.append(f"{en}: 变体 {v} ×{n} → {canon}")
    # 裸中文变体检测：正文里出现、与某规范名等长且编辑距离=1、且自身不是规范名的写法 → 归一
    # ① 规范名集合：全称 + 名（·前）+ 姓（·后），正文里的呼名多为短形式
    canon_all = {c for c in gl.values() if c}
    prose = set(canon_all)
    for c in list(canon_all):
        for part in [x.strip() for x in c.split("·") if x.strip()]:
            if 2 <= len(part) <= 4:
                prose.add(part)
    seen, warn = set(), []

    def replace_variant(tok: str, target: str, why: str):
        nonlocal text
        n = text.count(tok)
        if not n:
            return
        text = text.replace(tok, target)
        fixed.append(f"{why} {tok} ×{n} → {target}")

    # ② 同姓不同译：英文名末词（姓）相同、中文姓氏写法不同而读音相同 → 归一到多数写法
    fam = {}
    for zh, en in rows:
        parts = [x.strip() for x in zh.strip().split("·") if x.strip()]
        _ne = norm_en(en)
        surname_en = _ne.split()[-1] if _ne.strip() else ""
        if len(parts) >= 2 and surname_en:
            fam.setdefault(surname_en, {}).setdefault(parts[-1], 0)
            fam[surname_en][parts[-1]] += 1
    for sen, forms in fam.items():
        if len(forms) < 2:
            continue
        groups = {}
        for f in forms:
            py = _pinyin(f)
            if py:
                groups.setdefault(py, []).append(f)
        for py, fs in groups.items():
            if len(fs) < 2:
                continue
            keep = max(fs, key=lambda f: forms[f])
            for f in fs:
                if f != keep:
                    replace_variant(f, keep, f"姓氏统一({sen})")

    # ③ 裸译名变体：正文独立出现的 2~4 字中文名，与某呼名同音且只差 1 字 → 归一
    for c in sorted(prose, key=len, reverse=True):
        for tok in set(re.findall(r"[\u4e00-\u9fff]{%d}" % len(c), text)):
            if tok == c or tok in prose or tok in seen:
                continue
            if _dist(tok, c) != 1:
                continue
            pt, pc = _pinyin(tok), _pinyin(c)
            if pt is None or pc is None:
                continue
            if pt != pc:
                continue                        # 读音不同：多半不是同一人，不动
            if any(tok in other and tok != other for other in prose):
                continue                        # 是别的规范名的成分，不动
            seen.add(tok)
            replace_variant(tok, c, "裸变体")
    # ④ 英文注拼写对齐片尾 CAST：只在"同一角色的两种拼法"时改，闸门见 _same_role()
    if args.cast_json:
        cast_roles = [c.get("role", "") for c in json.load(open(args.cast_json, encoding="utf-8")) if c.get("role")]

        def _same_role(x: str, y: str) -> bool:
            """拼法差异容忍：词数相同、逐词要么全等要么只差 1 个字母；
            但称谓词（Mr/Mrs/Dr…）和带编号词（#2）必须全等，否则是不同角色。"""
            tx, ty = x.lower().replace(".", "").split(), y.lower().replace(".", "").split()
            if len(tx) != len(ty):
                return False
            titles = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam"}
            for ax, ay in zip(tx, ty):
                if ax == ay:
                    continue
                if ax in titles or ay in titles:
                    return False
                nx = re.sub(r"#+d*", "", ax)
                ny = re.sub(r"#+d*", "", ay)
                if any(ch.isdigit() for ch in ax + ay) and re.findall(r"\d+", ax) != re.findall(r"\d+", ay):
                    return False
                if len(nx) != len(ny) or sum(1 for u, v in zip(nx, ny) if u != v) > 1:
                    return False
            return True

        for _zh, en in rows:
            en = en.strip()
            cands = [cr for cr in cast_roles if _same_role(cr, en)]
            if len(cands) != 1:                    # 目标不唯一（撞名）就不动，宁缺毋滥
                continue
            cr = cands[0]
            if cr != en:
                text = text.replace(f"({en})", f"({cr})").replace(f"（{en}）", f"（{cr}）")
                fixed.append(f"英文注对齐片尾: {en} → {cr}")
    text = _add_index_col(text)
    open(args.out, "w", encoding="utf-8").write(text)
    print("译名一致性后处理:", len(fixed), "处（已加序号首列）")
    for f in fixed:
        print("  ", f)
    for w in dict.fromkeys(warn):
        print("  [warn]", w)

if __name__ == "__main__":
    main()
