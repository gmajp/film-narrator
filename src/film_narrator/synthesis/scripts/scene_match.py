#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按场匹配编排：prompts/match_table + 全场剧本原文 + 单场句子 → deepseek-v4-pro 并发 → 校验 → 剪辑表_v11。
   用法: python3 scene_match.py [--model deepseek-v4-pro] [--scenes 20] [--workers 8]"""
import json,re,time,sys,urllib.request,pathlib,concurrent.futures as cf
BASE=pathlib.Path(__file__).resolve().parent.parent
import os
EP=os.environ.get("MATCH_API_BASE","https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")+"/chat/completions"
_root=next(_a for _a in [pathlib.Path(__file__).resolve(),*pathlib.Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())
import sys as _s; _s.path.insert(0,str(_root))
try:
    import keysrc as _ks
except Exception:
    _ks=None
KEY=os.environ.get("MATCH_API_KEY","") if os.getenv("MATCH_API_BASE") else (_ks.key("DASHSCOPE_API_KEY","QWEN_API_KEY") if _ks else "")
if not KEY: sys.exit("缺 key: 请设环境变量 DASHSCOPE_API_KEY 或在 ~/.film-narrator/config.toml 的 [providers.dashscope] 填 api_key")
def arg(n,d):
    return sys.argv[sys.argv.index(n)+1] if n in sys.argv else d
MODEL=arg("--model",os.getenv("MATCH_MODEL","deepseek-v4-pro")); ONLY=arg("--scenes",""); WORKERS=int(arg("--workers","8"))
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parent))
from profile import load as _pl
import profile as _pf
SC=pathlib.Path(_pl()["script_marked"])
script_text=SC.read_text(encoding="utf-8")
gset=set(re.findall(r'g=[\d]+(?:-[\d]+)?(?:,[\d]+(?:-[\d]+)?)?',script_text))
# ▲行文本索引(校验重叠用)
vis=[]; scid=0
for ln in script_text.splitlines():
    h=re.match(r'(\d+)\.场景：',ln.strip())
    if h: scid=int(h.group(1)); continue
    m=re.search(r'<!--(g=[\d,\-]+)[^>]*-->\s*▲(.*)',ln)
    if m: vis.append({"sc":scid,"g":m.group(1),"txt":m.group(2).strip()})
def gtxt(g):
    for v in vis:
        if v["g"]==g: return v["txt"]
    for v in vis:
        if g.split(",")[0]==v["g"]: return v["txt"]
    return ""
N=[]
import os as _os
LINES=_os.environ.get("LINES","v3_lines.tsv")
for _l in (_pf.mid_dir()/LINES).read_text(encoding="utf-8").splitlines():
    _p=_l.split("\t")
    if len(_p)>=4 and _p[2]=="N": N.append([_p[0],_p[1],"\t".join(_p[3:])])
by_scene={}
for x in N: by_scene.setdefault(int(x[1]),[]).append(x)
TPL=(BASE/"prompts/match_table.md").read_text(encoding="utf-8")
def big(s): return set(s[k:k+2] for k in range(len(s)-1))
def overlap(sent,txt):
    a=big(re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]','',sent))
    return len(a&big(txt))/len(a) if a else 1.0
def call(prompt,maxtok=3000):
    b={"model":MODEL,"messages":[{"role":"user","content":prompt}],"max_tokens":maxtok,"temperature":0.2,"stream":True}
    req=urllib.request.Request(EP,data=json.dumps(b).encode(),headers={"Authorization":"Bearer "+KEY,"Content-Type":"application/json"})
    out=""
    for a in range(4):
        try:
            out=""
            with urllib.request.urlopen(req,timeout=300) as r:
                for raw in r:
                    s=raw.decode("utf-8","ignore").strip()
                    if not s.startswith("data:"): continue
                    d=s[5:].strip()
                    if d=="[DONE]": break
                    try: j=json.loads(d)
                    except: continue
                    chs=j.get("choices") or []
                    if chs: out+=(chs[0].get("delta") or {}).get("content") or ""
            if any(re.search(r'g=[\d]',l) or "▲" in l for l in out.splitlines()): return out
        except Exception as e:
            print("retry",a,repr(e)[:60],flush=True); time.sleep(4)
    return out
def parse_out(txt):
    res={}
    for ln in txt.splitlines():
        parts=re.split(r'[|\t]',ln.strip(),2)
        if len(parts)<3 or not parts[0].isdigit(): continue
        i=int(parts[0])
        gm=re.search(r'g=[\d]+(?:-[\d]+)?(?:,[\d]+(?:-[\d]+)?)?',parts[2])
        if not gm:
            d=re.sub(r'^\W+','',parts[2])[:18]
            for v in vis:
                if d and d in v["txt"]: gm=re.match(r'g=[\d,\-]+',v["g"]); break
        if not gm or i in res: continue
        g=gm.group(0)
        if g not in gset:
            lo=int(re.match(r'g=(\d+)',g).group(1))
            for v in vis:
                m2=re.match(r'g=(\d+)-(\d+)',v["g"])
                if m2 and int(m2.group(1))<=lo<=int(m2.group(2)): g=v["g"]; break
        res[i]=(parts[1].strip(),g,"低置信" in ln or "[低置信]" in ln)
    return res
def match_scene(sc,items):
    draft="\n".join("%s\t%s"%(x[0],x[2]) for x in items)
    prompt=TPL.replace("{{SCRIPT}}",script_text).replace("{{DRAFT}}",draft)
    txt=call(prompt)
    res=parse_out(txt)
    rematch(sc,items,res)
    return sc,res,txt
def rematch(sc,items,res):
    for rd in range(2):
        miss=[x for x in items if int(x[0]) not in res or res[int(x[0])][1] not in gset]
        if not miss: break
        draft="\n".join("%s\t%s"%(x[0],x[2]) for x in miss)
        prompt=TPL.replace("{{SCRIPT}}",script_text).replace("{{DRAFT}}",draft)
        txt=call(prompt)
        (raw_dump/("场%02d_r%d.txt"%(sc,rd+1))).write_text(txt,encoding="utf-8")
        sub=parse_out(txt)
        for k,v in sub.items(): res[k]=v
scenes=sorted(by_scene)
if ONLY: scenes=[int(s) for s in ONLY.replace(" ","").split(",") if int(s) in by_scene]
t0=time.time(); allres={}; raw_dump=_pf.report_dir()/"场匹配原始"; raw_dump.mkdir(exist_ok=True)
with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
    futs={ex.submit(match_scene,s,by_scene[s]):s for s in scenes}
    for fu in cf.as_completed(futs):
        sc,res,txt=fu.result()
        (raw_dump/("场%02d.txt"%sc)).write_text(txt,encoding="utf-8")
        allres[sc]=res
        want={int(x[0]):x[2] for x in by_scene[sc]}
        ok=sum(1 for i,(s2,g,lc) in res.items() if g in gset and want.get(i)==s2)
        print("场%-3d %2d句 得%2d 有效%2d"%(sc,len(by_scene[sc]),len(res),ok),flush=True)
# 汇总+校验
out=[];bad=[]
for sc in sorted(by_scene):
    last=0
    for x in by_scene[sc]:
        i=int(x[0]); got=allres.get(sc,{}).get(i)
        if not got: bad.append((i,"缺行")); out.append("%d\t%s\tg=TODO"%(i,x[2])); continue
        s2,g,lc=got
        if s2!=x[2]: bad.append((i,"句子未逐字(取g)"))
        if g not in gset:
            bad.append((i,"帧段不存在")); g="TODO"
        ov=overlap(x[2],gtxt(g)) if g!="g=TODO" else 0
        if g!="g=TODO" and ov<0.05: bad.append((i,"低重叠%.2f"%ov))
        lo=int(re.match(r'g=(\d+)',g).group(1)) if re.match(r'g=(\d+)',g) else last
        out.append("%d\t%s\tg=%s%s"%(i,x[2],g,"\t低置信" if lc else ""))
        last=lo
print("=== 汇总 %.0fs === 行数%d 问题%d"%(time.time()-t0,len(out),len(bad)))
for i,w in bad[:20]: print("  句%s %s"%(i,w))
TABOUT=_os.environ.get("TABOUT","剪辑表_v11.tsv")
(_pf.report_dir()/"场匹配未命中.txt").write_text("\n".join("%d\t%s"%b for b in bad),encoding="utf-8")
if not ONLY:
    (_pf.mid_dir()/TABOUT).write_text("\n".join(out)+"\n",encoding="utf-8")
    print("已写",TABOUT)
else:
    (_pf.mid_dir()/"剪辑表_v11_试.tsv").write_text("\n".join(out)+"\n",encoding="utf-8")
