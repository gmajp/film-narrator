#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""[v2] 剪辑表(句子+g区间) + marked剧本(自带 g/t) → 区间全量换算 + 摆放 + 自检标红。
   规则：①区间取 min..max，不再塌成 lo 单点；②秒只从剧本行 t= 取（单表）；
   ③clip=音频时长，区间不够→向镜头尾对齐、同场景内回溯，不无脑右拉；
   ④倒挂/重叠/穿场景/多段锚点/低置信 → 标红进验收清单，不静默改写、不重匹配。
   产出：中间产物/剪辑表_v2.tsv、中间产物/anchors_v2.txt、中间产物/验收清单.md。纯程序，无LLM。"""
import re, wave, hashlib, os as _os
from pathlib import Path
def _repo_root():
    for _a in [Path(__file__).resolve(), *Path(__file__).resolve().parents]:
        if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): return _a
    raise SystemExit("找不到 film-narrator 仓库根")
ROOT=_repo_root(); BASE=ROOT/"src/film_narrator/synthesis"
import sys as _s3;_s3.path.insert(0,str(Path(__file__).resolve().parent))
from profile import load as _pl3
import profile as _pf
PR=_pl3()
SCRIPT=Path(PR["script_marked"])
TAB=_pf.mid_dir()/__import__("os").environ.get("TAB","剪辑表_clean.tsv")
RSV=_pf.mid_dir()/_os.environ.get("RSV","v3_R.tsv")
RMAP={}
if RSV.exists():
    for ln in RSV.read_text(encoding="utf-8").splitlines():
        p=ln.split("\t")
        if len(p)>=4: RMAP[int(p[0])]=(float(p[1]),float(p[2]),p[3])
AUD=_pf.audio_dir()
GAP=PR.get("gap",0.08); FILM_END=float(PR["film_end"])
import os as _os
V=_os.environ.get("VER","v2")
OTAB=_pf.report_fp(V); OANCH=_pf.anchors_fp(V); OCHK=_pf.mid_dir()/("验收清单_%s.md"%V)

# ---- 解析剧本：镜头行(▲) → 场景/子区间/秒包络/文本 ----
LINE=re.compile(r'<!--(?P<meta>[^>]*)-->\s*(?P<txt>.*)')
G=re.compile(r'g=([\d,\-]+)'); T=re.compile(r't=([\d.]+)-([\d.]+)')
T_RE=re.compile(r'(^|[，、])(次年|第二年|翌年|几天后|数天后|几周后|数月后|转眼|不久后|又过了|第二天|当晚|那晚|当天晚上|当天夜里|这天夜里|那天晚上|那天夜里|与此同时|另一边|另一头|同一时间|一天早上|一天夜里|一天晚上|傍晚时分|黄昏)')
CARD=re.compile(r'字卡|字幕浮现|浮现字卡|字样|片名|日期字幕')
DISS=re.compile(r'叠化|渐显|渐隐|淡入|淡出|渐亮|渐暗|化至')
CARD_DELAY, DISS_DELAY = 1.0, 1.5
scenes=[]; lines=[]; scid=0
for ln in SCRIPT.read_text(encoding="utf-8").splitlines():
    h=re.match(r'(\d+)\.场景：(.*)',ln.strip())
    if h: scid=int(h.group(1)); continue
    m=LINE.search(ln)
    if not m: continue
    meta=m.group("meta"); txt=m.group("txt").strip()
    if not txt.startswith("▲"): continue
    gm=G.search(meta); tm=T.search(meta)
    if not gm or not tm: continue
    t1,t2=float(tm.group(1)),float(tm.group(2))
    subs=[]
    for part in gm.group(1).split(","):
        pr=part.split("-"); lo=int(pr[0]); hi=int(pr[-1]); subs.append((lo,hi))
    total=sum(hi-lo+1 for lo,hi in subs)
    enr=[]  # 每个子区间按长度比例分配包络（单段=精确）
    cur=t1
    for lo,hi in subs:
        d=(hi-lo+1)/total*(t2-t1) if total else 0
        enr.append((lo,hi,round(cur,3),round(cur+d,3))); cur+=d
    lines.append({"sc":scid,"subs":subs,"enr":enr,"t":(t1,t2),"txt":txt[2:].strip(),"multi":len(subs)>1})
# 帧号→行
f2l={}
for i,L in enumerate(lines):
    for lo,hi,_,_ in L["enr"]:
        for g in range(lo,hi+1):
            if g not in f2l: f2l[g]=i
sc_first={}
for _i,_L in enumerate(lines): sc_first.setdefault(_L["sc"],_i)
scene_t0={}; scene_t1={}
for L in lines:
    scene_t0.setdefault(L["sc"],L["enr"][0][2]); scene_t1[L["sc"]]=L["enr"][-1][3]
SCENES=sorted(scene_t0)
def scene_of_t(t):
    s=None
    for sc in SCENES:
        if scene_t0[sc]-0.01<=t: s=sc
    return s

# ---- 表 → 每句：区间秒/音频/摆放/标红 ----
def aud_len(sent):
    hh=hashlib.md5(sent.encode()).hexdigest()[:12]
    for ext in ("wav","mp3"):
        p=AUD/f"F_{hh}.{ext}"
        if ext=="wav" and p.exists():
            with wave.open(str(p)) as w: return w.getnframes()/w.getframerate()
        if ext=="mp3" and p.exists(): return len(p.read_bytes())/16000.0  # 粗略兜底
    return None
rows=[]
raw=[l.split("\t") for l in TAB.read_text(encoding="utf-8").read().splitlines() if l.strip()] if False else \
    [l.split("\t") for l in TAB.read_text(encoding="utf-8").splitlines() if l.strip()]
prev_end=0.0; prev_start=0.0; prev_line=-1; cursor=0.0; prev_sc=-1; flags_all=[]
merged=[(p,False) for p in raw if len(p)>=3]
for ri,(rt0,rt1,rq) in sorted(RMAP.items()): merged.append(([str(ri),"【原声】"+rq,"R"],True))
def _k(m):
    try: return int(m[0][0])
    except Exception: return 10**9
merged.sort(key=_k)
for p,is_R in merged:
    if len(p)<3: continue
    try: idx=int(p[0])
    except ValueError: continue
    if is_R:
        rt0,rt1,rq=RMAP[idx]
        start=round(rt0,3); end=round(rt1,3)
        if start<cursor-0.02:
            flags_all.append((idx,"R前置句让位%.2fs"%(cursor-start),rq))  # 台词窗神圣，不回卷
        if end<=start: end=round(start+0.5,3)
        rows.append({"idx":idx,"sent":"【原声】"+rq,"g":"R","tl":rt0,"th":rt1,"L":round(end-start,3),"start":start,"end":end,"Lc":round(end-start,3),"place":"R-原声段","flags":["原声位"],"content":rq,"sc":0})
        cursor=end; prev_start=start; prev_end=end; continue
    sent=p[1].strip(); cell=" ".join(p[2:])
    lowc="低置信" in cell
    jump="@回跳" in cell
    ids=[int(x) for x in re.findall(r'\d+',re.sub(r'低置信|\[|\]|TODO','',cell))]
    if not ids:
        flags_all.append((idx,"绑定无效(无帧号)",sent)); continue
    lo=min(ids); hi=max(ids) if len(ids)>1 else lo
    dur=aud_len(sent)
    if dur is None:
        flags_all.append((idx,"缺TTS",sent)); dur=len(sent)*0.11
    L=round(dur+GAP,3)
    i=f2l.get(lo)
    if i is None:  # 剔帧断点：就近找
        for dlt in range(1,6):
            if lo-dlt in f2l: i=f2l[lo-dlt]; break
            if lo+dlt in f2l: i=f2l[lo+dlt]; break
    if i is None:
        flags_all.append((idx,"帧段在剧本无对应行",sent)); continue
    ln=lines[i]
    seg=[e for e in ln["enr"] if e[0]<=lo<=e[1]] or ln["enr"]
    tl,th=seg[0][2],seg[-1][3]
    if hi>seg[-1][1]: th=max(th,ln["enr"][-1][3])
    D=round(th-tl,3)
    flags=[]
    if ln["multi"]: flags.append("多段区间")
    if lowc: flags.append("低置信")
    # 摆放 v5b：内容优先 + 切点吸附(≤0.6s)。音频不截断、不回退消费同一镜外内容。
    curg="%d-%d"%(lo,hi)
    is_T=bool(T_RE.search(sent))
    if is_T and i>0 and lines[i-1]["sc"]==ln["sc"] and not (CARD.search(ln["txt"]) or DISS.search(ln["txt"])):
        flags.append("T未绑新场首镜")
    if is_T:
        delay = CARD_DELAY if CARD.search(ln["txt"]) else (DISS_DELAY if DISS.search(ln["txt"]) else 0.0)
        if delay>0:
            settle=tl+delay
            start=round(max(cursor, settle-L, scene_t0[ln["sc"]]-2.0),3)
            end=round(start+L,3)
            place="T-尾对齐定场(%.1fs)"%settle
        else:
            start=round(max(tl,cursor),3); end=round(start+L,3); place="T-硬切头对齐"
    else:
        start=round(tl,3)
        if start<prev_end-0.02:
            if prev_end<=th+0.25:
                start=round(prev_end,3)                       # 同镜顺排
            elif jump or start+L<=prev_start+0.02:
                pass                                          # 纯回切，帧不重叠
            else:
                flags.append("重播风险-需回修")                 # 头段与上句尾帧重叠
        end=round(start+L,3)
        if start<prev_start-0.01:
            if jump: flags.append("合法回跳@")
            elif prev_sc==ln["sc"]: flags.append("回切(同场)")
            else: flags.append("倒挂-需回修")
        if 0.08 < th-end <= 0.6:
            end=round(th,3); place="边界吸附"
        else:
            place="音频即切"
    Lc=round(end-start,3)
    if end>scene_t1[ln["sc"]]+0.15: flags.append("穿入下一场")
    r_start,r_end,r_Lc,r_place=start,end,Lc,place
    rows.append({"idx":idx,"sent":sent,"g":curg,"tl":tl,"th":th,"L":L,"start":r_start,"end":r_end,"Lc":r_Lc,"place":r_place,"flags":flags,"content":ln["txt"][:30],"sc":ln["sc"]})
    cursor=r_end; prev_start=r_start; prev_end=r_end; prev_line=i; prev_sc=ln["sc"]

# ---- 输出 ----
with open(OTAB,"w",encoding="utf-8") as f:
    f.write("序号\t句子\tg区间\t区间秒\tclip起\tclip长\t摆放\t场景\t标红\t区间内容引用\n")
    for r in rows:
        f.write("%d\t%s\tg=%s\t%.2f-%.2f\t%.3f\t%.3f(音%.3f)\t%s\t%d\t%s\t%s\n"%(r["idx"],r["sent"],r["g"],r["tl"],r["th"],r["start"],r["Lc"],r["L"],r["place"],r["sc"],";".join(r["flags"]) or "",r["content"]))
with open(OANCH,"w",encoding="utf-8") as f:
    for r in rows: f.write("【t:%.3f|d:%.3f%s%s】%s\n"%(r["start"],r["Lc"],"|f:1" if "合法回跳@" in r["flags"] else "","|r:1" if "原声位" in r["flags"] else "",r["sent"]))
from collections import Counter
cnt=Counter()
for r in rows:
    for fl in r["flags"]: cnt[fl.split("(")[0]]+=1
    if r["place"]=="右拉出区间": cnt["右拉出区间"]+=1
n=len(rows)
with open(OCHK,"w",encoding="utf-8") as f:
    f.write("# 剪辑表 v2 验收清单（%d句，纯程序自检，未渲染）\n\n"%n)
    f.write("总览：共句 %d｜标红句 %d｜区间内摆放 %d｜尾对齐 %d｜右拉 %d\n\n"%(
        n,sum(1 for r in rows if r["flags"] or r["place"]=="右拉出区间"),
        sum(1 for r in rows if r["place"]=="区间内"),
        sum(1 for r in rows if r["place"].startswith("尾对齐")),
        sum(1 for r in rows if r["place"]=="右拉出区间")))
    f.write("| 问题 | 句数 |\n|---|---|\n"+"".join("| %s | %d |\n"%(k,v) for k,v in cnt.most_common())+"\n")
    f.write("## 明细（前80条标红）\n\n| 序号 | 句子 | 摆放 | 标红 | 区间内容 |\n|---|---|---|---|---|\n")
    c=0
    for r in rows:
        if r["flags"] or r["place"]=="右拉出区间":
            f.write("| %d | %s | %s | %s | %s |\n"%(r["idx"],r["sent"][:18],r["place"],";".join(r["flags"]),r["content"]))
            c+=1
            if c>=80: break
print("句 %d | 标红 %d | 重叠 %d 倒挂 %d"%(n,sum(1 for r in rows if r["flags"]),cnt["与上句重叠"],cnt["倒挂"]))
print(cnt.most_common())
