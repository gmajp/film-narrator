#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""程序定名单：片尾种子(若有) ＋ 猫眼演职员表 → 名单主干。
模型不再决定"有哪些行/演员叫什么"，只填单元格；本脚本产出的 json 供后处理逐行锁定。

    build_roster.py --maoyan-json maoyan_v11.json [--seed-json cast_xx.json]
                    [--alias-json 1905_v11.json] --out-md roster.md --out-json roster.json
"""
from __future__ import annotations
import argparse, json, re, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")


def norm(s: str) -> str:
    """人名/角色名归一：去空白标点、小写、解 HTML 实体。"""
    s = (s or "").replace("&#x27;", "'").replace("&#39;", "'").replace("&amp;", "&")
    s = re.sub(r"\s+", "", s).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", s)


def unesc(s: str) -> str:
    for a, b in (("&#x27;", "'"), ("&#39;", "'"), ("&quot;", '"'),
                 ("&amp;", "&"), ("&gt;", ">"), ("&lt;", "<"), ("&nbsp;", " ")):
        s = s.replace(a, b)
    return re.sub(r"&#\d+;", "", s)


def clean_role(r: str):
    """猫眼 role 常写成 `N.J.'s Secretary,(as Guiying Xu)` → 角色名 + 演员拼音别名。"""
    r = unesc(r or "").strip()
    als = re.findall(r"\(\s*as\s+([^)]+)\)", r, flags=re.I)
    r = re.sub(r"[,，]?\s*\(\s*as\s+[^)]*\)", "", r, flags=re.I)
    r = re.sub(r"^饰[:：]?\s*", "", r).strip(" ,，;；.。")
    return r, [a.strip() for a in als]


try:                                    # 可选：有 pypinyin 才做"中文名↔拉丁名"同人合并
    from pypinyin import lazy_pinyin
except Exception:
    lazy_pinyin = None


def given_key(cn: str):
    """中文名 → 名的拼音连写（去姓），如 游启东→qidong、罗北安→beian。"""
    if not lazy_pinyin or not cn or not re.search(r"[\u4e00-\u9fff]", cn):
        return ""
    ps = lazy_pinyin(cn)
    return "".join(ps[1:]) if len(ps) > 1 else "".join(ps)


def lat_tokens(*xs):
    """拉丁名 → 音节集合（去空格连写 + 分写），如 'Qidong Yo'→{'qidongyo','qidong','yo'}。"""
    out = set()
    for x in xs:
        x = re.sub(r"[^A-Za-z]", "", x or "").lower()
        if len(x) < 4:
            continue
        out.add(x)
        for tok in re.split(r"[\s\-]+", (x or "").strip()):
            pass
        out.add(x)
    return out


# 姓/名各自的拼音常见异写（韦氏拼音 vs 汉语拼音）
VARIANTS = {"you": {"yo", "yu"}, "yu": {"yo", "you"}, "hs": {"sh"}, "sh": {"hs"},
            "chi": {"ch", "qi"}, "qi": {"chi", "ch"}, "tz": {"tzuh", "tzu"},
            "ts": {"c", "tz"}, "c": {"ts"}, "k": {"kh"}, "chu": {"zhu", "chu"}}


def _expand(tok):
    t = tok.lower()
    outs = {t}
    for a, bs in VARIANTS.items():
        if t.startswith(a):
            for b in bs:
                outs.add(b + t[len(a):])
    return outs


def latin_parts(x):
    """拉丁名 → (词表, 连写, 姓=末词, 名=除末词外)。猫眼/威氏写法多为「名 姓」。"""
    parts = [t for t in re.split(r"[\s\-'.]+", re.sub(r"[^A-Za-z\s'.\-]", " ", x or "")) if len(t) >= 2]
    return parts, "".join(parts).lower()


def surname_of(parts):
    return parts[-1].lower() if parts else ""


def given_of(parts):
    return "".join(parts[:-1]).lower() if len(parts) > 1 else ""


def cn_parts(cn):
    """中文名 → (姓拼音集合, 名拼音连写)。"""
    if not lazy_pinyin or not cn or not re.search(r"[\u4e00-\u9fff]", cn):
        return set(), ""
    ps = lazy_pinyin(cn)
    return _expand(ps[0]), "".join(ps[1:])


def load(p):
    if not p or not Path(p).exists():
        return None
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--maoyan-json", type=Path, default=None)
    ap.add_argument("--seed-json", type=Path, default=None, help="studio 写的片尾名单 json（[{role,actor,…}]）")
    ap.add_argument("--alias-json", type=Path, default=None,
                    help="（保留参数，已不用于合并：不做拼音/译名猜测）")
    ap.add_argument("--out-md", type=Path, required=True)
    ap.add_argument("--out-json", type=Path, required=True)
    a = ap.parse_args()

    # 不做译名/拼音猜测合并：一条猫眼记录＝一行（谁和谁是不是同一个人，交给下游人工看）

    rows = []                       # 有序名单
    def add(actor, role, source, als=()):
        actor = (actor or "").strip()
        if not actor:
            return
        key = norm(actor)
        # 只按「姓名字面完全相同」去重（不做拼音/译名近似合并）：
        #   同一个人同时出现在片尾种子与猫眼 → 合成一行；`游启东` 与 `Chi-Tung Yu` 字面不同 → 各自成行
        for r in rows:
            if norm(r["actor"]) != key:
                continue
            if role and not r["role"]:
                r["role"] = role; r["role_source"] = source
            for x in list(als):
                if x and x not in r["alias"]:
                    r["alias"].append(x)
            if source != r["source"] and source not in r.get("also", []):
                r["also"] = sorted(set(r.get("also", [])) | {source})
            return
        rows.append({"actor": actor, "role": role, "source": source,
                     "role_source": source if role else "", "alias": list(als), "also": []})

    # ② 片尾种子优先（用户给的权威名单，顺序不动）
    seed = load(a.seed_json)
    for e in (seed if isinstance(seed, list) else []):
        actor = (e.get("actor") or "").strip()
        role = (e.get("role") or "").strip()
        if actor:
            add(actor, role, "片尾")
    # ③ 猫眼补全（有名单权）
    mj = load(a.maoyan_json)
    for e in (mj.get("cast", []) if isinstance(mj, dict) else []):
        if e.get("kind") != "演员":
            continue
        role, als = clean_role(e.get("role", ""))
        add(e.get("person", ""), role, "猫眼", als)

    if not rows:
        print("[roster] 没有可用名单（猫眼 json 缺/空，且无片尾种子）", file=sys.stderr)
        return 3

    for i, r in enumerate(rows, 1):
        r["seq"] = i

    md = ["## 名单主干（程序生成 · 权威 · 不可增删改）",
          "",
          "本表行结构由程序从「片尾演职员表（若提供）＋猫眼演职员表」逐条生成，**是唯一合法名单**：",
          "**`演员` 列照此填写、不得改动；`角色名原值` 是待处理的原文，不是最终答案**——",
          "原值已是中文 → 照抄；原值是外文 → **必须自译**，写成 `自译中文名（外文原值）`，",
          "**绝不允许写成 `外文原值（外文原值）`**（括号外必须是中文，含汉字；与括号内相同即为错误）。",
          f"共 {len(rows)} 行，与材料一一对应。",
          "两行可能是同一人的不同写法（如中文名与拼音名各一条），**程序不做合并，你也不要合并**，各自独立成行。",
          "`角色名原值` 为空 → 按「回填」规则处理（回填不到写 `未明确`）。",
          "行序/行数照此表，不得增行、删行、换序。",
          "",
          "| 序号 | 演员 | 角色名原值 | 名单出处 | 同条别名注记 |",
          "|---|---|---|---|---|"]
    for r in rows:
        md.append("|%d|%s|%s|%s|%s|" % (r["seq"], r["actor"], r["role"] or "（空）",
                                       r["source"], "、".join(r["alias"]) or ""))
    a.out_md.parent.mkdir(parents=True, exist_ok=True)
    a.out_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    a.out_json.write_text(json.dumps(
        [{"seq": r["seq"], "actor": r["actor"], "role": r["role"], "role_raw": r["role"],
          "source": r["source"], "role_source": r["role_source"], "alias": r["alias"],
          "voice": "配音" in r["actor"], "suspect": False} for r in rows],
        ensure_ascii=False, indent=1), encoding="utf-8")
    n_role = sum(1 for r in rows if r["role"])
    print(f"[roster] {len(rows)} 行（有角色名 {n_role} / 空 {len(rows)-n_role}）"
          f"｜片尾 {sum(1 for r in rows if r['source']=='片尾')} 猫眼 {sum(1 for r in rows if r['source']=='猫眼')}"
          f" → {a.out_md}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
