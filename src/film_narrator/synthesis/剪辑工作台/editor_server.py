#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""解说剪辑工作台：表格化 序号/解说词/音频/开始/结束/视频片段，逐条或批量操作，一键渲染成片。
   启动: python3 editor_server.py [端口=8765]  →  http://localhost:8765
   数据: 项目 projects/<id>/合成/{工程,音频,画面,字幕图,历史,报告}；成片: profile.out_dir（默认 projects/<id>/产物/成片）；无项目时回落本目录旧布局"""
import json,re,os,sys,threading,subprocess,hashlib,wave,asyncio,urllib.parse,pathlib
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
try:
    import edge_tts
except ImportError:
    edge_tts=None
BASE=Path(__file__).resolve().parent
def _repo_root():
    for _a in [Path(__file__).resolve(), *Path(__file__).resolve().parents]:
        if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): return _a
    raise SystemExit("找不到 film-narrator 仓库根")
ROOT=_repo_root(); GEN=ROOT/"src/film_narrator/synthesis"
import sys as _sp; _sp.path.insert(0,str(ROOT/"src"))
MATCH_PROMPT_FP=GEN/"提示词"/"match_table.md"   # 匹配提示词唯一真源（含 {{SCRIPT}}/{{DRAFT}} 占位）
PINNED=(os.environ.get("VZB_PROJECT") or "").strip()   # 网关拉起的钉死 worker：只服务本项目，use_project 不再切项目
sys.path.insert(0,str(ROOT))
try:
    import keysrc
except Exception:
    keysrc=None
import sys as _ps;_ps.path.insert(0,str(GEN/"脚本"))
import profile as _pf
from film_narrator.services import timeline as _ops
from film_narrator.capabilities import media as _mp
import glob as _glob
try:
    import qc_flash as _qf
except Exception:
    _qf=None
BG_DEF=0.0    # 解说底下原片音量的全局默认(0~1)：行内留空取此值，0=静音(旧行为)；工具栏可改并持久化到 profile.bg_def
def _paths():
    global PR,AUD,PNG,CLIPS,OUT,PREVIEW,ROWS,UND,RED,SRC,SRT_FP,VOICE,RATE,GAP,FILM_END,VOICE_SEL,MATCH_MODEL_FP,SESS_FP,BG_DEF
    # A方案：把本项目钉进 VZB_PROJECT，之后所有 _pf.* 路径解析固定指向它，
    # 不受别的标签页改写 projects/current 影响（editor 单项目内存态，切项目走 use_project 重载再重钉）
    # 从 current 文件取“目标项目”(可切换)，再钉进 env；任务运行期 env 固定=不被别的标签页改写
    try: _pid=(_pf.ROOT/"projects"/"current").read_text(encoding="utf-8").strip()
    except Exception: _pid=""
    if _pid and not os.environ.get("VZB_PROJECT"): os.environ["VZB_PROJECT"]=_pid   # 钉死 worker 已带 VZB_PROJECT，绝不用 current 覆盖
    PR=_pf.load(); _pf.ensure_dirs()
    AUD=_pf.audio_dir(); PNG=_pf.png_dir(); CLIPS=_pf.clips_dir(); PREVIEW=_pf.mid_dir()
    OUT=pathlib.Path(_pf.out_dir()); ROWS=_pf.rows_fp(); UND=_pf.undo_dir(); RED=_pf.redo_dir()
    VOICE_SEL=_pf.voice_sel_fp(); MATCH_MODEL_FP=_pf.matching_model_fp(); SESS_FP=_pf.match_session_fp()
    SRC=PR["src_video"]
    VOICE=PR["voice"]; RATE=PR["rate"]; GAP=PR.get("gap",0.08); FILM_END=float(PR["film_end"])
    try: BG_DEF=max(0.0,min(1.0,float(PR.get("bg_def",BG_DEF))))
    except Exception: pass
    # SRT 解析优先级：profile.srt → 本项目 material.json 的 srt → 本项目 素材/字幕/*.srt → 旧全局目录
    SRT_FP=PR.get("srt") or ""
    if not SRT_FP or not pathlib.Path(SRT_FP).is_file():
        try:
            _mat=_pf.ROOT/"projects"/_pf.active_id()/"state"/"material.json"
            SRT_FP=(json.loads(_mat.read_text(encoding="utf-8")).get("srt","") if _mat.is_file() else "")
        except Exception: SRT_FP=""
    if not SRT_FP or not pathlib.Path(SRT_FP).is_file():
        _g=_glob.glob(str(_pf.ROOT/"projects"/_pf.active_id()/"素材/字幕/*.srt"))
        SRT_FP=(_g[0] if _g else "")
    if not SRT_FP or not pathlib.Path(SRT_FP).is_file():
        SRT_FP=((_glob.glob(str(ROOT/"input/OCR字幕/*_发声秒.srt")) or _glob.glob(str(ROOT/"input/OCR字幕/*.srt")) or [""])[0])
    for d in (AUD,PNG,CLIPS,OUT,PREVIEW,UND,RED): pathlib.Path(d).mkdir(parents=True,exist_ok=True)
try: _paths()
except Exception as _e: print("[startup] _paths 失败:", str(_e)[:120])
CUES=[]
def load_cues():
    global CUES; CUES=[]
    if not SRT_FP or not pathlib.Path(SRT_FP).exists(): return
    _txt=pathlib.Path(SRT_FP).read_text(encoding="utf-8")
    for blk in re.split(r"\n\s*\n",_txt):
        m=re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)",blk)
        if not m: continue
        g=list(map(int,m.groups()))
        s=g[0]*3600+g[1]*60+g[2]+g[3]/1000; e=g[4]*3600+g[5]*60+g[6]+g[7]/1000
        lines=[l.strip() for l in blk.splitlines() if l.strip() and "-->" not in l and not l.strip().isdigit()]
        if lines:
            tt=" ".join(lines).strip()
            # 旧实现用 ^(.*?)(?=[A-Za-z]) 把字幕在第一个英文字母处砍断，含英文歌名/人名/双语的行被截残
            # （如「○○「Birdy」○○○○」→只剩「○○「」。改为保留整行，仅去掉行首可能的"说话人:"前缀。
            tt=re.sub(r"^\s*[^:：\n""]{1,12}[:：]\s*","",tt) if re.match(r"^\s*[^:：\n""]{1,12}[:：]",tt) else tt
            if tt: CUES.append((s,e,tt))
def cues_for(st,en):
    return [(max(s,st),min(e,en),t) for (s,e,t) in CUES if e>=st and s<=en]
load_cues()

# ── 配音音色选择：旁白(edge_tts) / 克隆(MOSS) ──
TTS_CFG=ROOT/"src/film_narrator/studio"/"state"/"tts_config.json"
def _vj(fp,d):
    try: return json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception: return d
def _vs(fp,x):
    Path(fp).write_text(json.dumps(x,ensure_ascii=False,indent=1),encoding="utf-8")
def _moss_cfg():
    c=_vj(TTS_CFG,{}); return c.get("MOSS_API_KEY",""), c.get("MOSS_TTS_MODEL","moss-tts-2.0-flash-preview"), c.get("MOSS_BASE","https://api.mosi.cn/v1"), (c.get("voices") or {})
def voice_sel(): return _vj(VOICE_SEL,{"mode":"edge"})
def _voice_tag():
    v=voice_sel(); m=v.get("mode","edge")
    if m=="moss":  return "moss:"+str(v.get("voice_id",""))
    if m=="baidu": return "baidu:"+str(v.get("voice_id",""))
    return "edge:"+VOICE
def _moss_synth(text, voice_id):
    import urllib.request
    key,model,base,_=_moss_cfg()
    if not key: raise RuntimeError("未配置 MOSS_API_KEY")
    bd=json.dumps({"model":model,"input":text,"voice_id":voice_id,"response_format":"mp3","delivery_method":"url"}).encode()
    req=urllib.request.Request(base+"/audio/speech",data=bd,headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    r=json.loads(urllib.request.urlopen(req,timeout=120).read())
    url=r.get("url") or (r.get("data") or {}).get("url")
    if not url: raise RuntimeError("MOSS 未返回音频 url")
    with urllib.request.urlopen(url,timeout=60) as resp: return resp.read()

# ── 百度语音合成（大模型/臻品音色）mode=baidu ──
_BD_TOK={"tok":"","t":0.0}
def _baidu_cfg():
    c=_vj(TTS_CFG,{}); return (c.get("BAIDU_API_KEY","") or os.getenv("BAIDU_API_KEY",""),
                               c.get("BAIDU_SECRET_KEY","") or os.getenv("BAIDU_SECRET_KEY",""),
                               (c.get("baidu_voices") or {}))
def _baidu_token():
    import urllib.request,time
    key,secret,_=_baidu_cfg()
    if not (key and secret): raise RuntimeError("未配置百度 BAIDU_API_KEY/SECRET_KEY")
    now=time.time()
    if _BD_TOK["tok"] and now-_BD_TOK["t"]<25*3600: return _BD_TOK["tok"]
    u="https://aip.baidubce.com/oauth/2.0/token?grant_type=client_credentials&client_id=%s&client_secret=%s"%(urllib.parse.quote(key),urllib.parse.quote(secret))
    r=json.loads(urllib.request.urlopen(u,timeout=30).read())
    tok=r.get("access_token","")
    if not tok: raise RuntimeError("百度取token失败:"+str(r)[:80])
    _BD_TOK["tok"]=tok; _BD_TOK["t"]=now; return tok
def _baidu_spd(rate):
    try: pct=int(re.sub(r"[^0-9+-]","",(rate or "")) or 0)
    except Exception: pct=0
    return max(0,min(9,5+round(pct/20.0)))
def _baidu_synth(text,per,spd=None):
    import urllib.request
    tok=_baidu_token()
    spd=_baidu_spd(spd) if spd else _baidu_spd(RATE)
    q=urllib.parse.urlencode({"tex":text,"tok":tok,"cuid":"studio","ctp":1,"lan":"zh",
                              "spd":spd,"pit":5,"vol":5,"per":str(per),"aue":3})
    with urllib.request.urlopen("https://tsn.baidu.com/text2audio?"+q,timeout=120) as resp:
        data=resp.read()
    if data[:1]==b"{":
        try: j=json.loads(data); raise RuntimeError("百度TTS错误%s:%s"%(j.get("err_no"),j.get("err_msg")))
        except json.JSONDecodeError: pass
    return data

PREVIEW_TXT="马尔科姆是费城有名的儿童心理医生，这些年来，他帮助了无数的儿童，还因此获得了政府颁发的奖状，妻子安娜也对丈夫的成绩感到骄傲"
def _apply_rate(r):
    global RATE
    if re.match(r"^[+-]\d{1,6}%$",r or ""): RATE=r; return True
    return False
def _preview_fixed_fp(mode,voice_id,spd):
    """固定台词试听：按 音色+语速 缓存，只合成一次，之后直接复用。"""
    tag=("edge:"+VOICE) if (mode=="edge" or not mode) else (mode+":"+(voice_id or ""))
    fp=_pf.audio_dir()/("试听_%s.mp3"%h(tag+"|"+(spd or "")))     # 试听缓存归 合成/音频/
    if fp.exists() and fp.stat().st_size>500: return fp
    if mode=="baidu" and voice_id:
        fp.write_bytes(_baidu_synth(PREVIEW_TXT,voice_id,spd))
    elif mode=="moss" and voice_id:
        fp.write_bytes(_moss_synth(PREVIEW_TXT,voice_id))
    else:
        if edge_tts is None: raise RuntimeError("edge_tts 未安装")
        asyncio.run(edge_tts.Communicate(PREVIEW_TXT,VOICE,rate=(spd or RATE)).save(str(fp)))
    if not fp.exists() or fp.stat().st_size<500: raise RuntimeError("试听合成失败")
    return fp
FONT="/Applications/Microsoft Word.app/Contents/Resources/DFonts/msyh.ttc"
if not __import__("os").path.isfile(FONT): FONT="/System/Library/Fonts/Hiragino Sans GB.ttc"
CAPBAND=150   # 字幕带高度：贴在画面下方、额外加高，不计入画面比例
VF="scale=1920:-2,pad=1920:ih+%d:0:0,setsar=1,fps=30"%CAPBAND
def html_hash():
    return hashlib.md5(HTML.encode()).hexdigest()[:8]
_SRCWH={}
def _src_wh():
    if SRC in _SRCWH: return _SRCWH[SRC]
    wh=_mp.src_wh(SRC)   # 去重：ffprobe 唯一真源在 media_probe
    _SRCWH[SRC]=wh; return wh
_SRCFPS={}
def _src_fps():
    if SRC in _SRCFPS: return _SRCFPS[SRC]
    f=_mp.src_fps(SRC)   # 去重：ffprobe 唯一真源在 media_probe
    _SRCFPS[SRC]=f; return f
def head_guard():
    # 头保护量：委托 timeline_ops.head_guard（唯一真源）；按源帧距退让≥3.5帧，防上一镜首帧闪。
    return _ops.head_guard(_src_fps())
def head_st(r):
    # 原声行 start=精确台词时点(未经剧本t取整)，沿用旧0.05半帧，避免削掉说话起音；
    # 解说行 start 来自剧本 t（含ts偏早+落盘截断），用帧自适应头保护防上一镜首帧闪。
    hg=0.05 if _is_orig(r) else head_guard()
    return round(float(r["start"])+hg,3)
def def_crop():
    """默认裁剪框＝原视频尺寸（满帧 0,0,1080,606，即源片整帧、不强制任何比例）。
       16:9/9:16 等只是「匹配片段」列头选择器里的可选约束，默认不套用。"""
    return (0,0,1080,606)

def box_px(r):
    # 框存于 1080x606 虚拟空间，对应源片整帧（缩略图按原片比例完整显示，不再裁左右）
    W,H=float(_src_wh()[0]),float(_src_wh()[1])
    cx=float(r.get("cx",0)); cy=float(r.get("cy",0)); cw=float(r.get("cw",1080)); ch=float(r.get("ch",606))
    X=cx/1080.0*W; Y=cy/606.0*H; CW=cw/1080.0*W; CH=ch/606.0*H
    X=max(0.0,min(X,W-2)); Y=max(0.0,min(Y,H-2))
    CW=max(2.0,min(CW,W-X)); CH=max(2.0,min(CH,H-Y))
    return int(round(X)),int(round(Y)),int(round(CW)),int(round(CH))

def pic_h(r):
    X,Y,CW,CH=box_px(r)
    return max(2,int(round(1920.0*CH/max(1,CW)/2))*2)   # 画面按裁剪比例铺满1920宽时的自然高
def vf_for(r):
    X,Y,CW,CH=box_px(r); ph=pic_h(r)
    # 画面铺满(不缩、不letterbox) + 下方额外一条字幕带
    return "crop=%d:%d:%d:%d,scale=1920:%d,pad=1920:%d:0:0,setsar=1,fps=30"%(CW,CH,X,Y,ph,ph+CAPBAND)
job={"busy":False,"done":0,"total":0,"msg":"","phase":"","stop":False,"stopped":False,"kind":""}
STOP={"v":False}
L=[]  # rows: dict idx,text,start,end,note
lock=threading.RLock()
_TLS=threading.local()        # 线程局部：记录当前接口 + 进入时的时间快照，供 save() 审计清零源头
def _time_map():
    return {r.get("cid",r.get("idx")):round(float(r.get("start") or 0),3) for r in L}
def api_enter(u,body):
    try:
        _TLS.u=u; _TLS.b=body; _TLS.snap=_time_map()
    except Exception: pass
def audit_zeroed(newmap):
    # 返回"进接口时有时间、save 时被清零"的行 (key,旧->新)；无快照/后台线程返回 []
    try:
        old=getattr(_TLS,"snap",None)
        if not old: return []
        out=[]
        for k,nv in newmap.items():
            ov=old.get(k)
            if ov and ov>0.05 and (nv is None or nv<=0.05):
                out.append((k,ov,nv))
        return out[:12]
    except Exception: return []

def h(t): return hashlib.md5(t.encode()).hexdigest()[:12]
def wav_of(t): return AUD/("F_%s_%s.wav"%(h(t),h(_voice_tag())))
def mp3_of(t): return AUD/("F_%s_%s.mp3"%(h(t),h(_voice_tag())))
def adur(t):
    p=wav_of(t)
    if p.exists():
        try:
            with wave.open(str(p)) as w: return w.getnframes()/w.getframerate()
        except Exception: pass
    return None
def load():
    global L
    if ROWS.exists():
        _raw=ROWS.read_text(encoding="utf-8")
        # 读自愈：磁盘表若无任何"有时间"的行(全清零坏表) → 从快照恢复并回写，绝不服务空/坏表
        if _rowcount(_raw)>=5 and _txt_timed(_raw)*10 < _rowcount(_raw) and _txt_timed(_raw)<10:
            rec=_recover_rows()
            if rec:
                t,src=rec
                try:
                    BAD=UND.parent/"坏档"; BAD.mkdir(parents=True,exist_ok=True)
                    import time as _t
                    (BAD/("diskzero_%d.tsv"%int(_t.time()*1000))).write_text(_raw,encoding="utf-8")
                    ROWS.write_text(t,encoding="utf-8")
                    print("[load-自愈] 磁盘表时间全零，已从 %s 恢复并回写"%src)
                    _raw=t
                except Exception as e: print("[load-自愈] 异常:",str(e)[:120])
            else:
                # 仅当内存已有数据时才"保留不覆盖"(防误清零的坏盘盖掉好内存);
                # 内存为空时,磁盘全零表=刚载入的新草稿(时间待音频生成),应照常载入。
                if L:
                    print("[load-自愈] 磁盘表全零且无可恢复快照，保留内存现状不覆盖")
                    return
                print("[load-自愈] 内存为空，直接载入磁盘全零表(新草稿正常态)")
        L=_ops.parse_rows(_raw)   # 去重：rows.tsv 解析唯一真源在 timeline_ops
    else: seed()
def seed():
    global L
    src=_pf.anchors_fp(PR["ver"]); notes={}
    tsv=_pf.report_fp(PR["ver"])
    if tsv.exists():
        for ln in tsv.read_text(encoding="utf-8").splitlines()[1:]:
            p=ln.split("\t")
            if len(p)>=9: notes[int(p[0])]=(p[6][:6]+";"+p[8][:10]).strip(";")
    L=[]
    for i,ln in enumerate(src.read_text(encoding="utf-8").splitlines(),1):
        m=re.match(r'【t:([\d.]+)\|d:([\d.]+)(?:\|f:1)?(?:\|r:1)?】(.*)',ln)
        if not m: continue
        t=float(m.group(1))+0.2; d=float(m.group(2))
        L.append({"idx":i,"cid":i,"text":m.group(3),"start":round(t,3),"end":round(t+d,3),"note":notes.get(i,""),"mtxt":m.group(3)})
    save()
def renum():
    global SUBS,SUBWIN
    # SUBS/SUBWIN 以 idx 为键 → 重排后必须按「旧idx→新位置」的同一置换搬移，
    # 否则 insert/delete 之后逐句字幕条目会集体错位挂到相邻行上（双击看到的时间戳漂移）。
    _old=[r["idx"] for r in L]                       # 改号前的旧 idx，顺序即行序
    for k,r in enumerate(L,1): r["idx"]=k
    global MANUAL
    _s={};_w={};_m=set()
    for _i,_oi in enumerate(_old,1):
        if _oi in SUBS: _s[_i]=SUBS[_oi]
        if _oi in SUBWIN: _w[_i]=SUBWIN[_oi]
        if _oi in MANUAL: _m.add(_i)
    SUBS.clear(); SUBS.update(_s); SUBWIN.clear(); SUBWIN.update(_w); MANUAL.clear(); MANUAL.update(_m)
def snapshot():
    if ROWS.exists():
        import time as _t
        fs=sorted(UND.glob("*.tsv"))
        if len(fs)>=80:
            for x in fs[:len(fs)-79]: x.unlink()
        (UND/("%013d.tsv"%int(_t.time()*1000))).write_text(ROWS.read_text(encoding="utf-8"),encoding="utf-8")
def _push(d):
    if ROWS.exists():
        import time as _t
        fs=sorted(d.glob("*.tsv"))
        if len(fs)>=80:
            for x in fs[:len(fs)-79]: x.unlink()
        (d/("%013d.tsv"%int(_t.time()*1000))).write_text(ROWS.read_text(encoding="utf-8"),encoding="utf-8")
def pop_undo():
    fs=sorted(UND.glob("*.tsv"))
    if not fs: return False
    _push(RED)
    ROWS.write_text(fs[-1].read_text(encoding="utf-8"),encoding="utf-8"); fs[-1].unlink(); return True
def pop_redo():
    fs=sorted(RED.glob("*.tsv"))
    if not fs: return False
    _push(UND)
    ROWS.write_text(fs[-1].read_text(encoding="utf-8"),encoding="utf-8"); fs[-1].unlink(); return True
def _rowcount(txt):
    return sum(1 for l in txt.splitlines() if l.split("\t")[0].isdigit() if l.strip())
def _txt_timed(txt):
    # txt(表格) 中 end>0 的行数（判定是否为"时间被清零"的坏表）
    n=0
    for ln in txt.splitlines():
        p=ln.split("\t")
        if len(p)>=4 and p[0].isdigit():
            try:
                if float(p[3])>0: n+=1
            except Exception: pass
    return n
def _recover_rows():
    # 从 撤销快照 / rows_backup_load 里找最新一份"行号能对上、且时间正常"的表；找不到返回 None
    import glob as _g,os as _os
    cur=ROWS.read_text(encoding="utf-8") if ROWS.exists() else ""
    want=[p[0] for p in (l.split("\t") for l in cur.splitlines()) if p and p[0].isdigit()] if cur else []
    cands=[]
    for pat in [str(UND/"*.tsv"), str(UND.parent/"rows_backup_load_*.tsv")]:
        cands+= _g.glob(pat)
    for f in sorted(cands, key=lambda x:int(_os.path.basename(x).split('.')[0]) if _os.path.basename(x).split('.')[0].isdigit() else 0, reverse=True):
        try:
            t=pathlib.Path(f).read_text(encoding="utf-8")
        except Exception: continue
        if _txt_timed(t)==0: continue
        ids=[p[0] for p in (l.split("\t") for l in t.splitlines()) if p and p[0].isdigit()]
        if want and ids!=want: continue        # 行号序列一致才谈恢复（防跨项目/不同版本错配）
        # 文案一致率≥90% 才恢复：时间被意外清零的事故里文字不变；若刚重导了新文案(行号恰好相同)则文字不同，不应回滚
        cur_t={p[0]:(p[1] if len(p)>1 else "") for p in (l.split("\t") for l in cur.splitlines()) if p and p[0].isdigit()}
        snap_t={p[0]:(p[1] if len(p)>1 else "") for p in (l.split("\t") for l in t.splitlines()) if p and p[0].isdigit()}
        same=sum(1 for k in cur_t if snap_t.get(k)==cur_t[k])
        if cur_t and same*10 < len(cur_t)*9: continue
        return t,f
    return None

def save():
    txt="\n".join("%d\t%s\t%.3f\t%.3f\t%s\t%s\t%d\t%s\t%s\t%s\t%s"%(r["idx"],r["text"],r["start"],r["end"],r["note"],r.get("mtxt",r["text"]),r.get("cid",r["idx"]),r.get("speed",""),("%.4f"%r["_snapf"]) if r.get("_snapf") else "",("%d,%d,%d,%d"%(r.get("cx",0),r.get("cy",0),r.get("cw",1080),r.get("ch",606)) if (r.get("cx",0),r.get("cy",0),r.get("cw",1080),r.get("ch",606))!=(0,0,1080,606) else ""),("%g"%r["bgv"]) if isinstance(r.get("bgv"),(int,float)) else "") for r in L)+"\n"
    with lock:
        if ROWS.exists() and ROWS.read_text(encoding="utf-8")==txt: return
        # 护栏：磁盘现有好表(有时间行)→新表时间骤降>50% 或全清零，视为洗表事故，拒写+留证
        if ROWS.exists():
            disk=ROWS.read_text(encoding="utf-8"); dt=_txt_timed(disk)
            # 事故签名=行没少、时间没了；正常删行(行数<80%)与合法重导(invalidate)不受影响
            _uu=getattr(_TLS,"u","")
            if dt>0 and _rowcount(txt)>=_rowcount(disk)*0.8 and _txt_timed(txt)*2 < dt and _uu!="/api/invalidate":
                try:
                    BAD=UND.parent/"坏档"; BAD.mkdir(parents=True,exist_ok=True)
                    import time as _t
                    (BAD/("reject_%d.tsv"%int(_t.time()*1000))).write_text(txt,encoding="utf-8")
                    _u=getattr(_TLS,"u","(未标记)"); _b=getattr(_TLS,"b",None)
                    print("[save-护栏] 拒绝写表：有时间行 %d→%d（骤降），来源接口=%s body=%s，已存坏档"%(
                        dt,_txt_timed(txt),_u,(json.dumps(_b,ensure_ascii=False)[:200] if _b is not None else "")),flush=True)
                except Exception as e: print("[save-护栏] 异常:",str(e)[:120])
                return
        snapshot()
        for x in RED.glob("*.tsv"): x.unlink()
        ROWS.write_text(txt,encoding="utf-8")
        try:
            u=getattr(_TLS,"u","")
            z=audit_zeroed(_time_map())
            if z:
                b=getattr(_TLS,"b",None)
                print("[save-审计] 接口 %s 使 %d 行时间清零 keys=%s body=%s"%(
                    u or "(未标记)",len(z),
                    ",".join("%s:%.2f->%.2f"%(k,ov,nv) for k,ov,nv in z),
                    (json.dumps(b,ensure_ascii=False)[:200] if b is not None else "")),flush=True)
            else:
                print("[save] rows=%d timed=%d via=%s"%(len(L),_txt_timed(txt),u or "(后台线程)"),flush=True)
        except Exception: pass

def _mp3_ok(fp):
    try: return fp.exists() and fp.stat().st_size>300
    except Exception: return False
def _mp3_valid(fp):
    # 微软/远端限流时会回半截流：体积够但解码失败。用 ffmpeg 全量解码校验（ffprobe 不支持 -f null 输出）
    try:
        r=subprocess.run(["ffmpeg","-v","error","-i",str(fp),"-f","null","-"],capture_output=True,timeout=30)
        return r.returncode==0
    except Exception: return False
def tts_trim(text):
    mp3=mp3_of(text); wav=wav_of(text)
    if wav.exists():
        try:
            with wave.open(str(wav)) as w:
                if w.getnframes()>1000: return wav
        except Exception: pass
        wav.unlink(missing_ok=True); mp3.unlink(missing_ok=True)
    if mp3.exists() and not _mp3_ok(mp3):
        mp3.unlink(missing_ok=True)   # 自愈：清理上次中断留下的0字节/半截毒文件，否则永远"配音无产物"
    if not mp3.exists():
        v=voice_sel(); err=None
        if v.get("mode")=="baidu" and v.get("voice_id"):
            per=v["voice_id"]
            for a in range(3):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    data=_baidu_synth(text,per)
                    if len(data)>300:
                        mp3.write_bytes(data)
                        if _mp3_valid(mp3): err=None; break
                        err=RuntimeError("百度音频截断(校验未过,%d字节)"%len(data))
                    else: err=RuntimeError("百度返回空音频(%d字节)"%len(data))
                except Exception as e:
                    err=e
                    if _fatal_tts_err(e): break
                mp3.unlink(missing_ok=True); import time; time.sleep(2)
            if err or not _mp3_ok(mp3): raise RuntimeError("百度配音失败:"+str(err or "空文件")[:80]+"|"+text[:10])
        elif v.get("mode")=="moss" and v.get("voice_id"):
            for a in range(3):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    data=_moss_synth(text, v["voice_id"])
                    if len(data)>300:
                        mp3.write_bytes(data)
                        if _mp3_valid(mp3): err=None; break
                        err=RuntimeError("MOSS音频截断(校验未过,%d字节)"%len(data))
                    else: err=RuntimeError("MOSS返回空音频(%d字节)"%len(data))
                except Exception as e:
                    err=e
                    if _fatal_tts_err(e): break
                mp3.unlink(missing_ok=True); import time; time.sleep(2)
            if err or not _mp3_ok(mp3): raise RuntimeError("MOSS配音失败:"+str(err or "空文件")[:80]+"|"+text[:10])
        else:
            for a in range(4):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    # 硬超时：防止微软语音服务半开连接把线程挂死（stop也因此能生效）
                    asyncio.run(asyncio.wait_for(edge_tts.Communicate(text,VOICE,rate=RATE).save(str(mp3)),timeout=60))
                    if mp3.stat().st_size>300 and _mp3_valid(mp3): err=None; break
                    err=RuntimeError("edge音频不完整(%d字节)"%mp3.stat().st_size)
                except Exception as e: err=e
                mp3.unlink(missing_ok=True)
                if _stopped(): raise RuntimeError("已停止")
                import time; time.sleep(2)
            if err or not _mp3_ok(mp3): raise RuntimeError("TTS失败:"+str(err or "空文件")[:80]+"|"+text[:10])
    if not _mp3_ok(mp3): raise RuntimeError("配音无产物|"+text[:10])
    try:
        subprocess.run(["ffmpeg","-y","-v","error","-i",str(mp3),"-af","silenceremove=start_periods=1:start_silence=0.01:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_silence=0.12:start_threshold=-55dB,areverse","-ar","44100","-ac","1",str(wav)],check=True,capture_output=True)
    except Exception as e:
        try:
            _se=(getattr(e,"stderr",b"") or b"")[:300]
            with open("/tmp/tts_trim_err.log","a") as _f: _f.write("%s|%s|%s\n"%(text[:12],str(e)[:80],_se))
        except Exception: pass
        mp3.unlink(missing_ok=True); wav.unlink(missing_ok=True)
        se=(e.stderr.decode("utf-8","ignore") if isinstance(getattr(e,"stderr",None),bytes) else "") or str(e)
        raise RuntimeError("配音转码失败:"+re.sub(r"\s+"," ",se)[-70:]+"|"+text[:10])
    if not wav.exists() or wav.stat().st_size<1000:
        mp3.unlink(missing_ok=True); wav.unlink(missing_ok=True)
        raise RuntimeError("配音转码无产物|"+text[:10])
    return wav
def mkpng(text,r=None,y=None):
    from PIL import Image,ImageDraw,ImageFont
    sub=re.sub(r'^[，。！？、；：…—,.!?;:]+|[，。！？、；：…—,.!?;:]+$','',text)
    ph = pic_h(r) if r is not None else int(y or 975)   # r 优先；兼容旧签名
    total = ph + CAPBAND
    pth=PNG/("F_%s_%d_%d_%s.png"%(h(sub),ph,CAPBAND,RENDER_VER))
    if pth.exists(): return str(pth)
    im=Image.new("RGBA",(1920,total),(0,0,0,0)); dr=ImageDraw.Draw(im)
    dr.rectangle((0,ph,1920,total),fill=(0,0,0,255))    # 字幕带：画面下方额外一条
    cy=ph+CAPBAND//2
    font=ImageFont.truetype(FONT,64)
    tw=dr.textlength(sub,font=font)
    if tw>1780:
        f2=ImageFont.truetype(FONT,58); mid=len(sub)//2
        for k,part in enumerate([sub[:mid],sub[mid:]]):
            dr.text((960,cy+(k*60-30)),part,font=f2,fill=(255,255,255,255),stroke_width=3,stroke_fill=(0,0,0,190),anchor="mm")
    else: dr.text((960,cy),sub,font=font,fill=(255,255,255,255),stroke_width=3,stroke_fill=(0,0,0,190),anchor="mm")
    im.save(pth); return str(pth)
def _wav_fresh(t):
    # 有效性=文件在+非空即可：wav_of 文件名已含 文本hash+音色hash，
    # 文案/音色变了自然命中不到旧文件——无需再用 SESS.epoch 时间门槛（曾因重导抬 epoch 误判全部配音"过期"=音频蒸发）。
    q=wav_of(t)
    return bool(q.exists()) and q.stat().st_size>1000
def tts_ensure(t):
    q=tts_trim(t)
    try: os.utime(wav_of(t))
    except Exception: pass
    return q
_manual=_ops._manual   # 去重：统一用 timeline_ops 版（此前本文件另有同体副本）
def _bgv_of(r):
    """该解说行渲染时实际使用的背景音量；原声行恒 0(其原声本就是主体)。"""
    if _is_orig(r): return 0.0
    v=r.get("bgv")
    try: v=float(v)
    except (TypeError,ValueError): v=BG_DEF
    return max(0.0,min(1.0,v))
def _bg_slice_af(r):
    # 快速预览切片：背景>0 时保留原片音轨(按行音量)，让零渲染预览也能听到背景
    bg=_bgv_of(r)
    return ["-af","aresample=44100,volume=%.3f,alimiter=level_in=1:level_out=1:limit=0.891"%bg,"-c:a","aac"] if bg>0.001 else ["-an"]
def row_sig(r):
    sp=str(r.get("speed","")).strip()
    sg="%s|%.3f|%.3f"%(r["text"],r["start"],r["end"])
    if sp: sg+="|"+sp
    if r.get("_snapf"): sg+="|S%.4f"%r["_snapf"]
    sg+="|H%.3f"%(0.05 if _is_orig(r) else head_guard())   # 头保护量入签名：改量后旧片段自动标stale待重切
    if not _is_orig(r): sg+="|B%.3f"%_bgv_of(r)             # 背景音量入签名：默认或行值变化 → 重切重渲
    return sg
RENDER_VER="v18"   # v18: 头保护 0.05s→源帧距自适应(3.5帧)防上一镜首帧闪
# v17: 画面进顶部1920x900、字幕黑条900~1050(文字居中975)、底部留纯黑边距不贴底
def prev_sig(r):
    # prev 缓存键必须含裁剪框与渲染版本：框变或渲染逻辑升级，旧 prev 一律作废重渲
    return row_sig(r)+"|C%d,%d,%d,%d|V%s|N%s"%(int(r.get("cx",0)),int(r.get("cy",0)),int(r.get("cw",1080)),int(r.get("ch",606)),RENDER_VER,str(r.get("note","")))
def row_avail(r):
    return _ops.row_avail(r,SESS["res"],GTIME)
def row_factor(r,need=None):
    return _ops.row_factor(r,GTIME,SESS["res"],need)
def sig_state(base,sig):
    f=CLIPS/(base+".sig"); v=CLIPS/(base+".mp4")
    if not v.exists(): return "none"
    return "ok" if f.exists() and f.read_text(encoding="utf-8")==sig else "stale"
def write_sig(base,sig):
    try: (CLIPS/(base+".sig")).write_text(sig,encoding="utf-8")
    except Exception: pass

ORIG_LUFS=-16.0        # 原声目标响度：loudnorm 实测法，非 -23 广播标准
ORIG_GAIN_CAP=6.0      # 安静段最多抬 +6dB，防止把片源底噪放大成杂音
ORIG_PEAK_CEIL=-1.5
def _lufs_of(fp,st,d):
    # 用 loudnorm 第一遍实测整段 Integrated（短窗比 ebur128/astats 稳）
    r=subprocess.run(["ffmpeg","-hide_banner","-nostats","-ss",str(st),"-t",str(d),"-i",str(fp),
      "-af","loudnorm=I=%.1f:TP=%.1f:LRA=11:print_format=json"% (ORIG_LUFS,ORIG_PEAK_CEIL),"-f","null","-"],
      capture_output=True,text=True,timeout=60)
    i=r.stderr.find("{"); j=r.stderr.rfind("}")
    if i<0 or j<=i: return None
    try:
        v=r.stderr[i:j+1].replace("nan","0").replace("inf","0")
        m=json.loads(v).get("input_i")
        return None if m in (None,"-inf") else float(m)
    except Exception: return None

def orig_afp(st,d):
    # 原声对齐：目标 = -16 LUFS + 4dB 头寸（成片级 loudnorm 会回补）；只削不限、最多抬 ORIG_GAIN_CAP
    tgt=ORIG_LUFS+4.0; lu=_lufs_of(SRC,st,d)
    if lu is None or not (-70.0<lu<0.0): g=-4.0       # 测不到回退旧行为（loudnorm+volume-4 约-4dB）
    else: g=max(-12.0,min(ORIG_GAIN_CAP,tgt-lu))
    if g>0.05: return "volume=%.2fdB"%g
    if g<-0.05: return "alimiter=level_in=1:level_out=1:limit=0.841,volume=%.2fdB"%g
    return "alimiter=level_in=1:level_out=1:limit=0.841"

def slice_clip(r):
    ln=round(r["end"]-r["start"],3)
    if ln<=0: raise RuntimeError("起止时间无效")
    st=head_st(r)   # 头保护：退让≥3.5源帧，防剧本t偏早带出上一镜头（见 head_guard）
    cid=r.get("cid",r["idx"])
    seg=CLIPS/("row%03d.mp4"%cid); m4=CLIPS/("row%03d.m4a"%cid)
    if _is_orig(r):
        subprocess.run(["ffmpeg","-y","-v","error","-ss",str(st),"-t",str(ln),"-i",SRC,"-vf","scale=640:-2,fps=30",
          "-af",orig_afp(st,ln),"-c:v","libx264","-preset","veryfast","-crf","26","-c:a","aac","-pix_fmt","yuv420p",str(seg)],check=True,capture_output=True)
    else:
        f=row_factor(r,need=ln)
        vf=("setpts=PTS/%.4f"%f+",")+"scale=640:-2,fps=30" if f!=1.0 else "scale=640:-2,fps=30"
        vsrc=round(ln*f,3) if f!=1.0 else ln
        subprocess.run(["ffmpeg","-y","-v","error","-ss",str(st),"-t",str(vsrc),"-i",SRC,*_bg_slice_af(r),"-vf",vf,"-c:v","libx264","-preset","veryfast","-crf","26","-pix_fmt","yuv420p",str(seg)],check=True,capture_output=True)
        m4.unlink(missing_ok=True)
    (CLIPS/("row%03d.jpg"%cid)).unlink(missing_ok=True)
    (CLIPS/("prev%03d.mp4"%cid)).unlink(missing_ok=True); (CLIPS/("prev%03d.mp4.sig"%cid)).unlink(missing_ok=True)
    make_poster(cid)
    write_sig("row%03d"%cid,row_sig(r))
    return seg
def make_poster(idx):
    seg=CLIPS/("row%03d.mp4"%idx); jpg=CLIPS/("row%03d.jpg"%idx)
    if seg.exists() and not jpg.exists():
        subprocess.run(["ffmpeg","-y","-v","error","-i",str(seg),"-frames:v","1","-vf","scale=640:-2",str(jpg)],capture_output=True)
    return jpg
_AD={}
def adur_c(t):
    if t in _AD: return _AD[t]
    d=adur(t)
    if d: _AD[t]=d          # 只缓存正结果，None不缓存（否则配好音后▶消失）
    return d
SUBS={};SUBWIN={};MANUAL=set()
def load_subs():
    global SUBS,SUBWIN,MANUAL
    try:
        d=json.loads(_pf.subs_fp(PR["ver"]).read_text(encoding="utf-8"))
        SUBS={int(k):v for k,v in d.get("subs",{}).items()}
        SUBWIN={int(k):v for k,v in d.get("win",{}).items()}
        MANUAL=set(int(x) for x in d.get("manual",[]))
    except Exception: pass
load_subs()
def regen_subs(idxs=None, refetch=None):
    d={"subs":{},"win":{}}
    try: d=json.loads(_pf.subs_fp(PR["ver"]).read_text(encoding="utf-8"))
    except Exception: pass
    _rf={int(x) for x in (refetch or [])}
    for _i in _rf: MANUAL.discard(_i)         # 用户改了原片时间范围＝要重新按 SRT 取词，旧的逐句手改让位
    d.setdefault("manual",sorted(MANUAL))
    for r in L:
        if not _is_orig(r): continue
        if idxs is not None and r["idx"] not in idxs: continue
        if r["idx"] in MANUAL and r["idx"] not in _rf: continue   # 手改过的逐句：非强制重取时不得覆盖
        if not _timed(r): continue           # 未对位行(0起点)：cues_for 会抓到片头字幕，必须跳过
        cs=cues_for(float(r["start"]),float(r["end"]))
        if cs:
            d["subs"][str(r["idx"])]=[[round(a,3),round(b,3),t] for (a,b,t) in cs]
            d["win"][str(r["idx"])]=[round(float(r["start"]),3),round(float(r["end"]),3)]
    d["manual"]=sorted(MANUAL)                 # 落盘：被强制重取的行已从 manual 移除
    _pf.mid_dir().mkdir(parents=True,exist_ok=True)
    _pf.subs_fp(PR["ver"]).write_text(json.dumps(d,ensure_ascii=False),encoding="utf-8")
    load_subs()
# ── 模型不变式：一行【原声】= 视频轨道上的一个连续段（一刀切）；
#    SUBS/SUBWIN 是字幕轨条目——只驱动字幕叠加，不驱动切点。
#    逐句切分是显式例外：note 以「原声逐句」开头才启用（右键菜单可切换）。
ORIG_RUN_GAP=0.6     # 源片时间轴上允许的句间缝隙(秒)：≤此值算同一段连续原片
def _is_orig(r): return str(r.get("text","") or "").startswith("【原声】")   # 原声判定唯一入口
def _timed(r): return float(r.get("start") or 0)>0.05     # start==0＝未对位占位行，不可据此判断切片连续性
def _own_cues(r):
    """该行的逐句条目：优先字幕轨；没有则把行自身台词转成一条，保证并段不丢台词。"""
    cs=SUBS.get(r["idx"])
    if cs: return [list(c) for c in cs if len(c)>=3 and str(c[2]).strip()]
    t=_dlg(r)
    if not t or t in ("原片",): return []
    return [[round(float(r["start"]),3),round(float(r["end"]),3),t]]
def _touch(a,b):
    """两段在源片时间轴上是否相连：重叠、首尾相接、或间隙 ≤ ORIG_RUN_GAP。
    判据用源片时间而非表内行序——相隔几分钟的两句本是两个片段，各自一刀，不可误并成超长切片。"""
    sa,sb=float(a["start"]),float(a["end"]); ea,eb=float(b["start"]),float(b["end"])
    if sb<=sa: sb=round(sa+0.001,3)
    if eb<=ea: eb=round(ea+0.001,3)
    return (ea<=sb+ORIG_RUN_GAP) and (sa<=eb+ORIG_RUN_GAP)
def save_subs():
    d={"subs":{},"win":{},"manual":sorted(MANUAL)}
    for k,v in SUBS.items(): d["subs"][str(k)]=v
    for k,v in SUBWIN.items(): d["win"][str(k)]=v
    try:
        _pf.mid_dir().mkdir(parents=True,exist_ok=True)
        _pf.subs_fp(PR["ver"]).write_text(json.dumps(d,ensure_ascii=False),encoding="utf-8")
    except Exception: pass
def _contig(a,b):
    """相邻两原声行是否同属一块。已定时的看源片时间轴是否相接（重叠/间隙≤ORIG_RUN_GAP）；
    都未对位时按「表内相邻即同一块」处理——稿子里块与块之间必有解说行隔断，转成 rows 后
    连续的原声行只可能来自同一个原片块；一侧已定时一侧未对位则不并(位置未知，连续性无从判断)。"""
    if not _timed(a) or not _timed(b): return (not _timed(a)) and (not _timed(b))
    return _touch(a,b)
def _dlg(r):
    t=re.sub(r'^【原声】','',str(r.get("mtxt") or r.get("text") or "")).strip()
    return re.sub(r'^[\d.]+\s*-\s*[\d.]+\s*','',t).strip()
def _relayout(_a,s0,s1):
    """段内字幕排布：有真实时间的按时间稳定排序；含占位(0)的按出现顺序在窗口内按时长顺排。
    出现顺序=稿子里的台词先后，是未对位块唯一的顺序依据，不能按时间戳重排（会把台词顺序打乱）。"""
    if all(float(c[0])>0.5 for c in _a):
        return sorted(_a,key=lambda x:float(x[0]))          # 稳定排序：同刻仍保持先后
    tot=sum(max(1.6,min(6.0,0.28*len(str(c[2]))+1.2)) for c in _a) or 1.0
    if s1<=s0: s1=round(s0+tot,3)                       # 未对位：给一个按口播时长估的占位窗口
    w=max(0.5,s1-s0); t=s0
    out=[]
    for c in _a:
        d=round(w*max(1.6,min(6.0,0.28*len(str(c[2]))+1.2))/tot,3)
        out.append([round(t,3),round(max(t+0.3,t+d),3),c[2]]); t+=d
    return out
def shift_cues(idx,dl):
    """整块在源片上平移 dl 秒 → 段内逐句时间戳同步平移（保持段内相对节奏），窗口同步平移。"""
    if idx in SUBS:
        SUBS[idx]=[[round(float(a)+dl,3),round(float(b)+dl,3),t] for (a,b,t) in SUBS[idx]]
    if idx in SUBWIN: SUBWIN[idx]=[round(float(SUBWIN[idx][0])+dl,3),round(float(SUBWIN[idx][1])+dl,3)]
    else: SUBWIN[idx]=[float(next((r["start"] for r in L if r["idx"]==idx),0.0)),float(next((r["end"] for r in L if r["idx"]==idx),0.0))]
    save_subs()
def _join_dlg(_a,h,r):
    """整块台词串：优先用字幕并集(顺序=台词先后)；没有条目才退回两行原文，避免多步合并丢句。"""
    if _a: return " / ".join(str(c[2]) for c in _a)[:240]
    return (" / ".join(filter(None,[_dlg(h),_dlg(r)])))[:240]
def coalesce_runs(reason=""):
    """根本不变式：原片在源片里连续的一块 = 一个独立单元（一刀切、一次切片），
    不是逐行各自成单元。段内每句 = 字幕轨条目（并集、按出现时间排序），供双击逐句对时。"""
    if len(L)<2: return 0
    new=[];gone=[];dropped=[]
    for r in L:
        if new:
            h=new[-1]
            if _is_orig(h) and _is_orig(r) and _contig(h,r):
                _c=h["idx"]; _a=_own_cues(h)
                for c in _own_cues(r):
                    if c not in _a: _a.append(c)
                _a=[c for c in _a if len(c)>=3 and str(c[2]).strip()]     # 保持出现顺序(=台词先后)
                _ts=[(float(x["start"]),float(x["end"])) for x in (h,r) if _timed(x)]
                if _ts:                                  # 有已定时成员：跨度只取它们，未对位行不得把块拖回 0
                    s0=round(min(a for a,_ in _ts),3); s1=round(max(b for _,b in _ts),3)
                    if s1<=s0: s1=round(s0+0.5,3)
                    h["start"]=s0; h["end"]=s1
                    if not _a: _a=[list(x) for x in cues_for(s0,s1) if len(x)>=3 and str(x[2]).strip()]
                    h["text"]="【原声】%.1f-%.1f"%(s0,s1) if _a else "【原声】"+_join_dlg(_a,h,r)
                else:                                    # 整块未对位：按台词时长铺一段占位窗口，双击后即可逐句微调
                    _a=_relayout(_a,0.0,0.0) if _a else _a
                    if _a: h["start"],h["end"]=0.0,_a[-1][1]   # start 留 0＝仍未对位，等用户定位后 regen 按 SRT 重算
                    h["text"]="【原声】"+_join_dlg(_a,h,r)
                _j=_join_dlg(_a,h,r)
                if _j: h["mtxt"]="【原声】"+_j          # mtxt 同步为整块台词，后续再并/再编辑都不会丢句
                if _a: SUBS[_c]=_a; SUBWIN[_c]=[float(h["start"]),float(h["end"])]
                gone.append(r); dropped.append(r.get("cid",r["idx"])); continue
        new.append(r)
    if not gone: return 0
    for c in dropped:                                  # 被并掉的行：切片/缩略图/预览一并清理
        for ext in (".mp4",".jpg",".m4a",".sig"):
            (CLIPS/("row%03d%s"%(c,ext))).unlink(missing_ok=True)
        for ext in (".mp4",".sig"):
            (CLIPS/("prev%03d%s"%(c,ext))).unlink(missing_ok=True)
    L[:]=new; renum(); save(); save_subs()
    for h in new:                                      # 段长变了 → 该段预览作废，下次重算
        if _is_orig(h):
            c=h.get("cid",h["idx"])
            for ext in (".mp4",".sig"): (CLIPS/("prev%03d%s"%(c,ext))).unlink(missing_ok=True)
    try: print("[coalesce:%s] 连续原片自动并段：%d 行 → %d 单元"%(reason,len(gone)+len(new),len(new)))
    except Exception: pass
    return len(gone)
def sub_marks(r):
    # 把该行字幕条目映射为段内相对时间 [(a,b,text)]，仅供烧字幕用（与 sub_pieces 同一映射）
    sl=SUBS.get(r["idx"]); ow=SUBWIN.get(r["idx"])
    if not sl or not ow: return []
    st=float(r["start"]); en=float(r["end"]); dur=en-st
    scale=dur/max(0.001,(ow[1]-ow[0]))
    out=[]
    for a,b,t in sl:
        ra=st+(a-ow[0])*scale; rb=st+(b-ow[0])*scale
        if rb<=st+0.05 or ra>=en-0.05: continue
        out.append((round(max(0.0,ra-st),3),round(min(dur,rb-st),3),t))
    return out

def sub_pieces(r):
    sl=SUBS.get(r["idx"]); ow=SUBWIN.get(r["idx"])
    if not sl or not ow: return None
    st=float(r["start"]); en=float(r["end"]); dur=en-st
    scale=dur/max(0.001,(ow[1]-ow[0]))
    items=[]
    for a,b,t in sl:
        ra=st+(a-ow[0])*scale; rb=st+(b-ow[0])*scale
        if rb<=st+0.05 or ra>=en-0.05: continue
        items.append((max(st,ra),min(en,rb),t))
    if not items: return None
    pieces=[];cur=st
    for a,b,t in items:
        if a-cur>0.15: pieces.append((cur,a,None))
        pieces.append((a,b,t)); cur=b
    if en-cur>0.15: pieces.append((cur,en,None))
    return pieces

def render_row(r,seg):
    if _is_orig(r):
        _per=bool(re.match(r'^原声逐句',str(r.get("note","") or "")))
        if not _per:
            # 连续模式（默认）：一刀切整段，字幕轨按各自时间戳 PNG overlay，段内零切镜、原声节奏完整
            ln=round(r["end"]-r["start"],3)
            st=head_st(r)
            marks=sub_marks(r)
            if marks:
                lab="vb"; fl="[0:v]%s[%s]"%(vf_for(r),lab)
                cmd=["ffmpeg","-y","-v","error","-ss",str(st),"-t",str(ln),"-i",SRC]
                for (a,b,t) in marks:
                    cmd+=["-loop","1","-framerate","30","-i",mkpng(t,r)]
                _hg=round(st-float(r["start"]),3)   # 实际头保护量：字幕段内相对时点同步前移，防比口播晚
                for i,(a,b,t) in enumerate(marks):
                    nl="v%d"%i
                    fl+=";[%s][%d:v]overlay=0:0:enable='between(t,%.3f,%.3f)'[%s]"%(lab,i+1,max(0.0,a-_hg),max(0.0,b-_hg),nl); lab=nl
                cmd+=["-filter_complex",fl,"-map","[%s]"%lab,"-map","0:a",
                  "-af",orig_afp(st,ln),"-t",str(ln),
                  "-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",seg]
                subprocess.run(cmd,check=True,capture_output=True); return
            # 无字幕条目 → 走下方连续兜底（一刀 + 整段一条字幕）
        pieces=sub_pieces(r) if _per else None
        if pieces:
            segs=[]
            for pi,(a,b,t) in enumerate(pieces):
                pd=round(b-a,3)
                if pd<0.12: continue
                p2=str(seg)+".p%02d.mp4"%pi
                png=mkpng(t,r) if t else None
                fc=("[0:v]%s[v0];[v0][1:v]overlay=0:0[v]"%vf_for(r)) if png else ("[0:v]%s[v]"%vf_for(r))
                cmd=["ffmpeg","-y","-v","error","-ss",str(round(a,3)),"-t",str(pd),"-i",SRC]
                if png: cmd+=["-loop","1","-framerate","30","-i",png]
                cmd+=["-filter_complex",fc,"-map","[v]","-map","0:a",
                  "-af",orig_afp(round(a,3),pd),"-t",str(pd),
                  "-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",p2]
                subprocess.run(cmd,check=True,capture_output=True); segs.append(p2)
            lst=str(seg)+".list.txt"
            with open(lst,"w",encoding="utf-8") as f2:
                for x in segs: f2.write("file '%s'\n"%x)
            subprocess.run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",lst,"-c","copy",str(seg)],check=True,capture_output=True)
            for x in segs:
                try: os.unlink(x)
                except Exception: pass
            try: os.unlink(lst)
            except Exception: pass
            return
        ln=round(r["end"]-r["start"],3)
        sub=re.sub(r'^【原声】','',r["text"]); png=mkpng(sub,r) if sub else None
        fc=("[0:v]%s[v0];[v0][1:v]overlay=0:0[v]"%vf_for(r)) if png else ("[0:v]%s[v]"%vf_for(r))
        cmd=["ffmpeg","-y","-v","error","-ss",str(head_st(r)),"-t",str(ln),"-i",SRC]
        if png: cmd+=["-loop","1","-framerate","30","-i",png]
        cmd+=["-filter_complex",fc,"-map","[v]","-map","0:a",
          "-af",orig_afp(head_st(r),ln),"-t",str(ln),
          "-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",seg]
        subprocess.run(cmd,check=True,capture_output=True); return
    ad=adur(r["text"]); ln=max(round(r["end"]-r["start"],3),round(ad+GAP,3))
    f=row_factor(r,need=ln)
    af="aresample=44100,pan=stereo|c0=c0|c1=c0,apad=whole_dur=%.3f"%ln
    fc="[0:v]%s%s[v0];[v0][2:v]overlay=0:0[v]"%(("setpts=PTS/%.4f"%f+",") if f!=1.0 else "",vf_for(r))
    vsrc=round(ln*f,3) if f!=1.0 else ln
    bg=_bgv_of(r)
    cmd=["ffmpeg","-y","-v","error","-ss",str(head_st(r)),"-t",str(vsrc),"-i",SRC,"-i",str(wav_of(r["text"])),"-loop","1","-framerate","30","-i",mkpng(r["text"],r)]
    if bg>0.001:
        # 解说背景：原片声按行音量垫在人声下；amix normalize=0 旁白电平不变，尾缘回全音量由原声行自带
        fl=fc+";[1:a]"+af+"[n];[0:a]aformat=sample_rates=44100:channel_layouts=stereo,volume=%.3f[bg];[n][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=level_in=1:level_out=1:limit=0.891[a]"%bg
        cmd+=["-filter_complex",fl,"-map","[v]","-map","[a]","-t",str(ln)]
    else:
        cmd+=["-filter_complex",fc,"-map","[v]","-map","1:a","-af",af,"-t",str(ln)]
    subprocess.run(cmd+["-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",seg],check=True,capture_output=True)
def render(out,limit=None):
    rows=L[:limit] if limit else L
    segs=[]; miss=[r["idx"] for r in rows if not _is_orig(r) and not _wav_fresh(r["text"])]
    if miss: raise RuntimeError("缺音频:%s…先批量生成"%miss[:5])
    job["total"]=len(rows)
    for i,r in enumerate(rows):
        if STOP["v"]:
            job["msg"]="已手动停止（第%d行）"%(i+1); break
        seg=str(CLIPS/("fin%03d.mp4"%r["idx"]))
        render_row(r,seg)
        segs.append(seg); job["done"]=i+1; job["total"]=len(rows)
    if STOP["v"] or not segs: return None
    lst=CLIPS/"concat.txt"; lst.write_text("".join("file '%s'\n"%s for s in segs),encoding="utf-8")
    subprocess.run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",str(lst),"-c","copy",str(out)],check=True,capture_output=True)
    return out
SCRIPT_TXT=""
GTIME=[]
GSET=set()
BMAP={}
VIS=[]
FRAME2G={}
def _big(t):
    t=re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]','',t)
    return set(t[i:i+2] for i in range(len(t)-1))
def overlap(sent,txt):
    a=_big(sent)
    return len(a&_big(txt))/len(a) if a else 1.0
SCENES=[]        # [{id,title,start}]  场头行号
SC_SHOTS={}      # {id:[(gstr,txt)]}
def scene_window(s1,s2):
    """场区间文本(含前后各1场余量)；无分场信息时回退全场。"""
    if not SCENES: return SCRIPT_TXT
    ls=SCRIPT_TXT.splitlines()
    i0=next((sc["start"] for sc in SCENES if sc["id"]>=s1-1),0)
    i1=next((sc["start"] for sc in SCENES if sc["id"]>s2+1),len(ls))
    return "\n".join(ls[i0:i1])
_SCRIPT_SRC_MTIME=(0,0)
def _edits_fp():
    try: return _pf.ROOT/"projects"/_pf.active_id()/"state"/"edits.json"
    except Exception: return None
def _edits_mtime():
    fp=_edits_fp()
    try: return fp.stat().st_mtime if fp and fp.exists() else 0
    except Exception: return 0
def _load_edits():
    fp=_edits_fp()
    try: return json.loads(fp.read_text(encoding="utf-8")) if fp and fp.exists() else {}
    except Exception: return {}

def resolve_script_text(base_text, edits):
    """把 ① 内容理解的编辑覆盖层(edits.json)套用到底部标注剧本，产出"有效剧本"文本。
    Phase1：支持 删除(del) + 文本改写(line:cn / shot:text)；_add 插入与改时(t0/t1)暂不处理。
    id 计算严格镜像 studio 的 _aid(kind,content,t0)+出现序计数，保证与 edits.json 键对得上。
    无 edits 时原样返回（多数项目零行为变化）。"""
    if not edits: return base_text
    ov={k:v for k,v in edits.items() if isinstance(v,dict) and k!="_add"}
    if not ov: return base_text
    seen={}; out=[]; cur=None
    def aid(kind,content,t0):
        a=_pf.anchor(kind,content,t0); n=seen.get(a,0); seen[a]=n+1
        return a if n==0 else "%s#%d"%(a,n)
    for raw in base_text.splitlines():
        st=raw.strip()
        if not st: out.append(raw); continue
        hm=re.match(r'^(\d+)\.场景：(.*)$',st)
        if hm: cur=hm.group(1); out.append(raw); continue
        if st.startswith("出场人物"): out.append(raw); continue
        mm=re.match(r'^(<!--.*?-->)(.*)$',st)
        if mm and cur:
            head,tail=mm.group(1),mm.group(2)
            at={k:(v or w) for k,v,w in re.findall(r'([A-Za-z_]\w*)=(?:"([^"]*)"|(\S+))',head[4:-3])}
            tv=at.get("t",""); tm=re.match(r'^([\d.]+)-([\d.]+)',tv); t0=float(tm.group(1)) if tm else None
            if "unit_id" in at:
                g=re.match(r'^\s*(.*?)\s*[:：]\s*["\u201c\u201d](.*)["\u201c\u201d]\s*(?:（(.*)）)?\s*$',tail)
                if g:
                    iid=aid("line",g.group(2),t0); e=ov.get(iid)
                    if e and e.get("del"): continue
                    if e and e.get("cn"):
                        out.append('%s%s: "%s"（%s）'%(head,g.group(1).strip(),g.group(2),e["cn"])); continue
                    out.append(raw); continue
            if "g" in at and tail.lstrip().startswith("▲"):
                iid=aid("shot",tail.lstrip()[1:],t0); e=ov.get(iid)
                if e and e.get("del"): continue
                if e and e.get("text"):
                    out.append(head+"▲ "+e["text"]); continue
                out.append(raw); continue
            if "【音效】" in tail:
                iid=aid("sfx",tail.split("【音效】",1)[-1],t0); e=ov.get(iid)
                if e and e.get("del"): continue
                out.append(raw); continue
            iid=aid("raw",tail,t0); e=ov.get(iid)
            if e and e.get("del"): continue
            out.append(raw); continue
        if cur:
            iid=aid("raw",st,None); e=ov.get(iid)
            if e and e.get("del"): continue
            out.append(raw); continue
        out.append(raw)
    return "\n".join(out)+"\n"

def load_script():
    global SCRIPT_TXT,GTIME,GSET,VIS,BMAP,SCENES,SC_SHOTS,_SCRIPT_SRC_MTIME
    f=pathlib.Path(PR["script_marked"])
    try: base=f.read_text(encoding="utf-8")
    except Exception: return
    SCRIPT_TXT=resolve_script_text(base, _load_edits())   # 套用 ① 内容理解编辑覆盖层 → 有效剧本
    try: _SCRIPT_SRC_MTIME=(f.stat().st_mtime, _edits_mtime())
    except Exception: _SCRIPT_SRC_MTIME=(0,0)
    SCENES=[]; SC_SHOTS={}; sid=0
    for i,ln in enumerate(SCRIPT_TXT.splitlines()):
        h=re.match(r'(\d+)\.场景：(.*)',ln.strip())
        if h:
            sid=int(h.group(1)); SCENES.append({"id":sid,"title":h.group(2).strip()[:24],"start":i})
        m=re.search(r'g=([\d,\-]+) t=([\d.]+)-([\d.]+)s-->',ln)
        if m:
            parts=[]
            for seg in m.group(1).split(","):
                pr=seg.split("-"); parts.append((int(pr[0]),int(pr[-1])))
            GTIME.append((parts[0][0],max(x[1] for x in parts),float(m.group(2)),float(m.group(3)),m.group(1)))
            BMAP.setdefault(m.group(1),(parts[0][0],max(x[1] for x in parts),float(m.group(2)),float(m.group(3)),m.group(1)))
            GSET.add("g="+m.group(1))
            for sg in m.group(1).split(","):
                pr=sg.split("-")
                for f in range(int(pr[0]),int(pr[-1])+1): FRAME2G.setdefault(f,"g="+m.group(1))
            m2=re.search(r'-->\s*\u25b2(.*)',ln)
            if m2:
                VIS.append((m.group(1),m2.group(1).strip()))
                if sid: SC_SHOTS.setdefault(sid,[]).append((m.group(1),m2.group(1).strip()[:38]))
def _maybe_reload_script():
    """① 内容理解改了剧本/marked 或 edits 变了 → 重读有效剧本（免重启）。"""
    try:
        cur=(pathlib.Path(PR["script_marked"]).stat().st_mtime, _edits_mtime())
    except Exception:
        return
    if cur!=_SCRIPT_SRC_MTIME:
        load_script()

def gtxt(gstr):
    for gg,tx in VIS:
        if gg==gstr: return tx
    for gg,tx in VIS:
        if gstr.split("=")[1].split(",")[0]==gg.split(",")[0]: return tx
    return ""
def g_to_time(gstr):
    return _ops.g_to_time(gstr,GTIME)
EP="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
def _match_model():
    try: return json.loads(MATCH_MODEL_FP.read_text(encoding="utf-8")).get("model","qwen-plus")
    except Exception: return "qwen-plus"
MODEL=_match_model()
SESS={"res":{},"texts":{},"usage":{"calls":0,"prompt":0,"cached":0,"compl":0},"ssig":""}
def script_sig():
    import hashlib
    return hashlib.md5(SCRIPT_TXT.encode()).hexdigest()[:12]
def sess_save():
    try:
        d={k:v for k,v in SESS.items() if k in ("res","texts","usage","ssig","epoch","plan")}
        d["res"]={str(k):v for k,v in SESS["res"].items()}
        SESS_FP.write_text(json.dumps(d,ensure_ascii=False),encoding="utf-8")
    except Exception: pass
def sess_load():
    global SESS
    try:
        d=json.loads(SESS_FP.read_text(encoding="utf-8"))
        d["res"]={int(k):v for k,v in (d.get("res") or {}).items()}
        d.setdefault("texts",{})
        d.pop("messages",None)
        SESS.update(d)
    except Exception: pass
def rows_sig(rows):
    import hashlib
    return hashlib.md5("\n".join("%d|%s"%(r["idx"],r["text"]) for r in rows).encode()).hexdigest()[:12]
def call_msgs(messages,maxtok=6000,prog=None):
    import urllib.request,time as _t
    key=(keysrc.key("DASHSCOPE_API_KEY","QWEN_API_KEY","LLM_API_KEY") if keysrc else "")
    if not key: raise RuntimeError("缺 key: 请设环境变量 DASHSCOPE_API_KEY 或写 ~/.codex/secrets.env")
    # 动态读 matching_model.json，改模型免重启
    b={"model":_match_model(),"messages":messages,"max_tokens":maxtok,"temperature":0.2,"stream":True,"stream_options":{"include_usage":True}}
    req=urllib.request.Request(EP,data=json.dumps(b).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
    last=None
    for a in range(3):
        if job.get("stop"): raise RuntimeError("已停止")
        try:
            out=""; usage={}
            print("[llm] %s 发起调用 model=%s"%(_t.strftime("%H:%M:%S"),b["model"]),flush=True)
            with urllib.request.urlopen(req,timeout=120) as r:
                for raw in r:
                    if job.get("stop"): break            # 停止：掐断流，已收到的部分仍可用
                    s2=raw.decode("utf-8","ignore").strip()
                    if not s2.startswith("data:"): continue
                    d=s2[5:].strip()
                    if d=="[DONE]": break
                    try: j=json.loads(d)
                    except Exception: continue
                    if j.get("usage"): usage=j["usage"]
                    chs=j.get("choices") or []
                    if chs: out+=(chs[0].get("delta") or {}).get("content") or ""
                    if prog:
                        try: job["done"]=prog[0]+min(out.count("\n"),prog[1])
                        except Exception: pass
            if job.get("stop"):
                if out.strip(): return out               # 已停止：交回部分结果，只落这批已输出的行
                raise RuntimeError("已停止")
            if not out.strip(): last=RuntimeError("空回复(推理占满预算)")
            if out.strip():
                SESS["usage"]["calls"]+=1
                SESS["usage"]["prompt"]+=usage.get("prompt_tokens",0)
                cd=usage.get("prompt_tokens_details") or {}
                SESS["usage"]["cached"]+=cd.get("cached_tokens") or usage.get("cached_tokens") or 0
                SESS["usage"]["compl"]+=usage.get("completion_tokens",0)
                return out
        except Exception as e:
            if job.get("stop"): raise
            last=e
        import time as _t
        if job.get("stop"): raise RuntimeError("已停止")
        _t.sleep(4)
    raise RuntimeError("LLM调用失败:"+str(last)[:80])
def parse_table(txt):
    got={}
    for ln in txt.splitlines():
        parts=re.split(r'[|\t]',ln.strip(),2)
        if len(parts)<3 or not parts[0].isdigit(): continue
        i=int(parts[0])
        gm=re.search(r'g=\d+(?:-\d+)?(?:,\d+(?:-\d+)?)?',parts[2])
        if gm: got[i]=gm.group(0)
    return got
# 兜底副本：仅当 match_table.md 读不到时使用，保持与历史行为一致（正常路径不走这里）
_MATCH_PROMPT_FALLBACK=("把每句解说匹配到剧本▲行的g=帧段。\n"
    "输出规则(违反即错)：只输出表行，第一行第一个字符必须是数字；禁止任何解释、标题、markdown、空行。\n"
    "每行格式：序号|解说句子原文|g=帧段\n"
    "g=帧段必须从剧本▲行原样抄写，逐字保留。默认随剧情推进；句子若属倒叙/插叙/对比，按实际描述的画面匹配，允许时间回跳。"
    "片头片尾不参与匹配：剧本首部的厂标/黑屏段、尾部的演职员表/版权声明/厂标/彩蛋段，任何句子都不得选这些▲行；主题收束句匹配正片末尾最贴近的镜头。"
    "全部句子都要输出，不省略。\n"
    "示例：\n3|她身着精致礼服长裙|g=52-54\n\n【剧本】\n{{SCRIPT}}\n\n【解说稿】\n{{DRAFT}}")
def rules_anchor():
    # 唯一真源：视频合成/提示词/match_table.md。{{SCRIPT}}→标注剧本；{{DRAFT}}→留空，
    # 实际待匹配行仍由 one_call 的第二条消息(msg2)按批提供，保持原有分批/缓存结构不变。
    # 缓存锚点：除 {{DRAFT}} 外整段逐字节不变，全量与单句共用。
    try:
        tpl=MATCH_PROMPT_FP.read_text(encoding="utf-8")
        if "{{SCRIPT}}" not in tpl:
            print("[rules_anchor] ⚠ %s 缺 {{SCRIPT}} 占位，剧本可能注入失败"%MATCH_PROMPT_FP,flush=True)
    except Exception as e:
        print("[rules_anchor] ⚠⚠ 读不到提示词真源 %s，退回内置兜底文案(可能与 .md 不一致): %s"%(MATCH_PROMPT_FP,str(e)[:80]),flush=True)
        tpl=_MATCH_PROMPT_FALLBACK
    return tpl.replace("{{SCRIPT}}",SCRIPT_TXT).replace("{{DRAFT}}","")
def sess_apply(got):
    # got: {idx: result} from LLM → store as {cid: result}
    cid_map={r["idx"]:r.get("cid",r["idx"]) for r in L}
    text_map={r["idx"]:r["text"] for r in L}
    for idx_val, result in got.items():
        cid=cid_map.get(idx_val, idx_val)
        SESS["res"][cid]=result
        SESS["texts"][str(cid)]=text_map.get(idx_val,"")
def neighbor_msg(lines):
    marks=set(r["idx"] for r in lines)
    order={r["idx"]:i for i,r in enumerate(L)}
    covered={}
    for r in lines:
        pp=order[r["idx"]]
        for x in L[max(0,pp-3):pp+4]: covered[x["idx"]]=x
    seg=[]
    for i in sorted(covered):
        x=covered[i]
        mark=" ←匹配这一行" if i in marks else ""
        seg.append("%d\t%s%s"%(i,x["text"],mark))
    return "\n".join(seg)
def one_call(msg2,maxtok=8000,prog=None):
    msgs=[{"role":"user","content":rules_anchor()},{"role":"user","content":msg2}]
    return parse_table(call_msgs(msgs,maxtok=maxtok,prog=prog))
def batch_match(grp,base=0):
    # 一批=一个无状态请求；锚点msg1全批共用(缓存命中)；批间连贯靠"前情参考"输入而非历史
    want=set(r["idx"] for r in grp)
    refs=[]
    prev=[r for r in L if r["idx"]<grp[0]["idx"]][-3:]
    for r in prev:
        g=SESS["res"].get(r.get("cid",r["idx"]))
        if g: refs.append("%d|%s|%s"%(r["idx"],r["text"],g))
    msg2=""
    if refs: msg2="【前情参考(可能不准,仅供定位)】\n"+"\n".join(refs)+"\n"
    msg2+="【本批待匹配,逐行输出】\n"+"\n".join("%d\t%s"%(r["idx"],r["text"]) for r in grp)
    got={k:v for k,v in one_call(msg2,prog=(base,len(grp))).items() if k in want}
    miss=[r for r in grp if r["idx"] not in got]
    for rd in range(2):
        if job.get("stop"): break
        if not miss: break
        g2={k:v for k,v in one_call("匹配标记为←的行(其余行仅为定位上下文，不要输出)：\n"+neighbor_msg(miss),prog=(base,len(grp))).items() if k in want}
        got.update(g2)
        miss=[r for r in grp if r["idx"] not in got]
    return got
SNAP=[0]
def validate_row(r):
    return _ops.validate_row(r,SESS["res"],GSET,FRAME2G,lambda:SNAP.__setitem__(0,SNAP[0]+1))
def apply_row(r):
    return _ops.apply_row(r,SESS["res"],GTIME,adur,GAP)
SHOTMAP={}
SNAPTOL=0.15
def load_shotmap():
    global SHOTMAP
    if SHOTMAP: return True
    fp=_pf.snapmap_fp()
    try:
        d=json.loads(fp.read_text(encoding="utf-8"))
        SHOTMAP={int(k):v for k,v in d.items()}
        if SHOTMAP: return True
    except Exception: pass
    import glob as _gl
    for cand in sorted(_gl.glob(str(ROOT/"output/05_剧本/window_segments_*校准*.json")),key=lambda p:-os.path.getmtime(p)):
        try:
            m={}
            for sc in json.load(open(cand,encoding="utf-8")).get("sceneSegments",[]):
                for sh in sc.get("shots",[]):
                    sid="%s-%s"%(sc.get("sceneId"),sh.get("shotId"))
                    for ff in sh.get("frameFiles",[]):
                        mm=re.search(r'keyframe_(\d+)',str(ff))
                        if mm: m.setdefault(int(mm.group(1)),sid)
            if m:
                SHOTMAP=m
                try: fp.write_text(json.dumps({str(k):v for k,v in m.items()}),encoding="utf-8")
                except Exception: pass
                return True
        except Exception: continue
    return False

def pack_timeline():
    load_shotmap()
    return _ops.pack_timeline(L,SESS["res"],BMAP,GAP,SNAPTOL)

def _flash_shots():
    """读本项目真实镜头表（素材/分镜/*/keyframes_*.json），供 qc_flash 检测用。"""
    if _qf is None: return None
    try:
        base=_pf.ROOT/"projects"/_pf.active_id()/"素材"/"分镜"
        c=sorted(_glob.glob(str(base/"*"/"keyframes_*.json")))
        return _qf.load_shots(c[-1]) if c else None
    except Exception:
        return None

def flash_fix(shots=None,fps=None):
    """自动防闪：用 qc_flash 检测器找出会闪的行，就地改 speed/start（等价旧 AUTO_FACTOR 的尾巴钉切点，
    但走统一检测器，不再污染 snapf）。返回需要重切的行列表。多轮直到无可自动修动作。"""
    if _qf is None: return []
    sh=shots if shots is not None else _flash_shots()
    if not sh: return []
    fps=fps or _src_fps()
    touched=[]; seen=set()
    for _rnd in range(3):
        try:
            fnd=_qf.detect(L,sh,fps,GAP)
            fnd=_qf.diagnose(L,sh,fps,GAP,fnd)
            acts,_manual=_qf.make_plan(L,fnd)
        except Exception as e:
            print("[flash-fix] 检测异常:",str(e)[:120]); break
        if not acts: break
        _t,applied=_ops.apply_actions(L,acts,seen)   # 去重：动作应用唯一真源在 timeline_ops
        touched.extend(_t)
        if not applied: break
    if touched:
        print("[flash-fix] 自动防闪修 %d 行: %s"%(len(touched),"、".join(str(r["idx"]) for r in touched[:12])+("…" if len(touched)>12 else "")),flush=True)
    return touched
def align_end_to_audio(r):
    _AD.pop(str(r["text"]),None)
    return _ops.align_end_to_audio(r,adur_c,GAP)
def normalize_after_replace(reason=""):
    ch=[r for r in L if align_end_to_audio(r)]
    if ch:
        save()
        try: print("[normalize:%s] 按音频对齐 end，修正 %d 行"%(reason,len(ch)))
        except Exception: pass
    return len(ch)
def resync_slices():
    sl=[r for r in L if float(r["start"])>0 and sig_state("row%03d"%r.get("cid",r["idx"]),row_sig(r))!="ok"]
    if not sl: return 0
    def fn():
        import concurrent.futures as _cf
        lk=threading.Lock(); cnt=[0]
        job["total"]=len(sl); job["phase"]="补切"
        def _s(r):
            if job.get("stop"): return
            try: slice_clip(r)
            except Exception: pass
            with lk: cnt[0]+=1; job["done"]=cnt[0]
        with _cf.ThreadPoolExecutor(max_workers=4) as ex: list(ex.map(_s,sl))
        job["phase"]="完成"
    return len(sl) if runjob(fn,"resync") else -1
def run_rematch(todo,progress,force_new=False):
    _maybe_reload_script()   # 先同步 ① 的最新剧本(含编辑覆盖层)
    if not SCRIPT_TXT: raise RuntimeError("剧本未加载")
    if SESS.get("ssig")!=script_sig() or not SESS.get("res"):
        SESS.update(res={},texts={},ssig=script_sig(),usage={"calls":0,"prompt":0,"cached":0,"compl":0})
    if force_new:   # 只重配勾选行，不毁其他缓存
        for r in todo:
            k=r.get("cid",r["idx"]); SESS["res"].pop(k,None); SESS["texts"].pop(str(k),None)
    order={r["idx"]:i for i,r in enumerate(L)}
    pend=[r for r in todo if not _is_orig(r) and (r.get("cid",r["idx"]) not in SESS["res"] or SESS["texts"].get(str(r.get("cid",r["idx"])))!=r["text"])]
    pend.sort(key=lambda r:order[r["idx"]])
    SNAP[0]=0
    if pend:
        job["total"]=len(pend); job["done"]=0
        ndone=0
        for bi in range(0,len(pend),250):
            if job.get("stop"): break
            grp=pend[bi:bi+250]
            job["phase"]="画面匹配"
            try:
                got=batch_match(grp,ndone)
            except RuntimeError as e:
                if job.get("stop"):
                    job["done"]=ndone; break            # 已停止：这一批整批作废，不做改动
                print("批次失败跳过 idx%s: %s"%( (grp[0]["idx"],grp[-1]["idx"]), repr(e)[:70] ),flush=True)
                ndone+=len(grp); job["done"]=ndone      # 单批炸了不陪葬整跑，留待复点
                continue
            sess_apply(got)
            sess_save()            # 批级增量落盘：后续批次炸了（额度/网络），已匹配批不陪葬
            ndone+=len(grp); job["done"]=ndone
            ndone+=len(grp); job["done"]=ndone
    job["phase"]="落时间"; job["total"]=len(todo); job["done"]=0
    _res=SESS.get("res") or {}
    for r in todo:
        if job.get("stop") and r.get("cid",r["idx"]) not in _res:
            continue                          # 已停止：没匹配到的行原样保留，不标"待复核"、不计入进度
        ok=validate_row(r)=="" and apply_row(r)
        if not ok:
            if r["note"] in ("","原声","原声?"): r["note"]="待复核"
        elif r["note"]=="待复核": r["note"]=""
        progress(r,ok)
    sess_save()
    if SNAP[0]: job["msg"]="snap自动修复 %d 行"%SNAP[0]

def runjob(fn,kind=""):
    if job["busy"]: return False
    job.update(busy=True,done=0,total=0,msg="",phase="",stop=False,stopped=False,kind=kind)
    def w():
        try:
            _TLS.u=kind or "job"; _TLS.b=None; _TLS.snap=_time_map()   # 后台任务线程同样打审计标记
            fn()
        except Exception as e: job["msg"]="错误:"+str(e)[:200]
        finally:
            if job.get("stop"): job["stopped"]=True
            job["busy"]=False
    threading.Thread(target=w,daemon=True).start(); return True
def _stopped(): return bool(job.get("stop"))
FATAL_TTS_RE=__import__("re").compile(r"HTTP Error 40[123]|Payment Required|欠费|余额不足|额度不足|quota", __import__("re").I)
def _fatal_tts_err(e): return bool(FATAL_TTS_RE.search(str(e)))

def reload_project():
    """切换当前项目：重解析工作目录并刷新全部内存态。失败保持原项目状态，不崩服务。"""
    global SHOTMAP
    try:
        _paths(); load_cues(); load_script(); load_subs(); load(); coalesce_runs("switch")
        SHOTMAP={}
        try: sess_load()
        except Exception: pass
        return True
    except Exception as e:
        print("[reload_project] 切换失败(保持原项目):", str(e)[:160]); return False

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self,*a): pass
    def _j(self,obj,code=200):
        b=json.dumps(obj,ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def _file(self,p,ctype):
        if not os.path.exists(p): return self._j({"err":"404"},404)
        size=os.path.getsize(p); rng=self.headers.get("Range"); s=0; e=size-1
        if rng:
            m=re.match(r'bytes=(\d*)-(\d*)',rng)
            if m:
                s=int(m.group(1) or 0); e=int(m.group(2)) if m.group(2) else size-1
                if e>=size: e=size-1
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(e-s+1))
        self.send_header("Accept-Ranges","bytes")
        if rng: self.send_header("Content-Range","bytes %d-%d/%d"%(s,e,size))
        self.end_headers()
        CH=1024*1024  # 1MB chunks
        with open(p,"rb") as f:
            f.seek(s); remaining=e-s+1
            while remaining>0:
                chunk=f.read(min(CH,remaining))
                if not chunk: break
                self.wfile.write(chunk); remaining-=len(chunk)
    def do_HEAD(self):
        p=None
        if self.path.startswith("/media/movie"): p=SRC; ct="video/mp4"
        elif self.path.startswith("/media/audio/"): p=str(AUD/self.path.split("/")[-1]); ct="audio/wav"
        elif self.path.startswith("/media/clips/"):
            fn=self.path.split("/")[-1]; p=str(CLIPS/fn)
            ct="video/mp4" if fn.endswith(".mp4") else ("audio/mp4" if fn.endswith(".m4a") else "image/jpeg")
        if p and os.path.exists(p):
            size=os.path.getsize(p)
            self.send_response(200)
            self.send_header("Content-Type",ct); self.send_header("Content-Length",str(size))
            self.send_header("Accept-Ranges","bytes"); self.send_header("Cache-Control","no-store"); self.end_headers()
        else:
            self.send_response(404); self.send_header("Content-Length","0"); self.end_headers()
    def do_GET(self):
        try: self._get()
        except Exception as e:
            try: self._j({'err':str(e)[:120]},500)
            except Exception: pass
    def _get(self):
        u=self.path.split("?")[0]
        if u=="/":
            page=HTML.replace("__PID__",PINNED or "").replace("__MOVIE_NAME__",os.path.basename(SRC)).replace("__SRCW__",str(_src_wh()[0])).replace("__SRCH__",str(_src_wh()[1])).replace("__JSVER__",html_hash()).encode(); self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(page))); self.send_header("Cache-Control","no-store"); self.end_headers(); self.wfile.write(page)
        elif u=="/api/rows":
            qm=re.search(r'idx=(\d+)',self.path); only=int(qm.group(1)) if qm else None
            out=[]
            for r in L:
                if only and r["idx"]!=only: continue
                _fr=_wav_fresh(r["text"]) or _is_orig(r)
                d=adur_c(r["text"]) if _fr else None; has=bool(d) and _fr
                o=dict(r); o["adur"]=round(d,3) if d else None
                o["audio"]=("/media/audio/"+wav_of(r["text"]).name) if has else None
                o["clip"]=None; o["poster"]=None
                if str(r.get("note","")).startswith("原声") or _is_orig(r):
                    o["audio"]=None; o["adur"]=None
                    o["subs"]=SUBS.get(r["idx"])
                cid=r.get("cid",r["idx"])
                sg=row_sig(r)
                o["tts"]=bool(d) or _is_orig(r)
                o["mtxt"]=r.get("mtxt",r["text"])
                o["speed"]=r.get("speed","")
                o["bgv"]=r.get("bgv")
                o["bg_def"]=BG_DEF
                try: o["fac"]=round(row_factor(r),3)
                except Exception: o["fac"]=1.0
                try: o["avail"]=round(float(row_avail(r) or 0),3)
                except Exception: o["fac"]=1.0
                # 画面是否已匹配：解说行看 SESS 里有没有该 cid 的有效结果（原片行是切片、不走匹配）
                o["matched"]= (not _is_orig(r)) and (str(cid) in SESS.get("res",{}) or cid in SESS.get("res",{}))
                o["slice"]=sig_state("row%03d"%cid,sg)
                o["prev"]=sig_state("prev%03d"%cid,prev_sig(r))
                pvf=CLIPS/("prev%03d.mp4"%cid)
                o["prevurl"]=("/media/clips/%s?t=%d"%(pvf.name,int(pvf.stat().st_mtime))) if (pvf.exists() and o["prev"]=="ok") else None
                cp=CLIPS/("row%03d.mp4"%cid)
                if cp.exists():
                    o["clip"]="/media/clips/%s?t=%d"%(cp.name,int(cp.stat().st_mtime))
                    jp=CLIPS/("row%03d.jpg"%cid)
                    if not jp.exists() and not job["busy"]:
                        try: make_poster(cid)
                        except Exception: pass
                    if jp.exists(): o["poster"]="/media/clips/%s?t=%d"%(jp.name,int(jp.stat().st_mtime))
                out.append(o)
            self._j(out)
        elif u=="/api/status": self._j(job)
        elif u=="/api/version": self._j({"v":html_hash()})
        elif u=="/api/voices":
            _,_,_,vs=_moss_cfg(); v=voice_sel()
            bk,bs,bvoices=_baidu_cfg()
            opts=[{"label":"旁白(默认)","mode":"edge","voice_id":""}]
            if bk and bs: opts+=[{"label":nm,"mode":"baidu","voice_id":vid} for nm,vid in bvoices.items()]
            opts+=[{"label":nm,"mode":"moss","voice_id":vid} for nm,vid in vs.items()]
            self._j({"options":opts,"current":v,"rate":RATE,"bg_def":BG_DEF})
        elif u=="/api/preview_fixed":
            _q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            _m=(_q.get("mode") or ["edge"])[0]; _v=(_q.get("voice_id") or [""])[0]; _s=(_q.get("spd") or [RATE])[0]
            try: self._file(str(_preview_fixed_fp(_m,_v,_s)),"audio/mpeg")
            except Exception as e: self._j({"err":str(e)[:120]},500)
        elif u=="/api/finals":
            fs=[]
            for f in sorted((GEN/"输出").glob("*.mp4"),key=lambda x:-x.stat().st_mtime):
                fs.append({"name":f.name,"mtime":int(f.stat().st_mtime)})
            self._j(fs)
        elif u.startswith("/media/movie"):
            self._file(SRC,"video/mp4")
        elif u.startswith("/media/audio/"): self._file(str(AUD/u.split("/")[-1]),"audio/wav")
        elif u.startswith("/media/clips/"):
            fn=u.split("/")[-1]; self._file(str(CLIPS/fn),"video/mp4" if fn.endswith(".mp4") else ("audio/mp4" if fn.endswith(".m4a") else "image/jpeg"))
        else: self._j({"err":"404"},404)
    def do_POST(self):
        n=int(self.headers.get("Content-Length",0)); body=json.loads(self.rfile.read(n) or b"{}")
        u=self.path.split("?")[0]   # 剥掉 query：网关按 ?project= 路由会带上查询串，不剥会匹配不到 /api/*
        api_enter(u,body)
        if u=="/api/use_project":
            if PINNED: self._j({"ok":True,"pinned":True}); return   # 钉死 worker 恒在本项目，忽略切换请求
            if job["busy"]:
                self._j({"ok":False,"busy":True,"err":"工作台正忙，请等待当前任务完成后再切换项目"}); return
            with lock: ok=reload_project()
            if not ok: self._j({"ok":False,"err":"项目加载失败(缺anchors等)，已保持原项目"},500); return
            self._j({"ok":True,"rows":len(L),"ver":PR.get("ver",""),"src":os.path.basename(str(SRC))}); return
        if u=="/api/reload":
            load(); coalesce_runs("reload"); n=resync_slices()
            if body.get("regen"): regen_subs()   # 整表重置后按新时间重算原片字幕条
            self._j({"ok":True,"rows":len(L),"reslice":n})
        elif u=="/api/set_voice":
            _vs(VOICE_SEL,{"mode":body.get("mode","edge"),"voice_id":body.get("voice_id",""),"label":body.get("label","")})
            self._j({"ok":True})
        elif u=="/api/set_bgdef":
            global BG_DEF
            try: n=float(body.get("v",0))
            except Exception: n=0.0
            if n>1: n=n/100.0
            BG_DEF=max(0.0,min(1.0,n))
            PR["bg_def"]="%.3f"%BG_DEF
            try:
                pp=_pf.active_profile_path(); d=json.loads(pp.read_text(encoding="utf-8")); d["bg_def"]="%.3f"%BG_DEF
                pp.write_text(json.dumps(d,ensure_ascii=False,indent=1),encoding="utf-8")
            except Exception: pass
            self._j({"ok":True,"bg_def":BG_DEF})
        elif u=="/api/set_rate":
            r=(body.get("rate") or "").strip()
            if _apply_rate(r):
                PR["rate"]=r
                try:
                    pp=_pf.active_profile_path(); d=json.loads(pp.read_text(encoding="utf-8")); d["rate"]=r
                    pp.write_text(json.dumps(d,ensure_ascii=False,indent=1),encoding="utf-8")
                except Exception: pass
                self._j({"ok":True,"rate":RATE})
            else: self._j({"ok":False,"err":"语速格式不合法"})
        elif u=="/api/set_subs":
            idx=int(body["idx"]); cues=body.get("cues") or []
            d={"subs":{},"win":{}}
            try: d=json.loads(_pf.subs_fp(PR["ver"]).read_text(encoding="utf-8"))
            except Exception: pass
            clean=[[round(float(c[0]),3),round(float(c[1]),3),str(c[2]).strip()] for c in cues if len(c)>=3 and str(c[2]).strip()]
            _m=set(int(x) for x in d.get("manual",[]))
            if clean:
                d["subs"][str(idx)]=clean; _m.add(idx)          # 真正改了逐句时间戳才打 manual
            elif body.get("clear"):
                d["subs"].pop(str(idx),None); d["win"].pop(str(idx),None); _m.discard(idx)
            else:
                # 空内容＝没填/解析失败：绝不清空，也不打 manual（否则失焦一次就永久丢字幕且再不定位置）
                self._j({"ok":False,"err":"未填任何字幕行，已保持原样","subs":SUBS.get(idx,[])}); return
            _pf.mid_dir().mkdir(parents=True,exist_ok=True)
            d["manual"]=sorted(_m)
            _pf.subs_fp(PR["ver"]).write_text(json.dumps(d,ensure_ascii=False),encoding="utf-8")
            load_subs()
            _r=next((x for x in L if x["idx"]==idx),None)
            if _r:
                _c=_r.get("cid",idx)
                for ext in (".mp4",".sig"):
                    (CLIPS/("prev%03d%s"%(_c,ext))).unlink(missing_ok=True)
            self._j({"ok":True,"subs":SUBS.get(idx,[])})
        elif u=="/api/set":
            for r in L:
                if r["idx"]==int(body["idx"]):
                    old_start=float(r["start"]); old_end=float(r["end"])
                    for k in ("text","start","end","note","speed","cx","cy","cw","ch"):
                        if k in body: r[k]=body[k] if k not in ("text","speed") else str(body[k]).strip()
                    if "bgv" in body:
                        _bv=str(body["bgv"]).strip().replace("%","")
                        if _bv=="": r.pop("bgv",None)
                        else:
                            try:
                                _bvf=float(_bv)
                                if _bvf>1: _bvf=_bvf/100.0
                                r["bgv"]=round(max(0.0,min(1.0,_bvf)),3)
                            except Exception: r.pop("bgv",None)
                    sp=str(r.get("speed","")).strip()
                    if sp not in ("","off"):
                        try: r["speed"]="%.2f"%max(0.5,min(2.0,float(sp)))
                        except Exception: r["speed"]=""
                    r["start"]=float(r["start"]); r["end"]=float(r["end"])
                    for _kk in ("cx","cy","cw","ch"):
                        if _kk in body:
                            try: r[_kk]=int(float(body[_kk]))
                            except Exception: pass
                    isR=_is_orig(r)
                    if not isR:
                        if ("start" in body)!=("end" in body):
                            gap=old_end-old_start
                            if gap<=0:
                                d=adur(r["text"]); gap=(d+GAP) if d else 1.5
                            if "start" in body: r["end"]=round(r["start"]+gap,3)
                            else: r["start"]=round(r["end"]-gap,3)
                    if r["end"]<=r["start"]: r["end"]=round(r["start"]+0.5,3)
                    if ("start" in body or "end" in body) and not str(r.get("speed","") or "").strip():
                        r["speed"]="1.00"
                    if "start" in body or "end" in body: r.pop("_snapf",None)
                    save()
                    if isR and ("start" in body or "end" in body):
                        # 调整原片时间戳 → 自动重取新范围内 SRT 的全部台词及各自时间戳（唯一行为，无开关）
                        regen_subs({r["idx"]}, refetch={r["idx"]})
            self._j({"ok":True,"merged":coalesce_runs("set")})
        elif u=="/api/preview":
            r=next((x for x in L if x["idx"]==int(body.get("idx",-1))),None)
            if not r: self._j({"ok":False,"msg":"无此行"},404)
            elif not _is_orig(r) and not _wav_fresh(r["text"]):
                self._j({"ok":False,"msg":"缺TTS音频，先点🔊"})
            else:
                try:
                    cid=r.get("cid",r["idx"])
                    seg=CLIPS/("prev%03d.mp4"%cid)
                    # 缓存：仅当裁剪框/字幕/音频/渲染版本变化才重渲，否则直接复用已有 prev（秒开，不必再等渲染）
                    _hit = sig_state("prev%03d"%cid,prev_sig(r))=="ok"
                    if not _hit:
                        render_row(r,str(seg)); write_sig("prev%03d"%cid,prev_sig(r))
                    self._j({"ok":True,"url":"/media/clips/%s?t=%d"%(seg.name,int(seg.stat().st_mtime)),"cached":_hit})
                except Exception as e:
                    self._j({"ok":False,"msg":str(e)[-160:]})
        elif u=="/api/tts":
            idx=body.get("idx")
            ids=None if idx=="all" else (set(int(x) for x in idx) if isinstance(idx,list) else {int(idx)})
            todo=[r for r in L if (ids is None or r["idx"] in ids) and not _is_orig(r)]
            def fn():
                import concurrent.futures as cf
                job["total"]=len(todo)
                lock=threading.Lock(); cnt=[0]; chg=[]; fails=[]; fatal=[None]
                def one(r):
                    if _stopped(): return
                    try:
                        if not _wav_fresh(r["text"]): tts_ensure(r["text"])
                    except Exception as e:
                        if "已停止" in str(e): return
                        if _fatal_tts_err(e):
                            with lock:
                                if not fatal[0]: fatal[0]=str(e)[:80]; job["stop"]=True
                            return
                        with lock:
                            fails.append((r["idx"],str(e)[:90])); cnt[0]+=1; job["done"]=cnt[0]
                        return
                    with lock: _AD.pop(r["text"],None)
                    d=adur(r["text"])
                    if d and float(r["start"])>0:
                        ne=round(float(r["start"])+d+GAP,3)
                        if abs(ne-float(r["end"]))>0.004:
                            r["end"]=ne
                            with lock: chg.append(r)
                    with lock:
                        cnt[0]+=1; job["done"]=cnt[0]
                with cf.ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(one,todo))
                if fatal[0]:
                    save()
                    job["msg"]="❌ 配音中止（额度/权限）：%s｜已完成 %d/%d 行，其余未跑——处理后重新点【音频生成】自动续跑"%(fatal[0],cnt[0],len(todo))
                    return
                if chg and not _stopped():
                    job["phase"]="重切画面"; job["total"]=len(chg); job["done"]=0
                    for k,r in enumerate(chg,1):
                        if _stopped(): break
                        try: slice_clip(r)
                        except Exception: pass
                        job["done"]=k
                save()
                if fails:
                    _ids="、".join(str(i) for i,_ in sorted(fails)[:10])+("…" if len(fails)>10 else "")
                    job["msg"]="配音失败 %d 行（第 %s 行）— %s"%(len(fails),_ids,fails[0][1])
            if runjob(fn,"tts"): self._j({"started":len(todo)})
            else: self._j({"ok":False,"msg":"已有任务进行中，请等待完成"})
        elif u=="/api/repack":
            def fn():
                import concurrent.futures as _cf
                lk=threading.Lock()
                ch=pack_timeline()
                try:
                    _fch=flash_fix()
                    if _fch:
                        _ids={r["idx"] for r in ch}
                        ch=ch+[r for r in _fch if r["idx"] not in _ids]
                except Exception as _e: print("[flash-fix] repack:",str(_e)[:120])
                save()
                if ch:
                    job["phase"]="切片"; job["total"]=len(ch); job["done"]=0
                    def _s(r):
                        if job.get("stop"): return
                        try: slice_clip(r)
                        except Exception: pass
                        with lk: job["done"]+=1
                    with _cf.ThreadPoolExecutor(max_workers=4) as ex: list(ex.map(_s,ch))
                job["msg"]="吸附重排 %d 行"%len(ch)
            if runjob(fn,"repack"): self._j({"ok":True})
            else: self._j({"ok":False,"msg":"任务进行中"})
        elif u=="/api/rematch":
            ids=set(int(x) for x in body.get("idx",[]))
            todo=[r for r in L if r["idx"] in ids]
            if not todo: self._j({"ok":False,"msg":"无勾选行"}); return
            mt=[r for r in todo if not _is_orig(r) and not _wav_fresh(r["text"])]
            if mt:
                _t="、".join(str(r["idx"]) for r in mt[:8])+("…" if len(mt)>8 else "")
                self._j({"ok":False,"msg":"%d 行还没生成音频(第 %s 行)，请先点『音频生成』再匹配"% (len(mt),_t)}); return
            _res0=SESS.get("res") or {}; _tx0=SESS.get("texts") or {}
            pend_any=any(r.get("cid",r["idx"]) not in _res0 or _tx0.get(str(r.get("cid",r["idx"])))!=r["text"] for r in todo)
            def fn():
                job["total"]=len(todo); job["done"]=0
                def prog(r,ok):
                    with lock:
                        if ok: r["_slice"]=1
                        else: r["note"]="待复核"
                        job["done"]+=1
                run_rematch(todo,prog,force_new=bool(body.get("new")) or not pend_any)
                pch=pack_timeline()
                try:
                    _fch=flash_fix()
                    if _fch:
                        _ids={r["idx"] for r in pch}
                        pch=pch+[r for r in _fch if r["idx"] not in _ids]
                except Exception as _e: print("[flash-fix] rematch:",str(_e)[:120])
                save()
                import concurrent.futures as _cf
                als=set(int(x) for x in body.get("also_slice",[]))
                seen=set()
                sl=[]
                for r in [x for x in todo if x.get("_slice")]+[r for r in L if r["idx"] in als]+pch:
                    if r["idx"] not in seen: seen.add(r["idx"]); sl.append(r)
                if sl and not job.get("stop"):
                    job["phase"]="切片"; job["total"]=len(sl); job["done"]=0
                    def _s(r):
                        if job.get("stop"): return
                        try: slice_clip(r)
                        except Exception:
                            with lock: job["skips"]=job.get("skips",0)+1
                        with lock: job["done"]+=1
                    with _cf.ThreadPoolExecutor(max_workers=4) as ex:
                        list(ex.map(_s,sl))
                job["phase"]="完成"
            if runjob(fn,"rematch"): self._j({"ok":True,"started":len(todo)})
            else: self._j({"ok":False,"msg":"已有任务进行中，请等待完成"})
        elif u=="/api/slice":
            idx=body.get("idx")
            ids=None if idx=="all" else (set(int(x) for x in idx) if isinstance(idx,list) else {int(idx)})
            todo=[r for r in L if (ids is None or r["idx"] in ids)]
            def fn():
                job["total"]=len(todo)
                for i,r in enumerate(todo):
                    if job.get("stop"): break
                    slice_clip(r); job["done"]=i+1
            if runjob(fn,"slice"): self._j({"started":len(todo)})
            else: self._j({"ok":False,"msg":"任务进行中，稍后自动重试"})
        elif u=="/api/render":
            out=(pathlib.Path(OUT)/"预览"/"解说_人工预览.mp4") if body.get("limit") else OUT/"解说_人工版.mp4"
            pathlib.Path(out).parent.mkdir(parents=True,exist_ok=True)   # 预览片也归 产物/成片/预览，不散在工程里
            lim=body.get("limit")
            STOP["v"]=False
            def fn(): render(out,lim)
            if runjob(fn,"render"): self._j({"started":True,"out":str(out)})
            else: self._j({"ok":False,"msg":"已有任务进行中（可能正在渲染/批量生成），请等待"})
        elif u=="/api/stop":
            STOP["v"]=True; job["stop"]=True
            self._j({"ok":True,"busy":bool(job.get("busy")),"kind":job.get("kind",""),
                     "done":job.get("done",0),"total":job.get("total",0)}); return
        elif u=="/api/insert":
            row_type=body.get("type","narr")
            if row_type=="orig":
                txt="【原声】原片"; note="原声"
            else:
                txt="新句子"; note=""
            new_cid=max((r.get("cid",r["idx"]) for r in L),default=0)+1
            if "before" in body:
                i=int(body["before"]); pos=next((k for k,r in enumerate(L) if r["idx"]==i),0)
                ref=L[pos] if pos<len(L) else {"start":0.0}
                st=round(float(ref.get("start",0.0)),3)
                L.insert(pos,{"idx":0,"cid":new_cid,"text":txt,"start":st,"end":round(st+1.5,3),"note":note,"mtxt":""})
            else:
                i=int(body.get("after",0)); pos=next((k for k,r in enumerate(L) if r["idx"]==i),len(L)-1)
                prev=L[pos] if L else {"end":0.0}
                L.insert(pos+1,{"idx":0,"cid":new_cid,"text":txt,"start":round(float(prev["end"]),3),"end":round(float(prev["end"])+1.5,3),"note":note})
            renum(); save(); coalesce_runs("insert"); self._j({"rows":len(L)})
        elif u=="/api/merge_orig":
            _i=int(body.get("idx",0))
            def _iso(rr): return _is_orig(rr)
            _p=None
            for n,rr in enumerate(L):
                if rr["idx"]-_i==0: _p=n; break
            if _p is None or not _iso(L[_p]): self._j({"ok":False,"err":"不是原片行"}); return
            a=_p
            while a>0 and _iso(L[a-1]) and _touch(L[a-1],L[a]): a-=1
            b=_p
            while b+1<len(L) and _iso(L[b+1]) and _touch(L[b],L[b+1]): b+=1
            if b<=a: self._j({"ok":False,"err":"没有相邻原片行可合并"}); return
            grp=L[a:b+1]
            ss=[float(r["start"]) for r in grp if float(r.get("start") or 0)>0.01]
            ee=[float(r["end"]) for r in grp if float(r.get("end") or 0)>0.01]
            s0=round(min(ss),3) if ss else 0.0
            s1=round(max(ee),3) if ee else round(s0+0.5,3)
            if s1<=s0: s1=round(s0+0.5,3)
            head=grp[0]
            for rr in grp[1:]:
                c=rr.get("cid",rr["idx"])
                for ext in (".mp4",".jpg",".m4a",".sig"):
                    (CLIPS/("row%03d%s"%(c,ext))).unlink(missing_ok=True)
                for ext in (".mp4",".sig"):
                    (CLIPS/("prev%03d%s"%(c,ext))).unlink(missing_ok=True)
            head["start"]=s0; head["end"]=s1; head["note"]="原声"
            head["text"]="【原声】%.1f-%.1f"%(s0,s1)
            L[a+1:b+1]=[]
            renum(); save()
            regen_subs({head["idx"]})
            c=head.get("cid",head["idx"])
            for ext in (".mp4",".sig"):
                (CLIPS/("prev%03d%s"%(c,ext))).unlink(missing_ok=True)
            self._j({"ok":True,"idx":head["idx"],"start":s0,"end":s1,"merged":b-a+1})
        elif u=="/api/delete":
            del_idx=int(body["idx"])
            del_row=next((r for r in L if r["idx"]==del_idx), None)
            if del_row is None:
                self._j({"ok":False,"err":"row not found"}); return
            del_cid=del_row.get("cid",del_idx)
            # remove deleted row's clips
            for ext in (".mp4",".jpg",".m4a",".sig"):
                (CLIPS / ("row%03d%s" % (del_cid, ext))).unlink(missing_ok=True)
            for ext in (".mp4",".sig"):
                (CLIPS / ("prev%03d%s" % (del_cid, ext))).unlink(missing_ok=True)
            L[:]=[r for r in L if r["idx"]!=del_idx]
            renum(); save(); coalesce_runs("delete"); self._j({"rows":len(L)})
        elif u=="/api/redo":
            ok=pop_redo(); load(); normalize_after_replace("redo"); n=resync_slices(); self._j({"ok":ok,"rows":len(L),"reslice":n})
        elif u=="/api/undo":
            ok=pop_undo(); load(); normalize_after_replace("undo"); n=resync_slices(); self._j({"ok":ok,"rows":len(L),"reslice":n})
        elif u=="/api/invalidate":
            ids=set(int(x) for x in body.get("idx",[]))
            kt=set(int(x) for x in body.get("keep_times",[]))
            for r in L:
                if r["idx"] in ids:
                    _keep = r["idx"] in kt
                    if not _keep: r["start"]=0.0; r["end"]=0.0
                    if r["note"]=="待复核": r["note"]=""
                    # keep_times=原片行：切片由 resync_slices 按 SRT 时间确定性产出，invalidate 不得删（否则异步切片刚做完就被删=要手动画面匹配）
                    _dels=[CLIPS/("prev%03d.mp4"%r["idx"]),CLIPS/("prev%03d.sig"%r["idx"])]
                    if not _keep:
                        _dels=[CLIPS/("row%03d.mp4"%r["idx"]),CLIPS/("row%03d.sig"%r["idx"]),CLIPS/("row%03d.jpg"%r["idx"])]+_dels
                    for q in _dels:
                        try:
                            if q.exists(): q.unlink()
                        except Exception: pass
            save()
            if body.get("all"):
                import time as _tt
                SESS["res"]={}; SESS["texts"]={}; SESS["epoch"]=_tt.time()
            else:
                for i in ids:
                    SESS["res"].pop(i,None); SESS["texts"].pop(str(i),None)
            sess_save()
            self._j({"ok":True,"n":len(ids)})
        else: self._j({"err":"404"},404)

HTML=r"""<!doctype html><html><head><meta charset="utf-8"><title>剪辑工作台</title><style>
body{font-family:-apple-system;margin:0;background:#111;color:#ddd;min-width:1080px}table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px}
th,td{border-bottom:1px solid #333;border-right:1px solid #333;padding:2px 5px;vertical-align:middle}th{background:#1b1b1b;position:sticky;top:52px;z-index:8;white-space:nowrap;padding:3px 6px}
th:first-child,td:first-child{width:36px;text-align:center}
input{background:#222;color:#eee;border:1px solid #444;width:84px;font-family:inherit;font-size:13px}input.tc{width:110px}input.txt{width:250px}input.short{border-color:#e05a5a}
button{background:#2d5aa0;color:#fff;border:0;border-radius:4px;padding:2px 8px;cursor:pointer;margin:1px}
button.g{background:#2a7a3a}button.del{background:#7a2a2a}button.run{background:#b04130;color:#fff;opacity:1!important;animation:runpulse 1.6s ease-in-out infinite}button.run:hover{background:#cf5340}.bprog{font-variant-numeric:tabular-nums}button.run.stopreq{background:#6b2f26;animation:none}@keyframes runpulse{50%{box-shadow:0 0 0 3px rgba(207,83,64,.30)}}#bar{position:sticky;top:0;z-index:9;padding:8px 0;box-sizing:border-box;display:flex;align-items:center;gap:6px;flex-wrap:nowrap;background:#181818;border:0;border-bottom:1px solid #333}
#bar>*{flex:0 0 auto}
#bar #q{flex:0 1 130px;min-width:70px}          /* 唯一可伸缩的项：窄屏时搜索框先缩短 */
#bar .rgrp{margin-left:auto;display:flex;gap:6px;flex:0 0 auto}
#bar #q{flex:0 1 130px;min-width:80px}
video{height:150px;width:268px;cursor:pointer;background:#000}.play{width:26px}
td.tcell{cursor:cell;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:460px}
.subcell{white-space:normal;overflow:visible;text-overflow:clip;line-height:1.5}
td.num{font-variant-numeric:tabular-nums;color:#cfe3ff}td.short{color:#e08585}td.ridx{color:#889;text-align:center}
input.edit{background:#3b4763;color:#fff;border:2px solid #4a90d9;width:100%;font-size:13px;font-family:inherit;outline:none;border-radius:2px}
.orgtag{color:#c8860d}

.subln{cursor:pointer}.subln:hover{text-decoration:underline dotted #6d7684}tr.cksel td{background:#1d3a5f}tr.cksel td:first-child{color:#9ecbff}tr.now td{background:#15301c}tr.now td:first-child{color:#7fd68a}#corner{cursor:pointer;color:#888}.badge{background:#e05a5a;color:#fff;border-radius:8px;padding:0 5px;font-size:10px;margin-left:3px}#corner:hover{background:#2d5aa0;color:#fff}
button.pb{background:#333;color:#ccc;padding:2px 7px;font-size:12px;border-radius:4px}
button.pb:hover{background:#3d4560}
#toast{position:fixed;bottom:80px;left:50%;transform:translateX(-50%);background:#2d5aa0;color:#fff;padding:9px 20px;border-radius:6px;font-size:13px;z-index:400;opacity:0;transition:opacity .3s;pointer-events:none;box-shadow:0 6px 18px rgba(0,0,0,.5)}
#toast.show{opacity:1}button.playrow{background:#2d5aa0;color:#fff}#ctx div{padding:6px 14px;cursor:pointer}#ctx div:hover{background:#2d5aa0}#ctx .danger{color:#e8a5a5}button.pb.ok{background:#1e4d26;color:#8fd69a}button.pb.warn{background:#7a5a1e;color:#ffd27a}button.pb.del{background:#5a2424;color:#e8a5a5}#plyv{aspect-ratio:1080/606}#plyv,#qplyv{will-change:transform;transform:translateZ(0);backface-visibility:hidden}#plyv::-webkit-media-controls-enclosure,#qplyv::-webkit-media-controls-enclosure{opacity:0;transition:opacity .18s}#plyv:hover::-webkit-media-controls-enclosure,#qplyv:hover::-webkit-media-controls-enclosure{opacity:1}
#ply{min-width:240px;max-width:1080px}
.cropwrap{position:relative;display:inline-block;line-height:0;background:#000;vertical-align:top;overflow:hidden;container-type:inline-size;width:268px;height:calc(268px*var(--sar,0.5611))}

.cropwrap video{width:268px;height:100%;object-fit:fill;display:block}
.cropbox{position:absolute;box-shadow:inset 0 0 0 1px rgba(255,210,74,.85),0 0 0 2000px rgba(0,0,0,.4);pointer-events:none;z-index:4}
.hnd{position:absolute;background:transparent;z-index:8;pointer-events:auto;touch-action:none}
.mvzone{position:absolute;inset:0;cursor:move;z-index:1;pointer-events:auto}
.hnd.n{left:34px;right:34px;top:0;height:10px;cursor:ns-resize}.hnd.s{left:34px;right:34px;bottom:0;height:10px;cursor:ns-resize}.hnd.w{top:34px;bottom:34px;left:0;width:10px;cursor:ew-resize}.hnd.e{top:34px;bottom:34px;right:0;width:10px;cursor:ew-resize}.hnd.nw{left:0;top:0;width:34px;height:34px;cursor:nwse-resize}.hnd.ne{right:0;top:0;width:34px;height:34px;cursor:nesw-resize}.hnd.sw{left:0;bottom:0;width:34px;height:34px;cursor:nesw-resize}.hnd.se{right:0;bottom:0;width:34px;height:34px;cursor:nwse-resize}

.cropline{position:absolute;left:0;right:0;height:0;border-top:1px solid #ffd24a;cursor:ns-resize;z-index:6;touch-action:none}
.cropline::after{content:"";position:absolute;left:0;right:0;top:-5px;height:10px}
.capline{position:absolute;left:2px;right:2px;color:#fff;font-size:3.4cqw;text-align:center;text-shadow:0 1px 2px #000,0 0 3px #000;z-index:5;pointer-events:none;line-height:1.2;transform:translateY(4px)}
.guidebox{position:absolute;left:0;right:0;top:7.43%;bottom:24.1%;border:1px solid rgba(255,210,74,.8);box-shadow:0 0 0 3000px rgba(0,0,0,.4);pointer-events:none;z-index:4}
.guideline{position:absolute;left:0;right:0;height:0;border-top:1px solid #ffd24a;z-index:6;pointer-events:none}
.vidwrap{container-type:inline-size}
.vidwrap{background:#000}
.guidecap{position:absolute;left:0;right:0;background:#000;color:#fff;font-size:3.4cqw;text-align:center;display:flex;align-items:center;justify-content:center;padding:0 6px;z-index:6;pointer-events:none;line-height:1.2}
#vpanel{display:inline-flex;align-items:center;gap:10px;vertical-align:middle;margin-right:10px;font-size:12px}
#vpanel .vdd{position:relative}
#vpanel #vddCur{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:70px}
#vpanel .vdd-btn{display:inline-flex;align-items:center;justify-content:space-between;gap:6px;flex:0 0 auto;width:104px;background:#161b23;border:1px solid #2a3340;border-radius:8px;padding:5px 10px;cursor:pointer;color:#dbe2ec;white-space:nowrap;font-weight:600}
#vpanel .vdd-btn:hover{border-color:#3a4658}
#vpanel .vdd-caret{color:#7a8798;font-style:normal;font-size:10px}
#vpanel .vdd-list{position:absolute;top:calc(100% + 2px);left:0;z-index:60;background:#12161d;border:1px solid #2a3340;border-radius:8px;box-shadow:0 10px 28px rgba(0,0,0,.6);padding:4px;min-width:230px;max-height:60vh;overflow:auto}
#vpanel .vdd-row{display:flex;align-items:center;gap:8px;padding:4px 8px;border-radius:6px;cursor:pointer;white-space:nowrap}
#vpanel .vdd-row:hover{background:#1c2230}
#vpanel .vdd-row.on{background:#2a1622;color:#ffd0e4}
#vpanel .vpp{background:#16324f;color:#bfe0ff;border:none;border-radius:50%;width:24px;height:24px;cursor:pointer;font-size:11px;line-height:1;flex:0 0 auto}
#vpanel .vpp:hover{background:#1d4468}
#vpanel .vpname{color:#dbe2ec;flex:1;min-width:0}
#vpanel .vtag{font-style:normal;color:#c2497a;font-size:10px;margin-left:4px}
#vpanel .vspd{display:inline-flex;align-items:center;gap:4px;color:#e6ebf2;font-weight:600;white-space:nowrap}
#vpanel .vspd input{width:26px;background:#161b23;color:#dbe2ec;border:1px solid #2a3340;border-radius:6px;padding:4px 6px;font-size:12px;text-align:right}
#vpanel .vspd .pct{color:#7a8798}

/* ══ 与「创作台」统一的设计语言（261209）══
   只做一件事：把颜色/圆角/描边/阴影/字体/焦点对齐 ①② 的规范。
   刻意不动任何垂直尺寸——#bar 的高度被 th{top:52px} 依赖，改按钮内边距会让吸顶表头错位。 */
:root{--s-bg:#0b0e13;--s-panel:#11161f;--s-head:#151b25;--s-line:rgba(255,255,255,.085);--s-line2:rgba(255,255,255,.14);
  --s-txt:#e6ebf2;--s-dim:#aab6c8;--s-acc:#7aa5ff;--s-pri1:#2b6bff;--s-pri2:#1f52d6;
  --s-ok1:#37a257;--s-ok2:#2f8f4e;--s-dan1:#c04a48;--s-dan2:#a03a3a;--s-r:8px;
  --s-ease:cubic-bezier(.2,.7,.3,1)}
html{color-scheme:dark}
body{background:var(--s-bg);color:var(--s-txt);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
#bar{background:linear-gradient(180deg,rgba(255,255,255,.035),rgba(255,255,255,0)),var(--s-panel);
  border:0;border-bottom:1px solid var(--s-line);box-shadow:0 1px 2px rgba(0,0,0,.4)}
th,td{border-color:var(--s-line)}
th{background:var(--s-head);color:var(--s-dim);font-weight:600;letter-spacing:.02em}
#corner{color:var(--s-dim)}
button{background:linear-gradient(180deg,var(--s-pri1),var(--s-pri2));color:#fff;
  border:1px solid rgba(255,255,255,.16);border-radius:var(--s-r);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.14),0 1px 2px rgba(0,0,0,.4);
  transition:filter .16s var(--s-ease),transform .1s var(--s-ease),box-shadow .16s var(--s-ease)}
button:hover{filter:brightness(1.14)}
button:active{transform:translateY(1px);box-shadow:inset 0 1px 2px rgba(0,0,0,.4)}
button.g{background:linear-gradient(180deg,var(--s-ok1),var(--s-ok2))}
button.del{background:linear-gradient(180deg,var(--s-dan1),var(--s-dan2))}
button.run{background:linear-gradient(180deg,#d1543f,#b04130)}   /* 保留脉冲动画与"正在跑"语义 */
button.pb,button.play{background:#1b2230;color:var(--s-dim);border-color:var(--s-line2);box-shadow:none}
button.pb:hover,button.play:hover{background:#222c3d;color:var(--s-txt);border-color:rgba(122,165,255,.4)}
button.pb.ok{background:linear-gradient(180deg,var(--s-ok1),var(--s-ok2));color:#fff}
input,select{background:#0d1218;color:var(--s-txt);border:1px solid var(--s-line2);border-radius:6px}
input:focus,select:focus{outline:2px solid var(--s-acc);outline-offset:1px}
input.edit{background:#16233a;border:2px solid var(--s-acc);border-radius:6px;color:#fff}
input.short{border-color:var(--s-dan1)}
td.short{color:#f0938f}td.num{color:#cfe3ff}td.ridx{color:var(--s-dim)}
tr.cksel td{background:rgba(122,165,255,.14)}
tr.cksel td:first-child{color:#dbe9ff}
tr.now td{background:rgba(95,207,138,.13)}
tr.now td:first-child{color:#8fe0a6}
.orgtag{color:#e8bb6a}
#toast{background:#1d2c46;color:#eaf1ff;border:1px solid var(--s-line2);border-radius:9px;
  box-shadow:0 10px 30px rgba(0,0,0,.55)}
#ctx{background:var(--s-panel);border:1px solid var(--s-line2);border-radius:10px;
  box-shadow:0 14px 36px rgba(0,0,0,.6);overflow:hidden}
#ctx div:hover{background:rgba(122,165,255,.16)}
.badge{background:rgba(122,165,255,.22);color:#eaf1ff;border:1px solid rgba(122,165,255,.34);border-radius:6px}
</style></head><body>
<div id=bar>
<div id=vpanel></div>
<button class=g id=btts onclick=batchTts() title="为勾选的行生成TTS（不勾选会提示）；运行中再点一次=停止">音频生成<sup class=badge id=bdTts style=display:none></sup></button>
<button class=g id=bslc onclick=batchMatch() title="为勾选的行生成/更新匹配片段；运行中再点一次=停止">画面匹配</button>
<button onclick=undo() title="撤销">↶</button><button onclick=redo() title="重做（取消撤销）">↷</button><button onclick=copyCrop() title="复制基准行裁剪框">⧉复制框</button><button onclick=pasteCrop() title="粘贴到选中行">⎘粘贴框</button>
<input id=q placeholder="🔎 搜索解说词…" style="width:150px" oninput=draw()>
<select id=flt onchange=draw() style="background:#222;color:#eee;border:1px solid #444;border-radius:4px;font-size:13px">
<option value=all>全部</option>
<option value=narr>解说行</option><option value=R>原片行</option><option value=notts>音频未生成</option><option value=nomatch>画面未匹配</option>
</select>
<span id=cnt style="color:#777;font-size:12px"></span>
<span class=rgrp><button style="background:#5b53c9" onclick=togglePly() title="打开/关闭原片对照窗">📺 原片</button>
<button class=g id=prevbtn onclick=preview() title="按行连播切片预览（零渲染）· 预览中点行即跳转">👁 预览</button>
<button style="background:#a8712a" id=brdr onclick=renderAll() title="渲染完整成片 输出/解说_人工版.mp4">渲染成片</button> <span id=st></span></span></div>
<div id=ply style="display:none;position:fixed;right:18px;bottom:18px;z-index:200;background:#181818;border:1px solid #444;border-radius:8px;box-shadow:0 10px 34px rgba(0,0,0,.6);will-change:transform;user-select:none;width:336px">
<div id=plyhead style="cursor:move;padding:6px 10px;background:#1b1b1b;border-bottom:1px solid #333;display:flex;gap:10px;align-items:center;border-radius:8px 8px 0 0">
<b id=plytag style="font-size:13px">📺 __MOVIE_NAME__</b>

<button style="background:#a03a3a" onclick=togglePly()>✕</button></div>
<div class=vidwrap id=plywrap style="position:relative;line-height:0;overflow:hidden;border-radius:0 0 8px 8px"><video id=plyv preload=metadata controls style="display:block;width:100%;height:auto;background:#000"></video><div class=guidebox></div><div class=guideline></div><div class=guidecap></div></div>
<div id=grip title="拖动调整大小" style="position:absolute;right:1px;bottom:1px;width:16px;height:16px;cursor:nwse-resize;border-right:3px solid #6a4da0;border-bottom:3px solid #6a4da0;border-radius:0 0 8px 0"></div></div>
<div id=qply style="display:none;position:fixed;left:18px;bottom:18px;z-index:200;background:#181818;border:1px solid #444;border-radius:8px;box-shadow:0 10px 34px rgba(0,0,0,.6);user-select:none;width:336px;min-width:240px;max-width:1080px">
<div id=qhead style="cursor:move;padding:6px 40px 6px 10px;background:#1b1b1b;border-bottom:1px solid #333;display:flex;gap:10px;align-items:center;border-radius:8px 8px 0 0">
<b id=qtag style="font-size:13px">👁 预览</b><button id=qmode onclick=toggleQMode() title="快速=播切片+叠字幕(不渲染,瞬时)；精确=渲染成片同款(首次略慢)" style="font-size:11px;margin-left:6px;background:#2a7a3a;color:#fff;border:0;border-radius:4px;padding:1px 7px;cursor:pointer">⚡快速</button>
<label style="font-size:12px;color:#aaa;display:flex;align-items:center;gap:4px;margin:0"><input type=checkbox id=qfollow checked style="margin:0;width:auto">跟随</label>
<button style="background:#a03a3a;position:absolute;top:6px;right:8px;z-index:3" onclick=stopQueue() title="关闭预览">✕</button></div>
<div class=vidwrap id=qplywrap style="position:relative;line-height:0;overflow:hidden;border-radius:0 0 8px 8px"><video id=qplyv preload=metadata controls style="display:block;width:100%;height:auto;background:#000"></video><div class=guidebox></div><div class=guideline></div><div class=guidecap></div></div>
<div id=qgrip title="拖动调整大小" style="position:absolute;right:1px;bottom:1px;width:16px;height:16px;cursor:nwse-resize;border-right:3px solid #6a4da0;border-bottom:3px solid #6a4da0;border-radius:0 0 8px 0"></div></div>
<div id=ctx style="display:none;position:fixed;z-index:300;background:#1b1b1b;border:1px solid #444;border-radius:6px;box-shadow:0 8px 24px rgba(0,0,0,.7);min-width:180px;padding:4px 0;font-size:13px"></div>
<div id=toast></div>
<table id=tb></table><script>
(function(){var P="__PID__";if(!P)return;window.__PID=P;
 var F=window.fetch;window.fetch=function(u,o){try{if(typeof u==='string'&&u.charAt(0)==='/'&&!/[?&]project=/.test(u))u+=(u.indexOf('?')>=0?'&':'?')+'project='+encodeURIComponent(P);}catch(e){}return F.call(window,u,o)};
 var fix=function(){document.querySelectorAll('video,audio,img').forEach(function(v){['src','poster'].forEach(function(a){var x=v.getAttribute(a);if(x&&x.charAt(0)==='/'&&!/project=/.test(x))v.setAttribute(a,x+(x.indexOf('?')>=0?'&':'?')+'project='+encodeURIComponent(P));});});};
 new MutationObserver(fix).observe(document.documentElement,{subtree:true,childList:true,attributes:true,attributeFilter:['src','poster']});})();
let _runBtn=null,_runNM="";
const KBTN={tts:["btts","音频生成"],rematch:["bslc","画面匹配"],render:["brdr","渲染成片"],slice:["bslc","补切画面"],resync:["bslc","补切画面"],repack:["bslc","重排吸附"]};
function markRun(id,nm){const b=document.getElementById(id);if(!b)return null;if(b._orig==null)b._orig=b.innerHTML;
 if(!b._w){const r=b.getBoundingClientRect();b._w=Math.round(r.width);b._h=Math.round(r.height);
  b.style.boxSizing="border-box";b.style.width=b._w+"px";b.style.height=b._h+"px";b.style.padding="2px 8px";
  b.style.display="inline-flex";b.style.alignItems="center";b.style.justifyContent="center";b.style.whiteSpace="nowrap";b.style.overflow="hidden";}
 b.classList.add("run");b.disabled=false;b.style.opacity=1;b.title="正在执行"+(nm?"「"+nm+"」":"")+"，再点一次 = 停止";_runBtn=b;_runNM=nm||_runNM;return b;}
function clearRun(){const b=_runBtn;if(!b)return;setTimeout(eqBtns,0);if(b._orig!=null)b.innerHTML=b._orig;b._orig=null;
 if(b._w){["width","height","boxSizing","padding","display","alignItems","justifyContent","whiteSpace","overflow"].forEach(k=>b.style[k]="");b._w=null;b._h=null;}
 b.classList.remove("run");b.classList.remove("stopreq");b.disabled=false;b.style.opacity=1;b.title="";_runBtn=null;_runNM="";;}
function eqBtns(){if(_runBtn)return;const a=document.getElementById('btts'),b=document.getElementById('bslc');if(!a||!b)return;
 a.style.minWidth='';b.style.minWidth='';const w=Math.ceil(Math.max(a.getBoundingClientRect().width,b.getBoundingClientRect().width));
 a.style.minWidth=w+'px';b.style.minWidth=w+'px';}
function btnProg(txt){if(!_runBtn)return;if(_runBtn._orig==null)_runBtn._orig=_runBtn.innerHTML;_runBtn.innerHTML='<span class=bprog>'+txt+'</span>';}
function stopJob(){if(!_runBtn)return;fetch('/api/stop',{method:'POST',body:'{}'}).catch(()=>{});_runBtn.classList.add("stopreq");_runBtn.title="正在停止…（当前条目做完即中止）";toast("已请求停止：当前条目做完就中止，其余行不动");}
window.addEventListener("beforeunload",function(){for(const k in _spdT){if(!_spdT[k])continue;clearTimeout(_spdT[k]);
 try{const el=document.getElementById('r'+k);const inp=el&&el.querySelector("td:last-child input");
  if(inp){const v=String(inp.value).trim();const f=parseFloat(v.replace(/[倍x\u00d7]/,''));
   if(!isNaN(f)&&f>=0.5&&f<=2)navigator.sendBeacon("/api/set",new Blob([JSON.stringify({idx:+k,speed:f.toFixed(2)})],{type:"application/json"}))}}catch(e){}}});
function runClick(id,nm){if(!_runBtn)return false;if(_runBtn.id===id){stopJob();return true;}toast("已有任务进行中："+_runNM+"（再点它可停止）");return true;}
function busy(id,txt,nm){const b=document.getElementById(id);if(!b)return null;const o=b.innerHTML;markRun(id,nm||txt);btnProg('…');return {b,o};}
function unb(h){if(!h||!h.b)return;if(_runBtn===h.b){clearRun();return;}h.b.innerHTML=h.o;h.b.classList.remove("run");h.b.disabled=false;h.b.style.opacity=1;h.b._orig=null;}
function toast(m){const e=document.getElementById('toast');e.textContent=m;e.classList.add('show');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('show'),2600);}
/* 状态/报错统一上报到外层页顶栏（step3.html #pst）；不在 iframe 内时回落到本地 toast */
function cleanMsg(m){m=String(m==null?'':m);var i=m.indexOf('\u2014');if(i>0)m=m.slice(0,i);m=m.replace(/[\s\u2014]+$/,'').replace(/^\u26a0\s*/,'').trim();if(m.length>48)m=m.slice(0,48)+'\u2026';return m;}
function notifyWB(kind,text){text=cleanMsg(text);try{if(window.parent&&window.parent!==window){window.parent.postMessage({type:'wbstatus',kind:kind||'ok',text:text},'*');return true;}}catch(e){}if(kind==='busy')return false;toast((kind==='err'||kind==='warn'?'\u26a0 ':'')+text);return true;}
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function fmt(s){if(s==null||isNaN(s))return"";s=+s;let h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=(s%60).toFixed(3).padStart(6,'0');return String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')+':'+x;}
function parseT(v){v=String(v).trim();if(!/^\d{1,3}(:\d{1,2}){0,2}(\.\d+)?$/.test(v))return NaN;let p=v.split(':');if(p.length==3)return +p[0]*3600+ +p[1]*60+ +parseFloat(p[2]);if(p.length==2)return +p[0]*60+ +parseFloat(p[1]);return +v;}   /* 允许 SS.d / MM:SS.d / HH:MM:SS.d */
let rows=[],cur=null;const P=new Audio();P.onended=()=>{const o=cur;cur=null;if(o)patchRow(o);};
function rowTr(r){const bad=r.adur&&(r.end-r.start)<r.adur+0.05;
const _spd=String(r.speed||"").trim(),_man=_spd&&_spd!=="off";
const _f=_man?(parseFloat(_spd)||1):(+(r.fac||0)||1);
const _tail=r.start+(r.end-r.start)*_f;const R=String(r.note||"");const isR=String(r.text).startsWith("【原声】");const cx=+(r.cx||0),cy=+(r.cy||0),cw=+(r.cw||1080),ch=+(r.ch||606);
return '<tr id="r'+r.idx+'" class="'+(selSet.has(r.idx)?'cksel':'')+(r.idx===selNow?' now':'')+'" onclick=selRow(event,'+r.idx+') oncontextmenu="return ctxMenu(event,'+r.idx+')">'
+'<td class=ridx>'+r.idx+'</td>'
+'<td class="tcell'+(isR?' subcell':'')+'" ondblclick="event.stopPropagation();'+(isR?'editSubs('+r.idx+',this)':'editText('+r.idx+',this)')+'">'+cellBody(r)+'</td>'
+(isR?'<td><span class=sv title="声画一体：声音就在右侧匹配片段里">—</span></td>':'<td>'+(r.audio?'<button class=play onclick="event.stopPropagation();play('+r.idx+',\''+r.audio+'\')">'+(cur==r.idx?'⏸':'▶')+'</button>':'·')+'</td>')
+'<td class="tcell num'+(bad?' short':'')+'" ondblclick="event.stopPropagation();editTime('+r.idx+',\'start\',this)">'+fmt(r.start)+'</td>'
+'<td class="tcell num'+(bad?' short':'')+'" ondblclick="event.stopPropagation();editTime('+r.idx+',\'end\',this)"'+(bad?' title="结束-开始短于音频，渲染将自动延长"':(Math.abs(_f-1)>0.005?(' title="画面尾戳=起点+音频'+(r.end-r.start).toFixed(2)+'s×倍速'+_f.toFixed(2)+'；音频槽止 '+fmt(r.end)+'（双击改的是音频槽）"'):''))+'>'+(Math.abs(_f-1)>0.005?fmt(_tail):fmt(r.end))+'</td>'
+(r.clip?('<td><div class=cropwrap data-idx='+r.idx+' data-cx='+cx+' data-cy='+cy+' data-cw='+cw+' data-ch='+ch+'"><video'+(isR?'':' muted')+' preload="none"'+(r.poster?' poster="'+r.poster+'"':'')+' src="'+r.clip+'" onclick="event.stopPropagation();vp(this)" onended="this.pause();this.currentTime=0"></video><div class=cropbox style="left:'+(cx/10.8)+'%;top:'+(cy/6.06)+'%;width:'+(cw/10.8)+'%;height:'+(ch/6.06)+'%"><div class=mvzone onpointerdown="startCropResize(event,'+r.idx+',\'move\')"></div>'+['n','s','w','e','nw','ne','sw','se'].map(k=>'<div class="hnd '+k+'" onpointerdown="startCropResize(event,'+r.idx+',\''+k+'\')"></div>').join('')+'</div>'+''+''+'</div></td>'):'<td><span style="color:#666">未切</span></td>')
+(isR?'<td><span class=sv>—</span></td>':'<td>'+spSel(r)+'</td>')
+(isR?'<td><span class=sv>—</span></td>':'<td>'+bgSel(r)+'</td>')
+'</tr>';}
function bgSel(r){const has=(r.bgv!==null&&r.bgv!==undefined&&String(r.bgv)!=="");const df=Math.round(((r.bg_def!=null?r.bg_def:BGDEF))*100);const v=has?Math.round(+r.bgv*100):df;
 return '<input title="'+(has?("本行原片音量 "+v+"%（独立值）；清空=跟随默认("+df+"%)"):"原片音量 "+df+"%（跟随默认）；填 0-100 单独调本行（0=静音）")+'" value="'+v+'" data-orig="'+v+'" data-df="'+df+'" style="width:40px;background:#222;color:'+(has?"#9fd0a0":"#8a93a3")+';border:1px solid #444;border-radius:3px;font-size:12px;padding:1px 4px;text-align:center" onclick="event.stopPropagation()" onfocus="window._editing=true;this.select()" onblur="window._editing=false;bgCommit('+r.idx+',this)" onkeydown="if(event.key===\'Enter\')this.blur()">';}
async function bgCommit(i,el){if(String(el.value||"").trim()===String(el.getAttribute("data-orig")||"").trim())return;const r=rows.find(x=>x.idx==i);if(!r)return;
 let v=String(el.value||"").trim().replace(/%$/,"");if(v!==""){const n=parseInt(v);if(isNaN(n)||n<0||n>100){toast("原片音量请填 0-100（清空=跟随默认）");patchRow(i);return;}v=n;}
 const df=parseInt(el.getAttribute("data-df")||"0");
 if(v!==""&&v===df)v="";
 await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,bgv:v})});r.bgv=(v===""?null:v/100);patchRow(i);reslice(i);}
function spSel(r){const v=String(r.speed||"").trim();const auto=(v===""||v==="off");
const ln=(+r.end||0)-(+r.start||0);const av=+r.avail||0;const fac=+r.fac||1;
const eff=auto?fac:(parseFloat(v)||1);
const over=!auto&&av>0.1&&ln*eff>av+0.05;
const disp=(auto?fac:(parseFloat(v)||1)).toFixed(2);
let ti=auto?('自动倍速 ×'+disp+'：音频'+ln.toFixed(1)+'s，镜头剩'+(av?av.toFixed(1)+'s':'—')+'，清空恢复自动')
           :('手动 ×'+disp+'：本行吃原片'+(ln*eff).toFixed(1)+'s 铺'+ln.toFixed(1)+'s'+(av>0.1?('（镜头剩'+av.toFixed(1)+'s）'):'')+(over?'，⚠已越界会带入下一镜':''));
return '<input title="'+esc(ti)+'" value="'+disp+'" data-orig="'+disp+'" style="width:48px;background:#222;color:'+(over?'#ffb4a6':'#ccc')+';border:1px solid '+(over?'#a54444':'#444')+';border-radius:3px;font-size:12px;padding:1px 4px;text-align:center" onclick="event.stopPropagation()" onfocus="window._editing=true;this.select()" onblur="window._editing=false;spdCommit('+r.idx+',this)" onkeydown="if(event.key===\'Enter\')this.blur()" oninput="spdPend('+r.idx+',this.value)">';}
let _spdT={};function spdPend(i,v){_spdT[i]=v}
function spdCommit(i,el){delete _spdT[i];if(String(el.value||"").trim()===String(el.getAttribute("data-orig")||"").trim())return;const v=String(el.value||"").trim();const f=parseFloat(v.replace(/[倍x\u00d7]/,''));
if(!v){setSpeed(i,"",true);return}
if(isNaN(f)||f<0.5||f>2){toast('速度限 0.5~2（清空=自动）');patchRow(i);return}
setSpeed(i,f.toFixed(2),true)}
window.addEventListener("beforeunload",function(){for(const k in _spdT){const v=String(_spdT[k]||"").trim();const f=parseFloat(v.replace(/[倍x\u00d7]/,''));
if(!isNaN(f)&&f>=0.5&&f<=2){try{navigator.sendBeacon("/api/set",new Blob([JSON.stringify({idx:+k,speed:f.toFixed(2)})],{type:"application/json"}))}catch(e){}}}});
async function setSpeed(i,v){const r=rows.find(x=>x.idx==i);if(!r)return;
v=String(v==null?"":v).trim();
if(v){const f=parseFloat(v.replace(/[倍x\u00d7]/,''));if(isNaN(f)||f<0.5||f>2){toast('速度请填 0.5~2 的数字（清空=自动）');patchRow(i);return;}v=(Math.round(f*100)/100).toFixed(2);}
r.speed=v;await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,speed:v})});reslice(i);}
function cellBody(r){const R=String(r.note||"");const isR=String(r.text).startsWith("【原声】");
 if(isR&&r.subs&&r.subs.length){return '<b class=orgtag>原片</b><br>'+r.subs.map((s,j)=>'<span class=subln title="'+tc(s[0])+' → '+tc(s[1])+'" onclick="subClick(event,'+r.idx+')">'+esc(s[2])+'</span>').join("<br>");}
 return (R.indexOf("原声")>=0?'<b class=orgtag>原片</b> ':'')+esc(r.text);}
let PSPEED="+18%",V_OPTS=[],V_CUR={mode:"edge",vid:""},BGDEF=0.15;
function spdNum(){let n=parseInt(PSPEED);if(isNaN(n))n=18;return 100+n;}   /* 显示绝对语速：100%＝原速，118%＝快 18% */
function normSpd(v){let m=String(v).match(/-?\d+/);if(!m)return PSPEED;
 let n=Math.max(10,Math.min(300,parseInt(m[0])));let d=n-100;          /* 输入是"原速的百分比"，换算成 TTS 的 ±加成 */
 return (d>=0?"+":"")+d+"%";}
document.addEventListener("click",function(e){const dd=document.getElementById("vdd");if(dd&&!dd.contains(e.target)){const l=document.getElementById("vddList");if(l)l.hidden=true;}});
async function loadVoices(){try{
 const d=await(await fetch("/api/voices")).json();V_OPTS=d.options||[];if(d.rate)PSPEED=d.rate;
 if(typeof d.bg_def==="number")BGDEF=d.bg_def;
 const cur=d.current||{};V_CUR={mode:cur.mode||"edge",vid:cur.voice_id||""};
 const p=document.getElementById("vpanel");if(!p)return;
 const cl=V_OPTS.find(o=>o.mode===V_CUR.mode&&(o.voice_id||"")===V_CUR.vid)||V_OPTS[0]||{label:"旁白(默认)"};
 let h='<div class=vdd id=vdd><div class=vdd-btn onclick="vddToggle()"><span id=vddCur>'+esc(cl.label)+'</span><i class=vdd-caret>\u25be</i></div><div class=vdd-list id=vddList hidden>';
 V_OPTS.forEach(function(o){const sel=(o.mode===V_CUR.mode&&(o.voice_id||"")===V_CUR.vid);
  h+='<div class="vdd-row'+(sel?" on":"")+'" data-mode="'+o.mode+'" data-vid="'+(o.voice_id||"")+'" data-label="'+esc(o.label)+'" onclick="vpick(event)" title="\u70b9\u51fb\u6574\u884c\u9009\u7528\u6b64\u97f3\u8272">'
    +'<button class=vpp onclick="vpv(event)" title="\u8bd5\u542c\u8fd9\u53e5">\u25b6</button>'
    +'<span class=vpname>'+esc(o.label)+(o.mode==="baidu"?' <i class=vtag>B</i>':(o.mode==="moss"?' <i class=vtag>\u514b\u9686</i>':''))+'</span></div>';});
 h+='</div></div>';
 h+='<div class=vspd title="\u4ee5\u539f\u901f\u4e3a\u57fa\u51c6\uff1a100%\uff1d\u539f\u901f\uff0c118%\uff1d\u5feb 18%\uff08\u53ef\u8f93 10\u2013300\uff09">\u8bed\u901f<input id=vspd value="'+spdNum()+'" onchange="chgSpd(this.value)" onkeydown="if(event.key===\'Enter\'){this.blur()}"><span class=pct>%</span></div>';
 h+='<div class=vspd title="全局默认：解说说话时底下原片声音的音量（0-100，0＝完全静音，即旧行为）。行内留空走此默认；修改后后台自动重切片段">原片音量<input id=bgdefv value="'+Math.round(BGDEF*100)+'" onchange="chgBgdef(this.value)" onkeydown="if(event.key===\'Enter\'){this.blur()}"><span class=pct>%</span></div>';
 p.innerHTML=h;
}catch(e){}}
function vddToggle(){const l=document.getElementById("vddList");if(l)l.hidden=!l.hidden;}function chgSpd(v){PSPEED=normSpd(v);const inp=document.getElementById("vspd");if(inp)inp.value=spdNum();
 fetch("/api/set_rate",{method:"POST",body:JSON.stringify({rate:PSPEED})}).then(()=>toast("\u8bed\u901f\uff1a"+spdNum()+"%（原速×"+(spdNum()/100).toFixed(2)+"）"));}
async function chgBgdef(v){let n=parseInt(v);if(isNaN(n))n=Math.round(BGDEF*100);n=Math.max(0,Math.min(100,n));BGDEF=n/100;const inp=document.getElementById("bgdefv");if(inp)inp.value=n;
 await fetch("/api/set_bgdef",{method:"POST",body:JSON.stringify({v:n})});toast("原片音量 "+n+"%：留空的解说行生效，正在重切片段…");load();fetch("/api/slice",{method:"POST",body:JSON.stringify({idx:"all"})});}
let _vpvA=null,_vpvBtn=null;
function stopVpv(){if(_vpvA){try{_vpvA.pause();_vpvA.src="";}catch(e){}_vpvA=null;}if(_vpvBtn){_vpvBtn.textContent="\u25b6";_vpvBtn=null;}}
function vpv(ev){ev.stopPropagation();const it=ev.target.closest(".vdd-row");if(!it)return;const mode=it.dataset.mode,vid=it.dataset.vid;
  const btn=it.querySelector(".vpp");
  if(_vpvBtn===btn&&_vpvA){stopVpv();return;}                       // 再次点同一个音色=停止
  stopVpv();if(typeof P!=="undefined"&&P){try{P.pause();}catch(e){}}      // 切换音色=先停上一个,不叠音
  const a=new Audio();a.src="/api/preview_fixed?mode="+encodeURIComponent(mode)+"&voice_id="+encodeURIComponent(vid)+"&spd="+encodeURIComponent(PSPEED);
  a.onerror=()=>{stopVpv();toast("\u8bd5\u542c\u5931\u8d25");};a.onended=()=>{stopVpv();};
  _vpvA=a;_vpvBtn=btn;if(btn)btn.textContent="\u23f8";
  a.play().catch(()=>{stopVpv();toast("\u8bd5\u542c\u5931\u8d25");});
  toast("\u8bd5\u542c\uff1a"+it.dataset.label);}
function vpick(ev){ev.stopPropagation();const it=(ev.target&&ev.target.closest)?ev.target.closest(".vdd-row"):null;if(!it)return;const mode=it.dataset.mode,vid=it.dataset.vid,label=it.dataset.label;
 document.querySelectorAll(".vdd-row").forEach(x=>x.classList.remove("on"));it.classList.add("on");
 const c=document.getElementById("vddCur");if(c)c.textContent=label;
 const l=document.getElementById("vddList");if(l)l.hidden=true;
 fetch("/api/set_voice",{method:"POST",body:JSON.stringify({mode:mode,voice_id:vid,label:label})}).then(()=>toast("\u5df2\u9009\u914d\u97f3\u97f3\u8272\uff1a"+label+"\uff08\u70b9\u300e\u97f3\u9891\u751f\u6210\u300f\u751f\u6548\uff09"));}
async function load(){rows=await(await fetch('/api/rows')).json();draw();}
function fit(){const bh=document.getElementById('bar').getBoundingClientRect().height-1;document.querySelectorAll('th').forEach(e=>e.style.top=bh+'px');}
const AR_OPTS=[["原始",null],["16:9",16/9]];   // 只保留：原始(满帧) / 16:9 / 自定义
let AR_LABEL="原始";
function arTh(){
  const opts=AR_OPTS.map(o=>'<option value="'+o[0]+'"'+(AR_LABEL===o[0]?' selected':'')+'>'+o[0]+'</option>').join("")+'<option value="custom"'+(AR_LABEL==="custom"?' selected':'')+'>自定义…</option>';
  const isc=AR_LABEL==="custom";
  const sel='<select id=aratio onchange=onAR() title="裁剪框比例" style="font-size:11px;background:#222;color:#eee;border:1px solid #444;border-radius:3px;padding:0 2px;display:'+(isc?"none":"inline-block")+'">'+opts+'</select>';
  const box='<span id=arcustombox style="display:'+(isc?"inline":"none")+'"><input id=arw type=text size=2 maxlength=4 value="'+AR_CUSTOM_W+'" placeholder="宽" oninput=applyCustomAR() style="width:28px;font-size:11px;background:#222;color:#eee;border:1px solid #444;border-radius:3px;padding:1px 2px;text-align:center"> : <input id=arh type=text size=2 maxlength=4 value="'+AR_CUSTOM_H+'" placeholder="高" oninput=applyCustomAR() style="width:28px;font-size:11px;background:#222;color:#eee;border:1px solid #444;border-radius:3px;padding:1px 2px;text-align:center"><span onclick=backToSel() title="返回预设比例" style="cursor:pointer;margin-left:4px;color:#8ab;font-size:11px">▾</span></span>';
  return '<th>匹配片段 '+sel+box+'</th>';}
async function setBgSel(){let tg=[...selSet].filter(i=>{const r=rows.find(x=>x.idx==i);return r&&!String(r.text).startsWith('【原声】');});
 if(!tg.length)tg=visibleRows().filter(r=>!String(r.text).startsWith('【原声】')).map(r=>r.idx);
 if(!tg.length){toast('没有解说行');return;}
 const scope=tg.length===rows.filter(r=>!String(r.text).startsWith('【原声】')).length?(tg.length+' 行解说（全部）'):('选中的 '+tg.length+' 行解说');
 const s=prompt('把 '+scope+' 的「原片音量」统一设为：\n0=静音（旧行为） 10~20=轻垫底 40+=明显可闻 100=原片原样','15');
 if(s===null)return;
 const n=parseInt(String(s).trim());if(isNaN(n)||n<0||n>100){toast('请填 0-100');return;}
 for(const i of tg){const r=rows.find(x=>x.idx==i);await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,bgv:n})});if(r)r.bgv=n/100;}
 toast('已把 '+tg.length+' 行原片音量设为 '+n+'%（渲染后生效）');load();}

function draw(){let h='<tr><th id=corner onclick=selAll(event) title="全选/取消（可见行）">◢</th><th>解说词</th><th>音频</th><th>开始</th><th>结束</th>'+arTh()+'<th>速度</th><th id=bgh onclick="event.stopPropagation();setBgSel()" title="解说说话时底下原片声音的音量 0-100；灰字=跟随默认，绿字=本行独立值。点击此表头=批量设置（勾了行→调勾选的解说行；没勾→调全部解说行）" style="cursor:pointer;text-decoration:underline dotted;text-underline-offset:3px">原片音量</th></tr>';
h+=visibleRows().map(rowTr).join('');document.getElementById('tb').innerHTML=h;fit();paintSel();}
async function patchRow(i){if(window._cropDrag!=null)return;if(window._editing){setTimeout(function(){patchRow(i)},1500);return}const rs=await(await fetch('/api/rows?idx='+i)).json();const r=rs[0];if(!r)return;
const k=rows.findIndex(x=>x.idx==i);if(k>=0)rows[k]=r;const el=document.getElementById('r'+i);
if(el&&!el.querySelector('input.edit')){el.outerHTML=rowTr(r);}}
function reslice(i){clearTimeout(window['st'+i]);window['st'+i]=setTimeout(function(){doSlice(i);},700);}
function doSlice(i){fetch('/api/slice',{method:'POST',body:JSON.stringify({idx:i})}).then(x=>x.json()).then(function(j){if(j.ok===false){window['st'+i]=setTimeout(function(){doSlice(i);},2500);}else waitRow(i);});}
function waitRow(i){fetch('/api/status').then(x=>x.json()).then(j=>{if(j.busy){setTimeout(function(){waitRow(i)},600);}else patchRow(i);});}
window.addEventListener('resize',fit);
function vp(v){if(v.paused){v.currentTime=0;v.play();}else{v.pause();v.currentTime=0;}}
async function previewSub(i){const j=await(await fetch("/api/preview",{method:"POST",body:JSON.stringify({idx:i})})).json();if(j.ok){toast("已生成带字幕预览");patchRow(i);}else toast(j.msg||"失败");}
function startCropResize(e,idx,kind){
  e.preventDefault();e.stopPropagation();window._cropDrag=idx;
  try{e.target.setPointerCapture&&e.target.setPointerCapture(e.pointerId);}catch(_e){}
  const w0=document.querySelector('.cropwrap[data-idx="'+idx+'"]');if(!w0){window._cropDrag=null;return;}
  const rect=w0.getBoundingClientRect();const SW=1080,SH=606;
  const r0=rows.find(x=>x.idx==idx)||{};
  const targets=(selSet.has(idx)&&selSet.size)?[...selSet]:[idx];   // 勾选多行→批量同调；未勾选→只动当前行
  const s={cx:+(r0.cx||0),cy:+(r0.cy||0),cw:+(r0.cw||1080),ch:+(r0.ch||606)};
  const R16=TARGET_AR?TARGET_AR*(SRCH*1080)/(606*SRCW):null;   // null=原始(自由裁剪)
  const x0=e.clientX,y0=e.clientY;const box=w0.querySelector('.cropbox');
  const paint=(cx,cy,cw,ch)=>{const kx=rect.width/SW,ky=rect.height/SH;   // 整数像素定位，杜绝百分比亚像素抖动
    targets.forEach(ti=>{const w=(ti===idx)?w0:document.querySelector('.cropwrap[data-idx="'+ti+'"]');
      const b=(ti===idx)?box:(w&&w.querySelector('.cropbox'));
      if(b){b.style.left=Math.round(cx*kx)+'px';b.style.top=Math.round(cy*ky)+'px';b.style.width=Math.round(cw*kx)+'px';b.style.height=Math.round(ch*ky)+'px';}
      const rr=rows.find(x=>x.idx==ti);if(rr){rr.cx=cx;rr.cy=cy;rr.cw=cw;rr.ch=ch;}
      if(w){w.dataset.cx=cx;w.dataset.cy=cy;w.dataset.cw=cw;w.dataset.ch=ch;}});};
  let cur=null,raf=0;
  const step=()=>{raf=0;if(!cur)return;
    const dx=(cur.clientX-x0)/rect.width*SW,dy=(cur.clientY-y0)/rect.height*SH;   // 位移量驱动（业内标准），非绝对坐标
    const brx=s.cx+s.cw,bry=s.cy+s.ch;let cx=s.cx,cy=s.cy,cw=s.cw,ch=s.ch;
    if(kind=='move'){cx=Math.max(0,Math.min(s.cx+dx,SW-cw));cy=Math.max(0,Math.min(s.cy+dy,SH-ch));}
    else{
      const freeL=kind.indexOf('w')>=0,freeT=kind.indexOf('n')>=0;
      const hasX=(kind!='n'&&kind!='s'),hasY=(kind!='e'&&kind!='w');
      let W_=cw,H_=ch;
      if(hasX)W_=cw+(freeL?-dx:dx);
      if(hasY)H_=ch+(freeT?-dy:dy);
      const maxW=freeL?brx:(SW-s.cx),maxH=freeT?bry:(SH-s.cy);   // 钳制只收缩自由边，锚点恒定
      if(R16){                                     // 锁比例
        if(hasX&&hasY)W_=Math.max(W_,H_*R16);
        else if(hasX)H_=W_/R16;
        else W_=H_*R16;
        H_=W_/R16;
        if(W_>maxW){W_=maxW;H_=W_/R16;}
        if(H_>maxH){H_=maxH;W_=H_*R16;H_=W_/R16;}
        if(W_<80){W_=80;H_=W_/R16;}
        cw=W_;ch=H_;cx=freeL?brx-cw:s.cx;cy=freeT?bry-ch:s.cy;
        if(cx<0){cx=0;cw=brx;ch=cw/R16;}
        if(cy<0){cy=0;ch=bry;cw=ch*R16;ch=cw/R16;}
      }else{                                       // 原始：自由裁剪（不锁比例）
        W_=Math.max(80,Math.min(W_,maxW));H_=Math.max(80,Math.min(H_,maxH));
        cw=W_;ch=H_;cx=freeL?brx-cw:s.cx;cy=freeT?bry-ch:s.cy;
        if(cx<0){cx=0;cw=brx;} if(cy<0){cy=0;ch=bry;}
      }
    }
    // 统一钳制：框不得拖出画面（黄线越界修复）；只夹位置/尺寸上限，不改比例
    cw=Math.min(cw,SW); ch=Math.min(ch,SH);
    cx=Math.max(0,Math.min(cx,SW-cw)); cy=Math.max(0,Math.min(cy,SH-ch));
    paint(Math.round(cx),Math.round(cy),Math.round(cw),Math.round(ch));};
  const mv=(e2)=>{cur=e2;if(!raf)raf=requestAnimationFrame(step);};   // rAF 节流：每帧最多一次重绘
  const up=async()=>{window._cropDrag=null;if(raf)cancelAnimationFrame(raf);raf=0;
    document.removeEventListener('pointermove',mv);document.removeEventListener('pointerup',up);
    const cx=+w0.dataset.cx,cy=+w0.dataset.cy,cw=+w0.dataset.cw,ch=+w0.dataset.ch;
    for(const ti of targets){try{await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:ti,cx,cy,cw,ch})});}catch(_){}
      const rr=rows.find(x=>x.idx==ti);if(rr){rr.prev="stale";rr.prevurl=null;}}
    toast('裁剪 '+cw+'×'+ch+' @'+cx+','+cy+'（'+targets.length+' 行）');};
  document.addEventListener('pointermove',mv);document.addEventListener('pointerup',up);
}
function onAR(){const sel=document.getElementById('aratio'),v=sel.value;
  if(v==='custom'){ AR_LABEL='custom'; sel.style.display='none'; const b=document.getElementById('arcustombox'); b.style.display='inline'; const w=document.getElementById('arw'); if(w)w.focus(); return; }
  if(v==='原始'){ AR_LABEL='原始'; TARGET_AR=null; refitAR(); return; }
  const ar=(AR_OPTS.find(o=>o[0]===v)||[])[1]; AR_LABEL=v; TARGET_AR=ar; refitAR(); }
function applyCustomAR(){const wi=document.getElementById('arw'),hi=document.getElementById('arh');
  AR_CUSTOM_W=wi.value; AR_CUSTOM_H=hi.value;                 // 记住输入(即使未填全，重绘也不丢)
  const w=+(wi.value||0),h=+(hi.value||0); if(!(w>0&&h>0))return;
  TARGET_AR=w/h; AR_LABEL='custom'; refitAR(); }
function backToSel(){const sel=document.getElementById('aratio'),b=document.getElementById('arcustombox');
  if(b)b.style.display='none'; if(sel){sel.style.display='inline-block'; sel.value='custom';}}
function refitAR(){
  const targets=selSet.size?[...selSet]:rows.map(r=>r.idx);
  const R=TARGET_AR?TARGET_AR*(1080*SRCH)/(606*SRCW):null;   // null=原始满帧
  targets.forEach(ti=>{const rr=rows.find(x=>x.idx==ti);if(!rr)return;
    let cx=+(rr.cx||0),cy=+(rr.cy||0),cw=+(rr.cw||1080),ch=+(rr.ch||606);
    const ccx=cx+cw/2,ccy=cy+ch/2;
    // 原始→满帧；否则取该比例在画面内“最大框”居中
    let nw,nh; if(!R){nw=1080;nh=606;} else {nw=1080;nh=nw/R; if(nh>606){nh=606;nw=nh*R;}}
    let ncx=Math.max(0,Math.min(ccx-nw/2,1080-nw)),ncy=Math.max(0,Math.min(ccy-nh/2,606-nh));
    rr.cx=Math.round(ncx);rr.cy=Math.round(ncy);rr.cw=Math.round(nw);rr.ch=Math.round(nh);
    const w=document.querySelector('.cropwrap[data-idx="'+ti+'"]');if(w){w.dataset.cx=rr.cx;w.dataset.cy=rr.cy;w.dataset.cw=rr.cw;w.dataset.ch=rr.ch;const b=w.querySelector('.cropbox');if(b){b.style.left=(rr.cx/10.8)+'%';b.style.top=(rr.cy/6.06)+'%';b.style.width=(rr.cw/10.8)+'%';b.style.height=(rr.ch/6.06)+'%';}}
    fetch('/api/set',{method:'POST',body:JSON.stringify({idx:ti,cx:rr.cx,cy:rr.cy,cw:rr.cw,ch:rr.ch})});});
  toast('裁剪框比例设为 '+AR_LABEL+'（'+targets.length+' 行）'); }
let cropClip=null;
function copyCrop(){
  let id=null;
  if(selSet.size===1)id=[...selSet][0]; else if(sel!=null)id=sel; else if(selSet.size)id=[...selSet][0];
  if(id==null){toast('先选中一个基准行');return;}
  const r=rows.find(x=>x.idx==id); if(!r){toast('未找到行');return;}
  cropClip={cx:+(r.cx||0),cy:+(r.cy||0),cw:+(r.cw||1080),ch:+(r.ch||606)};
  toast('已复制裁剪框 '+cropClip.cw+'×'+cropClip.ch+' @'+cropClip.cx+','+cropClip.cy);
}
function pasteCrop(){
  if(!cropClip){toast('先点“⧉复制框”');return;}
  const targets=selSet.size?[...selSet]:[sel];
  targets.forEach(ti=>{const w=document.querySelector('.cropwrap[data-idx="'+ti+'"]');if(!w)return;
    w.dataset.cx=cropClip.cx;w.dataset.cy=cropClip.cy;w.dataset.cw=cropClip.cw;w.dataset.ch=cropClip.ch;
    const box=w.querySelector('.cropbox');if(box){box.style.left=(cropClip.cx/10.8)+'%';box.style.top=(cropClip.cy/6.06)+'%';box.style.width=(cropClip.cw/10.8)+'%';box.style.height=(cropClip.ch/6.06)+'%';}
    const cp=w.querySelector('.capline');if(cp)cp.style.top=((cropClip.cy+cropClip.ch)/6.06)+'%';
    const rr=rows.find(x=>x.idx==ti);if(rr){rr.cx=cropClip.cx;rr.cy=cropClip.cy;rr.cw=cropClip.cw;rr.ch=cropClip.ch;}
    fetch('/api/set',{method:'POST',body:JSON.stringify({idx:ti,cx:cropClip.cx,cy:cropClip.cy,cw:cropClip.cw,ch:cropClip.ch})});});
  refreshPreviews(); toast('已粘贴裁剪框到 '+targets.length+' 行');
}
function play(i,u){if(typeof stopVpv==="function")stopVpv();const o=cur;cur=(o==i)?null:i;if(cur!=null){P.src=u;P.play();}else P.pause();if(o!=null&&o!=i)patchRow(o);if(cur!=null)patchRow(cur);}
async function setv(i,k,v){const r=rows.find(x=>x.idx==i);if(!r)return;
if(k=='text'){const j=await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,text:v})}).then(x=>x.json()).catch(()=>null);if(j&&j.merged){selSet.clear();load();return;}r.text=v;r.audio=null;r.adur=null;patchRow(i);return;}
if(isNaN(v)){patchRow(i);return;}
const _j=await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,[k]:v})}).then(x=>x.json()).catch(()=>null);
if(_j&&_j.merged){selSet.clear();load();return;}      // 本行与邻居已并成一个单元 → 整表刷新
if(String(r.text).startsWith('【原声】')){r[k]=+v;}
else if(k=='start'){const d=+v-r.start;r.start=+v;r.end=+(r.end+d).toFixed(3);}
else{const d=+v-r.end;r.end=+v;r.start=+(r.start+d).toFixed(3);}
patchRow(i);reslice(i);}
async function undo(){await fetch('/api/undo',{method:'POST',body:'{}'});poll();}
async function redo(){await fetch('/api/redo',{method:'POST',body:'{}'});poll();}
async function reload(){await fetch('/api/reload',{method:'POST',body:'{}'});poll();}
async function ins(i){await fetch('/api/insert',{method:'POST',body:JSON.stringify({after:i})});selSet.clear();load();}
async function del(i){if(!confirm('删除第'+i+'行?'))return;await fetch('/api/delete',{method:'POST',body:JSON.stringify({idx:i})});selSet.clear();load();}
async function act(u,i){await fetch(u,{method:'POST',body:JSON.stringify({idx:i})});poll();}
async function render(lim){await fetch('/api/render',{method:'POST',body:JSON.stringify({limit:lim||null})});poll();}
let rendering=false;
async function renderAll(){const b=document.getElementById('brdr');
  if(rendering||(_runBtn&&_runBtn.id==='brdr')){stopJob();if(!rendering)toast('正在停止…');return;}
  if(_runBtn){toast('已有任务进行中：'+_runNM+'（再点它可停止）');return;}
  rendering=true;markRun('brdr','渲染成片');let start;
  try{start=await(await fetch('/api/render',{method:'POST',body:JSON.stringify({limit:null})})).json();}
  catch(e){rendering=false;toast('⚠ 连不上工作台服务');return;}
  if(start.ok===false){rendering=false;clearRun();notifyWB('err',start.msg);return;}
  let j;
  do{j=await(await fetch('/api/status')).json();
    if(j.busy)btnProg((j.done||0)+'/'+(j.total||0));
    if(j.busy)await new Promise(r=>setTimeout(r,800));
  }while(j.busy);
  rendering=false;const _st=!!(j&&j.stopped);clearRun();
  load();
  if(_st){notifyWB('warn','已停止渲染，已完成的片段保留');return;}
  if(j.msg)notifyWB('err',j.msg);else notifyWB('ok','渲染完成 → 本项目 产物/成片/');}
async function poll(){let j;do{j=await(await fetch('/api/status')).json();let _sv='';if(j.busy&&!_runBtn)_sv+='<b style=color:#4fc3d9>⏳ 处理中…</b>';document.getElementById('st').innerHTML=_sv;
if(_runBtn&&j&&j.busy){const _p=(j.done||0)+"/"+(j.total||0);btnProg(_p);_runBtn.title=_runNM+(j.stop?" · 正在停止…":" · 再点一次 = 停止");if(j.stop)_runBtn.classList.add("stopreq");}
if(j.busy)await new Promise(s=>setTimeout(s,800));}while(j.busy);clearRun();rendering=false;load();return j;}
/* ===== 悬浮视频窗（原片对照） ===== */
const V2=document.getElementById('plyv'),QV=document.getElementById('qplyv');

function _syncCap(w,vid){if(!w||!w._subs)return;const cap=w.querySelector('.guidecap');if(!cap)return;const t=(w._t0||0)+vid.currentTime;let txt='';for(const c of w._subs){if(t>=c[0]-0.02&&t<c[1]+0.02){txt=c[2];break;}}cap.textContent=txt;}
V2.addEventListener('timeupdate',function(){_syncCap(document.getElementById('plywrap'),V2);});
QV.addEventListener('timeupdate',function(){_syncCap(document.getElementById('qplywrap'),QV);});
window.addEventListener('resize',function(){['plywrap','qplywrap'].forEach(function(id){var w=document.getElementById(id);if(w&&w._row){var vid=w.querySelector('video');var r=w._row;_applyCrop(w,vid,+(r.cx||0),+(r.cy||0),+(r.cw||1080),+(r.ch||606));}});});
let plyShown=false,dragging=false,lastNow=-1;
function rowAtSrcTime(t){let k=-1;for(let i=0;i<rows.length;i++){if(rows[i].start<=t+0.001)k=i;else break;}return k<0?0:k;}
function refreshPreviews(){
  try{ if(plyShown){const r=rows.find(x=>x.idx==sel); if(r) setGuide("plywrap",r);} }catch(e){}
  try{ if(qShown){const r=qlist[qk]; if(r) setGuide("qplywrap",r);} }catch(e){}
}
function setGuide(wid,r){const w=document.getElementById(wid);if(!w)return;
  const vid=w.querySelector("video");const gb=w.querySelector(".guidebox");const ln=w.querySelector(".guideline");const cap=w.querySelector(".guidecap");
  if(gb)gb.style.display="none";if(ln)ln.style.display="none";
  w._row=r||null;
  if(!r){w._subs=null;w.style.width="";w.style.height="";if(w._clip)w._clip.style.height="";if(vid){vid.style.transform="";vid.style.width="100%";vid.style.height="auto";}if(cap)cap.style.display="none";return;}
  const cx=+(r.cx||0),cy=+(r.cy||0),cw=+(r.cw||1080),ch=+(r.ch||606);
  _applyCrop(w,vid,cx,cy,cw,ch);
  if(cap){cap.style.display="flex";const isR=String(r.text).startsWith('【原声】');
    if(isR){w._subs=(r.subs&&r.subs.length)?r.subs:null;w._t0=(wid==='qplywrap')?(+(r.start||0)):0;_syncCap(w,vid);}
    else{w._subs=null;cap.textContent=String(r.text);}}
}
function boxPx(cx,cy,cw,ch){
  const W=SRCW,H=SRCH;
  let X=cx/1080*W,Y=cy/606*H,CW=Math.max(2,cw/1080*W),CH=Math.max(2,ch/606*H);
  X=Math.max(0,Math.min(X,W-2));Y=Math.max(0,Math.min(Y,H-2));
  CW=Math.min(CW,W-X);CH=Math.min(CH,H-Y);
  return {X,Y,CW,CH};
}
function _applyCrop(w,vid,cx,cy,cw,ch){
  let clip=w._clip;
  if(!clip){clip=document.createElement('div');clip.style.cssText='position:relative;overflow:hidden;width:100%;line-height:0';w.insertBefore(clip,vid);clip.appendChild(vid);w._clip=clip;}
  const host=(w.parentElement&&w.parentElement.clientWidth)||336;
  const q=boxPx(cx,cy,cw,ch);
  const s=host/q.CW;
  const bh=Math.round(q.CH*s);
  const lineH=Math.max(18,Math.round(host*0.07));
  w.style.overflow='hidden'; w.style.width=host+'px'; w.style.height=(bh+lineH)+'px';
  clip.style.height=bh+'px';
  vid.style.width=Math.round(SRCW*s)+'px'; vid.style.height=Math.round(SRCH*s)+'px';
  vid.style.transform='translate3d('+Math.round(-q.X*s)+'px,'+Math.round(-q.Y*s)+'px,0)';
  const gb=w.querySelector('.guidebox'); if(gb){gb.style.display='none';}
  const cap=w.querySelector('.guidecap'); if(cap){cap.style.display='flex';cap.style.top=bh+'px';cap.style.bottom='auto';cap.style.height=lineH+'px';cap.style.alignItems='center';cap.style.justifyContent='center';cap.style.paddingTop='0';}
}
async function togglePly(){const el=document.getElementById('ply');
  if(plyShown){plyShown=false;el.style.display='none';V2.pause();return;}
  plyShown=true;el.style.display='';if(!V2.src)V2.src='/media/movie';
  const r=rows.find(x=>x.idx==sel);if(r)V2.currentTime=r.start;setGuide("plywrap",r);
  V2.play();}
function seekRow(i){const r=rows.find(x=>x.idx==i);if(!r)return;
  const el=document.getElementById('ply');if(el.style.display==='none')togglePly();
  V2.currentTime=r.start;V2.play();setGuide("plywrap",r);markNow(rows.findIndex(x=>x.idx==i));}
V2.ontimeupdate=()=>{};
function doTts(i){const r=rows.find(x=>x.idx==i);if(!r)return;
  if(r.tts&&r.audio){play(i,r.audio);return;}
  act('/api/tts',i);}
let sel=null,selNow=-1,selSet=new Set(),lastCk=null;
function visibleRows(){const q=(document.getElementById('q')?.value||'').trim(),f=document.getElementById('flt')?.value||'all';
  return rows.filter(r=>{if(q&&!(String(r.text).includes(q)||String(r.idx)===q))return false;
    const bad=r.adur&&(r.end-r.start)<r.adur+0.05;
    const isR=String(r.text).startsWith('【原声】');
    if(f==='narr')return !isR;
    if(f==='R')return isR;
    if(f==='short')return !!bad;
    if(f==='notts')return !r.tts&&!isR;
    if(f==='nomatch')return !isR&&!r.matched;
    if(f==='match')return r.text!==r.mtxt&&(isR||r.tts);
    return true;});}
function fltCount(f){return rows.filter(r=>{const bad=r.adur&&(r.end-r.start)<r.adur+0.05;const isR=String(r.text).startsWith('【原声】');
  if(f==='narr')return !isR; if(f==='R')return isR; if(f==='short')return !!bad;
  if(f==='notts')return !r.tts&&!isR; if(f==='nomatch')return !isR&&!r.matched; if(f==='match')return r.text!==r.mtxt&&(isR||r.tts);
  return false;}).length;}
function refreshFlt(){const sel=document.getElementById('flt');if(!sel)return;
  [...sel.options].forEach(o=>{if(o.value==='all'){o.textContent='全部 ('+rows.length+')';return;}
    const n=fltCount(o.value);o.textContent=o.textContent.replace(/\s*\(\d+\)$/,'')+' ('+n+')';});
  const b1=document.getElementById('bdTts');
  const n1=fltCount('notts');
  if(b1){b1.textContent=n1||'';b1.style.display=n1?'':'none';}eqBtns();}
function paintSel(){document.querySelectorAll('#tb tr[id]').forEach(t=>{const i=+t.id.slice(1);
  if(!isNaN(i))t.classList.toggle('cksel',selSet.has(i));});
  const cor=document.getElementById('corner');const vs=visibleRows().map(r=>r.idx);
  if(cor)cor.style.background=(vs.length&&vs.every(x=>selSet.has(x)))?'#2d5aa0':'';
  const ce=document.getElementById('cnt');if(ce)ce.textContent='';   // 不再显示“筛选 x/y 行 · 已选 n”
  refreshFlt();}
function selRow(e,i){if(window._editing)return;
  if(e.shiftKey&&lastCk!=null){const vs=visibleRows().map(r=>r.idx);const a=vs.indexOf(lastCk),b=vs.indexOf(i);
    if(a>=0&&b>=0)selSet=new Set(vs.slice(Math.min(a,b),Math.max(a,b)+1));}
  else if(e.metaKey||e.ctrlKey){selSet.has(i)?selSet.delete(i):selSet.add(i);lastCk=i;}
  else{selSet=new Set([i]);lastCk=i;
    if(plyShown){const r=rows.find(x=>x.idx==i);if(r){V2.currentTime=r.start;V2.play();setGuide("plywrap",r);markNow(rows.findIndex(x=>x.idx==i));}}}
  sel=i;paintSel();
  if(qShown){const q=qlist.findIndex(x=>x.idx==i);if(q>=0){qk=q;loadQ();}}}
function selAll(e){e&&e.stopPropagation();const vs=visibleRows().map(r=>r.idx);
  const all=vs.length&&vs.every(x=>selSet.has(x));
  selSet=all?new Set():new Set(vs);paintSel();}
function editText(i,td){const r=rows.find(x=>x.idx==i);if(!r||window._editing)return;
  window._editing=true;
  td.innerHTML='<input class=edit value="'+esc(r.text).replace(/"/g,'&quot;')+'">';
  const inp=td.firstChild;inp.focus();inp.select();
  const done=commit=>{if(!window._editing)return;window._editing=false;
    const v=inp.value.trim();td.innerHTML=cellBody(r);
    if(commit&&v&&v!==r.text)setv(i,'text',v);};
  inp.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();done(true);}else if(e.key=='Escape'){e.preventDefault();done(false);}};
  inp.onblur=()=>done(true);}
function tc(s){s=+s||0;return String(Math.floor(s/60)).padStart(2,'0')+':'+(s%60).toFixed(1).padStart(4,'0')}
async function editSubs(i,td){const r=rows.find(x=>x.idx==i);if(!r||window._editing)return;
  window._editing=true;
  if(!r.subs||!r.subs.length){const rs=await fetch('/api/rows?idx='+i).then(x=>x.json()).catch(()=>null);
    if(rs&&rs[0]&&rs[0].subs&&rs[0].subs.length)Object.assign(r,rs[0]);}   // 页面数据过期→先回源，别把有字幕的块显示成空框
  const cues=(r.subs&&r.subs.length)?r.subs:[];
  const txt=cues.map(c=>tc(c[0])+' '+c[2]).join("\n");
  td.innerHTML='<textarea class="ta" spellcheck=false title="每行：时间码 空格 字幕文本（出现时间=时间码，消失时间=下一句开始）" style="width:100%;min-height:'+(Math.max(2,cues.length)*20+14)+'px">'+esc(txt)+'</textarea>';
  const ta=td.firstChild;ta.focus();
  const done=async commit=>{if(!window._editing)return;window._editing=false;
    if(!commit){td.innerHTML=cellBody(r);return;}
    const raw=[],_bad=[];ta.value.split("\n").forEach(ln=>{ln=ln.trim();if(!ln)return;
      const m=ln.match(/^((?:\d{1,2}:)*\d{1,3}(?:\.\d+)?)(?:\s*-\s*((?:\d{1,2}:)*\d{1,3}(?:\.\d+)?))?\s+(.+)$/);
      if(m){const a=parseT(m[1]);
        if(!isNaN(a))raw.push([a,m[2]?(isNaN(parseT(m[2]))?null:parseT(m[2])):null,m[3].trim()]);
        else{const ref=cues[raw.length];_bad.push(ln);raw.push(ref?[+ref[0],+ref[1],ref[2]]:[0,null,ln])}}
      else{const ref=cues[raw.length];raw.push(ref?[+ref[0],+ref[1],ln]:[0,null,ln])}});
    if(!raw.length){td.innerHTML=cellBody(r);if(cues.length)toast('未填内容，已保留原字幕');return;}
    if(_bad.length)toast('⚠ '+_bad.length+' 行时间码无法识别，已保留原时间');   // 空提交＝误触，不清空
    const cues2=raw.map((x,k)=>{let b=x[1];if(b==null)b=(k+1<raw.length&&raw[k+1][0]>x[0])?raw[k+1][0]:+(x[0]+2.5).toFixed(3);
      return [+(+x[0]).toFixed(3),+(Math.max(b,x[0]+0.3)).toFixed(3),x[2]]});
    try{const j=await(await fetch('/api/set_subs',{method:'POST',body:JSON.stringify({idx:i,cues:cues2})})).json();
      if(j.ok)r.subs=j.subs;else if(j.err)toast(j.err);}catch(e){}
    td.innerHTML=cellBody(r);reslice(i);};
  ta.onkeydown=e=>{if((e.metaKey||e.ctrlKey)&&e.key=='Enter'){e.preventDefault();done(true);}else if(e.key=='Escape'){e.preventDefault();done(false);}};
  ta.onblur=()=>done(true);}
function subClick(ev,i){ev.stopPropagation();const el=document.getElementById('r'+i);const td=el&&el.querySelector("td:nth-child(2)");if(td)editSubs(i,td);}
async function mergeOrig(i){const j=await(await fetch('/api/merge_orig',{method:'POST',body:JSON.stringify({idx:i})})).json();
if(j.ok){toast('已合并 '+j.merged+' 行为连续原片：'+(+j.start).toFixed(1)+'~'+(+j.end).toFixed(1)+'s');selSet.clear();load()}else toast(j.err||'合并失败')}
function editTime(i,k,td){const r=rows.find(x=>x.idx==i);if(!r||window._editing)return;
  window._editing=true;td.innerHTML='<input class=edit style="width:120px" value="'+fmt(r[k])+'">';
  const inp=td.firstChild;inp.focus();inp.select();
  const done=commit=>{if(!window._editing)return;window._editing=false;td.textContent=fmt(r[k]);
    if(commit){const v=parseT(inp.value);if(!isNaN(v)&&Math.abs(v-r[k])>0.004)setv(i,k,v);}};
  inp.onkeydown=e=>{if(e.key=='Enter'){e.preventDefault();done(true);}else if(e.key=='Escape'){e.preventDefault();done(false);}};
  inp.onblur=()=>done(true);}
async function batchTts(){if(runClick('btts','音频生成'))return;if(!selSet.size){toast('先点击选中行（Shift/Ctrl 多选，◢ 全选）');return;}
  const n=selSet.size,h=busy('btts','⏳ 生成中…','音频生成');
  let j;try{const r0=await(await fetch('/api/tts',{method:'POST',body:JSON.stringify({idx:[...selSet]})})).json();
    if(r0&&r0.ok===false){unb(h);notifyWB('err',r0.msg||'已有任务进行中');return;}
    j=await poll();}finally{unb(h);}
  if(j&&j.stopped)notifyWB('warn','已停止音频生成，未做的行保持原样');
  else if(j&&j.msg)notifyWB('err',j.msg);
  else notifyWB('ok','音频生成完成，共处理 '+n+' 行');}
async function batchMatch(){if(runClick('bslc','画面匹配'))return;if(!selSet.size){toast('先点击选中行（Shift/Ctrl 多选，◢ 全选）');return;}
  const n=selSet.size,h=busy('bslc','⏳ 匹配中…','画面匹配');
  let j;try{
    const r0=await(await fetch('/api/rematch',{method:'POST',body:JSON.stringify({idx:[...selSet]})})).json();
    if(r0.ok===false){unb(h);notifyWB('err',r0.msg||'失败');return;}
    j=await poll();
  }finally{unb(h);}
  if(j&&j.stopped)notifyWB('warn','已停止画面匹配，未匹配的行不做改动');
  else if(j&&j.msg)notifyWB('err',j.msg);
  else notifyWB('ok','画面匹配完成，共处理 '+n+' 行');}
/* ===== 预览队列（独立悬浮窗 #qply） ===== */
let qk=-1,qlist=[],qgen=0,qShown=false,FASTPREVIEW=true;   // 快速预览：播已切好的 rowNNN + DOM 叠字幕，不渲染
function preview(){if(qShown){stopQueue();return;}startQueue(sel!=null?sel:(rows.length?rows[0].idx:1));}
function startQueue(i){qShown=true;document.getElementById('qply').style.display='';
  qlist=rows.slice();qk=qlist.findIndex(x=>x.idx==i);if(qk<0)qk=0;loadQ();}
async function loadQ(){const gen=++qgen;
  while(qk>=0&&qk<qlist.length&&!qlist[qk].clip)qk++;
  if(qk<0||qk>=qlist.length){stopQueue();toast('预览结束');return;}
  const r=qlist[qk];
  document.getElementById('qtag').textContent=(FASTPREVIEW?('⚡ 快速 '+(qk+1)+'/'+qlist.length):'⏳ 渲染中…');
  if(r.poster){QV.poster=r.poster;new Image().src=r.poster;}
  // 快速预览：直接播已切好的 rowNNN(含裁剪+原声) + DOM 叠字幕，零渲染、瞬时
  if(FASTPREVIEW&&r.clip){
    P.pause();QV.src=r.clip;
    setGuide("qplywrap",r);   // 用 CSS 裁剪只显示黄框内(零渲染)+叠字幕，近似成片取景
    const goF=()=>{if(gen!==qgen||!qShown)return;QV.currentTime=0;QV.play();
      if(!String(r.text).startsWith('【原声】')&&r.audio){try{P.src=r.audio;P.currentTime=0;P.play();}catch(e){}}};
    if(QV.readyState>=1)goF();else QV.onloadedmetadata=()=>{QV.onloadedmetadata=null;goF();};
    markNow(qlist.indexOf(r));
    if(document.getElementById('qfollow').checked){const e=document.getElementById('r'+r.idx);if(e){const b=e.getBoundingClientRect();if(b.top<60||b.bottom>innerHeight-20)e.scrollIntoView({block:'nearest'});}}
    return;}
  // 精确预览=真渲染：播该行按当前框渲染的 prev（与成片同一函数产出，画面/声音/字幕全一致）
  let u=null;
  {document.getElementById('qtag').textContent='⏳ 渲染中… '+(qk+1)+'/'+qlist.length;
    const j=await fetch('/api/preview',{method:'POST',body:JSON.stringify({idx:r.idx})}).then(x=>x.json()).catch(()=>({}));
    if(gen!==qgen||!qShown)return;
    if(j&&j.ok){u=j.url;r.prevurl=u;}else{qk++;return loadQ();}}
  setGuide("qplywrap",null);P.pause();
  QV.src=u;
  const go=()=>{if(gen!==qgen||!qShown)return;document.getElementById('qtag').textContent='🎬 精确 '+(qk+1)+'/'+qlist.length;QV.currentTime=0;QV.play();};
  if(QV.readyState>=1)go();else QV.onloadedmetadata=()=>{QV.onloadedmetadata=null;go();};
  markNow(qlist.indexOf(r));
  if(document.getElementById('qfollow').checked){const e=document.getElementById('r'+r.idx);
    if(e){const b=e.getBoundingClientRect();if(b.top<60||b.bottom>innerHeight-20)e.scrollIntoView({block:'nearest'});}}}
function fastCap(w,r){const cap=w.querySelector('.guidecap');w._row=r;
  const isR=String(r.text).startsWith('【原声】');
  if(cap)cap.style.display='flex';
  if(isR){w._subs=(r.subs&&r.subs.length)?r.subs:null;w._t0=+(r.start||0);}
  else{w._subs=null;if(cap)cap.textContent=String(r.text);}
  _syncCap(w,w.querySelector('video'));}
function toggleQMode(){FASTPREVIEW=!FASTPREVIEW;const b=document.getElementById('qmode');if(b){b.textContent=FASTPREVIEW?'⚡快速':'🎬精确';b.style.background=FASTPREVIEW?'#2a7a3a':'#a8712a';}if(qShown){qgen++;loadQ();}}
function stopQueue(){qgen++;qShown=false;qk=-1;P.pause();QV.pause();
  document.getElementById('qply').style.display='none';}

QV.onended=()=>{if(!qShown)return;qk++;loadQ();};
function ctxMenu(e,i){const m=document.getElementById('ctx');
  m.innerHTML='<div onclick="insBefore('+i+')">在上方插入解说行</div><div onclick="ins('+i+')">在下方插入解说行</div>'
   +'<div onclick="insOrigBefore('+i+')">在上方插入原片行</div><div onclick="insOrig('+i+')">在下方插入原片行</div>'
   +'<div onclick="copyText('+i+')">复制解说词</div><div onclick="seekRowOnly('+i+')">只看画面（原片）</div>'
  +(String((rows.find(x=>x.idx==i)||{}).note||"").indexOf("原声")===0?('<div onclick="mergeOrig('+i+')">⧺ 合并相邻原片行（连成一段）</div><div onclick="toggleOrigMode('+i+')">'+(String((rows.find(x=>x.idx==i)||{}).note||"").indexOf("逐句")>=0?"✔ 连续原片（一刀切·默认）":"✘ 逐句切分（掐句间停顿）")+'</div>'):'')
   +'<div class=danger onclick="del('+i+')">删除本行</div>';
  m.style.display='block';m.style.left=Math.min(e.clientX,innerWidth-210)+'px';m.style.top=Math.min(e.clientY,innerHeight-210)+'px';
  e.preventDefault();return false;}
document.addEventListener('click',()=>document.getElementById('ctx').style.display='none');
document.addEventListener('keydown',e=>{if(e.key=='Escape'&&selSet.size){selSet=new Set();draw();}});
async function insBefore(i){await fetch('/api/insert',{method:'POST',body:JSON.stringify({before:i})});selSet.clear();load();}
async function insOrig(i){await fetch('/api/insert',{method:'POST',body:JSON.stringify({after:i,type:"orig"})});selSet.clear();load();}
async function insOrigBefore(i){await fetch('/api/insert',{method:'POST',body:JSON.stringify({before:i,type:"orig"})});selSet.clear();load();}
async function toggleOrigMode(i){const r=rows.find(x=>x.idx==i);if(!r)return;
const per=String(r.note||"").indexOf("逐句")>=0;const note=per?"原声":"原声逐句";
await fetch('/api/set',{method:'POST',body:JSON.stringify({idx:i,note:note})});toast(per?"已改为连续原片（一刀切）":"已改为逐句切分");load();}
function copyText(i){const r=rows.find(x=>x.idx==i);if(r)navigator.clipboard.writeText(r.text).then(()=>toast('已复制'));}
function seekRowOnly(i){seekRow(i);}
const MOVIE_NAME='__MOVIE_NAME__',SRCW=__SRCW__,SRCH=__SRCH__,JSVER='__JSVER__';
let TARGET_AR=null;   // 裁剪框目标比例(宽/高)；null=原始(满帧/自由裁剪)
let AR_CUSTOM_W='',AR_CUSTOM_H='';   // 自定义比例的宽/高输入缓存
document.documentElement.style.setProperty('--sar',(SRCH/SRCW).toFixed(4));
function markNow(k){const r=rows[k];if(!r)return;selNow=r.idx;
  document.querySelectorAll('#tb tr.now').forEach(e=>e.classList.remove('now'));
  const e=document.getElementById('r'+r.idx);if(e)e.classList.add('now');}
(async function(){try{const j=await(await fetch('/api/version')).json();if(j.v!==JSVER){const d=document.createElement('div');d.style.cssText='position:fixed;top:0;left:0;right:0;z-index:9999;background:#c0392b;color:#fff;padding:8px 14px;font:14px/1.5 sans-serif;text-align:center';d.textContent='\u26a0 \u5de5\u4f5c\u53f0\u811a\u672c\u5df2\u8fc7\u671f\uff08\u9875\u9762 '+JSVER+' / \u670d\u52a1 '+j.v+'\uff09\u2014\u2014\u8bf7 Cmd+Shift+R \u5f3a\u5236\u5237\u65b0\u672c\u9875';document.body.appendChild(d);}}catch(e){}})();
(function(){
function drag(head,panel){let d=null;
 head.addEventListener('pointerdown',e=>{if(e.target.closest("button,select,input,label"))return;
  const r=panel.getBoundingClientRect();panel.style.left=r.left+'px';panel.style.top=r.top+'px';panel.style.right='auto';panel.style.bottom='auto';
  d={x:e.clientX,y:e.clientY,lx:r.left,ly:r.top};dragging=true;head.setPointerCapture(e.pointerId);e.preventDefault();});
 head.addEventListener('pointermove',e=>{if(!d)return;panel.style.left=(d.lx+e.clientX-d.x)+'px';panel.style.top=(d.ly+e.clientY-d.y)+'px';});
 head.addEventListener('pointerup',()=>{d=null;setTimeout(()=>dragging=false,80);});}
function rez(grip,panel){let gd=null;
 grip.addEventListener('pointerdown',e=>{const r=panel.getBoundingClientRect();panel.style.left=r.left+'px';panel.style.top=r.top+'px';panel.style.right='auto';panel.style.bottom='auto';
  gd={x:e.clientX,w:panel.offsetWidth};grip.setPointerCapture(e.pointerId);e.preventDefault();e.stopPropagation();});
 grip.addEventListener('pointermove',e=>{if(!gd)return;panel.style.width=Math.min(1080,Math.max(240,gd.w+e.clientX-gd.x))+'px';});
 grip.addEventListener('pointerup',()=>gd=null);}
const P1=document.getElementById('ply'),P2=document.getElementById('qply');
drag(document.getElementById('plyhead'),P1);drag(document.getElementById('qhead'),P2);
rez(document.getElementById('grip'),P1);rez(document.getElementById('qgrip'),P2);

})();
load();loadVoices();eqBtns();
(async function(){try{const j=await(await fetch('/api/status')).json();
 if(!j||!j.busy)return;const k=KBTN[j.kind];if(!k)return;
 const b=markRun(k[0],k[1]);if(b){btnProg((j.done||0)+'/'+(j.total||0));b.title=k[1]+' · 再点一次 = 停止';}
 if(j.kind==='render')rendering=true;poll();}catch(e){}})();</script></body></html>"""

if __name__=="__main__":
    port=int(sys.argv[1]) if len(sys.argv)>1 else 8765
    try:
        load_script()
        load()
        coalesce_runs("startup")
        normalize_after_replace("startup")
        regen_subs()
        sess_load()
    except Exception as e:
        print("[startup] 初始项目加载失败(服务照常起，等待切换项目):", str(e)[:160])
    print("工作台: http://localhost:%d  rows=%d  已缓存结果%d行"%(port,len(L),len(SESS["res"])))
    ThreadingHTTPServer(("127.0.0.1",port),H).serve_forever()
