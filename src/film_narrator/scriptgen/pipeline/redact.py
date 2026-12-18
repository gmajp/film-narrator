#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""redact.py — 文本侧「脱敏 <-> 还原」（确定性，标准库 only）。

要解决的问题
------------
剧情记录（plot / raw_plot_combined.txt）里有敏感专有名词（现实政治人物 / 政权 / 机构 /
敏感历史事件 / 案件名等），喂给下游模型时被网关绿网在【推理之前】判违规、整请求拒收
（HTTP 400 / data_inspection_failed）。
`plot_prompt.md` 里那段「风控安全转写」是让模型自己改写——概率性，会漏词。
本工具是确定性的：只要词在你的词表里，就一定换成中性代号再过模型，拿到输出后本地还原。

原理（业内叫 reversible pseudonymization / tokenization，PII 脱敏的标准做法）
  mask:   敏感词 --(词表)--> 中性代号 [[类别_序号]]     送模型前
  call:   代号版剧情 --> 下游模型 --> 代号版输出
  unmask: 代号版输出 --(本地映射)--> 真实词输出         还原只在本机做，不外发

代号默认是成对数学括号，正常中文剧情几乎不会出现、LLM 会原样保留、且本身零敏感。

用法
  python3 redact.py stats   plot.txt     -d terms.json                # 先看命中哪些词
  python3 redact.py mask    plot.txt     -d terms.json -o plot.mask.txt -m plot.map.json
  python3 redact.py check   plot.mask.txt -d terms.json                # 残留应为 0 再送模型
  ... 把 plot.mask.txt 送下游模型，返回存成 out.mask.txt ...
  python3 redact.py unmask  out.mask.txt -m plot.map.json -o 解说稿_真实.txt

词表格式（二选一）
  terms.json:  {"人物":["张三"], "政权":["…"], "机构":["…"], "事件":["…"], "敏感":["…"]}
  terms.txt :  一行一词，# 注释；可写 "类别=词"，不写类别默认「敏感」

红线
  - map 文件 = 还原密钥，留本机 projects/，不入库不外发。
  - 只换词表里列出的词；露骨动作描写靠模型改写(prompt)兜，不靠代号。
  - 词表越全越安全，漏的词不会被脱敏——用 check 验证。
"""
import argparse, json, pathlib, re, sys, time

OPEN, CLOSE = "\u27e6", "\u27e7"      # ⟦ ⟧ 成对代号定界符
TOK_RE = re.compile(re.escape(OPEN) + r"([^" + re.escape(OPEN) + re.escape(CLOSE) + r"]+)" + re.escape(CLOSE))


# ---------------- 词表 ----------------
def load_terms(path):
    """返回 [(term, category), ...] 去重保序。"""
    p = pathlib.Path(path)
    if not p.is_file():
        sys.exit(f"词表不存在：{p}（先做一个：见文件头「词表格式」）")
    pairs, seen = [], set()
    if p.suffix.lower() == ".json":
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            sys.exit("terms.json 顶层应为 {类别:[词, …]}")
        for cat, words in doc.items():
            for w in words:
                w = str(w).strip()
                if w and w not in seen:
                    seen.add(w); pairs.append((w, str(cat)))
    else:
        for ln in p.read_text(encoding="utf-8").splitlines():
            ln = ln.split("#", 1)[0].strip()
            if not ln:
                continue
            cat, w = ("敏感", ln)
            if "=" in ln:
                cat, w = ln.split("=", 1); cat, w = cat.strip(), w.strip()
            if w and w not in seen:
                seen.add(w); pairs.append((w, cat))
    if not pairs:
        sys.exit("词表为空，没什么可脱敏")
    return pairs


def build_pattern(pairs):
    """长词优先的单趟正则：避免短词把长词截胡。"""
    by_word = {}
    for w, c in pairs:
        by_word.setdefault(w, c)
    alt = "|".join(re.escape(w) for w in sorted(by_word, key=len, reverse=True))
    return re.compile(alt), by_word


def make_tokens(pairs):
    """每个词分配稳定代号，序号按该类别内出现顺序。"""
    _, by_word = build_pattern(pairs)
    counters, term2tok, tok2term = {}, {}, {}
    for w, c in pairs:
        c = by_word[w]
        if w in term2tok:
            continue
        counters[c] = counters.get(c, 0) + 1
        tok = "%s%s_%d%s" % (OPEN, c, counters[c], CLOSE)
        term2tok[w] = tok; tok2term[tok] = w
    return term2tok, tok2term


# ---------------- mask / unmask ----------------
def mask(text, pairs):
    if OPEN in text or CLOSE in text:
        sys.exit("输入已含代号定界符，会破坏还原——先去掉或改 OPEN/CLOSE")
    pat, _ = build_pattern(pairs)
    term2tok, tok2term = make_tokens(pairs)
    counts = {}
    def repl(m):
        w = m.group(0); counts[w] = counts.get(w, 0) + 1
        return term2tok[w]
    out = pat.sub(repl, text)
    mapping = {w: term2tok[w] for w in counts}
    return out, mapping, tok2term, counts


def unmask(text, tok2term):
    missing = []
    def repl(m):
        tok = m.group(0)
        if tok in tok2term:
            return tok2term[tok]
        missing.append(tok)
        return tok
    out = TOK_RE.sub(repl, text)
    return out, missing


def residual_hits(text, pairs):
    pat, _ = build_pattern(pairs)
    hits = {}
    for m in pat.finditer(text):
        hits[m.group(0)] = hits.get(m.group(0), 0) + 1
    return hits


# ---------------- CLI ----------------
def _w(path, content):
    p = pathlib.Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def cmd_mask(a):
    pairs = load_terms(a.dict)
    text = pathlib.Path(a.inp).read_text(encoding="utf-8")
    out, mapping, tok2term, counts = mask(text, pairs)
    _w(a.out, out)
    _w(a.map, json.dumps({
        "_note": "还原映射，留本机勿外发", "_created": time.strftime("%F %T"),
        "by_token": tok2term, "term_to_token": mapping,
    }, ensure_ascii=False, indent=1))
    left = residual_hits(out, pairs)
    print("[mask] 命中 %d 处 / %d 个敏感词 -> %s" % (sum(counts.values()), len(counts), a.out))
    print("       映射 %d 条 -> %s" % (len(mapping), a.map))
    if left:
        print("[warn] masked 里仍残留敏感词（不该发生）：%s" % list(left)[:10])


def cmd_unmask(a):
    doc = json.loads(pathlib.Path(a.map).read_text(encoding="utf-8"))
    tok2term = doc.get("by_token") or {}
    if not tok2term:
        tok2term = {v: k for k, v in doc.get("term_to_token", {}).items()}
    text = pathlib.Path(a.inp).read_text(encoding="utf-8")
    out, missing = unmask(text, tok2term)
    _w(a.out, out)
    n = len(TOK_RE.findall(text))
    print("[unmask] 还原 %d/%d 个代号 -> %s" % (n - len(missing), n, a.out))
    if missing:
        print("[warn] %d 个代号不在映射表里（模型改写或凭空生成），已原样保留：%s"
              % (len(missing), sorted(set(missing))[:10]))
        print("       这些点需人工核对，别让代号漏进成片字幕。")


def cmd_check(a):
    pairs = load_terms(a.dict)
    text = pathlib.Path(a.inp).read_text(encoding="utf-8")
    left = residual_hits(text, pairs)
    if not left:
        print("[check] OK %s 无词表敏感词残留，可送模型" % a.inp)
    else:
        print("[check] 仍残留 %d 处：%s" % (sum(left.values()), left))
        sys.exit(1)


def cmd_stats(a):
    pairs = load_terms(a.dict)
    text = pathlib.Path(a.inp).read_text(encoding="utf-8")
    hits = residual_hits(text, pairs)
    if not hits:
        print("[stats] 词表没有一个词命中这份文本——词表可能不对片，或这份本来就干净")
        return
    for w, c in sorted(hits.items(), key=lambda x: -x[1]):
        print("  %4dx  %s" % (c, w))
    print("[stats] 合计 %d 处 / %d 词（这些是脱敏目标；没列进词表的风险词得你自己补）"
          % (sum(hits.values()), len(hits)))


def main():
    p = argparse.ArgumentParser(description="剧情文本确定性脱敏<->还原（详见文件头）")
    sp = p.add_subparsers(dest="cmd", required=True)

    pm = sp.add_parser("mask", help="送模型前：敏感词->中性代号")
    pm.add_argument("inp"); pm.add_argument("-d", "--dict", required=True, help="词表 json/txt")
    pm.add_argument("-o", "--out", required=True); pm.add_argument("-m", "--map", required=True)
    pm.set_defaults(fn=cmd_mask)

    pu = sp.add_parser("unmask", help="拿模型输出后：中性代号->敏感词")
    pu.add_argument("inp"); pu.add_argument("-m", "--map", required=True); pu.add_argument("-o", "--out", required=True)
    pu.set_defaults(fn=cmd_unmask)

    pc = sp.add_parser("check", help="校验 masked 稿残留敏感词=0")
    pc.add_argument("inp"); pc.add_argument("-d", "--dict", required=True)
    pc.set_defaults(fn=cmd_check)

    ps = sp.add_parser("stats", help="统计词表命中，用来攒词表")
    ps.add_argument("inp"); ps.add_argument("-d", "--dict", required=True)
    ps.set_defaults(fn=cmd_stats)

    a = p.parse_args(); a.fn(a)


if __name__ == "__main__":
    main()
