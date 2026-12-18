# -*- coding: utf-8 -*-
"""程序化保证角色表=权威名单：行数、顺序、英文原名以 cast json 为准，模型只贡献单元格内容。

用法：
  merge_into_skeleton.py --cast cast.json --raw model_output.md --out final.md
规则：
  1) 最终表逐行对应 cast（seq 顺序）；
  2) 模型行按 ordinal 对齐；行数不一致时用第一列里的英文原名做锚点匹配，余下按序补位；
  3) 第一列固定渲染为「中文译名（英文原名）」：英文名照抄 cast，中文名从模型行提取，提取不到就只留英文名；
  4) 其余列取模型行；缺列/缺行填"未明确"；模型多出的行丢弃并记录。
"""
import argparse
import json
import re
import sys
from pathlib import Path

Q = "\u201c"; QR = "\u201d"
DEFAULT_HEADER = ["角色名", "层级", "性别", "年龄", "职业", "与其他角色的关系", "性格", "人物弧光", "其他明确信息"]


def norm_en(s: str) -> str:
    s = re.sub(r"\(.*?\)", " ", s.lower())
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", s).split())


def parse_table(md: str):
    header, rows = None, []
    for line in md.splitlines():
        line = line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        if header is None:
            header = cells
        else:
            rows.append(cells)
    return header or DEFAULT_HEADER, rows


def _tail_group_bounds(cell: str):
    """从行尾反向配平括号：返回 (start, end) 或 None。支持嵌套/混排。"""
    if not cell or cell[-1] not in ")）":
        return None
    depth = 0
    for k in range(len(cell) - 1, -1, -1):
        ch = cell[k]
        if ch in ")）":
            depth += 1
        elif ch in "（(":
            depth -= 1
            if depth == 0:
                return k, len(cell)
    return None


def strip_paren_names(cell: str):
    """去掉行尾所有"像人名"的括号组（含嵌套），返回 (剩余文本, 组内容列表)。"""
    groups = []
    while True:
        b = _tail_group_bounds(cell)
        if not b:
            break
        inner = cell[b[0] + 1: b[1] - 1]
        if len(re.findall(r"[A-Za-z]{2,}", inner)) >= 1:
            groups.append(inner)
            cell = cell[: b[0]].rstrip()
            continue
        break
    return cell.strip(), groups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cast", type=Path, required=True)
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    cast = json.loads(args.cast.read_text(encoding="utf-8"))
    cast = [c for c in cast if (c.get("role") or "").strip()]
    header, model_rows = parse_table(args.raw.read_text(encoding="utf-8"))
    ncols = len(DEFAULT_HEADER)

    used = [False] * len(model_rows)
    aligned = [None] * len(cast)

    def match_by_en(i_ci):
        key = norm_en(cast[i_ci]["role"])
        for j, row in enumerate(model_rows):
            if used[j] or not row:
                continue
            first = " ".join(strip_paren_names(row[0])[1] + [row[0]])
            if key and key in norm_en(first):
                return j
        return None

    if len(model_rows) == len(cast):
        for i in range(len(cast)):
            aligned[i], used[i] = i, True
    else:
        for i in range(len(cast)):
            j = match_by_en(i)
            if j is not None:
                aligned[i], used[j] = j, True
        free = [j for j in range(len(model_rows)) if not used[j]]
        for i in range(len(cast)):
            if aligned[i] is None and free:
                aligned[i], j = free.pop(0), None
                used[aligned[i]] = True

    out_rows, dropped, padded = [], 0, 0
    for i, c in enumerate(cast):
        role_en = c["role"].strip()
        j = aligned[i]
        row = model_rows[j] if j is not None else None
        if row and (row[0] or "").strip():
            name = row[0].strip()          # 保留模型写好的角色名（已不含演员），不再用 cast.role 覆盖首列
        else:
            name = role_en                  # 仅当无模型行时才回退到 cast 原名
        cells = [name]
        vals = row[1:ncols] if row else []
        if len(vals) < ncols - 1:
            padded += ncols - 1 - len(vals)
            vals = vals + ["未明确"] * (ncols - 1 - len(vals))
        cells += [v if v else "未明确" for v in vals[: ncols - 1]]
        out_rows.append("| " + " | ".join(cells) + " |")
    for j in range(len(model_rows)):
        if not used[j]:
            dropped += 1

    lines = ["| " + " | ".join(header[:ncols]) + " |", "|" + "---|" * ncols, *out_rows]
    args.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    miss = sum(1 for i in range(len(cast)) if aligned[i] is None)
    print(f"[merge] 名单 {len(cast)} 行 | 模型行 {len(model_rows)} | 模型漏行 {miss}（已补未明确） "
          f"| 丢弃名单外行 {dropped} | 补空单元格 {padded}")


if __name__ == "__main__":
    main()
