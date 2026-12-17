#!/usr/bin/env python3
"""静态护栏：图标态按钮必须有可访问名。
   规则：把 <button> 内的 <svg>…</svg> 与 <span class=lbl>…</span> 去掉后若已无文字，
   则该按钮必须带 aria-label 或 title —— 否则窄屏转图标态时读屏只剩"按钮"二字。
   （这类回归浏览器无关、纯静态就能查，不该依赖 Lighthouse 才发现）"""
import re, sys
bad = 0
for f in sys.argv[1:]:
    try: t = open(f, encoding="utf-8").read()
    except Exception: continue
    for m in re.finditer(r"<button\b([^>]*)>(.*?)</button>", t, re.S):
        attrs, inner = m.group(1), m.group(2)
        rest = re.sub(r"<svg\b.*?</svg>", "", inner, flags=re.S)
        rest = re.sub(r"<span class=lbl>.*?</span>", "", rest, flags=re.S)
        rest = re.sub(r"<[^>]+>", "", rest).strip()
        if rest: continue
        if not (re.search(r'aria-label=("|\'?)(?!\s)', attrs) or re.search(r"\btitle=", attrs)):
            ln = t[:m.start()].count("\n") + 1
            print("  ✗ %s:%d 图标按钮无可访问名：%s" % (f, ln, m.group(0)[:70].replace("\n", " ")))
            bad = 1
sys.exit(bad)
