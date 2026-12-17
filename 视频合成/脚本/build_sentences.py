#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[v23] 分场+原片混排稿 → 中间产物/v23_lines.tsv, v23_R.tsv
   【场景N｜..】→ 当前场号；解说：X → N句；【原片】<说话人: "英文"> → 按句拆分配剧本unit行(说话人加权)
   再用台词本fused收紧秒点，整条引语取首尾跨度为一段原声。"""
import re,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from profile import load
import profile as _pf
PR=load();BASE=Path(__file__).resolve().parent.parent;VER=PR["ver"]
DRAFT=Path(PR["draft"]).read_text(encoding="utf-8").splitlines()
SCRIPT=Path(PR["script_marked"]).read_text(encoding="utf-8")
_fp=Path(PR["fused"])
if not _fp.exists():
    print("⚠ 台词本fused不存在(%s)，句点降级用剧本窗口"%_fp); FUSED=""
else: FUSED=_fp.read_text(encoding="utf-8")
def ne(s): return _pf.norm(s)          # 紧凑键：全等/包含匹配
def toks(s): return _pf.toks(s)        # 词集：拉丁词 + 中文二元组（旧版按空格切词，华语片恒为 0）
SL=[]
for ln in SCRIPT.splitlines():
    if "unit_id=" not in ln: continue
    m=re.search(r't=([\d.]+)-([\d.]+)-->([^:：]+)[:：]\s*"([^"]*)"(?:（([^）]*)）)?',ln)
    if m: SL.append((float(m.group(1)),float(m.group(2)),m.group(3).strip(),ne(m.group(4)),(m.group(5) or m.group(4)).strip()))
FL=[(float(a),float(b),ne(t)) for a,b,t in re.findall(r'\[(\d+\.\d+)-(\d+\.\d+)\][^\n]*? ([^\n]+)',FUSED)]
def resolve_chunk(c,exp):
    q=ne(c); cands=[]
    for t0,t1,s,e,cn in SL:
        if not e: continue
        if q==e or (len(q)>=10 and len(e)>=10 and (q in e or e in q)): cands.append((1.0,t0,t1,cn,s))
        else:
            ov=_pf.sim(q,e)             # 词集相似度（含中文二元组）
            if ov>=0.6: cands.append((ov,t0,t1,cn,s))
    sc=None
    if cands:
        cands.sort(key=lambda c:(-c[0],abs(c[1]-exp)))
        sc=cands[0]
    # fused refine
    qe=toks(c); fb=None
    for t0,t1,ft in FL:
        if t1<exp-8: continue
        if qe and len(qe&toks(ft))/max(1,len(qe|toks(ft)))>=0.6:
            d=abs(t0-(sc[1] if sc else exp))
            if fb is None or d<fb[0]: fb=(d,t0,t1)
    cn=sc[3] if sc else ""
    if fb: return (fb[1],fb[2],cn)
    if sc: return (sc[1],sc[2],cn)
    return None 
out_n=[];out_r=[];idx=0;sc_id=0;exp=0.0;unres=[]
for raw in DRAFT:
    ln=raw.strip()
    if not ln: continue
    m=re.match(r'^【场景(\d+)｜',ln)
    if m: sc_id=int(m.group(1)); continue
    if ln.startswith("解说："):
        idx+=1; out_n.append((idx,sc_id,"N",ln[3:].strip())); continue
    m=re.match(r'^【原片】<([^:：<]+)[:：]\s*"([^"]+)">',ln)
    if m:
        spk,en=m.group(1).strip(),m.group(2).strip()
        raw=[x for x in re.split(r'(?<=[.?!])\s+',en) if x.strip()]
        parts=[]
        for x in raw:
            if parts and len([w for w in _pf.norm_ws(x).split() if len(w)>2])<2: parts[-1]=parts[-1]+" "+x   # 必须用保空格键：紧凑键无空格会把整句误判成碎片
            else: parts.append(x)
        ts=[]
        for p in parts:
            r=resolve_chunk(p,exp)
            if r is None: unres.append(p)
            else: ts.append(r)
        if not ts: continue
        T0,T1=round(min(a for a,b,c in ts)-0.2,3),round(max(b for a,b,c in ts)+0.35,3)
        seen=[];cns=[]
        for _,_,cn in ts:
            if cn and cn not in seen: seen.append(cn); cns.append(cn)
        txt="；".join(cns) if cns else en[:50]
        idx+=1; out_r.append((idx,T0,T1,txt[:60]))
        exp=max(exp,T1)
        continue
    print("??跳过:",ln[:40],file=sys.stderr)
if unres:
    print("!!未解析:",unres,file=sys.stderr); sys.exit(1)
with open(_pf.lines_fp(VER),"w",encoding="utf-8") as f:
    for i,sc,_,s in out_n: f.write("%d\t%d\tN\t%s\n"%(i,sc,s))
with open(_pf.r_fp(VER),"w",encoding="utf-8") as f:
    for i,t0,t1,cn in out_r: f.write("%d\t%.3f\t%.3f\t%s\n"%(i,t0,t1,cn))
print("N句 %d ｜ R段 %d ｜ 总行 %d"%(len(out_n),len(out_r),idx))
for i,t0,t1,cn in out_r: print("R%3d %8.2f-%8.2f %s"%(i,t0,t1,cn[:44]))
