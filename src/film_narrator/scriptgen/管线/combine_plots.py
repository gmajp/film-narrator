# -*- coding: utf-8 -*-
"""分窗 plot 全部生成后，再做合并（与主脚本口径一致，可反复重跑）。
用法: python combine_plots.py <raw_plot目录> [--ids W01,W02,...] [--carry-from <别的run目录> --carry-id W19]
产物: combined/raw_plot_combined.txt / _marked.txt / _combined.json
缺窗即报错（要确认全部窗都生成完再合）；--allow-missing 可跳过缺失窗并打印清单。"""
import argparse, json, re, sys
from pathlib import Path
import importlib.util as iu

HERE = Path(__file__).resolve().parent
spec = iu.spec_from_file_location("core", str(HERE / "single_pass_plot.py"))
core = iu.module_from_spec(spec); spec.loader.exec_module(core)

ap = argparse.ArgumentParser()
ap.add_argument("raw_dir")
ap.add_argument("--ids", default="", help="合并窗顺序，默认按目录里 parsed 文件名排序")
ap.add_argument("--carry-from", default="", help="首批为延续场时，从前情 run 目录取场名")
ap.add_argument("--carry-id", default="", help="前情窗 ID")
ap.add_argument("--allow-missing", action="store_true")
ap.add_argument("--refresh-coverage", action="store_true", help="用 parsed 重算 coverage/*.json（修过帧号解析后必用）")
ap.add_argument("--scenes", default="projects/<id>/产物/剧本/run_<ts>/window_segments.json",
                help="窗口清单（若某窗剔过帧，要指到剔帧版那份，帧数才对得上）")
a = ap.parse_args()
if a.scenes and not Path(a.scenes).exists():
    sys.exit("[停止] --scenes 指向的窗口清单不存在：%s\n"
             "       261209 起数据按项目独立：切窗清单在 projects/<id>/产物/剧本/run_*/window_segments.json；\n"
             "       旧的 output/05_剧本/window_segments_单轴版*.json 已退役归档。" % a.scenes)

RAW = Path(a.raw_dir)
order = [x.strip() for x in a.ids.split(",") if x.strip()] or sorted(p.stem for p in (RAW / "parsed").glob("*.json"))
have = {p.stem for p in (RAW / "parsed").glob("*.json")}
missing = [w for w in order if w not in have]
if missing and not a.allow_missing:
    sys.exit(f"[停止] 还有 {len(missing)} 窗未生成 parsed：{missing}；全部生成完再 combine（或加 --allow-missing）")


# ---- v17m 别名归一（combine 期应用，不动源 parsed）----
import re as _re
ALIAS = {"柯尔": "柯尔·希尔", "麦尔康": "麦尔康·克罗"}

def build_studio_view(marked_text):
    """创作台结构化视图（生产侧容错解析：注释按 k=v 拆，字段顺序/新增不敏感）。
    id=L<行号> 与 marked 文件行对齐，兼容既有 edits 覆盖层。"""
    scenes=[]; cur=None
    for i, raw in enumerate(marked_text.splitlines(), 1):
        st=raw.strip()
        if not st: continue
        m=re.match(r'^(\d+)\.场景：(.*)$', st)
        if m:
            meta=m.group(2).split()
            cur={"no":int(m.group(1)),"day":meta[0] if meta else "","ie":meta[1] if len(meta)>1 else "",
                 "place":" ".join(meta[2:]) if len(meta)>2 else "","cast":[],"items":[],
                 "raw":raw,"src_line":i}
            scenes.append(cur); continue
        if st.startswith("出场人物") and cur:
            cur["cast"]=[x for x in re.split(r'[、，,]', st.split('：',1)[-1]) if x]; cur["cast_raw"]=st; continue
        cm=re.match(r'^<!--(.*?)-->\s*(.*)$', st)
        if not cm or cur is None: continue
        kv={}
        for tok in cm.group(1).split():
            if '=' in tok:
                k,v=tok.split('=',1); kv[k]=v
        body=cm.group(2)
        t0=t1=None
        m2=re.match(r'^([\d.]+)-([\d.]+)s?$', kv.get('t',''))
        if m2: t0,t1=float(m2.group(1)),float(m2.group(2))
        if body.startswith('▲'):
            it={"id":"L%d"%i,"kind":"shot","t0":t0,"t1":t1,"text":body[1:].strip()}
            if kv.get('g'): it["g"]=kv['g']
        elif body.startswith('【音效】'):
            it={"id":"L%d"%i,"kind":"sfx","t0":t0,"t1":t1,"text":body[4:].strip()}
        else:
            m3=re.match(r'^(?P<who>[^:：]{1,40})[:：]\s*"(?P<en>.*)"(?:（(?P<cn>[^）]*)）)?\s*$', body)
            if not m3: continue
            it={"id":"L%d"%i,"kind":"line","t0":t0,"t1":t1,"who":m3.group('who').strip(),
                "orig":m3.group('en'),"cn":(m3.group('cn') or '').strip()}
            for k in ('unit_id','sub'):
                if kv.get(k): it[k]=kv[k]
        it["raw"]=raw; it["ln"]=i        # 原文行随结构一起存：创作台导出未改动行时逐字节回吐
        cur["items"].append(it)
    # 兜底：t0/t1 缺失（sound/dialogue 未报时且无帧可换算）→ 前向继承上一条、首段反向继承下一条，仍无则 0.0，杜绝 None
    _all=[_it for _sc in scenes for _it in _sc.get("items",[])]
    def _pair(_it):
        _a=_it.get("t0"); _b=_it.get("t1")
        return (_a, _b if _b is not None else _a)
    _prev=None
    for _it in _all:
        if _it.get("t0") is None:
            if _prev is not None: _it["t0"],_it["t1"]=_prev
        else:
            _prev=_pair(_it)
    _nxt=None
    for _it in reversed(_all):
        if _it.get("t0") is None:
            if _nxt is not None: _it["t0"],_it["t1"]=_nxt
        else:
            _nxt=_pair(_it)
    for _it in _all:
        if _it.get("t0") is None: _it["t0"]=_it["t1"]=0.0
    return scenes

def apply_alias(s):
    for a,b in ALIAS.items():
        s=_re.sub(_re.escape(a)+r"(?!·)", b, s)
    return s
def alias_dd(dd):
    for l in dd.get("lines",[]):
        if not isinstance(l,dict): continue
        if l.get("speaker"): l["speaker"]=apply_alias(str(l["speaker"]))
        if l.get("text") and str(l.get("type")).lower()=="action": l["text"]=apply_alias(str(l["text"]))
    return dd

if a.refresh_coverage:
    (RAW / "coverage").mkdir(exist_ok=True)
    for wid in [p.stem for p in (RAW / "parsed").glob("*.json")]:
        dd = json.loads((RAW / "parsed" / f"{wid}.json").read_text(encoding="utf-8"))
        dd = alias_dd(dd)
        seg = json.loads(Path(a.scenes).read_text(encoding="utf-8"))
        w = next((x for x in seg["sceneSegments"] if str(x.get("sceneId")) == wid), None)
        n = sum(len(s.get("frameFiles") or []) for s in (w or {}).get("shots") or []) if w else 0
        used = set()
        for l in dd.get("lines", []):
            if isinstance(l, dict):
                used |= core.expand_ids(core.ids_of(l)[1])
        miss = [f for f in range(1, n + 1) if f not in used]
        (RAW / "coverage" / f"{wid}.json").write_text(json.dumps(
            {"scene_id": wid, "frames": n, "covered": len([f for f in used if 1 <= f <= n]),
             "missing_frames": core.compress_ids(miss),
             "out_of_range_frames": core.compress_ids([f for f in used if f > n or f < 1]),
             "over_wide_ranges": [core.fmt_ids(core.expand_ids(core.ids_of(l)[1])) for l in dd.get("lines", [])
                                  if isinstance(l, dict) and len(core.expand_ids(core.ids_of(l)[1])) > 12]},
            ensure_ascii=False), encoding="utf-8")
    print(f"[coverage] 按 parsed 重算完成（{(RAW/'coverage').glob('*.json')}）", file=sys.stderr)


# ---- 绝对帧号/绝对秒展开（v17m 出口坐标变换：相对帧号→dedup7 全局帧号+源片秒）----
def build_relmap(scenes_path):
    seg=json.loads(Path(scenes_path).read_text(encoding="utf-8"))
    maps={}
    for sc in seg["sceneSegments"]:
        lst=[]
        for shot in sc.get("shots") or []:
            for ff in shot.get("frameFiles") or []:
                m=re.search(r"keyframe_(\d+)_t_(\d+)ms",ff)
                lst.append((int(m.group(1)), int(m.group(2))/1000.0))
        maps[str(sc.get("sceneId"))]=lst
    return maps
RELMAP=build_relmap(a.scenes)

def _fmt_ranges(pairs):
    out=[]; i=0
    while i<len(pairs):
        j=i
        while j+1<len(pairs) and pairs[j+1][0]==pairs[j][0]+1: j+=1
        a_,b_=pairs[i][0],pairs[j][0]
        out.append(str(a_) if a_==b_ else f"{a_}-{b_}")
        i=j+1
    return ",".join(out)

def abs_frames_marked(marked_text, wid):
    """把 action 注释 <!--frame_ids=..--> 展开绝对坐标：追加 g=<全局帧段> t=<起秒-止秒>。"""
    lst=RELMAP.get(wid) or []
    def one(m):
        spec=m.group(1)
        pairs=[]
        for part in re.split(r"[,;，]",spec):
            part=part.strip()
            if not part: continue
            mm=re.match(r"(\d+)-(\d+)",part) or (re.match(r"(\d+)",part) and (part,part))
            lo,hi=(int(mm.group(1)),int(mm.group(2))) if hasattr(mm,"group") else (int(mm[0]),int(mm[1]))
            for r in range(lo,hi+1):
                if 1<=r<=len(lst): pairs.append(lst[r-1])
        if not pairs: return m.group(0)
        pairs.sort()
        g=_fmt_ranges(pairs)
        t0,t1=pairs[0][1],pairs[-1][1]
        return f"<!--g={g} t={t0:.3f}-{t1:.3f}s-->"
    return re.sub(r"<!--frame_ids=([^>]+)-->",one,marked_text)

def dedupe_scene(lines_txt, last_title):
    """窗口正文里与上一场名重复的 scene 行删掉（并行分批时边界窗会各自开场名）。"""
    out, removed = [], 0
    for ln in lines_txt.splitlines():
        bare = re.sub(r"^<!--[^>]*-->", "", ln)
        if bare.startswith("场景："):
            title = bare[len("场景："):].strip()
            if last_title and title == last_title:
                removed += 1
                continue
        out.append(ln)
    return "\n".join(out).strip() + "\n", removed


_SEG = json.loads(Path(a.scenes).read_text(encoding="utf-8"))
entries, marked_entries, hist = [], [], []
for wid in order:
    if wid not in have:
        continue
    parsed = alias_dd(json.loads((RAW / "parsed" / f"{wid}.json").read_text(encoding="utf-8")))
    plot = core.render_script(parsed)
    (RAW / "plot").mkdir(exist_ok=True); (RAW / "plot").joinpath(f"{wid}.txt").write_text(plot, encoding="utf-8")
    marked = core.render_marked(parsed)
    (RAW / "plot_marked").mkdir(exist_ok=True); (RAW / "plot_marked").joinpath(f"{wid}.txt").write_text(marked, encoding="utf-8")
    _ws = next((x for x in _SEG["sceneSegments"] if str(x.get("sceneId")) == wid), None)
    _wstart = float(_ws.get("startSeconds") or 0) if _ws else 0.0
    entries.append((wid, plot)); marked_entries.append((wid, abs_frames_marked(core.abs_t(marked, _wstart), wid)))
    hist.append((wid, parsed, plot))

ledger = []
for _w, parsed, _p in hist:
    for nm in core.collect_names(parsed):
        if nm not in ledger:
            ledger.append(nm)
carry = ""
if a.carry_from and a.carry_id:
    seed = core.load_prev_seed(a.carry_from, a.carry_id)
    carry = core.last_scene_title(seed[0][1]) if seed else ""
if not carry and hist:
    first_rows = [l for l in hist[0][1].get("lines", []) if isinstance(l, dict)]
    if not any(str(l.get("type")) == "scene" for l in first_rows):
        carry = str(hist[0][1].get("scene_title") or "")

(RAW / "combined").mkdir(exist_ok=True)
# 批内/批间边界去重：同一场名不重复开
deduped_marked, deduped_plain, last_title, removed_total = [], [], carry, 0
for (sid, mk), (sid2, pl) in zip(marked_entries, entries):
    mk2, r1 = dedupe_scene(mk, last_title)
    pl2, r2 = dedupe_scene(pl, last_title)
    removed_total += r1
    for ln in mk2.splitlines():
        bare = re.sub(r"^<!--[^>]*-->", "", ln)
        if bare.startswith("场景："):
            last_title = bare[len("场景："):].strip()
    deduped_marked.append((sid, mk2)); deduped_plain.append((sid2, pl2))
marked_all = core.build_marked_combined(deduped_marked, ledger, "")
combined = core.build_marked_combined(deduped_plain, ledger, "")          # 同一分场器，保证两版逐行同构
combined = re.sub(r"(?m)^<!--[^>]*-->", "", combined)                      # plain 版剥掉注释
combined = re.sub(r"(?m)^(\d+\.场景：.*\n(?:出场人物：.*\n)?)", r"\n\1", combined).strip() + "\n"
combined = combined.replace("\n\n\n", "\n\n")
(RAW / "combined" / "raw_plot_combined.txt").write_text(combined, encoding="utf-8")
_mk_head = ("<!-- 坐标口径：g= dedup7 全局帧号(4391帧系，剔帧断点属正常)；t= 全片绝对秒；"
            "行首 Wxx 窗ID。本文件不含窗内相对号；单窗 plot_marked 文件仍为相对号。 -->\n\n")
(RAW / "combined" / "raw_plot_combined_marked.txt").write_text(_mk_head + marked_all, encoding="utf-8")
(RAW / "combined" / "studio_view.json").write_text(json.dumps(build_studio_view(_mk_head + marked_all), ensure_ascii=False, indent=1), encoding="utf-8")
(RAW / "combined" / "raw_plot_combined.json").write_text(json.dumps(
    {"windows": [{"scene_id": w, "parsed": p} for w, p, _t in hist], "names_ledger": ledger,
     "first_scene_carry": carry}, ensure_ascii=False, indent=1), encoding="utf-8")

n_sc = sum(1 for w in marked_entries[0][1].splitlines() if 0) if False else None
rows = [l for _w, p, _t in hist for l in p.get("lines", []) if isinstance(l, dict)]
cov_ok = cov_all = 0
for wid in order:
    cf = RAW / "coverage" / f"{wid}.json"
    if cf.exists():
        d = json.loads(cf.read_text(encoding="utf-8")); cov_ok += d["covered"]; cov_all += d["frames"]
print(f"[合并完成] {len(entries)} 窗（边界重复场行剔除 {removed_total} 条）→ {RAW/'combined'/'raw_plot_combined.txt'}")
print(f"  行数：scene {sum(1 for l in rows if l.get('type')=='scene')}｜action {sum(1 for l in rows if l.get('type')=='action')}｜"
      f"dialogue {sum(1 for l in rows if l.get('type')=='dialogue')}｜sound {sum(1 for l in rows if l.get('type')=='sound')}")
if cov_all: print(f"  帧覆盖：{cov_ok}/{cov_all} = {cov_ok/cov_all:.1%}")
print(f"  称呼档案 {len(ledger)} 个：{'、'.join(ledger[:10])}{'…' if len(ledger)>10 else ''}")
if missing: print(f"  ⚠ 已跳过缺失窗：{missing}")

# ── v18 报号版：序号待审清单 ──
pend = []
try:
    for wid, p_, _t in hist:
        for l in p_.get("lines", []):
            if isinstance(l, dict) and l.get("auto"):
                pend.append(f"{wid}\t#{l.get('sub_ref')}\t自动补挂·说话人待审\t\"{(l.get('orig') or l.get('en') or '')[:56]}\"")
        for l in p_.get("lines", []):
            if isinstance(l, dict) and l.get("sub_fix") and "placement" in str(l["sub_fix"]):
                fx = str(l["sub_fix"])
                pend.append(f"{wid}\t#{l.get('sub_ref')}\t位置票 {fx}\t\"{(l.get('orig') or l.get('en') or '')[:44]}\"")
        cf = RAW / "coverage" / f"{wid}.json"
        if cf.exists():
            led = (json.loads(cf.read_text(encoding="utf-8")) or {}).get("sub_ledger")
            if led:
                for v in led.get("voids_detail", []):
                    pend.append(f"{wid}\t#{v.get('sub')}\t作废（{v.get('why','')}）")
                rest = set(led.get("missing", [])) - set(led.get("auto_inserted", []))
                for n in sorted(rest):
                    pend.append(f"{wid}\t#{n}\t缺号未补挂（红灯/越界）")
    if pend:
        outf = RAW / "combined" / "序号待审.txt"
        outf.write_text("序号待审（v18）：窗\t行号\t归宿\t内容\n" + "\n".join(pend) + "\n", encoding="utf-8")
        print(f"  序号待审 {len(pend)} 条 → {outf}")
    else:
        print("  序号待审：0 条（全部行号归宿正常）")
except Exception as _e:
    print(f"  ⚠ 序号待审生成失败（不影响合并）: {_e}")
