# -*- coding: utf-8 -*-
"""时间轴核心纯函数（自 editor_server.py 抽出，261207，行为逐字一致）。
约定：不读全局、不碰磁盘/网络；状态(GTIME/BMAP/resmap/GAP/SNAPTOL)全部显式传参；
行 dict 就地修改(start/end/_snapf/mtxt)。editor_server 侧以薄包装注入全局状态。"""
import re

AUTO_FACTOR=False   # 261216: 关闭内置"自动倍速防闪"（row_factor的avail档 + pack钉切点_snapf）。
                    # 防闪改由 qc_flash 统一检测→改g/speed 处理；speed列=纯手动，不再被自动值污染。

def _manual(r): return str(r.get("speed","") or "").strip() not in ("","off")
def _is_raw(r): return str(r["text"]).startswith("【原声】")


def apply_actions(L, acts, seen=None):
    """就地按修复动作 acts 修改 L，返回 (本轮被改行列表, 是否有改动)。
    seen: 跨轮去重的 idx 集合(会被就地更新)，None 则新建。
    动作语义唯一真源，供 editor.flash_fix 等复用：
      set -> 该行 speed=新值；f3 -> 后行 start=前行 end(取3位)、speed 清空。"""
    rmap={r["idx"]:r for r in L}
    if seen is None: seen=set()
    touched=[]; applied=False
    for a in acts or []:
        try:
            api=a.get("api")
            if api=="set":
                r=rmap.get(a.get("idx"))
                if r is not None and str(r.get("speed",""))!=str(a.get("speed","")):
                    r["speed"]=a.get("speed"); applied=True
                    if r["idx"] not in seen: seen.add(r["idx"]); touched.append(r)
            elif api=="f3":
                b=rmap.get(a.get("before")); n=rmap.get(a.get("after"))
                if b is not None and n is not None:
                    ns=round(float(b["end"]),3)
                    if abs(float(n["start"])-ns)>0.004 or str(n.get("speed",""))!="":
                        n["start"]=ns; n["speed"]=""; applied=True
                        if n["idx"] not in seen: seen.add(n["idx"]); touched.append(n)
        except Exception: pass
    return touched, applied


def parse_row(p):
    """rows.tsv 单行 -> 行 dict（唯一真源，editor.load 与 qc_flash 共用）。
       列序：idx text start end note mtxt cid speed _snapf crop bgv"""
    _t=p[1]; _cid=int(p[6]) if len(p)>6 and p[6] else int(p[0])
    r={"idx":int(p[0]),"cid":_cid,"text":_t,"start":float(p[2]),"end":float(p[3]),
       "note":p[4] if len(p)>4 else "","mtxt":(p[5] if len(p)>5 and p[5] else _t),
       "speed":(p[7].strip() if len(p)>7 else "")}
    if len(p)>8 and p[8].strip():
        try: r["_snapf"]=float(p[8])
        except Exception: pass
    _c10=(p[9].strip() if len(p)>9 else "")
    cx,cy,cw,ch=0,0,1080,606          # 默认满幅裁剪框
    if "," in _c10:
        try:
            a=[int(float(x)) for x in _c10.split(",")[:4]]
            while len(a)<4: a.append(0)
            cx,cy,cw,ch=a
        except Exception: pass
    elif _c10.isdigit():
        cy,ch=45,max(1,int(_c10)-45)
    r["cx"],r["cy"],r["cw"],r["ch"]=cx,cy,cw,ch
    if len(p)>10 and p[10].strip():
        try: r["bgv"]=max(0.0,min(1.0,float(p[10])))
        except Exception: pass
    return r

def parse_rows(text):
    out=[]
    for ln in text.splitlines():
        if not ln.strip(): continue
        p=ln.split("\t")
        if not p[0].strip().isdigit(): continue
        out.append(parse_row(p))
    return out


def head_guard(fps):
    # 头保护量：退让≥3.5源帧，防剧本 t 偏早带出上一镜头首帧闪（帧精确实验见 editor）
    return round(max(0.05,3.5/fps),3) if fps else 0.05

def g_to_time(gstr, GTIME):
    m=re.search(r'g=([\d,\-]+)',gstr)
    if not m: return None
    lo=int(m.group(1).split(",")[0].split("-")[0])
    for a,b,t0,t1,full in GTIME:
        if a<=lo<=b: return (t0,t1,full)
    if not GTIME: return None
    best=min(GTIME,key=lambda x:min(abs(lo-x[0]),abs(lo-x[1])))
    return (best[2],best[3],best[4])

def row_avail(r, resmap, GTIME):
    g=resmap.get(r.get("cid",r["idx"]))
    if not g: return None
    t=g_to_time(g,GTIME)
    if not t: return None
    t0,t1,full=t
    if full!=g.split("=",1)[1]: return None
    return round(t1-float(r["start"]),3)

def row_factor(r, GTIME, resmap, need=None):
    sp=str(r.get("speed","") or "").strip()
    if sp=="off": return 1.0
    if sp:
        try: return max(0.5,min(2.0,float(sp)))   # 倍速=速度倍率：2.0=两倍快放(吃2×原片)；尾戳=起点+音频×倍速
        except Exception: return 1.0
    if not AUTO_FACTOR: return 1.0   # 自动档已关：_snapf/avail 都不生效
    if r.get("_snapf"): return float(r["_snapf"])
    if _is_raw(r): return 1.0
    if need is None: need=round(float(r["end"])-float(r["start"]),3)
    avail=row_avail(r,resmap,GTIME)
    if not avail or avail<=0.1: return 1.0
    if need>avail+0.05 and need/avail<=1.25:
        return max(0.8,min(1.0,avail/need))
    return 1.0

def validate_row(r, resmap, GSET, FRAME2G, snap_inc):
    g=resmap.get(r.get("cid",r["idx"]))
    if not g: return "" if _is_raw(r) else "缺行"   # 原声=声画一体，锚定台词时间，不需画面g
    if g in GSET: return ""
    m=re.search(r'\d+',g)
    hit=FRAME2G.get(int(m.group())) if m else None
    if hit:
        resmap[r.get("cid",r["idx"])]=hit; snap_inc()
        return ""
    return "帧段不存在"

def apply_row(r, resmap, GTIME, adur, GAP):
    if _is_raw(r): return True   # 原声=声画一体：一律保留 load_rows 的台词段，绝不被镜头g覆盖
    g=resmap.get(r.get("cid",r["idx"]))
    if not g or g=="g=TODO": return False
    if _manual(r): return True
    t=g_to_time(g,GTIME)
    if not t: return False
    t0,t1,full=t
    r["start"]=round(t0,3)
    if _is_raw(r): r["end"]=round(t1,3)
    else:
        d=adur(r["text"]) or (r["end"]-r["start"])
        r["end"]=round(t0+d+GAP,3)
    r["mtxt"]=r["text"]
    return True

def align_end_to_audio(r, adur, GAP):
    t=str(r["text"])
    if t.startswith("【原声】"): return False
    if float(r["start"])<=0: return False
    d=adur(t)
    if not d: return False
    ne=round(float(r["start"])+d+GAP,3)
    if ne-float(r["end"])>0.004:
        r["end"]=ne; return True
    return False

def pack_timeline(L, resmap, BMAP, GAP, SNAPTOL):
    """时间戳调整(吸附): 行宽=音频长不变; 同/邻节拍链内禁素材重叠; 邻拍切点钉句首, 溢出慢速钉句尾; 非同邻不干预; 原声=锚。"""
    ch=[]
    def place(r,ns,nf):
        w=round(float(r["end"])-float(r["start"]),3)
        ns=round(float(ns),3); ne=round(ns+w,3)
        o1,o2,o3=float(r["start"]),float(r["end"]),r.get("_snapf")
        r["start"]=ns; r["end"]=ne
        if nf: r["_snapf"]=round(nf,4)
        else: r.pop("_snapf",None)
        if abs(o1-ns)>0.004 or abs(o2-ne)>0.004 or (round(o3,4) if o3 else None)!=(round(nf,4) if nf else None): ch.append(r)
    def is_r(r): return _is_raw(r)
    def _beat_of(r):
        g=resmap.get(r.get("cid",r["idx"]))
        if not g: return None
        body=str(g).split("=",1)[1] if str(g).startswith("g=") else str(g)
        return BMAP.get(body)
    i=0; n=len(L)
    while i<n:
        r0=L[i]; i+=1
        if is_r(r0) or _manual(r0) or float(r0["start"])<=0: continue
        if not _beat_of(r0): continue
        place(r0,r0["start"],None)
        prev=r0
        while i<n:
            nxt=L[i]
            if is_r(nxt) or _manual(nxt) or float(nxt["start"])<=0: break
            b_p=_beat_of(prev); b_n=_beat_of(nxt)
            if not b_p or not b_n: break
            ps=float(prev["start"]); wv=round(float(prev["end"])-ps,3)
            tail=round(ps+wv,3)
            if b_p[4]==b_n[4]:
                if tail-float(nxt["start"])>0.004: place(nxt,tail,None)
            elif b_n[0]==b_p[1]+1:
                cut=float(b_n[2])
                if tail<=cut+SNAPTOL:
                    place(prev,ps,None)
                    if abs(float(nxt["start"])-cut)>0.004: place(nxt,cut,None)
                else:
                    # 溢出切点：内置"慢速钉 _snapf"已停用(AUTO_FACTOR=False)，防闪交给 flash_fix/qc_flash；
                    # 这里只在不重叠前提下把后行头贴到前行尾。
                    place(prev,ps,None)
                    if tail-float(nxt["start"])>0.004: place(nxt,tail,None)
            else:
                place(prev,ps,None); break
            prev=nxt; i+=1
    return ch
