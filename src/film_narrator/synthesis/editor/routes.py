#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频合成路由、时间轴和渲染任务。"""
import json,re,os,sys,threading,subprocess,hashlib,wave,asyncio,urllib.parse,pathlib
from collections import OrderedDict
from pathlib import Path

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
MATCH_PROMPT_FP=GEN/"prompts"/"match_table.md"   # 匹配提示词唯一真源（含 {{SCRIPT}}/{{DRAFT}} 占位）
PINNED=(os.environ.get("VZB_PROJECT") or "").strip()   # 网关拉起的钉死 worker：只服务本项目，use_project 不再切项目
sys.path.insert(0,str(ROOT))
try:
    import keysrc
except Exception:
    keysrc=None
import sys as _ps;_ps.path.insert(0,str(GEN/"scripts"))
import profile as _pf
from film_narrator.services import timeline as _ops
from film_narrator.capabilities import media as _mp
from film_narrator.core import config as _cfg
import glob as _glob
try:
    from . import qc_flash as _qf
except Exception:
    _qf=None
BG_DEF=0.1    # 解说底下原片音量的全局默认(0~1)：默认10%＝原片音量的十分之一；行内留空取此值；工具栏可改并持久化到 profile.bg_def
def _paths():
    global PR,AUD,PNG,CLIPS,OUT,PREVIEW,ROWS,UND,RED,SRC,SRT_FP,VOICE,RATE,GAP,FILM_END,VOICE_SEL,MATCH_MODEL_FP,SESS_FP,BG_DEF
    PR=_pf.load(); _pf.ensure_dirs()
    AUD=_pf.audio_dir(); PNG=_pf.png_dir(); CLIPS=_pf.clips_dir(); PREVIEW=_pf.mid_dir()
    OUT=pathlib.Path(_pf.out_dir()); ROWS=_pf.rows_fp(); UND=_pf.undo_dir(); RED=_pf.redo_dir()
    VOICE_SEL=_pf.voice_sel_fp(); MATCH_MODEL_FP=_pf.matching_model_fp(); SESS_FP=_pf.match_session_fp()
    SRC=PR["src_video"]
    VOICE=PR["voice"]; RATE=PR["rate"]; GAP=PR.get("gap",0.08); FILM_END=float(PR["film_end"])
    try: BG_DEF=max(0.0,min(1.0,float(PR.get("bg_def",BG_DEF))))
    except Exception: pass
    # An explicit empty selection must survive reload even when old SRT files remain.
    material=_pf.ROOT/"projects"/_pf.active_id()/"state"/"material.json"
    try: selected=json.loads(material.read_text(encoding="utf-8"))
    except (OSError,ValueError): selected={}
    if "srt" in selected:
        SRT_FP=selected["srt"] or ""
    else:
        SRT_FP=PR.get("srt") or ""
        if not SRT_FP or not Path(SRT_FP).is_file():
            files=[f for f in (_pf.ROOT/"projects"/_pf.active_id()/"素材/字幕").glob("*.srt") if "片尾OCR" not in f.name]
            SRT_FP=str(files[0]) if files else ""
            if not _pf.active_id() and not SRT_FP:
                SRT_FP=(_glob.glob(str(ROOT/"input/OCR字幕/*.srt")) or [""])[0]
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
FAV_FP=ROOT/"src/film_narrator/studio"/"state"/"voice_favs.json"   # 音色收藏（全局，跨项目共用）
def _vj(fp,d):
    try: return json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception: return d
def _vs(fp,x):
    fp=Path(fp)
    try: fp.parent.mkdir(parents=True,exist_ok=True)
    except Exception: pass
    fp.write_text(json.dumps(x,ensure_ascii=False,indent=1),encoding="utf-8")
def _tts_secret(name):
    return keysrc.key(name) if keysrc else os.getenv(name,"")

def _moss_cfg():
    c=_vj(TTS_CFG,{}); return c.get("MOSS_API_KEY","") or _tts_secret("MOSS_API_KEY"), c.get("MOSS_TTS_MODEL","moss-tts-2.0-flash-preview"), c.get("MOSS_BASE","https://api.mosi.cn/v1"), (c.get("voices") or {})
VOICE_SNAP={}   # 配音任务开工瞬间锁定的音色；剪辑台同时只跑一个任务（runjob 的 busy 闸门），
                # 合成跑在线程池里，threading.local 传不进去，故用模块级单任务快照
def voice_sel():
    """音色选择。

    配音任务读开工瞬间锁定的快照（VOICE_SNAP）：一批几十上百行，中途改了音色
    会让前半批和后半批用两种声音，成片里听起来就是"声音跳了"。
    界面请求没有快照，永远现读，显示的即当前选择。
    """
    if VOICE_SNAP: return dict(VOICE_SNAP)
    return _vj(VOICE_SEL,{"mode":_cfg.tts_engine()})   # 默认引擎取 config [tts].engine，无则 edge
_EDGE_ZH={"Xiaoxiao":"晓晓","Xiaoyi":"晓伊","Yunxi":"云希","Yunjian":"云健","Yunyang":"云扬","Yunhao":"云浩",
 "Yunxia":"云夏","Yunfeng":"云丰","Yunye":"云夜","Yunzhou":"云舟","Yunze":"云泽","Xiaobei":"晓北","Xiaoni":"晓妮",
 "Xiaoxuan":"晓萱","Xiaoqian":"晓倩","Xiaorui":"晓睿","Xiaoshuang":"晓双","Xiaowei":"晓伟","Xiaoxue":"晓雪",
 "Xiaochen":"晓辰","Xiaoqiu":"晓秋","Xiaomo":"晓墨","Xiaohan":"晓涵","HsiaoChen":"晓臻","HsiaoYu":"晓雨","YunJhe":"云哲"}
# Edge 内置旁白音色目录（官方全量中文音色，兜底用）：(voice_id, 名称, 性别, 场景)
EDGE_VOICES=[("zh-CN-XiaoxiaoNeural","晓晓","女","新闻,小说"),("zh-CN-XiaoyiNeural","晓伊","女","卡通,小说"),
 ("zh-CN-YunjianNeural","云健","男","体育,小说"),("zh-CN-YunxiNeural","云希","男","小说"),
 ("zh-CN-YunxiaNeural","云夏","男","卡通,小说"),("zh-CN-YunyangNeural","云扬","男","新闻"),
 ("zh-CN-liaoning-XiaobeiNeural","晓北","女","方言·东北"),("zh-CN-shaanxi-XiaoniNeural","晓妮","女","方言·陕西"),
 ("zh-HK-HiuGaaiNeural","佳倩","女","粤语·通用"),("zh-HK-HiuMaanNeural","佳男","女","粤语·通用"),
 ("zh-HK-WanLungNeural","万龙","男","粤语·通用"),("zh-TW-HsiaoChenNeural","晓臻","女","台湾·通用"),
 ("zh-TW-HsiaoYuNeural","晓雨","女","台湾·通用"),("zh-TW-YunJheNeural","云哲","男","台湾·通用")]
_EDGE_SCEN={"News":"新闻","Novel":"小说","Cartoon":"卡通","Sports":"体育","Dialect":"方言","General":"通用",
 "Multilingual":"多语言","Conversation":"对话","Voicemail":"留言","ChildrensStory":"儿童故事"}
_EDGE_EXTRA={"zh-CN-XiaoxiaoNeural":"温柔女声","zh-CN-XiaoyiNeural":"甜美女声","zh-CN-YunjianNeural":"磁性男声",
 "zh-CN-YunxiNeural":"阳光男声","zh-CN-YunxiaNeural":"可爱童声","zh-CN-YunyangNeural":"播报男声",
 "zh-CN-liaoning-XiaobeiNeural":"东北女声","zh-CN-shaanxi-XiaoniNeural":"陕西女声",
 "zh-HK-HiuGaaiNeural":"温柔女声","zh-HK-HiuMaanNeural":"甜美女声","zh-HK-WanLungNeural":"沉稳男声",
 "zh-TW-HsiaoChenNeural":"知性女声","zh-TW-HsiaoYuNeural":"温柔女声","zh-TW-YunJheNeural":"阳光男声"}
def _edge_cat(vid,gender,loc,cats):
    """Edge 官方分类 → 界面场景分组（多标签取首个）"""
    if loc in ("zh-HK","zh-TW"): return "粤语 / 台湾"
    if "Dialect" in cats: return "方言"
    for c in cats:
        if c in _EDGE_SCEN and _EDGE_SCEN[c]!="通用": return _EDGE_SCEN[c]
    if not cats:
        for k in ("News","Novel","Cartoon","Sports"):
            if k in (vid or ""): pass
    return "通用"
def _edge_voice_groups():
    """Edge 音色分组：官方 list_voices 动态全量（10分钟缓存），失败退回内置表。

    返回 [(分类, [(voice_id,label)])]，分类内女声在前，与旧内置表标签风格一致。
    """
    def build():
        g=[]
        if edge_tts:
            try:
                for v in asyncio.run(edge_tts.list_voices()):
                    loc=v.get("Locale",""); vid=v.get("ShortName","")
                    if not (loc.startswith("zh-") or "Multilingual" in loc): continue
                    if loc=="zh-CN" and not (vid.startswith("zh-CN-") or "zh-CN" in loc): pass
                    tag=v.get("VoiceTag",{}) or {}
                    cats=tag.get("ContentCategories",[]) or []
                    styles=tag.get("VoicePersonalities",[]) or []
                    short=re.sub(r"Neural$","",vid.split("-")[-1])
                    nm=_EDGE_ZH.get(short,short)
                    sc=", ".join(_EDGE_SCEN.get(c,c) for c in cats[:2]) or "通用"
                    extra="".join(styles[:1]) or _EDGE_EXTRA.get(vid,"")
                    lab=nm+" · "+(extra or sc)+(("（"+sc+"）") if extra and extra!=sc else "")
                    g.append((_edge_cat(vid,v.get("Gender",""),loc,cats),vid,lab,v.get("Gender","")))
            except Exception: g=[]
        if not g:   # 无 edge_tts 模块/网络失败：试 CLI 列表（性别+官方场景标签）
            try:
                txt=subprocess.run(["edge-tts","--list-voices"],capture_output=True,text=True,timeout=60).stdout
                for ln in txt.splitlines():
                    c=ln.split()
                    if len(c)>=3 and (c[0].startswith("zh-") or c[0].startswith("zh_")):
                        vid=c[0]; gender="Male" if c[1]=="Male" else "Female"
                        cats=[x.strip() for x in ",".join(c[2:3]).split(",")]
                        loc="-".join(vid.split("-")[:2])
                        short=re.sub(r"Neural$","",vid.split("-")[-1]); nm=_EDGE_ZH.get(short,short)
                        sc=", ".join(_EDGE_SCEN.get(x,x) for x in cats if x in _EDGE_SCEN) or "通用"
                        lab=nm+" · "+(_EDGE_EXTRA.get(vid) or sc)
                        g.append((_edge_cat(vid,gender,loc,cats),vid,lab,gender))
            except Exception: pass
        if not g:
            for vid,nm,gender,sc in EDGE_VOICES:
                cat=("粤语 / 台湾" if ("zh-HK" in vid or "zh-TW" in vid) else ("方言" if "方言" in sc else sc.split(",")[0]))
                g.append((cat,vid,nm+" · "+_EDGE_EXTRA.get(vid,sc),gender and gender[0] or ""))
        out={}
        for cat,vid,lab,gender in g: out.setdefault(cat,[]).append((gender=="Male",vid,lab))
        order=["新闻","小说","卡通","体育","对话","儿童故事","通用","方言","粤语 / 台湾"]
        cats=[c for c in order if c in out]+[c for c in out if c not in order]
        return [(c,[ (vid,lab) for _,vid,lab in sorted(out[c],key=lambda x:x[0]) ]) for c in cats]
    return _cached_voices("__edge__",build)
# 百度智能云官方音色全量清单（84个，来自官方《音色列表》文档）：(音库, 场景, per, 名称·特点)
BAIDU_GROUPS=[
    ("大模型音库","超拟人多情感","4189","度涵竹 · 开朗女声"),
    ("大模型音库","超拟人多情感","4194","度嫣然 · 活泼女声"),
    ("大模型音库","超拟人多情感","4193","度泽言 · 开朗男声"),
    ("大模型音库","超拟人多情感","4195","度怀安 · 磁性男声"),
    ("大模型音库","超拟人多情感","4196","度清影 · 甜美女声"),
    ("大模型音库","超拟人多情感","4197","度沁遥 · 知性女声"),
    ("大模型音库","超拟人单情感","4179","度泽言 · 温暖男声"),
    ("大模型音库","超拟人单情感","4146","度禧禧 · 阳光女声"),
    ("大模型音库","超拟人单情感","6567","度小柔 · 温柔女声"),
    ("大模型音库","超拟人单情感","4156","度言浩 · 年轻男声"),
    ("大模型音库","超拟人单情感","4157","度言静 · 明亮女声"),
    ("大模型音库","方言","20100","度小粤 · 粤语女声"),
    ("大模型音库","方言","20101","度晓芸 · 粤语女声"),
    ("大模型音库","方言","4257","四川小哥 · 四川男声"),
    ("大模型音库","方言","4132","度阿闽 · 闽南男声"),
    ("大模型音库","方言","4139","度小蓉 · 四川女声"),
    ("大模型音库","方言","5977","台媒女声 · 台湾女声"),
    ("大模型音库","方言","4007","度小台 · 台湾女声"),
    ("大模型音库","方言","4150","度湘玉 · 陕西女声"),
    ("大模型音库","方言","4134","度阿锦 · 东北女声"),
    ("大模型音库","方言","4172","度筱林 · 天津女声"),
    ("大模型音库","方言","5980","度阿花 · 上海女声"),
    ("大模型音库","方言","4154","度老崔 · 北京男声"),
    ("臻品音库","对话助手","4340","懒羊羊"),
    ("臻品音库","对话助手","4341","猴哥"),
    ("臻品音库","对话助手","4342","熊二"),
    ("臻品音库","对话助手","4119","度小鹿 · 甜美女声"),
    ("臻品音库","对话助手","4105","度灵儿 · 清激女声"),
    ("臻品音库","对话助手","4117","度小乔 · 活泼女声"),
    ("臻品音库","对话助手","4288","度晴岚 · 甜美女声"),
    ("臻品音库","对话助手","4192","度青川 · 温柔男声"),
    ("臻品音库","对话助手","6561","度小乐 · 可爱童声"),
    ("臻品音库","对话助手","4103","度米朵 · 可爱女声"),
    ("臻品音库","对话助手","4190","度梓涵 · 甜美童声"),
    ("臻品音库","客服营销","4254","度小清 · 广告女声"),
    ("臻品音库","客服营销","4149","度星河 · 广告男声"),
    ("臻品音库","客服营销","5147","度常盈 · 客服女声"),
    ("臻品音库","客服营销","340701","度舒然 · 营销女声"),
    ("臻品音库","客服营销","340702","度小飒 · 直播女声"),
    ("臻品音库","客服营销","340703","度启明 · 直播男声"),
    ("臻品音库","资讯","4106","度博文 · 专业男主播"),
    ("臻品音库","资讯","4115","度小贤 · 电台男主播"),
    ("臻品音库","资讯","4278","度小贝 · 知识女主播"),
    ("臻品音库","资讯","4129","度小彦 · 知识男主播"),
    ("臻品音库","资讯","4140","度小新 · 专业女主播"),
    ("臻品音库","资讯","4100","度小雯 · 活力女主播"),
    ("臻品音库","资讯","5153","度常悦 · 民生女主播"),
    ("臻品音库","资讯","4226","南方 · 电台女主播"),
    ("臻品音库","资讯","4167","度忠祥 · 纪录片男声"),
    ("臻品音库","资讯","5976","度小皮 · 萌娃童声"),
    ("臻品音库","资讯","5971","度皮特 · 老外男声"),
    ("臻品音库","资讯","4164","度阿肯 · 主播男声"),
    ("臻品音库","资讯","4176","度有为 · 磁性男声"),
    ("臻品音库","资讯","4259","度小新 · 播音女声"),
    ("臻品音库","配音","4206","度博文 · 综艺男声"),
    ("臻品音库","配音","4147","度云朵 · 可爱童声"),
    ("臻品音库","配音","4144","度姗姗 · 娱乐女声"),
    ("臻品音库","配音","4143","度清风 · 配音男声"),
    ("臻品音库","配音","4141","度婉婉 · 甜美女声"),
    ("臻品音库","配音","4277","西贝 · 脱口秀女声"),
    ("臻品音库","配音","4114","阿龙 · 说书男声"),
    ("臻品音库","小说","4003","度逍遥 · 情感男声"),
    ("臻品音库","小说","6205","度悠然 · 旁白男声"),
    ("臻品音库","小说","6221","度云萱 · 旁白女声"),
    ("臻品音库","小说","6546","度清豪 · 逍遥侠客"),
    ("臻品音库","小说","6602","度清柔 · 温柔男神"),
    ("臻品音库","小说","6562","度雨楠 · 元气少女"),
    ("臻品音库","小说","6543","度雨萌 · 邻家女孩"),
    ("臻品音库","小说","6747","度书古 · 情感男声"),
    ("臻品音库","小说","6748","度书严 · 沉稳男声"),
    ("臻品音库","小说","6746","度书道 · 沉稳男声"),
    ("臻品音库","小说","6644","度书宁 · 亲和女声"),
    ("臻品音库","小说","4148","度小夏 · 甜美女声"),
    ("精品音库","小说","5003","度逍遥 · 情感男声"),
    ("精品音库","对话助手","5118","度小鹿 · 甜美女声"),
    ("精品音库","对话助手","103","度米朵 · 可爱童声"),
    ("精品音库","资讯","106","度博文 · 专业男主播"),
    ("精品音库","资讯","110","度小童 · 童声主播"),
    ("精品音库","小说","111","度小萌 · 软萌妹子"),
    ("精品音库","资讯","5","度小娇 · 成熟女主播"),
    ("基础音库","资讯","0","度小美 · 标准女主播"),
    ("基础音库","对话助手","1","度小宇 · 亲切男声"),
    ("基础音库","小说","3","度逍遥 · 情感男声"),
    ("基础音库","小说","4","度丫丫 · 童声"),
]
# 兼容旧引用：基础音库扁平表 (per, label)
BAIDU_VOICES=[(int(per),lab) for lib,_,per,lab in BAIDU_GROUPS if lib=="基础音库"]
def _edge_voice_id():
    """当前应使用的 edge 音色ID：选了 edge 具体音色则用之，否则回退项目默认 VOICE。"""
    v=voice_sel()
    if v.get("mode","edge")=="edge" and v.get("voice_id"): return v["voice_id"]
    return VOICE or "zh-CN-YunxiNeural"
def _edge_voice_label(vid=None):
    """edge 音色ID → 中文显示名（未知音色退回短名，如 zh-CN-YunxiNeural→云希）"""
    v=vid or VOICE or "zh-CN-YunxiNeural"
    short=re.sub(r"Neural$","",v.split("-")[-1]) or v
    return _EDGE_ZH.get(short,short)
def _voice_effective(v=None):
    """把音色选择解析成"实际会用来合成的那一个"，供界面如实显示。

    edge 的空 voice_id 会回退到项目默认音色，若把空值原样丢给前端，选择器只能
    显示占位词，看起来像"没选却能出片"。克隆模式没注册音色时保持空值——那是
    真的未选，应当拦住，不能伪装成已选。
    """
    v = v or voice_sel()
    mode = v.get("mode") or "edge"
    vid = str(v.get("voice_id") if v.get("voice_id") is not None else "")
    if mode in ("moss", "minimax", "elevenlabs"):
        return {"mode": mode, "voice_id": vid, "label": (v.get("label") or "") if vid else ""}
    if mode == "edge" and not vid:
        rid = _edge_voice_id()
        return {"mode": "edge", "voice_id": rid, "label": _edge_voice_label(rid)}
    return {"mode": mode, "voice_id": vid, "label": v.get("label") or ""}


def _voice_tag():
    v=voice_sel(); m=v.get("mode","edge")
    if m in ("moss","minimax","elevenlabs"):  return m+":"+str(v.get("voice_id",""))
    if m in _TTS_MODES: return m+":"+str(v.get("voice_id",""))
    if m=="baidu": return "baidu:"+str(v.get("voice_id",""))
    return "edge:"+_edge_voice_id()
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

def _clone_key_r(provider):
    c=_vj(TTS_CFG,{})
    if provider=="moss":       return c.get("MOSS_API_KEY","") or _tts_secret("MOSS_API_KEY")
    if provider=="minimax":    return c.get("MINIMAX_API_KEY","") or _tts_secret("MINIMAX_API_KEY") or os.getenv("MINIMAX_API_KEY","")
    if provider=="elevenlabs": return c.get("ELEVENLABS_API_KEY","") or _tts_secret("ELEVENLABS_API_KEY") or os.getenv("ELEVENLABS_API_KEY","")
    return ""
def _clone_synth(provider, text, voice_id):
    from film_narrator.capabilities import voice as _V
    key=_clone_key_r(provider)
    if not key: raise RuntimeError("未配置 %s API Key"%provider)
    return _V.synth(provider, key, voice_id, text)

# ── 配音合成引擎（TTS）：openai/siliconflow/azure/gtts/doubao ──
_CLONE_LABEL={"moss":"阿里云百炼","minimax":"MiniMax","elevenlabs":"ElevenLabs"}
_TTS_MODES=("openai","siliconflow","azure","gtts","doubao")
def _tts_key_r(provider):
    c=_vj(TTS_CFG,{})
    if provider=="openai":      return (_cfg.providers().get("openai",{}).get("api_key","") or _tts_secret("OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY","")), {}
    if provider=="siliconflow": return (_cfg.providers().get("siliconflow",{}).get("api_key","") or _tts_secret("SILICONFLOW_API_KEY") or os.getenv("SILICONFLOW_API_KEY","")), {}
    if provider=="azure":       return (c.get("AZURE_SPEECH_KEY","") or _tts_secret("AZURE_SPEECH_KEY"), {"region": c.get("AZURE_SPEECH_REGION","") or _tts_secret("AZURE_SPEECH_REGION") or "eastasia"})
    if provider=="gtts":        return ("", {})
    if provider=="doubao":      return (c.get("DOUBAO_ACCESS_TOKEN","") or _tts_secret("DOUBAO_ACCESS_TOKEN"), {"app_id": c.get("DOUBAO_APP_ID","") or _tts_secret("DOUBAO_APP_ID")})
    if provider=="elevenlabs":   return (c.get("ELEVENLABS_API_KEY","") or _tts_secret("ELEVENLABS_API_KEY") or os.getenv("ELEVENLABS_API_KEY","")), {}
    return "", {}
def _tts_synth(provider, voice, text):
    from film_narrator.capabilities import voice as _V
    p=_V.TTS_PROVIDERS.get(provider)
    if not p: raise RuntimeError("未知配音引擎: "+provider)
    key,extra=_tts_key_r(provider)
    if not key and not p.get("free"): raise RuntimeError("未配置 %s"%p["name"])
    return p["synth"](key, voice, text, **extra)
_VCACHE={}
def _cached_voices(pid, fn):
    import time as _t
    e=_VCACHE.get(pid); now=_t.time()
    if e and now-e[0]<600: return e[1]
    try: v=fn() or []
    except Exception: v=[]
    _VCACHE[pid]=(now,v); return v
def _tts_groups():
    from film_narrator.capabilities import voice as _V
    g=[]
    for pid,meta in _V.TTS_PROVIDERS.items():
        key,extra=_tts_key_r(pid)
        if not (meta.get("free") or key): continue
        voices=meta.get("voices",[])
        lv=meta.get("list_voices")
        if lv and key:
            fetched=_cached_voices(pid, lambda: lv(key, **extra))
            if fetched: voices=fetched
        items=[{"voice_id":v["id"],"label":v["name"]} for v in voices]
        cats=OrderedDict()
        for v in voices:
            cats.setdefault(v.get("cat") or "",[]).append({"voice_id":v["id"],"label":v["name"]})
        grp={"engine":pid,"label":meta["name"],"voices":items}
        if len(cats)>1 or (len(cats)==1 and list(cats)[0]):
            grp["cats"]=[{"cat":c,"voices":vs} for c,vs in cats.items() if vs]
        g.append(grp)
    return g

# ── 百度语音合成（大模型/臻品音色）mode=baidu ──
_BD_TOK={"tok":"","t":0.0}
def _baidu_cfg():
    c=_vj(TTS_CFG,{}); return (c.get("BAIDU_API_KEY","") or _tts_secret("BAIDU_API_KEY"),
                               c.get("BAIDU_SECRET_KEY","") or _tts_secret("BAIDU_SECRET_KEY"),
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
def _preview_synth(mode,voice_id,spd,fp):
    """按引擎合成一次固定试听文本到 fp（不缓存，供重试反复调用）。"""
    if mode=="baidu" and voice_id:
        fp.write_bytes(_baidu_synth(PREVIEW_TXT,voice_id,spd))
    elif mode in ("moss","minimax","elevenlabs") and voice_id:
        fp.write_bytes(_clone_synth(mode,PREVIEW_TXT,voice_id))
    elif mode in _TTS_MODES:
        fp.write_bytes(_tts_synth(mode,voice_id,PREVIEW_TXT))
    else:
        if edge_tts is None: raise RuntimeError("edge_tts 未安装")
        asyncio.run(edge_tts.Communicate(PREVIEW_TXT,(voice_id or _edge_voice_id()),rate=(spd or RATE)).save(str(fp)))

def _preview_fixed_fp(mode,voice_id,spd):
    """固定台词试听：按 音色+语速 缓存，只合成一次，之后直接复用。

    edge 等免费端点会偶发连接重置/限流（同一音色时好时坏），故失败时自动重试几次——
    等价于用户"再点一次"。快速失败可多试；慢超时不空等（总时长封顶）。"""
    import time as _t
    tag=("edge:"+(voice_id or _edge_voice_id())) if (mode=="edge" or not mode) else (mode+":"+(voice_id or ""))
    fp=_pf.audio_dir()/("试听_%s.mp3"%h(tag+"|"+(spd or "")))     # 试听缓存归 合成/音频/
    if fp.exists() and fp.stat().st_size>500: return fp
    t0=_t.time(); last=None
    for _try in range(9):
        if _try and _t.time()-t0>15: break            # 首试必跑；之后总时长封顶 15s，避免慢超时反复空等
        try:
            if fp.exists(): fp.unlink()               # 清掉上次残留的半截文件
            _preview_synth(mode,voice_id,spd,fp)
            if fp.exists() and fp.stat().st_size>500: return fp
            last=RuntimeError("试听合成返回空结果")
        except Exception as e:
            last=e
        _t.sleep(0.4)
    if last: raise last
    raise RuntimeError("试听合成失败")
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
# mdl/base/key：本次任务开工瞬间锁定的模型配置，整批复用（见 _match_snapshot）
job={"busy":False,"done":0,"total":0,"msg":"","phase":"","stop":False,"stopped":False,"kind":"", "mdl":"","base":"","key":""}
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
    if not src.is_file(): return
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
        elif v.get("mode") in ("moss","minimax","elevenlabs") and v.get("voice_id"):
            _pm=v.get("mode")
            for a in range(3):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    data=_clone_synth(_pm, text, v["voice_id"])
                    if len(data)>300:
                        mp3.write_bytes(data)
                        if _mp3_valid(mp3): err=None; break
                        err=RuntimeError("配音音频截断(校验未过,%d字节)"%len(data))
                    else: err=RuntimeError("配音返回空音频(%d字节)"%len(data))
                except Exception as e:
                    err=e
                    if _fatal_tts_err(e): break
                mp3.unlink(missing_ok=True); import time; time.sleep(2)
            if err or not _mp3_ok(mp3): raise RuntimeError("配音失败:"+str(err or "空文件")[:80]+"|"+text[:10])
        elif v.get("mode") in ("moss","minimax","elevenlabs"):
            # 选了克隆引擎却还没有可用音色：以前会掉进最后的 edge 分支，
            # 用户以为在用克隆的声音，实际拿到的是微软默认男声，且全程无提示。
            raise RuntimeError("未选择克隆音色：「%s」还没有已注册的音色，请先在②解说稿页完成克隆"
                               % _CLONE_LABEL.get(v.get("mode"), v.get("mode")))
        elif v.get("mode") in _TTS_MODES:
            _pm=v.get("mode")
            for a in range(3):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    data=_tts_synth(_pm, v.get("voice_id",""), text)
                    if len(data)>300:
                        mp3.write_bytes(data)
                        if _mp3_valid(mp3): err=None; break
                        err=RuntimeError("配音音频截断(校验未过,%d字节)"%len(data))
                    else: err=RuntimeError("配音返回空音频(%d字节)"%len(data))
                except Exception as e:
                    err=e
                    if _fatal_tts_err(e): break
                mp3.unlink(missing_ok=True); import time; time.sleep(2)
            if err or not _mp3_ok(mp3): raise RuntimeError("配音失败:"+str(err or "空文件")[:80]+"|"+text[:10])
        else:
            for a in range(4):
                if _stopped(): raise RuntimeError("已停止")
                try:
                    # 硬超时：防止微软语音服务半开连接把线程挂死（stop也因此能生效）
                    asyncio.run(asyncio.wait_for(edge_tts.Communicate(text,_edge_voice_id(),rate=RATE).save(str(mp3)),timeout=60))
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
# ── libass 字幕烧录（专业做法：单条 subtitles 滤镜按 cue 时间轴绘制，替代 N 层 PNG overlay）──
# homebrew 精简版 ffmpeg 不含 libass；优先用 FILM_NARRATOR_FFMPEG 指定的二进制，其次 ffmpeg-full(keg-only)，再退 PATH ffmpeg。
import shutil as _shutil
def _has_subs(exe):
    try:
        r=subprocess.run([exe,"-hide_banner","-h","filter=subtitles"],capture_output=True,text=True,timeout=10)
        return "Filter subtitles" in (r.stdout or "")
    except Exception: return False
FF=None
for _c in [os.environ.get("FILM_NARRATOR_FFMPEG"),"/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",_shutil.which("ffmpeg")]:
    if _c and os.path.isfile(_c) and _has_subs(_c): FF=_c; break
FFONT_NAME="Microsoft YaHei" if "msyh" in os.path.basename(FONT).lower() else "Hiragino Sans GB"
def mkass(r,cues,base):
    """生成段级 ASS：cues=[(a,b,text)] 为段内相对秒。画布/字幕带与 PNG 方案逐像素对齐(1920×(pic_h+CAPBAND))。"""
    ph=pic_h(r); total=ph+CAPBAND
    def ts(x):
        x=max(0.0,float(x)); return "%d:%02d:%05.2f"%(int(x//3600),int(x%3600//60),x%60)
    def esc(t):
        return str(t).replace('{','(').replace('}',')').replace('\r',' ').replace('\n','\\N')
    mv=max(8,total-(ph+CAPBAND//2)-38)   # 底锚 MarginV：单行中心≈ph+CAPBAND/2，两行时向上扩展仍居带中
    o=["[Script Info]","ScriptType: v4.00+","PlayResX: 1920","PlayResY: %d"%total,"WrapStyle: 2","ScaledBorderAndShadow: yes","",
       "[V4+ Styles]",
       "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
       "Style: S,%s,64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,3,0,2,20,20,%d,1"%(FFONT_NAME,mv),
       "","[Events]","Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    for a,b,t in cues:
        if t and str(t).strip(): o.append("Dialogue: 0,%s,%s,S,,0,0,0,,%s"%(ts(a),ts(b),esc(t)))
    f=CLIPS/(base+".ass"); f.write_text("\n".join(o),encoding="utf-8"); return str(f)
def assf(path):
    return path.replace('\\','\\\\').replace(':','\\:').replace("'","\\'")   # filter 表达式路径转义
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
    tmp=str(pth)+".%d.%d.tmp"%(os.getpid(),threading.get_ident())
    im.save(tmp); os.replace(tmp,pth); return str(pth)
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
    # 切片＝原片直接切：解说行切片恒带全量原片音轨；"原片音量"百分比在播放时(快速预览)
    # 和渲染时(完整试听/成片)才乘，改音量不需要重切
    return ["-af","aresample=44100","-c:a","aac"]
def row_sig(r):
    sp=str(r.get("speed","")).strip()
    sg="%s|%.3f|%.3f"%(r["text"],r["start"],r["end"])
    if sp: sg+="|"+sp
    if r.get("_snapf"): sg+="|S%.4f"%r["_snapf"]
    sg+="|H%.3f"%(0.05 if _is_orig(r) else head_guard())   # 头保护量入签名：改量后旧片段自动标stale待重切
    if not _is_orig(r): sg+="|A1"   # A1=切片带全量原声轨(音量不入切片)；一次性升级旧切片，之后改音量永不重切
    return sg
RENDER_VER="v19"   # v19: 字幕改 libass(ASS)一次性烧录，替代 N 层 PNG overlay——超长多字幕段从 O(帧×条数) 降到 O(帧)
# v17: 画面进顶部1920x900、字幕黑条900~1050(文字居中975)、底部留纯黑边距不贴底
def prev_sig(r):
    # prev 缓存键必须含裁剪框与渲染版本：框变或渲染逻辑升级，旧 prev 一律作废重渲
    # 音量入"完整预览"签名（不入切片签名）：改音量只让完整试听/成片重渲，不重切小片段
    return row_sig(r)+"|B%.3f"%_bgv_of(r)+"|C%d,%d,%d,%d|V%s|N%s"%(int(r.get("cx",0)),int(r.get("cy",0)),int(r.get("cw",1080)),int(r.get("ch",606)),RENDER_VER,str(r.get("note","")))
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
    if not FF: raise RuntimeError("渲染需带 libass 的 ffmpeg：macOS 用 brew install ffmpeg-full，或设 FILM_NARRATOR_FFMPEG")
    if _is_orig(r):
        _per=bool(re.match(r'^原声逐句',str(r.get("note","") or "")))
        if not _per:
            # 连续模式（默认）：一刀切整段，字幕轨按各自时间戳 PNG overlay，段内零切镜、原声节奏完整
            ln=round(r["end"]-r["start"],3)
            st=head_st(r)
            marks=sub_marks(r)
            if marks:
                _hg=round(st-float(r["start"]),3)   # 实际头保护量：字幕段内相对时点同步前移，防比口播晚
                ap=mkass(r,[(max(0.0,a-_hg),max(0.0,b-_hg),t) for (a,b,t) in marks],Path(seg).stem)
                fl="[0:v]%s,subtitles=%s[v]"%(vf_for(r),assf(ap))
                cmd=[FF,"-y","-v","error","-ss",str(st),"-t",str(ln),"-i",SRC]
                cmd+=["-filter_complex",fl,"-map","[v]","-map","0:a",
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
                fc=("[0:v]%s,subtitles=%s[v]"%(vf_for(r),assf(mkass(r,[(0.0,pd,t)],Path(p2).stem)))) if (t and str(t).strip()) else ("[0:v]%s[v]"%vf_for(r))
                cmd=[FF,"-y","-v","error","-ss",str(round(a,3)),"-t",str(pd),"-i",SRC]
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
        sub=re.sub(r'^【原声】','',r["text"])
        fc=("[0:v]%s,subtitles=%s[v]"%(vf_for(r),assf(mkass(r,[(0.0,ln,sub)],Path(seg).stem)))) if (sub and str(sub).strip()) else ("[0:v]%s[v]"%vf_for(r))
        cmd=[FF,"-y","-v","error","-ss",str(head_st(r)),"-t",str(ln),"-i",SRC]
        cmd+=["-filter_complex",fc,"-map","[v]","-map","0:a",
          "-af",orig_afp(head_st(r),ln),"-t",str(ln),
          "-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",seg]
        subprocess.run(cmd,check=True,capture_output=True); return
    ad=adur(r["text"]); ln=max(round(r["end"]-r["start"],3),round(ad+GAP,3))
    f=row_factor(r,need=ln)
    af="aresample=44100,pan=stereo|c0=c0|c1=c0,apad=whole_dur=%.3f"%ln
    fc="[0:v]%s%s,subtitles=%s[v]"%(("setpts=PTS/%.4f"%f+",") if f!=1.0 else "",vf_for(r),assf(mkass(r,[(0.0,ln,r["text"])],Path(seg).stem)))
    vsrc=round(ln*f,3) if f!=1.0 else ln
    bg=_bgv_of(r)
    cmd=[FF,"-y","-v","error","-ss",str(head_st(r)),"-t",str(vsrc),"-i",SRC,"-i",str(wav_of(r["text"]))]
    if bg>0.001:
        # 解说背景：原片声按行音量垫在人声下；amix normalize=0 旁白电平不变，尾缘回全音量由原声行自带
        fl=fc+";[1:a]"+af+"[n];[0:a]aformat=sample_rates=44100:channel_layouts=stereo,volume=%.3f[bg];[n][bg]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=level_in=1:level_out=1:limit=0.891[a]"%bg
        cmd+=["-filter_complex",fl,"-map","[v]","-map","[a]","-t",str(ln)]
    else:
        cmd+=["-filter_complex",fc,"-map","[v]","-map","1:a","-af",af,"-t",str(ln)]
    subprocess.run(cmd+["-c:v","libx264","-preset","veryfast","-crf","22","-c:a","aac","-ar","44100","-ac","2","-pix_fmt","yuv420p","-r","30",seg],check=True,capture_output=True)
def fin_fresh(base,r):
    # 增量复用双检：签名一致(输入要素未变) 且 产物有有效体积(防陈旧/截断的假 ok)
    if sig_state(base,prev_sig(r))!="ok": return False
    try: return (CLIPS/(base+".mp4")).stat().st_size>2048
    except OSError: return False
def render(out,limit=None):
    # 借鉴 omni-chatcut movie-commentary 渲染分片模型：段间并行(独立 fin 文件无依赖) + 签名增量(未变段直接复用)
    # max_workers 对齐"补切"(resync_slices)，每段 scale/loudnorm/overlay 仍是 CPU 瓶颈，4 路留余量给 ffmpeg 内部线程
    rows=L[:limit] if limit else L
    miss=[r["idx"] for r in rows if not _is_orig(r) and not _wav_fresh(r["text"])]
    if miss: raise RuntimeError("缺音频:%s…先批量生成"%miss[:5])
    import concurrent.futures as _cf
    lk=threading.Lock(); done=[0]; fatal=[None]
    job["total"]=len(rows); job["done"]=0; job["phase"]="渲染"
    def _one(r):
        if job.get("stop"): return None
        base="fin%03d"%r["idx"]; seg=str(CLIPS/("%s.mp4"%base))
        # fin 与 prev 输入要素完全一致(文案/起止/变速/音量/裁剪框/note/渲染版本) → 复用 prev_sig 作键；改一句只让该行 stale
        try:
            if not fin_fresh(base,r):
                render_row(r,seg); write_sig(base,prev_sig(r))
        except Exception as e:
            with lk:
                if not fatal[0]: fatal[0]=str(e)[:160]; job["stop"]=True
            return None
        with lk: done[0]+=1; job["done"]=done[0]
        return seg
    with _cf.ThreadPoolExecutor(max_workers=4) as ex:
        segs=[x for x in ex.map(_one,rows) if x]   # map 保序：segs 严格随行序，concat 不错位
    if fatal[0]: raise RuntimeError("渲染失败:%s"%fatal[0])
    if job.get("stop") or not segs: return None
    lst=CLIPS/"concat.txt"; lst.write_text("".join("file '%s'\n"%x for x in segs),encoding="utf-8")
    subprocess.run(["ffmpeg","-y","-v","error","-f","concat","-safe","0","-i",str(lst),
        "-c:v","libx264","-preset","veryfast","-crf","22",
        "-c:a","aac","-b:a","192k","-ar","44100","-ac","2",
        "-pix_fmt","yuv420p","-r","30",str(out)],check=True,capture_output=True)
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
def _match_opt(key,default):
    # 批参数三级链：项目 matching_model.json → config [match] → 内置默认；全程热读免重启
    # profile 用短名(batch_cap/tok_per_row)，config 示例用长名(max_tokens_per_row)，两边都认
    try:
        v=json.loads(MATCH_MODEL_FP.read_text(encoding="utf-8")).get(key)
        if v: return int(v)
    except Exception: pass
    try:
        blk=_cfg.block("match") or {}
        alias={"tok_per_row":"max_tokens_per_row"}.get(key)
        for k in (key,alias):
            if k and blk.get(k): return int(blk[k])
    except Exception: pass
    return default
def _match_extra():
    # matching_model.json 里除 model 外的键，原样并入请求body（如 enable_thinking:false）；文件热读
    try:
        d=json.loads(MATCH_MODEL_FP.read_text(encoding="utf-8"))
        return {k:v for k,v in d.items() if k not in ("model","label","batch_cap","tok_per_row","max_tokens_per_row")}
    except Exception: return {}
def _match_target():
    """画面匹配实际调用的 (model, base, key)。

    模型名：项目覆盖 matching_model.json → match 档案的生效项；端点与密钥随模型
    所属厂商解析，不写死百炼——否则界面选了别家模型仍打到 dashscope。
    首次使用由登记层播种默认模型，使"初始默认选中"可见且可改；这里不做运行时替换。
    """
    want = ""
    try:
        want = str(json.loads(MATCH_MODEL_FP.read_text(encoding="utf-8")).get("model") or "").strip()
    except Exception:
        want = ""
    try:
        from film_narrator.studio import model_registry as _reg
        return _reg.target("match", want)
    except Exception:
        return want, "", ""

def _match_model():
    return _match_target()[0]

def _match_snapshot():
    """整批匹配开工瞬间锁定 (model, base, key)，此后所有调用都用它。

    中途改设置只影响下一次点【开始】。一次匹配要发几十个请求、跑几分钟，
    不设快照就会前半批用一个模型、后半批用另一个，结果混在一起；
    期间把模型删掉更会让跑到一半的任务断在中途。
    """
    mdl, base, key = _match_target()
    if not mdl:
        raise RuntimeError("未选择画面匹配模型：请在剪辑台上方选择，或在「设置 · 大模型设置」为对应厂商填写 API Key")
    if not base:
        raise RuntimeError("画面匹配模型 %s 没有可用端点：请在「设置 · 大模型设置」登记其厂商" % mdl)
    if not key:
        raise RuntimeError("画面匹配模型 %s 没有可用密钥：请在「设置 · 大模型设置」为对应厂商填写 API Key" % mdl)
    job.update(mdl=mdl, base=base, key=key)
    return mdl, base, key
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
    # 读开工瞬间锁定的配置：端点/密钥随模型走，整批不中途换模型（见 _match_snapshot）
    mdl, base, key = job.get("mdl") or "", job.get("base") or "", job.get("key") or ""
    if not (mdl and base and key):
        mdl, base, key = _match_snapshot()
    ep = base + "/chat/completions"
    b={"model":mdl,"messages":messages,"max_tokens":maxtok,"temperature":0.2,"stream":True,"stream_options":{"include_usage":True}}
    b.update(_match_extra())
    req=urllib.request.Request(ep,data=json.dumps(b).encode(),headers={"Authorization":"Bearer "+key,"Content-Type":"application/json"})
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
    # 唯一真源：视频合成/prompts/match_table.md。{{SCRIPT}}→标注剧本；{{DRAFT}}→留空，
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
    # got: {idx: result} from LLM → store as {cid: result}；丢弃无效帧号
    cid_map={r["idx"]:r.get("cid",r["idx"]) for r in L}
    text_map={r["idx"]:r["text"] for r in L}
    for idx_val, result in got.items():
        cid=cid_map.get(idx_val, idx_val)
        if result and result!="g=TODO":
            if result not in GSET:
                m=re.search(r'\d+',result)
                if not (m and FRAME2G.get(int(m.group()))):
                    continue   # LLM 幻觉出无效帧号，不入库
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
def one_call(msg2,maxtok=16000,prog=None,raw_name=""):
    msgs=[{"role":"user","content":rules_anchor()},{"role":"user","content":msg2}]
    out=call_msgs(msgs,maxtok=maxtok,prog=prog)
    if raw_name:
        try:   # 留档模型原始输出（旧场级脚本有raw_dump，批量路径没有——崩盘时无法复盘格式）
            rd=SESS_FP.parent/"match_raw"; rd.mkdir(exist_ok=True)
            (rd/(raw_name+".txt")).write_text("# model=%s maxtok=%d\n"%(job.get("mdl") or _match_model(),maxtok)+out,encoding="utf-8")
        except Exception as _e: print("[one_call] raw留档失败:",_e,flush=True)
    return parse_table(out)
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
    _lo,_hi=grp[0]["idx"],grp[-1]["idx"]
    msg2+="【本批待匹配,逐行输出:行号仅限%d~%d共%d行,不得输出此范围外的行号】\n"%(_lo,_hi,len(grp))+"\n".join("%d\t%s"%(r["idx"],r["text"]) for r in grp)
    got={k:v for k,v in one_call(msg2,maxtok=max(4000,_match_opt("tok_per_row",120)*len(grp)),prog=(base,len(grp)),raw_name="b%03d_r0"%base).items() if k in want}
    miss=[r for r in grp if r["idx"] not in got]
    for rd in range(2):
        if job.get("stop"): break
        if not miss: break
        g2={k:v for k,v in one_call("匹配标记为←的行(其余行仅为定位上下文，不要输出)：\n"+neighbor_msg(miss),
                                    maxtok=max(4000,_match_opt("tok_per_row",120)*len(miss)),prog=(base,len(grp)),raw_name="b%03d_r%d"%(base,rd+1)).items() if k in want}
        if not g2:
            print("[batch_match] 补配轮0命中，止损跳出(余%d行留待复点)"%len(miss),flush=True)
            break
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
    if not SRC or not Path(SRC).is_file(): return 0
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
def _plan_batches(n,cap):
    # 批数=⌈N/cap⌉(至少1)，每批=⌈N/批数⌉ 均匀切，整除不加刀。纯计算，供 run_rematch 与单测共用。
    k=max(1,-(-n//cap)); return k,(-(-n//k) if n else 0)
def _autobak(sess,fp):
    # 清缓存前把现有结果落一份带签名快照；无结果/无签名/已存在则跳过。返回快照路径或 None。
    if not (sess.get("res") and sess.get("ssig")): return None
    bk=fp.with_name("match_session.autobak_%s.json"%sess["ssig"])
    if bk.exists(): return None
    _d={k:sess.get(k) for k in ("res","texts","usage","ssig","epoch","plan")}
    bk.write_text(json.dumps(_d,ensure_ascii=False),encoding="utf-8")
    return bk
def run_rematch(todo,progress,force_new=False):
    _maybe_reload_script()   # 先同步 ① 的最新剧本(含编辑覆盖层)
    if not SCRIPT_TXT: raise RuntimeError("剧本未加载")
    _match_snapshot()        # 配置在开工瞬间锁定，整批用同一个模型
    if SESS.get("ssig")!=script_sig() or not SESS.get("res"):
        try:
            _bk=_autobak(SESS,SESS_FP)
            if _bk: print("[rematch] 清缓存前自动快照 → %s"%_bk.name,flush=True)
        except Exception as _e: print("[rematch] 自动快照失败:",_e,flush=True)
        SESS.update(res={},texts={},ssig=script_sig(),usage={"calls":0,"prompt":0,"cached":0,"compl":0})
    if force_new:   # 只重配勾选行，不毁其他缓存
        for r in todo:
            k=r.get("cid",r["idx"]); SESS["res"].pop(k,None); SESS["res"].pop(str(k),None); SESS["texts"].pop(str(k),None)
    order={r["idx"]:i for i,r in enumerate(L)}
    def _in_res(cid): return cid in SESS["res"] or str(cid) in SESS["res"]
    def _res_valid(cid):
        g=SESS["res"].get(cid) or SESS["res"].get(str(cid))
        if not g: return False
        if g in GSET: return True
        m=re.search(r'\d+',g)
        return bool(m and FRAME2G.get(int(m.group())))
    pend=[r for r in todo if not _is_orig(r) and (not _in_res(r.get("cid",r["idx"])) or not _res_valid(r.get("cid",r["idx"])) or SESS["texts"].get(str(r.get("cid",r["idx"])))!=r["text"])]
    pend.sort(key=lambda r:order[r["idx"]])
    SNAP[0]=0
    if pend:
        job["total"]=len(pend); job["done"]=0
        ndone=0
        BATCH_CAP=_match_opt("batch_cap",120)          # 批行数上限，matching_model.json 可按项目覆盖；依据：输出≤60tok/行的模型 120行/批稳过，240行/批会顶 max_tokens 截断崩盘
        _k,_size=_plan_batches(len(pend),BATCH_CAP)   # 批数=⌈N/cap⌉，均匀切不强制打满（整除不加刀）
        print("[rematch] %d行 → %d批×%d行"%(len(pend),_k,_size),flush=True)
        for bi in range(0,len(pend),_size):
            if job.get("stop"): break
            grp=pend[bi:bi+_size]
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
            ndone+=len(grp); job["done"]=min(ndone,job["total"])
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
    # 新任务从"无快照"起步：run_rematch 与音频生成在各自开工瞬间锁定配置，
    # 免得上一轮的模型或音色被这一轮悄悄复用
    job.update(busy=True,done=0,total=0,msg="",phase="",stop=False,stopped=False,kind=kind,
               mdl="",base="",key="")
    VOICE_SNAP.clear()   # 配置快照随任务重新锁定，不沿用上一轮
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
    global SHOTMAP,L
    try:
        _paths(); L=[]; load_cues(); load_script(); load_subs(); load(); coalesce_runs("switch")
        SHOTMAP={}
        try: sess_load()
        except Exception: pass
        return True
    except Exception as e:
        print("[reload_project] 切换失败(保持原项目):", str(e)[:160]); return False

def invalidate(body):
    api_enter("/api/invalidate",body)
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
    return ids


def reload_rows(regen=False):
    load()
    coalesce_runs("reload")
    n=resync_slices()
    if regen:
        regen_subs()
    return n


def set_voice(body):
    _vs(VOICE_SEL,{"mode":body.get("mode","edge"),"voice_id":body.get("voice_id",""),"label":body.get("label","")})


class EditorRoutes:
    def _editor_file(self,p,ctype):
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
    def editor_head(self):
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
    def editor_get(self):
        try: self._get()
        except Exception as e:
            try: self._j({'err':str(e)[:120]},500)
            except Exception: pass
    def _get(self):
        u=self.path.split("?")[0]
        if u=="/":
            page=(_select_layer() and HTML.replace("</body>",_select_layer()+"</body>",1) or HTML)
            page=page.replace("__PID__",_pf.active_id() or "").replace("__MOVIE_NAME__",os.path.basename(SRC)).replace("__SRCW__",str(_src_wh()[0])).replace("__SRCH__",str(_src_wh()[1])).replace("__JSVER__",html_hash()).encode(); self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(page))); self.send_header("Cache-Control","no-store"); self.end_headers(); self.wfile.write(page)
        elif u=="/api/rows":
            qm=re.search(r'idx=(\d+)',self.path); only=int(qm.group(1)) if qm else None
            out=[]
            for r in L:
                if only and r["idx"]!=only: continue
                _fr=_wav_fresh(r["text"]) or _is_orig(r)
                d=adur_c(r["text"]) if _fr else None; has=bool(d) and _fr
                o=dict(r); o["adur"]=round(d,3) if d else None
                o["audio"]=("/editor/media/audio/"+wav_of(r["text"]).name) if has else None
                o["clip"]=None; o["poster"]=None
                if str(r.get("note","")).startswith("原声") or _is_orig(r):
                    o["audio"]=None; o["adur"]=None
                    if r["idx"] not in SUBS and _is_orig(r) and _timed(r):
                        regen_subs({r["idx"]}, refetch={r["idx"]})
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
                o["matched"]= (not _is_orig(r)) and (str(cid) in SESS.get("res",{}) or cid in SESS.get("res",{})) and float(r.get("start") or 0)>0.05
                o["slice"]=sig_state("row%03d"%cid,sg)
                o["prev"]=sig_state("prev%03d"%cid,prev_sig(r))
                pvf=CLIPS/("prev%03d.mp4"%cid)
                o["prevurl"]=("/editor/media/clips/%s?t=%d"%(pvf.name,int(pvf.stat().st_mtime))) if (pvf.exists() and o["prev"]=="ok") else None
                cp=CLIPS/("row%03d.mp4"%cid)
                if cp.exists():
                    o["clip"]="/editor/media/clips/%s?t=%d"%(cp.name,int(cp.stat().st_mtime))
                    jp=CLIPS/("row%03d.jpg"%cid)
                    if not jp.exists() and not job["busy"]:
                        try: make_poster(cid)
                        except Exception: pass
                    if jp.exists(): o["poster"]="/editor/media/clips/%s?t=%d"%(jp.name,int(jp.stat().st_mtime))
                out.append(o)
            self._j(out)
        elif u=="/api/status": self._j(job)
        elif u=="/api/version": self._j({"v":html_hash()})
        elif u=="/api/match_model": self._j({"model":_match_model(),"configured":bool(_match_model())})
        elif u=="/api/voices":
            _,_,_,vs=_moss_cfg(); v=_voice_effective()
            bk,bs,bvoices=_baidu_cfg()
            # 三级结构：引擎(厂商) → 官方分类(音库/场景) → 音色。edge=官方中文全量(动态+缓存,失败回退内置)，baidu=官方84音色全量
            groups=[{"engine":"edge","label":"Microsoft Edge TTS",
                     "cats":[{"cat":c,"voices":[{"voice_id":v,"label":l} for v,l in cs]} for c,cs in _edge_voice_groups()]}]
            # 克隆音色按其真实厂商分组（moss/minimax/elevenlabs），只有该厂商配了 Key 才显示
            _vprov=(_vj(TTS_CFG,{}).get("voice_provider") or {})
            from film_narrator.capabilities import voice as _V
            _byprov={}
            for nm,vid in vs.items():
                _pv=_vprov.get(nm,"moss")
                _byprov.setdefault(_pv,[]).append({"label":nm,"voice_id":vid})
            for _pv in ("moss","minimax"):
                if _byprov.get(_pv) and _clone_key_r(_pv):
                    groups.append({"engine":_pv,"label":_V.PROVIDERS[_pv]["name"],"voices":_byprov[_pv]})
            if bk and bs:
                _blibs={}   # 三级：音库 → 场景 → 音色（官方分类，标签不再带括号）
                for lib,sc,per,lab in BAIDU_GROUPS:
                    _blibs.setdefault(lib,{}).setdefault(sc,[]).append({"voice_id":str(per),"label":lab})
                _bcats=[{"cat":k,"subs":[{"cat":s2,"voices":v2} for s2,v2 in scs.items()]} for k,scs in _blibs.items() if scs]
                if bvoices:
                    _bcats.append({"cat":"自定义","voices":[{"voice_id":str(vid),"label":nm} for nm,vid in bvoices.items()]})
                groups.append({"engine":"baidu","label":"百度智能云","cats":_bcats})
            groups.extend(_tts_groups())
            for g in groups: g["voices"]=[x for c in g.get("cats",[]) for x in ([v for s in c.get("subs",[]) for v in s["voices"]]+c.get("voices",[]))]+g.get("voices",[])
            groups=[g for g in groups if g.get("voices")]
            self._j({"groups":groups,"current":v,"rate":RATE,"bg_def":BG_DEF,"favs":_vj(FAV_FP,[])})
        elif u=="/api/preview_fixed":
            _q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            _m=(_q.get("mode") or ["edge"])[0]; _v=(_q.get("voice_id") or [""])[0]; _s=(_q.get("spd") or [RATE])[0]
            try: self._editor_file(str(_preview_fixed_fp(_m,_v,_s)),"audio/mpeg")
            except Exception as e: self._j({"err":str(e)[:120]},500)
        elif u=="/api/finals":
            fs=[]
            for f in sorted((GEN/"输出").glob("*.mp4"),key=lambda x:-x.stat().st_mtime):
                fs.append({"name":f.name,"mtime":int(f.stat().st_mtime)})
            self._j(fs)
        elif u.startswith("/media/movie"):
            self._editor_file(SRC,"video/mp4")
        elif u.startswith("/media/audio/"): self._editor_file(str(AUD/u.split("/")[-1]),"audio/wav")
        elif u.startswith("/media/clips/"):
            fn=u.split("/")[-1]; self._editor_file(str(CLIPS/fn),"video/mp4" if fn.endswith(".mp4") else ("audio/mp4" if fn.endswith(".m4a") else "image/jpeg"))
        else: self._j({"err":"404"},404)
    def editor_post(self):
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
            n=reload_rows(body.get("regen"))
            self._j({"ok":True,"rows":len(L),"reslice":n})
        elif u=="/api/set_voice":
            set_voice(body)
            self._j({"ok":True})
        elif u=="/api/toggle_fav":
            eng=str(body.get("engine") or ""); vid=str(body.get("voice_id") or "")
            if not eng or not vid: self._j({"ok":False,"err":"缺少 engine/voice_id"},400); return
            favs=[f for f in _vj(FAV_FP,[]) if isinstance(f,dict)]
            hit=next((i for i,f in enumerate(favs) if f.get("engine")==eng and str(f.get("voice_id"))==vid),None)
            if hit is not None: favs.pop(hit)
            else: favs.append({"engine":eng,"voice_id":vid,"label":str(body.get("label") or vid)})
            _vs(FAV_FP,favs)
            self._j({"ok":True,"favs":favs})
        elif u=="/api/set_match_model":
            # 写入本项目 matching_model.json 的 model（合并保留其它批参数），画面匹配即时生效；
            # 同时经登记层把全局默认对齐到同一个模型，避免设置页与实际各说各话。
            # 全局对齐失败不影响本项目生效，故只记不抛。
            m=(body.get("model") or "").strip()
            if not m: self._j({"ok":False,"err":"模型名不能为空"}); return
            d=_vj(MATCH_MODEL_FP,{}); d["model"]=m; _vs(MATCH_MODEL_FP,d)
            try:
                from film_narrator.studio import model_registry as _reg
                _reg.select("match", m)
            except Exception as exc:
                print("[match-同步] 全局默认未对齐:", str(exc)[:120])
            self._j({"ok":True,"model":m})
        elif u=="/api/add_voice":
            # 注册一个 MOSS 克隆音色：name + voice_id 写入 tts_config.json 的 voices（克隆在 MOSS 侧完成后取回 voice_id）
            nm=(body.get("name") or "").strip(); vid=(body.get("voice_id") or "").strip()
            if not nm or not vid: self._j({"ok":False,"err":"名称和 voice_id 都不能为空"}); return
            c=_vj(TTS_CFG,{}); vs=c.get("voices") or {}
            if nm in vs and vs[nm]!=vid: self._j({"ok":False,"err":"该名称已存在，请换一个"}); return
            vs[nm]=vid; c["voices"]=vs; _vs(TTS_CFG,c)
            self._j({"ok":True})
        elif u=="/api/del_voice":
            nm=(body.get("name") or "").strip()
            c=_vj(TTS_CFG,{}); vs=c.get("voices") or {}
            if nm in vs:
                del vs[nm]; c["voices"]=vs; _vs(TTS_CFG,c)
            self._j({"ok":True})
        elif u=="/api/set_bgdef":
            global BG_DEF
            try: n=float(body.get("v",0))
            except Exception: n=0.0
            n=max(0.0,min(100.0,n))/100.0   # 入参恒为原片音量百分比 0~100：100=原片原样，10=原片的10%，1=原片的1%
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
                                _bvf=max(0.0,min(100.0,float(_bv)))/100.0   # 入参恒为原片音量百分比 0~100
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
                    self._j({"ok":True,"url":"/editor/media/clips/%s?t=%d"%(seg.name,int(seg.stat().st_mtime)),"cached":_hit})
                except Exception as e:
                    self._j({"ok":False,"msg":str(e)[-160:]})
        elif u=="/api/tts":
            idx=body.get("idx")
            ids=None if idx=="all" else (set(int(x) for x in idx) if isinstance(idx,list) else {int(idx)})
            todo=[r for r in L if (ids is None or r["idx"] in ids) and not _is_orig(r)]
            # 整批开始前先校验音色：逐行失败会刷出一屏同样的错误，且已经浪费掉重试
            _vv=_voice_effective()
            if _vv.get("mode") in ("moss","minimax","elevenlabs") and not _vv.get("voice_id"):
                self._j({"ok":False,"err":"未选择克隆音色：「%s」还没有已注册的音色，请先在②解说稿页完成克隆"
                                % _CLONE_LABEL.get(_vv.get("mode"), _vv.get("mode"))}); return
            def fn():
                import concurrent.futures as cf
                VOICE_SNAP.update(_vv)   # 开工锁定：整批同一音色，缓存文件名里的音色 hash 才前后一致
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
            ids=invalidate(body)
            self._j({"ok":True,"n":len(ids)})
        else: self._j({"err":"404"},404)

HTML=(BASE/"editor.html").read_text(encoding="utf-8")

def _select_layer():
    """与创作台共用同一份主题化下拉浮层（文件读取，不跨包 import）。"""
    try:
        f=(BASE.parent.parent/"studio"/"下拉.html").read_text(encoding="utf-8")
        j=f.rfind("</body>")
        return f if j<0 else f[:j]+f[j+len("</body>"):]
    except Exception:
        return ""

def initialize():
    try:
        load_script()
        load()
        coalesce_runs("startup")
        normalize_after_replace("startup")
        regen_subs()
        sess_load()
    except Exception as e:
        print("[startup] 初始项目加载失败(服务照常起，等待切换项目):", str(e)[:160])
