# -*- coding: utf-8 -*-
"""影片档案加载器 + 项目工作目录解析器。
   换电影=换 config/影片.json；启用项目系统时=换 projects/<id>/profile.json。
   所有管线脚本（分场/匹配/剪辑/工作台）从这里取「当前项目」的路径与参数，
   产物隔离到 projects/<id>/合成/；无项目系统时回退旧的全局 视频合成 目录。"""
import json,pathlib,os,contextvars,re,unicodedata
def _repo_root():
    for _a in [pathlib.Path(__file__).resolve(), *pathlib.Path(__file__).resolve().parents]:
        if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): return _a
    raise SystemExit("找不到 film-narrator 仓库根")
ROOT=_repo_root(); BASE=ROOT/"视频合成"

# A方案：项目上下文单一事实来源。优先级 = 线程/请求上下文 > 子进程环境变量 > 全局 current 文件。
# 这样多标签页并发、后台线程、pipe_run 子进程都各自绑定自己的项目，不再互相改写 current。
_PID_CV=contextvars.ContextVar("pid", default=None)
def set_pid(pid): _PID_CV.set(pid or None)
def get_pid(): return _PID_CV.get()

def active_id():
    pid=_PID_CV.get() or (os.environ.get("VZB_PROJECT") or "").strip()
    if pid: return pid
    try: return (ROOT/"projects/current").read_text(encoding="utf-8").strip()
    except Exception: return ""
def is_proj():
    cid=active_id()
    return bool(cid) and (ROOT/"projects"/cid).is_dir()
def active_profile_path():
    """当前项目的 profile.json；无项目系统时回退旧 config/影片.json。"""
    cid=active_id()
    if cid:
        f=ROOT/"projects"/cid/"profile.json"
        if f.is_file(): return f
    legacy=BASE/"config/影片.json"
    if legacy.is_file():
        return legacy
    # Keep runtime edits and placeholder paths out of the packaged template.
    target=ROOT/"projects/default.json"
    if not target.exists():
        import tempfile
        template=ROOT/"src/film_narrator/synthesis/config/影片.json"
        data=json.loads(template.read_text(encoding="utf-8"))
        for key in ("name","src_video","script_marked","script_json","draft","out_dir"):
            data[key]=""
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as tmp:
            tmp.write(json.dumps(data,ensure_ascii=False).encode())
        os.replace(tmp.name,target)
    return target
def load():
    return json.loads(active_profile_path().read_text(encoding="utf-8"))

# ── 项目工作目录（单一事实来源）──
def work_root():
    """当前项目的合成工作目录；无项目系统时回退旧 视频合成 目录。"""
    if is_proj(): return ROOT/"projects"/active_id()/"合成"
    return BASE
def _pick(new,old):
    """新目录优先；未迁移的项目里旧目录还在就继续用旧的；都没有→用新位置（ensure_dirs 会建）。"""
    new=pathlib.Path(new); old=pathlib.Path(old)
    if new.is_dir(): return new
    if old.is_dir(): return old
    return new
def eng_dir():
    """工程数据目录 合成/工程：rows/subs/anchors/lines/R/剪辑表/match_session/kf_true_pts/.snap_shotmap/.thumb。"""
    if not is_proj(): return BASE/"中间产物"
    new=work_root()/"工程"; old=work_root()
    if new.is_dir(): return new
    if any((old/n).is_file() for n in ("rows.tsv","subs_v23.json","match_session.json")): return old   # 未迁移的老项目
    return new
def audio_dir(): return _pick(work_root()/"音频", mid_dir()/"audio") if is_proj() else (BASE/"中间产物/audio")
def clips_dir(): return _pick(work_root()/"画面", work_root()/"clips") if is_proj() else (BASE/"剪辑工作台/clips")
def png_dir():   return _pick(work_root()/"字幕图", mid_dir()/"png") if is_proj() else (BASE/"中间产物/png")
def hist_dir():  return _pick(work_root()/"历史", work_root()) if is_proj() else (BASE/"剪辑工作台")
def report_dir():return _pick(work_root()/"报告", eng_dir()) if is_proj() else (BASE/"中间产物")
def mid_dir():   return eng_dir()          # 兼容旧调用名（②③ 管线里到处在用）
def rows_fp():   return eng_dir()/"rows.tsv" if is_proj() else (BASE/"剪辑工作台/rows.tsv")
def undo_dir():  return _pick(hist_dir()/"撤销", work_root()/"undo") if is_proj() else (BASE/"剪辑工作台/undo")
def redo_dir():  return _pick(hist_dir()/"重做", work_root()/"redo") if is_proj() else (BASE/"剪辑工作台/redo")
def voice_sel_fp():     return eng_dir()/"voice_sel.json" if is_proj() else (BASE/"剪辑工作台/voice_sel.json")
def matching_model_fp():return eng_dir()/"matching_model.json" if is_proj() else (BASE/"剪辑工作台/matching_model.json")
def match_session_fp(): return eng_dir()/"match_session.json" if is_proj() else (BASE/"剪辑工作台/match_session.json")
def subs_fp(ver):       return eng_dir()/("subs_%s.json"%ver)
def anchors_fp(ver):    return eng_dir()/("anchors_%s.txt"%ver)
def report_fp(ver):     return report_dir()/("报告_%s.tsv"%ver)
def lines_fp(ver):      return eng_dir()/("%s_lines.tsv"%ver)
def r_fp(ver):          return eng_dir()/("%s_R.tsv"%ver)
def edit_tab_fp(ver):   return eng_dir()/("剪辑表_%s.tsv"%ver)
def thumb_fp():         return eng_dir()/".thumb.jpg"
def snapmap_fp():       return eng_dir()/".snap_shotmap.json"
def rows_backup_fp(tag):return hist_dir()/("rows_backup_%s.tsv"%tag)
def out_dir(cfg=None):
    """成片输出目录（261209 两层目录：成片属"项目产物"，与 合成/ 工程目录分开）。
       优先 cfg.out_dir（profile.json 里记的绝对路径）→ 项目 产物/成片 → 老模式 output/07_视频。"""
    cfg=cfg if cfg is not None else load()
    if cfg.get("out_dir"): return pathlib.Path(cfg["out_dir"])
    if is_proj(): return ROOT/"projects"/active_id()/"产物"/"成片"
    return BASE/"output/07_视频"
def ensure_dirs():
    """按 261209 目录规范预建 合成/ 的六个分区（工程/音频/画面/字幕图/历史/报告）。"""
    for d in (eng_dir(),audio_dir(),png_dir(),clips_dir(),hist_dir(),report_dir(),undo_dir(),redo_dir()):
        pathlib.Path(d).mkdir(parents=True,exist_ok=True)
    pathlib.Path(out_dir()).mkdir(parents=True,exist_ok=True)

# ── 台词匹配归一化（单一口径）────────────────────────────────
# 261215 修：旧实现 ne() 用 [^a-z0-9 ] 过滤，把中文整段删空——华语片 96% 台词归一化后为空串，
# 原声块定位与「找不到出处」校验对中文片完全失效；且繁体字幕(台剧/港片 OCR)与简体稿子对不上。
# 这里统一：NFKC 全角转半角 → 繁转简 → 小写 → 只留 字母/数字/CJK（去空白与标点）。
_T2S={}
def _load_t2s():
    global _T2S
    if _T2S: return _T2S
    try:
        blob=(pathlib.Path(__file__).resolve().parent/"繁简映射.txt").read_text(encoding="utf-8").strip()
        _T2S={blob[i]:blob[i+1] for i in range(0,len(blob)-1,2)}
    except Exception: _T2S={}
    return _T2S
def to_simp(s):
    m=_load_t2s()
    return "".join(m.get(c,c) for c in str(s)) if m else str(s)
def _base(s):
    t=unicodedata.normalize("NFKC",str(s)).lower()
    return "".join(_load_t2s().get(c,c) for c in t)
def _is_cjk(c): return "\u4e00"<=c<="\u9fff" or "\u3400"<=c<="\u4dbf"
def match_score(q,e):
    """两条台词键的匹配分：全等=1.0 / 包含=0.9 / 词集相似度(≥0.62)；0=不匹配。
       中文按字计，包含判定的长度下限比英文低（英文≥10 字符才敢用包含，避免 the/in 误命中）。"""
    if not q or not e: return 0.0
    if q==e: return 1.0
    fl=4 if (any(_is_cjk(c) for c in q) or any(_is_cjk(c) for c in e)) else 10
    if len(q)>=fl and len(e)>=fl and (q in e or e in q): return 0.9
    v=sim(q,e)
    return v if v>=0.62 else 0.0
def quote(s):
    """把稿子里一条原片行清洗成「真正要说的那句话」：
       去 【原片】/【原声】 前缀、去 <说话人:> 前缀、有引号取引号内、去末尾（译文）括注。
       不先清洗就把说话人和译文混进匹配键，会让整句匹配失败。"""
    t=str(s or "")
    t=re.sub(r'^\**\s*【原[片声]】','',t.strip())
    t=re.sub(r'^[<＜]?\s*[^:：<>"”\n]{0,24}[:：]\s*','',t)
    qs=re.findall(r'[\u201c"\u2018]([^\u201d"\u2019]+)[\u201d"\u2019]',t)
    if qs: t=" ".join(qs)
    t=re.sub(r'[（(][^）)]*[)）]\s*$','',t)
    return t.strip().strip("*").strip()
def norm(s):
    """紧凑匹配键（去空白与标点）：用于全等/包含判定。空输入返回空串。"""
    if not s: return ""
    return re.sub(r"[^a-z0-9\u4e00-\u9fff\u3400-\u4dbf]","",_base(s))
def norm_ws(s):
    """保词间空格的键：用于分词/词集比较（拉丁文按词，中文不受影响）。"""
    if not s: return ""
    return re.sub(r"\s+"," ",re.sub(r"[^a-z0-9\u4e00-\u9fff\u3400-\u4dbf ]"," ",_base(s))).strip()
def toks(s):
    """语言无关的词集：拉丁词(>2字母) + 中文二元组。
    旧实现按空格切词，中文整句只出一个 token，词集相似度对华语片恒为 0。"""
    t=norm_ws(s)
    if not t: return set()
    out=set(w for w in t.split() if len(w)>2 and not any(_is_cjk(c) for c in w))
    cj="".join(c for c in t if _is_cjk(c))
    out |= {cj[i:i+2] for i in range(len(cj)-1)}
    if not out and cj: out={cj}
    return out
def sim(a,b):
    """两段台词的词集相似度 0~1（配合 norm 使用）。"""
    ta,tb=toks(a),toks(b)
    if not ta or not tb: return 0.0
    return len(ta&tb)/max(1,len(ta|tb))


def anchor(kind, content, t0=None):
    """编辑锚点：类型 + 原文内容指纹（不含行号、不含模型秒点）。

    取代旧的 "L<行号>" 派生锚——重生成剧本会让行号平移，旧锚会静默贴到别的台词上。
    marked 文件本身只读、编辑是独立覆盖层，所以只要某行的原文内容不变，锚就不变，
    编辑在重生成后自动跟到同一句；内容真被改掉（模型重写）→ 锚消失 → 报孤儿，绝不猜。
    同一片段里可能有多句完全相同的台词（如多次 "Okay."），由调用处按出现顺序补 #i 去重。"""
    import hashlib
    nk = norm(content)
    if not nk:                                   # 纯符号/空内容：退回秒点做锚（少见）
        return "%s:@%.1f" % (kind, float(t0 or 0))
    return "%s:%s" % (kind, hashlib.sha1(nk.encode("utf-8")).hexdigest()[:10])
