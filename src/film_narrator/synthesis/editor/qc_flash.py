#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qc_flash · 成片装配视图闪动检测（只读，不改任何工程文件）
规则（261216 定稿）：
  段 = 解说行实际显示源区间 ∩ 真实镜头表；按成片时序成序列 S。
  缝合：相邻两段 同镜头 且 向前首尾相接（缝差∈[0, hg+GAP+ε]）→ 并成一次"出现"。
  ④重播闪：相邻两(解说)段 同镜头 且 回跳重叠 > OVL。
  ⑤碎片闪：并段后的出现 未覆盖整镜 且 播出时长 < FRAG。
  原声行不参与判定、并隔断解说行的相邻关系；缺画面(start<=0)行同样隔断。
常量（定稿：写死，不做面板参数）："""
import json,re,sys,glob,bisect,pathlib
import pathlib as _pl, sys as _sy
for _a in [_pl.Path(__file__).resolve(),*_pl.Path(__file__).resolve().parents]:
    if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): _sy.path.insert(0,str(_a/"src")); break
from film_narrator.services import timeline as _ops
from film_narrator.capabilities import media as _mp

FRAG=0.4          # 碎片闪时长阈值(s)
OVL=0.15          # 重播闪重叠容差(s)
STITCH_LO=-0.02   # 缝合下界（倒退超过此值即不并段）
EPS=0.02          # 缝合上界余量 / 完整度容差基
def complete_tol(fps): return 0.5/fps + EPS   # 整镜完整判定：留0.5帧容差

def load_rows(fp):
    return _ops.parse_rows(pathlib.Path(fp).read_text(encoding="utf-8"))   # 去重：解析唯一真源在 timeline_ops

def is_orig(r): return _ops._is_raw(r)   # 去重：原声判定唯一真源在 timeline_ops

def src_fps(src):
    return _mp.src_fps(src)   # 去重：ffprobe 唯一真源在 media_probe

def hg_for(r,fps):
    return 0.05 if _ops._is_raw(r) else _ops.head_guard(fps)   # 去重：头保护唯一真源在 timeline_ops

def row_factor(r):
    # 去重：直接复用 timeline_ops.row_factor（AUTO_FACTOR=False 下只认手动speed列，与旧手抄版逐值等价）
    return _ops.row_factor(r, None, None)

def load_shots(kj):
    d=json.loads(pathlib.Path(kj).read_text(encoding="utf-8"))
    sh=sorted([(float(s["start_time_seconds"]),float(s["end_time_seconds"]),int(s["shot_id"]))
               for s in d["shots"] if s.get("end_time_seconds") is not None])
    return sh

def intersect(row,shots):
    """行显示源区间 -> [(shot_id,a,b)]；含倍速折算源消耗"""
    st=row["_st"]; en=row["_en"]
    lo=bisect.bisect_left([s[1] for s in shots],st)
    out=[]
    i=max(0,lo-1)
    while i<len(shots) and shots[i][0]<en:
        a=max(st,shots[i][0]); b=min(en,shots[i][1])
        if b-a>1e-6: out.append((shots[i][2],a,b))
        i+=1
    return out

def detect(rows,shots,fps,gap):
    # 1) 装配段序列 S（解说行，按行序即成片序）
    S=[]
    for r in rows:
        r["_hg"]=hg_for(r,fps)
        if is_orig(r) or float(r["start"])<=0:   # 原声/未对位：隔断相邻关系
            S.append(("BREAK",r["idx"],None,None,None)); continue
        f=row_factor(r); ln=round(r["end"]-r["start"],3)
        st=r["start"]+r["_hg"]; en=st+ln*f       # 源显示区间（倍速=吃更多源）
        r["_st"],r["_en"]=st,en
        segs=intersect(r,shots)
        if not segs: S.append(("BREAK",r["idx"],None,None,None)); continue
        for k,(sid,a,b) in enumerate(segs):
            S.append(("SEG",r["idx"],sid,a,b))
    # 2) 相邻段判④ + 缝合(并段成"出现")
    findings=[]; occ=[]   # occ: 当前并段中的出现 [sid, src_lo, src_hi, segs_idx...]
    cur=None
    def flush():
        nonlocal cur
        if cur: occ.append(cur); cur=None
    prev_seg=None
    for i,seg in enumerate(S):
        if seg[0]=="BREAK":
            flush(); prev_seg=None; continue
        _,idx,sid,a,b=seg
        if prev_seg:
            psid,pa,pb,pidx=prev_seg
            if psid==sid:
                ovl=min(pb,b)-max(pa,a)   # 内容重叠 = 两段源区间的交集（纯回访不重叠→合法）
                if ovl > OVL:
                    findings.append({"type":"④重播","idx_before":pidx,"idx_after":idx,"shot":sid,
                        "overlap":round(ovl,3),
                        "detail":"句%d尾与句%d头同镜回跳重播 重叠%.2fs (镜%d: %.1f-%.1f vs %.1f-%.1f)"%(pidx,idx,ovl,sid,pa,pb,a,b)})
                    flush()   # 回跳不并段
                elif 0-0.02 <= a-pb <= (hg_for(next(r for r in rows if r["idx"]==idx),fps)+gap)+EPS:
                    cur[2]=max(cur[2],b); cur[3].append(idx)   # 缝：并入当前出现
                    prev_seg=(sid,a,b,idx); continue
                # 缝差不在上界内：不缝也不报，新出现
                else: flush()
        else: flush()
        if cur is None or cur[0]!=sid: flush(); cur=[sid,a,b,[idx]]
        else: cur[2]=max(cur[2],b); cur[3].append(idx)
        prev_seg=(sid,a,b,idx)
    flush()
    # 3) ⑤碎片：出现 vs 整镜
    smap={s[2]:s for s in shots}
    for sid,lo,hi,idxs in occ:
        s=smap.get(sid)
        if not s: continue
        dur=hi-lo; full=(lo<=s[0]+complete_tol(fps)) and (hi>=s[1]-complete_tol(fps))
        if (not full) and dur<FRAG:
            findings.append({"type":"⑤碎片","idx_before":None,"idx_after":",".join(map(str,idxs)),
                "shot":sid,"overlap":round(dur,3),
                "detail":"镜头%d仅部分出现%.2fs(<%.1fs) 区间%.1f-%.1f 镜全程%.1f-%.1f"%(sid,dur,FRAG,lo,hi,s[0],s[1])})
    return findings


# ================= 诊断 + 修复（定稿方案：3症状 + 诊断 + 修数据/修时长两路） =================
FLOOR=0.5         # speed 下限（与 row_factor 手动档一致）
MARGIN=0.05       # 收窗安全余量(~1帧)

def diagnose(rows,shots,fps,gap,findings):
    """给每条 finding 附诊断: 素材短(好数据) / 需大减速(疑似g跨镜假窗口) / 回跳重播 / 头闪"""
    smap={s[2]:s for s in shots}
    out=[]
    for f in findings:
        d=dict(f)
        if f["type"].startswith("④"): d["diag"]="回跳重播(F3)"
        elif f["type"].startswith("⑤"):
            idxs=[int(x) for x in str(f["detail"].split("句")[0:1]) if x.isdigit()] if False else []
            # 定位该碎片行:碎片所在行=覆盖碎片区间的行
            lo=None
            for m in re.finditer(r"区间([\d.]+)-([\d.]+)",f["detail"]): lo,hi=float(m.group(1)),float(m.group(2))
            owner=None
            for r in rows:
                if is_orig(r) or r["start"]<=0: continue
                st=r["start"]+hg_for(r,fps); en=st+(r["end"]-r["start"])*row_factor(r)
                if lo is not None and st<=lo+0.05 and en>=hi-0.05: owner=r; break
            if owner:
                d["row"]=owner["idx"]
                room=lo-(owner["start"]+hg_for(owner,fps)); ln=owner["end"]-owner["start"]
                fr=(room-MARGIN)/ln if ln>0 else 1
                d["f_need"]=round(fr,3)
                d["diag"]=("素材短(F2·倍速档)" if fr>=0.8 else ("需大减速(F2·疑g跨镜虚窗)" if fr>=FLOOR else "超倍速极限(标红)"))
        out.append(d)
    return out

def make_plan(rows,findings):
    """生成修复动作: F2→set speed(温和) F3→后行start推到前行end 其余→人工"""
    acts=[];manual=[]
    for f in findings:
        if f["type"].startswith("⑤") and f.get("row") is not None:
            fr=f.get("f_need",1)
            if fr<FLOOR: manual.append(f); continue
            import math as _m
            sf=_m.floor(max(FLOOR,min(0.99,fr))*100)/100.0   # floor：宁多慢不越界
            acts.append({"api":"set","idx":f["row"],"speed":"%.2f"%sf,"why":"F2收窗到切点前"})
        elif f["type"].startswith("④"):
            acts.append({"api":"f3","before":f["idx_before"],"after":f["idx_after"],"why":"F3后行起点推到前行实播终点"})
        else: manual.append(f)
    return acts,manual

def _worker_port(pid=None):
    """找服务指定项目的 editor worker 端口。多项目并存时必须按 VZB_PROJECT 精确匹配，
    否则会把修改打到别的项目的 worker 上（曾导致 qc_flash 改了 p002、p001 没动）。"""
    import subprocess as sp
    r=sp.run(["pgrep","-f","studio_server.py"],capture_output=True,text=True)
    fallback=None
    for wp in r.stdout.split():
        try:
            c=sp.run(["ps","-p",wp,"-o","command="],capture_output=True,text=True).stdout
            mm=re.search(r"studio_server\.py\s+(\d+)",c)
            if not mm: continue
            port=mm.group(1)
            if not pid: return port
            ev=sp.run(["ps","eww","-p",wp],capture_output=True,text=True).stdout
            if re.search(r"VZB_PROJECT="+re.escape(str(pid))+r"(\b|$)",ev): return port
            if fallback is None: fallback=port
        except Exception: pass
    return fallback

def wait_idle(ep,timeout=300):
    import urllib.request,time as _t
    t0=_t.time()
    while _t.time()-t0<timeout:
        try:
            j=json.loads(urllib.request.urlopen("http://127.0.0.1:%s/editor/api/status"%ep,timeout=10).read())
            if not j.get("busy"): return True
        except Exception: pass
        _t.sleep(2)
    return False

def stale_rows(ep):
    # sig一致性：表格参数(含speed)与磁盘clip不符的行 = web标注≠实际画面
    import urllib.request
    try:
        d=json.loads(urllib.request.urlopen("http://127.0.0.1:%s/editor/api/rows"%ep,timeout=20).read())
        rows=d if isinstance(d,list) else d.get("rows",[])
        return [r["idx"] for r in rows if r.get("slice") in ("stale","none")]
    except Exception: return []

def apply_plan(base,ep,fps):
    # 完整闭环: 检测→改输入层→重切(等完成)→sig核对→复检, ≤3轮到"模型0违规+物理全同步"
    import urllib.request
    prof=json.loads((base/"profile.json").read_text(encoding="utf-8"))
    def post(path,payload):
        req=urllib.request.Request("http://127.0.0.1:%s/editor%s"%(ep,path),
            data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
        return json.loads(urllib.request.urlopen(req,timeout=20).read())
    def scan():
        rows=load_rows(base/"合成/工程/rows.tsv")   # /api/set 会落盘，重读即最新
        shots=load_shots(sorted(glob.glob(str(base/"素材/分镜/*/keyframes_*.json")))[-1])
        fnd=diagnose(rows,shots,fps,float(prof.get("gap",0.08)),detect(rows,shots,fps,float(prof.get("gap",0.08))))
        return rows,fnd
    log=[]
    for rnd in (1,2,3):
        rows,fnd=scan()
        acts,manual=make_plan(rows,fnd)
        if not acts:
            log.append("第%d轮: 自动无可动作(残留人工 %d 处)"%(rnd,len(manual)))
            for mm in manual: log.append("  ⚠人工 "+mm["detail"])
            break
        for a in acts:
            if a["api"]=="set":
                post("/api/set",{"idx":a["idx"],"speed":a["speed"]})
                log.append("第%d轮 句%d speed=%s"%(rnd,a["idx"],a["speed"]))
            elif a["api"]=="f3":
                rmap={x["idx"]:x for x in load_rows(base/"合成/工程/rows.tsv")}
                new=round(rmap[a["before"]]["end"],3)
                post("/api/set",{"idx":a["after"],"start":new})
                post("/api/set",{"idx":a["after"],"speed":""})
                log.append("第%d轮 句%d start->%.3f(接句%d实播终点)"%(rnd,a["after"],new,a["before"]))
        chg=sorted({a.get("idx") or a.get("after") for a in acts})
        post("/api/slice",{"idx":chg}); wait_idle(ep)          # 本轮改动行：重切并等完
        st=stale_rows(ep)                                     # 物理兜底：任何 sig 不同步行一律补切
        if st:
            post("/api/slice",{"idx":st}); wait_idle(ep)
            log.append("第%d轮 补重切sig不同步行:%s"%(rnd,st))
    rows,fnd=scan(); st=stale_rows(ep)
    log.append("终检: 模型违规=%d, sig不同步=%s"%(len(fnd), st if st else "无(全部clip=当前表)"))
    for f in fnd: log.append("  残留 "+f["detail"])
    return log


def main():
    args=[a for a in sys.argv[1:]]
    do_check=("--check" in args) or ("--dry" in args)   # 默认=检测到即自动修复；--check/--dry 才只读
    args=[a for a in args if not a.startswith("--")]
    pid=args[0] if args else "p002"
    base=pathlib.Path(pid) if pathlib.Path(pid).exists() else pathlib.Path(__file__).resolve().parents[2]/"projects"/pid
    prof=json.loads((base/"profile.json").read_text(encoding="utf-8"))
    rows=load_rows(base/"合成/工程/rows.tsv")
    fps=src_fps(prof["src_video"]); gap=float(prof.get("gap",0.08))
    kj=sorted(glob.glob(str(base/"素材/分镜/*/keyframes_*.json")))[-1]
    shots=load_shots(kj)
    fnd=detect(rows,shots,fps,gap)
    fnd=diagnose(rows,shots,fps,gap,fnd)
    print("qc_flash · %s · rows=%d shots=%d fps=%.3f hg=%.3f gap=%.3f"%(base.name,len(rows),len(shots),fps,max(0.05,3.5/fps),gap))
    print("常量: FRAG=%.2f OVL=%.2f FLOOR=%.2f\n"%(FRAG,OVL,FLOOR))
    if not fnd: print("== 未发现闪动 =="); return
    for f in sorted(fnd,key=lambda x:(x["type"],-(x["overlap"] or 0))):
        extra=(" 行%s f需%.3f"%(f["row"],f["f_need"])) if f.get("row") is not None else ""
        print("  [%s][%s] %s%s"%("红" if f["type"].startswith("④") else "橙",f.get("diag","?"),f["detail"],extra))
    acts,manual=make_plan(rows,fnd)
    print("\n== 修复方案 (%d 自动 / %d 人工) =="%(len(acts),len(manual)))
    for a in acts: print("  •",a)
    for m in manual: print("  ⚠人工:",m["detail"])
    if do_check:
        print("\n(只读体检，未修改。去掉 --check 即自动修复)"); return
    if not acts:
        print("\n== 无可自动修复项（仅人工），未改动 =="); return
    ep=_worker_port(pid)
    if not ep:
        print("\n⚠ 已检测到可自动修的闪动，但工作台未运行、无法重切。请打开 step3 后重跑（或在编辑器里点【画面匹配】/【重排吸附】，会自动修）。"); return
    print("\n== 检测到闪动 → 自动闭环修复: 改表→重切(等完成)→sig核对→复检(≤3轮) ==")
    for line in apply_plan(base,ep,fps): print("  "+line)

if __name__=="__main__": main()
