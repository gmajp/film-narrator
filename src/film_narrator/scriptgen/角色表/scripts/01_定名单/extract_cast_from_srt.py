#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""片尾"角色—表演者"对应表：一次大模型整理（唯一路径，不做程序侧重建）。

输入可以是整片 OCR（前面对白字幕、后面片尾演职员表），也可以只是片尾 OCR。
整理规则即下方 RULES 原文；程序只额外规定"用 markdown 表格输出"，便于解析成
cast.txt / cast.json 供角色表与覆盖率对账使用。

  --out          cast.txt   每行「角色 表演者」（纯声音角色写成「角色 配音：演员」）
  --json-out     cast.json  [{seq, role, actor, voice, suspect}]
  --table-out    cast.md    模型原表留档，便于人工核
"""
from __future__ import annotations
import argparse, json, os, re, sys, time
import requests

API_BASE = os.environ.get("LLM_API_BASE") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
API_KEY = os.environ.get("LLM_API_KEY", "")
DEFAULT_MODEL = "qwen3.7-flash"

RULES = """请根据我提供的电影OCR文本，整理一份“片尾角色—表演者对应表”。本表用于 AI 视频理解与剧本生成，只关心片中剧情角色是否齐全，不关心演职人员贡献。
输入可能是整片OCR结果（前面大部分是对白字幕，后面是片尾演职员表），也可能只是片尾OCR结果。
要求：
1. 若输入是整片OCR，先定位片尾演职员表部分，仅整理该部分中的表演类条目；前面对白字幕中的角色名和对白不纳入表格。
2. 若输入仅为片尾OCR，直接整理片尾演职员表中的表演类条目。
3. 仅整理能对应到“片中剧情角色”的表演类条目，包括：演员、配音演员、旁白、电视/广播/录音带/电话中的声音角色等。只收录片中剧情角色，包括有名字角色、无名角色、群体角色、仅声音出现的角色、旁白角色、广告/广播/录音带/电话声音角色等。
4. 以下非剧情角色或非表演类条目不纳入表格：替身、照片替身、特技替身、特技协调、特技表演者、特技替身演员等。即使它们出现在片尾表演类名单中，也不收录。
5. 片尾演职员表中出现的每一个片中剧情角色都要有对应，包括有名字角色、无名角色、群体角色、仅声音出现的角色、旁白角色、广告/广播/录音带声音角色；声音角色无论列在配音表还是演员表中，都要纳入，只需该角色能被归纳进来。
6. 输出表格列：序号、角色名、表演者/配音者。一般角色在“表演者/配音者”栏写表演者姓名；仅声音出镜的角色，在该栏写“配音：表演者姓名”。
7. 遇到OCR错字、拼写混乱、姓名粘连，按正确拼写和规范姓名校正后列入；校正后仍无法确定的，在对应单元格内标注“疑似”。
8.片尾表中相邻或邻近的条目，若角色名高度相似且表演者名也高度相似（包括拼写差异、字符混淆、姓名粘连、空格或大小写差异等OCR变体），应判定为同一角色的OCR重复提取或提取错误，合并为一条，并选用更规范、更完整的角色名和表演者名，不得拆成两个角色。
9. 仅依据片尾演职员表整理，片尾未出现的角色不列入。
完成后自查：片尾演职员表中所有片中剧情角色（尤其仅声音角色）是否都已落入表中；替身、特技替身、照片替身、特技协调、特技表演者等非剧情条目是否已排除。"""

ADDENDUM = """

补充材料（与片尾演职员表**同级权威**，用于拼写校正与补漏，不是影评/百科）：
{ref_block}

使用规则（在你已完成的 9 条之上叠加，不改变 9 条的取舍口径）：
9a. 拼写校正：片尾 OCR 的角色名/人名若与参考名单指同一角色（拼写差异、字符混淆、姓名粘连、
    空格或大小写差异），一律采用**参考名单里的规范写法**落表；仍无法确定对应关系时保留片尾原样并标"疑似"。
9b. 补漏：参考名单里有、而片尾 OCR 因画质/漏采没出现的**剧情角色**（含 uncredited、纯声音角色），
    按参考名单顺序补在表尾，同样计入序号；除此之外不得从任何其它来源（含你自己的知识、百科、影评）加人。
9c. 去重：同一角色在片尾与参考名单里以两种写法出现时只保留一条；一名演员在片尾不同行对应
    两个不同角色名时，若参考名单只记了一个，按"OCR 重拍/错字"处理，合并为参考名单那一条。
9d. 可在表格之后另起一行以「> 校正：」开头，简述你做了哪些拼写校正与补漏（程序只解析表格行）。
"""

FORMAT = """

输出格式（只输出这一个 markdown 表格，不要任何解释文字、不要代码围栏）：

| 序号 | 角色名 | 表演者/配音者 |
|---|---|---|
| 1 | … | … |
"""


def render_cast_ref(path):
    """把猫眼 json 里的演员条目渲染成参考名单块：角色外文原名 | 演员（中/外）。"""
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"  参考名单读取失败：{exc}")
        return ""
    rows = d.get("cast") if isinstance(d, dict) else d
    lines = []
    for c in rows or []:
        if (c.get("kind") or "") not in ("演员", "主演"):
            continue
        role = (c.get("role") or "").strip()
        who = " ".join(x for x in (c.get("person", ""), c.get("foreign", "")) if x)
        if role and who:
            lines.append(f"{role} | {who}")
    return "\n".join(lines)


def load_srt(path):
    raw = open(path, encoding="utf-8-sig").read()
    rows = []
    for b in re.split(r"\n\s*\n", raw):
        L = [x.strip() for x in b.strip().splitlines() if x.strip()]
        ti = next((i for i, x in enumerate(L) if "-->" in x), None)
        if ti is None:
            continue
        a, bb = [y.strip() for y in L[ti].split("-->")][:2]

        def f(x):
            return int(x[:2]) * 3600 + int(x[3:5]) * 60 + float(x[6:].replace(",", "."))
        rows.append((f(a), f(bb), " ".join(L[ti + 1:])))
    rows.sort()
    return rows


def read_plain(path):
    return [ln.strip() for ln in open(path, encoding="utf-8-sig").read().splitlines() if ln.strip()]


def call_once(prompt, model):
    body = dict(model=model, messages=[dict(role="user", content=prompt)], temperature=0, max_tokens=8000)
    r = requests.post(API_BASE.rstrip("/") + "/chat/completions",
                      headers=dict(Authorization="Bearer " + API_KEY), json=body, timeout=(15, 300))
    if r.status_code != 200:
        raise RuntimeError(str(r.status_code) + " " + r.text[:300])
    return r.json()["choices"][0]["message"]["content"]


def call_llm(prompt, model, attempts=4):
    last = None
    for i in range(attempts):
        t0 = time.time()
        try:
            txt = call_once(prompt, model)
            print("  [cast-llm] attempt %d 用时 %.0fs" % (i + 1, time.time() - t0), flush=True)
            return txt
        except Exception as exc:
            last = exc
            wait = min(5 * (2 ** i), 60)
            print("  [cast-llm] attempt %d 失败(%s)，%ds 后重试" % (i + 1, type(exc).__name__, wait), flush=True)
            time.sleep(wait)
    raise RuntimeError("cast LLM 调用失败: " + str(last))


def load_maoyan_rows(path):
    """参考名单 → [{role, actor}]：角色名取外文原名，演员名优先拉丁写法。"""
    try:
        d = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"  参考名单读取失败：{exc}")
        return []
    out = []
    for c in d.get("cast") or []:
        if (c.get("kind") or "") not in ("演员", "主演"):
            continue
        role = re.sub(r"\(as [^)]*\)", "", c.get("role") or "", flags=re.I).strip()
        actor = (c.get("foreign") or "").strip() or (c.get("person") or "").strip()
        if role and actor:
            out.append({"role": role, "actor": actor})
    return out


def parse_table(md):
    out = []
    for ln in md.splitlines():
        t = ln.strip()
        if not t.startswith("|") or set(t) <= set("|-: "):
            continue
        cells = [c.strip() for c in t.strip("|").split("|")]
        if len(cells) < 3 or not re.fullmatch(r"\d+", cells[0]) or not cells[1]:
            continue
        role, who = cells[1], cells[2]
        role = re.sub(r"\(as [^)]*\)", "", role, flags=re.I).strip()      # 演员别名注记不进角色名
        voice = who.startswith("配音")
        clean = lambda x: re.sub(r"[（(]疑似[)）]", "", x).strip()
        out.append({"seq": int(cells[0]), "role": clean(role), "actor": clean(re.sub(r"^配音[:：]\\s*", "", who)),
                    "voice": voice, "suspect": "疑似" in role or "疑似" in who})
    return out


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--srt", help="字幕/OCR 的 srt 文件")
    src.add_argument("--text", help="纯文本 OCR（每行一条）")
    ap.add_argument("--tail-minutes", type=int, default=10, help="srt 只取最后 N 分钟（0=整片不截窗）")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--out")
    ap.add_argument("--json-out")
    ap.add_argument("--table-out")
    ap.add_argument("--cast-ref", default=None, help="同级权威参考名单（如猫眼 fetch_maoyan 的 json），用于拼写校正与补漏")
    ap.add_argument("--dry-run", action="store_true", help="只看规模，不调模型")
    a = ap.parse_args()
    if not a.dry_run and not API_KEY:
        sys.exit("请设置 LLM_API_KEY（大模型密钥）")

    if a.srt:
        rows = load_srt(a.srt)
        if a.tail_minutes > 0:
            cut = rows[-1][0] - a.tail_minutes * 60
            rows = [r for r in rows if r[0] >= cut]
        block = "\n".join(f"{i + 1}: {t}" for i, (_, _, t) in enumerate(rows))
        print(f"输入：srt {'最后 %d 分钟' % a.tail_minutes if a.tail_minutes else '整片'}，{len(rows)} 条")
    else:
        lines = read_plain(a.text)
        block = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(lines))
        print(f"输入：纯文本 {len(lines)} 行")

    ref_block = ""
    if a.cast_ref:
        ref_block = render_cast_ref(a.cast_ref)
        if not ref_block:
            print(f"  警告：{a.cast_ref} 未解析出可参考条目，忽略参考名单")
    prompt = RULES + (ADDENDUM.format(ref_block=ref_block) if ref_block else "") + FORMAT + "\nOCR 文本：\n" + block
    print(f"送入 {len(block)} 字符，提示词合计 {len(prompt)} 字符")
    if a.dry_run:
        return 0

    t0 = time.time()
    md = call_llm(prompt, a.model)
    md = re.sub(r"^```(?:markdown|md)?\\s*|\\s*```$", "", md.strip(), flags=re.M).strip()
    entries = parse_table(md)
    print(f"结果：{len(entries)} 条（纯声音 {sum(1 for e in entries if e['voice'])} 条、"
          f"疑似 {sum(1 for e in entries if e['suspect'])} 条），用时 {time.time() - t0:.0f}s")
    if not entries:
        if not a.cast_ref:
            sys.exit("模型未产出可解析的表格，且无同级参考名单可用：" + md[:200])
        rows = load_maoyan_rows(a.cast_ref)
        if not rows:
            sys.exit(f"模型未产出表格，参考名单也没有演员条目：{a.cast_ref}")
        entries = [{"seq": i + 1, "role": r["role"], "actor": r["actor"],
                    "voice": False, "suspect": False, "source": "maoyan"}
                   for i, r in enumerate(rows)]
        print(f"片尾未采到演员表段 → 直接采用同级参考名单（猫眼）作为权威表："
              f"{len(entries)} 条（名单来源：猫眼演职员表）")

    if a.table_out:
        open(a.table_out, "w", encoding="utf-8").write(md + "\n")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            for e in entries:
                who = e["actor"] if not e["voice"] or e["actor"].startswith("配音") else f"配音：{e['actor']}"
                f.write(f"{e['role']} {who}\n".strip() + "\n")
    if a.json_out:
        json.dump(entries, open(a.json_out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if a.table_out:
        note = ("\n\n> 名单来源：猫眼演职员表（片尾 OCR 未采到演员表段）\n"
                if any(e.get("source") == "maoyan" for e in entries) else "")
        open(a.table_out, "a", encoding="utf-8").write(note)
    for e in entries:
        print(f"  {e['seq']:>3} {e['role'][:34]:34s} {e['actor'] if not e['voice'] or e['actor'].startswith('配音') else '配音：' + e['actor']}"
              + ("　〔疑似〕" if e["suspect"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
