#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创作台 · ①内容理解（P1）
   数据源：config/影片.json → script_marked；编辑修订写 state/edits.json（覆盖层，不动原文件）
   编辑覆盖层：state/edits.json（改完直接可用，无审校闸门）
   启动：python3 studio_server.py 8800 → http://localhost:8800"""
import json,re,os,secrets,socketserver,sys,time,random,mimetypes,urllib.parse,urllib.request,threading,subprocess,signal,errno,traceback
import contextvars
_PID_CV=contextvars.ContextVar('pid', default=None)   # 请求/任务级项目上下文，取代环境全局 current
def _spawn(pid, target, *a, **k):
    # 后台线程绑定其项目上下文：线程内 _cur_id 恒等于启动时的 pid，不受其它标签页改写影响
    def _w():
        _pf.set_pid(pid)
        try: target(*a, **k)
        except Exception as e:
            import traceback; traceback.print_exc()
    th=_TH.Thread(target=_w, daemon=True); th.start(); return th
_TH=threading   # 模块级别名：do_POST 函数体内有若干 `import threading`，
              # 会把 threading 变成整个函数的局部名，导致在其之前引用时 UnboundLocalError。
              # 新代码一律用 _TH，彻底免疫（见 备份/OCR替换前_* 的原始实现）。
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
BASE=Path(__file__).resolve().parent
def _repo_root():
    for _a in [Path(__file__).resolve(), *Path(__file__).resolve().parents]:
        if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): return _a
    raise SystemExit("找不到 film-narrator 仓库根")
ROOT=_repo_root()
PIPELINE_PY_SRC = ""   # 流水线解释器的解析来源，供启动横幅与 doctor 显式回显
def _pipeline_py(names):
    """流水线子进程解释器：委托 runtime.pipeline_python，并记下解析来源。

    顺序：按名环境变量 → FILM_NARRATOR_PYTHON → 仓库 .venv → 当前解释器。
    默认值不含任何个人目录——本机请用环境变量或仓库外配置指定带 opencv/scenedetect 的环境。
    """
    py, src = _rt.pipeline_python(ROOT, names)
    globals()["PIPELINE_PY_SRC"] = src
    return py


# 网关按 pid 拉起的"钉死 worker"：VZB_PROJECT 存在 → 本进程只服务这一个项目，绝不切项目/写 current
PINNED=(os.environ.get("VZB_PROJECT") or "").strip()
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"src"))
from film_narrator.studio import model_registry as registry
from film_narrator.studio import model_settings as models, platform_tasks as tasks, proj_import as _pi
from film_narrator.core import model_check, runtime as _rt, config as _cfgmod
from film_narrator.core.secrets import key_for_base

_TXT_EXT=(".md",".txt",".json",".jsonl",".csv",".tsv",".srt",".log")
def _safe_txt(p):
    """文本读取/下载白名单。

    261209 数据按项目独立后，旧池 output/ 已不存在；原来写死的 startswith(ROOT/"output")
    会把 projects/<id>/产物/ 下的文件一律判成 403 —— ② 生成完右侧空白、下载按钮失效都是这个原因。
    现在改为：必须落在仓库根内 ＋ 必须是文本类扩展名 ＋ 必须是真实文件。"""
    try: fp=Path(str(p)).resolve()
    except Exception: return None
    try:
        if fp!=ROOT and ROOT not in fp.parents: return None
    except Exception: return None
    if fp.suffix.lower() not in _TXT_EXT: return None
    return fp if fp.is_file() else None
try:
    import keysrc
except Exception:
    keysrc=None
def _sec(*n):
    return keysrc.key(*n) if keysrc else ""
sys.path.insert(0,str(ROOT/"src/film_narrator/synthesis/scripts"))
import profile as _pf; PR=_pf.load()
EDITS=BASE/"state/edits.json"; RSTATE=BASE/"state/review_state.json"
MAT=BASE/"state/material.json"
# ── 旧全局素材池（261209 起素材按项目独立，这里只作读侧回落；写入一律走 src_write()）──
SRC_LEGACY={"视频":[ROOT/"output/01_预处理/上传素材",ROOT/"output/01_预处理",ROOT/"input/电影"],
            "字幕":[ROOT/"input/OCR字幕"],
            "分镜":[ROOT/"output/03_分镜"],
            "角色表资料":[ROOT/"output/04_角色表/资料"]}
UPV_DIR=SRC_LEGACY["视频"][0]; UPS_DIR=SRC_LEGACY["字幕"][0]
CHECK_PY=ROOT/"src/film_narrator/sourcecheck/scripts/check_source.py"
# 上传体积上限（MB）。默认 8 GB 足够整部长片，超限直接 413，避免写满磁盘或拖死会话。
try: MAX_UPLOAD_MB=max(1,int(os.environ.get("FILM_NARRATOR_MAX_UPLOAD_MB") or 8192))
except ValueError: MAX_UPLOAD_MB=8192
_BASE_VIDEO=PR.get("src_video","")
OCR_STOP=False
# —— OCR 并发：与开源项目保持一致的口径 ——
#   VideOCR: multiprocessing.Pool() 不传参 => 用满 os.cpu_count()
#   VSE    : max(multiprocessing.cpu_count() - 2, 1)  # 源码注释"留2核心来给其他任务使用"
#            且提供设置项 VideoSubFinderCpuCores（0=自动，上限 os.cpu_count()）
# 我们采用 VSE 口径：默认留 2 核给电脑上其它程序，同时给出可覆盖的手动开关。
import multiprocessing as _mp
CPU_RESERVE=2
try: N_CPU=int(_mp.cpu_count() or 4)
except Exception: N_CPU=4
MAX_WORKERS=max(1,N_CPU)          # 手动覆盖的上限（同 VSE 的 RangeValidator(0, os.cpu_count())）
AUTO_WORKERS=max(1,N_CPU-CPU_RESERVE)
def cpu_used():
    """本程序正在跑的 OCR 任务已占用的核数（由 ocr_region.py 回传的 workers 记账）。"""
    n=0
    for st in list(_OCR_ST.values()):
        try:
            if st.get("running"): n+=int(st.get("workers") or 0)
        except Exception: pass
    return n
def cpu_free():
    return max(0,AUTO_WORKERS-cpu_used())
def cpu_load():
    """整机 1/5/15 分钟平均负载：>核数 说明连电脑上的其它程序都在排队等 CPU。"""
    try: return [round(x,2) for x in os.getloadavg()]
    except Exception: return []
PROC={"sub":None,"cast":None}
import upstream
LOCAL_OCR = not (upstream.UP_DIR/"app/main.py").is_file()   # 全平台优先走"上游"Video-Subtitle-OCR；仅当上游缺失才回退本地。mac 行为不变
# 实时预览的合并必须用上游自己的 merge_ocr_results：跑的过程中显示的条数和跑完落盘的
# 条数如果是两套实现，迟早会自相矛盾。app/__init__.py 只有一行 docstring，不会污染命名空间。
sys.path.append(str(ROOT/"第三方"/"Video-Subtitle-OCR"))
try:
    from app.subtitles import merge_ocr_results as _MERGE
except Exception:
    _MERGE=None
JOBS={}         # (slot,项目) -> upstream.submit() 返回的句柄
_OCR_LOCK=threading.Lock()   # ocr_start 的查重+置忙必须原子，防双击/多标签页在上游堆出排队任务
_LASTOPT={}     # (slot,项目) -> 上游实际采用的 options（autotune 的结果），给界面如实显示
def _proc_set(slot,pr): PROC[slot]=pr
def _proc_get(slot): return PROC[slot]
_OCR_ST={}   # (slot,项目id) -> 任务状态：不同项目可各自跑一个识别任务，状态互不覆盖
def _st_fresh(cid=""):
    return {"running":False,"pct":0,"cues":0,"err":"","out":"","log":[],"engine":"rapid","started":0,"done":0,
            "roi":"","sample":None if tasks.WINDOWS else tasks.SAMPLE_SECONDS,"elapsed":0,"video":"","workers":0,"proj":cid,"state":"未开始"}
def _ocr_st(slot,cid=None,create=False):
    """取 (槽位,项目) 的任务状态；缺省用当前项目；查不到返回临时空态（读安全），create=True 时登记。"""
    c=cid if cid is not None else (_cur_id() or "")
    k=(slot,c)
    st=_OCR_ST.get(k)
    if st is None:
        st=_st_fresh(c)
        if create: _OCR_ST[k]=st
    return st
_VIEW_CACHE={}
# 上游 /api/jobs/{id}/ocr-log 的 limit 被硬顶在 300，只给【最后 300 行】。
# 直接拿它做合并，整片跑到后半程时"识别结果"会只剩尾巴、条数也是错的。
# 所以这里自己按时间戳累积全量样本，合并和计数都用累积后的完整序列。
_ACC={}   # (slot,项目) -> 样本累积表
def _ocrjob_fp_for(cid=None):
    c=cid or _cur_id()
    if c and (PROJECTS/c).is_dir():
        sd=PROJECTS/c/"state"; sd.mkdir(parents=True,exist_ok=True)
        return sd/"ocr_job.json"
    return BASE/"state"/"ocr_job.json"
def _ocrjob_fp(): return _ocrjob_fp_for()   # 任务号落盘（按项目隔离）：重启后仍能看到那次的样本日志（否则内存态一丢，日志页签就空）
def _up_view(slot,cid=None,limit=4000):
    """上游的 /ocr-log 是【逐帧样本审计日志】：每个采样帧记一行，复用的帧也记（带 reused/diff）。
       所以同句连续重复十几行是它的正常形态，不是识别出错。之前把它直接当"识别结果"
       显示，才让人看到一堆重复。现在分两路给前端：
         items ← 用上游自己的 merge_ocr_results 合并出的字幕条目（真实起止时间，无假 +0.5）
         log   ← 原始样本行，供"日志"页签审计跳帧判断
       按 (任务, 行数) 缓存，避免每次轮询都重算合并。"""
    c=cid if cid is not None else (_cur_id() or "")
    if LOCAL_OCR:
        state=_ocr_st(slot,c)
        items=[]
        fp=PR.get("cast_srt" if slot=="cast" else "ocr_srt")
        if fp and Path(fp).is_file():
            for lines,i in _srt_iter(Path(fp).read_text(encoding="utf-8-sig",errors="replace")):
                a,b=lines[i].split("-->",1)
                items.append(dict(i=len(items),start=_srtsec(a),end=_srtsec(b),text=" ".join(lines[i+1:])))
        return {"items":items,"samples":state.get("samples",0),"log":[]}
    jb=(JOBS or {}).get((slot,c))
    if not jb or not jb.get("job_id"):
        jb=loadj(_ocrjob_fp_for(c),{}).get(slot) or {}
        if jb.get("job_id"): JOBS[(slot,c)]=jb      # 重启后从 state/ocr_job.json 找回任务号
    if not jb or not jb.get("job_id"): return {"items":[],"log":[],"samples":0}
    try:
        rows=upstream.rows(jb["job_id"],limit=limit)
    except Exception:
        rows=[]
    acc=_ACC.setdefault((slot,c),{})
    for r in rows:                                  # 每次轮询把新样本并进累积表
        try: acc[float(r.get("timestamp") or 0.0)]=r
        except Exception: pass
    rows=[acc[k] for k in sorted(acc)]              # ← 用全量，而不是上游给的尾巴 300 行
    if not rows: return {"items":[],"log":[],"samples":0}
    key=(jb["job_id"],len(rows))
    hit=_VIEW_CACHE.get(slot)
    if hit and hit[0]==key: return hit[1]
    log=[];samples=[]
    for r in rows:
        t=float(r.get("timestamp") or 0.0)
        tx=(r.get("text") or "").strip()
        log.append({"t":t,"text":tx,"reused":bool(r.get("reused")),
                    "diff":r.get("diff"),"reviewed":bool(r.get("reviewed")),"empty":bool(r.get("empty"))})
        samples.append((t,tx or None))
    items=[]
    if _MERGE is not None and samples:
        try:
            d=[samples[k+1][0]-samples[k][0] for k in range(len(samples)-1) if samples[k+1][0]>samples[k][0]]
            span=(sorted(d)[len(d)//2] if d else 0) or (1.0/max(0.1,float(jb.get("fps") or 1.5)))
            ent=_MERGE(samples,float(jb.get("fps") or 1.5),2,float(jb.get("similarity") or 0.72),
                       frame_span=span)
            items=[{"i":n,"start":x.start,"end":x.end,"text":x.text} for n,x in enumerate(ent)]
        except Exception:
            items=[]
    out={"items":items,"log":log,"samples":len(rows)}
    _VIEW_CACHE[slot]=(key,out)
    return out


def _cast_parse(fp):
    rows=[]
    try: txt=Path(fp).read_text(encoding="utf-8",errors="replace")
    except Exception: return rows
    for ln in txt.splitlines():
        t=ln.strip()
        if not t or t.startswith('#') or re.match(r'^\|?[\s:-]+\|$',t): continue
        if t.startswith('|'):
            c=[x.strip() for x in t.strip('|').split('|')]
            if not c or c[0] in ('角色','角色名','Role','role','name','Name','演员','序号','#'): continue
            role=c[0]; actor=c[1] if len(c)>1 else ''
        else:
            m2=re.split(r'\t| {2,}|，|,|、|；|;',t,maxsplit=1)
            role=m2[0].strip(); actor=m2[1].strip() if len(m2)>1 else ''
        if role: rows.append((role,actor))
    return rows
ROLE_DIR=ROOT/"src/film_narrator/scriptgen/characters"; ROLE_RUNNER=ROLE_DIR/"scripts/run_role_table_pipeline.py"
ROLE_OUT_DIR=ROOT/"output/04_角色表"; ROLEUP_DIR=ROLE_OUT_DIR/"上传"   # 旧全局池：写侧已改 src_write("角色表资料")
ROLE_PY=_pipeline_py(("ROLE_PY",))
ROLE_PROC=None
ROLE={"running":False,"step":"","err":"","out":"","log":[],"rows":0,"cov":None,"done":0,"stopped":False,
      "started":0,"vv":"","slug":"","stopreq":False}
def _llm_cfg():
    return loadj(BASE/"state/llm_config.json",{})
def _llm_key():
    # 统一大模型密钥：LLM_API_KEY 优先，回落统一密钥源与 llm_config
    return (os.getenv("LLM_API_KEY") or _sec("LLM_API_KEY","DASHSCOPE_API_KEY","QWEN_API_KEY")
            or _llm_cfg().get("AI_API_KEY","")
            or loadj(BASE/"state/llm_key.json",{}).get("key",""))
def _friendly_role_log(ln):
    """把管线内部输出转成用户能看懂的进度；返回 None 表示不展示。"""
    if ln.startswith("输入字符数") or ln.startswith("已保存原始响应") or ln.startswith("已保存角色表"):
        return None
    if ln.startswith("[llm]"):
        m=re.search(r"HTTP(\d+)\s*(\d+)s", ln)
        if m and m.group(1)=="200": return "模型生成完成（%s 秒）" % m.group(2)
        if m: return "模型调用返回 HTTP%s" % m.group(1)
        return None
    if ln.startswith("=== 角色表"):
        m=re.search(r"（([^）]+)）", ln)
        return "开始生成角色表（模型：%s）" % (m.group(1) if m else "—")
    if ln.startswith("--- [1-2"): return "名单与参考资料就绪"
    if ln.startswith("--- [3-4"): return "生成与后处理完成"
    if ln.startswith("=== 完成"): return "完成"
    if ln.startswith("[merge]"): return "已按片尾名单逐条对齐补全"
    if ln.startswith("[coverage] 片尾角色"):
        m=re.search(r"片尾角色 (\d+) 个：精确 (\d+).*漏收 (\d+)", ln)
        if m: return "名单覆盖：共 %s，命中 %s，漏收 %s" % (m.group(1), m.group(2), m.group(3))
        return None
    if ln.startswith("[coverage] 表内") or ln.startswith("[format]") or ln.startswith("[dup]") or ln.startswith("译名一致性"):
        return None
    if ln.startswith("拼写漂移") or ln.startswith("裸变体") or ln.startswith("表内非片尾来源") or ln.startswith("片尾角色"):
        return None  # 审计明细，用户无需逐条看(覆盖行已汇总)
    return ln  # 其余(含 Traceback/Error/未知)保留

def _role_slug(name):
    n=re.sub(r'\.(mp4|mkv|mov|m4v|webm|avi)$','',name,flags=re.I)
    n=re.sub(r'(HD|BD|SD|4K|8K|TC|TS|CAM|WEB[- ]?DL|WEBRip|BluRay|\d{3,4}[Pp]|中字|双语|国英|中英|蓝光|清晰|完整版?|未删减|修复版?|版本?)',' ',n,flags=re.I)
    n=re.sub(r'\s+',' ',n).strip()
    return n or re.sub(r'\.[^.]+$','',name)
def _srt_blocks(fp):
    txt=Path(fp).read_text(encoding="utf-8",errors="replace")
    blocks=[]
    for b in re.split(r'\n\s*\n',txt.strip()+"\n"):
        ls=[l for l in b.splitlines() if l.strip()]
        if len(ls)>=2 and "-->" in ls[1] if len(ls)>1 else False:
            blocks.append(ls)
        elif len(ls)>=2 and "-->" in ls[0]:
            blocks.append(ls)
    return blocks
def _srtsec(x):
    try:
        q=x.strip().replace(",", ".").split(":")
        if len(q)==3: return int(q[0])*3600+int(q[1])*60+float(q[2])
        if len(q)==2: return int(q[0])*60+float(q[1])
        return float(q[0])
    except Exception: return 0.0
def _srt_iter(txt):
    for blk in re.split(r'\n\s*\n',txt.strip()+"\n"):
        ls=[l for l in blk.splitlines() if l.strip()]
        if len(ls)<2: continue
        ti=0 if "-->" in ls[0] else (1 if len(ls)>1 and "-->" in ls[1] else -1)
        if ti<0: continue
        yield ls,ti
def _cast_norm(txt):
    import difflib
    def pairs(sx):
        ws=sx.split(); i=0; ps=[]
        while i<len(ws):
            role=[]
            while i<len(ws) and not ws[i].isupper(): role.append(ws[i]); i+=1
            actor=[]
            while i<len(ws) and ws[i].isupper(): actor.append(ws[i]); i+=1
            if role: ps.append((" ".join(role)," ".join(actor)))
            elif i<len(ws): i+=1
        return ps
    def compact(x): return re.sub(r'[^a-z0-9\u4e00-\u9fff]','',x.lower())
    def score(x): return len(re.sub(r'[^A-Za-z ]','',x))-3*len(re.findall(r"[^A-Za-z ]",x))
    ents=[]; keys=[]
    for ls,ti in _srt_iter(txt):
        t=" ".join(ls[ti+1:]).strip()
        if not t or t.upper().strip("()（ ）").startswith("cast"): continue
        st=_srtsec(ls[ti].partition("-->")[0])
        for r,a in pairs(t):
            if len(r)<2: continue
            cp=compact(r)+"|"+compact(a); hit=None   # 判重含演员：角色名相近但演员不同=不同人，保留
            for n,(cp2,_) in enumerate(keys):
                if cp==cp2 or difflib.SequenceMatcher(None,cp,cp2).ratio()>=0.78: hit=n; break
            if hit is None:
                keys.append((cp,len(ents))); ents.append([r,a,st])
            else:
                e=ents[hit]
                if score(r)>score(e[0]): e[0]=r
                if score(a)>score(e[1]): e[1]=a
                e[2]=min(e[2],st)
    return [(e[0],e[1],e[2]) for e in ents]
def _role_rows(txt):
    n=len([l for l in txt.splitlines() if l.strip().startswith('|')])
    return max(0,n-2)
def _apply_material():
    """材料上传页选定的源片/字幕 → 覆盖本进程内的 PR（不写 影片.json，避免影响渲染档案）。
    规则：material 里没有该项时清空内存值，避免删掉文件后页面仍显示旧字幕。"""
    try: m=json.loads(MAT.read_text(encoding="utf-8"))
    except Exception: m={}
    sp=(m.get("srt") or "").strip()
    PR["ocr_srt"]= sp if sp and Path(sp).exists() else ""
    vp=(m.get("video") or "").strip()
    try: _has_proj=bool(_cur_id())
    except Exception: _has_proj=False
    _prof=(PR.get("src_video") or "").strip()   # 本项目 profile 自带源片(切换项目时由 _resolve_ctx 重读)
    if vp and Path(vp).exists(): PR["src_video"]=vp
    elif _prof and Path(_prof).exists(): pass    # material 未记视频→保留本项目 profile 的源片(非借用他项目)
    elif _has_proj: PR["src_video"]=""           # 本项目既没选也没自带→就是没视频
    else: PR["src_video"]=_BASE_VIDEO
    rp=(m.get("role") or "").strip()
    PR["role_table"]= rp if rp and Path(rp).exists() else ""
    cp=(m.get("cast") or "").strip()
    PR["cast_file"]= cp if cp and Path(cp).exists() else ""
    cq=(m.get("cast_srt") or "").strip()
    PR["cast_srt"]= cq if cq and Path(cq).exists() else ""
    if PR.get("src_video"):
        try: _sync_profile_video(PR["src_video"])
        except Exception: pass
    # 分镜只在「上传视频」时触发，不再每次加载/切换项目都拉起（避免重复开进程与 0↔100 闪）

# ── 分镜抽帧：上传即后台自动跑（单线程·不并行），带进度 ──
FENJING={"running":False,"done":False,"pct":0,"det_pct":0,"samp_pct":0,"phase":"","keyframes":0,"duration":0,"err":"","out":"","started":0,"video":"","outdir":""}
FJ_PROC=None   # 当前分镜子进程句柄（含其 ffmpeg 子孙，同进程组）
_FJ_LOCK=threading.Lock()
_EXTRACT_PY=_pipeline_py(("_EXTRACT_PY",))
_EXTRACT_SCRIPT=ROOT/"src/film_narrator/storyboard/scripts/extract_keyframes.py"
FJ_DIR=SRC_LEGACY["分镜"][0]
def fj_dir(video,pid=None):
    """分镜产物目录：本项目 素材/分镜/<stem> 优先，回落旧 output/03_分镜/<stem>；都没有→项目新位置（首次抽帧写这里）。"""
    stem=_fj_stem(video or "")
    for d in src_dirs("分镜",pid):
        q=d/stem
        if q.exists(): return q
    return _src_new("分镜",pid)/stem
def _fj_stem(video):
    stem=os.path.splitext(os.path.basename(video))[0]
    return re.sub(r'[\\/:*?"<>|]','',stem)[:80]
def _fj_overall(det,samp):
    return round(float(det)*0.4+float(samp)*0.6,1)
def _fj_progress(outdir,duration=0):
    """分镜/抽帧两段各自 0→100。解析 _fenjing.log:
       检测 [ffmpeg-scale] frame=X limit=Y / decoded=; 采样 [kf-sample] progress=X total=Y。
       返回 (关键帧数, 分镜pct, 抽帧pct, 阶段)。"""
    import re as _re
    kf=Path(outdir)/"keyframes"; n=0
    try:
        for q in kf.iterdir(): n+=1
    except Exception: pass
    det_idx=0; det_limit=0; det_done=False; samp_idx=0; samp_total=0; pts_idx=0; pts_total=0; ft=0; kd_total=0
    logp=Path(outdir)/"_fenjing.log"
    # 优先：独立进度文件（子进程 0.5s 心跳，原子覆盖写），全实际值零猜测
    try:
        D=json.loads((Path(outdir)/".progress").read_text(encoding="utf-8"))
        s_idx,s_tot=(D.get("scan") or [0,0])[:2]
        d_row=D.get("detect") or [0,0,False]
        d_idx,d_tot=d_row[0],d_row[1]; dd=bool(d_row[2])
        if not d_tot: d_tot=s_tot
        p_idx,p_tot=(D.get("sample") or [0,0])[:2]
        if p_tot>0:
            det_pct=100.0; samp_pct=min(100.0,p_idx/p_tot*100.0); phase="抽帧"
        elif dd:
            det_pct=100.0; samp_pct=0.0; phase="抽帧"
        elif d_tot>0 and d_idx>0:
            det_pct=50.0+min(1.0,d_idx/d_tot)*50.0; samp_pct=0.0; phase="分镜"
        elif s_tot>0:
            det_pct=min(1.0,s_idx/s_tot)*50.0; samp_pct=0.0; phase="分镜"
        else:
            det_pct=0.0; samp_pct=0.0; phase="分镜"
        return n,round(det_pct,1),round(samp_pct,1),phase
    except Exception: pass
    try:
        if logp.exists():
            tail=logp.read_bytes()[-800000:].decode("utf-8","replace")
            for ln in tail.splitlines():
                m=_re.search(r"limit=(\d+)",ln)
                if m: det_limit=int(m.group(1))
                m=_re.search(r"\[ffmpeg-scale\] frame_times=(\d+)",ln)
                if m: ft=int(m.group(1))
                m=_re.search(r"\[ffmpeg-scale\] pts=(\d+) total=(\d+)",ln)
                if m: pts_idx=int(m.group(1)); pts_total=int(m.group(2))
                m=_re.search(r"\[ffmpeg-scale\] frame=(\d+)",ln)
                if m: det_idx=int(m.group(1))
                m=_re.search(r"\[kf-detect\] progress=(\d+) total=(\d+)",ln)
                if m and int(m.group(2))>int(m.group(1)): det_idx=int(m.group(1)); kd_total=int(m.group(2))   # total==progress 时是"总数未知"，跳过防误判100%
                if "[ffmpeg-scale] decoded=" in ln: det_done=True
                m=_re.search(r"\[kf-sample\] progress=(\d+) total=(\d+)",ln)
                if m: samp_idx=int(m.group(1)); samp_total=int(m.group(2))
    except Exception: pass
    scan_den=det_limit or kd_total or ft
    if det_done or samp_total>0: det_pct=100.0
    elif scan_den>0: det_pct=50.0+min(1.0,det_idx/scan_den)*50.0
    elif pts_total>0: det_pct=min(1.0,pts_idx/pts_total)*50.0
    else: det_pct=0.0
    samp_pct=min(100.0,samp_idx/samp_total*100.0) if samp_total>0 else 0.0
    if samp_total>0: phase="抽帧"
    elif det_done: phase="抽帧"
    else: phase="分镜"
    return n,round(det_pct,1),round(samp_pct,1),phase
_FJ_FAIL = ".fn_fail"   # 分镜失败标记：写在产物目录内（点开头、非 .json，绝不污染 glob("*.json")）
def _fj_running(outdir, video):
    """该视频目录是否真有分镜进程在跑：只认 pid 文件登记的进程（跨平台、按目录隔离）。"""
    return bool(_rt.running_from_pidfile(outdir, expect={"video": video}))
def _fj_fail_read(outdir):
    try:
        return (Path(outdir)/_FJ_FAIL).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
def _fj_fail_write(outdir, msg):
    try: (Path(outdir)/_FJ_FAIL).write_text(msg, encoding="utf-8")
    except OSError: pass
def _fj_fail_clear(outdir):
    try: (Path(outdir)/_FJ_FAIL).unlink()
    except OSError: pass
def _fj_log_tail(outdir, n=6):
    """取 _fenjing.log 末尾若干行——失败时把真实原因（如 ModuleNotFoundError）透到界面。"""
    try:
        raw = (Path(outdir)/"_fenjing.log").read_bytes()[-8000:]
        tail = [ln.strip() for ln in raw.decode("utf-8", "replace").splitlines() if ln.strip()]
        return "\n".join(tail[-n:])
    except OSError:
        return ""
def _fj_alive():
    return FJ_PROC is not None and FJ_PROC.poll() is None
def _fj_stop(outdir=None):
    """停掉当前分镜进程（含其 ffmpeg 子进程，靠进程组一并杀），并清掉本目录登记。

    不再用 pgrep 扫全局进程：Windows 上根本没有 pgrep/killpg，旧写法在 Windows 静默失效，
    导致重复点击会叠加多个抽取进程抢同一 --clean-output 目录、互相写坏。"""
    global FJ_PROC
    if FJ_PROC is not None and FJ_PROC.poll() is None:
        try: _rt.terminate_tree(FJ_PROC.pid)
        except Exception: pass
    FJ_PROC=None
    if outdir:
        info = _rt.read_pidfile(outdir)
        if info:
            try: _rt.terminate_tree(info["pid"])
            except Exception: pass
        _rt.clear_pidfile(outdir)

def start_fenjing(video):
    global FENJING, FJ_PROC
    if not video or not Path(video).exists() or not _EXTRACT_SCRIPT.exists(): return
    proc=None
    with _FJ_LOCK:
        stem=_fj_stem(video); outdir=str(fj_dir(video))   # 项目独立：projects/<id>/素材/分镜/<stem>
        if FENJING["video"]==video and (FENJING["running"] or FENJING["done"]): return
        if _fj_running(outdir, video):   # 本目录已有分镜进程在跑（含重启后凭 pid 文件认出）
            dur=FENJING.get("duration") or 0
            if not dur:
                try: dur=float(subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",video],capture_output=True,text=True).stdout.strip() or 0)
                except Exception: dur=0
            nn,det,samp,ph=_fj_progress(outdir,dur)
            FENJING.update(running=True,done=False,video=video,outdir=outdir,err="",keyframes=nn,det_pct=det,samp_pct=samp,pct=_fj_overall(det,samp),duration=dur,phase=ph)
            def watch_detached():   # 无句柄的登记进程：轮询 pid 文件，退出后按磁盘产物落定，绝不把 running 悬死
                while _fj_running(outdir, video): time.sleep(5)
                nn2,det2,samp2,ph2=_fj_progress(outdir,dur)
                FENJING.update(keyframes=nn2,det_pct=det2,samp_pct=samp2,pct=_fj_overall(det2,samp2),phase=ph2)
                _rt.clear_pidfile(outdir)
                if list(Path(outdir).glob("*.json")): FENJING.update(running=False,done=True,pct=100,det_pct=100,samp_pct=100,phase="完成")
                elif FENJING.get("video")==video: FENJING.update(running=False,done=False,err=_fj_fail_read(outdir) or "分镜进程已退出（未见汇总json，可能失败或被停）")
            _TH.Thread(target=watch_detached,daemon=True).start(); return
        if list(Path(outdir).glob("*.json")):
            _fj_fail_clear(outdir); _rt.clear_pidfile(outdir)
            FENJING.update(running=False,done=True,pct=100,video=video,outdir=outdir,err=""); return
        try:
            dur=float(subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",video],capture_output=True,text=True).stdout.strip() or 0)
        except Exception: dur=0
        os.makedirs(outdir,exist_ok=True)
        _fj_stop(outdir)   # 覆盖/重跑：先停掉本目录上一轮还在跑的分镜，保证同一目录只有一个
        _fj_fail_clear(outdir)   # 新一轮开始前清掉上一轮失败标记，避免旧 err 残留
        try: os.unlink(outdir+"/.progress")   # 清旧心跳文件（无 .json 后缀：pathlib.glob("*.json") 会匹配点文件，必须去掉后缀才不污染完成判定）
        except OSError: pass
        cmd=[_EXTRACT_PY,str(_EXTRACT_SCRIPT),"-i",video,"-o",outdir,
             "--scene-threshold","0.35","--min-shot-seconds","0.4","--analysis-fps","4.0",
             "--image-width","640","--analysis-width","320","--dedup-threshold","12","--dedup-window","4",
             "--strong-min","28","--decoder","pyav","--detector-pipeline","ffmpeg-scale","--skip-overviews","--clean-output"]
        try:
            logf=open(outdir+"/_fenjing.log","wb",buffering=0)
            proc=subprocess.Popen(cmd,stdout=logf,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,start_new_session=True,env=dict(os.environ,DETECTOR_PROGRESS="1",FJ_PROGRESS_FILE=outdir+"/.progress"))
        except Exception as e:
            FENJING.update(running=False,done=False,err="启动失败:"+str(e)[:120]); return
        _rt.write_pidfile(outdir, proc.pid, {"video": video, "stem": stem})
        FENJING.update(proj=_cur_id(),running=True,done=False,pct=0,keyframes=0,duration=dur,err="",out=outdir,started=int(time.monotonic()),video=video,outdir=outdir)
        FJ_PROC=proc
    if proc is None: return
    def monitor():
      try:
        while proc.poll() is None:
            nn,det,samp,ph=_fj_progress(outdir,dur); FENJING.update(running=True,keyframes=nn,det_pct=det,samp_pct=samp,pct=_fj_overall(det,samp),phase=ph); time.sleep(1)
        nn,det,samp,ph=_fj_progress(outdir,dur); FENJING.update(keyframes=nn,det_pct=det,samp_pct=samp,phase=ph)
        global FJ_PROC
        if FJ_PROC is proc: FJ_PROC=None
        _rt.clear_pidfile(outdir)
        if proc.returncode==0:
            _fj_fail_clear(outdir); FENJING.update(running=False,done=True,pct=100,det_pct=100,samp_pct=100,phase="完成")
        else:
            tail=_fj_log_tail(outdir)
            msg="分镜失败(退出码%s)"%proc.returncode+("："+tail if tail else "")
            _fj_fail_write(outdir, msg)   # 落盘标记：重启/换项目后仍能按目录还原"失败"而非误判 running
            FENJING.update(running=False,done=False,err=msg,pct=_fj_overall(det,samp))
      except Exception as _e:
        FENJING.update(running=False,done=False,err="分镜监视异常:"+str(_e)[:80])
    threading.Thread(target=monitor,daemon=True).start()
def _fenjing_view():
    """按【当前项目】分镜产物派生状态：运行中给实时(分镜/抽帧两段)；有汇总json=完成100；否则0。重启/换标签页不失真。

    running 与 err 互斥：只要判为运行中就把 err 清空；只有进程确已退出且无产物时才读失败标记。"""
    vid=PR.get("src_video","")
    blank={"running":False,"done":False,"pct":0,"det_pct":0,"samp_pct":0,"phase":"","keyframes":0,"duration":0,"err":"","out":"","started":0,"video":"","outdir":""}
    if not vid or not Path(vid).exists(): return blank
    stem=_fj_stem(vid); outdir=str(fj_dir(vid))   # 与 start_fenjing 同源，按当前项目解析
    alive=_fj_running(outdir, vid)
    if FENJING.get("video")==vid and FENJING.get("running"):
        if not alive:
            FENJING.update(running=False,done=False)   # 进程已没：落到下面按磁盘产物/失败标记判定
        else:
            snap=dict(FENJING); snap["err"]=""          # 运行中绝不带 err
            return snap
    if alive:
        dur=FENJING.get("duration") or 0
        if not dur:
            try: dur=float(subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=nw=1:nk=1",vid],capture_output=True,text=True).stdout.strip() or 0)
            except Exception: dur=0
        nn,det,samp,ph=_fj_progress(outdir,dur)
        return {"running":True,"done":False,"pct":_fj_overall(det,samp),"det_pct":det,"samp_pct":samp,"phase":ph,"keyframes":nn,"duration":dur,"err":"","out":outdir,"started":FENJING.get("started",0),"video":vid,"outdir":outdir}
    dur=FENJING.get("duration") if FENJING.get("video")==vid else 0
    if list(Path(outdir).glob("*.json")):
        _fj_fail_clear(outdir)   # 产物齐全即成功，清掉可能的旧失败标记
        nn,_,_,_=_fj_progress(outdir,dur or 1)
        # 注意：不写回 FENJING（全局单槽，覆盖会抹掉其他项目正在运行的状态——261211 p006 假"停了"根因）
        return {"running":False,"done":True,"pct":100,"det_pct":100,"samp_pct":100,"phase":"完成","keyframes":nn,"duration":dur,"err":"","out":outdir,"started":0,"video":vid,"outdir":outdir,"proj":_cur_id()}
    nn,det,samp,ph=_fj_progress(outdir,dur or 0)
    return {"running":False,"done":False,"pct":_fj_overall(det,samp),"det_pct":det,"samp_pct":samp,"phase":ph,"keyframes":nn,"duration":dur,"err":_fj_fail_read(outdir),"out":outdir,"started":0,"video":vid,"outdir":outdir}
def _maybe_start_fenjing(video):
    try: start_fenjing(video)
    except Exception: pass


# ── 分镜墙（人工审片）：网页审阅分镜 → 删片头/片尾/废镜头 → 同目录落盘 keyframes_edited.json ──
#   修订版与抽取器产物【同构】；start_script 本来就取"最新 mtime 的 keyframes_*.json"，
#   因此修订版在【下一次】剧本生成时自动生效（索引指纹变化 → 旧 run 不复用，视为新 run）。
#   重跑分镜抽帧会产出更新的原始索引 → 修订自动失效（墙上黄条提示：放弃修订 或 重新保存）。
#   原始分镜 json 永不改动：非破坏、可回退。
FJ_EDITED="keyframes_edited.json"
_FJ_IMG_DIR={}   # kf_img 专用：分镜目录解析缓存（pid|片名 → outdir），免每图一次 _fenjing_view（读日志+扫目录）
def _fj_orig(od):
    """当前最新的原始分镜索引（排除修订版文件）。"""
    kfs=[p for p in Path(od).glob("keyframes_*.json") if p.name!=FJ_EDITED]
    return max(kfs,key=lambda p:p.stat().st_mtime) if kfs else None
FJ_BLOCK="frame_blocklist.json"   # 输入侧内容风控黑名单：probe=脚本探测/manual=人工标记。只影响"送模型的帧"，不动分镜索引、不重切窗
def _fj_od():
    """分镜目录（沿用 kf_img 的解析缓存，免每请求读日志扫目录）。"""
    key=(_cur_id() or "")+"|"+str(PR.get("src_video",""))
    od=_FJ_IMG_DIR.get(key)
    if not od or not Path(od).is_dir():
        fv=_fenjing_view(); od=fv.get("outdir") or ""
        if od and Path(od).is_dir(): _FJ_IMG_DIR[key]=od
        else: od=""
    return od
def _fj_block_file():
    od=_fj_od()
    return (Path(od)/FJ_BLOCK) if od else None
def _fj_block_load():
    """→ ({帧名:{"src","http","rid","note"...}}, meta, 文件Path|None)。

    meta = {"shots":{镜号:{"group","http","rid","drilled","blocked","ghost"...}},
            "cleared":{帧:{"via","http","rid"...}}, "unknown":{帧:{...}}, "windows":{窗:{...}}}
    墙档没有证据时回落到当前 run 的 raw_plot/blocked.json（probe 的原始产物）。"""
    fp=_fj_block_file()
    meta={"shots":{},"cleared":{},"unknown":{},"windows":{}}
    if not fp: return {},meta,None
    j={}
    if fp.is_file():
        try: j=json.loads(fp.read_text(encoding="utf-8"))
        except Exception: return {},meta,fp
    it=j.get("items") if isinstance(j,dict) else None
    if isinstance(it,dict):
        items={str(k):(v if isinstance(v,dict) else {"src":"probe"}) for k,v in it.items()}
    elif isinstance(j,dict) and isinstance(j.get("blocked"),list):
        items={str(k):{"src":"probe"} for k in j["blocked"]}
    else:
        items={}
    for k in meta:
        v=j.get(k) if isinstance(j,dict) else None
        if isinstance(v,dict) and v: meta[k]=v
    if isinstance(j,dict):
        sv=j.get("shots") or j.get("shot_verdicts")
        if isinstance(sv,dict) and sv and not meta["shots"]: meta["shots"]=sv
    if not (meta["shots"] or meta["cleared"] or meta["unknown"] or items):
        bp=_run_blocked_json()
        if bp:
            try:
                b=json.loads(bp.read_text(encoding="utf-8"))
                for f in b.get("blocked") or []: items.setdefault(str(f),{"src":"probe"})
                if isinstance(b.get("frame_evidence"),dict):
                    for k,v in b["frame_evidence"].items(): items.setdefault(str(k),v)
                for k,nk in (("shot_verdicts","shots"),("cleared_evidence","cleared"),
                             ("unknown_evidence","unknown"),("windows","windows")):
                    if isinstance(b.get(k),dict) and not meta[nk]: meta[nk]=b[k]
            except Exception: pass
    return items,meta,fp


def _run_blocked_json():
    """当前 run 的 raw_plot/blocked.json（probe 产出，供墙端回落到逐条证据）。"""
    try:
        ds=_script_disk_state(PR.get("src_video","")) or {}
        q=Path(ds.get("outdir") or "")/"raw_plot"/"blocked.json"
        return q if q.is_file() else None
    except Exception:
        return None
def _fj_block_save(fp,items,meta=None):
    tmp=fp.with_name(fp.name+".tmp")
    doc={"updated":time.strftime("%Y-%m-%d %H:%M:%S"),"items":items}
    for k in ("shots","cleared","unknown","windows"):
        if (meta or {}).get(k): doc[k]=meta[k]
    tmp.write_text(json.dumps(doc,ensure_ascii=False,indent=1),encoding="utf-8")
    tmp.replace(fp)
def _fj_pick(od):
    """返回 (在用索引, 在用者是修订版, 修订版被新抽取压过)。与 start_script 同规则：mtime 最新者优先。"""
    op=_fj_orig(od); ep=Path(od)/FJ_EDITED
    if ep.is_file() and (not op or ep.stat().st_mtime>op.stat().st_mtime): return ep,True,False
    if ep.is_file(): return (op or ep),False,bool(op)
    return op,False,False


# ── 剧本生成（通道 v20）：材料齐后点「生成剧本」→ 自动切窗 + 并行全片 + 合并 + 写回① ──
SCRIPT_DIR=ROOT/"src/film_narrator/scriptgen/pipeline"
SP_SCRIPT=SCRIPT_DIR/"generate_plot.py"
COMBINE=SCRIPT_DIR/"combine_plots.py"
PROMPT_MAIN=SCRIPT_DIR/"prompts/plot_prompt.md"
PROMPT_LISTEN=SCRIPT_DIR/"prompts/plot_prompt_听写版.md"   # 无字幕片：台词逐句听写＋自报时间戳（261210 实装）
WINDOW_TOOL=ROOT/"src/film_narrator/scriptgen/windowing/make_windows.py"
WINDOW_MAX_UNITS=100   # 台词闸（句/窗）：抬到≥100→退化为按帧切(约32窗，回到没喂字幕那次的量级)；调小→窗更多、台词更碎。帧闸仍170。0=沿用脚本默认40
PROBE_PY=ROOT/"src/film_narrator/scriptgen/windowing/probe_moderation.py"   # 输入侧违规帧探测（B类自动补救用）
SCRIPT_PY=_pipeline_py(("SCRIPT_PY",))
# ── 目录规范（261209 改两层；业界标准＝共享素材池 ＋ 项目工作区，见 docs/pipeline.md）────────────
#   共享层：按"片"归置、跨项目复用、重算代价高 → 留在 output/（绝不进项目目录，避免同片重复 2G 视频＋300M 帧）
#     output/01_预处理/上传素材/<片名>.mp4 · output/03_分镜/<片名>/keyframes · output/04_角色表/资料 · input/OCR字幕
#   项目层：某项目的一次次产出 → projects/<id>/产物/{剧本,定稿,角色表,解说稿,成片}（可整体打包/删除/迁移）
#   读一律「新位置优先 ＋ 回落旧 output/」：迁移前写下的旧 profile/记录不会因为换布局而解析不到。
SCRIPT_OUT_LEGACY=ROOT/"output/05_剧本"
OUT_LEGACY={"剧本":SCRIPT_OUT_LEGACY,"定稿":SCRIPT_OUT_LEGACY,"角色表":ROOT/"output/04_角色表/最终表",
            "解说稿":ROOT/"output/06_解说稿","成片":ROOT/"output/07_视频"}
def _out_new(kind,pid=None):
    """该类别的写入目录：有当前项目→projects/<id>/产物/<kind>；无项目→旧 output/ 位置（老模式不变）。"""
    cid=pid or _cur_id()
    if cid and (PROJECTS/cid).is_dir(): return PROJECTS/cid/"产物"/kind
    return OUT_LEGACY[kind]
def out_dirs(kind,pid=None):
    """该类别的全部可读目录（新→旧，去重）。"""
    out=[]
    for d in (_out_new(kind,pid),OUT_LEGACY.get(kind)):
        if d and str(d) not in out: out.append(d)
    return out
def out_write(kind,pid=None):
    d=_out_new(kind,pid)
    try: d.mkdir(parents=True,exist_ok=True)
    except Exception: pass
    return d
def out_root(pid=None):
    cid=pid or _cur_id()
    return PROJECTS/cid/"产物" if cid and (PROJECTS/cid).is_dir() else ROOT/"output"
def out_ok(fp,kind=None):
    """写/读校验：路径必须落在本项目 产物/（或老模式的 output/）之下，防串项目。"""
    try: q=str(Path(fp).resolve())
    except Exception: return False
    bases=[str(out_root(pid=None))]+([str(OUT_LEGACY[kind])] if kind else [])
    if not kind: bases.append(str(ROOT/"output"))
    return any(q==b or q.startswith(b+os.sep) for b in bases)
def _video_pool():
    """可复选的视频列表：本项目 素材/视频 优先，再补旧全局「上传素材」池。
       261209 素材按项目独立后，不再把别的项目的片子列进选择器（input/电影 只作旧别名，不参与列表）。"""
    seen=set(); out=[]
    for d in [x for x in src_dirs("视频") if str(x)!=str(ROOT/"input/电影")]:
        try:
            for q in d.glob("*.mp4"):
                if str(q) in seen: continue
                seen.add(str(q)); out.append(q)
        except Exception: pass
    return sorted(out,key=lambda q:-q.stat().st_mtime)
def _clone_material(sid,cid):
    """项目复制时把源项目素材带进新项目：优先 APFS 克隆(cp -c)，退化硬链接，再退化复制。
       新项目目录里是独立文件条目，删项目不会伤到源项目；字节不翻倍（同盘克隆/硬链接）。"""
    import shutil
    import subprocess as _sp
    for kind in ("视频","字幕"):
        for d in src_dirs(kind,sid):
            if not d.is_dir(): continue
            tgt=_src_new(kind,cid); tgt.mkdir(parents=True,exist_ok=True)
            for q in d.iterdir():
                if not q.is_file(): continue
                dst=tgt/q.name
                if dst.exists(): continue
                try:
                    if _sp.run(["cp","-c",str(q),str(dst)],capture_output=True).returncode==0: continue
                except Exception: pass
                try: os.link(str(q),str(dst)); continue
                except Exception: pass
                try: shutil.copy2(str(q),str(dst))
                except Exception: pass
            break
    # 分镜是"父目录/分镜/<视频名>/…"结构：按相对路径镜像，逐个 <视频名> 子目录复制到 新项目/素材/分镜/<视频名>
    # （旧写法 copytree(父目录 → 父目录名) 会多套一层"分镜/分镜"导致 _fenjing_view 找不到 json）
    _dst_fj=_src_new("分镜",cid); _dst_fj.mkdir(parents=True,exist_ok=True)
    for d in src_dirs("分镜",sid):
        if not d.is_dir(): continue
        for sub in d.iterdir():
            if sub.is_dir():
                try: shutil.copytree(str(sub),str(_dst_fj/sub.name),dirs_exist_ok=True)
                except Exception: pass
        break
        break
def _run_dirs(pat="run_*"):
    """所有剧本运行目录：项目 产物/剧本 优先，再扫旧 output/05_剧本（迁移后历史仍可续跑/对比）。"""
    seen=set(); out=[]
    for d in out_dirs("剧本"):
        try:
            for q in d.glob(pat):
                if q.is_dir() and str(q) not in seen: seen.add(str(q)); out.append(q)
        except Exception: pass
    return out
# ── 素材层（261209 二次修正：一部片子＝一个项目，素材跟着项目走；只有脚本共用）────────
#   写入：projects/<id>/素材/{视频,字幕,分镜}；角色表的输入/中间件在 projects/<id>/产物/角色表/资料/
#   读取：本项目新位置优先，再回落旧的全局池（output/01_预处理、output/03_分镜、input/OCR字幕、output/04_角色表/资料），
#         迁移前的旧记录与命令行直跑都不会瞎。
def _src_new(kind,pid=None):
    cid=pid or _cur_id()
    if cid and (PROJECTS/cid).is_dir():
        return (PROJECTS/cid/"产物"/"角色表"/"资料") if kind=="角色表资料" else (PROJECTS/cid/"素材"/kind)
    return SRC_LEGACY[kind][0]
def src_write(kind,pid=None):
    d=_src_new(kind,pid)
    try: d.mkdir(parents=True,exist_ok=True)
    except Exception: pass
    return d
def src_dirs(kind,pid=None):
    out=[]; seen=set()
    for d in [_src_new(kind,pid)]+SRC_LEGACY.get(kind,[]):
        if str(d) in seen: continue
        seen.add(str(d)); out.append(d)
    return out
def src_find(fname,kind,pid=None):
    """按文件名在素材层找（新→旧）；用于历史绝对路径失效时的兜底。"""
    nm=os.path.basename(str(fname))
    for d in src_dirs(kind,pid):
        q=d/nm
        if q.is_file(): return q
    return None
def _proj_skeleton(pid):
    """新项目预建两层骨架，免得各处再 mkdir 竞争。"""
    for k in ("视频","字幕","分镜"):
        try: (PROJECTS/pid/"素材"/k).mkdir(parents=True,exist_ok=True)
        except Exception: pass
    for k in ("剧本","定稿","解说稿","成片"):
        try: (PROJECTS/pid/"产物"/k).mkdir(parents=True,exist_ok=True)
        except Exception: pass
    for k in ("名单","网站资料","生成","运行日志"):
        try: (PROJECTS/pid/"产物"/"角色表"/"资料"/k).mkdir(parents=True,exist_ok=True)
        except Exception: pass
def _clone_tree(src, dst):
    """整目录克隆进新项目：单次递归克隆，绝不逐文件 fork。

    逐文件 cp -c 对上万小文件会 fork 上万个进程(实测 p001 14309 文件≈100~200s)；
    改成一条 `cp -Rc src/. dst`(BSD/APFS 克隆) 一个进程搞定(实测≈2s、不占额外空间)。
    退化顺序：BSD cp -Rc → GNU cp -R --reflink=auto → shutil.copytree(跨盘/Windows)。"""
    import shutil, subprocess as _sp
    src=str(src).rstrip("/"); dst=str(dst)
    Path(dst).mkdir(parents=True, exist_ok=True)
    for cmd in (["cp","-Rc",src+"/.",dst], ["cp","-R","--reflink=auto",src+"/.",dst]):
        try:
            if _sp.run(cmd,capture_output=True).returncode==0: return
        except Exception: pass
    shutil.copytree(src, dst, dirs_exist_ok=True)


_IMPORTS={}          # cid -> {"pct":int,"err":""}；存在即"导入中"，err 非空=失败
_IMPORTS_LOCK=threading.Lock()
def _import_set(cid, **kw):
    with _IMPORTS_LOCK:
        st=_IMPORTS.setdefault(cid,{"pct":0,"err":""}); st.update(kw)
def _import_pop(cid):
    with _IMPORTS_LOCK: _IMPORTS.pop(cid, None)
def _import_get(cid):
    with _IMPORTS_LOCK: return dict(_IMPORTS[cid]) if cid in _IMPORTS else None

def _do_import(cid, srcp, dst, prefixes, src):
    """后台线程：克隆整目录 → 改写绝对路径 → 定稿 profile/index → 清除导入中标记。"""
    try:
        _import_set(cid, pct=15)
        _clone_tree(srcp, dst)
        _import_set(cid, pct=70)
        _proj_skeleton(cid)
        _pi.rewrite_imported_json(dst, prefixes, str(dst))
        dp=dst/"profile.json"
        try: prof=json.loads(dp.read_text(encoding="utf-8"))
        except Exception: prof=dict(src)
        nm=(prof.get("name") or "").strip() or (prof.get("film") or "").strip() or cid
        prof["name"]=nm; prof["film"]=(prof.get("film") or "").strip() or nm
        savej(dp, prof)
        lst=_projects_load()
        for it in lst:
            if it.get("id")==cid:
                it["name"]=nm; it["film"]=prof.get("film",nm); it["src_video"]=prof.get("src_video","")
        savej(PROJECTS/"index.json",lst)
        _import_pop(cid)
    except Exception as e:
        _import_set(cid, err=("导入失败：%s"%str(e)[:180]))


# 密钥不再硬编码：见 core/secrets.py（进程环境变量 → ~/.film-narrator/config.toml [providers.*]）
SCRIPT={"running":False,"done":False,"stopped":False,"stopreq":False,"step":"","err":"",
        "out":"","log":[],"started":0,"elapsed":0,"windows_total":0,"windows_done":0,
        "outdir":"","video":"","procs":[]}
SCRIPT_PROC=None

def _script_key():
    # omni 专用 key 优先：config.toml [plot].api_key / 环境变量 SCRIPT_API_KEY（账号拆分，omni 与文本模型分线）
    return (_sec("SCRIPT_API_KEY","QWEN_API_KEY","DASHSCOPE_API_KEY","LLM_API_KEY")
            or _llm_cfg().get("SCRIPT_API_KEY","") or os.getenv("QWEN_API_KEY",""))
def _script_model():
    return models.PLOT_MODEL
def _script_api_base():
    return _llm_cfg().get("SCRIPT_API_BASE") or "https://dashscope.aliyuncs.com/compatible-mode/v1"
def _script_conc():
    try: return max(1,int(_llm_cfg().get("SCRIPT_CONCURRENCY") or 6))
    except Exception: return 4

def _base_provider(base):
    """服务商识别与密钥回落都在 core 里实现，CLI 的 doctor 走同一套。"""
    return model_check.provider(base)


def _text_profile(task):
    """文本任务当前生效的模型档案 {model, base, key, id}。

    直接复用登记层的 target()：界面显示与生成执行走同一个解析器，
    不存在"两条路径各自兜底"导致所见非所跑的可能。
    """
    model, base, key = registry.target(task)
    if not model:
        return {}
    return {"model": model, "base": base, "key": key, "label": model,
            "id": registry.current_id(task)}


def _plot_profile():
    models.ensure("plot", [], models.plot_defaults())   # [plot] 块给 plot.json 首值
    custom = models.read("plot")
    model = custom.get("model") or models.PLOT_MODEL
    base, key = _script_api_base(), _script_key()
    prof = dict(models.DEFAULT, model=model, base=base, key=key,
                units=custom.get("units", WINDOW_MAX_UNITS),
                concurrency=custom.get("concurrency", _script_conc()))
    for k in ("frames", "units", "output", "concurrency", "thinking", "budget"):
        if k in custom: prof[k] = custom[k]
    prof["dashscope"] = (model == models.PLOT_MODEL and
                         base == "https://dashscope.aliyuncs.com/compatible-mode/v1")
    return prof

def _slog(x):
    SCRIPT["log"].append(time.strftime("[%H:%M:%S] ")+str(x)); SCRIPT["log"]=SCRIPT["log"][-160:]

def _script_disk_state(vp):
    """磁盘派生的「上次运行」：跑完/跑到的进度固定在这里，服务重启、换标签页都不失真。
    只有点「重跑」（fresh）才归档旧目录、从零开始；其余情况一律只读、不改写任何产物。"""
    if not vp: return None
    best=None
    try:
        for q in _run_dirs():
            mp=q/"web_run.json"
            if not mp.is_file(): continue
            try: j=json.loads(mp.read_text(encoding="utf-8"))
            except Exception: continue
            if j.get("video")!=vp: continue
            try: nd=len(list((q/"raw_plot"/"parsed").glob("*.json")))
            except Exception: nd=0
            if nd<=0: continue
            nt=0
            try: nt=len(json.loads((q/"window_segments.json").read_text(encoding="utf-8")).get("sceneSegments") or [])
            except Exception: nt=0
            stt=int(j.get("started") or 0)
            if best is None or (nd,stt)>best[0]: best=((nd,stt),q,j,nt,nd)
    except Exception: return None
    if not best: return None
    _,q,j,nt,nd=best
    marked=q/"raw_plot"/"combined"/"raw_plot_combined_marked.txt"
    full=bool(nt and nd>=nt); fin=full and marked.is_file()
    tg=j.get("tag") or re.sub(r"^run_(三层票v20_)?web_","",q.name)
    tail="，剧本已就绪" if fin else ("，已完成但未合并（点「▶ 生成剧本」只补合并）" if full else "，未跑完的窗点「▶ 生成剧本」会自动续跑")
    try: _dt=time.strftime("%m-%d %H:%M",time.localtime(q.stat().st_mtime))
    except Exception: _dt=""
    lg=["[磁盘 %s] 上次运行 %s：%s%s"%(_dt,tg, ("已完成 %d/%d 窗"%(nd,nt)) if nt else ("已完成 %d 窗（切窗清单缺失）"%nd), tail)]
    try:
        for sub in ("logs","raw_plot/logs"):
            dd=q/sub
            if dd.is_dir():
                f=max(dd.glob("*.log"), key=lambda x:x.stat().st_mtime, default=None)
                if f: lg.append("[磁盘 %s] %s 末行：%s"%(_dt,f.name, f.read_text(encoding="utf-8",errors="replace").strip().splitlines()[-1][:200]))
                break
    except Exception: pass
    return {"proj":j.get("proj") or "","outdir":str(q),"video":vp,"tag":tg,"started":j.get("started") or 0,
            "windows_total":nt,"windows_done":nd,"running":False,"done":fin,"stopped":not fin,"stopreq":False,
            "step":("已完成" if fin else "生成剧本"),"out":(str(marked) if fin else ""),"err":"",
            "elapsed":0,"procs":[],"log":lg}

def _srt_to_transcript(sp, out):
    """SRT → make_windows 需要的 [起-止] 台词 行格式。"""
    lines=[]
    try:
        for ls,ti in _srt_iter(Path(sp).read_text(encoding="utf-8",errors="replace")):
            m=re.search(r'([\d:.,]+)\s*-->\s*([\d:.,]+)', ls[ti])
            if not m: continue
            a=_srtsec(m.group(1)); b=_srtsec(m.group(2))
            txt=" ".join(x.strip() for x in ls[ti+1:] if x.strip())
            if txt: lines.append("[%g-%g] %s"%(a,b,txt))
    except Exception: pass
    Path(out).write_text("\n".join(lines)+"\n",encoding="utf-8")
    return len(lines)

def _set_script_pointers(marked, sview, clear_json=False):
    """把①内容理解数据源切到本次 v20 产物；旧剧本的编辑覆盖层备份后清空（行号已变，留着会串场）。
    clear_json：外部导入时用，必须清掉旧的 script_json，否则 parse_script 仍会优先读旧 JSON 而看不到新稿。"""
    cfg=loadj(CFG_FP,{}); cfg["script_marked"]=str(marked)
    if sview: cfg["script_json"]=str(sview)
    elif clear_json: cfg["script_json"]=""
    savej(CFG_FP,cfg)
    try: PR.update(cfg)   # 内存同步：写回后立即对 /api/script 可见，不依赖项目切换重载
    except Exception: pass
    for fp in (EDITS,RSTATE):
        try:
            if fp.exists():
                bak=fp.with_name(fp.stem+"_剧本切换前_"+time.strftime("%y%m%d_%H%M%S")+fp.suffix)
                fp.rename(bak)
        except Exception: pass

def start_script(fresh=False,listen=False,force=False,regen_ok=False):
    if SCRIPT["running"]: return {"err":"剧本正在生成"}
    vp=PR.get("src_video",""); sp=PR.get("ocr_srt",""); rp=PR.get("role_table","")
    if not (vp and Path(vp).exists()): return {"err":"请先上传视频"}
    fv=_fenjing_view()   # 与 /api/fenjing_status 同源：磁盘产物派生，重启/换标签页都不失真
    if not fv.get("done"): return {"err":"还差：分镜（等待分镜完成）"}
    if not (sp and Path(sp).exists()):
        # 无字幕：不再硬拦——先回 confirm 让前端弹窗，用户点确定才切"听写管线"（plot_prompt_听写版＋引擎裸跑）
        if not listen: return {"confirm":"no_srt","msg":"没有字幕文件，台词文本和时间戳会不准确。\n确定要生成吗？"}
        sp=""
    if sp and Path(sp).exists() and not force:        # 有字幕但覆盖度太低 → web 确认后才继续（不硬拦）
        h=_srt_health(sp,vp)
        if h and h.get("dur") and h.get("ratio") is not None and h["ratio"]<0.9:
            return {"confirm":"low_srt_cover","cover_pct":int(h["ratio"]*100),
                    "msg":"字幕只覆盖了影片前 %d%%，剩下那段没有字幕。\n没字幕的地方，台词的内容和时间只能靠模型听音频猜——文本可能抄错，时间也可能偏。\n建议先把字幕补全再跑。仍要继续吗？"
                          %(int(h["ratio"]*100),)}
    if not regen_ok:                              # 重新生成会改写剧本：下游产物与行号都会失配（独立标志位，不与字幕确认互相顶掉）
        _dn=[]
        for _k,_nm in (("定稿","定稿"),("解说稿","解说稿")):
            try:
                _dd=out_write(_k)
                if _dd and Path(_dd).is_dir() and any(Path(_dd).glob("*")): _dn.append(_nm)
            except Exception: pass
        try:
            if _pf.rows_fp().exists(): _dn.append("剪辑表")
        except Exception: pass
        try:
            if any(Path(_pf.out_dir()).glob("*.mp4")): _dn.append("成片")
        except Exception: pass
        if _dn:
            return {"confirm":"regen_script","downstream":"、".join(_dn),
                    "msg":"重新生成＝把剧本生产管线再跑一遍，会覆盖当前剧本。\n而下面这些产物描述的还是旧剧本：%s，重生成后会与剧本脱钩。\n想保住现有成片：先到「项目」复制一份，在副本里重新生成。\n仍要就地重新生成吗？"%("、".join(_dn))}
    if not (rp and Path(rp).exists()): return {"err":"还差：角色表（先生成角色表）"}
    outdir0=Path(fv.get("outdir") or "")
    kfdir=outdir0/"keyframes"
    kfs=sorted(outdir0.glob("keyframes_*.json"),key=lambda p:p.stat().st_mtime) if outdir0.exists() else []
    if not kfdir.exists() or not kfs: return {"err":"分镜产物不完整（缺关键帧索引）"}
    kfidx=kfs[-1]
    tag=time.strftime("%y%m%d_%H%M%S")
    if FENJING.get("video") and FENJING.get("video")!=vp: return {"err":"分镜结果属于另一部片子，请先对本项目视频完成分镜"}
    # 输入指纹：视频/关键帧索引/字幕/角色表任一变化 → 旧窗结果不再复用（切窗结果会变）
    def _fp1(x):
        try: st=Path(x).stat(); return "%s:%d:%d"%(Path(x).name,int(st.st_mtime),int(st.st_size))
        except Exception: return ""
    sig={"video":vp,"kfidx":kfidx.name,"srt":_fp1(sp),"role":_fp1(rp)}
    profile=_plot_profile()
    if profile["model"] != models.PLOT_MODEL:
        return {"err":"剧情理解仅支持 qwen3.8-omni-flash，请在模型设置中恢复默认配置"}
    if not profile["key"]: return {"err":"请先在 config.toml 的 [providers.dashscope] 配置 api_key"}
    sig["profile"]=models.fingerprint(profile)
    if fresh:   # 全新重跑：该视频所有运行目录归档为 作廢重跑_*（不删除，可回滚）
        try:
            for q in _run_dirs():
                mp=q/"web_run.json"
                try: j=json.loads(mp.read_text(encoding="utf-8")) if mp.is_file() else {}
                except Exception: j={}
                if j.get("video")==vp:
                    dst=q.parent/("作廢重跑_%s"%q.name); k=0        # 就地归档：留在它原本所属的层（项目或旧 output）
                    while dst.exists(): k+=1; dst=q.parent/("作廢重跑_%s_%d"%(q.name,k))
                    q.rename(dst)
        except Exception: pass
        try:   # 重跑即换稿：先摘掉①的数据源指针，界面留白；跑完由 _set_script_pointers 重新挂上
            cfg=loadj(CFG_FP,{}); cfg["script_marked"]=""; cfg["script_json"]=""
            savej(CFG_FP,cfg); PR.update(cfg)
        except Exception: pass
    # 断点续跑（261209 改）：同视频＋同关键帧索引＋同字幕 ＋有已完成窗 → 复用「完成窗最多」的目录。
    #   · 角色表变化【不再阻断】：它只是人名/关系先验，改一个字不该让几十窗结果作废重跑（那是白烧钱）；
    #     旧窗按当时角色表生成，仅记一条提示。要连旧窗一起按新表重出，请点「重跑」。
    #   · 分镜索引/字幕变化仍阻断：那会改变切窗与台词回填，旧窗确实不可复用。
    reuse=None; skipn=0; rolechg=False
    if not fresh:
        try:
            cands=[]
            for q in _run_dirs():
                mp=q/"web_run.json"
                if not mp.is_file(): continue
                try: j=json.loads(mp.read_text(encoding="utf-8"))
                except Exception: continue
                if j.get("video")!=vp or j.get("kfidx")!=sig["kfidx"] or j.get("srt")!=sig["srt"]: continue
                if j.get("profile") != sig["profile"]:
                    # Legacy window files predate profile fingerprints.
                    if j.get("profile") or not profile["dashscope"]: continue
                try: np=len(list((q/"raw_plot"/"parsed").glob("*.json")))
                except Exception: np=0
                if np>0: cands.append((np,q,j.get("tag") or re.sub(r"^run_(三层票v20_)?web_","",q.name),j.get("role","")))
            if cands:
                np,q,tg,rl=max(cands,key=lambda x:x[0]); reuse=q; tag=tg; skipn=np
                rolechg=bool(rl and rl!=sig["role"])
        except Exception: pass
    outdir=reuse or (out_write("剧本")/("run_web_"+tag))   # 新运行一律写进本项目 产物/剧本
    try: Path(outdir).mkdir(parents=True,exist_ok=True)
    except Exception: pass
    try: savej(Path(outdir)/"web_run.json",dict(sig,tag=tag,proj=_cur_id(),started=int(time.monotonic())))
    except Exception: pass
    if rolechg: _slog("提示：角色表自上次运行后已修改，已完成的 %d 窗沿用当时角色表；如需按新表全部重出请点「重跑」。"%skipn)
    SCRIPT.update(proj=_cur_id(),running=True,done=False,stopped=False,stopreq=False,step="切窗",err="",out="",
                  log=[],started=int(time.monotonic()),elapsed=0,windows_total=0,windows_done=0,
                  outdir=str(outdir),video=vp,procs=[])
    _TH.Thread(target=_script_pump,args=(vp,sp,rp,str(kfdir),str(kfidx),str(outdir),tag,profile),daemon=True).start()
    return {"ok":True,"tag":tag,"resumed":bool(reuse),"skip":skipn}

_LIVE_LOCK=_TH.Lock()
def _live_merged(sv):
    """生成中读增量结果：临时把数据源指到运行目录、剥掉编辑层，读完即还原（模块级，避免污染 handler 作用域）。"""
    global EDITS,RSTATE
    with _LIVE_LOCK:
        _oj,_oe,_or=PR.get("script_json"),EDITS,RSTATE
        try:
            PR["script_json"]=str(sv); EDITS=Path("/__none__"); RSTATE=Path("/__none__")
            return merged()
        finally:
            PR["script_json"]=_oj; EDITS,RSTATE=_oe,_or

def _no_final_script():
    """没有正式稿（未跑完/未切指针）→ 审校类写入一律拒绝：预览稿行号是半份的，写进去必串场。"""
    mp=PR.get("script_marked","") or loadj(CFG_FP,{}).get("script_marked","")   # 内存与磁盘 config 两处都认
    return not (mp and Path(mp).is_file())

def _script_preview_view():
    """跑一半断掉时也能看到已生成的窗：取当前视频「已完成窗最多」的运行目录里的部分合并稿。
    只读预览——不写 config 的 script_marked 指针（正式合并完成时才切数据源，
    否则编辑层 EDITS/RSTATE 的行号会跟半份稿错位）。parsed 比合并稿新时先静默补跑一次合并。"""
    ds=_script_disk_state(PR.get("src_video",""))
    if not ds: return None
    raw=Path(ds["outdir"])/"raw_plot"; sv=raw/"combined"/"studio_view.json"
    try:
        newest=max((f.stat().st_mtime for f in (raw/"parsed").glob("*.json")), default=0)
        if newest and (not sv.is_file() or sv.stat().st_mtime<newest):
            _live_combine(raw, Path(ds["outdir"])/"window_segments.json")
    except Exception: pass
    if not sv.is_file(): return None
    out=_live_merged(sv)
    out["preview"]=True
    out["preview_note"]="预览：已生成 %s/%s 窗"%(ds.get("windows_done"),ds.get("windows_total"))
    return out

def _live_combine(raw,wsj):
    """每完成一窗就静默重跑一次合并，让①内容理解能实时看部分结果。"""
    with _LIVE_LOCK:
        try: subprocess.run([sys.executable,str(COMBINE),str(raw),"--scenes",str(wsj)],
                            cwd=str(SCRIPT_DIR),capture_output=True,text=True,timeout=180)
        except Exception: pass

# 面向用户的说法：只说「发生了什么」＋「你现在能做什么」，内部参数与文件路径不进主日志
_CLS_HINT={
 "B_input_block":("画面内容被平台审核拦下","排查违规画面后重试"),
 "C_output_thinking":("模型的思考内容被平台审核拦下","关思考重试"),
 "D_output_content":("这段成稿内容被平台审核拦下","已跳过该窗，需人工处理"),
 "A_drop":("网络或服务临时波动","稍后重试"),
 "A_throttle":("平台审核服务繁忙","稍后重试"),
 "E_format":("模型输出格式异常（不是内容审核）","稍后重试"),
 "F_quota_length":("输出过长被截断","拆小这一窗重试"),
 "AUTH_billing":("账号欠费或权限不足","充值后重试"),
}
def _win_diag(raw,w):
    try:
        q=Path(raw)/"responses"/(w+".diag.json")
        return json.loads(q.read_text(encoding="utf-8")) if q.is_file() else {}
    except Exception: return {}
def _win_log(od,w):
    try: return (Path(od)/"logs"/(w+".log")).read_text(encoding="utf-8",errors="ignore")
    except Exception: return ""
def _report_win_fail(w,raw,od,rc):
    """窗级问题上报：归类＋处置建议＋报文摘要＋rid（子进程已落 diag，这里只做人话化）"""
    d=_win_diag(raw,w); lg=_win_log(od,w); cls=d.get("classify") or "UNKNOWN"
    if cls=="UNKNOWN" and "inappropriate content" in lg:
        cls="B_input_block" if "Input image data" in lg or "Input text data" in lg else "C_output_thinking"
    if cls=="UNKNOWN" and (Path(raw)/"responses"/(w+".bad.txt")).is_file():
        cls="E_format"   # 老 run 或手工命令行没落 diag 时，凭坏档兜底判定
    rid=""
    m=re.search(r'"request_id"\s*:\s*"([^"]+)"',lg) or re.search(r'rid=([0-9a-fA-F-]{8,})',lg)
    if m: rid=m.group(1)
    what,how=_CLS_HINT.get(cls,("生成失败","详见该窗日志"))
    _slog("✗ %s 失败：%s — %s"%(w,what,how))
    # 细节（http/finish/报文/request_id）不进主日志，全部留在 raw_plot/responses/<窗>.diag.json 里备查
def _fail_summary(raw,t0):
    try:
        q=Path(raw)/"responses"/"failures.jsonl"
        if not q.is_file(): return ""
        c={}
        for ln in q.read_text(encoding="utf-8").splitlines():
            try:
                e=json.loads(ln)
                if t0 and str(e.get("at",""))<t0: continue
                k=e.get("classify") or "?"; c[k]=c.get(k,0)+1
            except Exception: pass
        return "、".join("%s×%d"%(k,v) for k,v in sorted(c.items(),key=lambda x:-x[1]))
    except Exception: return ""


def _srt_health(sp,vid):
    """字幕覆盖度：条数 / 覆盖末秒 / 片长 / 覆盖率。片长优先取分镜索引 metadata，退回 ffprobe。
    只做提示不改行为——字幕残缺时后半窗的台词秒点会退化成内插，先让你在日志里看见。"""
    try:
        raw=Path(sp)
        if not raw.is_file(): return None
        txt=raw.read_text(encoding="utf-8",errors="ignore")
        ends=[int(a)*3600+int(b)*60+int(c) for a,b,c in re.findall(r"(\d+):(\d+):(\d+)[,.]\d+\s*-->",txt)]
        n=txt.count("-->")
        if not ends or not n: return None
        last=max(ends); dur=0.0
        try:
            od=(_fenjing_view().get("outdir") or "")
            if od:
                kfs=list(Path(od).glob("keyframes_*.json"))
                if kfs:
                    md=json.loads(max(kfs,key=lambda p:p.stat().st_mtime).read_text(encoding="utf-8"))
                    dur=float(((md.get("metadata") or {}).get("video_info") or {}).get("duration_seconds") or 0)
        except Exception: pass
        if not dur:
            try: dur=float(subprocess.run(["ffprobe","-v","error","-show_entries","format=duration",
                                          "-of","default=nw=1:nk=1",vid],capture_output=True,text=True).stdout.strip() or 0)
            except Exception: dur=0.0
        return {"n":n,"last":last,"dur":dur,"ratio":(last/dur if dur else 0)}
    except Exception:
        return None


def _script_pump(vp,sp,rp,kfdir,kfidx,outdir,tag,profile):
    global SCRIPT_PROC
    od=Path(outdir); raw=od/"raw_plot"
    try:
        _run_t0=time.strftime("%Y-%m-%dT%H:%M:%S")
        _slog("开始生成剧本")
        # 1) 切窗（自动，用你写好的 make_windows.py）
        od.mkdir(parents=True,exist_ok=True); (od/"logs").mkdir(exist_ok=True)
        trans=_pstate("script_transcript_%s.txt"%tag)
        nln=0 if not sp else _srt_to_transcript(sp,trans)
        if sp:
            h=_srt_health(sp,vp)
            if h:
                if h["dur"] and h["ratio"]<0.9:
                    _slog("⚠ 字幕不完整：OCR 共 %d 条、只覆盖到 %ds／全片 %ds（%d%%）。"
                          "未覆盖部分的台词秒点会退化为内插（等差假时间），建议重跑字幕 OCR 或换完整字幕。"
                          %(h["n"],int(h["last"]),int(h["dur"]),int(h["ratio"]*100)))
                # 覆盖度改到材料上传页显示（<90% 标红），此处只在严重不全时提示一次
        if not sp: trans.write_text("",encoding="utf-8")
        wsj=od/"window_segments.json"
        r=subprocess.run([sys.executable,str(WINDOW_TOOL),"--kf",kfidx,"--transcript",str(trans),
                          "--out",str(wsj)]+models.window_args(profile),cwd=str(ROOT),capture_output=True,text=True)
        if r.returncode!=0 or not wsj.exists():
            SCRIPT["err"]="切窗失败："+((r.stderr or r.stdout or "")[-200:]).strip(); return
        segs=json.loads(wsj.read_text(encoding="utf-8")).get("sceneSegments") or []
        wins=[s.get("sceneId") for s in segs if s.get("sceneId")]
        SCRIPT["windows_total"]=len(wins)
        SCRIPT["windows_done"]=len(list((raw/"parsed").glob("*.json")))  # 续跑：用已完成窗回填，别显示 0/N
        _slog("切窗完成：%d 窗（台词 %d 行）"%(len(wins),nln))
        if not wins: SCRIPT["err"]="切窗结果为空"; return
        # 2) 并行全片（分波，已完成窗自动跳过）
        SCRIPT["step"]="生成剧本"; raw.mkdir(parents=True,exist_ok=True)
        env=dict(os.environ); env.update(SCRIPT_API_KEY=profile["key"],SP_DISABLE_INSPECTION="1",
                                        SP_STREAM_SILENCE="150",SP_MAX_ATTEMPTS="2",SP_WAIT_TIMEOUT="90",
                                        SP_API_BASE=profile["base"],PYTHONUNBUFFERED="1")
        if profile["dashscope"]:
            env["QWEN_API_KEY"]=profile["key"]
        else:
            env.update(SP_DISABLE_INSPECTION="0",SP_WAIT_TIMEOUT="0")
        _blk,_shv,_blkfp=_fj_block_load()
        if _blk and _blkfp:
            env["SP_FRAME_BLOCKLIST"]=str(_blkfp)
            _slog("输入侧风控：已剔除 %d 帧违规画面"%len(_blk))
        N=profile["concurrency"]; _GAP=2; _RAMP=float(os.environ.get("SP_RAMP_STEP","5")); _launch0=time.time()  # 慢启动：每_RAMP秒放开1路，打散冷启动burst
        import hashlib as _hl
        MEM_FP=raw/"window_memory.json"
        def _mem_load():
            try: return json.loads(Path(str(MEM_FP)).read_text(encoding="utf-8"))
            except Exception: return {}
        def _sig(w):   # 该窗输入指纹=当前被判违规帧集合；变了(人工改墙/探测删帧)才值得再试
            names=set()
            for fp in (_blkfp, raw/"blocked.json"):
                if not fp: continue
                try:
                    dd=json.loads(Path(str(fp)).read_text(encoding="utf-8"))
                    for k,v in (dd.get("items") or {}).items():
                        if (v or {}).get("win")==w: names.add(k)
                except Exception: pass
            return _hl.md5((",".join(sorted(names))).encode("utf-8")).hexdigest()[:12]
        mem=_mem_load()
        def _gen_cmd(w,nt):
            c=[SCRIPT_PY,str(SP_SCRIPT),"--video",vp,"--scenes",str(wsj),"--keyframes",str(kfdir),
               "--prompt",str(PROMPT_LISTEN if not sp else PROMPT_MAIN),"--dialogue-mode",("copy" if not sp else "subcopy"),"--ocr-srt",sp,
               "--role-reference",rp,"--scene-ids",w,"--output-dir",str(raw)]
            c.extend(models.generation_args(profile,nt))
            return c
        def _mk(w,kind,nt):     # kind: gen=生成 / probe=探测删帧；返回运行条目，失败抛异常
            if kind=="probe":
                lf=open(od/"logs"/(w+".probe.log"),"wb")
                argv=[SCRIPT_PY,str(PROBE_PY),"--run",str(od),"--scene-ids",w,"--resume","--concurrency","2"]
            else:
                lf=open(od/"logs"/(w+".log"),"wb"); argv=_gen_cmd(w,nt)
            pr=subprocess.Popen(argv,cwd=str(SCRIPT_DIR),env=env,stdout=lf,stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL,start_new_session=True)
            return [w,kind,nt,pr,lf]
        def _sync():            # 让"停止"能随时杀到当前在跑的窗
            SCRIPT["procs"]=[(t[0],t[3],t[4]) for t in run]
        def _killall():
            for t in run:
                try: tasks.stop_tree(t[3].pid)
                except Exception: pass
        # 续跑记忆：同输入下已判内容审核失败的窗 → 跳过（不重复烧 token）
        todo_all=[w for w in wins if not (raw/"parsed"/(w+".json")).exists()]
        todo=[]; skip=[]
        for w in todo_all:
            m=mem.get(w)
            if m and m.get("remedied") and m.get("sig")==_sig(w): skip.append(w)
            else: todo.append(w)
        _slog("待生成 %d 窗"%len(todo))
        if skip: _slog("跳过 %d 窗：同输入下已判内容审核拦（重跑必败，已省 token）——需人工：%s"%(len(skip)," ".join(skip)))
        # 滚动调度：某窗一失败，立刻在它自己的槽位上原地接补救（关思考 / 删帧重发），
        #   补救再失败就当场报告并跳过该窗，其它窗照跑；每窗最多补救 2 次。
        run=[]; tried_nt=set(); tried_pb=set(); cnt={}; i=0
        def _ok(w):
            lg=_win_log(od,w); nb=len(re.findall(r"\]\s+- 剔除 ",lg)); ex=[]
            if nb: ex.append("已剔除违规画面 %d 处"%nb)
            if w in tried_pb: ex.append("删帧后重生")
            if w in tried_nt: ex.append("关思考后重生")
            _slog("✓ %s 完成（%d/%d）%s"%(w,SCRIPT["windows_done"],SCRIPT["windows_total"],("｜"+"｜".join(ex)) if ex else ""))
            _live_combine(raw,wsj)
            if w in mem: mem.pop(w)
        def _giveup(w,cls):
            if cls in ("C_output_thinking","B_input_block","D_output_content"):   # 内容审核类：记下，同输入下轮跳过
                mem[w]={"classify":cls,"remedied":True,"sig":_sig(w),"ts":time.strftime("%Y-%m-%dT%H:%M:%S")}
                try: Path(str(MEM_FP)).write_text(json.dumps(mem,ensure_ascii=False,indent=1),encoding="utf-8")
                except Exception: pass
            _report_win_fail(w,raw,od,1)   # 当场报告，继续跑其它窗
        while True:
            if SCRIPT.get("stopreq"):
                if not SCRIPT.get("stopped"):
                    SCRIPT["stopped"]=True; _slog("已停止：已完成的窗都保留，再点『生成剧本』会自动接着跑剩下的")
                _killall(); break
            _allow = N if _RAMP<=0 else min(N, 1 + int((time.time()-_launch0)/_RAMP))  # 慢启动：在飞数随时间升到N
            while len(run) < _allow and i < len(todo):   # 空槽优先填新窗
                try: run.append(_mk(todo[i],"gen",False))
                except Exception as e:
                    _slog("✗ %s 无法启动：%s"%(todo[i],str(e)[:80]))
                i+=1; _sync(); time.sleep(random.uniform(_GAP*0.5, _GAP*1.5))  # 抖动间距，防齐步burst
            if not run and i>=len(todo): break
            time.sleep(1)
            for it in list(run):
                w,kind,nt,pr,lf=it
                if pr.poll() is None: continue
                run.remove(it); lf.close(); _sync()
                SCRIPT["windows_done"]=len(list((raw/"parsed").glob("*.json")))
                if SCRIPT.get("stopreq"):
                    if not SCRIPT.get("stopped"):
                        SCRIPT["stopped"]=True; _slog("已停止：已完成的窗都保留，再点『生成剧本』会自动接着跑剩下的")
                    _killall(); break
                if kind=="gen" and (raw/"parsed"/(w+".json")).exists():
                    _ok(w); continue
                cnt[w]=cnt.get(w,0)+1
                if kind=="probe":                       # 探测结束→原地重发该窗（用新黑名单剔帧）
                    try: run.append(_mk(w,"gen",False)); _sync(); continue
                    except Exception: _giveup(w,"startup"); continue
                cls=_win_diag(raw,w).get("classify") or "UNKNOWN"     # gen 失败→按类型原地补救
                if profile["dashscope"] and cls=="C_output_thinking" and not nt and w not in tried_nt and cnt[w]<=2:
                    tried_nt.add(w); _slog("原地补救·关思考重试：%s"%w)
                    run.append(_mk(w,"gen",True)); _sync(); continue
                if profile["dashscope"] and cls=="B_input_block" and w not in tried_pb and cnt[w]<=2:
                    tried_pb.add(w); _slog("原地补救·删帧重试：%s"%w)
                    run.append(_mk(w,"probe",False)); _sync(); continue
                _giveup(w,cls)
            _sync()
        SCRIPT["procs"]=[]
        done=len(list((raw/"parsed").glob("*.json")))
        _sum=_fail_summary(raw,_run_t0)
        if _sum: _slog("本轮失败归类汇总：%s（明细见 raw_plot/responses/failures.jsonl）"%_sum)
        if done<len(wins):
            SCRIPT["err"]="有 %d 窗未完成，未合并"%(len(wins)-done); return
        # 3) 合并
        SCRIPT["step"]="合并"; _slog("生成完成，合并中")
        with _LIVE_LOCK:
            r2=subprocess.run([sys.executable,str(COMBINE),str(raw),"--scenes",str(wsj)],
                              cwd=str(SCRIPT_DIR),capture_output=True,text=True)
        marked=raw/"combined"/"raw_plot_combined_marked.txt"
        sview=raw/"combined"/"studio_view.json"
        if r2.returncode!=0 or not marked.exists():
            SCRIPT["err"]="合并失败："+((r2.stderr or r2.stdout or "")[-200:]).strip(); return
        # 4) 写回①内容理解数据源
        SCRIPT["out"]=str(marked)
        _set_script_pointers(marked, str(sview) if sview.exists() else "")
        SCRIPT["done"]=True; SCRIPT["windows_done"]=len(wins)
        _slog("剧本就绪 → %s"%marked)
    except Exception as e:
        SCRIPT["err"]=str(e)[:200]
    finally:
        SCRIPT["elapsed"]=round(time.monotonic()-SCRIPT["started"],1) if SCRIPT.get("started") else SCRIPT.get("elapsed",0)
        SCRIPT["running"]=False

def _source_check(video,strict=True):
    """上传/选定视频时的准入判定＝跑一次「片源体检」（片源体检/scripts/check_source.py，
       只读容器与 packet PTS，不解码，实测 1080P 全片约 2 秒），当场给结论。
       口径（261209 与用户对齐）：全链计时取自真实解码 PTS，只拦四件硬伤——
         不可解析 / 无视频轨或时长<=0 / 无音频轨 / 缺 PTS>1。
       恒定/可变帧率、变速、时间基、包≠帧、重复 PTS 等一律不再检查也不再拦。
       strict=True（上传）：体检跑不起来/超时也拦——新片必须证明是活的；当场报明确错误，不带病继续。
       strict=False（选片池选已有片）：文件判不了＝不拦（不让工具故障误伤存量）。
       返回 (ok, msg, d)，d=体检事实表（chatcut execution_facts 思路：过闸后由 _facts_publish 留档）。"""
    if not video or not Path(video).exists(): return (False,"文件不存在",{})
    if not CHECK_PY.exists(): return (True,"",{})                       # 体检脚本缺失＝不拦（老流程照走）
    import subprocess
    tmp=_pstate(".gate_scan.json")                                     # 扫描工作件，跑完即删；留档的是 source_facts.json
    try:
        subprocess.run([sys.executable,str(CHECK_PY),str(video),"--json",str(tmp)],
                       capture_output=True,text=True,timeout=180)
        d=loadj(tmp,{})
    except Exception:
        d={}
    finally:
        try: tmp.unlink()
        except Exception: pass
    if d.get("ok"):
        bad=[]
        if (d.get("missing_pts") or 0)>1: bad.append("缺 PTS %d 个包(>1)，帧时间戳会回退标称帧率，尺子不可信"%d["missing_pts"])
        if not d.get("has_audio"): bad.append("无音频轨，后续配音/转写没米下锅")
        if bad: return (False,"视频不合格："+"；".join(bad)+"。请换完整成片后再传",d)
        return (True,"",d)
    if d.get("ok") is False:
        return (False,"视频不合格："+(d.get("err") or "不可解析"),d)
    if strict: return (False,"体检无法完成（体检脚本异常或超时），本次上传已拒绝，重试或联系维护",d)
    return (True,"",d)                                                 # 判不了＝不误伤存量

def _facts_publish(fp,d):
    """沿用 chatcut execution_facts 做法：体检通过后把事实留档为项目唯一事实文件
       projects/<id>/state/source_facts.json（重检覆盖）。计时仍以真实解码 PTS 为准，
       此文件回答的是"这片子长什么样＋当时凭什么收"：免重探、判定可追溯、下游单一出处。"""
    if not isinstance(d,dict) or not d.get("ok"): return
    out=dict(d)
    out.update(schema="videoscript/source-facts/v1",video=str(fp),at=int(time.monotonic()),verdict="合格")
    try: savej(_pstate("source_facts.json"),out)
    except Exception: pass

_MI_CACHE={}
def media_info(fp):
    """ffprobe 元信息，按 (路径,mtime,size) 记忆化：_page() 每次发页面都要用，不能次次 fork。"""
    import subprocess
    try:
        _k=str(fp); _st=Path(fp).stat(); _key=(_k,int(_st.st_mtime),int(_st.st_size))
        if _key in _MI_CACHE: return _MI_CACHE[_key]
        o=subprocess.run(["ffprobe","-v","error","-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,nb_frames",
            "-of","json",str(fp)],capture_output=True,text=True,timeout=60).stdout
        d=json.loads(o); st=d.get("streams",[]); v=next((x for x in st if x.get("codec_type")=="video"),{})
        a=next((x for x in st if x.get("codec_type")=="audio"),{})
        dur=float(d.get("format",{}).get("duration") or 0)
        # duration_s 取 3 位小数：与播放器读数 HH:MM:SS.mmm 对齐，避免 ① 显示 .21、② 显示 .213
        _r={"duration_s":round(dur,3),"size_mb":round(int(d.get("format",{}).get("size") or 0)/1048576,1),
                "vcodec":v.get("codec_name"),"width":v.get("width"),"height":v.get("height"),
                "r_frame_rate":v.get("r_frame_rate"),"avg_frame_rate":v.get("avg_frame_rate"),
                "nb_frames":v.get("nb_frames"),"has_audio":bool(a)}
        _MI_CACHE[_key]=_r; return _r
    except Exception as e:
        return {"err":str(e)[:120]}
_apply_material()
HIST=[]
def push_hist():
    HIST.append(loadj(EDITS,{}))
    if len(HIST)>100: HIST.pop(0)
def loadj(p,d):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except Exception: return d
def savej(p,x):
    # state/ 不入库（.gitignore），新克隆的仓库里没有这个目录，写之前必须自建
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(x, ensure_ascii=False, indent=1), encoding="utf-8")
def parse_script():
    sm = PR.get("script_marked","")
    if sm and Path(sm).is_file():
        # 有合并稿就直接解析：生产侧另有一套解析器(combine_plots.build_studio_view)，
        # 两套必然漂移（实测它对说话人的限制会少读 21 行），结构一律以 marked 文件为准。
        pass
    else:
        sj = PR.get("script_json")
        if sj and Path(sj).exists():
            _c=loadj(Path(sj),[])
            # 仅 ① 生成中的实时预览会走到这里；旧缓存缺 raw 则不可用
            if _c and all("raw" in i for sc in _c for i in sc.get("items",[]) if str(i.get("id","")).startswith("L")):
                return _c
        return []
    if not sm:
        return []
    scenes=[]; cur=None; ln=0
    _aseen={}                                   # 同内容锚出现次数，按序补 #i 去重
    def _aid(kind, content, t0):
        a=_pf.anchor(kind, content, t0)
        n=_aseen.get(a,0); _aseen[a]=n+1
        return a if n==0 else "%s#%d"%(a,n)      # 第二次起的同内容锚加出现序（首次不带后缀，兼容旧数据尽量对上）
    for raw in Path(sm).read_text(encoding="utf-8").splitlines():
        ln+=1; s=raw.strip()
        if not s: continue
        m=re.match(r'^(\d+)\.场景：(.*)$',s)
        if m:
            meta=m.group(2).split()
            cur={"no":int(m.group(1)),"day":meta[0] if meta else "","ie":meta[1] if len(meta)>1 else "",
                 "place":" ".join(meta[2:]) if len(meta)>2 else "","cast":[],"items":[],"src_line":ln,"raw":raw}
            scenes.append(cur); continue
        if s.startswith("出场人物") and cur:
            cur["cast"]=[x for x in re.split(r'[、，,]',s.split('：',1)[-1]) if x]; cur["cast_raw"]=raw; continue
        m=re.match(r'^(<!--.*?-->)(.*)$',s)
        if m and cur:
            head,tail=m.group(1),m.group(2)
            at={k:(v or w) for k,v,w in re.findall(r'([A-Za-z_]\w*)=(?:"([^"]*)"|(\S+))',head[4:-3])}
            tv=at.get("t",""); tm=re.match(r'^([\d.]+)-([\d.]+)',tv)
            t0=float(tm.group(1)) if tm else None; t1=float(tm.group(2)) if tm else t0
            if "unit_id" in at:
                g=re.match(r'^\s*(.*?)\s*[:：]\s*["“](.*)["”]\s*(?:（(.*)）)?\s*$',tail)
                if g:
                    cur["items"].append({"id":_aid("line",g.group(2),t0),"kind":"line","unit":(int(at["unit_id"]) if str(at["unit_id"]).isdigit() else at["unit_id"]),"attrs":at,"raw":raw,"ln":ln,
                        "t0":t0,"t1":t1,"who":g.group(1).strip(),"orig":g.group(2),"cn":(g.group(3) or "").strip()}); continue
            if "g" in at and tail.lstrip().startswith("\u25b2"):
                cur["items"].append({"id":_aid("shot",tail.lstrip()[1:],t0),"kind":"shot","g":at["g"],"attrs":at,"raw":raw,"ln":ln,
                    "t0":t0,"t1":t1,"text":tail.lstrip()[1:].strip()}); continue
            if "【音效】" in tail:
                cur["items"].append({"id":_aid("sfx",tail.split("【音效】",1)[-1],t0),"kind":"sfx","attrs":at,"raw":raw,"ln":ln,
                    "t0":t0,"t1":t1,"text":tail.split("【音效】",1)[-1].strip()}); continue
            cur["items"].append({"id":_aid("raw",tail,t0),"kind":"raw","attrs":at,"raw":raw,"ln":ln,"t0":t0,"t1":t1,"text":tail.strip()}); continue
        if cur:
            cur["items"].append({"id":_aid("raw",s,None),"kind":"raw","raw":raw,"ln":ln,"t0":None,"t1":None,"text":s})
        # 首个场景之前的行（文件头说明等）不进模型，导出时按源文件原样回吐
    return scenes
def merged():
    scenes=parse_script(); ed=loadj(EDITS,{}); rs=loadj(RSTATE,{}); edcnt=0; delcnt=0
    # 编辑锚 = 内容指纹（见 profile.anchor）。重生剧本后内容不变的行 → 锚不变，编辑自动对上；
    # 内容被模型改写/删掉 → 锚在 _ids 里找不到 → 孤儿，明确报出，绝不按行号猜着贴（旧 _was 重定位已废弃）。
    # 一次性无损迁移：旧数据键是 "L<行号>"。趁这份 marked 还在，按行号找到该行的内容锚重挂；迁完旧键即消失。
    _by_ln={it.get("ln"):it for sc in scenes for it in sc["items"]}
    _mig=False; _dead=0
    for _k in [k for k in ed if re.match(r'^L\d+$', str(k))]:
        _it=_by_ln.get(int(str(_k)[1:]))
        _e=ed.pop(_k); _mig=True
        if not (_it and _it.get("id")):
            _dead+=1; continue                                # 旧行号指向场景标题等非台词行＝历史死编辑，从没生效过，直接清掉不再虚报
        _tgt=_it["id"]
        _e={a:b for a,b in _e.items() if a!="_was"}           # 清掉旧的 _was 基线（不再需要）
        _cur=ed.get(_tgt,{})
        _cur.update({a:b for a,b in _e.items() if not str(a).startswith("_")})
        ed[_tgt]=_cur
    if _mig: savej(EDITS, ed)
    _ids={it["id"] for sc in scenes for it in sc["items"]}
    EDR={}; orph=0
    for _eid,_e in ed.items():
        if str(_eid).startswith("_") or not isinstance(_e,dict): continue
        if _eid in _ids: EDR[_eid]=_e
        else: orph+=1
    S=ed.get("_scenes",{}); SPL=ed.get("_split",{}); MRG=ed.get("_merge",[]); ADD=ed.get("_add",[]); DELS=[str(x) for x in ed.get("_delScenes",[])]
    def apply_edits(it):
        nonlocal edcnt,delcnt
        e=EDR.get(it["id"],{})
        if e: it["_ed"]=True                     # 被人工改过的行才重渲染；未改的行导出发原文
        if e.get("del"): it["del"]=True; delcnt+=1; return
        it["del"]=False
        if "en" in e and "orig" not in e: e=dict(e); e["orig"]=e.pop("en")   # 旧修改记录兼容（261211 字段更名）
        if e.get("kind") in ("line","shot","sfx"): it["kind"]=e["kind"]; edcnt+=1
        for k in ("text","cn","orig","who"):
            if k in e: it[k]=e[k]; edcnt+=1
        for k in ("t0","t1"):
            if k in e: it[k]=float(e[k]); edcnt+=1
        # 改类型后补内容，避免台词↔音效/画面 转换丢字
        if it["kind"] in ("sfx","shot") and not (it.get("text") or "").strip():
            it["text"]=(it.get("cn") or it.get("orig") or "").strip()
        if it["kind"]=="line" and not (it.get("cn") or "").strip() and (it.get("text") or "").strip():
            it["cn"]=(it.get("text") or "").strip()
    for sc in scenes:
        for it in sc["items"]: apply_edits(it)
    # 合并：按原始场号并查集（仅相邻原始场可合并）
    if MRG:
        parent={sc["no"]:sc["no"] for sc in scenes}
        def find(x):
            while parent[x]!=x: parent[x]=parent[parent[x]]; x=parent[x]
            return x
        groups={}; order=[]
        for a,b in MRG:
            if a in parent and b in parent: parent[find(b)]=find(a)
        for sc in scenes:
            r=find(sc["no"])
            if r not in groups: sc["mergedFrom"]=[]; groups[r]=sc; order.append(r)
            else:
                g=groups[r]; g["items"]+=sc["items"]; g["mergedFrom"].append(sc["no"])
        scenes=[groups[r] for r in order]
    # 拆分：按拆分点 item id 切段
    out=[]
    for sc in scenes:
        sps=[]
        for k in [str(sc["no"])]+[str(m) for m in sc.get("mergedFrom",[])]: sps+=SPL.get(k,[])
        spmap={x["at"]:x for x in sps}
        idtime={it["id"]:it["t0"] for it in sc["items"]}
        parts=[]
        def newpart(meta,key,orig):
            q=dict(meta); q["key"]=key; q["orig"]=orig; q["items"]=[]; return q
        cur=newpart(sc,str(sc["no"]),sc["no"]); cur["mergedFrom"]=sc.get("mergedFrom",[])
        for it in sc["items"]:
            if it["id"] in spmap and cur["items"]:
                m=spmap[it["id"]]
                parts.append(cur)
                cur=newpart({"day":m.get("day",sc["day"]),"ie":m.get("ie",sc["ie"]),"place":m.get("place",sc["place"]),"cast":list(m.get("cast",sc.get("cast",[])))},str(sc["no"])+"#"+it["id"],None)
            cur["items"].append(it)
        parts.append(cur)
        parts[0]["splits"]=[{"at":x["at"],"t":idtime.get(x["at"])} for x in sps]
        out+=parts
    scenes=out
    if DELS: scenes=[sc for sc in scenes if sc["key"] not in DELS]
    # 新增节拍：按场景 key 注入
    bykey={sc["key"]:sc for sc in scenes}
    for a in ADD:
        sc=bykey.get(str(a.get("scene")))
        if not sc: continue
        it={k:v for k,v in a.items() if k!="scene"}
        apply_edits(it); it["added"]=True
        if it.get("ln") is None:                 # 新增行按秒点插到邻近原文行之后，保持与 combine 同序
            _t=float(it.get("t0") or 0.0)
            _l=max([float(x.get("ln") or 0) for x in sc["items"] if (x.get("t0") or 0)<=_t] or [float(sc.get("src_line",0))])
            it["ln"]=_l+0.5
        sc["items"].append(it)
    for sc in scenes: sc["items"].sort(key=lambda i:(i.get("ln") is None, float(i.get("ln") or 0)))   # 按源文件行序＝combine 原序
    # 场景信息覆盖 + 重新编号 + 审校状态
    for idx,sc in enumerate(scenes,1):
        ov=S.get(sc["key"],{})
        for k in ("day","ie","place","cast"):
            if k in ov: sc[k]=ov[k]
        sc["no"]=idx
        # 旧的「逐场已审校」标记已废弃：前端从不标记也从不读取，剧本改完直接可用
    return {"movie":PR["name"],"ver":PR["ver"],"scenes":scenes,
            "stats":{"scenes":len(scenes),"lines":sum(1 for s in scenes for i in s["items"] if i["kind"]=="line" and not i.get("del")),
                     "shots":sum(1 for s in scenes for i in s["items"] if i["kind"]=="shot" and not i.get("del")),
                     "sfx":sum(1 for s in scenes for i in s["items"] if i["kind"]=="sfx" and not i.get("del")),
                     "edited":edcnt,"deleted":delcnt,
                     "relink":{"applied":len(EDR),"orphan":orph,"dead":_dead,
                              "total":sum(1 for k in ed if not str(k).startswith("_") and isinstance(ed[k],dict))}},
            }

def _hist_dir():
    """稿子历史备份目录：按项目独立。同名稿(复制项目同片名)在全局目录会互相覆盖/恢复串项目。"""
    cid=_cur_id()
    if cid and (PROJECTS/cid).is_dir(): h=PROJECTS/cid/"state"/"draft_history"
    else: h=BASE/"state"/"draft_history"
    h.mkdir(parents=True,exist_ok=True); return h
def backup_draft(fp):
    import time as _tm
    h=_hist_dir()
    if not fp.is_file(): return None
    q=h/(fp.stem+"_"+_tm.strftime("%Y%m%d_%H%M%S")+fp.suffix)
    n=1
    while q.exists():
        q=h/(fp.stem+"_"+_tm.strftime("%Y%m%d_%H%M%S")+"_"+str(n)+fp.suffix); n+=1
    q.write_text(fp.read_text(encoding="utf-8"),encoding="utf-8")
    for old in sorted(h.glob(fp.stem+"_*"),key=lambda p:p.stat().st_mtime)[:-30]: old.unlink(missing_ok=True)
    return q
FLOW_FP=BASE/"state/flow_stamp.json"
def flow():
    cfg=loadj(CFG_FP,{}); dr=cfg.get("draft","")
    em=EDITS.stat().st_mtime if EDITS.exists() else 0
    sm=cfg.get("script_marked","")
    f=Path(sm) if (sm and Path(sm).is_file()) else None
    fm=f.stat().st_mtime if f else 0
    dm=Path(dr).stat().st_mtime if dr and Path(dr).is_file() else 0
    anc=_pf.anchors_fp(cfg.get("ver","v23"))
    am=anc.stat().st_mtime if anc.exists() else 0
    st=loadj(FLOW_FP,{})
    s1_st = em>st["s1_edits_mtime"] if "s1_edits_mtime" in st else em>fm
    s3_st = (dr!=st.get("s3_draft") or abs(dm-st.get("s3_dm",0))>0.5) if "s3_draft" in st else (dm>0 and am>0 and dm>am)
    return {"s1":{"exported":bool(fm),"stale":bool(s1_st)},
            "s2":{"draft":bool(dm)},
            "s3":{"done":bool(am),"stale":bool(s3_st)}}
def _exp_tpl(it):
    """无原文可依据时（新增行）按 combine 模板渲染：--> 后不接空格，画面行为 ▲+空格。"""
    t0=float(it.get("t0") or 0.0); t1=float(it.get("t1") or t0); k=it.get("kind")
    if k=="line":
        at=it.get("attrs") or {}
        pre="".join("%s=%s "%(a,b) for a,b in at.items() if a!="t")
        cn=("（%s）"%it["cn"]) if it.get("cn") else ""
        return '<!--%st=%.3f-%.3f-->%s: "%s"%s'%(pre,t0,t1,it.get("who",""),it.get("orig") or it.get("en",""),cn)
    if k=="shot": return "<!--g=%s t=%.3f-%.3fs-->▲ %s"%(it.get("g",""),t0,t1,it.get("text",""))
    if k=="sfx": return "<!--t=%.1f-%.1f--> 【音效】%s"%(t0,t1,it.get("text",""))
    return it.get("raw") or it.get("text") or ""
def _exp_render(it):
    """改过的行：在原文上只替换被改字段 —— unit_id/sub/引号风格/空格全部原样保留。"""
    raw=(it.get("raw") or "").rstrip("\n")
    m=re.match(r'^(<!--.*?-->)(.*)$',raw.strip())
    if not m: return _exp_tpl(it)
    head,tail=m.group(1),m.group(2)
    tv=(it.get("attrs") or {}).get("t",""); tm=re.match(r'^([\d.]+)-([\d.]+)',tv or "")
    if tm and it.get("t0") is not None:                       # 只有秒点真被改过才重写 t=
        a0,b0=float(tm.group(1)),float(tm.group(2))
        n0,n1=float(it["t0"]),float(it.get("t1") or it["t0"])
        if abs(a0-n0)>0.05 or abs(b0-n1)>0.05:
            head=head.replace("t="+tv,"t=%.1f-%.1f%s"%(n0,n1,"s" if tv.endswith("s") else ""))
    k=it.get("kind")
    if k=="line":
        g=re.match(r'^(\s*)(.*?)(\s*[:：]\s*)"(.*)"(\s*(?:（[^）]*）)?)?(\s*)$',tail)
        if not g: return _exp_tpl(it)
        cn=(it.get("cn") or "").strip()
        return head+g.group(1)+(it.get("who") or g.group(2))+g.group(3)+'"'+(it.get("orig") or g.group(4))+'"'+("（%s）"%cn if cn else "")+g.group(6)
    if k=="shot":
        g=re.match(r'^(.*?\u25b2\s*)(.*)$',tail)
        return head+g.group(1)+(it.get("text") or "") if g else _exp_tpl(it)
    if k=="sfx":
        g=re.match(r'^(.*?【音效】\s*)(.*)$',tail)
        return head+g.group(1)+(it.get("text") or "") if g else _exp_tpl(it)
    return raw
def do_export():
    import time as _tm
    d=merged(); tag=_tm.strftime("%m%d_%H%M")
    safe="".join(c for c in d["movie"] if c.isalnum()) or "movie"
    outdir=out_write("定稿")                                     # 项目产物：projects/<id>/产物/定稿
    fp=outdir/("studio_定稿_%s_%s.txt"%(safe,tag)); jfp=fp.with_suffix(".json")
    SRC=_src_lines()
    txt=render_export(d,SRC)+"\n"
    return _exp_tail(d,fp,jfp,outdir,tag,txt)
def _src_lines():
    sm=PR.get("script_marked","")
    try:
        return Path(sm).read_text(encoding="utf-8").split("\n") if sm and Path(sm).is_file() else []
    except Exception: return []
def render_export(d,SRC):
    """拼接式导出：未改动的行输出 combine 原文，改过的行在原文上定向替换。"""
    lines=[]
    _f=[int(sc.get("src_line") or 0) for sc in d["scenes"] if sc.get("src_line")]
    _f=min(_f) if _f else 0
    for l in SRC[:max(0,_f-1)]: lines.append(l)              # 文件头（坐标口径说明等）原样保留
    for si,sc in enumerate(d["scenes"]):
        hdr=("%d.场景：%s %s %s"%(sc["no"],sc.get("day",""),sc.get("ie",""),sc.get("place",""))).rstrip()   # 空字段不留尾随空格
        _l=int(sc.get("src_line") or 0)
        if si and _l-2>=0 and _l-2<len(SRC) and not SRC[_l-2].strip(): lines.append("")   # 场景前的空行照抄
        rawh=(sc.get("raw") or "").rstrip()
        lines.append(rawh if rawh==hdr else hdr)
        if sc.get("cast"):
            cr=(sc.get("cast_raw") or "").rstrip(); ch="出场人物："+"、".join(sc["cast"])
            lines.append(cr if cr==ch else ch)
        for it in sc["items"]:
            if it.get("del"): continue
            if it.get("added") or not it.get("raw"): lines.append(_exp_tpl(it)); continue
            if it.get("_ed"): lines.append(_exp_render(it)); continue
            lines.append(it["raw"])                              # 未改动 → 逐字节原文
    return "\n".join(lines)
def _exp_tail(d,fp,jfp,outdir,tag,txt):
    st=loadj(FLOW_FP,{}); st["s1_edits_mtime"]=EDITS.stat().st_mtime if EDITS.exists() else 0
    savej(FLOW_FP,st)
    fp.write_text(txt,encoding="utf-8")
    clean=re.sub(r"\n{3,}","\n\n","\n".join(re.sub(r"<!--.*?-->","",l).rstrip() for l in txt.splitlines())).strip()+"\n"
    cfp=outdir/(fp.stem+"_干净版.txt"); cfp.write_text(clean,encoding="utf-8")
    jfp.write_text(json.dumps(d,ensure_ascii=False,indent=1),encoding="utf-8")
    cmd='cd "%s" && python3 generate.py --movie %s --input "%s" --out-dir "%s"'%(
        ROOT/"src/film_narrator/narration",d["movie"],str(fp),str(out_write("解说稿")/("studio_"+tag)))
    return {"ok":True,"txt":str(fp),"clean":str(cfp),"json":str(jfp),"cmd":cmd,"scenes":d["stats"]["scenes"],
            "beats":d["stats"]["lines"]+d["stats"]["shots"]+d["stats"]["sfx"]}
GEN={"running":False,"done":False,"stopped":False,"log":"","out":""}
GENPROC=None
GENSTYLE_FP=BASE/"state/gen_style.json"
GENTHINK_FP=BASE/"state/gen_thinking.json"
def gen_thinking(): return loadj(GENTHINK_FP,{"thinking":"on"}).get("thinking","on")
GEN_STYLES={"第三人称顺叙":ROOT/"src/film_narrator/narration/prompts/第三人称顺叙.md",
            "第一人称":ROOT/"src/film_narrator/narration/prompts/第一人称.md"}
def gen_style():
    """持久化的风格可能是旧版本遗留的已删档位——未知值一律回落到默认档，
    否则下拉框显示与实际生成用的提示词会不一致。"""
    st=loadj(GENSTYLE_FP,{"style":"第三人称顺叙"}).get("style","第三人称顺叙")
    return st if st in GEN_STYLES else "第三人称顺叙"
# ── 第一人称：叙述者(我)锁定 + MOSS 音色克隆 ──
GEN_NARRATOR_FP=BASE/"state/gen_narrator.json"
TTS_CFG=BASE/"state/tts_config.json"

# ── edge-tts（免费）音色清单与试听 ──
_TTS_VCACHE={"t":0,"list":None}
def _tts_voice_list():
    import time as _tm
    if _TTS_VCACHE["list"] is not None and _tm.time()-_TTS_VCACHE["t"]<86400: return _TTS_VCACHE["list"]
    out=[]
    try:
        import edge_tts,asyncio
        vs=asyncio.run(edge_tts.list_voices())
        for v in vs:
            loc=v.get("ShortName","")
            cats=v.get("VoiceTag",{}).get("ContentCategories",[]) or []
            if loc.startswith("zh-") or ("Multilingual" in loc):
                out.append({"id":loc,"gender":v.get("Gender",""),"loc":v.get("Locale",""),"cat":", ".join(cats)})
    except Exception:
        try:
            txt=subprocess.run(["edge-tts","--list-voices"],capture_output=True,text=True,timeout=60).stdout
            for ln in txt.splitlines():
                c=ln.split()
                if len(c)>=2 and (c[0].startswith("zh-") or "Multilingual" in c[0]):
                    out.append({"id":c[0],"gender":c[1],"loc":"","cat":""})
        except Exception: pass
    _TTS_VCACHE["t"]=_tm.time(); _TTS_VCACHE["list"]=out
    return out

def _tts_preview(voice,rate):
    """试听样本按 音色+语速 缓存到 state/，第二次秒回。"""
    import re as _re
    if not _re.match(r"^[a-zA-Z]{2,3}(-[a-zA-Z]{2,4}){0,2}-[A-Za-z]+Neural$",voice or ""):
        return (None,"音色名不合法")
    rate=(rate or "+0%").strip()
    if not _re.match(r"^[+-]\d{1,3}%$",rate): rate="+0%"
    key=_re.sub(r"[^A-Za-z0-9-]","",voice)+"_"+rate.replace("+","p").replace("-","m").replace("%","")
    fp=BASE/"state"/("tts_prev_%s.mp3"%key)
    if fp.exists() and fp.stat().st_size<1000:
        try: fp.unlink()
        except Exception: pass          # 上次失败的半成品不作缓存
    if not fp.exists():
        txt="你好，这是一段试听。深夜，城市刚刚安静下来，而我们故事的讲述，才刚刚开始。"
        err=""
        for _try in range(2):   # 冷连接偶发首败，自动重试一次
            try:
                import edge_tts,asyncio
                async def _r(): await edge_tts.Communicate(txt,voice,rate=rate).save(str(fp))
                asyncio.run(_r()); err=""
                break
            except Exception as e:
                err=str(e)[:100]
                try:
                    if fp.exists() and fp.stat().st_size<1000: fp.unlink()
                except Exception: pass
        if err: return (None,"试听合成失败："+err)
        if not fp.exists() or fp.stat().st_size<1000: return (None,"试听合成失败：空文件")
    return (str(fp),"")

# ── 百度语音合成（大模型/臻品音色）试听 ──
# 百度官方音色全量清单：复用 editor 的数据源（单一出处，两处不打架）；取不到时退回常用5个
def _baidu_voices_full():
    try:
        from film_narrator.synthesis.editor.routes import BAIDU_GROUPS as _BG
        return [(nm.split(" · ")[0], nm.split(" · ")[-1]+"·"+lib.replace("音库",""), str(per)) for lib,sc,per,nm in _BG]
    except Exception:
        return [("度怀安","温暖男声·大模型","4195"),("度涵竹","多情感女声·大模型","4189"),
                ("度沁遥","温柔客服·大模型","4197"),("阿龙","说书男声·臻品","4114"),("度书宁","亲和女声·大模型","6644")]
BAIDU_VOICES=_baidu_voices_full()
_BDT={"tok":"","t":0.0}
def _baidu_cfg():
    c=_tts_cfg(); return (c.get("BAIDU_API_KEY","") or os.getenv("BAIDU_API_KEY","") or _sec("BAIDU_API_KEY"),
                          c.get("BAIDU_SECRET_KEY","") or os.getenv("BAIDU_SECRET_KEY","") or _sec("BAIDU_SECRET_KEY"))
def _baidu_ok():
    k,_=_baidu_cfg(); return bool(k)
def _baidu_token():
    import time as _tm
    key,secret=_baidu_cfg()
    if not (key and secret): raise RuntimeError("未配置百度 Key/Secret")
    now=_tm.time()
    if _BDT["tok"] and now-_BDT["t"]<25*3600: return _BDT["tok"]
    u="https://aip.baidubce.com/oauth/2.0/token?grant_type=client_credentials&client_id=%s&client_secret=%s"%(urllib.parse.quote(key),urllib.parse.quote(secret))
    r=json.loads(urllib.request.urlopen(u,timeout=30).read()); tok=r.get("access_token","")
    if not tok: raise RuntimeError("百度取token失败:"+str(r)[:80])
    _BDT["tok"]=tok; _BDT["t"]=now; return tok
def _baidu_preview(per,rate):
    """百度试听：合成 mp3 缓存到 state/，返回 (path,ctype) 或 (None,err)。"""
    import re as _re
    if not _re.match(r"^\d{1,6}$",str(per or "")): return (None,"百度音色 ID 不合法")
    try: pct=int(_re.sub(r"[^0-9+-]","",(rate or "")) or 0)
    except Exception: pct=0
    spd=max(0,min(9,5+round(pct/20.0)))
    fp=BASE/"state"/("baidu_prev_%s_s%d.mp3"%(per,spd))
    if fp.exists() and fp.stat().st_size<500:
        try: fp.unlink()
        except Exception: pass
    if not fp.exists():
        txt="你好，这是一段百度语音合成的试听。深夜，城市刚刚安静下来，而我们故事的讲述，才刚刚开始。"
        try:
            import urllib.request
            tok=_baidu_token()
            q=urllib.parse.urlencode({"tex":txt,"tok":tok,"cuid":"preview","ctp":1,"lan":"zh",
                                      "spd":spd,"pit":5,"vol":5,"per":str(per),"aue":3})
            with urllib.request.urlopen("https://tsn.baidu.com/text2audio?"+q,timeout=60) as r: data=r.read()
            if data[:1]==b"{":
                j=json.loads(data); return (None,"百度TTS错误%s:%s"%(j.get("err_no"),j.get("err_msg")))
            fp.write_bytes(data)
        except Exception as e:
            try:
                if fp.exists() and fp.stat().st_size<500: fp.unlink()
            except Exception: pass
            return (None,"百度试听失败："+str(e)[:90])
    return (str(fp),"audio/mpeg")

def _tts_voices_unified(current="",rate="+18%"):
    out=[]
    for name,sub,per in BAIDU_VOICES:
        g="M" if "男" in sub else "F"
        out.append({"value":"baidu:"+per,"label":name,"sub":sub+" · 百度","gender":g})
    for v in _tts_voice_list():
        vid=v.get("id","")
        if not (vid.startswith("zh-CN") or vid.startswith("zh-HK") or vid.startswith("zh-TW") or re.search(r"liaoning|shaanxi",vid)):
            continue
        short=vid.replace("zh-CN-","").replace("zh-HK-","").replace("zh-TW-","").replace("Neural","")
        fem=(v.get("gender","")=="Female")
        out.append({"value":"edge:"+vid,"label":short,"sub":("女 · Edge" if fem else "男 · Edge"),"gender":"F" if fem else "M"})
    return {"voices":out,"current":current,"rate":rate,"baidu_ok":_baidu_ok()}
def gen_narrator(): return loadj(GEN_NARRATOR_FP,{"name":""}).get("name","")
def _tts_cfg(): return loadj(TTS_CFG,{})
def _moss_key(): return _tts_cfg().get("MOSS_API_KEY") or os.getenv("MOSS_API_KEY","") or _sec("MOSS_API_KEY")
def _cn_norm(x): return re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]','',(x or ''))
def _role_names():
    """从角色表抽角色名 + 身份档案(人设卡·身份)。兼容程序加的"序号"首列（表头探测偏移，无表头时数字首列兜底）。"""
    rp=PR.get("role_table") or ""; out=[]
    if rp and Path(rp).exists():
        # 身份档案列：按表头名定位（含新增「参与事件/经历」），不再按位置硬数（261214 加列后错位修复）
        LABELS=[("演员","演员"),("层级","层级"),("性别","性别"),("年龄","年龄"),("职业","职业"),
                ("与其他角色的关系","关系"),("性格","性格"),("人物弧光","弧光"),
                ("参与事件","参与事件"),("其他明确信息","其他")]
        off=0; want=None   # want=[(列下标, 显示名)…]；None=未读到表头，回落旧位置映射
        heads=["层级","性别","年龄","职业","关系","性格","弧光","其他"]
        def _hdr_map(cells):
            m=[]
            for i,h in enumerate(cells):
                for key,lab in LABELS:
                    if key in h: m.append((i,lab)); break
            return m
        for ln in Path(rp).read_text(encoding="utf-8",errors="replace").splitlines():
            t=ln.strip()
            if not t.startswith("|"): continue
            cols=[c.strip() for c in t.strip("|").split("|")]
            if len(cols)<2 or cols[0]=="" or set(cols[0])<=set("-: "): continue
            if cols[0]=="序号": off=1; want=_hdr_map(cols); continue
            if cols[0]=="角色名": off=0; want=_hdr_map(cols); continue
            if off==0 and len(cols)>2 and re.fullmatch(r"\d+",cols[0]): off=1   # 无表头的序号列表兜底
            name=re.sub(r'\s*[（(].*$','',cols[off]).strip()
            if not name: continue
            if want: prof="；".join("%s：%s"%(lab,cols[i]) for i,lab in want if i<len(cols) and cols[i] and cols[i] not in ("未明确","未知","无"))
            else:    prof="；".join("%s：%s"%(h,v) for h,v in zip(heads,cols[off+1:]) if v and v not in ("未明确","未知",""))
            out.append({"name":name,"full":cols[off],"prof":prof})
    return out

def _speaker_names():
    """叙述者候选=剧本对白说话人(去(画外)等括注、去未知)，按出现次数排序。与配音截音频同一命名空间。"""
    script=loadj(CFG_FP,{}).get("script_marked") or ""; cnt={}
    if script and Path(script).exists():
        for raw in Path(script).read_text(encoding="utf-8",errors="replace").splitlines():
            m=re.match(r'^<!--unit_id=\d+\s+t=[\d.]+-[\d.]+-->([^:：]+)[:：]',raw.strip())
            if m:
                who=re.sub(r'[（(].*?[)）]','',m.group(1)).strip()
                if not who or "未知" in who or "说话人" in who: continue
                cnt[who]=cnt.get(who,0)+1
    return sorted(cnt, key=lambda k:-cnt[k])
def _match_role_identity(name):
    """尽力把剧本说话人映射到角色表身份档案：先全等，再比前2字(抓 柯尔/琳恩/安娜 这类)。"""
    rows=_role_names(); nn=_cn_norm(name)
    for r in rows:
        if _cn_norm(r["name"])==nn: return r["prof"]
    if len(nn)>=2:
        for r in rows:
            if _cn_norm(r["name"])[:2]==nn[:2]: return r["prof"]
    import difflib
    best=None; bs=0.0
    for r in rows:
        rn=_cn_norm(r["name"])
        if rn[:1]==nn[:1]:
            sc=difflib.SequenceMatcher(None,nn,rn).ratio()
            if sc>bs: bs=sc; best=r
    return best["prof"] if (best and bs>=0.4) else ""

def _extract_char_audio(video, script_fp, char, target_s=15.0):
    """从剧本 script_marked 里挑 who≈char 的对白行发声秒，ffmpeg 截音频拼成参考样本 wav。"""
    import tempfile
    segs=[]
    try:
        for raw in Path(script_fp).read_text(encoding="utf-8",errors="replace").splitlines():
            m=re.match(r'^<!--unit_id=\d+\s+t=([\d.]+)-([\d.]+)-->([^:：]+)[:：]',raw.strip())
            if m:
                who=re.sub(r'[（(].*?[)）]','',m.group(3)).strip()
                if _cn_norm(who)==_cn_norm(char) or (_cn_norm(char) and _cn_norm(char) in _cn_norm(who)):
                    segs.append((float(m.group(1)),float(m.group(2))))
    except Exception: pass
    if not segs: return None
    tmp=tempfile.mkdtemp(prefix="voiceref_"); parts=[]; acc=0.0
    for i,(a,b) in enumerate(segs):
        if acc>=target_s: break
        dur=max(0.6,min(b-a,4.0))
        op=Path(tmp)/("seg%03d.wav"%i)
        subprocess.run(["ffmpeg","-y","-v","error","-ss","%.3f"%a,"-t","%.3f"%dur,"-i",video,
                        "-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(op)],capture_output=True)
        if op.exists() and op.stat().st_size>2000: parts.append(op); acc+=dur
    if not parts: return None
    lst=Path(tmp)/"list.txt"; lst.write_text("\n".join("file '%s'"%p for p in parts),encoding="utf-8")
    out=Path(tmp)/"ref.wav"
    subprocess.run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",str(lst),
                    "-c:a","pcm_s16le",str(out)],capture_output=True)
    return str(out) if out.exists() and out.stat().st_size>4000 else None

def _extract_range_audio(video, start, end, max_s=30.0):
    """按用户选定时间段截参考音频(单声道16k wav)，上限 max_s 秒。"""
    import tempfile
    end=min(float(end), float(start)+max_s)
    tmp=tempfile.mkdtemp(prefix="voiceref_"); out=Path(tmp)/"ref.wav"
    subprocess.run(["ffmpeg","-y","-v","error","-ss","%.3f"%float(start),"-to","%.3f"%end,"-i",video,
                    "-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(out)],capture_output=True)
    return str(out) if out.exists() and out.stat().st_size>4000 else None

def _moss_synth(text, voice_id):
    """用已克隆的 voice_id 合成文本，返回 (ok, mp3字节/错误)。"""
    c=_tts_cfg(); key=_moss_key()
    model=c.get("MOSS_TTS_MODEL","moss-tts-2.0-flash-preview"); base=c.get("MOSS_BASE","https://api.mosi.cn/v1")
    if not key: return (False,"未配置 MOSS_API_KEY")
    if not voice_id: return (False,"该角色尚未克隆音色")
    bd=json.dumps({"model":model,"input":text,"voice_id":voice_id,"response_format":"mp3","delivery_method":"url"}).encode()
    req=urllib.request.Request(base+"/audio/speech",data=bd,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    try:
        r=json.loads(urllib.request.urlopen(req,timeout=120).read())
        url=r.get("url") or (r.get("data") or {}).get("url")
        if not url: return (False,"MOSS 未返回音频")
        return (True,urllib.request.urlopen(url,timeout=60).read())
    except Exception as e: return (False,"MOSS 合成失败：%s"%str(e)[:120])

def _moss_register(ref_path, name):
    key=_moss_key()
    if not key: return (False,"未配置 MOSS_API_KEY（请在 state/tts_config.json 填 MOSS_API_KEY）")
    boundary="----fnbound%d"%int(time.time())
    def fld(k,v): return ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"%(boundary,k,v)).encode()
    body=fld("name",name)
    with open(ref_path,"rb") as f: data=f.read()
    body+=("--%s\r\nContent-Disposition: form-data; name=\"audio_sample\"; filename=\"%s\"\r\nContent-Type: audio/wav\r\n\r\n"%(boundary,os.path.basename(ref_path))).encode()+data+b"\r\n"
    body+=("--%s--\r\n"%boundary).encode()
    req=urllib.request.Request("https://api.mosi.cn/v1/audio/voices",data=body,
        headers={"Authorization":"Bearer "+key,"Content-Type":"multipart/form-data; boundary="+boundary})
    try:
        r=json.loads(urllib.request.urlopen(req,timeout=120).read())
        vid=r.get("id") or (r.get("voice") or {}).get("id") or r.get("voice_id")
        return (True,vid) if vid else (False,"MOSS 未返回 voice_id：%s"%str(r)[:160])
    except Exception as e:
        return (False,"MOSS 注册失败：%s"%str(e)[:160])


def _clone_key(provider):
    """按厂商解析克隆/合成用的 Key。"""
    c = _tts_cfg()
    if provider == "moss":
        return _moss_key()
    if provider == "minimax":
        return (c.get("MINIMAX_API_KEY") or os.getenv("MINIMAX_API_KEY", "")
                or _sec("MINIMAX_API_KEY")
                or _cfgmod.providers().get("minimax", {}).get("api_key", ""))
    if provider == "elevenlabs":
        return (c.get("ELEVENLABS_API_KEY") or os.getenv("ELEVENLABS_API_KEY", "")
                or _sec("ELEVENLABS_API_KEY"))
    return ""


def _clone_models():
    """列出已配 Key 的克隆厂商及其模型（厂商→模型 二级结构）。"""
    from film_narrator.capabilities import voice as _V
    out = []
    for pid, m in _V.PROVIDERS.items():
        if not _clone_key(pid):
            continue
        out.append({"provider": pid, "display": m["name"],
                    "models": [{"id": x["id"], "name": x["name"]} for x in m.get("models", [])]})
    return {"providers": out}


def _wav_from_bytes(blob, suffix=".wav"):
    """把上传的音频字节转成单声道 16k wav，返回路径（失败返回 None）。"""
    import tempfile
    tmp = tempfile.mkdtemp(prefix="voiceref_")
    src = Path(tmp) / ("in" + (suffix or ".wav"))
    src.write_bytes(blob)
    out = Path(tmp) / "ref.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                    "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)],
                   capture_output=True)
    return str(out) if out.exists() and out.stat().st_size > 4000 else None

def _fp_lock_header():
    nm=gen_narrator(); prof=_match_role_identity(nm)
    if not nm: return ""
    h="\n\n# 【任务单·叙事者锁定】\n- 本片第一人称叙述者「我」固定为：%s。\n"%nm
    if prof: h+="- 其身份档案（人设卡·身份，据此锁定视角/词汇域/语气）：%s。\n"%prof
    h+="- 禁止 §2 自选叙事者或中途换人；全程以该角色的第一人称与认知边界叙述。\n"
    return h

GENPARAMS_FP=BASE/"state/gen_params.json"
def _pint(v,lo,hi):
    """空=自动(None)；非法=-1；合法=整数。"""
    v=str(v or "").strip()
    if v=="": return None
    if not re.match(r"^\d+$",v): return -1
    n=int(v)
    return n if lo<=n<=hi else -1
def gen_params(): return loadj(GENPARAMS_FP,{})
GPR_FIELDS=(("words_min",100,20000,"字数下限"),("words_max",100,20000,"字数上限"),
            ("blk_min",0,100,"原片段下限%"),("blk_max",0,100,"原片段上限%"))
GEN_WORDS_DEFAULT=(3000,5000)     # 电影解说稿默认档：留空即按此区间（面板占位值与之同步）
GEN_BLK_DEFAULT_PCT=(10,20)        # 原片段默认档：【原片】行数占解说行总数的 10%–20%（面板占位值与之同步）

def gen_params_active():
    """生效的篇幅覆写：字数区间（绝对字）＋原片段占比区间（占成片台词行数的百分比）。
       只填一端也生效（当作单边约束）；全空＝按片长自动。"""
    p=gen_params(); o={}
    for k,lo,hi,_nm in GPR_FIELDS:
        v=_pint(p.get(k),lo,hi)
        if v is None: continue
        if v<0: continue                      # 非法值按"未填"处理，不阻断生成
        if k.startswith("blk"): o[k]=v        # 百分比允许 0
        elif v>0: o[k]=v
    return o
def _rng_txt(a,b,unit,pct=False):
    """区间文案：两端都有→"A–B 单位"；只有一端→"至少/不超过"。"""
    s=(lambda v: ("%d%%"%v) if pct else ("%d %s"%(v,unit)))
    if a is not None and b is not None: return "%s–%s"%(("%d%%"%a) if pct else ("%d"%a), ("%d%%"%b) if pct else ("%d %s"%(b,unit)))
    if a is not None: return ("不少于 %d%%"%a) if pct else ("至少 %d %s"%(a,unit))
    return ("不超过 %d%%"%b) if pct else ("不超过 %d %s"%(b,unit))

def gen_override_block():
    a=gen_params_active(); L=[]
    w0,w1,b0,b1=a.get("words_min"),a.get("words_max"),a.get("blk_min"),a.get("blk_max")
    if True:                                   # 字数档恒定输出：有覆写用覆写，否则用默认档
        a0,a1=w0 if w0 is not None else GEN_WORDS_DEFAULT[0], w1 if w1 is not None else GEN_WORDS_DEFAULT[1]
        src="面板覆写" if (w0 is not None or w1 is not None) else "默认档"
        L.append("- 解说总字数（只算解说行，【原片】台词与前缀不计）：目标 %s，最终字数必须满足；"
                 "行数按分行纪律自行推导，禁止靠拉长单句凑字数。（%s）"%(_rng_txt(a0,a1,"字"),src))
    if True:                                   # 原片块档恒定输出：面板给了用面板值，没给用默认百分比
        _set=(b0 is not None or b1 is not None)
        _b0=b0 if b0 is not None else GEN_BLK_DEFAULT_PCT[0]
        _b1=b1 if b1 is not None else GEN_BLK_DEFAULT_PCT[1]
        L.append("- 原片块预算：全片【原片】行数应占成片解说行总数的 %s；块数由该比例与每块 3–8 行自然推导，"
                 "只放在情绪锚点与反转点，块内行序与原片一致。（%s）"
                 %(_rng_txt(_b0,_b1,"",pct=True),"面板覆写" if _set else "默认档"))
    if not L: return ""
    return "\n\n# 【任务单·篇幅】\n- 以下为本次生成的篇幅约束，优先级高于上文默认档位。\n" + "\n".join(L) + "\n"


# ── 全站通用「web 确认弹窗」：替代浏览器原生 confirm（原生弹窗样式失控、且容易把内部术语直接甩给用户）──
_CFM_JS=r"""
function askConfirm(o,onOk){
 var m=document.getElementById("cfmbox");
 function close(){m.classList.remove("show")}
 if(!m){m=document.createElement("div");m.id="cfmbox";m.className="cfm";
  m.innerHTML='<div class="cfm-card"><div class="cfm-title"></div><div class="cfm-msg"></div><div class="cfm-acts"><button class="cfm-btn cfm-no"></button><button class="cfm-btn cfm-ok"></button></div></div>';
  document.body.appendChild(m);
  m.addEventListener("click",function(e){if(e.target===m)close()});
  document.addEventListener("keydown",function(e){if(e.key==="Escape"&&m.classList.contains("show"))close()});
 }
 m.querySelector(".cfm-title").textContent=o.title||"请确认";
 m.querySelector(".cfm-msg").innerHTML=String(o.msg||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/\n/g,"<br>");
 var y=m.querySelector(".cfm-ok"),n=m.querySelector(".cfm-no");
 y.textContent=o.ok||"确定";n.textContent=o.cancel||"取消";
 y.onclick=function(){close();if(onOk)onOk()};n.onclick=close;
 m.classList.add("show");y.focus();
}
"""
_PST_JS=r"""
/* ── 页面状态层（261214）────────────────────────────────────────────────────
   需求：材料上传 / ① 内容理解 / ② 解说稿 三页各自独立——不管是刷新，还是点了别的
   页面再回来，本页都保持离开时的样子，不要「又从头加载一遍」（滚动位置、播放进度不丢）。
   本层只做所有页面通用、且不可能猜错的部分：窗口与各滚动容器的位置、每个 <video> 的进度；
   页面特有的语义状态（筛选、当前 tab、正在编辑的稿子）由各页自己 __pst.set()。
   存储键按「路径 + 项目」分开：换项目不串，同项目各页互不覆盖。 */
(function(){
 var pid=(location.search.match(/[?&]project=([^&]+)/)||[])[1]||'';
 var KEY='pst_'+(location.pathname.replace(/[^\w.-]/g,'')||'root')+(pid?'_'+pid:'');
 var S={};try{S=JSON.parse(localStorage.getItem(KEY)||'{}')||{}}catch(e){S={}}
 if(typeof S.y!=='number')S.y=0;if(!S.sc)S.sc={};if(!S.v)S.v={};
 var tm=null,_last=null;
 function flush(){tm=null;var j;try{j=JSON.stringify(S)}catch(e){return}
  if(j===_last)return;_last=j;try{localStorage.setItem(KEY,j)}catch(e){}}   // 内容没变不写盘
 function save(){if(tm)return;tm=setTimeout(flush,300)}                      // 高频事件 300ms 合并
 try{history.scrollRestoration='manual'}catch(e){}   // 位置由本页画完首屏后自己恢复，别让浏览器抢
 document.addEventListener('scroll',function(e){var t=e.target;
  if(!t||t===document||t===document.body){var y=Math.round(window.scrollY||0);if(S.y===y)return;S.y=y;save();return}
  var id=t.id;if(!id||t.scrollHeight-t.clientHeight<24)return;              // 没有滚动条的容器不记
  var v=Math.round(t.scrollTop);if(S.sc[id]===v)return;S.sc[id]=v;save()},true);
 document.addEventListener('timeupdate',function(e){var v=e.target;
  if(!v||v.tagName!=='VIDEO'||!v.id)return;
  var t=Math.round(v.currentTime||0);if(Math.abs((S.v[v.id]||0)-t)<1)return;   // 1 秒粒度够用
  S.v[v.id]=t;save()},true);
 document.addEventListener('pagehide',flush);
 document.addEventListener('visibilitychange',function(){if(document.visibilityState==='hidden')flush()});
 /* 视频进度：等 metadata 到位再接，不抢首屏（① 的 mp4 非 faststart，抢了会拖慢封面 LCP） */
 function arm(){document.querySelectorAll('video[id]').forEach(function(v){var t=S.v[v.id];if(!t||v._pst)return;v._pst=1;
  var go=function(){if(v._pending!=null||v.currentTime>0)return;   // 用户已经自己跳过 → 不覆盖
   v._pstSeek=Date.now();try{v.currentTime=t}catch(e){}};
  if(v.readyState>=1)go();else v.addEventListener('loadedmetadata',go,{once:true})})}
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',arm);else arm();
 /* 被外壳嵌着时，页内 <a href="/xxx"> 交给外壳换帧（本页实例不销毁）；/api/ 开头是下载，照旧 */
 if(top!==window)document.addEventListener('click',function(e){
  var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;if(!a)return;
  var h=a.getAttribute('href')||'';if(h.charAt(0)!=='/'||h.indexOf('/api/')===0)return;
  e.preventDefault();var g=null;try{g=parent.__go}catch(err){}
  if(g)g(h);else location.href=h;},true);
 window.__pst={
  /* 跨工序页跳转：有外壳只换帧，状态原地保留；没外壳退化成整页跳转 */
  nav:function(u){var full=u+(u.indexOf('?')<0?'?':'&')+(pid?'project='+pid:'');
   if(top!==window){var g=null;try{g=parent.__go}catch(e){} if(g){g(full);return}}
   location.href=full},
  get:function(k,d){return S[k]===undefined?d:S[k]},
  set:function(k,v){S[k]=v;save()},
  y:function(){return S.y||0},
  vtime:function(id){return S.v[id]||0},
  /* 把窗口与各滚动容器搬回上次的位置。首屏画完调，可重复调（内容高度会随渲染变化） */
  scroll:function(){if(S.y>2)window.scrollTo(0,S.y);
   for(var id in S.sc){var el=document.getElementById(id);if(el)el.scrollTop=S.sc[id]}},
  flush:flush};
})();
"""

def _ins_head(s,html):
    """在 </head> 前插入。用最后一次出现的位置，并把 html 里可能的 </head> 字面量去掉，
    避免注入内容自身带 </head> 时把后续注入吞进 <style>（261209 真踩过：CSS 注释里写了 </head>，
    导致 preload 与 __VDUR 被塞进注释里静默失效）。"""
    html=str(html).replace("</head>","")
    i=s.rfind("</head>")
    return s if i<0 else s[:i]+html+s[i:]

def _icons():
    """Lucide 图标 sprite＋.ic 样式（单点维护在 icons.js 旁的 icons.svg 生成物，见 自检/图标说明）。"""
    try:
        f=BASE/"icons.spr"; k=int(f.stat().st_mtime)
        if _TH_CACHE.get("ik")!=k or not _TH_CACHE.get("iv"):
            _TH_CACHE.update(ik=k,iv=f.read_text(encoding="utf-8"))
        return _TH_CACHE["iv"]
    except Exception: return ""

def _controls_css():
    """控件规范层：所有页面（含 ①）统一注入，且必须排在主题层之后，保证按钮跨页一致。"""
    try:
        f=BASE/"控件.css"; k=int(f.stat().st_mtime)
        if _TH_CACHE.get("ck")!=k or not _TH_CACHE.get("cv"):
            _TH_CACHE.update(ck=k,cv=f.read_text(encoding="utf-8"))
        return _TH_CACHE["cv"]
    except Exception: return ""

_TH_CACHE={}
def _select_layer():
    """主题化下拉浮层片段：原生 select 展开后由系统绘制，跟深色界面不搭。
    单点维护在 下拉.html，按 mtime 记忆化，改样式不用重启服务。"""
    try:
        f=BASE/"下拉.html"; k=int(f.stat().st_mtime)
        if _TH_CACHE.get("sm")!=k or not _TH_CACHE.get("smv"):
            _TH_CACHE.update(sm=k,smv=f.read_text(encoding="utf-8"))
        return _TH_CACHE["smv"]
    except Exception: return ""

def _theme_css():
    """主题层单点维护在 theme.css；按 mtime 记忆化，改样式不用重启服务。"""
    try:
        f=BASE/"theme.css"; k=int(f.stat().st_mtime)
        if _TH_CACHE.get("k")!=k or not _TH_CACHE.get("v"): _TH_CACHE.clear(); _TH_CACHE.update(k=k,v=f.read_text(encoding="utf-8"))
        return _TH_CACHE["v"]
    except Exception: return ""

def _material_out():
    """当前项目的材料清单：/api/material 与 upload 页服务端直出共用同一份，杜绝首帧空窗。"""
    m=loadj(MAT,{})
    _mv=(m.get("video") or "").strip(); vp=_mv if (_mv and Path(_mv).exists()) else PR.get("src_video","")
    sp=PR.get("ocr_srt") or m.get("srt","")
    out={"video":vp,"video_name":os.path.basename(vp) if vp else "","video_info":media_info(vp) if vp and Path(vp).exists() else None,
         "srt":sp,"srt_name":os.path.basename(sp) if sp else "",
         "srt_info":({"size_kb":round(Path(sp).stat().st_size/1024,1),"mtime":int(Path(sp).stat().st_mtime)} if sp and Path(sp).exists() else None),
         "from_upload":bool(m.get("video") or m.get("srt")),"uploads":[str(x) for x in _video_pool()[:20]]}
    cf=PR.get("cast_file") or ""; cs=PR.get("cast_srt") or ""
    out["cast"]=cf; out["cast_name"]=os.path.basename(cf) if cf else ""
    out["cast_rows"]=(len([l for l in Path(cf).read_text(encoding="utf-8",errors="replace").splitlines() if l.strip()]) if cf and Path(cf).exists() else 0)
    out["cast_srt_name"]=os.path.basename(cs) if cs else ""
    rp=PR.get("role_table") or m.get("role","")
    out["role"]=rp; out["role_name"]=os.path.basename(rp) if rp else ""
    if rp and Path(rp).exists():
        info={"rows":_role_rows(Path(rp).read_text(encoding="utf-8",errors="replace"))}
        if ROLE.get("out")==rp and ROLE.get("cov"): info["cov"]=ROLE["cov"]
        out["role_info"]=info
    if sp and Path(sp).exists():
        txt=Path(sp).read_text(encoding="utf-8",errors="replace")
        ts=re.findall(r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})',txt)
        def sec(g,i): return int(g[i])*3600+int(g[i+1])*60+int(g[i+2])+int(g[i+3].ljust(3,'0'))/1000
        _le=round(max([sec(t,4) for t in ts]),2) if ts else 0
        _dur=(out.get("video_info") or {}).get("duration_s") or 0
        _cov=round(_le/_dur*100,1) if _dur else None
        out["srt_info"].update({"cues":len(ts),"last_end":_le,
                                "film_end":round(_dur,1) if _dur else None,"cover_pct":_cov})
    scp=SCRIPT.get("out") or loadj(CFG_FP,{}).get("script_marked") or ""
    out["script"]=scp; out["script_name"]=os.path.basename(scp) if scp else ""
    out["script_ready"]=bool(SCRIPT.get("done") or (scp and Path(scp).is_file()))
    return out

def _page(name,tab):
    """读页面并把 <title> 里的片名换成当前项目名：标签页不再全是 localhost:8800
    （规范 Accurate page titles）。_pin() 已把上下文钉到本页项目，PR 直接可用。"""
    try:
        s=(BASE/name).read_text(encoding="utf-8")
        _ic=_icons()
        if _ic:
            m=re.search(r"<body[^>]*>", s)
            if m: s=s[:m.end()]+"\n"+_ic+s[m.end():]
        _th=_theme_css()
        # ① 内容理解不套主题层：用户明确说美化后不如原来（场头被做成卡片、每行多出一个带光晕的蓝点），
        #    所以 ① 维持扁平的原始观感；其余页面继续用主题层。P0 的对比度/焦点环在 index.html 自己的
        #    <style> 里，不受这里影响。
        if _th and "id=theme" not in s and name!="index.html":
            s=_ins_head(s,"<style id=theme>"+_th+"</style>")
        _ck=_controls_css()          # 控件层：所有页面都注入，且排在最后（跨页按钮必须一致）
        if _ck and "id=controls" not in s:
            s=_ins_head(s,"<style id=controls>"+_ck+"</style>")
        if "id=cfmjs" not in s:                  # 通用确认弹窗（样式在 控件.css 的 .cfm 层）
            s=_ins_head(s,'<script id=cfmjs>'+_CFM_JS+'</script>')
        if "id=pstjs" not in s:                  # 页面状态层：刷新/切页再回来，本页保持离开时的样子
            s=_ins_head(s,'<script id=pstjs>'+_PST_JS+'</script>')
        _sm=_select_layer()                       # 下拉浮层：注入到 </body> 前，须在页面脚本之后
        if _sm and "id=selcss" not in s:
            j=s.rfind("</body>"); s=s[:j]+_sm+s[j:] if j>=0 else s+_sm
        film=str((PR.get("name") if isinstance(PR,dict) else "") or "").strip()
        if film: s=s.replace("<title>"+tab+" · 电影解说</title>","<title>"+tab+" · "+film+"</title>",1)

        # LCP 优化（261209）：① 封面就是 LCP 元素。
        #   原来 HTML 里是裸的 /media/poster、/media/movie，靠页面脚本事后补 ?project=，
        #   浏览器先按「当前项目」发一轮、属性被改写后再发一轮 → Lighthouse 里 Load Delay 1981ms。
        #   现在服务端（_pin 已钉好项目）直接把参数写进标签，并给封面加 preload，首轮就取对的东西。
        pid=_cur_id() or ""
        if pid:
            q="project="+urllib.parse.quote(pid)
            s=re.sub(r'(?:src|poster)="/media/(?:movie|poster)"',
                     lambda m: m.group(0)[:-1]+"?"+q+'"', s)
            if "/media/poster?"+q in s and "rel=preload" not in s and 'rel="preload"' not in s:
                s=_ins_head(s,'<link rel=preload as=image href="/media/poster?'+q+'">')
            # LCP 第二刀：本片 mp4 不是 faststart（moov 不在文件头），preload=metadata 会让浏览器
            # 开局拉 ~5.6MB 找 moov，把带宽/连接（本服务是 HTTP/1.0，每请求新建连接）全占掉，
            # 封面这个 LCP 元素被挤到 1.9s 之后才开始加载。改成按需加载，时长由服务端注入兜底。
            if name=="index.html":
                s=re.sub(r'(<video[^>]*?)preload=("?)metadata\2', r'\1preload=\2none\2', s, count=1)
                dur=(media_info(PR.get("src_video","")) or {}).get("duration_s") if PR.get("src_video") else None
                if dur: s=_ins_head(s,"<script>window.__VDUR=%s;</script>"%dur)
            if name=="upload.html":
                # 首帧直出（学成熟网页的 SSR 内嵌数据）：材料清单随 HTML 一起到，
                # 刷新不再出现"片名/时长/文件条"空窗；页面脚本消费一次后照常走接口。
                try:
                    s=_ins_head(s,'<script id=matjs>window.__MAT='+json.dumps(_material_out()).replace("</","<\\/")+'</script>')
                except Exception: pass
        return s.encode("utf-8")
    except Exception:
        return (BASE/name).read_bytes()

def _editor_page():
    """③ 视频合成：直接把剪辑台(editor)作为外壳的一层 iframe 页渲染，去掉 step3→#wb 的双层嵌套
       （双层 iframe 会吞掉触控板惯性滚动，导致表格滑到一半卡住）。注入 __pst 让顶栏导航在壳内换帧。"""
    try:
        s=editor.HTML
        sm=editor._select_layer()
        if sm: s=s.replace("</body>", sm+"</body>", 1)
        s=(s.replace("__PID__", _cur_id() or "")
             .replace("__MOVIE_NAME__", os.path.basename(str(editor.SRC)))
             .replace("__SRCW__", str(editor._src_wh()[0]))
             .replace("__SRCH__", str(editor._src_wh()[1]))
             .replace("__JSVER__", editor.html_hash()))
        if "id=pstjs" not in s: s=_ins_head(s, '<script id=pstjs>'+_PST_JS+'</script>')
        if "id=cfmjs" not in s: s=_ins_head(s, '<script id=cfmjs>'+_CFM_JS+'</script>')
        return s.encode("utf-8")
    except Exception:
        return None

# ── 工作台外壳（261214）：切页不重载 ─────────────────────────────────────────
# 四个工序页默认由外壳承载：单文档 + 客户端路由 + 页面实例常驻（keep-alive）。
# 帧内页面用 ?embed=1 取裸页；?shell=0 是随时退回旧「整页跳转」行为的开关，出问题不用回滚代码。

# ── 设置页 API ──────────────────────────────────────────────────────────────────
_SETTINGS_PROVIDERS = ("dashscope","openai","moonshot","deepseek","ark","gemini","glm","minimax","hunyuan","siliconflow","xai","groq","mistral")
_SETTINGS_BASES = {
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "openai": "https://api.openai.com/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    "deepseek": "https://api.deepseek.com",
    "ark": "https://ark.cn-beijing.volces.com/api/v3",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "glm": "https://open.bigmodel.cn/api/paas/v4",
    "minimax": "https://api.minimaxi.chat/v1",
    "hunyuan": "https://api.hunyuan.cloud.tencent.com/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "xai": "https://api.x.ai/v1",
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
}
# 服务商内部 id → 界面显示名（与设置页保持一致）
_PROVIDER_NAMES = {
    "dashscope": "阿里云百炼", "openai": "OpenAI", "moonshot": "Kimi",
    "deepseek": "DeepSeek", "ark": "火山方舟", "gemini": "Gemini",
    "glm": "智谱", "minimax": "MiniMax", "hunyuan": "腾讯混元",
    "siliconflow": "硅基流动", "xai": "xAI", "groq": "Groq", "mistral": "Mistral",
}
# 各服务商用于"测试连接"的默认模型（裸名，OpenAI 兼容，不加 provider/ 前缀）
_PROVIDER_TEST_MODEL = {
    "dashscope": "qwen-plus", "openai": "gpt-4o-mini", "moonshot": "moonshot-v1-8k",
    "deepseek": "deepseek-chat", "ark": "doubao-seed-2.1-pro", "gemini": "gemini-2.5-flash",
    "glm": "glm-4-plus", "minimax": "MiniMax-Text-01", "hunyuan": "hunyuan-turbo",
    "siliconflow": "deepseek-ai/DeepSeek-V3", "xai": "grok-3",
    "groq": "llama-3.3-70b-versatile", "mistral": "mistral-large-latest",
}

def _provider_test_model(provider):
    """优先取清单里该厂商已登记的模型，其次用内置默认名。"""
    for row in registry.pool():
        if row.get("provider") == provider and row.get("model"):
            return row["model"]
    return _PROVIDER_TEST_MODEL.get(provider, "gpt-4o-mini")

def _mask_key(k):
    if not k: return ""
    if len(k) > 14: return k[:8] + "…" + k[-4:]
    return "***"

# 非对话/生成类模型关键字：拉取 /models 后剔除，只留可用于角色表／解说稿／画面匹配的模型。
_NON_CHAT_MARKS = ("embedding", "embed", "bge-", "rerank", "moderation", "whisper",
                   "transcribe", "asr", "tts", "speech", "audio", "voice-", "realtime",
                   "dall", "image", "sora", "ocr", "captions", "music")

def _is_chat_model(mid):
    m = (mid or "").lower()
    if not m or m.startswith(("davinci-", "babbage-")):
        return False
    return not any(k in m for k in _NON_CHAT_MARKS)

def _provider_models(base, api_key):
    """调用 OpenAI 兼容端点 GET {base}/models，返回可勾选的对话类模型 id。
    端点不支持 / 网络失败时返回 auth=False 并提示手动添加。"""
    import urllib.request, urllib.error
    if not base:
        return {"ok": False, "err": "未知服务商或未填 Base URL"}
    if not api_key:
        return {"ok": False, "err": "请先输入 API Key"}
    req = urllib.request.Request(base.rstrip("/") + "/models", method="GET",
                                 headers={"Authorization": "Bearer " + api_key})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            payload = json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "auth": True, "err": "Key 无效（%d）" % e.code}
        return {"ok": False, "err": "该厂商不提供模型列表（HTTP %d），请手动添加" % e.code}
    except Exception as e:
        return {"ok": False, "err": "网络错误：%s，请手动添加" % str(e)[:80]}
    items = payload.get("data") or payload.get("models") or []
    ids = []
    for it in items:
        mid = str((it or {}).get("id") if isinstance(it, dict) else it or "").strip()
        if not mid and isinstance(it, dict) and it.get("name"):
            mid = str(it["name"]).split("/")[-1].strip()
        if mid and _is_chat_model(mid) and mid not in ids:
            ids.append(mid)
    return {"ok": True, "models": sorted(ids, key=str.lower)}

def _available_models():
    """已配密钥的厂商 + 该厂商在清单里的模型，供工序页二级下拉使用。

    下拉与「设置 · 大模型设置」同源：配了什么厂商的 key、加了什么模型，这里就有什么，
    没配 key 的厂商不出现。清单是全局的，三个环节共用，不再各自维护一份。
    """
    rows = registry.pool()
    grouped, order = {}, []
    for r in rows:
        if not r.get("key"):
            continue                       # 没密钥的模型不进取用列表
        pname = r.get("provider") or registry.provider_of_base(r.get("base") or "")
        if not pname:
            pname = "custom"
        if pname not in grouped:
            grouped[pname] = []
            order.append(pname)
        if r["model"] not in grouped[pname]:
            grouped[pname].append(r["model"])
    provs = _cfgmod.providers()
    result = [{"provider": pname,
               "display": _PROVIDER_NAMES.get(pname, pname),
               "base_url": (provs.get(pname) or {}).get("base_url", ""),
               "models": sorted(grouped[pname], key=str.lower)} for pname in order]
    return {"providers": result}


def _settings_get():
    """返回各服务商的脱敏状态，供设置页显示。"""
    from film_narrator.core import config as _cfg
    from film_narrator.studio import upstream as _up
    provs = _cfg.providers()
    out = {}
    for p in _SETTINGS_PROVIDERS:
        key = provs.get(p, {}).get("api_key", "")
        base = provs.get(p, {}).get("base_url", "")
        # 清单里该厂商已登记的模型（设置页据此显示已添加的模型）
        out[p] = {"configured": bool(key), "masked": _mask_key(key),
                  "base_url": base,
                  "models": sorted({r["model"] for r in registry.pool()
                                    if r.get("provider") == p}, key=str.lower),
                  "using": {t: registry.active(t) for t in ("cast", "narration", "match")}}
    # tavily
    tv = _cfg.block("tavily")
    tv_key = (tv.get("api_key") or "").strip() if isinstance(tv, dict) else ""
    out["tavily"] = {"configured": bool(tv_key), "masked": _mask_key(tv_key)}
    # tts
    tts = _cfg.block("tts")
    _bak = (tts.get("baidu_api_key") or "") if isinstance(tts, dict) else ""
    _bsk = (tts.get("baidu_secret_key") or "") if isinstance(tts, dict) else ""
    _mok = _clone_key("moss"); _mmk = _clone_key("minimax"); _elk = _clone_key("elevenlabs")
    out["tts"] = {"engine": (tts.get("engine") or "edge") if isinstance(tts, dict) else "edge",
                  "baidu_configured": bool(_bak.strip()),
                  "baidu_api_key_masked": _mask_key(_bak),
                  "baidu_secret_key_masked": _mask_key(_bsk),
                  "moss_configured": bool(_mok), "moss_masked": _mask_key(_mok),
                  "minimax_configured": bool(_mmk), "minimax_masked": _mask_key(_mmk),
                  "elevenlabs_configured": bool(_elk), "elevenlabs_masked": _mask_key(_elk)}
    _tj = _tts_cfg()
    out["tts"]["azure_configured"] = bool((_tj.get("AZURE_SPEECH_KEY") or "").strip())
    out["tts"]["doubao_configured"] = bool((_tj.get("DOUBAO_ACCESS_TOKEN") or "").strip() and (_tj.get("DOUBAO_APP_ID") or "").strip())
    # ocr
    out["ocr"] = {"ready": _up.installed()}
    return out

def _settings_post(data):
    """处理设置页的保存/测试请求。"""
    from film_narrator.core import config as _cfg
    action = data.get("action")
    if action == "save_provider":
        provider = data.get("provider", "")
        api_key = (data.get("api_key") or "").strip()
        base_url = (data.get("base_url") or "").strip()
        if provider not in _SETTINGS_PROVIDERS:
            return {"err": "未知服务商: " + provider}
        existing = _cfgmod.providers().get(provider, {}).get("api_key", "")
        if not api_key and not existing:
            return {"err": "Key 不能为空"}
        if api_key:
            _e=_scalar_err(api_key)
            if _e: return {"err": _e}
            _cfg_set_provider_key(provider, api_key)   # 留空则保留原密钥，不覆盖
        models = data.get("models") or []
        if base_url:
            _cfg_set_provider_base(provider, base_url)
        # set_models 显式标记"这次带上了模型列表"，与"只存密钥"区分开；
        # 空列表是有效输入（用户把模型全删了），不能当成"没改"。
        if data.get("set_models") or models:
            registry.declare(provider, models)
        return {"ok": True}
    if action == "save_key":
        provider = data.get("provider", "")
        api_key = (data.get("api_key") or "").strip()
        if not api_key: return {"err": "Key 不能为空"}
        _e=_scalar_err(api_key)
        if _e: return {"err": _e}
        if provider == "tavily":
            _cfg_set_tavily_key(api_key)
        elif provider in _SETTINGS_PROVIDERS:
            _cfg_set_provider_key(provider, api_key)
        else:
            return {"err": "未知服务商: " + provider}
        return {"ok": True}
    elif action == "test_key":
        provider = data.get("provider", "")
        api_key = (data.get("api_key") or "").strip()
        base = _SETTINGS_BASES.get(provider, "")
        if provider == "tavily":
            if not api_key:
                tv = _cfg.block("tavily")
                api_key = (tv.get("api_key") or "").strip() if isinstance(tv, dict) else ""
            if not api_key: return {"err": "请先输入 Key"}
            return _test_tavily(api_key)
        if not base: return {"err": "未知服务商"}
        if not api_key:
            api_key = _cfgmod.providers().get(provider, {}).get("api_key", "")
        if not api_key: return {"err": "请先输入 Key"}
        model = (data.get("model") or "").strip() or _provider_test_model(provider)
        return _test_llm(base, api_key, model)
    elif action == "list_models":
        provider = data.get("provider", "")
        base = (data.get("base_url") or "").strip() or _SETTINGS_BASES.get(provider, "")
        if not base: return {"ok": False, "err": "未知服务商"}
        api_key = (data.get("api_key") or "").strip()
        if not api_key:
            api_key = _cfgmod.providers().get(provider, {}).get("api_key", "")
        return _provider_models(base, api_key)
    elif action == "test_baidu":
        ak = (data.get("api_key") or "").strip()
        sk = (data.get("secret_key") or "").strip()
        if not ak or not sk:
            tts = _cfg.block("tts")
            if isinstance(tts, dict):
                ak = ak or (tts.get("baidu_api_key") or "").strip()
                sk = sk or (tts.get("baidu_secret_key") or "").strip()
        if not ak or not sk: return {"err": "请输入 API Key 与 Secret Key"}
        return _test_baidu_tts(ak, sk)
    elif action == "save_tts":
        engine = data.get("engine", "edge")
        if engine not in ("edge","moss","baidu"): return {"err": "未知 TTS 引擎"}
        _cfg_set_tts(engine, data.get("baidu_api_key",""), data.get("baidu_secret_key",""))
        return {"ok": True}
    if action == "save_tts_key":
        provider = data.get("provider", "")
        api_key = (data.get("api_key") or "").strip()
        kk = {"moss": "MOSS_API_KEY", "minimax": "MINIMAX_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY",
              "azure": "AZURE_SPEECH_KEY", "doubao": "DOUBAO_ACCESS_TOKEN"}.get(provider)
        if not kk: return {"err": "未知服务商: " + provider}
        if api_key:
            _e=_scalar_err(api_key)
            if _e: return {"err": _e}
        cfg = _tts_cfg()
        if api_key: cfg[kk] = api_key   # 留空则保留原 Key
        for ek, ev in (data.get("extra") or {}).items():
            ev = str(ev).strip()
            if ev: cfg[ek] = ev
        savej(TTS_CFG, cfg)
        return {"ok": True}
    return {"err": "未知操作"}

def _scalar_err(value, what="API Key"):
    """写盘前的统一校验：ASCII 可打印 + 不含破坏 TOML 结构的字符。

    isascii/isprintable 都放行引号和反斜杠（它们确实可打印），而这两个字符会
    提前闭合 TOML 字符串并拼出新语句，把整份配置写坏。
    """
    v = str(value or "")
    if not v.isascii() or not v.isprintable():
        return what + " 包含非法字符"
    try:
        _cfgmod.safe_scalar(v, what)
    except ValueError as exc:
        return str(exc)
    return ""


def _cfg_set_provider_key(provider, api_key):
    """写入 config.toml 的 [providers.<name>].api_key。"""
    from film_narrator.core.config import CONFIG_PATH
    import tomllib, pathlib
    path = CONFIG_PATH
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        _cfgmod.save_text("")
    raw = path.read_text(encoding="utf-8")
    # 简单文本替换（保持注释和格式）
    section = f"[providers.{provider}]"
    lines = raw.splitlines()
    in_section = False
    replaced = False
    for i, ln in enumerate(lines):
        if ln.strip() == section:
            in_section = True
            continue
        if in_section:
            if ln.strip().startswith("["):
                # 段落结束但没找到 api_key，在段头后插入
                lines.insert(i, f'api_key = "{api_key}"')
                replaced = True
                break
            if ln.strip().startswith("api_key"):
                lines[i] = f'api_key = "{api_key}"'
                replaced = True
                break
    if not replaced and in_section:
        # 段是文件最后一段
        lines.append(f'api_key = "{api_key}"')
    elif not replaced:
        # 段不存在，追加
        lines.append(f"\n{section}")
        lines.append(f'api_key = "{api_key}"')
        lines.append(f'base_url = "{_SETTINGS_BASES.get(provider, "")}"')
    _cfgmod.save_text("\n".join(lines) + "\n")
    # 清除缓存使下次读取生效
    _cfg_cache_clear()

def _cfg_set_tavily_key(api_key):
    from film_narrator.core.config import CONFIG_PATH
    path = CONFIG_PATH
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    in_section = False
    replaced = False
    for i, ln in enumerate(lines):
        if ln.strip() == "[tavily]":
            in_section = True
            continue
        if in_section:
            if ln.strip().startswith("["):
                lines.insert(i, f'api_key = "{api_key}"')
                replaced = True
                break
            if ln.strip().startswith("api_key"):
                lines[i] = f'api_key = "{api_key}"'
                replaced = True
                break
    if not replaced and in_section:
        lines.append(f'api_key = "{api_key}"')
    elif not replaced:
        lines.append("\n[tavily]")
        lines.append(f'api_key = "{api_key}"')
    _cfgmod.save_text("\n".join(lines) + "\n")
    _cfg_cache_clear()

def _cfg_set_tts(engine, baidu_key="", baidu_secret=""):
    from film_narrator.core.config import CONFIG_PATH
    path = CONFIG_PATH
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    in_section = False
    for i, ln in enumerate(lines):
        if ln.strip() == "[tts]":
            in_section = True
            continue
        if in_section:
            if ln.strip().startswith("["):
                break
            if ln.strip().startswith("engine"):
                lines[i] = f'engine = "{engine}"'
            elif engine == "baidu" and ln.strip().startswith("baidu_api_key") and baidu_key:
                lines[i] = f'baidu_api_key = "{baidu_key}"'
            elif engine == "baidu" and ln.strip().startswith("baidu_secret_key") and baidu_secret:
                lines[i] = f'baidu_secret_key = "{baidu_secret}"'
    _cfgmod.save_text("\n".join(lines) + "\n")
    _cfg_cache_clear()

def _cfg_set_provider_base(provider, base_url):
    """写入 config.toml 的 [providers.<name>].base_url。"""
    from film_narrator.core.config import CONFIG_PATH
    path = CONFIG_PATH
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    section = f"[providers.{provider}]"
    in_section = False
    replaced = False
    for i, ln in enumerate(lines):
        if ln.strip() == section:
            in_section = True
            continue
        if in_section:
            if ln.strip().startswith("["):
                break
            if ln.strip().startswith("base_url"):
                lines[i] = f'base_url = "{base_url}"'
                replaced = True
                break
    if not replaced and in_section:
        lines.insert(i, f'base_url = "{base_url}"')
    _cfgmod.save_text("\n".join(lines) + "\n")
    _cfg_cache_clear()


def _cfg_cache_clear():
    """清除 config 模块的 mtime 缓存，使下次读取拿到最新内容。"""
    from film_narrator.core import config as _c
    _c._cache.update(sig=None, data={}, error="")

# ── 上游错误归一化 ────────────────────────────────────────────────
# 分层：机器可读 code/type > HTTP status > 文案模式 > unknown。
# 界面拿 kind 决定动作，拿 err 做人话提示，拿 detail 做可复制的排查依据。
_ERR_LABEL = {
    "auth": "Key 无效或无访问权限，请检查 API Key",
    "not_activated": "该模型未在厂商控制台开通，开通后才能调用",
    "quota": "额度不足或已欠费",
    "rate_limited": "触发限流，稍后重试",
    "context": "上下文超出模型上限",
    "blocked": "内容被安全审核拦截",
    "model": "模型不存在或当前不可用",
    "param": "请求参数不合法",
    "network": "无法连接到该端点，请检查 Base URL 或网络",
    "endpoint": "端点返回异常",
    "unknown": "未识别的厂商错误",
}
# 各厂商文档里的稳定 code/type（小写）→ 内部分类；空串表示太泛，交给文案规则
_CODE_KIND = {
    "invalid_api_key": "auth", "invalid_apikey": "auth", "invalid_key": "auth",
    "missing_api_key": "auth", "no_api_key": "auth", "invalid_authentication": "auth",
    "authentication_error": "auth", "unauthorized": "auth", "access_denied": "auth",
    "context_length_exceeded": "context", "request_too_large": "context",
    "insufficient_quota": "quota", "insufficient_balance": "quota",
    "insufficientbalance": "quota", "arrearage": "quota", "quota_exceeded": "quota",
    "billing_not_active": "quota",
    "rate_limit_exceeded": "rate_limited", "requests_throttled_user": "rate_limited",
    "throttling": "rate_limited", "throttlingexception": "rate_limited",
    "limit_requests": "rate_limited", "requests_to_this_model_is_limited": "rate_limited",
    "content_filter": "blocked", "responsibleaipolicyviolation": "blocked",
    "safety": "blocked", "data_inspection_failed": "blocked",
    "model_not_found": "model", "model_not_available": "model",
    "model_not_supported": "model", "invalidmodelerror": "model",
    "product_not_activated": "not_activated", "productnotactivated": "not_activated",
    "accessdenied.unpurchased": "not_activated", "unpurchased": "not_activated",
    "model_access_denied": "not_activated", "accessdenied.model": "not_activated",
}
# 有序：具体在前，泛化在后
_ERR_PATTERNS = (
    ("not_activated", ("not activated", "not been activated", "activate the product",
                       "activate products", "unpurchased", "not purchased", "no purchase",
                       "access to model denied", "eligible for using", "not eligible",
                       "开通", "未订阅", "未购买", "无权限使用", "未购买该模型")),
    ("blocked", ("content management policy", "content filter", "content_filter",
                 "filtered due to", "moderation", "safety", "审核", "拦截")),
    ("context", ("context length", "maximum context", "too many tokens", "reduce the length",
                 "input length", "range of input", "上下文", "超出长度")),
    ("rate_limited", ("rate limit", "ratelimit", "too many requests", "throttl",
                      "is limited", "限流", "请求过于频繁", "qps")),
    ("quota", ("insufficient", "balance", "quota", "billing", "arrearage",
               "exceeded your current", "额度", "欠费", "余额")),
    ("auth", ("api key", "apikey", "api-key", "invalid authentication", "unauthorized",
              "forbidden", "permission denied", "invalid token", "鉴权", "密钥")),
    ("model", ("does not exist", "not found", "no such model", "unknown model",
               "not a supported model", "模型不存在", "不支持的模型")),
    ("param", ("must be", "should be", "range of", "invalid value", "invalid parameter",
               "is not supported", "参数")),
)


def _parse_upstream_error(raw):
    """从厂商响应体提取 {code, type, message, request_id}，各家字段位置不同逐个兜底。"""
    out = {"code": "", "type": "", "message": "", "request_id": ""}
    raw = (raw or "").strip()
    if not raw:
        return out
    try:
        obj = json.loads(raw)
    except Exception:
        out["message"] = raw[:300]
        return out
    if not isinstance(obj, dict):
        out["message"] = raw[:300]
        return out
    src = obj.get("error") if isinstance(obj.get("error"), dict) else obj

    def _pick(d, *keys):
        for k in keys:
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ""

    out["code"] = _pick(src, "code", "error_code", "errorCode") or _pick(obj, "code")
    out["type"] = _pick(src, "type", "err_type")
    out["message"] = _pick(src, "message", "msg", "detail") or raw[:300]
    out["request_id"] = _pick(obj, "request_id", "requestId", "id") or _pick(src, "request_id", "requestId")
    return out


def _classify_error(msg, code="", type_="", status=0):
    """归一化成内部 kind。

    顺序：机器可读 code/type > 401（明确未认证）> 文案语义 > 403/404/429 兜底 > unknown。
    403 刻意不直接当 Key 失效：它更常表示"已认证但无权限/未购买该模型"，
    误判成 auth 会让界面提示用户去改一把本来有效的 Key。"""
    for v in (code, type_):
        k = _CODE_KIND.get(str(v or "").strip().lower())
        if k:
            return k
    if status == 401:
        return "auth"
    t = str(msg or "").lower()
    if t:
        for kind, pats in _ERR_PATTERNS:
            if any(pt in t for pt in pats):
                return kind
    if status == 403:
        return "auth"
    if status == 404:
        return "model"
    if status == 429:
        return "rate_limited"
    return "unknown"


def _upstream_error(base, status, raw):
    """把一次失败响应整理成 {kind, err, detail}。err 是人话，detail 留全证据。"""
    info = _parse_upstream_error(raw)
    kind = _classify_error(info["message"], info["code"], info["type"], status)
    head = _ERR_LABEL.get(kind, _ERR_LABEL["unknown"])
    bits = []
    if status:
        bits.append("HTTP %d" % status)
    if info["code"]:
        bits.append("code=%s" % info["code"])
    if info["type"]:
        bits.append("type=%s" % info["type"])
    if info["request_id"]:
        bits.append("request_id=%s" % info["request_id"])
    detail = {
        "status": status, "code": info["code"], "type": info["type"],
        "message": info["message"][:400], "request_id": info["request_id"],
        "meta": " · ".join(bits),
    }
    err = head + ("：" + info["message"][:120] if info["message"] and kind == "unknown" else "")
    return {"ok": False, "kind": kind, "err": err, "detail": detail}


def _test_llm(base, api_key, model="gpt-4o-mini"):
    """向 OpenAI 兼容端点发一个 max_tokens=1 的最小对话探针。
    返回 {ok, auth, kind, err}：kind 为稳定分类，供界面映射成固定文案。
      auth=Key 无效 / model=模型不存在 / quota=额度或限流 /
      endpoint=端点或参数异常 / network=连不上。"""
    import urllib.request, urllib.error
    url = base.rstrip("/") + "/chat/completions"
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            if r.status == 200:
                return {"ok": True, "kind": "ok"}
            return _finish(_upstream_error(base, r.status, _read_body(r)), model)
    except urllib.error.HTTPError as e:
        return _finish(_upstream_error(base, e.code, _read_body(e)), model)
    except Exception as e:
        return {"ok": False, "auth": False, "kind": "network", "err": _ERR_LABEL["network"],
                "detail": {"status": 0, "code": "", "type": "", "message": str(e)[:300],
                           "request_id": "", "meta": ""}}

def _read_body(e):
    """安全读取失败响应体，读不到就返回空串。"""
    try:
        return e.read().decode("utf-8", "replace")
    except Exception:
        return ""

def _finish(out, model):
    """补齐 ok/auth，并把出问题的模型名带进最相关的两类提示里。"""
    out = dict(out)
    out["ok"] = False
    out["auth"] = out.get("kind") == "auth"
    if out.get("kind") in ("model", "not_activated") and model:
        out["err"] = out["err"] + "：" + model
    return out

def _test_tavily(api_key):
    """向 Tavily 发一个搜索请求验证 key。"""
    import urllib.request, urllib.error
    url = "https://api.tavily.com/search"
    body = json.dumps({"api_key": api_key, "query": "test", "max_results": 1}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            if r.status == 200: return {"ok": True}
            return {"ok": False, "auth": False, "err": f"HTTP {r.status}"}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "auth": True, "err": f"Key 无效（{e.code}）"}
        return {"ok": False, "auth": False, "err": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "auth": False, "err": f"网络错误：{str(e)[:100]}"}

def _test_baidu_tts(api_key, secret_key):
    """向百度智能云 OAuth 端点换取 access_token 以验证 API Key / Secret Key。"""
    import urllib.request, urllib.error, urllib.parse
    q = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": api_key, "client_secret": secret_key,
    })
    url = "https://aip.baidubce.com/oauth/2.0/token?" + q
    req = urllib.request.Request(url, data=b"", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            body = json.loads(r.read().decode("utf-8", "replace") or "{}")
        if body.get("access_token"):
            return {"ok": True}
        return {"ok": False, "auth": True, "err": body.get("error_description") or "Key 无效"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "auth": True, "err": f"Key 无效（HTTP {e.code}）"}
    except Exception as e:
        return {"ok": False, "auth": False, "err": f"网络错误：{str(e)[:100]}"}

_ROUTE={"/":"index.html","/index.html":"index.html","/upload":"upload.html",
        "/step2":"step2.html","/step3":"step3.html","/settings":"settings.html"}
_ROUTE_TAB={"index.html":"① 内容理解","upload.html":"材料上传",
            "step2.html":"② 解说稿","step3.html":"③ 视频合成","settings.html":"⚙️ 设置"}
_SHELL_VIEWS=[("/","① 内容理解"),("/upload","材料上传"),("/step2","② 解说稿"),("/step3","③ 视频合成"),("/settings","⚙️ 设置")]

def _shell(active):
    """读 shell.html 并注入路由表/项目/片名。任何异常都返回 None → 调用方退回整页跳转，绝不打不开。"""
    try:
        a="/" if active in ("/","/index.html") else active
        tab=dict(_SHELL_VIEWS).get(a)
        if not tab: return None
        s=(BASE/"shell.html").read_text(encoding="utf-8")
        pid=_cur_id() or ""
        film=str((PR.get("name") if isinstance(PR,dict) else "") or "").strip()
        cfg=json.dumps({"pid":pid,"film":film,
                        "views":[{"path":p,"tab":t} for p,t in _SHELL_VIEWS],
                        "map":dict(_SHELL_VIEWS)},ensure_ascii=False).replace("<","\\u003c")
        s=s.replace("<title>工作台 · 电影解说</title>","<title>"+tab+" · "+(film or "电影解说")+"</title>",1)
        s=s.replace("<!--CFG-->","<script>window.__SHELL="+cfg+";</script>",1)
        return s.encode("utf-8")
    except Exception:
        return None

def _proj_names():
    """当前项目可用于文件名匹配的名字集合；无项目(老模式)返回 None=不过滤。"""
    cid=_cur_id()
    if not cid: return None
    try: d=json.loads((PROJECTS/cid/"profile.json").read_text(encoding="utf-8"))
    except Exception: d={}
    ns=[str(d.get(k) or "").strip() for k in ("film","name")]
    ns=[x for x in ns if x]
    return ns or [cid]
def _in_proj(sx):
    ns=_proj_names()
    return True if ns is None else any(n in sx for n in ns)
def newest_final():
    """只认当前项目的定稿（文件名含项目名），杜绝一键生成拿别家稿子当输入。"""
    fs=[]
    for d in out_dirs("定稿"):
        fs+= [q for q in sorted(d.glob("studio_定稿_*.txt")) if "_干净版" not in q.name and _in_proj(q.name)]
    def _mt(x):
        try: return Path(x).stat().st_mtime
        except Exception: return 0
    fs=sorted({str(q) for q in fs}, key=_mt)          # 新位置＋旧位置合并，按时间取最新
    return Path(fs[-1]) if fs else None
PROMPT_FP=ROOT/"src/film_narrator/narration/prompts/第三人称顺叙.md"
def _active_profile_fp():
    return _pf.active_profile_path()
CFG_FP=_active_profile_fp()
PROJECTS=ROOT/"projects"
def _gen_cid(name, existing_ids):
    """用项目名生成目录 ID（安全字符 + 去重），替代旧的 p%03d。"""
    import unicodedata
    nm = unicodedata.normalize("NFC", name.strip())
    safe = "".join(c if (c.isalnum() or c in "_- ") else "" for c in nm).strip()
    safe = safe.replace(" ", "_")[:40] or "untitled"
    if safe in existing_ids:
        i = 2
        while f"{safe}_{i}" in existing_ids:
            i += 1
        safe = f"{safe}_{i}"
    return safe


def _projects_load():
    try: return json.loads((PROJECTS/"index.json").read_text(encoding="utf-8"))
    except Exception: return []
def _cur_id():
    return _pf.active_id()
def _proj_disp(cid):
    """项目 id → 展示名（片名优先，回落项目名/id）。"""
    try: d=json.loads((PROJECTS/cid/"profile.json").read_text(encoding="utf-8"))
    except Exception: d={}
    return str(d.get("film") or d.get("name") or cid or "")
def _proj_of_path(vp):
    """projects/<id>/... 路径 → 项目 id；取不到返回空。"""
    parts=Path(vp or "").parts
    if "projects" in parts:
        i=parts.index("projects")
        if i+1<len(parts): return parts[i+1]
    return ""
def _other_busy(cur,skip=()):
    """其他项目仍在进行的本机重任务（字幕/名单识别、分镜抽帧），供跨项目资源挤占提示。"""
    out=[]
    for (slot,bp),st in list(_OCR_ST.items()):
        if st.get("running") and bp and bp!=cur:
            out.append("《%s》的%s"%(_proj_disp(bp),"字幕识别" if slot=="sub" else "名单识别"))
    if "fj" not in skip:
        _ov=FENJING.get("video") or ""
        _op=_proj_of_path(_ov)
        if FENJING.get("running") and _ov and _op and _op!=cur:
            out.append("《%s》的分镜抽帧"%_proj_disp(_op))
    return out
def _editor_switch():
    if PINNED:
        return True
    with editor.lock:
        return not editor.job["busy"] and editor.reload_project()

def _profile_default(name,film="",year="",director="",note=""):
    return {"name":name,"film":film,"year":year,"director":director,"note":note,"ver":"v23","src_video":"","script_marked":"","fused":"","draft":"",
            "out_dir":"","film_end":0,"voice":"zh-CN-YunxiNeural","rate":"+18%",
            "gap":0.08,"_note_fused":"","script_json":""}
def _resolve_ctx():
    """重解析当前项目上下文：profile 路径+内容(PR) 与 ①②/材料 的状态文件都随项目切换。"""
    global CFG_FP,PR,EDITS,RSTATE,MAT
    CFG_FP=_active_profile_fp()
    try: PR=json.loads(CFG_FP.read_text(encoding="utf-8"))
    except Exception: PR=_profile_default("")
    cid=_cur_id()
    if cid and (PROJECTS/cid).is_dir():
        sd=PROJECTS/cid/"state"; sd.mkdir(parents=True,exist_ok=True)
        EDITS=sd/"edits.json"; RSTATE=sd/"review_state.json"; MAT=sd/"material.json"
    else:
        EDITS=BASE/"state/edits.json"; RSTATE=BASE/"state/review_state.json"; MAT=BASE/"state/material.json"
    _apply_material()

def _pstate(name):
    """当前项目的 state 文件路径；无项目时退回全局 创作台/state（老模式）。"""
    cid=_cur_id()
    if cid and (PROJECTS/cid).is_dir():
        sd=PROJECTS/cid/"state"; sd.mkdir(parents=True,exist_ok=True)
        return sd/name
    return BASE/"state"/name

def _draft_in_proj(fp):
    """稿子属当前项目？= 在当前 projects/<id>/ 下，或出现在本项目 list_drafts（兼容旧全局稿）。"""
    cid=_cur_id()
    if not cid: return True
    try:
        if str(Path(str(fp)).resolve()).startswith(str((PROJECTS/cid).resolve())+os.sep): return True
    except Exception: pass
    try: return any(d["path"]==str(fp) for d in list_drafts())
    except Exception: return False

def _sync_profile_video(vp):
    """把材料里选定的视频同步进 profile.json 与 index.json，消除「上传了但档案里还是空」的串项目隐患。"""
    cid=_cur_id()
    if not cid or not vp: return
    try:
        pf=PROJECTS/cid/"profile.json"
        if pf.is_file():
            d=json.loads(pf.read_text(encoding="utf-8"))
            if d.get("src_video")!=(vp or ""):
                d["src_video"]=vp; pf.write_text(json.dumps(d,ensure_ascii=False,indent=1),encoding="utf-8")
    except Exception: pass
    try:
        lst=json.loads((PROJECTS/"index.json").read_text(encoding="utf-8")); ch=False
        for it in lst:
            if it.get("id")==cid and (it.get("src_video") or "")!=vp:
                it["src_video"]=vp; ch=True
        if ch: savej(PROJECTS/"index.json",lst)
    except Exception: pass

def _job_view(st,*drop):
    """任务状态出参：若该任务属于别的项目，对当前页呈现为“未开始”，避免张冠李戴。"""
    d=dict(st)
    for k in drop: d.pop(k,None)
    if d.get("proj") and d["proj"]!=_cur_id():
        # 内存态属于别的项目：连窗数/outdir/tag 一起归零，避免「上一个项目的进度」张冠李戴
        d.update(running=False,done=0,err="",pct=0,state="未开始",out="",log=[],
                 windows_total=0,windows_done=0,outdir="",tag="",started=0,elapsed=0,stopped=False)
    return d

CTX_LOCK=threading.RLock()   # 钉住项目+重解析全局上下文必须原子，防多线程标签页互相劫持
_resolve_ctx()

def _proj_status(cid):
    try: d=json.loads((PROJECTS/cid/"profile.json").read_text(encoding="utf-8"))
    except Exception: d={}
    ex=lambda v: bool(v) and Path(str(v)).is_file()
    steps=[ex(d.get("src_video")),ex(d.get("script_marked")),ex(d.get("draft")),False]
    od=d.get("out_dir") or str(PROJECTS/cid/"产物/成片")
    try: steps[3]=any(Path(od).glob("*.mp4"))
    except Exception: pass
    idx=next((i for i,v in enumerate(steps) if not v),4)
    stage=["待上传","待剧本","待解说稿","待合成","已完成"][idx]
    return d,steps,stage
def ne(s): return _pf.norm(s)   # 归一化口径统一在 profile.norm（繁简/全半角/标点，且不再删空中文）
def check_draft(fp):
    txt=Path(fp).read_text(encoding="utf-8"); lines=txt.splitlines()
    SQ=r'^【(?:场景?|场)?\s*\d+\s*[｜|】]'
    nscene=sum(1 for l in lines if re.match(SQ,l.strip()))
    quotes=[];narr=0;ts_n=0;ts_ok=0
    for i,l in enumerate(lines):
        st=l.strip()
        if not st or re.match(SQ,st): continue
        if st.startswith("【原片】"):
            ts_n+=1
            if re.search(r't=\s*[\d.]+\s*-\s*[\d.]+',st): ts_ok+=1
            qs=re.findall(r'[""\u201c]([^""\u201d"]+)[""\u201d"]',st)
            quotes+=qs or [_pf.quote(st)]; continue   # 无引号时先剥 前缀/说话人/译文括注，否则键里混入杂字
        narr+=1
    d=merged(); SL=[ne(it.get("orig") or it.get("en") or "") for sc in d["scenes"] for it in sc["items"] if it["kind"]=="line" and not it.get("del") and (it.get("orig") or it.get("en"))]
    SL=[x for x in SL if x]
    miss=[]
    for q in quotes:
        nq=ne(q)
        if not any(nq==x or (len(nq)>=10 and len(x)>=10 and (nq in x or x in nq)) for x in SL): miss.append(q[:50])
    return {"ok":True,"scenes":nscene,"narr":narr,"quotes":len(quotes),"miss":miss,"bad":[],"badn":0,"ts_n":ts_n,"ts_ok":ts_ok}
def list_drafts():
    """稿件列表：先本项目 产物/解说稿，再补旧 output/06_解说稿（老项目未迁移时仍看得见）。"""
    out=[]; seen=set()
    for base in out_dirs("解说稿"):
        if not base.exists(): continue
        for q in base.rglob("*"):
            if not (q.is_file() and q.suffix in(".txt",".md")): continue
            if "reasoning" in q.name or q.name.lower().startswith("readme"): continue
            if not _in_proj(str(q.relative_to(base))) and str(base)==str(OUT_LEGACY["解说稿"]): continue
            if str(q) in seen: continue
            seen.add(str(q)); st=q.stat()
            out.append({"path":str(q),"name":str(q.relative_to(ROOT)),"mtime":st.st_mtime,"size":st.st_size})
    out.sort(key=lambda x:-x["mtime"]); return out
from film_narrator.synthesis.editor import routes as editor


# ── 访问鉴权（261218）：远程/容器部署要求访问口令，本地单人使用不受影响 ─────────
# 启用条件：FILM_NARRATOR_TOKEN 显式设置，或 FILM_NARRATOR_CONTAINER=1（自动生成口令并打印）。
# 通过方式（三选一）：浏览器 ?token= 口令（GET 成功后种 Cookie 并 302 去参，此后自动携带）；
# Cookie studio_auth=<口令>；API 调用 Authorization: Bearer <口令>。
# /healthz 豁免（探针用，无敏感信息）。本地 127.0.0.1 直连模式默认不启用，行为不变。
# Cookie 同 Site=Lax：跨站 POST 不携带，兼防 CSRF。
AUTH_ENABLED=False
AUTH_TOKEN=""
AUTH_COOKIE="studio_auth"
_AUTH_EXEMPT={"/healthz"}

def _auth_init():
    """启动时决定是否启用鉴权并取定口令；返回最终口令（未启用返回 ""）。"""
    global AUTH_ENABLED, AUTH_TOKEN
    tok=(os.getenv("FILM_NARRATOR_TOKEN") or "").strip()
    if not tok and os.getenv("FILM_NARRATOR_CONTAINER")=="1":
        tok=secrets.token_urlsafe(18)
    AUTH_TOKEN=tok
    AUTH_ENABLED=bool(tok)
    return tok

def _auth_401(h):
    body=("<!doctype html><meta charset=utf-8><title>需要访问口令</title>"
          "<p style=\"font-family:sans-serif\">创作台已启用访问鉴权。请用启动时打印的"
          " <code>http://…/?token=…</code> 地址打开一次，浏览器会记住口令；"
          "API 调用请携带 <code>Authorization: Bearer &lt;口令&gt;</code>。</p>").encode()
    h.send_response(401)
    h.send_header("Content-Type","text/html; charset=utf-8")
    h.send_header("Content-Length",str(len(body)))
    h.send_header("Cache-Control","no-store")
    h.end_headers()
    if h.command!="HEAD": h.wfile.write(body)      # HEAD 不携带响应体（协议要求）

def _auth_tok_ok(tok):
    return AUTH_ENABLED and bool(tok) and secrets.compare_digest(tok.encode("utf-8"), AUTH_TOKEN.encode("utf-8"))

def _auth_gate(h):
    """True=放行；False=已应答（401，或首次 ?token= 种 Cookie 后的 302）。"""
    if not AUTH_ENABLED: return True
    path,_,qs=h.path.partition("?")
    if path in _AUTH_EXEMPT: return True
    tok=(urllib.parse.parse_qs(qs).get("token",[None])[0] or "").strip()
    if tok:                                   # URL 显式带口令：GET 种 Cookie 后 302 去参；POST 验证后直接放行
        if not _auth_tok_ok(tok):
            _auth_401(h); return False
        if h.command=="GET":
            h.send_response(302)
            h.send_header("Location",path)
            h.send_header("Set-Cookie","%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"%(AUTH_COOKIE,AUTH_TOKEN))
            h.send_header("Content-Length","0")
            h.send_header("Cache-Control","no-store")
            h.end_headers()
            return False
        return True
    auth=h.headers.get("Authorization") or ""
    if auth.startswith("Bearer ") and _auth_tok_ok(auth[7:].strip()): return True
    m=re.search(r"(?:^|;\s*)"+AUTH_COOKIE+r"=([A-Za-z0-9_\-%-]+)",h.headers.get("Cookie") or "")   # 口令字符集含 '-'（token_urlsafe）
    if m and _auth_tok_ok(m.group(1)): return True
    _auth_401(h); return False

class H(editor.EditorRoutes, BaseHTTPRequestHandler):
    def _editor_route(self):
        if self.path.startswith("/editor/"):
            self.path=self.path[len("/editor"):]
            return True
        return False

    def do_HEAD(self):
        if not _auth_gate(self): return
        if self._editor_route():
            return self.editor_head()
        self.send_error(404)

    def log_message(self,*a): pass
    def _body(self,bs):
        """写响应体。浏览器随时可能断开（刷新、取消、keep-alive 被回收），
           这时 sendall 抛的是连接类异常——继续往上抛只会让线程崩掉、
           连已经生成的响应一起丢，客户端最终只看到"无响应"。"""
        try:
            self.wfile.write(bs)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
    def _html(self,bs):
        self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Cache-Control","no-store"); self.send_header("Content-Length",str(len(bs)))
        self.end_headers(); self._body(bs)
    def _j(self,o,code=200):
        b=json.dumps(o,ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type","application/json"); self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(b))); self.end_headers(); self._body(b)
    def _file(self,fp,ctype,extra=None):
        try: size=os.path.getsize(fp)
        except Exception: return self._j({"err":"404"},404)
        rng=self.headers.get("Range"); start=0; end=size-1; part=False
        if rng:
            m=re.match(r'bytes=(\d*)-(\d*)',rng)
            if m:
                part=True; start=int(m.group(1) or 0)
                end=int(m.group(2)) if m.group(2) else min(size-1,start+8*1048576-1)
        length=end-start+1
        self.send_response(206 if part else 200)
        self.send_header("Content-Type",ctype); self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Length",str(length))
        if part: self.send_header("Content-Range","bytes %d-%d/%d"%(start,end,size))
        for k,v in (extra or []): self.send_header(k,v)
        self.end_headers()
        try:
            with open(fp,'rb') as f:
                f.seek(start); rem=length
                while rem>0:
                    chunk=f.read(min(262144,rem)); 
                    if not chunk: break
                    self.wfile.write(chunk); rem-=len(chunk)
        except (BrokenPipeError,ConnectionResetError,OSError):
            self.close_connection=True

    def _poster(self):
        out=_pstate("poster.jpg")
        if not out.exists():
            import subprocess
            src=loadj(_pstate("poster_src.json"),{})
            if src.get("path")!=PR["src_video"]:
                for old in BASE.glob("state/shot_*.jpg"): old.unlink(missing_ok=True)
                savej(_pstate("poster_src.json"),{"path":PR["src_video"]})
            subprocess.run(["ffmpeg","-y","-v","error","-ss","250","-i",PR["src_video"],"-frames:v","1","-vf","scale=640:-2",str(out)],capture_output=True)
        return str(out)
    _RESOLVED=[None]   # 上次把 CFG_FP/PR 解析到的项目
    def _switch_blocked(self):
        if PINNED or not editor.job["busy"]:
            return False
        candidate=self._arg("project")
        route=self.path.partition("?")[0]
        if (candidate and candidate!=_cur_id()) or route in {
            "/api/project_create","/api/project_open","/api/project_copy","/api/project_delete"
        }:
            self.close_connection=True
            self._j({"ok":False,"busy":True,"err":"视频合成任务进行中，完成后再切换项目"},409)
            return True
        return False

    def _pin(self):
        """A方案：请求级项目上下文。_PID_CV 决定本请求所有路径/配置归属，
        不再依赖会被别的标签页改写的 projects/current；CFG_FP/PR 解析到本请求项目并在持锁期间稳定。"""
        global CFG_FP,PR
        try:
            qs=self.path.split("?",1)[1] if "?" in self.path else ""
            pid=urllib.parse.parse_qs(qs).get("project",[None])[0]
        except Exception:
            pid=None
        if PINNED:
            _pf.set_pid(PINNED)          # 钉死 worker：永远只认本进程项目，杜绝被 ?project/current 劫持
            return
        if not (pid and (PROJECTS/pid/"profile.json").is_file()):
            return
        _pf.set_pid(pid)
        cur=""
        try: cur=(PROJECTS/"current").read_text(encoding="utf-8").strip()
        except Exception: pass
        if pid!=cur:
            (PROJECTS/"current").write_text(pid,encoding="utf-8")
            _resolve_ctx(); self._RESOLVED[0]=pid; _editor_switch()
        elif self._RESOLVED[0]!=pid:
            _resolve_ctx(); self._RESOLVED[0]=pid

    def do_GET(self):
        if not _auth_gate(self): return
        with CTX_LOCK:
            if self._switch_blocked(): return
            self._pin()
            if self._editor_route():
                return self.editor_get()
            return self._handle_GET()
    def _handle_GET(self):
        u=self.path.split("?")[0]
        if u in ("/","/index.html") and not self._arg("project"):   # 裸开根路径一律先落项目库；带 ?project=(外壳帧/进入项目)才进工作台
            self.send_response(302); self.send_header("Location","/projects"); self.end_headers(); return
        if u=="/healthz":       # 探针豁免接口：容器健康检查用，不携带口令
            return self._j({"ok":True})
        if u=="/api/model_settings":
            self._j(dict(registry.public(), ready={"plot":[models.PLOT_MODEL] if _script_key() else []})); return
        if u=="/api/settings":
            self._j(_settings_get()); return
        if u=="/api/clone_models":
            self._j(_clone_models()); return
        if u=="/api/available_models":
            self._j(_available_models()); return
        if u=="/api/plot_model":
            # 剧本用固定的多模态模型：界面必须说出用的是哪个、密钥是否就绪，
            # 不能让用户对着一个隐形的配置点「生成剧本」
            _pp=_plot_profile()
            self._j({"model":_pp.get("model") or "","configured":bool(_pp.get("model") and _pp.get("key"))}); return
        if u=="/api/cast_model":
            # 与 role_start 用同一个解析器，configured 口径也一致（模型且密钥齐备）
            _cp=_text_profile("cast")
            _m=_cp.get("model") or ""
            self._j({"model":_m,"options":registry.options("cast"),
                     "configured":bool(_m and _cp.get("key"))}); return
        if u in _ROUTE:
            # ③ 视频合成：帧内直接给剪辑台（单层 iframe），不再走 step3→#wb 双层嵌套
            if u=="/step3" and (self._arg("embed")=="1" or self._arg("shell")=="0"):
                _ep=_editor_page()
                if _ep: return self._html(_ep)
            # 默认给外壳（页面实例常驻）；embed=1 是外壳里的帧要的裸页面，shell=0 退回旧行为
            if self._arg("embed")=="1" or self._arg("shell")=="0":
                self._html(_page(_ROUTE[u],_ROUTE_TAB[_ROUTE[u]]))
            else:
                self._html(_shell(u) or _page(_ROUTE[u],_ROUTE_TAB[_ROUTE[u]]))
        elif u.endswith(".js") or u.endswith(".css"):
            # 静态资源：从 studio 目录直接读取
            fp = BASE / u.lstrip("/")
            if fp.is_file() and fp.parent == BASE:
                ct = "application/javascript" if u.endswith(".js") else "text/css"
                self.send_response(200)
                self.send_header("Content-Type", ct + "; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(fp.read_bytes())
            else:
                self._j({"err":"404"},404)
        elif u=="/api/script":
            if self._arg("live")=="1" and SCRIPT.get("running"):
                sv=Path(SCRIPT.get("outdir") or "")/"raw_plot"/"combined"/"studio_view.json"
                if sv.is_file(): self._j(_live_merged(sv)); return
            mp=PR.get("script_marked","") or loadj(CFG_FP,{}).get("script_marked","")
            if not (mp and Path(mp).is_file()):        # 没走完/没切指针 → 显示已生成窗的预览，不留白
                pv=_script_preview_view()
                if pv: self._j(pv); return
            self._j(merged())
        elif u=="/fenjing":
            self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Cache-Control","no-store"); self.end_headers()
            self.wfile.write(_page("fenjing.html","分镜墙"))
        elif u=="/api/cast_ocr_status":
            _cs=_ocr_st("cast"); d=_job_view(_cs,"log"); d["log"]=_cs.get("log",[])[-400:]
            if d.get("stopped"): d["state"]="已停止"
            elif d.get("running"): d["state"]="识别中"
            elif d.get("err"): d["state"]="失败"
            elif d.get("done"): d["state"]="已完成"
            else: d["state"]="未开始"
            if _cs.get("running") and _cs.get("started"): d["elapsed"]=round(time.monotonic()-_cs["started"],1)
            self._j(d)
        elif u=="/api/cast_ocr_preview":
            v=_up_view("cast")
            self._j({"running":_cs["running"],"items":v["items"],"log":v["log"],
                     "samples":v["samples"],"out":_cs.get("out") or ""})
        elif u=="/api/cpu_info":
            if LOCAL_OCR:
                _up={"engine":"lightocr","idle":True}
            elif not (any(s.get("running") for s in _OCR_ST.values()) or upstream.setup_running() or any(JOBS.values())):
                _up={"engine":upstream.UP_ENGINE,"idle":True}
            else:
                _up={"ready":upstream.healthy(),"engine":upstream.UP_ENGINE,"mode":upstream.UP_MODE,
                     "port":upstream.PORT,"err":upstream.spawn_error(),"venv":upstream.VENV_PY.exists(),
                     "min_score":upstream.MIN_SCORE,"auto_setup":upstream.AUTO_SETUP,
                     "last_options":_LASTOPT.get(("sub",_cur_id())) or _LASTOPT.get(("cast",_cur_id())),
                     "setup":upstream.setup_status()}
                _h=upstream.health(); _up["health"]=_h
                _up["engines"]=upstream.engines() if _up["ready"] else []
            self._j({"cpu":N_CPU,"auto":AUTO_WORKERS,"max":MAX_WORKERS,"reserve":CPU_RESERVE,
                     "used":cpu_used(),"free":cpu_free(),"load":cpu_load(),"upstream":_up})
        elif u=="/api/ocr_status":
            _ss=_ocr_st("sub"); d={k:v for k,v in _ss.items() if k!="log"}; d["log"]=_ss.get("log",[])[-400:]
            if d.get("stopped"): d["state"]="已停止"
            elif d.get("running"): d["state"]="识别中"
            elif d.get("err"): d["state"]="失败"
            elif d.get("done"): d["state"]="已完成"
            else: d["state"]="未开始"
            if _ss.get("running") and _ss.get("started"): d["elapsed"]=round(time.monotonic()-_ss["started"],1)
            self._j(d)
        elif u=="/api/fenjing_status":
            v=_fenjing_view()
            if v.get("proj") and v["proj"]!=_cur_id(): v={"running":False,"done":False,"pct":0,"keyframes":0,"video":"","outdir":"","err":""}
            od=v.get("outdir") or ""
            if od and Path(od).is_dir():
                _pk,_ac,_st=_fj_pick(Path(od)); v["revised"]=bool(_ac); v["revised_stale"]=bool(_st)
            self._j(v)
        elif u=="/api/fenjing_data":
            # 分镜墙数据源：在用索引（修订版优先）+ 修订状态；图片另走 /api/kf_img
            fv=_fenjing_view(); od=fv.get("outdir") or ""
            if not od or not Path(od).is_dir(): self._j({"err":"本项目还没有分镜产物（先跑分镜抽帧）"}); return
            pick,active,stale=_fj_pick(Path(od))
            if not pick: self._j({"err":"分镜产物不完整（缺关键帧索引 json）"}); return
            try: data=json.loads(pick.read_text(encoding="utf-8"))
            except Exception as e: self._j({"err":"分镜索引读取失败:"+str(e)[:120]}); return
            blk,shv,_bfp=_fj_block_load()
            self._j({"file":pick.name,"edited":bool(active),"stale":bool(stale),
                     "has_edit":(Path(od)/FJ_EDITED).is_file(),"orig":(_fj_orig(Path(od)).name if _fj_orig(Path(od)) else ""),"data":data,
                     "blocklist":{"file":FJ_BLOCK,"items":blk,"meta":shv,
                                  "blocked_json":(str(_run_blocked_json()) if _run_blocked_json() else "")}})
        elif u.startswith("/api/kf_img"):
            fn=os.path.basename(self._arg("file") or "")
            if not fn or not fn.lower().endswith((".jpg",".jpeg",".png")): self._j({"err":"bad file"},400); return
            key=(_cur_id() or "")+"|"+str(PR.get("src_video",""))
            od=_FJ_IMG_DIR.get(key)
            if not od or not Path(od).is_dir():
                fv=_fenjing_view(); od=fv.get("outdir") or ""
                if od and Path(od).is_dir(): _FJ_IMG_DIR[key]=od
                else: od=""
            hit=""
            if od:
                for q in (Path(od)/"keyframes"/fn, Path(od)/"keyframe_overviews"/fn):
                    try:
                        if q.is_file(): hit=str(q); break
                    except Exception: pass
            if not hit: self._j({"err":"404"},404); return
            # 关键帧图内容不变 → 强缓存一周：墙每次重渲染不再向服务端重复取图（此前无缓存头=每次操作重拉几百张）
            try: lm=time.strftime("%a, %d %b %Y %H:%M:%S GMT",time.gmtime(os.path.getmtime(hit)))
            except Exception: lm=""
            ex=[("Cache-Control","public, max-age=604800, immutable")]
            if lm: ex.append(("Last-Modified",lm))
            self._file(hit,"image/jpeg",extra=ex)
        elif u=="/api/role_status":
            d=_job_view(ROLE); d["log"]=ROLE.get("log",[])[-400:]
            if d.get("stopped"): d["state"]="已停止"
            elif d.get("running"): d["state"]="生成中"
            elif d.get("err"): d["state"]="失败"
            elif d.get("done"): d["state"]="已完成"
            else: d["state"]="未开始"
            if d.get("running") and d.get("started"): d["elapsed"]=round(time.monotonic()-d["started"],1)
            self._j(d)
        elif u=="/api/script_status":
            d=_job_view(SCRIPT); d["log"]=SCRIPT.get("log",[])[-400:]; d.pop("procs",None)
            if not d.get("running"):          # 服务重启后内存清空 → 仍按磁盘产物显示「上次跑到哪儿」
                dv=_script_disk_state(PR.get("src_video",""))
                if dv and dv.get("windows_done",0)>(d.get("windows_done") or 0) and not (d.get("done") and d.get("out")):
                    keep=bool(d.get("log")); d["disk_state"]=True
                    for k,v in dv.items():
                        if k=="log" and keep: continue
                        d[k]=v
            if d.get("disk_state") and d.get("done"): d["state"]="已完成"
            elif d.get("disk_state"): d["state"]="待续跑"
            elif d.get("stopped"): d["state"]="已停止"
            elif d.get("running"): d["state"]="生成中"
            elif d.get("err"): d["state"]="失败"
            elif d.get("done"): d["state"]="已完成"
            else: d["state"]="未开始"
            if d.get("running") and d.get("started"): d["elapsed"]=round(time.monotonic()-d["started"],1)
            wt=d.get("windows_total") or 0; wd=d.get("windows_done") or 0
            d["pct"]=100.0 if d.get("done") else (round(wd/wt*100,1) if wt else 0)
            self._j(d)
        elif u=="/api/script_preview":
            fp=SCRIPT.get("out") or loadj(CFG_FP,{}).get("script_marked") or ""
            raw=""
            if fp and Path(fp).is_file(): raw=Path(fp).read_text(encoding="utf-8",errors="replace")[:400000]
            self._j({"text":raw,"name":os.path.basename(fp) if fp else "","running":bool(SCRIPT.get("running"))})
        elif u=="/api/cast_preview":
            cf=PR.get("cast_file") or ""; cs=PR.get("cast_srt") or ""; lines=[]; raw=""
            _cp=_ocr_st("cast")
            if _cp.get("running") and _cp.get("out") and Path(_cp["out"]+".live.jsonl").exists():
                all_ln=Path(_cp["out"]+".live.jsonl").read_text(encoding="utf-8",errors="replace").splitlines()
                for n in range(max(0,len(all_ln)-60),len(all_ln)):
                    try: lines.append({"i":n,"t":json.loads(all_ln[n])["text"]})
                    except Exception: pass
            elif cf and Path(cf).exists():
                raw=Path(cf).read_text(encoding="utf-8",errors="replace")
                keep=[l.strip() for l in raw.splitlines() if l.strip() and "-->" not in l and not re.fullmatch(r"\d+", l.strip())]
                raw="\n".join(keep)
                lines=[{"i":n,"t":t} for n,t in enumerate(keep[:300])]   # 直接显示原始OCR行
            elif cs and Path(cs).exists():
                lines=[{"i":n,"t":" ".join(ls[ti+1:])} for n,(ls,ti) in enumerate(list(_srt_iter(Path(cs).read_text(encoding="utf-8",errors="replace")))[:400])]
            self._j({"lines":lines,"running":_cp.get("running"),"text":raw})
        elif u=="/api/role_preview":
            rp=PR.get("role_table") or ""
            lines=[]; raw=""
            if rp and Path(rp).exists():
                raw=Path(rp).read_text(encoding="utf-8",errors="replace")
                lines=[l for l in raw.splitlines() if l.strip().startswith('|')][:36]
            self._j({"lines":lines,"name":os.path.basename(rp) if rp else "","text":raw})
        elif u=="/api/ocr_preview":
            _os=_ocr_st("sub"); _own=_os.get("proj")==_cur_id()
            out=PR.get("ocr_srt") or ""
            if not out and not (_own and _os.get("running")):
                self._j({"running":False,"items":[],"log":[],"samples":0,"out":"","text":""}); return
            if (_own and _os.get("running")) or not (out and Path(out).exists()):
                v=_up_view("sub") if _own else {"items":[],"log":[],"samples":0}
                self._j({"running":bool(_own and _os.get("running")),"items":v["items"],"log":v["log"],
                         "samples":v["samples"],"out":(_os.get("out") if _own else "") or "","text":""}); return
            items=[]; _lg=[]; _sm=0; raw_txt=""
            try:                                    # 跑完之后日志更要能回看：审计"哪些帧被复用、哪些真去了 OCR"
                _v=_up_view("sub"); _lg=_v["log"]; _sm=_v["samples"]
            except Exception: pass
            if out and Path(out).exists():
                raw_txt=Path(out).read_text(encoding="utf-8",errors="replace")
                def sec(x):
                    try:
                        q=x.strip().replace(",", ".").split(":")
                        if len(q)==3: return int(q[0])*3600+int(q[1])*60+float(q[2])
                        if len(q)==2: return int(q[0])*60+float(q[1])
                        return float(q[0])
                    except Exception: return 0.0
                n=0
                for ls,ti in _srt_iter(Path(out).read_text(encoding="utf-8",errors="replace")):
                    a,_,z=ls[ti].partition("-->")
                    items.append({"i":n,"start":sec(a),"end":sec(z),"text":" ".join(ls[ti+1:])}); n+=1
                    if n>=3000: break
            self._j({"running":False,"items":items,"log":_lg,"samples":_sm,"out":out,"text":raw_txt})
        elif u=="/api/material": self._j(_material_out())
        elif u=="/api/pick_folder":
            # 弹本机原生"选择文件夹"对话框，返回绝对路径（服务器跑在用户 GUI 会话里）。
            # 浏览器拿不到文件夹绝对路径(安全限制)，故由服务端起原生选择器。
            import subprocess as _sp
            path=""
            try:
                if sys.platform == "darwin":
                    r=_sp.run(["osascript","-e",
                        'POSIX path of (choose folder with prompt "选择要导入的项目目录")'],
                        capture_output=True,text=True,timeout=300)
                    path=r.stdout.strip()
                elif tasks.WINDOWS:
                    ps=("Add-Type -AssemblyName System.Windows.Forms;"
                        "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                        '$d.Description="选择要导入的项目目录";'
                        'if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){$d.SelectedPath}')
                    r=_sp.run(["powershell","-NoProfile","-Command",ps],capture_output=True,text=True,timeout=300)
                    path=r.stdout.strip()
                else:
                    r=_sp.run(["zenity","--file-selection","--directory","--title=选择要导入的项目目录"],
                        capture_output=True,text=True,timeout=300)
                    if r.returncode!=0:
                        r=_sp.run(["kdialog","--getexistingdirectory",str(Path.home())],
                            capture_output=True,text=True,timeout=300)
                    path=r.stdout.strip()
            except FileNotFoundError:
                self._j({"ok":False,"fallback":True,"err":"本机未找到原生选择器，改用目录列表浏览"}); return
            except Exception as e:
                self._j({"ok":False,"err":"打开系统选择器失败：%s"%e}); return
            if not path:
                self._j({"ok":False,"cancelled":True}); return   # 用户取消
            self._j({"ok":True,"path":path})
        elif u=="/api/browse":
            # 本机目录浏览（导入项目用）：本地工具，从 home 起，标出含 profile.json 的项目目录。
            raw=(self._arg("path") or "").strip()
            base=Path(raw).expanduser() if raw else Path.home()
            try: base=base.resolve()
            except Exception: pass
            if not base.is_dir(): base=Path.home()
            dirs=[]
            try:
                for q in sorted(base.iterdir(), key=lambda p:p.name.lower()):
                    try:
                        if not q.is_dir() or q.name.startswith('.'): continue
                    except OSError: continue
                    dirs.append({"name":q.name,"path":str(q),"has_profile":(q/"profile.json").is_file()})
            except OSError: pass
            pp=base.parent
            self._j({"path":str(base),"parent":(str(pp) if pp and str(pp)!=str(base) else ""),
                     "home":str(Path.home()),"dirs":dirs})
        elif u=="/projects":
            self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Cache-Control","no-store"); self.end_headers()
            self.wfile.write(_page("projects.html","项目"))
        elif u=="/api/projects":
            lst=_projects_load(); cur=_cur_id(); out=[]
            for it in lst:
                d,steps,stage=_proj_status(it["id"])
                _mv=""
                try: _mv=(json.loads((PROJECTS/it["id"]/"state"/"material.json").read_text(encoding="utf-8")).get("video") or "").strip()
                except Exception: pass
                _ip=_import_get(it["id"])
                out.append({"id":it["id"],"name":it.get("name") or d.get("name",""),"created":it.get("created",0),
                            "film":it.get("film") or d.get("film",""),"year":it.get("year") or d.get("year",""),
                            "note":d.get("note",""),"src_video":(_mv or d.get("src_video","")),"steps":steps,"stage":stage,
                            **({"importing":True,"import_pct":_ip.get("pct",0),"import_err":_ip.get("err","")} if _ip else {})})
            self._j({"projects":out,"current":cur})
        elif u=="/api/flow": self._j(flow())
        elif u=="/api/gen_status": self._j(GEN)
        elif u=="/api/tts_status":
            try: self._j(dict(editor.job))
            except Exception: self._j({"busy":False,"done":0,"total":0,"down":True})
        elif u=="/api/gen_model":
            # 模型只来自 config 的 [[models]] 清单，代码里不保留任何模型名；
            # 显示与生成走同一个解析器，界面上是哪个、跑起来就是哪个
            _tp = _text_profile("narration")
            rows = [r for r in registry.options() if r["ready"]]
            self._j({"model": _tp.get("id") or _tp.get("model") or "",
                     "options": rows,
                     "configured": bool(_tp.get("model") and _tp.get("key")),
                     "thinking": bool(_base_provider(_tp.get("base", "")))})
        elif u=="/api/gen_style": self._j({"style":gen_style(),"options":list(GEN_STYLES)})
        elif u=="/api/gen_thinking": self._j({"thinking":gen_thinking()})
        elif u=="/api/gen_params": self._j({**gen_params_active(),"words_default":list(GEN_WORDS_DEFAULT),
                                            "blk_default":list(GEN_BLK_DEFAULT_PCT)})   # 面板据此显示"当前生效值"，不再用占位数字糊弄
        elif u=="/api/narrators": self._j({"names":_speaker_names(),"narrator":gen_narrator()})
        elif u=="/api/gen_narrator": self._j({"narrator":gen_narrator()})
        elif u=="/api/voice_status":
            cfg=_tts_cfg(); nm=gen_narrator()
            self._j({"has_key":bool(_moss_key()),"narrator":nm,"voice_id":(cfg.get("voices") or {}).get(nm,""),"voices":cfg.get("voices",{})})
        elif u=="/api/scripts":
            f=newest_final()
            cfg=loadj(CFG_FP,{})
            self._j({"final":str(f) if f else "","final_mtime":f.stat().st_mtime if f else 0,
                     "drafts":list_drafts(),"haskey":bool(_text_profile("narration").get("key")),
                     "draft":cfg.get("draft",""),"ver":cfg.get("ver","")})
        elif u=="/api/prompt":
            self._j({"text":PROMPT_FP.read_text(encoding="utf-8") if PROMPT_FP.exists() else ""})
        elif u=="/api/download":
            qs=urllib.parse.parse_qs(self.path.split("?",1)[1] if "?" in self.path else "")
            fp=_safe_txt(qs.get("path",[""])[0])
            if not fp: self._j({"err":"403"},403); return
            if qs.get("clean",["0"])[0]=="1":
                t="\n".join(re.sub(r"<!--.*?-->","",l).rstrip() for l in fp.read_text(encoding="utf-8").splitlines())
                t=re.sub(r"\n{3,}","\n\n",t).strip()+"\n"
                b=t.encode("utf-8"); fname=fp.name.replace("定稿","定稿_干净版")
            else: b=fp.read_bytes(); fname=fp.name
            self.send_response(200); self.send_header("Content-Type","text/plain; charset=utf-8")
            self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+urllib.parse.quote(fname))
            self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
        elif u=="/api/result_download":
            qs=urllib.parse.parse_qs(self.path.split("?",1)[1] if "?" in self.path else "")
            kind=qs.get("kind",["sub"])[0]
            if kind=="script":
                fp=SCRIPT.get("out") or loadj(CFG_FP,{}).get("script_marked") or ""
            else:
                fp=PR.get({"sub":"ocr_srt","cast":"cast_file","table":"role_table"}.get(kind,"ocr_srt")) or ""
            if not fp or not Path(fp).is_file(): self._j({"err":"文件不存在"},404); return
            b=Path(fp).read_bytes()
            self.send_response(200); self.send_header("Content-Type","text/plain; charset=utf-8")
            self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+urllib.parse.quote(os.path.basename(fp)))
            self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
        elif u=="/api/draft_hist":
            qs=urllib.parse.parse_qs(self.path.split("?",1)[1] if "?" in self.path else "")
            stem=Path(qs.get("path",[""])[0]).stem
            h=_hist_dir(); out=[]
            if stem:
                for q in sorted(h.glob(stem+"_*"),key=lambda p:-p.stat().st_mtime)[:30]:
                    st=q.stat(); out.append({"name":q.name,"mtime":st.st_mtime,"size":st.st_size})
            self._j({"list":out})
        elif u=="/api/content":
            qs=urllib.parse.parse_qs(self.path.split("?",1)[1] if "?" in self.path else "")
            fp=_safe_txt(qs.get("path",[""])[0])
            if not fp: self._j({"err":"403（路径不在仓库内或不是文本文件）"},403)
            else: self._j({"text":fp.read_text(encoding="utf-8",errors="replace")[:300000],"bytes":fp.stat().st_size})
        elif u.startswith("/media/movie"):
            ext=Path(PR.get("src_video","")).suffix.lower()
            self._file(PR["src_video"],{".mp4":"video/mp4",".m4v":"video/mp4",".mov":"video/mp4",
                       ".mkv":"video/x-matroska",".webm":"video/webm"}.get(ext,"video/mp4"))
        elif u.startswith("/media/poster"): self._file(self._poster(),"image/jpeg")
        elif u=="/api/tts_voices":
            self._j(_tts_voices_unified(PR.get("voice",""),PR.get("rate","+18%")))
        elif u=="/api/tts_preview":
            raw=self._arg("voice"); eng=self._arg("engine"); _rate=self._arg("rate")
            if not eng and ":" in raw: eng,raw=raw.split(":",1)
            if eng=="baidu":
                fp,ct=_baidu_preview(raw,_rate)
                if fp is None: self._j({"err":ct}); return
                self._file(fp,ct); return
            fp,err=_tts_preview(raw,_rate)
            if err: self._j({"err":err}); return
            self._file(fp,"audio/mpeg")
        elif u.startswith("/api/thumb"):
            q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); cid=(q.get("id") or [""])[0]
            prof=PROJECTS/cid/"profile.json"
            if not prof.is_file(): self.send_error(404); return
            try: d=json.loads(prof.read_text(encoding="utf-8"))
            except Exception: self.send_error(404); return
            sv=""
            try: sv=(json.loads((PROJECTS/cid/"state"/"material.json").read_text(encoding="utf-8")).get("video") or "").strip()
            except Exception: pass
            if not sv: sv=d.get("src_video","")
            if not (sv and Path(sv).is_file()): self.send_error(404); return
            out=PROJECTS/cid/"合成"/"工程"/".thumb.jpg"
            if not out.exists() and (PROJECTS/cid/"合成"/".thumb.jpg").is_file(): out=PROJECTS/cid/"合成"/".thumb.jpg"   # 未迁移的老项目兼容
            if (not out.exists()) or (out.stat().st_mtime < prof.stat().st_mtime) or (out.stat().st_mtime < Path(sv).stat().st_mtime):
                import subprocess
                out.parent.mkdir(parents=True,exist_ok=True)
                ok=False
                for t in ("250","30","3"):
                    r=subprocess.run(["ffmpeg","-y","-v","error","-ss",t,"-i",sv,"-frames:v","1","-vf","scale=640:-2",str(out)],capture_output=True)
                    if r.returncode==0 and out.exists() and out.stat().st_size>0: ok=True; break
                if not ok: self.send_error(404); return
            self._file(str(out),"image/jpeg",[("Cache-Control","no-store")])
        else: self._j({"err":"404"},404)
    def _arg(self, key, default=""):
        q=urllib.parse.parse_qs(self.path.split("?",1)[1] if "?" in self.path else "")
        v=(q.get(key) or [default])[0]
        try:                        # 修正 http.server 按 latin-1 解码 URL 造成的中文文件名乱码
            fixed=v.encode("latin-1").decode("utf-8")
            if fixed!=v and not any(0x80<=ord(c)<=0xff for c in v): fixed=v
            v=fixed if any(0x80<=ord(c) for c in v) else v
        except Exception: pass
        return v
    def _raw_upload(self, to_dir, allow, pick_key=None, gate=None, replace=True):
        name=os.path.basename(self._arg("name") or "material.bin")
        name="".join(c for c in name if c not in '\x00<>:"/\\|?*').strip() or "material.bin"
        if not name.lower().endswith(allow): self._j({"err":"格式不支持"},400); return
        got=int(self.headers.get("Content-Length",0)); left=got
        limit=MAX_UPLOAD_MB*1048576
        if got>limit:
            # 仍把请求体读完再回 413：不读完就关连接，浏览器只能报"上传失败"，
            # 真实原因永远传不回界面（>2GB 那次排查就是卡在这里）。
            while left>0:
                blk=self.rfile.read(min(1<<20,left))
                if not blk: break
                left-=len(blk)
            self._j({"ok":False,"err":"文件超过上限 %d MB，可用环境变量 FILM_NARRATOR_MAX_UPLOAD_MB 调整"%MAX_UPLOAD_MB},413); return
        to_dir.mkdir(parents=True, exist_ok=True)
        # 先写同目录临时件：校验/体检不合格→删临时件即走，绝不留垃圾、绝不碰旧文件；合格→rename 原子转正
        ext=Path(name).suffix; tmp=to_dir/(".upload_%d%s"%(int(time.time()*1000),ext))
        try:
            with open(tmp,"wb") as fh:
                while left>0:
                    blk=self.rfile.read(min(1<<20,left))
                    if not blk: break
                    fh.write(blk); left-=len(blk)
            if got and tmp.stat().st_size!=got: raise ValueError("上传不完整")
            gd={}
            if gate:
                ok,msg,gd=gate(str(tmp))
                if not ok: raise ValueError(msg)
            fp=to_dir/name
            if fp.exists() and not replace:            # 视频不覆盖同名旧片：自动加 _2/_3 后缀
                stem=Path(name).stem; n=2
                while fp.exists(): fp=to_dir/("%s_%d%s"%(stem,n,ext)); n+=1
            os.replace(str(tmp),str(fp))
        except Exception as e:
            try: tmp.unlink()
            except Exception: pass
            self._j({"ok":False,"err":str(e) if str(e)!="上传不完整" else "上传不完整"},400); return
        if pick_key:                              # 上传即选定，省一步操作
            m=loadj(MAT,{}); old=m.get(pick_key,"")
            m[pick_key]=str(fp); m["updated"]=int(time.monotonic()); savej(MAT,m); _apply_material()
            if pick_key=="video":
                _facts_publish(str(fp),gd)       # 事实按转正后的路径留档
                _sync_profile_video(str(fp))
                try: start_fenjing(str(fp))          # 仅上传时开一次分镜
                except Exception: pass
                try: _pstate("poster.jpg").unlink()
                except Exception: pass
                # 上传新视频＝覆盖替换旧视频：仅删「上传素材」目录里的旧文件，不动项目原始源视频
                try:
                    op=Path(old)
                    if old and str(op)!=str(fp) and op.is_file() and any(d in op.parents for d in src_dirs("视频")): op.unlink()
                except Exception: pass
        self._j({"ok":True,"path":str(fp),"size_mb":round(fp.stat().st_size/1048576,1),"selected":bool(pick_key)})
    def do_POST(self):
        if not _auth_gate(self): return
        with CTX_LOCK:            # 261214 整请求持锁：防两标签页并发时上下文被中途劫持
            if self._switch_blocked(): return
            self._pin()
            if self._editor_route():
                return self.editor_post()
            return self._handle_POST()
    def _handle_POST(self):
        global CFG_FP
        u=self.path.split("?")[0]
        if u=="/api/settings":
            if self.headers.get("X-Studio-Settings")!="1" or self.headers.get("Sec-Fetch-Site","same-origin")!="same-origin":
                self._j({"err":"仅允许本机创作台修改配置"},403); return
            try:
                n=int(self.headers.get("Content-Length",0))
                data=json.loads(self.rfile.read(n))
                result=_settings_post(data)
                self._j(result); return
            except Exception as exc:
                self._j({"err":str(exc)[:200]},400); return
        if u=="/api/model_settings":
            if self.headers.get("X-Studio-Settings")!="1" or self.headers.get("Sec-Fetch-Site","same-origin")!="same-origin":
                self._j({"err":"仅允许本机创作台修改配置"},403); return
            try:
                n=int(self.headers.get("Content-Length",0))
                if not 0<n<=16384: raise ValueError("配置大小异常")
                data=json.loads(self.rfile.read(n))
                _t=data.get("task")
                if _t in models.TEXT_TASKS:
                    # 模型清单与密钥只在本机 config.toml 里维护，网页不接受写入；
                    # 本页能做的只有"切换已配置的模型"，且经登记层统一落盘
                    if data.get("action")=="select" and data.get("model"):
                        self._j(registry.select(_t, str(data["model"]))); return
                    raise ValueError("模型请在「设置 · 大模型设置」或 ~/.film-narrator/config.toml 里维护，本页只能切换已配置的模型")
                if data.get("task")=="plot" and not data.get("reset"):
                    m=str(data.get("model") or "")
                    if m==models.PLOT_MODEL and not _script_key():
                        raise ValueError("该模型的密钥未配置，请先在 config.toml 对应 [providers.*] 填写 api_key")
                models.save(data)
            except (json.JSONDecodeError,UnicodeError,OSError):
                self._j({"err":"无法读取或保存本机配置"},400); return
            except ValueError as exc:
                self._j({"err":str(exc)},400); return
            self._j({"ok":True}); return
        if u=="/api/fenjing_save":
            # 分镜墙保存修订：前端导出同构 json → 校验 → 原子写入 keyframes_edited.json
            n=int(self.headers.get("Content-Length",0))
            try: b=json.loads(self.rfile.read(n) or b"{}")
            except Exception: self._j({"err":"body 不是合法 json"}); return
            fv=_fenjing_view(); od=fv.get("outdir") or ""
            if not od or not Path(od).is_dir(): self._j({"err":"分镜产物目录不存在（先完成分镜抽帧）"}); return
            d=b.get("data") or {}
            shots=d.get("shots"); frames=d.get("frames")
            if not isinstance(shots,list) or not isinstance(frames,list) or not shots:
                self._j({"err":"数据形状不对：需非空 shots/frames 列表"}); return
            if any((not isinstance(f,dict)) or (not f.get("image_filename")) for f in frames):
                self._j({"err":"存在缺 image_filename 的帧"}); return
            op=_fj_orig(Path(od))
            meta=dict(d.get("metadata") or {})
            meta.update({"edited":True,"based_on":(op.name if op else ""),"edited_at":time.strftime("%Y-%m-%d %H:%M:%S")})
            d["metadata"]=meta
            tmp=Path(od)/(FJ_EDITED+".tmp")
            try:
                tmp.write_text(json.dumps(d,ensure_ascii=False),encoding="utf-8")
                tmp.replace(Path(od)/FJ_EDITED)
            except Exception as e:
                try: tmp.unlink()
                except Exception: pass
                self._j({"err":"写入失败:"+str(e)[:120]}); return
            self._j({"ok":True,"file":FJ_EDITED,"shots":len(shots),"frames":len(frames)}); return
        if u=="/api/fenjing_block":
            # 人工标记「输入侧风控剔除帧」：只写 frame_blocklist.json —— 不改分镜索引、不重切窗、不删文件，随时取消
            n=int(self.headers.get("Content-Length",0))
            try: b=json.loads(self.rfile.read(n) or b"{}")
            except Exception: self._j({"err":"body 不是合法 json"}); return
            files=b.get("files") or ([b.get("file")] if b.get("file") else [])
            if not isinstance(files,list) or not files: self._j({"err":"files 为空"}); return
            if len(files)>4000: self._j({"err":"一次最多 4000 帧"}); return
            on=bool(b.get("on",True)); note=str(b.get("note") or "")[:120]; src=str(b.get("src") or "manual")
            blk,shv,fp=_fj_block_load()
            if not fp: self._j({"err":"本项目还没有分镜产物（先完成分镜抽帧）"}); return
            bad=[str(x) for x in files if ("/" in str(x)) or ("\\" in str(x)) or (not str(x).lower().endswith((".jpg",".jpeg",".png")))]
            if bad: self._j({"err":"帧名不合法:"+",".join(bad)[:80]}); return
            for x in files:
                if on: blk[str(x)]={"src":src,"note":note,"ts":time.strftime("%y%m%d_%H%M")}
                else: blk.pop(str(x),None)
            try: _fj_block_save(fp,blk,shv)
            except Exception as ex: self._j({"err":"写入失败:"+str(ex)[:120]}); return
            self._j({"ok":True,"file":fp.name,"total":len(blk),"shots":len(shv),
                     "manual":sum(1 for v in blk.values() if v.get("src")=="manual"),
                     "probe":sum(1 for v in blk.values() if v.get("src")!="manual"),
                     "cleared":len(shv.get("cleared") or {}),"unknown":len(shv.get("unknown") or {}),
                     "shot_block":sum(1 for v in (shv.get("shots") or {}).values() if v.get("group")=="block")}); return
        if u=="/api/fenjing_reset":
            # 放弃修订：原文件沙箱规矩不删除 → 改名归档（不再命中 keyframes_*.json）
            fv=_fenjing_view(); od=fv.get("outdir") or ""
            ep=Path(od)/FJ_EDITED if od else None
            if ep and ep.is_file():
                dst=Path(od)/("分镜修订作废_%s.json"%time.strftime("%y%m%d_%H%M%S"))
                try: ep.rename(dst); self._j({"ok":True,"archived":dst.name}); return
                except Exception as e: self._j({"err":"归档失败:"+str(e)[:120]}); return
            self._j({"ok":True,"none":True}); return
        if u=="/api/ocr_clear":
            _oc=_ocr_st("sub"); out=_oc.get("out") or ""
            for q in (Path(out+".live.jsonl") if out else None,):
                try:
                    if q and q.exists(): q.unlink()
                except Exception: pass
            _oc.update(running=False,pct=0,cues=0,err="",out="",log=[],done=0,stopped=False,elapsed=0)
            self._j({"ok":True}); return
        if u=="/api/upload_video": return self._raw_upload(src_write("视频"),(".mp4",".mov",".mkv",".m4v",".webm"),"video",gate=lambda p:_source_check(p,True),replace=False)
        if u=="/api/upload_srt":   return self._raw_upload(src_write("字幕"),(".srt",".txt"),"srt")
        if u=="/api/upload_role":  return self._raw_upload(src_write("角色表资料")/"上传",(".md",".txt"),"role")
        if u=="/api/upload_cast":
            d=src_write("角色表资料")/"名单"; d.mkdir(parents=True,exist_ok=True)
            name=os.path.basename(self._arg("name") or "cast.txt")
            name="".join(c for c in name if c not in '\x00<>:"/\\|?*').strip() or "cast.txt"
            if not name.lower().endswith((".txt",".md",".csv",".srt")): self._j({"err":"名单格式：txt / md / csv / srt"},400); return
            fp=d/name; got=int(self.headers.get("Content-Length",0)); left=got
            with open(fp,"wb") as fh:
                while left>0:
                    blk=self.rfile.read(min(1<<20,left))
                    if not blk: break
                    fh.write(blk); left-=len(blk)
            if got and fp.stat().st_size!=got: self._j({"err":"上传不完整"},400); return
            m=loadj(MAT,{}); m["cast"]=str(fp); m["updated"]=int(time.monotonic()); savej(MAT,m); _apply_material()
            self._j({"ok":True,"rows":len(_cast_parse(fp))}); return
        if u=="/api/role_stop":
            global ROLE_PROC
            ROLE["stopreq"]=True
            try:
                if ROLE_PROC and ROLE_PROC.poll() is None: tasks.stop_tree(ROLE_PROC.pid)
            except Exception: pass
            self._j({"ok":True}); return
        if u=="/api/script_stop":
            SCRIPT["stopreq"]=True
            for _t in list(SCRIPT.get("procs") or []):
                try:
                    _pr=_t[3] if len(_t)>=4 else _t[1]
                    if _pr.poll() is None: tasks.stop_tree(_pr.pid)
                except Exception: pass
            try:
                if SCRIPT_PROC and SCRIPT_PROC.poll() is None: tasks.stop_tree(SCRIPT_PROC.pid)
            except Exception: pass
            self._j({"ok":True}); return
        n=int(self.headers.get("Content-Length",0)); b=json.loads(self.rfile.read(n) or b"{}")
        if u=="/api/role_start":
            vp=PR.get("src_video",""); sp=PR.get("ocr_srt","")
            cs=PR.get("cast_srt",""); cf=PR.get("cast_file","")
            if not (vp or sp or cs or cf): self._j({"err":"请先上传视频（至少知道片名）"},400); return
            _cfg=_llm_cfg()
            _tv=(_sec("TAVILY_API_KEY") or _cfg.get("TAVILY_API_KEY") or "").strip()
            if not _tv:
                self._j({"err":"生成角色表需要 Tavily 密钥，请在 ~/.film-narrator/config.toml 的 [tavily] 填写 api_key 后重启创作台"},400); return
            cast=_text_profile("cast")
            # 模型与密钥都要有：界面显示"未选择"时这里必须拦住，不能偷偷用默认模型跑
            if not cast.get("model"): self._j({"err":"请先选择角色表模型"},400); return
            if not cast.get("key"): self._j({"err":"角色表模型 %s 没有可用密钥，请在「设置 · 大模型设置」为对应厂商填写 API Key" % cast["model"]},400); return
            if not ROLE_RUNNER.exists(): self._j({"err":"缺少角色表管线"},500); return
            if ROLE["running"]: self._j({"err":"角色表正在生成"},409); return
            _nm=vp or sp or cs or cf
            _movie=(PR.get("film") or PR.get("name") or os.path.basename(_nm)).strip()  # 抓取用干净片名(项目信息优先)
            _year=str(PR.get("year") or "").strip(); _director=str(PR.get("director") or "").strip()
            slug=_role_slug(_movie or os.path.basename(_nm))
            vv="web_"+time.strftime("%y%m%d_%H%M%S")
            castp=src_write("角色表资料")/("名单/cast_%s"%slug)
            # 权威名单 = web 当前“角色名单”文件本身；先清掉上一轮管线残留，避免 stale 误判
            for _ext in (".txt",".json",".md"):
                try:
                    _p=Path(str(castp)+_ext)
                    if _p.exists(): _p.unlink()
                except Exception: pass
            cf=PR.get("cast_file") or ""
            rows=_cast_parse(cf) if (cf and Path(cf).exists()) else []
            if rows:   # 有 web 角色名单 → 作为权威主干写入管线
                castp.parent.mkdir(parents=True,exist_ok=True)
                Path(str(castp)+".txt").write_text("\n".join((r+" "+a).strip() for r,a in rows),encoding="utf-8")
                json.dump([{"seq":i+1,"role":r,"actor":a,"voice":"配音" in a,"suspect":False} for i,(r,a) in enumerate(rows)],
                          open(str(castp)+".json","w",encoding="utf-8"),ensure_ascii=False,indent=1)
            # 没有(或已✕删)web角色名单 → 不写种子，管线即“不带名单、纯资料生成”
            env=dict(os.environ)
            _wdir=src_write("角色表资料")/"网站资料"/slug          # 网站资料按片隔离，避免新项目复用旧片缓存
            env.update(MOVIE=_movie,SRT=(cs or sp),TRANSCRIPT="",   # 不注入台词/字幕：角色表只依据名单+网站资料
                       CAST=str(castp),W_=str(_wdir),
                       OUT=str(out_write("角色表")),SLUG=re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]+','',str(_movie))[:24],   # 项目层输出＋文件名带片名
                       GEN=str(src_write("角色表资料")/"生成"),LOG=str(src_write("角色表资料")/"运行日志"),  # 中间件与日志也进项目
                       LLM_API_KEY=cast.get("key") or _llm_key(), YEAR=_year, DIRECTOR=_director,  # 项目信息:年份/导演供抓取与身份校验
                       PY=ROLE_PY if Path(ROLE_PY).exists() else sys.executable)
            if _cfg.get("AI_BASE_URL"): env["LLM_API_BASE"]=_cfg["AI_BASE_URL"]
            if cast: env.update(LLM_API_BASE=cast["base"],LLM_API_STYLE="chat",LLM_DISABLE_THINKING="0")
            env["TAVILY_API_KEY"]=_tv
            for _ak,_av in _cfgmod.advanced().items(): env[_ak]=_av   # config [advanced] 调优项注入
            cmd=[ROLE_PY,"-X","utf8",str(ROLE_RUNNER),vv,cast["model"]]   # 与界面显示严格一致
            ROLE.update(running=True,step="启动",err="",out="",log=[],rows=0,cov=None,done=0,stopped=False,
                        stopreq=False,started=int(time.monotonic()),vv=vv,slug=slug,proj=_cur_id(),matfp=str(MAT))
            def pump():
                global ROLE_PROC
                import subprocess
                try:
                    pr=subprocess.Popen(cmd,cwd=str(ROLE_DIR),env=env,stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace",bufsize=1,start_new_session=True)
                    ROLE_PROC=pr
                    for ln in pr.stdout:
                        ln=(ln or "").strip()
                        if not ln: continue
                        _fl=_friendly_role_log(ln)
                        if _fl is not None: ROLE["log"].append(_fl); ROLE["log"]=ROLE["log"][-120:]
                        if ln.startswith("=== 角色表"): ROLE["step"]="定名单/抓资料"
                        elif ln.startswith("--- [1-2"): ROLE["step"]="生成角色表"
                        elif ln.startswith("--- [3-4"): ROLE["step"]="后处理/对账"
                        elif ln.startswith("[coverage]"):
                            m2=re.search(r'片尾角色 (\d+) 个：精确 (\d+).*漏收 (\d+)（([\d.]+)%',ln)
                            if m2: ROLE["cov"]={"total":int(m2.group(1)),"hit":int(m2.group(2)),"miss":int(m2.group(3)),"pct":float(m2.group(4))}
                        elif "→" in ln and "role_table" in ln: ROLE["out"]=ln.split("→")[-1].strip().rstrip(" =")
                    pr.wait()
                    fp=Path(ROLE["out"]) if ROLE["out"] else Path("")
                    if pr.returncode==0 and fp.exists():
                        _mfp=Path(ROLE.get("matfp") or str(MAT))
                        m2=loadj(_mfp,{}); m2["role"]=str(fp); m2["updated"]=int(time.monotonic()); savej(_mfp,m2)
                        if _cur_id()==ROLE.get("proj"): _apply_material()
                        try: ROLE["rows"]=_role_rows(fp.read_text(encoding="utf-8",errors="replace"))
                        except Exception: pass
                        ROLE["done"]=1
                    elif pr.returncode in (-15,-9) or ROLE.get("stopreq"): ROLE["stopped"]=True
                    else: ROLE["err"]=ROLE["err"] or ("退出码 %s"%pr.returncode)
                except Exception as e:
                    ROLE["err"]=str(e)[:200]
                finally:
                    ROLE["elapsed"]=round(time.monotonic()-ROLE["started"],1) if ROLE.get("started") else ROLE.get("elapsed",0)
                    ROLE["running"]=False
            _TH.Thread(target=pump,daemon=True).start()
            self._j({"ok":True,"vv":vv,"slug":slug}); return
        if u=="/api/script_start":
            self._j(start_script(fresh=bool(b.get("fresh")),listen=bool(b.get("listen")),force=bool(b.get("force")),regen_ok=bool(b.get("regen_ok")))); return
        if u=="/api/material_set":
            m=loadj(MAT,{}); ch=False
            for _k in ("video","srt","role","cast","cast_srt"):
                if _k in b and not (b.get(_k) or "").strip(): m.pop(_k, None); ch=True
            for k in ("video","srt","role","cast","cast_srt"):
                v=(b.get(k) or "").strip()
                if v:
                    fp=Path(v)
                    if not fp.exists(): self._j({"err":"文件不存在: "+v},400); return
                    if k=="video":
                        ok,msg,dd=_source_check(str(fp),False)
                        if not ok: self._j({"ok":False,"err":msg}); return
                        _facts_publish(str(fp),dd)
                    m[k]=str(fp); ch=True
            if ch:
                m["updated"]=int(time.monotonic()); savej(MAT,m); _apply_material()
                if b.get("video"): _sync_profile_video(m.get("video",""))
                if b.get("video"): 
                    try: _pstate("poster.jpg").unlink()
                    except Exception: pass
            _apply_material()
            self._j({"ok":True,"video":PR.get("src_video"),"srt":PR.get("ocr_srt","")})
        if u=="/api/set_voice":
            v=(b.get("voice") or "").strip(); r=(b.get("rate") or "").strip(); lbl=(b.get("label") or "").strip()
            if not v: self._j({"ok":False,"err":"未选音色"}); return
            eng="edge"; per=v
            if ":" in v: eng,per=v.split(":",1)
            editor_ok=False
            try:
                editor.set_voice({"mode":"baidu" if eng=="baidu" else "edge",
                                  "voice_id":per if eng=="baidu" else "","label":lbl})
                editor_ok=True
            except Exception: editor_ok=False
            cid=_cur_id()
            if cid and (PROJECTS/cid/"profile.json").is_file():
                pf=PROJECTS/cid/"profile.json"
                try: d=json.loads(pf.read_text(encoding="utf-8"))
                except Exception: d={}
                if eng!="baidu": d["voice"]=per
                if r: d["rate"]=r
                pf.write_text(json.dumps(d,ensure_ascii=False,indent=1),encoding="utf-8")
                PR.update(d); _sw=_editor_switch()
                self._j({"ok":True,"voice":(v if eng=="baidu" else per),"rate":d.get("rate",""),"mode":eng,"editor_ok":(editor_ok and _sw)})
            else:
                self._j({"ok":False,"err":"未打开项目，无法保存音色"})
            return
        if u=="/api/fenjing_start":
            vp=PR.get("src_video","")
            if not vp or not Path(vp).exists(): self._j({"ok":False,"err":"当前项目无视频"}); return
            if not b.get("force"):
                _ob=_other_busy(_cur_id(),skip=("fj",))
                if _ob:
                    self._j({"ok":False,"need_confirm":True,
                        "warn":"%s仍在进行，同时跑会互相挤占、进度都会变慢，建议先完成一个再开始另一个。"%("、".join(_ob))}); return
            start_fenjing(vp)
            self._j({"ok":True,"running":bool(FENJING.get("running")),"done":bool(FENJING.get("done"))}); return
        if u=="/api/fenjing_stop":
            od=str(fj_dir(PR.get("src_video","") or "x")) if PR.get("src_video") else None
            _fj_stop(od)
            if od: _fj_fail_clear(od)   # 手动停止不算失败，清掉标记，进度仍由日志派生
            FENJING.update(running=False,done=False,err="")
            self._j({"ok":True}); return
        if u=="/api/upstream_setup":
            ok=upstream.start_setup(b.get("profile") or None)
            self._j({"ok":ok,"status":upstream.setup_status()}); return
        if u=="/api/upstream_conf":
            v=float(b.get("min_score") or 0.70)
            upstream.set_min_score(v); ok=upstream.restart()
            self._j({"ok":ok,"min_score":upstream.MIN_SCORE,"err":upstream.spawn_error()}); return
        if u=="/api/ocr_edit":
            sp=PR.get("ocr_srt") or ""
            if not sp or not Path(sp).exists(): self._j({"err":"字幕文件不存在"},400); return
            i=int(b.get("i",-1)); txt=(b.get("text") or "").strip()
            blocks=list(_srt_iter(Path(sp).read_text(encoding="utf-8",errors="replace")))
            if i<0 or i>=len(blocks): self._j({"err":"条目不存在"},400); return
            out=[]
            for n,(ls,ti) in enumerate(blocks):
                if n==i: ls=ls[:ti+1]+([txt] if txt else [])
                out.append("\n".join(ls))
            n=len(blocks)
            Path(sp).write_text("\n\n".join(out)+"\n",encoding="utf-8")
            self._j({"ok":True,"n":n}); return
        if u=="/api/ocr_save":
            sp=PR.get("ocr_srt") or ""
            if not sp: self._j({"err":"无字幕文件路径"},400); return
            txt=b.get("text") or ""
            Path(sp).write_text(txt,encoding="utf-8")
            self._j({"ok":True,"n":sum(1 for _ in _srt_iter(txt))}); return
        if u in ("/api/material_delete","/api/cast_delete"):
            kind="cast" if u=="/api/cast_delete" else b.get("kind")
            options={"srt":("sub",["srt"]), "cast":("cast",["cast","cast_srt"]), "role":(None,["role"])}
            if kind not in options: self._j({"err":"未知类型"},400); return
            slot,keys=options[kind]; state=_ocr_st(slot) if slot else ROLE
            if any(j.get("running") and j.get("proj")==_cur_id() for j in (state,ROLE,SCRIPT)):
                self._j({"err":"请先等待识别或生成任务结束"},409); return
            m=loadj(MAT,{})
            current=m.get(kind) or (os.path.basename(m.get("cast_srt") or "") if kind=="cast" else "")
            if b.get("expected") and current!=b["expected"]:
                self._j({"err":"材料已更新，请刷新后重试"},409); return
            for key in keys: m[key]=""
            m["updated"]=int(time.monotonic())
            savej(MAT,m)
            if state.get("proj")==_cur_id():
                state.update(out="",done=0,err="",log=[],pct=0,cues=0,samples=0,stopped=False,state="未开始")
            if slot:
                JOBS[(slot,_cur_id())]=None
                jobs=loadj(_ocrjob_fp(),{})
                if slot in jobs:
                    jobs.pop(slot)
                    savej(_ocrjob_fp(),jobs)
            _apply_material()
            if kind=="srt":
                editor.SRT_FP=""
                editor.load_cues()
            self._j({"ok":True,"kind":kind}); return
        if u=="/api/cast_save":
            cf=PR.get("cast_file") or ""
            if not cf: self._j({"err":"无名单文件路径"},400); return
            txt=b.get("text") or ""
            Path(cf).write_text(txt,encoding="utf-8")
            self._j({"ok":True,"rows":len([x for x in txt.splitlines() if x.strip()])}); return
        if u=="/api/role_save":
            rp=PR.get("role_table") or ""
            if not rp: self._j({"err":"无角色表文件路径"},400); return
            txt=b.get("text") or ""
            Path(rp).write_text(txt,encoding="utf-8")
            self._j({"ok":True,"rows":_role_rows(txt)}); return
        if u=="/api/script_save":
            fp=SCRIPT.get("out") or loadj(CFG_FP,{}).get("script_marked") or ""
            if not fp: self._j({"err":"无剧本文件路径"},400); return
            Path(fp).write_text(b.get("text") or "",encoding="utf-8")
            self._j({"ok":True}); return
        if u=="/api/cast_edit":
            cf=PR.get("cast_file") or ""; cs=PR.get("cast_srt") or ""
            i=int(b.get("i",-1)); txt=(b.get("text") or "").strip()
            if cf and Path(cf).exists():
                rows=_cast_parse(cf)
                if i<0 or i>=len(rows): self._j({"err":"行不存在"},400); return
                if not txt: rows.pop(i)
                else:
                    parts=txt.split(None,1); actor=parts[1] if len(parts)>1 else ""
                    rows[i]=(parts[0],actor)
                Path(cf).write_text("\n".join((r+" "+a).strip() for r,a in rows)+"\n",encoding="utf-8")
                tp=str(cf)+".time.json"
                if Path(tp).exists():
                    try:
                        ts=json.load(open(tp,encoding="utf-8"))
                        if not txt and i<len(ts): ts.pop(i)
                        json.dump(ts,open(tp,"w",encoding="utf-8"))
                    except Exception: pass
                self._j({"ok":True,"rows":len(rows)}); return
            if cs and Path(cs).exists():
                blocks=list(_srt_iter(Path(cs).read_text(encoding="utf-8",errors="replace")))
                if i<0 or i>=len(blocks): self._j({"err":"条目不存在"},400); return
                out=[]
                for n,(ls,ti) in enumerate(blocks):
                    if n==i: ls=ls[:ti+1]+([txt] if txt else [])
                    out.append("\n".join(ls))
                Path(cs).write_text("\n\n".join(out)+"\n",encoding="utf-8")
                self._j({"ok":True,"n":len(blocks)}); return
            self._j({"err":"名单不存在"},400); return
        if u=="/api/ocr_stop" or u=="/api/cast_ocr_stop":
            slot="cast" if u=="/api/cast_ocr_stop" else "sub"
            st=_ocr_st(slot)
            try:
                if st.get("running"): st["stopped"]=True
                if LOCAL_OCR and st.get("ocr_pid"): tasks.stop_tree(st["ocr_pid"])
                jb=JOBS.get((slot,_cur_id()))
                if jb and jb.get("job_id"):
                    upstream.cancel(jb["job_id"])
                    st["stopped"]=True
            except Exception: pass
            self._j({"ok":True}); return
        if u=="/api/ocr_start":
            slot="cast" if (b.get("purpose")=="cast") else "sub"
            st=_ocr_st(slot,create=True)
            vp=PR.get("src_video","")
            if not vp or not Path(vp).exists(): self._j({"err":"未选择视频"},400); return
            roi=(b.get("roi") or "").strip()
            if not re.match(r"^[\d.]+,[\d.]+,[\d.]+,[\d.]+$",roi): self._j({"err":"请先在画面上框选字幕区域"},400); return
            stem=os.path.splitext(os.path.basename(vp))[0]
            outp=str(src_write("字幕")/(stem+("_片尾OCR.srt" if slot=="cast" else "_OCR.srt")))
            sample=None if tasks.WINDOWS else tasks.SAMPLE_SECONDS; start=float(b.get("start") or 0); end=float(b.get("end") or 0)
            if start<0 or (end and end<=start):
                self._j({"err":"请检查识别起止时间"},400); return
            with _OCR_LOCK:
              if st["running"]:
                  self._j({"err":"OCR 正在运行","busy":"same"},409); return
              if not b.get("force"):
                  _ob=_other_busy(_cur_id())
                  if _ob:
                      self._j({"ok":False,"need_confirm":True,
                          "warn":"%s仍在进行，同时跑会互相挤占、进度都会变慢，建议先完成一个再开始另一个。"%("、".join(_ob))}); return
              st.update(running=True,pct=0,samples=0,cues=0,err="",out=outp,log=[],done=0,stopped=False,
                      engine=("lightocr" if LOCAL_OCR else "上游/"+upstream.UP_ENGINE),roi=roi,sample=sample,video=vp,
                      started=int(time.monotonic()),job="",workers=0,state="提交中",proj=_cur_id())
            def pump():
                jb=None
                try:
                    if LOCAL_OCR:
                        st["state"]="识别中"
                        tasks.run_videocr(_pipeline_py(()),vp,roi,start,end,outp,st,"lightocr")
                        sinfo={"raw_status":"canceled" if st["stopped"] else "done"}
                    else:
                        # 首次使用：自动装依赖（用户不用开终端），装完继续提交
                        if not upstream.installed():
                            upstream.start_setup()
                            while upstream.setup_running() and not upstream.installed():
                                if st.get("stopped"): raise RuntimeError("已取消")
                                _sp=upstream.setup_status()
                                st["state"]="安装依赖中"; st["setup"]=_sp
                                _tl=(_sp["tail"] or ["准备中…"])[-1]
                                if not st["log"] or st["log"][-1]!=_tl:
                                    st["log"].append(_tl); st["log"]=st["log"][-200:]
                                time.sleep(2)
                            if not upstream.installed():
                                raise RuntimeError("依赖自动安装失败："+(upstream.setup_status()["err"] or "见 /tmp/upstream_setup.log"))
                            st["state"]="识别中"
                        jb=upstream.submit(vp,roi,start,end,sample,float(b.get("conf") or 0.7),
                                           language=(b.get("language") or "zh_en"),
                                           mode=(b.get("mode") or None),engine="lightocr",
                                           zone_mode=(b.get("zone_mode") or "auto"),
                                           restart=bool(b.get("restart")))
                        _pk=(slot,st["proj"]); JOBS[_pk]=jb; _ACC[_pk]={}
                        try:
                            _fpj=_ocrjob_fp_for(st["proj"]); _mj=loadj(_fpj,{}); _mj[slot]={"job_id":jb["job_id"],"fps":jb.get("fps"),
                                                             "similarity":jb.get("similarity"),"out":outp}
                            savej(_fpj,_mj)
                        except Exception: pass
                        try:
                            _ji=upstream.job_info(jb["job_id"])
                            if _ji.get("options"):
                                _LASTOPT[(slot,st["proj"])] = _ji["options"]
                                # 用上游【实际采用】的 fps/相似度来复现它的合并（选自动档位时
                                # 我们传的 fps 会被 autotune 覆盖，不取回真实值条数就会对不上）
                                jb["fps"]=_ji["options"].get("fps") or jb.get("fps")
                                jb["similarity"]=_ji["options"].get("similarity") or jb.get("similarity")
                        except Exception: pass
                        _hh=upstream.health()
                        if isinstance(_hh.get("worker_count"),int): st["workers"]=_hh["worker_count"]
                        st["log"].append("[upstream] job=%s engine=%s 时间戳=%s 范围=%.1f~%.1fs"
                                                       %(jb["job_id"][:8],jb.get("engine"),
                                                         jb.get("ts","?"),jb.get("start",0),jb.get("end",0)))
                        sinfo={}; _tn=0
                        while True:
                            sinfo=upstream.status_soft(jb["job_id"])
                            if sinfo.get("transient"):
                                # 上游瞬时不可达（重启/繁忙）：继续等待，不把任务判死，
                                # 否则按钮回滚、用户重点 → 上游排队堆积重复任务
                                _tn+=1
                                if _tn>=20: raise RuntimeError("上游服务持续不可达（重试%d次）：%s"%(_tn,sinfo.get("err","")))
                                st["state"]="上游网络波动，等待恢复"
                                time.sleep(3); continue
                            _tn=0
                            if sinfo.get("gone"): raise RuntimeError(sinfo.get("err") or "上游任务不存在")
                            st["pct"]=sinfo["pct"]; st["err"]=sinfo["err"]; st["state"]=sinfo["state"]
                            line="[upstream] %s %s %s%%"%(sinfo["phase"],sinfo["message"],sinfo["pct"])
                            if not st["log"] or st["log"][-1]!=line:
                                st["log"].append(line); st["log"]=st["log"][-400:]
                            try:
                                v=_up_view(slot,st["proj"])
                                st["cues"]=len(v["items"])                  # 合并后的字幕条数（原来是样本行数，虚高数倍）
                                st["samples"]=v["samples"]
                                st["reused"]=sum(1 for r in v["log"] if r["reused"])
                            except Exception: pass
                            if not sinfo["running"]: break
                            if st.get("stopped"): break
                            time.sleep(1.5)
                    if sinfo.get("raw_status")=="done":
                        if not LOCAL_OCR:
                            n,_=upstream.collect(jb["job_id"],outp,offset=jb.get("offset",0.0),pts=jb.get("pts"),
                                                 orig_pts=jb.get("orig_pts"),j0=jb.get("j0",0))
                            st["cues"]=n
                        fp=Path(outp)
                        if fp.exists():
                            _mfp=PROJECTS/st["proj"]/"state"/"material.json" if (st.get("proj") and (PROJECTS/st["proj"]).is_dir()) else MAT
                            m2=loadj(_mfp,{}); m2["srt" if slot=="sub" else "cast_srt"]=outp
                            if slot=="cast":
                                try:
                                    raw=fp.read_text(encoding="utf-8",errors="replace")
                                    keep=[l.strip() for l in raw.splitlines() if l.strip() and "-->" not in l and not re.fullmatch(r"\d+", l.strip())]
                                    if keep:
                                        cf=src_write("角色表资料")/"名单"/("cast_片尾_%s.txt"%stem.replace("_片尾OCR",""))
                                        cf.parent.mkdir(parents=True,exist_ok=True)
                                        cf.write_text("\n".join(keep)+"\n",encoding="utf-8")   # 直接存原始OCR行，可编辑
                                        m2["cast"]=str(cf)
                                except Exception: pass
                            m2["updated"]=int(time.monotonic()); savej(_mfp,m2)
                            if _cur_id()==st.get("proj"): _apply_material()
                        st.update(pct=100,done=1,state="已完成")
                    elif sinfo.get("raw_status")=="canceled" or st.get("stopped"):
                        st["err"]=""; st["stopped"]=True; st["state"]="已停止"
                    else:
                        st["state"]="失败"
                        if not st["err"]: st["err"]=sinfo.get("err") or "上游任务未正常结束"
                except Exception as e:
                    st["err"]=(str(e)[:200]); st["state"]="失败"
                finally:
                    if jb: upstream.cleanup(jb.get("tmp"))
                    st["elapsed"]=round(time.monotonic()-st["started"],1) if st.get("started") else st.get("elapsed",0)
                    st["running"]=False
            _spawn(st["proj"],pump)
            self._j({"ok":True,"out":outp,"via":st["engine"]})
        elif u=="/api/ocr_status": self._j(_job_view(_ocr_st("sub"),"log"))
        elif u=="/api/cpu_info": self._j({"cpu":N_CPU,"auto":AUTO_WORKERS,"max":MAX_WORKERS,
                                          "reserve":CPU_RESERVE,"used":cpu_used(),"free":cpu_free(),
                                          "load":cpu_load()})
        elif u=="/api/edit":
            if _no_final_script(): self._j({"err":"当前是未跑完的预览稿（行号未定），补完全片后才能修改"}); return
            push_hist(); ed=loadj(EDITS,{})
            # b["id"] 已是内容锚（前端从 item.id 取）；直接以其为键，重生成后同内容自动对上、异内容成孤儿
            e=ed.setdefault(b["id"],{})
            if b.get("del") is not None: e["del"]=b["del"]
            for k in ("text","cn","en","orig","who","kind","t0","t1"):
                if k in b: e[k]=float(b[k]) if k in ("t0","t1") else b[k]
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/scene_meta":
            push_hist(); ed=loadj(EDITS,{}); e=ed.setdefault("_scenes",{}).setdefault(str(b["key"]),{})
            for k in ("day","ie","place","cast"):
                if k in b: e[k]=b[k]
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/split":
            if _no_final_script(): self._j({"err":"当前是未跑完的预览稿（行号未定），补完全片后才能修改"}); return
            push_hist(); ed=loadj(EDITS,{}); lst=ed.setdefault("_split",{}).setdefault(str(b["key"]),[])
            if not any(x["at"]==b["at"] for x in lst):
                rec={"at":b["at"]}
                for k in ("day","ie","place","cast"):
                    if b.get(k) not in (None,"",[]): rec[k]=b[k]
                lst.append(rec)
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/unsplit":
            push_hist(); ed=loadj(EDITS,{}); d=ed.setdefault("_split",{}); k=str(b["key"])
            d[k]=[x for x in d.get(k,[]) if x["at"]!=b["at"]]
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/merge":
            if _no_final_script(): self._j({"err":"当前是未跑完的预览稿（行号未定），补完全片后才能修改"}); return
            push_hist(); ed=loadj(EDITS,{}); lst=ed.setdefault("_merge",[])
            pair=[int(b["prev"]),int(b["scene"])]
            if pair not in lst: lst.append(pair)
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/unmerge":
            push_hist(); ed=loadj(EDITS,{}); nos=set(int(x) for x in b.get("nos",[]))
            ed["_merge"]=[q for q in ed.get("_merge",[]) if not (set(q)&nos)]
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/add":
            import time as _tm
            push_hist(); ed=loadj(EDITS,{}); lst=ed.setdefault("_add",[])
            it={"id":"A"+str(int(_tm.time()*1000)),"scene":b["scene"],"kind":b["kind"],
                "t0":float(b["t0"]),"t1":float(b.get("t1") or b["t0"])}
            for k in ("text","cn","en","orig","who"):
                if b.get(k): it[k]=b[k]
            lst.append(it); savej(EDITS,ed); self._j({"ok":True,"id":it["id"]})
        elif u=="/api/scene_del":
            push_hist(); ed=loadj(EDITS,{}); lst=ed.setdefault("_delScenes",[])
            if str(b["key"]) not in lst: lst.append(str(b["key"]))
            savej(EDITS,ed); self._j({"ok":True})
        elif u=="/api/export":
            self._j(do_export())
        elif u=="/api/prompt":
            if PROMPT_FP.exists():
                hist=BASE/"state/prompt_history"; hist.mkdir(exist_ok=True)
                import time as _tm
                (hist/("prompt_%s.md"%_tm.strftime("%Y%m%d_%H%M%S"))).write_text(PROMPT_FP.read_text(encoding="utf-8"),encoding="utf-8")
                for old in sorted(hist.glob("prompt_*.md"))[:-20]: old.unlink(missing_ok=True)
            PROMPT_FP.write_text(b["text"],encoding="utf-8"); self._j({"ok":True})
        elif u=="/api/script_import":
            if SCRIPT.get("running"): self._j({"err":"剧本正在生成，请先停止再导入"}); return
            txt=b.get("text") or ""
            if len(txt.strip())<40: self._j({"err":"导入内容为空或过短，未做任何改动"}); return
            nsc=sum(1 for l in txt.splitlines() if re.match(r'^\s*\d+\.场景：',l))
            if not nsc: self._j({"err":"没认出任何「N.场景：…」行——需导入本工作台导出的剧本txt"}); return
            import time as _tm
            name=re.sub(r'[^\w.\-]+','_',os.path.basename(b.get("name") or "导入剧本.txt"))[:60]
            safe="".join(c for c in (PR.get("name") or "movie") if c.isalnum()) or "movie"
            outdir=out_write("剧本")                             # 导入的剧本 txt 与 run 目录同层，便于整体清理
            fp=outdir/("studio_导入_%s_%s_%s"%(safe,_tm.strftime("%m%d_%H%M"),name))
            if fp.exists(): fp=outdir/("studio_导入_%s_%s_%s_%d"%(safe,_tm.strftime("%m%d_%H%M"),name,int(time.monotonic())))
            fp.write_text(txt,encoding="utf-8")
            _set_script_pointers(fp,"",clear_json=True)
            self._j({"ok":True,"file":str(fp),"scenes":nsc})
        elif u=="/api/import":
            import time as _tm
            if not (b.get("text") or "").strip(): self._j({"ok":False,"err":"上传内容为空，未生成稿件"}); return
            name=os.path.basename(b.get("name") or "导入解说稿.md")
            # 目录名必须带片名：list_drafts 按「相对路径含项目名」归属项目，否则刷新后这份稿子就查无此人
            film=re.sub(r'[/\\:*?"<>|]','',str(PR.get("name") or PR.get("film") or ""))[:40] or _cur_id() or "未命名"
            d=out_write("解说稿")/("imported_%s_%s"%(_tm.strftime("%m%d_%H%M"),film)); d.mkdir(parents=True,exist_ok=True)
            fp=d/name; k=0
            while fp.exists(): k+=1; fp=d/(Path(name).stem+"_%d"%k+Path(name).suffix)
            fp.write_text(b.get("text",""),encoding="utf-8")
            self._j({"ok":True,"path":str(fp),"film":film})
        elif u=="/api/convert":
            import time as _tm
            fp=Path(b.get("path","")).resolve()
            if not out_ok(fp,"解说稿") or not fp.is_file(): self._j({"ok":False,"err":"路径无效"}); return
            out=[]
            for l in fp.read_text(encoding="utf-8").splitlines():
                st=l.strip()
                if not st: out.append(""); continue
                if st.startswith("【场景"): out.append(st); continue
                m2=re.match(r'^【(\d+)｜(.*)$',st)
                if m2: out.append("【场景%s｜%s"%(m2.group(1),m2.group(2))); continue
                if st.startswith("【原片】"):
                    mt=re.search(r't=\s*[\d.]+\s*-\s*[\d.]+\s*s?',st)
                    tp=(re.sub(r'\s+','',mt.group(0))+' ') if mt else ''      # 转换格式时保住照抄的秒点
                    st2=((st[:mt.start()]+" "+st[mt.end():]) if mt else st).strip()
                    qs=re.findall(r'[""\u201c]([^""\u201d"]+)[""\u201d]',st2)
                    wm=re.match(r'^【原片】\s*[<＜]?\s*([^:：<>""]*?)\s*[:：]',st2)
                    wn=wm.group(1).strip() if wm else ""
                    if qs:
                        for q in qs: out.append('【原片】%s<%s: "%s">'%(tp,wn,q))
                    else: out.append(st)
                    continue
                m=re.match(r'^【场(\d+)】\s*(.*)$',st)
                if m: out.append("【场景%s｜%s】"%(m.group(1),m.group(2))); continue
                if st.startswith("解说：") or st.startswith("解说:"): out.append("解说："+st[3:].strip()); continue
                out.append("解说："+st)
            d=out_write("解说稿")/("converted_"+_tm.strftime("%m%d_%H%M")); d.mkdir(parents=True,exist_ok=True)
            q=d/(fp.stem+"_转换版.md"); q.write_text("\n".join(out)+"\n",encoding="utf-8")
            self._j({"ok":True,"path":str(q)})
        elif u=="/api/check":
            fp=Path(b.get("path","")); 
            if not out_ok(fp) or not fp.is_file(): self._j({"ok":False,"err":"路径无效"}); return
            self._j(check_draft(fp))
        elif u=="/api/use_draft":
            fp=Path(b.get("path","")).resolve()
            if not out_ok(fp) or not fp.is_file(): self._j({"ok":False,"err":"路径无效"}); return
            if not _draft_in_proj(fp): self._j({"ok":False,"err":"该稿不属于当前项目，拒绝设为合成输入"}); return
            with CTX_LOCK:
                cfg=loadj(CFG_FP,{}); cfg["draft"]=str(fp); savej(CFG_FP,cfg)
            self._j({"ok":True,"draft":str(fp),"ver":cfg.get("ver","")})
        elif u=="/api/save_draft":
            rawp=str(b.get("path") or "")
            if not rawp:            # 无稿直接编辑＝新建。目录/文件名带片名，否则 list_drafts 认不出归属，刷新就查无此人
                import time as _tm
                film=re.sub(r'[/\\:*?"<>|]','',str(PR.get("name") or PR.get("film") or ""))[:40] or _cur_id() or "未命名"
                d=out_write("解说稿")/("手动_%s_%s"%(_tm.strftime("%m%d_%H%M"),film)); d.mkdir(parents=True,exist_ok=True)
                fp=d/("解说稿_%s.md"%film)
            else:
                fp=Path(rawp).resolve()
            if not out_ok(fp,"解说稿") or not fp.is_file(): self._j({"ok":False,"err":"路径无效"}); return
            if not _draft_in_proj(fp): self._j({"ok":False,"err":"该稿不属于当前项目，拒绝写入(防跨项目覆盖)"}); return
            bk=backup_draft(fp)
            fp.write_text(b.get("text",""),encoding="utf-8")
            self._j({"ok":True,"path":str(fp),"backup":str(bk) if bk else ""})
        elif u=="/api/draft_restore":
            fp=Path(b.get("path","")).resolve(); bk=_hist_dir()/os.path.basename(b.get("backup",""))
            if not out_ok(fp,"解说稿") or not bk.is_file(): self._j({"ok":False,"err":"路径无效"}); return
            if not _draft_in_proj(fp): self._j({"ok":False,"err":"该稿不属于当前项目，拒绝恢复"}); return
            data=bk.read_text(encoding="utf-8")
            backup_draft(fp); fp.write_text(data,encoding="utf-8"); self._j({"ok":True})
        elif u=="/api/load_rows":
            import time as _tm
            try:
                _st=dict(editor.job)
                if _st.get("busy"): self._j({"ok":False,"err":"工作台任务进行中，完成后再载入"}); return
            except Exception: pass
            cfg=loadj(CFG_FP,{}); dl=list_drafts()
            dr=cfg.get("draft","")   # 载入只认"合成输入"指定的那份稿；未设定/已失效才回退目录最新，且不回写cfg
            if not dr or not Path(dr).is_file():
                dr=(dl[0]["path"] if dl else "")
            if not dr or not Path(dr).is_file(): self._j({"ok":False,"err":"还没有解说稿，请先在②生成"}); return
            if not _draft_in_proj(dr): self._j({"ok":False,"err":"合成输入稿(%s)不属于当前项目，请在②重新指定"%Path(dr).name}); return
            txt=Path(dr).read_text(encoding="utf-8",errors="replace")
            d=merged()
            SL=[]
            # 原声时间用剧本「台词单元行」的独立 t=（精确到每条对白），避免同镜头多条台词套同一粗窗→重复
            _scr_fp=PR.get("script_marked","")
            try: _scr=Path(_scr_fp).read_text(encoding="utf-8") if _scr_fp and Path(_scr_fp).is_file() else ""
            except Exception: _scr=""
            if _scr:
                # 剧本对话行按出现顺序编号＝全片唯一台词单元号 u（unit_id 是窗内局部号不能用）
                for m in re.finditer(r't=([\d.]+)-([\d.]+)-->\s*([^:：\n"“]+?)[:：]\s*["“]([^"”]+)["”]\s*(?:（([^）]*)）)?', _scr):
                    t0,t1=float(m.group(1)),float(m.group(2)); orig=m.group(4).strip(); cn=(m.group(5) or orig).strip()
                    if orig: SL.append((ne(orig),t0,t1,cn,len(SL)+1))
            if not SL:  # 兜底：退回 merged 的 line 项
                for sc in d["scenes"]:
                    for it in sc["items"]:
                        if it["kind"]=="line" and not it.get("del") and (it.get("orig") or it.get("en")):
                            SL.append((ne(it.get("orig") or it["en"]),float(it["t0"]),float(it["t1"]),(it.get("cn") or it.get("orig") or it["en"]).strip(),len(SL)+1))
            rows=[]; idx=0; unmatched=0; CUR=[0]; ts_ok=0; ts_miss=0; ts_rev=0; ts_gap=0
            GAPLOG=[]             # 每项 (块号,块内句数,[(漏抄前u,漏抄后u)...])：块内 u 不连续＝跳台词
            # 模型照抄的 t= 是权威秒点；程序只在它缺失或不可信时才退回文本匹配
            import bisect
            GRID=sorted({round(v,2) for _e in SL for v in (_e[1],_e[2])})
            def on_grid(v):
                i=bisect.bisect_left(GRID,v)
                return any(abs(GRID[j]-v)<=0.15 for j in (i-1,i) if 0<=j<len(GRID))
            def split_ts(body):
                """摘出行内 t=起-止（容忍空格与尾缀 s）；端点不在剧本秒点网格上＝不可信，退回文本匹配。"""
                m=re.search(r't=\s*([\d.]+)\s*-\s*([\d.]+)\s*s?', body)
                if not m: return None, body
                a,b=float(m.group(1)),float(m.group(2))
                rest=(body[:m.start()]+body[m.end():]).strip()
                if b<=a or not (on_grid(a) and on_grid(b)): return None, rest
                return (round(a,3),round(b,3)), rest
            def _u_at(a,b):
                # 按照抄的秒点在剧本台词表里回查全局序号 u（同一秒点多行时取第一条）
                for _e in SL:
                    if abs(_e[1]-a)<=0.05 and abs(_e[2]-b)<=0.05: return _e[4]
                for _e in SL:
                    if _e[1]-0.05<=a<=_e[2]+0.05 or _e[1]-0.05<=b<=_e[2]+0.05: return _e[4]
                return None
            def split_u(body):
                """摘出稿子里照抄的全局台词序号 u=N；没有则 None（回退按秒点/文本回查）。"""
                m=re.search(r'\bu=\s*(\d+)', body)
                if not m: return None, body
                return int(m.group(1)), (body[:m.start()]+body[m.end():]).strip()
            def _match(nq):
                # 先在游标之后找(按叙述顺序)，找不到再回退全表；判定口径统一走 profile.match_score
                for j in range(CUR[0],len(SL)):
                    e,t0,t1,cn,uu=SL[j]
                    if _pf.match_score(nq,e)>0: CUR[0]=j+1; return (t0,t1,cn,uu)
                for j,(e,t0,t1,cn,uu) in enumerate(SL):
                    if _pf.match_score(nq,e)>0: return (t0,t1,cn,uu)
                return None
            buf=[]   # 连续【原片】/【原声】缓冲：整段合并成一个原声行（一刀切），每句=字幕轨条目(带时间戳)
            SUBQ={}
            def flush_run():
                nonlocal idx,unmatched,buf,ts_rev,ts_gap
                if not buf: return
                # 切点只取「真正匹配到秒点」的句子；匹配不上的绝不伪造原片绝对时间
                hit=[x for x in buf if x[0] is not None]
                _sq=[float(x[0]) for x in hit]
                if any(_sq[i]>_sq[i+1]+0.001 for i in range(len(_sq)-1)): ts_rev+=1
                # 漏抄判据＝块内全局台词序号 u 不连续（时间间隔不可作判据，有的戏本就隔很久）。
                # 只在两句都定位到 u 时比较；u 差>1 说明中间跳过了台词单元＝该在生成侧修，程序只报不拆。
                _us=[x[4] for x in hit if x[4] is not None]
                _skips=[]
                for _i in range(len(_us)-1):
                    if _us[_i+1]-_us[_i]>1: _skips.append((_us[_i],_us[_i+1]))
                if _skips: ts_gap+=1; GAPLOG.append((idx,len(buf),_skips))
                subs=" / ".join(x[3] for x in buf)
                idx+=1
                _h=[x for x in buf if x[0] is not None]
                if _h:
                    s0=round(min(float(x[0]) for x in _h),3); s1=round(max(float(x[1]) for x in _h),3)
                    if s1<=s0: s1=round(s0+0.5,3)
                    rows.append((idx,("【原声】%.1f-%.1f %s"%(s0,s1,subs))[:150],s0,s1,("原声" if len(_h)==len(buf) else "原声?"),"【原声】"+subs[:140]))
                    if len(_h)==len(buf): SUBQ[idx]=[(round(float(x[0]),3),round(float(x[1]),3),x[3]) for x in _h]  # 只送(起,止,字幕)，u 不外传
                    unmatched+=len(buf)-len(_h)
                else:
                    rows.append((idx,("【原声】"+subs)[:150],0.0,0.0,"原声?","【原声】"+subs[:140]))
                    unmatched+=len(buf)
                buf=[]
            for ln in txt.splitlines():
                st=ln.strip()
                if not st or re.match(r'^【(?:场景?|场)?\s*\d+\s*[｜|】]',st): continue
                if st.startswith("解说：") or st.startswith("解说:"):
                    flush_run(); idx+=1; t=st[3:].strip(); rows.append((idx,t,0.0,0.0,"",t))
                elif st.startswith("【原片】") or st.startswith("【原声】"):
                    body=re.sub(r'^\*\*|\*\*$','',st.strip())
                    ts,body=split_ts(body)
                    ucopy,body=split_u(body)       # 稿子里若照抄了 u=，优先采信
                    qs=re.findall(r'["“\u201c]([^”"\u201d"]+)["”\u201c]',body) or [_pf.quote(body)]
                    for q in qs:
                        q=q.strip().strip('*').strip()
                        if not q: continue
                        if ts: hit=(ts[0],ts[1],q,ucopy if ucopy is not None else _u_at(ts[0],ts[1])); ts_ok+=1   # 照抄秒点：直接采信，u 优先照抄值
                        else:
                            _m=_match(ne(q)); ts_miss+=1
                            hit=(_m[0],_m[1],_m[2],_m[3]) if _m else None
                        buf.append((hit[0],hit[1],hit[2],q,hit[3]) if hit else (None,None,None,q,None))
                else:
                    flush_run(); idx+=1; t=st; rows.append((idx,t,0.0,0.0,"",t))
            flush_run()
            if not rows: self._j({"ok":False,"err":"解说稿解析到 0 行（需 解说：/【原片】 行格式，可在②点「⇄ 转换格式」）"}); return
            rows_fp=_pf.rows_fp()
            # 同文案重导检测：新稿逐行(idx→解说词)与磁盘现表完全一致 → 视为无改动，
            #   跳过 reload+invalidate，保住已做的 时间轴/画面匹配（此前重导同稿会整体清空=时间/音频/匹配一起没）。
            _same=False
            if rows_fp.exists():
                try:
                    _old_txt=rows_fp.read_text(encoding="utf-8")
                    _old={p[0]:(p[1] if len(p)>1 else "") for p in (l.split("\t") for l in _old_txt.splitlines()) if p and p[0].isdigit()}
                    _new={str(n):t for n,t,a,b,c,m in rows}
                    _same = bool(_old) and _old.keys()==_new.keys() and all(_old.get(k)==_new.get(k) for k in _new)
                except Exception: _same=False
            if _same:
                self._j({"ok":True,"rows":len(rows),"unchanged":True,"msg":"解说稿与现表逐行一致，未改动（已保留时间轴/画面匹配）","draft":Path(dr).name}); return
            if rows_fp.exists():
                _pf.rows_backup_fp("load_%s"%_tm.strftime("%m%d_%H%M")).parent.mkdir(parents=True,exist_ok=True); _pf.rows_backup_fp("load_%s"%_tm.strftime("%m%d_%H%M")).write_text(rows_fp.read_text(encoding="utf-8"),encoding="utf-8")
            chg_narr=[n for n,t,a,b,c,m in rows if c not in ("原声","原声?")]
            chg_orig=[n for n,t,a,b,c,m in rows if c in ("原声","原声?")]
            out=["\t".join([str(n),t,"%.3f"%a,"%.3f"%b,c,m]) for n,t,a,b,c,m in rows]
            rows_fp.write_text("\n".join(out)+"\n",encoding="utf-8")
            try:
                with editor.lock:
                    editor.reload_rows(regen=True)
                    if chg_narr or chg_orig:
                        editor.invalidate({"idx":chg_narr+chg_orig,"keep_times":chg_orig,"all":True})
            except Exception as exc:
                self._j({"ok":False,"err":"载入时间轴失败："+str(exc)[:160]},500); return
            self._j({"ok":True,"rows":len(rows),"narr":sum(1 for r_ in rows if not r_[4]),"orig":sum(1 for r_ in rows if r_[4]),"unmatched":unmatched,"ts_ok":ts_ok,"ts_miss":ts_miss,"ts_rev":ts_rev,"ts_gap":ts_gap,"gapdetail":[[n,s,[[a,b] for a,b in sk]] for n,s,sk in GAPLOG[:20]],"changed":len(rows),"draft":Path(dr).name})
        elif u=="/api/gen_model":
            # 一律走登记层：切档案 + 回写 config [narration]，两侧不会各说各话
            try:
                self._j(registry.select("narration", str(b.get("model") or "")))
            except ValueError as exc:
                self._j({"ok":False,"err":str(exc)[:200]})
        elif u=="/api/gen_params":
            cur=gen_params(); out={}
            for k,lo,hi,nm in GPR_FIELDS:
                v=cur.get(k)
                if k in b:
                    n=_pint(str(b.get(k) or "").strip(),lo,hi)
                    v="" if n is None else ("" if n<0 else str(n))
                    if n is not None and n<0:
                        self._j({"ok":False,"err":"%s 需填 %d–%d 的整数（留空＝自动）"%(nm,lo,hi)}); return
                out[k]=str(v or "")
            for lo_k,hi_k,nm in (("words_min","words_max","字数"),("blk_min","blk_max","原片段占比")):
                if out.get(lo_k) and out.get(hi_k) and int(out[lo_k])>int(out[hi_k]):
                    self._j({"ok":False,"err":"%s 的下限不能大于上限（当前 %s–%s）"%(nm,out[lo_k],out[hi_k])}); return
            savej(GENPARAMS_FP,out); self._j({"ok":True,**gen_params_active()})
        elif u=="/api/cast_model":
            try:
                self._j(registry.select("cast", str(b.get("model") or "")))
            except ValueError as exc:
                self._j({"ok":False,"err":str(exc)[:200]})
        elif u=="/api/gen_style":
            st=str(b.get("style") or "第三人称顺叙")
            if st not in GEN_STYLES: self._j({"ok":False,"err":"未知风格"}); return
            savej(GENSTYLE_FP,{"style":st}); self._j({"ok":True,"style":st})
        elif u=="/api/project_create":
            film=(b.get("film") or "").strip(); year=str(b.get("year") or "").strip(); note=(b.get("note") or "").strip()
            if not film: self._j({"ok":False,"err":"电影名称为必填项，请填写准确片名"}); return
            nm=(b.get("name") or "").strip() or film
            if not nm: self._j({"ok":False,"err":"请输入项目名或电影名称"}); return
            lst=_projects_load(); existing={x["id"] for x in lst}
            cid=_gen_cid(nm, existing); (PROJECTS/cid).mkdir(parents=True,exist_ok=True); _proj_skeleton(cid)
            savej(PROJECTS/cid/"profile.json", _profile_default(nm,film,year,note=note))
            lst.append({"id":cid,"name":nm,"film":film,"year":year,"created":int(time.time()),"src_video":""}); savej(PROJECTS/"index.json",lst)
            (PROJECTS/"current").write_text(cid,encoding="utf-8"); _pf.set_pid(cid); _resolve_ctx(); _editor_switch()
            self._j({"ok":True,"id":cid})
        elif u=="/api/project_open":
            cid=(b.get("id") or "").strip()
            if not (PROJECTS/cid/"profile.json").is_file(): self._j({"ok":False,"err":"项目不存在"}); return
            (PROJECTS/"current").write_text(cid,encoding="utf-8"); _pf.set_pid(cid); _resolve_ctx(); _editor_switch()
            self._j({"ok":True,"id":cid})
        elif u=="/api/project_order":
            # 手动拖拽排序：整表重写，避免与新建/删除并发时写坏顺序
            ids=[str(x) for x in (b.get("ids") or []) if str(x)]
            lst=_projects_load(); have=[x.get("id") for x in lst]
            if not ids or sorted(ids)!=sorted(have):
                self._j({"ok":False,"err":"顺序表与项目列表不一致，请刷新重试"}); return
            idx={x["id"]:x for x in lst}
            savej(PROJECTS/"index.json",[idx[i] for i in ids])
            self._j({"ok":True,"ids":ids})
        elif u=="/api/project_copy":
            sid=(b.get("id") or "").strip(); sp=PROJECTS/sid/"profile.json"
            if not sp.is_file(): self._j({"ok":False,"err":"源项目不存在"}); return
            import shutil as _sh
            src=json.loads(sp.read_text(encoding="utf-8"))
            nm=(b.get("name") or "").strip() or (src.get("name","")+" 副本")
            film=(b.get("film") or "").strip() or src.get("film","")
            year=str(b.get("year") or "").strip() or src.get("year","")
            note=(b.get("note") if b.get("note") is not None else src.get("note",""))
            lst=_projects_load(); existing={x["id"] for x in lst}
            cid=_gen_cid(nm, existing); (PROJECTS/cid).mkdir(parents=True,exist_ok=True); _proj_skeleton(cid)
            _clone_material(sid,cid)          # 素材按项目独立：APFS 克隆/硬链接，目录各自一份、字节不翻倍
            ssrc=PROJECTS/sid/"合成"; ddst=PROJECTS/cid/"合成"; ddst.mkdir(parents=True,exist_ok=True)
            SKIP={"audio","png","clips","成片"}   # 重媒体派生态不复制，打开后按需重算
            if ssrc.is_dir():
                for q in ssrc.iterdir():
                    if q.name in SKIP: continue
                    try:
                        if q.is_dir(): _sh.copytree(str(q), str(ddst/q.name), dirs_exist_ok=True)
                        else: _sh.copy2(str(q), str(ddst/q.name))
                    except Exception: pass
            sstate=PROJECTS/sid/"state"; dstate=PROJECTS/cid/"state"
            if sstate.is_dir():
                dstate.mkdir(parents=True,exist_ok=True)
                for q in sstate.iterdir():
                    try: _sh.copy2(str(q), str(dstate/q.name))
                    except Exception: pass
            nd=src.get("draft","")
            if nd and Path(nd).is_file():
                dp=ddst/("解说稿_"+nm+".md")
                try: _sh.copy2(nd,str(dp)); nd=str(dp)
                except Exception: pass
            prof=dict(src); prof.update({"name":nm,"film":film,"year":year,"note":note,"out_dir":"","draft":nd})
            savej(PROJECTS/cid/"profile.json", prof)
            lst.append({"id":cid,"name":nm,"film":film,"year":year,"created":int(time.time()),"src_video":src.get("src_video","")})
            savej(PROJECTS/"index.json",lst)
            (PROJECTS/"current").write_text(cid,encoding="utf-8"); _pf.set_pid(cid); _resolve_ctx(); _editor_switch()
            self._j({"ok":True,"id":cid})
        elif u=="/api/project_import":
            # 从其它部署/备份的 projects/<pid> 目录导入：整树克隆进本库、重新编号、
            # 改写 profile/state 里指向源库的绝对路径。本地工具，路径由用户显式给出。
            raw=(b.get("path") or "").strip()
            if not raw: self._j({"ok":False,"err":"请填写要导入的项目目录路径"}); return
            srcp=Path(raw).expanduser()
            rawp=str(srcp)                       # 未解析原样：profile 里多半按这个形态存
            try: srcp=srcp.resolve()
            except Exception: pass
            if not srcp.is_dir() or not (srcp/"profile.json").is_file():
                self._j({"ok":False,"err":"所选路径不是有效项目目录（缺 profile.json）"}); return
            try: src=json.loads((srcp/"profile.json").read_text(encoding="utf-8"))
            except Exception as e: self._j({"ok":False,"err":"profile.json 解析失败：%s"%e}); return
            lst=_projects_load(); existing={x["id"] for x in lst}
            nm_tmp=(src.get("name") or "").strip() or (src.get("film") or "").strip() or "untitled"
            cid=_gen_cid(nm_tmp, existing); dst=PROJECTS/cid
            if dst.exists(): self._j({"ok":False,"err":"目标项目目录已存在，请刷新后重试"}); return
            nm=(src.get("name") or "").strip() or (src.get("film") or "").strip() or cid
            _import_set(cid, pct=1, err="")
            # 先登记卡片(importing)并立即返回，克隆/改写在后台线程跑——大项目(上万文件)
            # 也能秒回、卡片先出现带进度条，不会"点了没反应"。
            lst.append({"id":cid,"name":nm,"film":(src.get("film") or "").strip() or nm,
                        "year":str(src.get("year","")),"created":int(time.time()),"src_video":""})
            savej(PROJECTS/"index.json",lst)
            _spawn(cid, _do_import, cid, srcp, dst, [x for x in (str(srcp), rawp) if x], src)
            self._j({"ok":True,"id":cid,"name":nm,"importing":True})
        elif u=="/api/project_update":
            cid=(b.get("id") or "").strip(); sp=PROJECTS/cid/"profile.json"
            if not sp.is_file(): self._j({"ok":False,"err":"项目不存在"}); return
            prof=json.loads(sp.read_text(encoding="utf-8"))
            nm=(b.get("name") or "").strip() or prof.get("name","")
            prof["name"]=nm
            for k in ("film","year","director","note"):
                if k in b: prof[k]=str(b.get(k) or "").strip()
            savej(sp,prof)
            lst=_projects_load()
            for it in lst:
                if it.get("id")==cid:
                    it["name"]=nm
                    for k in ("film","year","director","note"):
                        if k in b: it[k]=str(b.get(k) or "").strip()
            savej(PROJECTS/"index.json",lst)
            if _cur_id()==cid: _resolve_ctx()
            self._j({"ok":True,"id":cid,"name":nm})
        elif u=="/api/project_rename":
            cid=(b.get("id") or "").strip(); nm=(b.get("name") or "").strip()
            sp=PROJECTS/cid/"profile.json"
            if not (sp.is_file() and nm): self._j({"ok":False,"err":"项目不存在或名称为空"}); return
            prof=json.loads(sp.read_text(encoding="utf-8")); prof["name"]=nm; savej(sp,prof)
            lst=_projects_load()
            for it in lst:
                if it.get("id")==cid: it["name"]=nm
            savej(PROJECTS/"index.json",lst)
            self._j({"ok":True,"id":cid,"name":nm})
        elif u=="/api/project_delete":
            cid=(b.get("id") or "").strip()
            if not (PROJECTS/cid).is_dir(): self._j({"ok":False,"err":"项目不存在"}); return
            import shutil,time as _tm
            hist=Path(os.environ.get("FILM_NARRATOR_ARCHIVE") or Path.home()/".local/share/film-narrator/archive")/"项目存档"; hist.mkdir(parents=True,exist_ok=True)
            shutil.move(str(PROJECTS/cid), str(hist/(cid+"_"+_tm.strftime("%y%m%d_%H%M%S"))))
            lst=[x for x in _projects_load() if x.get("id")!=cid]; savej(PROJECTS/"index.json",lst)
            if _cur_id()==cid:
                nc=lst[0]["id"] if lst else ""; (PROJECTS/"current").write_text(nc,encoding="utf-8"); _resolve_ctx(); _editor_switch()
            self._j({"ok":True})
        elif u=="/api/gen_narrator":
            savej(GEN_NARRATOR_FP,{"name":str(b.get("narrator") or "")}); self._j({"ok":True,"narrator":gen_narrator()})
        elif u=="/api/gen_thinking":
            v=str(b.get("thinking") or "on"); v=v if v in ("on","off") else "on"
            savej(GENTHINK_FP,{"thinking":v}); self._j({"ok":True,"thinking":v})
        elif u=="/api/voice_clone":
            from film_narrator.capabilities import voice as _V
            provider=(b.get("provider") or "").strip()
            # 不替用户猜厂商：界面显示未选时这里必须拒绝，否则会拿默认厂商去克隆
            if not provider: self._j({"ok":False,"err":"请先选择克隆厂商"}); return
            if provider not in _V.PROVIDERS: self._j({"ok":False,"err":"未知克隆厂商"}); return
            key=_clone_key(provider)
            if not key: self._j({"ok":False,"err":"请先在「配音服务」配置 %s 的 API Key"%_V.PROVIDERS[provider]["name"]}); return
            if (b.get("source") or "range")=="upload":
                import base64 as _b64
                raw=(b.get("audio") or "")
                if "," in raw and raw.startswith("data:"): raw=raw.split(",",1)[1]
                try: blob=_b64.b64decode(raw)
                except Exception: self._j({"ok":False,"err":"上传音频解析失败"}); return
                suf="."+((b.get("filename") or "a.wav").rsplit(".",1)[-1] or "wav")
                ref=_wav_from_bytes(blob, suf)
                if not ref: self._j({"ok":False,"err":"上传音频转换失败（请用常见音频格式）"}); return
            else:
                s0=_srtsec(b.get("start","")); e0=_srtsec(b.get("end",""))
                if not (e0>s0>0): self._j({"ok":False,"err":"请填写有效的起/止时间段"}); return
                vp=PR.get("src_video","")
                if not (vp and Path(vp).exists()): self._j({"ok":False,"err":"未选择视频"}); return
                ref=_extract_range_audio(vp,s0,e0)
                if not ref: self._j({"ok":False,"err":"截取该时间段音频失败"}); return
            try:
                model=(b.get("model") or "").strip() or None
                vid=_V.clone(provider, key, ref, (b.get("name") or "未命名克隆"), model=model)
                self._j({"ok":True,"voice_id":vid,"provider":provider,"model":model or ""})
            except Exception as e:
                self._j({"ok":False,"err":str(e)[:160]})
        elif u=="/api/voice_synth":
            from film_narrator.capabilities import voice as _V
            provider=(b.get("provider") or "moss").strip()
            model=(b.get("model") or "").strip() or None
            vid=(b.get("voice_id") or "").strip()
            if not vid:
                ch=(b.get("character") or "").strip()
                cfg=_tts_cfg(); vid=(cfg.get("voices") or {}).get(ch,"")
                provider=(cfg.get("voice_provider") or {}).get(ch, provider)
                model=model or ((cfg.get("voice_model") or {}).get(ch) or None)
            txt=(b.get("text") or "").strip()
            if not vid: self._j({"ok":False,"err":"请先克隆音色"}); return
            if not txt: self._j({"ok":False,"err":"请输入试听文本"}); return
            key=_clone_key(provider)
            if not key: self._j({"ok":False,"err":"请先配置 %s 的 API Key"%provider}); return
            try:
                data=_V.synth(provider, key, vid, txt, model=model)
                import base64
                self._j({"ok":True,"audio":"data:audio/mpeg;base64,"+base64.b64encode(data).decode()})
            except Exception as e:
                self._j({"ok":False,"err":str(e)[:160]})
        elif u=="/api/voice_register":
            nm=(b.get("name") or "").strip(); vid=(b.get("voice_id") or "").strip()
            provider=(b.get("provider") or "moss").strip()
            if not nm: self._j({"ok":False,"err":"请先给音色命名"}); return
            if not vid: self._j({"ok":False,"err":"请先克隆音色"}); return
            model=(b.get("model") or "").strip()
            cfg=_tts_cfg(); cfg.setdefault("voices",{})[nm]=vid
            cfg.setdefault("voice_provider",{})[nm]=provider
            cfg.setdefault("voice_model",{})[nm]=model; savej(TTS_CFG,cfg)
            self._j({"ok":True,"name":nm,"voice_id":vid,"provider":provider,"model":model})
        elif u=="/api/voice_preview":
            s0=_srtsec(b.get("start","")); e0=_srtsec(b.get("end",""))
            if not (e0>s0>0): self._j({"ok":False,"err":"请填写有效的起/止时间段"}); return
            vp=PR.get("src_video","")
            if not (vp and Path(vp).exists()): self._j({"ok":False,"err":"未选择视频"}); return
            ref=_extract_range_audio(vp,s0,e0)
            if not ref: self._j({"ok":False,"err":"截取该时间段音频失败"}); return
            import base64
            self._j({"ok":True,"audio":"data:audio/wav;base64,"+base64.b64encode(Path(ref).read_bytes()).decode()})
        elif u=="/api/gen":
            if GEN["running"]: self._j({"ok":False,"err":"running"}); return
            f=newest_final()
            if not f: do_export(); f=newest_final()
            custom=_text_profile("narration")
            model=custom.get("model") or ""
            k=custom.get("key") or ""
            if not (model and k):
                self._j({"ok":False,"err":"未配置可用的解说稿模型，请编辑 ~/.film-narrator/narration.json 后重开创作台"}); return
            gen_env=dict(os.environ)
            gen_env.update(NARRATION_API_BASE=custom["base"],NARRATION_API_KEY=k)
            import subprocess,time as _tm
            outdir=out_write("解说稿")/("studio_"+_tm.strftime("%m%d_%H%M"))
            stl=gen_style(); pf=str(GEN_STYLES.get(stl, ROOT/"src/film_narrator/narration/prompts/第三人称顺叙.md"))
            _ov=(_fp_lock_header() if stl=="第一人称" else "")+gen_override_block()
            if _ov:
                tmp=BASE/"state"/("gen_prompt_%s_%s.md"%(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]","",stl),time.strftime("%y%m%d_%H%M%S")))
                tmp.write_text(Path(pf).read_text(encoding="utf-8")+_ov,encoding="utf-8"); pf=str(tmp)

            cmd=[sys.executable,str(ROOT/"src/film_narrator/narration/generate.py"),"--movie",(PR.get("film") or PR["name"]),"--input",str(f),"--out-dir",str(outdir),"--model",model,"--prompt",pf,"--thinking",gen_thinking()]
            def run():
                global GENPROC
                try:
                    pr=subprocess.Popen(cmd,cwd=str(ROOT),env=gen_env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                                        text=True,bufsize=1,encoding="utf-8",errors="replace",start_new_session=True)
                    GENPROC=pr; buf=[]
                    for ln in pr.stdout:
                        ln=(ln or "").rstrip("\n")
                        if not ln: continue
                        buf.append(ln); GEN["log"]="\n".join(buf[-200:])
                    pr.wait()
                    GEN["done"]=(pr.returncode==0)
                    if pr.returncode!=0:
                        GEN["log"]=("✗ 已停止\n" if GEN.get("stopped") else "✗ 生成失败(退出码%s)\n"%pr.returncode)+GEN["log"]
                except Exception as e: GEN["log"]="✗ "+str(e)
                finally: GEN["running"]=False; GENPROC=None
            GEN.update(running=True,done=False,stopped=False,log="",out=str(outdir))
            _TH.Thread(target=run,daemon=True).start()
            self._j({"ok":True,"out":str(outdir)})
        elif u=="/api/gen_stop":
            global GENPROC
            GEN["stopped"]=True
            try:
                if GENPROC and GENPROC.poll() is None: tasks.stop_tree(GENPROC.pid)
            except Exception: pass
            self._j({"ok":True})
        elif u=="/api/undo":
            if HIST:
                savej(EDITS,HIST.pop()); self._j({"ok":True,"left":len(HIST)})
            else: self._j({"ok":False})
        else: self._j({"err":"404"},404)
class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """浏览器中途断开是常态（刷新、取消、keep-alive 回收），不是故障。
           这类 traceback 实测在一份日志里出现过 1800+ 次，会把真正的错误埋掉。"""
        exc=sys.exc_info()[1]
        if isinstance(exc,(ConnectionResetError,BrokenPipeError,TimeoutError)): return
        if isinstance(exc,OSError) and getattr(exc,"errno",None) in (errno.EINVAL,errno.EBADF,errno.EPIPE,errno.ECONNRESET,errno.ECONNABORTED):
            return
        traceback.print_exc()

    """HTTPServer.server_bind 会对监听地址做 getfqdn 反查；部分 macOS 网络下对
       0.0.0.0 的反查需等待 DNS 超时（可达 30s+），导致容器模式启动期间端口无法连接。
       跳过反查，直接填 server_name/server_port。"""
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

if __name__=="__main__":
    port=int(sys.argv[1]) if len(sys.argv)>1 else 8800
    if os.environ.get("FILM_NARRATOR_SKIP_CHECK")!="1":
        from film_narrator.environment import preflight
        _blocking,_warn=preflight()
        for _w in _warn: print("⚠ "+_w)
        if _blocking:
            print("启动前检查未通过，以下必需项缺失：")
            for _m in _blocking: print("  ✗ "+_m)
            print("\n请补齐后重试；确认要在不完整环境下启动可设 FILM_NARRATOR_SKIP_CHECK=1。")
            raise SystemExit(1)
    print("创作台: http://localhost:%d"%port)
    # 启动即探测分镜/抽帧子进程真正用的解释器，缺依赖当场报警——否则子进程会在
    # import 阶段静默崩掉，界面上只见"点了没反应"（261219 launchd 未 bootstrap 的故障根因）。
    _probe = _rt.probe_interpreter(_EXTRACT_PY)
    if _probe.get("ok"):
        print("流水线解释器: %s（%s · Python %s）" % (
            _probe.get("exe"), PIPELINE_PY_SRC or "当前进程解释器",
            _probe.get("python_version", "?")))
    else:
        miss = "、".join(_probe.get("missing") or []) or (_probe.get("error") or "未知")
        print("⚠ 流水线解释器缺少依赖（分镜/抽帧/合成会失败）：%s" % miss)
        print("  当前解析：%s（%s）" % (_EXTRACT_PY, PIPELINE_PY_SRC or "当前进程解释器"))
        print("  修复：在仓库 .venv 里执行 pip install -e '.[pipeline]'，"
              "或用 FILM_NARRATOR_PYTHON 指定带 numpy/opencv-python/av/scenedetect 的解释器。")
    # 启动即把旧档案/旧写法收进 config 的模型清单，此后只有一份存储。
    try:
        _st = registry.sync_all()
        _bad = {k: v["err"] for k, v in _st.items() if v.get("err")}
        for _t, _i in _st.items():
            if not _i.get("err"):
                print("模型登记 %-9s 生效=%s 可选=%d" % (_t, _i.get("active") or "-", len(_i.get("models") or [])))
        for _t, _e in _bad.items():
            print("⚠ 模型登记 %s 未对齐：%s" % (_t, _e))
    except Exception as _exc:
        print("⚠ 模型登记对齐失败:", str(_exc)[:120])
    editor.initialize()
    tok=_auth_init()
    host="0.0.0.0" if os.getenv("FILM_NARRATOR_CONTAINER")=="1" else "127.0.0.1"
    if AUTH_ENABLED:
        _src="FILM_NARRATOR_TOKEN 环境变量" if (os.getenv("FILM_NARRATOR_TOKEN") or "").strip() else "容器模式自动生成"
        print("访问鉴权已启用（口令来源：%s）"%_src)
        print("  浏览器请打开一次： http://localhost:%d/?token=%s  （打开后浏览器记住口令）"%(port,tok))
        print("  API 调用请携带：   Authorization: Bearer <口令>；/healthz 豁免。")
    _Server((host,port),H).serve_forever()
