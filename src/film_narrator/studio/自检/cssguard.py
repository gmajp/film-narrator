#!/usr/bin/env python3
"""CSS 结构护栏：
   1) 剥掉注释后若出现 `}` 紧跟逗号 —— 浏览器会静默丢弃其后整条规则（261209 真踩过）；
   2) 同一「X 组」标记重复 —— 说明拼接 CSS 时切片位置算错，留下了重复段。
   用法: python3 cssguard.py 文件…   退出码 0=干净，1=有问题"""
import re, sys
bad = 0
for f in sys.argv[1:]:
    try:
        raw = open(f, encoding="utf-8").read()
    except Exception:
        continue
    code = re.sub(r"/\*.*?\*/", "", raw, flags=re.S)
    m = re.search(r"\}[ \t\n]*,", code)
    if m:
        print("  ✗ %s：「} ,」——该处之后的规则会被浏览器整条丢弃" % f); bad = 1
    tags = re.findall(r"/\* ══ ([A-Z]) 组", raw)
    dup = sorted({t for t in tags if tags.count(t) > 1})
    if dup:
        print("  ✗ %s：分组重复 %s —— 拼接时切片位置算错" % (f, ",".join(dup))); bad = 1
    ob, cb = code.count("{"), code.count("}")
    if ob != cb:
        print("  ✗ %s：花括号不平衡 %d{ / %d}" % (f, ob, cb)); bad = 1
    if not bad:
        print("  ✓ %s：CSS 结构干净（%d 条规则）" % (f, code.count("{")))
sys.exit(bad)
