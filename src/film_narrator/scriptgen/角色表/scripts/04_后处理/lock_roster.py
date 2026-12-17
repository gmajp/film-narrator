#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用程序名单锁死模型输出：行数/顺序/演员/角色名以 roster.json 为准，模型只贡献其余单元格。
（名单由 build_roster.py 从 猫眼 json＋片尾种子 生成，不靠模型判断"有哪些角色"。）

    lock_roster.py --roster roster.json --raw model_raw.md --out locked.md
规则：
  · 演员列＝roster.actor；模型改成别的写法 → 保留 roster 值，模型写法记进「其他明确信息」`演员又名：X`
  · 角色名列：roster.role 非空 → 模型写法须与原名对得上（含原名或已自译加括号），否则回退 roster 原名
  · roster.role 为空 → 模型若把演员名填进角色名，一律改 `未明确`（别家回填来的中文名保留）
  · 来源列＝roster.source；仅当 roster.role 为空且模型确实施回填了名字，才允许写回填站
  · 模型多出的行丢弃；roster 有而模型漏的行补 `未明确`
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
CJ = r"[\u4e00-\u9fff]"
FILLER = ("未明确", "无", "-", "—", "？", "")


def norm(s):
    s = (s or "").replace("&#x27;", "'").replace("&#39;", "'").replace("&amp;", "&")
    s = re.sub(r"\s+", "", s).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", s)


def parse(md):
    header, rows = None, []
    for ln in md.splitlines():
        ln = ln.strip()
        if not (ln.startswith("|") and ln.endswith("|")):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if header is None:
            header = cells
        else:
            rows.append(cells)
    return header or [], rows


def col(header, *keys, default=-1):
    for i, h in enumerate(header):
        if any(k in h for k in keys):
            return i
    return default


def strip_paren(cell):
    """返回 (去尾括号后的正文, 括号内内容列表)。"""
    outs, depth, cut = [], None, len(cell)
    for k in range(len(cell) - 1, -1, -1):
        if cell[k] in ")）":
            if depth is None:
                depth = 0
            depth += 1
        elif cell[k] in "（(" and depth is not None:
            depth -= 1
            if depth == 0:
                cut = k
                outs.append(cell[k + 1:len(cell) if outs else None or len(cell)].strip(" )）"))
                break
    if cut == len(cell):
        return cell, []
    return cell[:cut].strip(), outs



def clean_note(note, cn):
    """把已经搬进角色名的那句"须自译/直译为“X（…）”"废话去掉。"""
    out = []
    for seg in re.split(r"[；;]", note or ""):
        g = seg.strip()
        if not g:
            continue
        if "须自译" in g or ("直译为" in g and cn in g) or ("译为" in g and cn in g):
            continue
        out.append(g)
    return "；".join(out) or "无"


def is_degen(cell_text, raw_role):
    """判断模型是否写成 `English（English）`（括号内外一致）——即没翻译。"""
    t = (cell_text or "").strip()
    for op, cl in (("（", "）"), ("(", ")")):
        if op in t and t.rstrip().endswith(cl):
            base = t.split(op, 1)[0].strip()
            inner = t.split(op, 1)[1].rstrip().rstrip(cl).strip()
            inner = inner.rstrip("0123456789 ").strip()
            if base and inner and norm(base) == norm(inner) and re.search(r"[A-Za-z]", inner):
                return base, t[len(t.rstrip().rstrip(cl)):].strip(), (op, cl)
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--roster", required=True, type=Path)
    ap.add_argument("--raw", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()

    roster = json.loads(a.roster.read_text(encoding="utf-8"))
    header, rows = parse(a.raw.read_text(encoding="utf-8"))
    ci_role = col(header, "角色名", "角色")
    ci_actor = col(header, "演员")
    ci_src = col(header, "来源")
    ci_note = col(header, "其他明确信息", default=len(header) - 2)
    if ci_role < 0 or ci_actor < 0:
        print(f"[lock] 表头缺角色名/演员列，跳过锁定：{header}", file=sys.stderr)
        a.out.write_text(a.raw.read_text(encoding="utf-8"), encoding="utf-8")
        return 0
    N = len(header)

    def cell(r, i):
        return (r[i].strip() if 0 <= i < len(r) and r[i] else "")

    # 模型行匹配（模型会按重要性重排行，所以必须全局找，不能顺序推进）：
    #   第一轮 演员列命中 roster.actor/别名 → 第二轮 角色名含 roster 原名 → 第三轮 按名单顺序补空位
    used = [False] * len(rows)          # 我在改全局匹配时误删了这行，补回

    def actor_keys(rrow):
        return {norm(rrow["actor"])} | {norm(x) for x in rrow.get("alias", [])} - {""}

    def cand_by_actor(rrow):
        ks = actor_keys(rrow)
        return [j for j in range(len(rows)) if not used[j] and norm(cell(rows[j], ci_actor)) in ks]

    def cand_by_role(rrow):
        key = norm(rrow.get("role", ""))
        if not key:
            return []
        out = []
        for j in range(len(rows)):
            if used[j]:
                continue
            t = norm(cell(rows[j], ci_role))
            inner = " ".join(strip_paren(cell(rows[j], ci_role))[1])
            if key in t or key in norm(inner) or t in key:
                out.append(j)
        return out

    pick = {}
    for i, rrow in enumerate(roster):                 # 第一轮：演员列强命中（最可信）
        c = cand_by_actor(rrow)
        if len(c) == 1:
            pick[i] = c[0]; used[c[0]] = True
    for i, rrow in enumerate(roster):                 # 第二轮：角色原名命中
        if i in pick:
            continue
        c = cand_by_role(rrow)
        if c:
            pick[i] = c[0]; used[c[0]] = True
    free = [j for j in range(len(rows)) if not used[j]]   # 第三轮：剩余按序补位
    for i, rrow in enumerate(roster):
        if i not in pick and free:
            pick[i] = free.pop(0); used[pick[i]] = True

    out, stat = [], {"kept": 0, "actor_fixed": 0, "role_fixed": 0, "role_cleared": 0,
                     "role_paren": 0, "role_recovered": 0, "role_degen": 0, "src_fixed": 0, "padded": 0}
    for si, rrow in enumerate(roster):
        j = pick.get(si, -1)
        m = rows[j] if j >= 0 else None
        row = list(m) if m else ["" for _ in range(N)]
        while len(row) < N:
            row.append("")
        if m is None:
            stat["padded"] += 1

        note_extra = []
        # — 演员列
        mo_actor = cell(row, ci_actor)
        if mo_actor and norm(mo_actor) != norm(rrow["actor"]) and norm(mo_actor) not in {norm(x) for x in rrow.get("alias", [])}:
            note_extra.append(f"演员又名：{mo_actor}")
            stat["actor_fixed"] += 1
        row[ci_actor] = rrow["actor"]

        # — 角色名列
        raw_role = (rrow.get("role") or "").strip()
        mo_role = cell(row, ci_role)
        if raw_role:
            base, inner = strip_paren(mo_role)
            has_orig = (norm(raw_role) in norm(mo_role)) or any(norm(raw_role) in norm(x) for x in inner)
            is_actor = norm(mo_role) == norm(rrow["actor"])
            degen = re.fullmatch(r"\s*([^（）]+?)\s*[（(]\s*\1\s*[)）]\s*(\d*)\s*", mo_role)
            no_letter = not re.search(r"[A-Za-z]", raw_role)
            if not mo_role or is_actor:
                row[ci_role] = raw_role or "未明确"            # 空/演员名顶替 → 回退权威原名
                stat["role_fixed"] += 1
            elif degen and re.search(r"[A-Za-z]", mo_role):
                # `English（English）`：自译名常就在本行备注里（"直译为“X（Y）”"）→ 回收进角色名
                note = cell(row, ci_note) or ""
                # 备注形如 …直译为“NJ的秘书（N.J.'s Secretary）”… → 取引号内、第一个括号前的中文
                cn = ""
                for mm in re.finditer(r'[“‘「"]([^”’」"]{2,60}?)[”’」"]', note):
                    head = re.split(r"[（(]", mm.group(1))[0].strip()
                    if len(re.findall(r"[\u4e00-\u9fff]", head)) >= 2:
                        cn = head; break
                num = degen.group(2) or ""
                if cn and re.search(r"[\u4e00-\u9fff]", cn) and norm(cn) != norm(raw_role):
                    row[ci_role] = "%s（%s）%s" % (cn, raw_role, (" " + num) if num else "")
                    note2 = re.sub(r"[^；;]*[“‘「]" + re.escape(cn) + r"[^；;]*", "", note)
                    row[ci_note] = (re.sub(r"^[^；;]*须自译[^；;]*[；;]?", "", note2).strip("；; ") or "无")
                    stat["role_recovered"] += 1
                else:
                    row[ci_role] = raw_role                    # 没译可回收 → 至少不留 A（A）
                    stat["role_degen"] += 1
            elif has_orig or no_letter:
                stat["kept"] += 1                              # 已是 中文（原名）/ 原名本就中文
            else:
                row[ci_role] = "%s（%s）" % (mo_role, raw_role)  # 只给中文译名 → 程序补外文括注
                stat["role_paren"] += 1
            row[ci_src] = rrow["source"]
        else:
            if norm(mo_role) and norm(mo_role) == norm(rrow["actor"]):
                row[ci_role] = "未明确"          # 名单没给角色名 → 不许拿演员名顶
                stat["role_cleared"] += 1
            if ci_src >= 0:
                backfilled = row[ci_role] not in FILLER and row[ci_role] != "未明确"
                if not backfilled:
                    row[ci_src] = rrow["source"]
                    stat["src_fixed"] += 1

        # — 备注追加（不动模型已有内容）
        if note_extra and ci_note >= 0:
            cur = cell(row, ci_note)
            add = "；".join(note_extra)
            row[ci_note] = (cur + ("；" if cur and cur not in FILLER else "") + add) if cur != add else cur

        if row[ci_role] in FILLER:
            row[ci_role] = raw_role or "未明确"      # 补行/漏行不许留空
        if ci_src >= 0 and row[ci_src] in FILLER:
            row[ci_src] = rrow["source"]
        out.append("|" + "|".join(row[:N]) + "|")

    dropped = sum(1 for u in used if not u)
    body = "\n".join(["|" + "|".join(header) + "|", "|" + "---|" * N, *out])
    a.out.write_text(body + "\n", encoding="utf-8")
    print(f"[lock] 名单 {len(roster)} 行｜模型沿用 {stat['kept']}｜演员纠正 {stat['actor_fixed']}"
          f"｜角色名回退原名 {stat['role_fixed']}｜补外文括注 {stat['role_paren']}｜回收译名 {stat['role_recovered']}/未译 {stat['role_degen']}｜顶替改未明确 {stat['role_cleared']}"
          f"｜来源纠正 {stat['src_fixed']}｜补行 {stat['padded']}｜丢弃多余 {dropped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
