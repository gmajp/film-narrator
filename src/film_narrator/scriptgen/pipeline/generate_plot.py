# -*- coding: utf-8 -*-
"""帧音字幕通道（v17d 冻结版）——一次调用的输入＝三件：
  ① 本段关键帧序列（按播放顺序，每张图前带标签 F<n> t=<秒>，镜头首帧标切点＝v17l 双轨版）
  ② 从单轴 mp4 现场分离的本段音频轨（16k 单声道 mp3，base64 data URL）
  ③ 本段 OCR 字幕（三桶注入：台词行＝逐行必收 / 画面文字＝由 action 承载 / 疑读行＝听音自判）
→ 多模态模型（qwen3.8-omni-flash / mimo-v2.6-flash）单趟生成 → v17 SCHEMA 的剧本 JSON（含 sound 行）。

口径（已定，不再改）：
  · 字幕是文字真源：en 逐字照抄字幕英文（连写/标点/大小写保留），zh 以字幕中译为准；
    音频只用于判说话人、听非语言声音，以及字幕整行缺失时补录。
  · 每行字幕按起始秒唯一归属一窗（无 pad，跨窗不重复）；片尾演职员表自动识别为画面文字。
  · shot_ids ＝ 模型自切的**帧序编号**（每窗从 1 起，量纲≈帧号，非分镜真实镜头号）；
    音效行同样带 shot_ids（表时间跨度）。二者均按现状冻结，不做换算、不挂时间字段。
  · 跨窗承接：非首窗注入前情成稿＋累计称呼（单窗补跑用 --prev-from/--prev-ids 接档）。"""
import argparse
import base64
from datetime import datetime
import json
import os
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

DEFAULT_PROMPT = "prompts/plot_prompt.md"
VOID_EXAMPLE = '{"type":"void","sub":"行号","why":"≤6字"}'
PROMPT_FILE = Path(__file__).resolve().parent / DEFAULT_PROMPT


def load_prompt_text(path=None) -> str:
    global PROMPT_FILE
    PROMPT_FILE = Path(path) if path and Path(path).is_absolute() else (Path(__file__).resolve().parent / str(path or DEFAULT_PROMPT))
    text = PROMPT_FILE.read_text(encoding="utf-8")
    parts = re.split(r"^## (SCHEMA|RULES)\n+", text, flags=re.M)
    out = {parts[i]: parts[i + 1].rstrip("\n") for i in range(1, len(parts) - 1, 2)}
    missing = [k for k in ("SCHEMA", "RULES") if k not in out]
    if missing:
        raise RuntimeError(f"提示词文件缺节: {missing} → {PROMPT_FILE}")
    head = text.split("## SCHEMA")[0].strip()
    body = "## SCHEMA\n" + out["SCHEMA"].strip() + "\n\n## RULES\n" + out["RULES"].strip() + "\n"
    return head + "\n\n" + body


def scene_id_of(sc, idx):
    return str(sc.get("sceneId") or sc.get("id") or f"W{idx + 1:02d}")


def load_role_table(path):
    """角色表原文（markdown 表格即可，整表注入；表头含 角色名/层级/性别/年龄/职业/关系）。"""
    if not path:
        return ""
    t = Path(path).read_text(encoding="utf-8").strip()
    return t


def _ft_of(fname):
    """帧名 keyframe_0789_t_0000906144ms.jpg → 片内秒（剔除报告用）。"""
    try:
        return int(str(fname).split("_t_")[1].split("ms")[0]) / 1000.0
    except Exception:
        return -1.0


def _put_blocked(mp, fname, src):
    """并集写入；人工标记优先显示（便于报告里一眼看出是人标的还是机器标的）。"""
    if fname not in mp or src == "manual":
        mp[fname] = src


def load_blocked_frames(path, out_dir):
    """输入侧内容风控黑名单（绿网 data_inspection_failed 应对）→ ({帧名: 来源}, [生效文件])。

    三个来源取**并集**（都存在就合并）：
      1. --blocked-frames（逗号分隔多个路径；probe_moderation.py 产出的 run 级 blocked.json）
      2. 环境变量 SP_FRAME_BLOCKLIST（创作台注入：分镜目录的 frame_blocklist.json，含 probe 与人工 manual 两种来源）
      3. <output-dir>/blocked.json（命令行直跑时的默认位置）
    这里只在**拼本窗 content 时过滤帧**：window_segments.json 不动、keyframes 目录不动、不重切窗；
    F 编号由 _lab 按文件名查表、frame_secs 由过滤后的 frames 派生，所以窗内留空洞是自洽的，别的窗一个字节不变。
    """
    cands = [Path(x.strip()) for x in str(path or "").split(",") if x.strip()]
    if os.environ.get("SP_FRAME_BLOCKLIST"):
        cands.append(Path(os.environ["SP_FRAME_BLOCKLIST"]))
    cands.append(Path(out_dir) / "blocked.json")
    _seen_p, uniq = set(), []
    for fp in cands:                                  # 去重（显式路径与默认路径常是同一个文件）
        try:
            k = str(Path(fp).resolve())
        except Exception:
            k = str(fp)
        if k not in _seen_p:
            _seen_p.add(k); uniq.append(Path(fp))
    cands = uniq
    out, used = {}, []
    for fp in cands:
        try:
            if not fp.is_file():
                continue
        except Exception:
            continue
        try:
            j = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[风控] 跳过坏档 {fp.name}: {exc}", file=sys.stderr, flush=True)
            continue
        if isinstance(j, dict) and isinstance(j.get("items"), dict):        # 分镜墙档：{"items":{帧:{src,note}}}
            for k, v in j["items"].items():
                _put_blocked(out, str(k), (v or {}).get("src", "manual") if isinstance(v, dict) else "manual")
        else:                                                                # probe 档：{"blocked":[..]} 或裸列表
            for k in ((j.get("blocked") if isinstance(j, dict) else j) or []):
                _put_blocked(out, str(k), "probe")
        used.append(fp)
    return out, used


def resolve_window_note(v):
    v = (v or "").strip()
    if v.startswith("@"):
        q = Path(v[1:])
        if not q.is_file():
            raise RuntimeError(f"--window-note 指向的文件不存在: {q}")
        return q.read_text(encoding="utf-8").strip()
    return v


def window_frames(sc):
    """窗口内关键帧文件，按播放顺序（镜头序→帧序）去重排列。"""
    seen, files = set(), []
    for shot in sc.get("shots") or []:
        for fn in shot.get("frameFiles") or []:
            if fn not in seen:
                seen.add(fn)
                files.append(fn)
    return files


def load_srt(path):
    """OCR 字幕 SRT → [(start秒, end秒, 文本)]，多行合并为一行。"""
    txt = Path(path).read_text(encoding="utf-8-sig", errors="ignore")
    out = []
    for block in re.split(r"\n\s*\n", txt):
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if lines and re.fullmatch(r"\d+", lines[0]):   # 剥掉 SRT 序号行
            lines = lines[1:]
        if len(lines) < 2:
            continue
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", lines[0])
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        st = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000.0
        en = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000.0
        body = re.sub(r"\s+", " ", " ".join(lines[1:])).strip()
        if body:
            out.append((st, en, body))
    return out


CJK_RE = re.compile(r"[\u4e00-\u9fff]")
CREW = re.compile(r"CAST|DIRECTED|SCREENPLAY|PRODUCED|PRODUCING|DISTRIBUTED|COPYRIGHT|CAPITOL|RECORDS|"
                  r"RECORDING|MUSIC|EDITOR|MIXER|MIXERS|OPERATOR|SUPERVISOR|COORDINATOR|CAPTAIN|GRIP|GRIPS|"
                  r"ELECTRIC|PHOTOGRAPHER|CAMERAS|LENS|ASSISTANT|ARTIST|ARTISTS|DESIGN|DESIGNED|STUDIO|STUDIOS|"
                  r"COMPANY|CORPORATION|INC\b|LLC|ASSOCIATION|COURTESY|WRITTEN|PERFORMED|BY \b|THANKS|SPYGLASS|"
                  r"TECHNICOLOR|PANAVISION|DOLBY|SDDS|JURISDICTION|LICENSE|DIVISION", re.I)
QUOTE_RE = re.compile('[\u201c\u201d\u2018\u2019"]')
WATERMARK = re.compile(r"dyrs|\.net|电影人生", re.I)

def subtitle_lang_mode(srt_entries, thresh=0.5):
    """按字幕本身判定字幕类型，不写死片名（261212 修）。

    bilingual＝中英对照字幕（欧美片 OCR 台词行同时含中文译文与英文原句）→ 纯中文行多为画面文字/文书字卡；
    mono     ＝单语字幕（华语片）→ 纯中文行就是台词。
    判据＝含中文的行里"同时含拉丁字母"的占比。实测五部片差距极大，中间是空档：
      灵异第六感 98% ｜ 降临 99% ｜ 人工智能 100%   vs   一一 2% ｜ 刻在你心底的名字 3%
    """
    cn = [t for a, b, t in srt_entries if CJK_RE.search(t)]
    if not cn:
        return "bilingual"
    mix = sum(1 for t in cn if re.search(r"[A-Za-z]", t))
    return "bilingual" if (mix / len(cn)) >= thresh else "mono"


def classify_subtitle(text, lang_mode="bilingual"):
    """字幕行分四桶（lang_mode 由 subtitle_lang_mode 按整片字幕判定）：
    line    台词行——必收。bilingual＝中英混排行；mono＝含中文行（华语片纯中文即台词）
    card    画面文字（字卡/文书/演职员/水印）。bilingual 下"纯中文行"归此类；mono 下不适用
    suspect 无中文的短英文/拉丁行——可能是念白（如拉丁祷文），也可能是 OCR 残片，交模型判
    noise   无中文的长行或辅音乱码——OCR 流水，不作依据
    """
    t = text.strip()
    if WATERMARK.search(t):
        return "card"
    has_cn = bool(CJK_RE.search(t))
    words = re.findall(r"[A-Za-z]{2,}", t)
    long_words = re.findall(r"[A-Za-z]{4,}", t)
    if not has_cn:
        if not words:
            return "card"                                     # 无中文无英文＝符号/数字串
        if len(long_words) >= 3:
            no_vowel = sum(1 for w in long_words if not re.search(r"[aeiouy]", w, re.I))
            if no_vowel / len(long_words) >= 0.4:
                return "noise"                                # 辅音乱码
        if len(words) >= 9 or re.search(r"[;,]", t):
            return "noise"                                    # 无中文的长流水行＝文书 OCR
        caps = re.findall(r"\b[A-Z]{3,}\b", t)
        if CREW.search(t) or len(caps) >= 2:
            return "card"                                     # 演职员/角色卡
        if QUOTE_RE.search(t):
            return "card"
        return "suspect"
    if re.search(r"[:：]\s*\d+\s*岁|[:：]\s*[一二三四五六七八九十]+岁|Age\s*\d+", t):
        return "card"
    if not re.search(r"[A-Za-z]", t):
        # 双语字幕片：纯中文行＝画面文字（文书/字卡）；单语字幕片（华语片）：纯中文行＝台词
        return "card" if lang_mode == "bilingual" else "line"
    return "line"


CJK_RUN = re.compile(r"[\u4e00-\u9fff][\u4e00-\u9fff\d\u00b7\u3000-\u303f\uff00-\uffef]*")   # \u00b7=人名中点（马尔科姆·克劳 不切开）
DASHES = "\uFF0D\uFF0F\uFF5E\u2013\u2014\u2012\u2212\u2010\u2011"   # 全角减号/斜杠/波浪 + 各类破折号 = 换人分隔，不是中文内容
PUNCT_HEAD = "\"'\u201c\u201d\u2018\u2019?？!！。，,、:：;；·….-\u2013\u2014()[]{} \t"


def cjk_blocks(text, strip_yi=False):
    """中译块：先把全角减号／破折号折成 ASCII '-' 再切块（块内不再含任何 dash）。
    strip_yi=True（确认是"一行两人"的合并行时）：再剥掉被 OCR 误认成汉字“一”的破折号——
    只剥紧贴英文/分隔符的块首尾“一”，避免误伤“一起/一天”。"""
    folded = re.sub(r"[" + DASHES + "]", "-", text)
    out = [b.strip(" -\u3000") for b in CJK_RUN.findall(folded)]
    if strip_yi:
        fixed = []
        for b in out:
            while len(b) > 3 and b.startswith("一") and not re.match(r"^[一二]\s", b):
                b = b[1:]
            while len(b) > 3 and b.endswith("一"):
                b = b[:-1]
            fixed.append(b.strip())
        out = fixed
    return [b for b in out if b]


def split_sub(text):
    """字幕行 → (中文译文, 英文原文)。
    OCR 行形如「中文译文[分隔]英文原文」：英文＝最后一个中文字符之后的全部文本（保留行内 `-`、引号、连写），
    紧贴其后的中文标点/引号/破折号跳过（它们是排版残留，不属于英文，也不吞英文句末标点）。"""
    body = re.sub(r"^\s*\[[\d.~\-]+\]\s*", "", text)
    spans = [m.span() for m in CJK_RUN.finditer(body)]
    if not spans:
        return ("", body.strip())
    zh = " ".join(CJK_RUN.findall(body)).strip()
    tail = body[spans[-1][1]:]
    k = 0
    while k < len(tail) and tail[k] in PUNCT_HEAD:
        k += 1
    en = tail[k:]
    if not en.strip():                      # 中文在末尾：退回取拉丁流拼接
        lat = re.findall(r"[A-Za-z][A-Za-z0-9'\"\u2019.,!?:;\u201c\u201d\u2018(){}\-_ ]{3,}", body)
        en = " ".join(lat).strip()
    return (zh, en.strip())


def anchor_slice(en, frm, to):
    """在行内英文按 alnum 投影定位首尾锚点，返回原文切片（锚点只定位，不改写字符）。
    成功 → (文本, 锚点在原句中的序位)；任一定位不到 → (None, None)。"""
    proj, pos = [], []
    for i, ch in enumerate(en):
        if ch.isalnum():
            proj.append(ch.lower()); pos.append(i)
    sp = "".join(proj)
    if not sp:
        return (en, 0) if en else (None, None)
    def norm(x):
        return "".join(c.lower() for c in str(x or "") if c.isalnum())
    nf, nt = norm(frm), norm(to)
    if not nf and not nt:
        return en, 0
    a = 0
    if nf:
        a = sp.find(nf)
        while a >= 0:
            oi = pos[a]
            if oi == 0 or not en[oi - 1].isalnum():         # 词首边界看**原文**紧邻前字符（标点即边界）
                break
            a = sp.find(nf, a + 1)
        if a < 0:
            return None, None
    b = len(sp)
    if nt:
        base = a + len(nf) if nf else 0
        b = sp.find(nt, base)
        if b < 0:
            b = sp.rfind(nt)
        if b < 0:
            return None, None
        b += len(nt)
    lo = pos[a]
    hi = pos[b - 1] + 1 if b - 1 < len(pos) else len(en)
    while hi < len(en) and en[hi] in "\"'”’.,!?;:)]}\u201d\u2019":   # 带上尾随标点
        hi += 1
    return en[lo:hi].strip(), a


def backfill_subs(lines, sub_lines, suspect_lines, keep_text=False):
    """dialogue 的 en/zh 由字幕原文回填（模型不产台词文本）。

    中译分配：同一个 sub 被引用 n 次（锚点拆行）时，按锚点在整句英文中出现的先后，
    第 k 条取第 k 个中译块；块数不够则退回整行中译并标 zh_shared。
    返回 (errors, 统计)。"""
    stats = {"sub_used": 0, "anchor_used": 0, "anchor_miss": 0, "audio_added": 0,
             "no_sub": 0, "zh_shared": 0}
    errors = []
    pending = []                                        # (row, is_suspect, idx, label)
    for l in lines:
        if not isinstance(l, dict) or l.get("type") != "dialogue":
            continue
        sub = l.get("sub")
        if str(l.get("src", "")).lower() == "audio" or (sub in (0, "0") and l.get("orig")):
            stats["audio_added"] += 1
            l.pop("sub", None)
            continue
        if sub in (None, ""):
            stats["no_sub"] += 1
            if not l.get("orig"):
                errors.append("unit %s：既无 sub 也无 en" % l.get("unit_id"))
            continue
        num = re.sub(r"[^0-9]", "", str(sub))
        if not num:
            errors.append("unit %s：sub=%r 无法解析" % (l.get("unit_id"), sub))
            continue
        is_s = isinstance(sub, str) and not sub.strip().isdigit()
        pool = suspect_lines if is_s else sub_lines
        idx = int(num) - 1
        if not (0 <= idx < len(pool)):
            errors.append("unit %s：sub=%s 越界（台词 %d 行／疑读 %d 行）"
                          % (l.get("unit_id"), sub, len(sub_lines), len(suspect_lines)))
            continue
        stats["sub_used"] += 1
        l["sub_ref"] = ("s%s" % num) if is_s else int(num)
        l["_frm"], l["_to"] = l.get("from"), l.get("to")
        for k in ("from", "to"):
            l.pop(k, None)
        pending.append((l, is_s, idx))
    groups = {}
    for l, is_s, idx in pending:
        groups.setdefault((is_s, idx), []).append(l)
    for (is_s, idx), rows in groups.items():
        raw = (suspect_lines if is_s else sub_lines)[idx]
        zh_full, en_full = split_sub(raw)
        blocks = cjk_blocks(raw, strip_yi=len(rows) > 1)   # 同一行被拆给多人 → 认定是合并行
        anchored, plain = [], []
        for l in rows:
            frm, to = l.pop("_frm", None), l.pop("_to", None)
            if frm or to:
                stats["anchor_used"] += 1
                seg, order = anchor_slice(en_full, frm, to)
                if not seg:
                    stats["anchor_miss"] += 1
                    errors.append("unit %s：锚点未命中 sub=%s from=%r to=%r ｜行英文=%r"
                                  % (l.get("unit_id"), l.get("sub_ref"), frm, to, en_full[:70]))
                    continue
                anchored.append((order, l, seg))
            else:
                plain.append(l)
        anchored.sort(key=lambda x: x[0])
        for k, (_o, l, seg) in enumerate(anchored):
            if keep_text and str(l.get("orig") or "").strip():
                continue                                  # v18 报号版：模型已照抄，文字不覆盖
            l["orig"] = seg
            if len(blocks) >= len(anchored):
                l["zh"] = blocks[k]
            else:
                l["zh"] = zh_full
                l["zh_shared"] = True
                stats["zh_shared"] += 1
        for l in plain:
            if keep_text and str(l.get("orig") or "").strip():
                continue                                  # v18 报号版
            l["orig"] = en_full
            if anchored and len(blocks) > 1:            # 混合罕见：整行与拆分并存
                l["zh"], l["zh_shared"] = zh_full, True
                stats["zh_shared"] += 1
            else:
                l["zh"] = zh_full
    return errors, stats


def credits_from(srt_entries, max_gap=6):
    """演职员表起点：从末尾回溯，连续的"无中文且含 ≥2 个全大写词"行（允许少量穿插行）的最早位置。"""
    def flagged(t):
        return (not CJK_RE.search(t)) and len(re.findall(r"\b[A-Z]{3,}\b", t)) >= 2
    gap = 0; start = float("inf")
    for a, b, t in reversed(srt_entries):
        if flagged(t):
            start = a; gap = 0
        else:
            gap += 1
            if gap > max_gap:
                break
    return start


def subtitle_manifest(srt_entries, start, end):
    """模型分桶模式（261212）：整窗字幕合成**一份带秒清单**，不再由程序预分 line/card/suspect。
    分桶交还给看得见画面、听得见音频的模型；程序只负责文字真值、秒点与守恒审计。
    返回（清单文本, 条目表[(绝对起,绝对止,文本)]），编号 1..N 即清单行号。"""
    rows = [(a, b, t) for a, b, t in srt_entries if start <= a < end]
    txt = "\n".join(f"{i}. [{a - start:.1f}~{b - start:.1f}] {t}" for i, (a, b, t) in enumerate(rows, 1))
    return txt, rows


def absorb_subs_kind(parsed, sub_rows, lines, frame_secs, n_total, subs_raw=None):
    """模型分桶的守恒审计（261212 修正版）。

    取号口径：先用**模型自己报的 subs 原始数组**，再用 lines 上残留的号——票1（文字包含）会丢弃对不上
    的号，只从 lines 反推会把"票1 丢号"误算成"模型没交代"（p001 实测：模型报 29 个号、lines 只剩 5 个，
    于是合法的分桶被判成 fallback）。
    是否生效改判**覆盖率** coverage=|subs∪cards∪noises∪splits|/N ≥0.6，而不是"数组是否为空"。
    splits 两半必须拼得回原文，否则拒绝拆分（守住文字真值）；cards 只作 action 的写作参考——不强制写入、不自动补挂；
    noises 留档；未归属号写待审，不再机械补挂成台词。"""
    import unicodedata

    def nz(t):
        return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", str(t or ""))).lower()

    used = set()
    for v in (subs_raw or []):                       # ① 模型报的号（权威）
        m = re.match(r"^(\d+)$", str(v).strip())
        if m:
            used.add(int(m.group(1)))
    for l in lines:                                  # ② lines 上残留的号（兜底）
        if isinstance(l, dict) and str(l.get("type")) == "dialogue":
            m = re.match(r"^(\d+)$", str(l.get("sub_ref") or l.get("sub") or "").strip())
            if m:
                used.add(int(m.group(1)))

    emitted = isinstance(parsed, dict) and any(k in parsed for k in ("cards", "noises", "splits"))
    raw = {k: parsed.pop(k, None) for k in ("cards", "noises", "splits")} if isinstance(parsed, dict) else {}
    if not emitted:
        return {"kind_source": "fallback", "n_total": n_total, "used": len(used), "coverage": 0.0}

    def nums(v):
        out = set()
        for x in (v or []):
            m = re.search(r"\d+", str(x.get("n") if isinstance(x, dict) else x))
            if m:
                out.add(int(m.group(0)))
        return out

    cs, ns = nums(raw.get("cards")), nums(raw.get("noises"))
    sp, bad_split = {}, 0
    for x in (raw.get("splits") or []):
        if not (isinstance(x, dict) and str(x.get("n", "")).strip().isdigit()):
            continue
        n = int(str(x["n"]).strip())
        if not (1 <= n <= n_total):
            continue
        lt, ct, orig = str(x.get("line") or ""), str(x.get("card") or ""), sub_rows[n - 1][2]
        if nz(lt) and nz(ct) and nz(lt) in nz(orig) and nz(ct) in nz(orig):
            sp[n] = (lt, ct); cs.discard(n); ns.discard(n)
        else:
            bad_split += 1; cs.discard(n); ns.discard(n)      # 拼不回原文 → 整行按台词

    conflict = len((cs | ns) & used)
    cs -= used; ns -= used
    assigned = used | cs | ns | set(sp)
    coverage = len([i for i in assigned if 1 <= i <= n_total]) / n_total if n_total else 0.0
    unassigned = [i for i in range(1, n_total + 1) if i not in assigned]
    if coverage < 0.6:
        return {"kind_source": "fallback", "n_total": n_total, "used": len(used), "cards": len(cs),
                "noises": len(ns), "splits": len(sp), "coverage": round(coverage, 3),
                "unassigned": unassigned}

    for n in sorted(sp):                                      # 拆分的台词半必须落稿，绝不让台词消失
        lt, ct = sp[n]
        hit = [l for l in lines if isinstance(l, dict) and str(l.get("type")) == "dialogue"
               and str(l.get("sub_ref") or l.get("sub") or "") == str(n)]
        if hit:
            for l in hit:
                l["orig_full"] = l.get("orig"); l["orig"] = lt
                l["split_card"] = ct; l["derived"] = "split"
        else:
            a0, b0, _o = sub_rows[n - 1]
            lines.append({"type": "dialogue", "unit_id": "x%02d" % n, "speaker": "待审",
                          "orig": lt, "zh": lt, "t": [a0, max(b0, a0 + 0.1)], "t_src": "sub",
                          "sub_ref": n, "split_card": ct, "derived": "split", "auto": True})
            used.add(n)

    acts = [l for l in lines if isinstance(l, dict) and str(l.get("type")) == "action"]

    def act_sec(l):
        for fid in (l.get("frame_ids") or []):
            m = re.match(r"^(\d+)", str(fid))
            if m and 1 <= int(m.group(1)) <= len(frame_secs):
                return frame_secs[int(m.group(1)) - 1]
        return -1.0

    in_action = 0                                 # 只统计"模型是否参考了这条画面文字"，不补挂、不告警
    for n in sorted(cs | set(sp)):
        txt = sp[n][1] if n in sp else sub_rows[n - 1][2]
        key = nz(txt)
        if key and any(key in nz(l.get("text")) for l in acts):
            in_action += 1

    return {"kind_source": "model", "n_total": n_total, "coverage": round(coverage, 3),
            "dialogue": len([i for i in used if 1 <= i <= n_total]),
            "cards": len(cs), "noises": len(ns), "splits": len(sp), "bad_split": bad_split,
            "conflict": conflict, "card_in_action": in_action, "cards_total": len(cs | set(sp)),
            "unassigned": unassigned,
            "noise_rows": [[n, round(sub_rows[n - 1][0], 1), sub_rows[n - 1][2]] for n in sorted(ns)
                           if 1 <= n <= n_total]}


def subtitle_blocks(srt_entries, start, end, credit_start=None, numbered=True):
    """字幕行按起始时间唯一归属本窗（不重复注入）；
    返回（台词块, 画面文字块, 疑读块, 计数, 台词原文表, 疑读原文表）——原文表供 sub 行号回填。"""
    lang_mode = subtitle_lang_mode(srt_entries)               # 整片判一次即可（同一 srt）
    picked = []
    for a, b, t in srt_entries:
        if not (start <= a < end):
            continue
        k = classify_subtitle(t, lang_mode)
        if credit_start is not None and a >= credit_start and k != "noise":
            k = "card"
        picked.append((a, b, t, k))
    def fmt(kind, prefix="", with_time=True):
        n = 0
        out = []
        for a, b, t, k in picked:
            if k != kind:
                continue
            n += 1
            no = f"{prefix}{n}. " if numbered else ""
            if with_time:
                out.append(f"{no}[{a - start:.1f}~{b - start:.1f}] {t}")
            else:
                out.append(f"{no}{t}")
        return "\n".join(out)
    stat = {k2: sum(1 for r in picked if r[3] == k2) for k2 in ("line", "card", "suspect", "noise")}
    lists = {k2: [t for a, b, t, k in picked if k == k2] for k2 in ("line", "suspect")}
    times = [(a - start, b - start, t) for a, b, t, k in picked if k == "line"]
    times_susp = [(a - start, b - start, t) for a, b, t, k in picked if k == "suspect"]
    return (fmt("line", with_time=False), fmt("card"), fmt("suspect", "s"), stat, lists["line"], lists["suspect"],
            sorted(times + times_susp), times, times_susp)  # times/times_susp 与 sub_list/susp_list 同序对齐（v18 查表用）


def extract_audio(video, start, end, out_path, sample_rate, bitrate):
    if Path(out_path).exists() and Path(out_path).stat().st_size > 0:
        return out_path
    dur = max(0.5, float(end) - float(start))
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{float(start):.3f}", "-i", str(video),
           "-t", f"{dur:.3f}", "-vn", "-ac", "1", "-ar", str(sample_rate),
           "-c:a", "libmp3lame", "-b:a", bitrate, str(out_path)]
    subprocess.run(cmd, check=True)
    return out_path


def image_part(path, max_pixels=0):
    b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    part = {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
    # max_pixels 必须放在 content part 顶层（放进 image_url 里无效，已实测）；0＝不设＝现状不变
    if max_pixels:
        part["max_pixels"] = int(max_pixels)
    return part


def audio_part(path):
    b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    fmt = Path(path).suffix.lstrip(".").lower() or "mp3"
    return {"type": "input_audio", "input_audio": {"data": f"data:audio/{fmt};base64,{b64}", "format": fmt}}


def plog(sid, tag, msg=""):
    """窗级带时间戳日志：[HH:MM:SS][W04][TAG] …（问题必须能在 logs/<窗>.log 里一眼看到）"""
    print(f"{datetime.now().strftime('%H:%M:%S')} [{sid}][{tag}] {msg}", file=sys.stderr, flush=True)


def classify_failure(http=0, body="", finish=None, content_len=0, usage=None, closed=None, reasoning_len=0):
    """把一次失败调用归进决策树的一格。关键：C（思考端）与 D（输出端）报文完全相同，
    只能靠"正文有没有开始产出"区分——所以 content_len 是这棵树的咽喉字段。"""
    t = body or ""
    if any(m in t for m in ("data_inspection_failed", "DataInspectionFailed", "inappropriate content")):
        if ("Input image data" in t) or ("Input text data" in t) or re.search(r"Input \w+ data may contain", t):
            return "B_input_block"        # 输入端 → 二分定位违规帧后删除
        return "C_output_thinking" if not content_len else "D_output_content"   # 思考端 → 关思考；输出端 → 切分窗
    if ("Arrearage" in t) or ("overdue-payment" in t) or ("good standing" in t):
        return "AUTH_billing"             # 计费/权限，不是内容风控，别去剔帧
    if ("throttling.data_inspection" in t) or ("internal_error.data_inspection" in t) \
       or ("timeout.data_inspection" in t) or (http in (408, 429, 500, 502, 503, 504)):
        return "A_throttle"               # 审核服务限流/超时/不可用 → 退避重试
    if finish == "length":
        return "F_quota_length"           # 配额截断 → 提 max_tokens 或分段，不是审核
    if finish == "content_filter":
        return "D_output_content" if content_len else "C_output_thinking"
    # 无审核报文：区分"流被中途掐断"(未闭合/无usage 且思考已产出很多) vs "真·格式坏"(正常闭合却解析不了)
    _cut = (not usage) and (closed is False or finish is None)   # 审核掐流必无 usage 块；有 usage=已完成，不算掐流
    if _cut and reasoning_len >= 512:
        return "C_output_thinking"        # 输出侧审核静默掐流(报文没送达) → 关思考重试，别误判 E_format
    if not content_len:
        return "A_drop"                   # 无报文、无正文、无 usage → 掐流，可原样重发一次
    return "A_drop" if closed is False else "E_format"


def write_diag(path, **kw):
    """失败必须留档：同一窗多次失败按时间追加 history，并汇总进 responses/failures.jsonl 供攒样本/回归。"""
    if not path:
        return
    try:
        d = Path(path); d.parent.mkdir(parents=True, exist_ok=True)
        ev = dict(kw, at=datetime.now().isoformat(timespec="seconds"))
        old = {}
        if d.is_file():
            try: old = json.loads(d.read_text(encoding="utf-8"))
            except Exception: old = {}
        hist = list(old.get("history") or [])
        if old.get("stage"):
            hist.append({k: old.get(k) for k in ("at", "stage", "classify", "http", "content_len", "closed", "finish")})
        hist = (hist + [ev])[-20:]
        d.write_text(json.dumps(dict(ev, history=hist), ensure_ascii=False, indent=1), encoding="utf-8")
        with open(d.parent / "failures.jsonl", "a", encoding="utf-8") as fh:
            row = {k: ev.get(k) for k in ("at", "stage", "classify", "http", "content_len", "closed",
                                          "finish", "reasoning_chars", "err_chunk", "tail", "attempt", "model")}
            row["diag"] = d.name          # 不能用 dict|dict（3.9+ 语法，生产解释器是 3.8）
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


MIMO_MODEL = "mimo-v2.6-flash"


def mimo_request(api_key, body, content):
    """MiMo 开放平台请求适配：鉴权走 api-key 头，长度上限用 max_completion_tokens；
    内容部分不识别 DashScope 专用字段（max_pixels、音频 format），一并剥除。"""
    req_headers = {"api-key": api_key, "Content-Type": "application/json"}
    req_body = dict(body)
    req_body["max_completion_tokens"] = req_body.pop("max_tokens")
    req_body.pop("stream_options", None)
    req_body.pop("temperature", None)   # v2.6 深度思考下服务端固定取值，传了也无效
    req_body["messages"] = [dict(m) for m in body["messages"]]
    req_body["messages"][-1]["content"] = [
        {"type": "input_audio", "input_audio": {"data": part["input_audio"]["data"]}}
        if part["type"] == "input_audio" else
        {k: v for k, v in part.items() if k != "max_pixels"}
        for part in content
    ]
    return req_headers, req_body


def call_model(api_base, api_key, model, content, max_output_tokens, extra_payload=None, system_text="", diag_path=None):
    msgs = ([{"role": "system", "content": system_text}] if system_text else []) + [{"role": "user", "content": content}]
    body = {"model": model, "messages": msgs,
            "max_tokens": max_output_tokens, "temperature": 0, "stream": True,
            "stream_options": {"include_usage": True}}
    if extra_payload:
        body.update(extra_payload)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if os.environ.get("SP_DISABLE_INSPECTION") == "1":
        headers["X-DashScope-DataInspection"] = "disable"
    # 官方最佳实践：突发流量触发增速限流(Throttling.BurstRate)时，用请求头 X-DashScope-Wait-Timeout(秒) 让「服务端排队」，
    #   而不是客户端直接撞限流；配合读超时需 > 排队时间（见下 timeout）。对绝对 RPM/TPM 配额无效（那属容量问题）。
    try:
        wait_timeout = int(float(os.environ.get("SP_WAIT_TIMEOUT", "90")))
    except ValueError:
        wait_timeout = 90
    if wait_timeout > 0:
        headers["X-DashScope-Wait-Timeout"] = str(wait_timeout)
    if model == MIMO_MODEL:
        headers, body = mimo_request(api_key, body, content)
    url = api_base.rstrip("/") + "/chat/completions"
    max_attempts = int(os.environ.get("SP_MAX_ATTEMPTS", "1"))
    stream_silence = float(os.environ.get("SP_STREAM_SILENCE", "240"))
    total_hard_limit = float(os.environ.get("SP_TOTAL_HARD_LIMIT", "2400"))
    last_error = None
    for attempt in range(max_attempts):
        print(f"[model] attempt={attempt + 1} start", file=sys.stderr, flush=True)
        started = time.perf_counter()
        state = {"last_content": None, "abort": None, "done": False, "tail": [], "err_chunk": ""}
        resp = None

        def _stream_timeout_guard():   # 业内：流式「空闲/读超时」+「总截止时限」，非“看门狗”
            while not state["done"]:
                time.sleep(2)
                if state["done"] or state["abort"]:
                    return
                now = time.perf_counter()
                if now - started > total_hard_limit:
                    reason = f"超过总截止时限 {total_hard_limit:.0f}s"          # deadline / total timeout budget
                elif state["last_content"] is not None and now - state["last_content"] > stream_silence:
                    reason = f"流式空闲超时(无新 token) {stream_silence:.0f}s"   # idle / read timeout
                else:
                    continue
                state["abort"] = reason
                print(f"[model] 流式超时中断: {reason}", file=sys.stderr, flush=True)
                try:
                    if resp is not None:
                        resp.close()
                except Exception:
                    return

        try:
            resp = requests.post(url, headers=headers, json=body, timeout=(20, max(stream_silence + 60, wait_timeout + 30)), stream=True)
            if resp.status_code != 200:
                text = resp.text[:1200]
                resp.close()
                if resp.status_code in (429, 500, 502, 503, 504):
                    wait = int(min(2 ** attempt * 5, 120) * (0.6 + 0.8 * random.random()))  # 指数退避+抖动
                    print(f"[model] http={resp.status_code} retry in {wait}s (backoff+jitter)", file=sys.stderr, flush=True)
                    time.sleep(wait)
                    continue
                _cls = classify_failure(http=resp.status_code, body=text)
                write_diag(diag_path, stage="http_error", http=resp.status_code, classify=_cls,
                           body=text[:600], attempt=attempt + 1, model=model)
                plog("-", "FAIL", f"HTTP {resp.status_code}［{_cls}］{text[:180]}")
                raise RuntimeError(f"模型 HTTP {resp.status_code}［{_cls}］: {text[:400]}")
            threading.Thread(target=_stream_timeout_guard, daemon=True).start()
            # MiMo 等 OpenAI 兼容端点的 SSE 头是裸 text/event-stream（无 charset）。
            # requests 对无 charset 的 text 响应按 HTTP 规范回退 ISO-8859-1，中文会整段乱码。
            if not resp.encoding or "charset" not in (resp.headers.get("Content-Type") or "").lower():
                resp.encoding = "utf-8"
            parts, reasoning, usage, finish = [], [], {}, None
            for line in resp.iter_lines(decode_unicode=True):
                if state["abort"]:
                    raise requests.RequestException(f"流式超时中断（{state['abort']}）")   # 归入传输类→走退避重试
                if not line or not line.startswith("data:"):
                    continue
                state["last_content"] = time.perf_counter()
                state["tail"].append(line)
                del state["tail"][:-8]                    # 只留末 8 块，供失败归因
                if ("inappropriate" in line) or ("data_inspection" in line) or ('"error"' in line):
                    state["err_chunk"] = line[:400]        # 流式下审核错误常塞在 SSE body 里
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    rc = delta.get("reasoning_content")
                    if isinstance(rc, str):
                        reasoning.append(rc)
                    piece = delta.get("content")
                    if isinstance(piece, str):
                        parts.append(piece)
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
            state["done"] = True
            if state["abort"]:
                raise requests.RequestException(f"流式超时中断（{state['abort']}）")  # 归入传输类→退避+jitter 重试
            text = "".join(parts)
            elapsed = time.perf_counter() - started
            print(f"[model] attempt={attempt + 1} http=200 elapsed={elapsed:.1f}s "
                  f"reasoning_chars={len(''.join(reasoning))} usage={usage}", file=sys.stderr, flush=True)
            data = {"status": "completed" if finish == "stop" else "incomplete",
                    "output_text": text, "reasoning_text": "".join(reasoning),
                    "usage": {"input_tokens": usage.get("prompt_tokens"),
                              "input_tokens_details": usage.get("prompt_tokens_details"),
                              "output_tokens": usage.get("completion_tokens"),
                              "completion_tokens_details": usage.get("completion_tokens_details"),
                              "total_tokens": usage.get("total_tokens")},
                    "incomplete_details": None if finish == "stop" else {"reason": finish}}
            _rlen = len("".join(reasoning))
            if not text:
                _tail = " ⏎ ".join(x for x in state["tail"][-4:] if x)[:400]
                _cls = classify_failure(http=200, body=state["err_chunk"] or _tail, finish=finish,
                                        content_len=0, usage=usage, reasoning_len=_rlen)
                write_diag(diag_path, stage="empty_content", http=200, classify=_cls, finish=finish,
                           usage=usage, reasoning_chars=_rlen, err_chunk=state["err_chunk"][:400],
                           tail=_tail, attempt=attempt + 1, model=model)
                if _cls == "A_drop" and attempt + 1 < min(max_attempts, 2):
                    plog("-", "RETRY", "判为掐流（无审核报文）→ 退避 6s 后原样重发 1 次")
                    print("[model] 判为掐流（无审核报文）→ 退避后原样重发 1 次", file=sys.stderr, flush=True)
                    time.sleep(6)
                    continue
                plog("-", "FAIL", f"空正文［{_cls}］finish={finish} usage={bool(usage)} "
                                  f"reasoning={_rlen}字 错误块={state['err_chunk'][:120]}")
                raise RuntimeError(f"模型没有返回可见输出［{_cls}］（finish={finish} usage_keys={list(usage.keys())} "
                                   f"reasoning={_rlen}字"
                                   + (f" 错误块: {state['err_chunk'][:200]}" if state["err_chunk"] else "")
                                   + f" 末块: {_tail}）")
            return text, data
        except RuntimeError:
            state["done"] = True
            raise
        except requests.RequestException as exc:
            state["done"] = True
            last_error = exc
            if attempt + 1 < max_attempts:
                time.sleep(min(2 ** attempt * 5, 60) * (0.6 + 0.8 * random.random()))  # 指数退避+抖动，防惊群
    _cls = "A_drop"
    write_diag(diag_path, stage="transport", http=0, classify=_cls, body=str(last_error)[:400],
               attempt=max_attempts, model=model)
    plog("-", "FAIL", f"传输层失败［{_cls}］{str(last_error)[:160]}")
    raise RuntimeError(f"模型调用失败［{_cls}］: {last_error}")


RANGE_BARE = re.compile(r"(?<=\[)\s*(\d+)\s*[-~—–]+\s*(\d+)\s*(?=[,\]])|(?<=\[\s)(\d+\s*[-~—–]+\s*\d+)(?=\s*\])|(?<=[,\[])\s*(\d+\s*[-~—–]+\s*\d+)\s*(?=\])")

def repair_bare_ranges(t):
    """模型常把区间写成裸的 [1-3]（非法 JSON）→ 统一补引号成 ["1-3"]。"""
    return re.sub(r"(?<=[\[,])\s*(\d+\s*[-~—–]+\s*\d+)\s*(?=[,\]])", r' "\1"', t)


def repair_unescaped_quotes(t, max_fix=900):
    """按 json 报错位置逐个转义"字符串里未转义的英文引号"（模型常把台词内的引号直接写进去）。"""
    for _ in range(max_fix):
        try:
            json.loads(t)
            return t
        except json.JSONDecodeError as exc:
            # 261212 放宽：原来只认 3 种报错，遇到 "Expecting property name enclosed in double quotes"
            # 就 return None → W28 整窗报废（实测放宽后 79 次转义即可完整解析）。现在只有"开头就没内容"才放弃。
            if exc.msg == "Expecting value" and exc.pos == 0:
                return None
            i = exc.pos
            if i >= len(t):
                return None
            # 往前找最近的引号：把它转义掉（它是字符串内部的裸引号）；跳过已转义的，继续往前找
            j = t.rfind('"', max(0, i - 1600), i)
            while j > 0 and t[j - 1] == "\\":
                j = t.rfind('"', max(0, i - 1600), j)
            if j <= 0:
                return None
            cand = t[:j] + '\\' + t[j:]
            if cand == t:
                return None
            t = cand
    return None


def salvage_json(text):
    """从模型输出里取 JSON 对象：先修裸区间，再整体解析，其次剥围栏，再次截首个平衡大括号块。"""
    t = repair_bare_ranges(text.strip())
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, flags=re.S)
    if fence:
        t = fence.group(1).strip()
    for cand in (t, repair_bare_ranges(t), repair_unescaped_quotes(repair_bare_ranges(t))):
        if not isinstance(cand, str):
            continue
        try:
            return json.loads(cand)
        except Exception:
            pass
    start = t.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except Exception:
                        return None
    return None


def abs_t(marked_text, wstart):
    """把 marked 注释里的相对秒 t 重基为全片绝对秒（仅用于 combined 输出；单窗文件保持相对秒）。"""
    def rep(m):
        a, sep, b = float(m.group(1)), m.group(2), float(m.group(3))
        return "t=%.3f%s%.3f" % (a + wstart, sep, b + wstart)
    return re.sub(r"t=([\d.]+)([-~])([\d.]+)", rep, marked_text)


def render_marked(parsed):
    """带帧号/unit_id 注释的标注版：<!--frame_ids=首-尾-->（旧产物自动回落 shot_ids 标签）。"""
    out = []
    for line in parsed.get("lines") or []:
        if not isinstance(line, dict):
            continue
        lt = str(line.get("type") or "").strip().lower()
        _key, nums = ids_of(line)
        sfx = fmt_ids(expand_ids(nums))
        tt = line.get("t") if isinstance(line.get("t"), list) else None
        if lt == "scene":
            title = re.sub(r"^(场景|SCENE)[:：]\s*", "", str(line.get("title") or "").strip())
            if title:
                out.append(f"场景：{title}")
        elif lt == "dialogue":
            uid = str(line.get("unit_id") or "").strip()
            speaker = str(line.get("speaker") or "").strip() or "未知说话人"
            paren = str(line.get("paren") or "").strip()
            en = re.sub(r"\s+", " ", str(line.get("orig") or "")).strip()
            zh = str(line.get("zh") or "").strip()
            head = f"{speaker}({paren})" if paren else speaker
            body = f'"{en}"' + (f"（{zh}）" if zh else "")
            ref = line.get("sub_ref")
            extra = f" sub={ref}" if ref not in (None, "") else (" sub=0(audio)" if str(line.get("src", "")).lower() == "audio" else "")
            tlab = f"t={tt[0]}-{tt[1]}" if tt else "t=?"
            out.append(f"<!--unit_id={uid}{extra} {tlab}-->{head}: {body}")
        elif lt == "sound":
            text = re.sub(r"^\s*[【\[]?音效[】\]]?\s*", "", str(line.get("text") or "").strip())
            if text:
                tlab = f"t={tt[0]}-{tt[1]}" if tt and len(tt) >= 2 else "t=?"
                out.append(f"<!--{tlab}-->【音效】{text}")
        else:
            text = re.sub(r"^\s*▲\s*", "", str(line.get("text") or "").strip())
            if text:
                out.append(f"<!--frame_ids={sfx}-->▲ {text}")
    return "\n".join(out) + "\n"


def last_scene_title(parsed):
    t = ""
    for line in (parsed.get("lines") or []):
        if isinstance(line, dict) and str(line.get("type") or "").lower() == "scene":
            t = str(line.get("title") or "").strip()
    return re.sub(r"^(场景|SCENE)[:：]\s*", "", t)


def build_marked_combined(entries, ledger, carry_title=""):
    """entries=[(sid, marked_txt)] → 分场＋场号＋出场人物结算（对齐主线 build_scene_combined）。

    台词行统一盖全局连续序号 u（跨窗不重置）：unit_id 是窗内局部号（每窗从 101 起），
    不能判"原片块内是否漏抄"；u 才是全片台词的唯一顺序基准，供解说稿照抄与程序校验。"""
    names = [re.sub(r"\s*[（(]画外[)）]\s*$", "", n) for n in ledger]
    segs, cur_title, cur_body = [], [None], [[]]
    _u = [0]

    def _stamp_u(ln):
        bare = re.sub(r"^<!--[^>]*-->", "", ln)
        if bare.startswith("▲") or bare.startswith("【音效】") or bare.startswith("场景："):
            return ln
        m = re.match(r"^<!--(.*?)-->\s*(?P<b>.*)$", ln)
        if not m or ":" not in m.group("b")[:40]:
            return ln                        # 非台词行（无 说话人:）原样返回
        _u[0] += 1
        kv = m.group(1)
        if re.search(r"\bu=\d+", kv):
            kv = re.sub(r"\bu=\d+", "u=%d" % _u[0], kv, count=1)
        else:
            kv = ("u=%d %s" % (_u[0], kv.strip())).strip()   # u 置于行首，保住既有 t=…--> 解析器不受影响
        return "<!--" + kv.strip() + "-->" + ln.split("-->", 1)[1]

    def flush():
        if not cur_body[0] and not cur_title[0]:
            return
        cast = []
        for ln in cur_body[0]:
            bare = re.sub(r"^<!--[^>]*-->", "", ln)
            if bare.startswith("▲") or bare.startswith("【音效】"):
                plain = re.sub(r"[\u201c\u300c\u300e][^\u201d\u300d\u300f]*[\u201d\u300d\u300f]", "", bare)
                plain = re.sub(r'"[^"]*"', "", plain)
                for nm in names:
                    if nm and nm in plain and nm not in cast:
                        cast.append(nm)
            elif not bare.startswith("【"):
                m = re.match(r"^([^:：()（）]{1,40})[:：(（]", bare)
                if m:
                    nm = m.group(1).strip()
                    if nm and nm not in ("未知说话人",) and nm not in cast:
                        cast.append(nm)
        title = cur_title[0] or "（未标注）"
        segs.append("\n".join([f"{len(segs) + 1}.场景：{title}"] + ([f"出场人物：{'、'.join(cast)}"] if cast else []))
                    + "\n" + "\n".join(cur_body[0]))
        cur_title[0], cur_body[0] = None, []

    for _sid, txt in entries:
        for raw in txt.splitlines():
            ln = raw.rstrip()
            if not ln:
                continue
            bare = re.sub(r"^<!--[^>]*-->", "", ln)
            if bare.startswith("场景："):
                flush()
                cur_title[0] = bare[len("场景："):].strip()
            else:
                if cur_title[0] is None:
                    cur_title[0] = carry_title or "（延续上场）"
                cur_body[0].append(_stamp_u(ln))
    flush()
    return "\n\n".join(segs) + "\n"


def load_prev_seed(dir_path, wids):
    """从其它 run 的 raw_plot 目录取指定窗的成稿作前情种子（兼容 part_Wxx.json / Wxx.json）。"""""
    base = Path(dir_path); hist = []
    for wid in [w.strip() for w in wids.split(",") if w.strip()]:
        pj = None
        for cand in (base / "parsed" / f"{wid}.json", base / "parsed" / f"part_{wid}.json"):
            if cand.exists():
                pj = cand; break
        tj = None
        for cand in (base / "plot" / f"{wid}.txt", base / "plot" / f"raw_plot_{wid}.txt",
                     base / "plot_marked" / f"raw_plot_marked_{wid}.txt"):
            if cand.exists():
                tj = cand; break
        if pj is None or tj is None:
            print(f"[prev-from] 缺 {wid}：{base}", file=sys.stderr, flush=True)
            continue
        parsed = json.loads(pj.read_text(encoding="utf-8"))
        hist.append((wid, parsed, re.sub(r"^<!--[^>]*-->|^[ \t]*▲?[ \t]*", lambda m: "", tj.read_text(encoding="utf-8"))))
    return hist


def order_lines_by_time(lines, frame_secs):
    """剧本式行序兜底：按各行起点秒稳定排序（action 取首帧秒，dialogue/sound 取 t[0]，scene 贴到下一行之前）。"""
    def key_of(l):
        lt = str(l.get("type") or "").lower()
        if lt in ("dialogue", "sound") and isinstance(l.get("t"), list) and len(l.get("t")) >= 2:
            try: return float(l["t"][0])
            except Exception: pass
        fr = sorted(expand_ids(ids_of(l)[1]))
        if fr and frame_secs and fr[0] <= len(frame_secs):
            return frame_secs[fr[0] - 1]
        return None
    keys = [key_of(l) for l in lines]
    for i, l in enumerate(lines):
        if keys[i] is None:
            if str(l.get("type") or "").lower() == "scene":
                nxt = next((k for k in keys[i + 1:] if k is not None), None)
                prv = next((k for k in reversed(keys[:i]) if k is not None), None)
                keys[i] = (nxt - 0.01) if nxt is not None else ((prv + 0.01) if prv is not None else 0.0)
            else:
                prv = next((k for k in reversed(keys[:i]) if k is not None), None)
                keys[i] = prv if prv is not None else 0.0
    order = sorted(range(len(lines)), key=lambda i: (keys[i], i))
    return [lines[i] for i in order]




def backfill_dialogue_t(lines, sub_times):
    """v17m：dialogue 秒以 OCR 字幕时间为真源，程序按序对齐回填；
    清单外新增发言（无 OCR 匹配）保留模型自报 t。"""
    def toks(x): return set(re.findall(r"[a-z\u4e00-\u9fff]+", str(x).lower()))
    dl=[l for l in lines if isinstance(l,dict) and str(l.get("type") or "").lower()=="dialogue"]
    used=set(); ptr=0; n_ocr=n_model=n_inherit=n_none=0
    for l in dl:
        best=-1; bs=0.0
        for i in range(ptr, len(sub_times)):
            if i in used: continue
            a,b,txt = sub_times[i]
            x,y=toks(str(l.get("orig",""))+" "+str(l.get("zh",""))),toks(txt)
            if not x or not y: continue
            ov=len(x&y)/max(1,min(len(x),len(y)))
            if ov>bs: bs=ov; best=i
            if ov>=0.9: break
        if best>=0 and bs>=0.5:
            a,b,_=sub_times[best]
            l["t"]=[round(a,1),round(b,1)]; l["t_src"]="ocr"
            used.add(best); ptr=best+1; n_ocr+=1
        else:
            if l.get("t"): l["t_src"]="model"; n_model+=1
            else:
                prev=[o for o in dl[:dl.index(l)] if o.get("t") and o.get("t_src") in ("ocr","model")]
                if prev:
                    l["t"]=list(prev[-1]["t"]); l["t_src"]="inherit"; n_inherit+=1
                else: n_none+=1
    return n_ocr,n_model,n_inherit,n_none


def speech_onsets(audio_path):
    """发声起点表（silencedetect 本地测量，与 refine_vad_t 同参数）；失败返回 []。"""
    try:
        r = subprocess.run(["ffmpeg", "-v", "info", "-i", str(audio_path),
                            "-af", "silencedetect=noise=-35dB:d=0.22", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=120)
        starts = [float(m.group(1)) for m in re.finditer(r"silence_start: ([\d.]+)", r.stderr)]
        ends = [float(m.group(1)) for m in re.finditer(r"silence_end: ([\d.]+)", r.stderr)]
        onsets = []; prev = 0.0
        for a, b in zip(starts, ends):
            if a > prev + 0.12: onsets.append(prev)
            prev = b
        onsets.append(prev)
        return sorted(set(round(x, 2) for x in onsets))
    except Exception:
        return []


def snap_entry_times(times, onsets, pre=-0.3, post=2.5):
    """条目级吸附（v18）：字幕显示秒→发声秒，仅平移起、保持时长；无可信 onset 保持原值。
    入参 times=[(a,b,text)]（窗相对），返回 [(a2,b2,text,snapped)]。"""
    out = []
    for a, b, t in times:
        a2, flag = float(a), False
        if onsets:
            cand = [x for x in onsets if a + pre <= x <= a + post]
            if cand:
                v = min(cand, key=lambda x: abs(x - a))
                if abs(v - a) >= 0.05:
                    a2, flag = round(v, 1), True
        b2 = round(max(a2 + 0.1, float(b) + (a2 - float(a))), 1)
        out.append((a2, b2, t, flag))
    return out


def _v18_sq(x):
    import unicodedata as _ud
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]', '', _ud.normalize('NFKC', str(x)).lower())

def _v18_claim_ok(l, entry):
    e = _v18_sq(entry)
    for t in (_v18_sq(l.get("orig") or ""), _v18_sq(l.get("zh") or "")):
        if t and t in e:
            return True
    ws = re.findall(r'[a-z0-9]+', str(l.get("orig") or "").lower())
    if len(ws) >= 3:
        ew = set(re.findall(r'[a-z0-9]+', str(entry).lower()))
        if sum(1 for w in ws if w in ew) / len(ws) >= 0.85:
            return True
    ch = set(_v18_sq(l.get("zh") or ""))
    if ch and sum(1 for c in ch if c in e) / len(ch) >= 0.8:
        return True
    return False

def verify_subs_claims(lines, sub_list, susp_list):
    """验票：subs[k]=n 是声明"本行抄自第n条"——逐格核对 行文字⊆条目文字。
    不过→在未认领条目里找真主（单调优先，±8内）→找到=重锚，找不到=降级内插+待审。"""
    st = {"claims": 0, "fails": 0, "reanchored": 0, "demoted": 0}
    used = set()
    for l in lines:
        if isinstance(l, dict) and l.get("type") == "dialogue" and l.get("sub") is not None:
            sv = str(l["sub"])
            if not sv.startswith("s"):
                try: used.add(int(sv))
                except ValueError: pass
    prev = 0
    for l in lines:
        if not (isinstance(l, dict) and l.get("type") == "dialogue"): continue
        sv = str(l.get("sub") or "")
        if not sv or sv.startswith("s"): continue
        try: n = int(sv)
        except ValueError: continue
        if not (1 <= n <= len(sub_list)): continue
        st["claims"] += 1
        if _v18_claim_ok(l, sub_list[n - 1]):
            prev = max(prev, n)
            continue
        st["fails"] += 1
        best = None
        for cand in range(max(1, prev + 1), min(len(sub_list), n + 8) + 1):
            if cand in used: continue
            if _v18_claim_ok(l, sub_list[cand - 1]):
                best = cand
                break
        if best is None:
            for cand in range(max(1, n - 8), min(len(sub_list), n + 8) + 1):
                if cand in used or cand < prev + 1: continue
                if _v18_claim_ok(l, sub_list[cand - 1]):
                    best = cand
                    break
        if best is not None:
            used.discard(n); used.add(best)
            l["sub"] = str(best)
            l["sub_fix"] = "reanchored:%s→%s" % (n, best)
            st["reanchored"] += 1
            prev = max(prev, best)
        else:
            l.pop("sub", None)
            l["sub_fix"] = "demoted:%s" % n
            used.discard(n)
            st["demoted"] += 1
    return st


def dash_split_parts(zh, en, m):
    """按破折号把合并格文字切成 m 份（切不开则整句共享）。"""
    def sp(x, pat):
        return [q.strip() for q in re.split(pat, str(x).strip()) if q.strip()]
    ep = sp(en, r'\s*[-－—]+\s+') or [str(en).strip()]
    zp = sp(zh, r'[-－—]+') or [str(zh).strip()]
    def fit(parts, full):
        if len(parts) == m: return parts
        if len(parts) > m:
            tail = parts[m-1:]
            joined = " ".join(tail) if all(any(c.isascii() and c.isalpha() for c in t) for t in tail) else "".join(tail)
            return parts[:m-1] + [joined]
        return (parts * m)[:m-1] + [str(full).strip()]
    return fit(zp, zh), fit(ep, en)


def verify_placement(lines, sub_list, snapped_line, frame_secs, margin=5.0):
    """第三层验票（位置质证）：行的摆放区间必须容纳所报号条目的发声秒；同文歧义亮灯。"""
    st = {"checked": 0, "swapped": 0, "offbracket": 0, "ambiguous": 0}
    claimed = set()
    for l in lines:
        if isinstance(l, dict) and l.get("type") == "dialogue" and l.get("sub_ref") is not None:
            r = str(l["sub_ref"])
            if not r.startswith("s"):
                try: claimed.add(int(r))
                except ValueError: pass
    def bracket(i):
        lo = hi = None
        for j in range(i - 1, -1, -1):
            lj = lines[j]
            if isinstance(lj, dict) and lj.get("type") == "action":
                fr = sorted(expand_ids(ids_of(lj)[1]))
                if fr and frame_secs:
                    lo = frame_secs[min(fr[-1], len(frame_secs)) - 1]; break
        for j in range(i + 1, len(lines)):
            lj = lines[j]
            if isinstance(lj, dict) and lj.get("type") == "action":
                fr = sorted(expand_ids(ids_of(lj)[1]))
                if fr and frame_secs:
                    hi = frame_secs[min(fr[0], len(frame_secs)) - 1]; break
        return lo, hi
    for i, l in enumerate(lines):
        if not (isinstance(l, dict) and l.get("type") == "dialogue"): continue
        ref = l.get("sub_ref")
        if ref is None or str(ref).startswith("s"): continue
        try: n = int(ref)
        except ValueError: continue
        if not (1 <= n <= len(snapped_line)): continue
        st["checked"] += 1
        lo, hi = bracket(i)
        if lo is None and hi is None: continue
        def inb(x): return (lo is None or x >= lo - margin) and (hi is None or x <= hi + margin)
        a_cur = snapped_line[n - 1][0]
        alts = []
        for m2 in range(1, len(snapped_line) + 1):
            if m2 == n or m2 in claimed: continue
            if not inb(snapped_line[m2 - 1][0]): continue
            if _v18_claim_ok(l, sub_list[m2 - 1]): alts.append(m2)
        if inb(a_cur):
            if alts:
                l["sub_fix"] = "placement_ambiguous:%d(alt:%s)" % (n, ",".join(map(str, alts)))
                st["ambiguous"] += 1
            continue
        if alts:
            m2 = alts[0]
            claimed.discard(n); claimed.add(m2)
            l["sub_ref"] = m2; l["sub"] = str(m2)
            a2, b2 = snapped_line[m2 - 1][0], snapped_line[m2 - 1][1]
            l["t"] = [a2, max(b2, a2 + 0.1)]; l["t_src"] = "sub"
            l["sub_fix"] = "placement:%d→%d" % (n, m2)
            st["swapped"] += 1
        else:
            l["sub_fix"] = "placement_offbracket:%d" % n
            st["offbracket"] += 1
    return st


def overwrite_text_from_subs(lines, sub_list, susp_list):
    """覆盖步（方案A）：en := 条目原文（字节级真值）；zh 一律保留模型写法，不再覆盖。
    同号多行按破折号切 en；切不开则整组保留模型 en（绝不共享全文，杜绝 zh/en 重复行）。"""
    st = {"overwritten": 0, "shared_split": 0, "kept_model": 0, "kept_shared": 0}
    groups = {}
    for l in lines:
        if isinstance(l, dict) and l.get("type") == "dialogue":
            if l.get("derived") == "split":     # 拆分行文本是"台词半"，不能被整行原文覆盖回去
                st["kept_split"] = st.get("kept_split", 0) + 1; continue
            if l.get("sub_ref") is None:
                st["kept_model"] += 1; continue
            groups.setdefault(str(l["sub_ref"]), []).append(l)
    def split_en(en, m):
        ep = [q.strip() for q in re.split(r'\s*[-－—]+\s+', str(en).strip()) if q.strip()]
        return ep if len(ep) == m else None
    for key, rows in groups.items():
        if key.startswith("s"):
            try: idx = int(key[1:]) - 1
            except ValueError: continue
            if not (0 <= idx < len(susp_list)): continue
            _zh, en = split_sub(susp_list[idx])
        else:
            try: idx = int(key) - 1
            except ValueError: continue
            if not (0 <= idx < len(sub_list)): continue
            _zh, en = split_sub(sub_list[idx])
        if not str(en).strip():
            st["kept_shared"] += len(rows); continue
        if len(rows) == 1:
            rows[0]["orig"], rows[0]["text_src"] = str(en).strip(), "srt_en"
            st["overwritten"] += 1
        else:
            ep = split_en(en, len(rows))
            if ep is None:
                st["kept_shared"] += len(rows)
            else:
                for l, ej in zip(rows, ep):
                    l["orig"], l["text_src"] = ej, "srt_en"
                st["overwritten"] += len(rows); st["shared_split"] += 1
    return st


def _sub_norm(t):
    import unicodedata
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", str(t or ""))).lower()


def _entry_text(sv, sub_list, susp_list):
    m = re.match(r"^(s?)(\d{1,4})$", str(sv or "").strip().lower())
    if not m:
        return ""
    i = int(m.group(2)) - 1
    src = susp_list if m.group(1) else sub_list
    return src[i] if 0 <= i < len(src or []) else ""


def _sub_match(row, entry):
    """行文本 ↔ 清单条目 是否同一句。允许：互相包含、条目半句命中、双字重合≥0.6。"""
    r = _sub_norm(str(row.get("orig") or "") + str(row.get("zh") or "") + str(row.get("text") or ""))
    e = _sub_norm(entry)
    if not r or not e:
        return False
    if e in r or r in e:
        return True
    h = len(e) // 2
    if h >= 4 and (e[:h] in r or e[-h:] in r):
        return True
    A = set(e[i:i + 2] for i in range(len(e) - 1))
    B = set(r[i:i + 2] for i in range(len(r) - 1))
    return bool(A) and len(A & B) / len(A) >= 0.6


def absorb_subs_array(parsed, n_line_total, n_susp_total, sub_list=None, susp_list=None):
    """v18c subs 末尾报号：数组落到 dialogue 行的 sub 字段（感知落定后才报号，不干扰 speaker）。

    261213 改为**内容驱动对齐**：旧实现是 `zip(rows, subs)` 纯按位置绑号，一旦模型
    跳过清单行（分桶为 cards/noises）或拆行/多报号，`len(subs) != len(rows)`，
    从错位点起**整体串位**（p006 W06 实测：37 行 / 40 号 → 仅 15 行对得上，22 行被票1 丢号后
    退化成内插假时间）。新实现按行序单调游标，在号池里找**文字能对上**的最早号绑定；
    找不到号的行再退回位置兜底（只在号未被消费且合法时），保证不比旧版差。
    """
    subs = parsed.pop("subs", None) if isinstance(parsed, dict) else None
    rows = [l for l in parsed.get("lines", []) if isinstance(l, dict) and str(l.get("type") or "").lower() == "dialogue"]
    stats = {"subs_present": isinstance(subs, list),
             "len_diff": (len(subs) - len(rows)) if isinstance(subs, list) else None,
             "dropped": 0, "by_content": 0, "by_pos": 0, "unbound": 0}
    if not isinstance(subs, list):
        return stats
    pool = [str(v).strip().lower() if v is not None else "" for v in subs]
    ok = lambda sv: bool(re.match(r"^(s?)(\d{1,4})$", sv or "")) and \
        (1 <= int(re.match(r"^(s?)(\d{1,4})$", sv).group(2)) <= (n_susp_total if sv.startswith("s") else n_line_total))
    if not (sub_list or susp_list):                      # 老调用方/无字幕：保持旧的位置行为
        for l, sv in zip(rows, pool):
            if not sv or sv in ("none", "null", "0", "-1"):
                continue
            if ok(sv):
                l["sub"] = sv
            else:
                stats["dropped"] += 1
        return stats
    used = [False] * len(pool)
    cur = 0
    for ri, l in enumerate(rows):
        hit = None
        for j in range(cur, min(cur + 12, len(pool))):   # 单调游标，最多向后看 12 格
            if used[j] or not ok(pool[j]):
                continue
            if _sub_match(l, _entry_text(pool[j], sub_list, susp_list)):
                hit = j
                break
        if hit is not None:
            used[hit] = True
            l["sub"] = pool[hit]
            cur = hit + 1
            stats["by_content"] += 1
            continue
        i = ri                                           # 位置兜底（不消费已用号）
        if i < len(pool) and ok(pool[i]) and not used[i]:
            used[i] = True
            l["sub"] = pool[i]
            stats["by_pos"] += 1
        else:
            stats["unbound"] += 1
    return stats


def pop_void_rows(lines):
    """void 记账行摘除 → (剩余行, 台账[{sub,why}])。"""
    keep, voids = [], []
    for l in lines:
        if isinstance(l, dict) and str(l.get("type") or "").lower() == "void":
            voids.append({"sub": str(l.get("sub") or "").strip(),
                          "why": str(l.get("why") or "").strip()[:12]})
            continue
        keep.append(l)
    return keep, voids


def attach_sub_times(lines, snapped_line, snapped_susp):
    """v18 报号发秒：sub_ref 查表；同号 m 行按区间均分；无号行保自报秒，无秒按邻行内插。"""
    st = {"sub": 0, "split": 0, "interp": 0, "model": 0, "mono_warn": 0}
    groups = {}
    for i, l in enumerate(lines):
        if isinstance(l, dict) and str(l.get("type")) == "dialogue" and l.get("sub_ref") is not None:
            groups.setdefault(str(l["sub_ref"]), []).append(i)
    for key, idxs in groups.items():
        susp = key.startswith("s")
        table = snapped_susp if susp else snapped_line
        try: n = int(key[1:] if susp else key)
        except ValueError: continue
        if not (1 <= n <= len(table)): continue
        a, b = table[n - 1][0], table[n - 1][1]
        m = len(idxs)
        for j, i in enumerate(idxs):
            if m == 1:
                lo, hi = a, b
            else:
                w = (b - a) / m
                lo, hi = round(a + j * w, 1), round(a + (j + 1) * w, 1)
            lines[i]["t"] = [lo, max(hi, lo + 0.1)]
            lines[i]["t_src"] = "sub"
            st["sub"] += 1
            if m > 1: st["split"] += 1
    prev = -1
    for l in lines:
        if isinstance(l, dict) and str(l.get("type")) == "dialogue" and l.get("sub_ref") is not None:
            k = str(l["sub_ref"])
            if k.startswith("s"): continue
            try: v = int(k)
            except ValueError: continue
            if v < prev: st["mono_warn"] += 1
            prev = max(prev, v)
    for i, l in enumerate(lines):
        if not (isinstance(l, dict) and str(l.get("type")) == "dialogue"): continue
        if l.get("sub_ref") is not None: continue
        if l.get("t"):
            l["t_src"] = "model"; st["model"] += 1; continue
        lo = hi = None; gl = gr = 0
        for j in range(i - 1, -1, -1):
            lj = lines[j]
            if isinstance(lj, dict) and str(lj.get("type")) == "dialogue" and lj.get("t"):
                lo = float(lj["t"][1]); gl = i - j; break
        for j in range(i + 1, len(lines)):
            lj = lines[j]
            if isinstance(lj, dict) and str(lj.get("type")) == "dialogue" and lj.get("t"):
                hi = float(lj["t"][0]); gr = j - i; break
        if lo is None and hi is None: l["t"] = [0.0, 1.0]
        elif lo is None: l["t"] = [round(max(0.0, hi - 3.0), 1), round(max(0.1, hi - 1.5), 1)]
        elif hi is None: l["t"] = [round(lo + 0.5, 1), round(lo + 2.0, 1)]
        else:
            x = round(lo + (hi - lo) * gl / max(1, gl + gr), 1)
            l["t"] = [x, round(max(x + 0.2, min(x + 1.5, hi - 0.1)), 1)]
        l["t_src"] = "interp"; st["interp"] += 1
    return st


def subs_ledger(lines, voids, n_total):
    """序号守恒账本（台词桶；疑读 s 号不入账）。claimed+voided+missing=N。"""
    claimed = set()
    for l in lines:
        if isinstance(l, dict) and str(l.get("type")) == "dialogue" and l.get("sub_ref") is not None:
            k = str(l["sub_ref"])
            if not k.startswith("s"):
                try: claimed.add(int(k))
                except ValueError: pass
    voided = set()
    for v in voids:
        s0 = str(v.get("sub") or "")
        if s0.isdigit(): voided.add(int(s0))
    missing = [i for i in range(1, n_total + 1) if i not in claimed and i not in voided]
    return {"claimed": sorted(claimed), "voided": sorted(voided), "missing": missing, "total": n_total}


def insert_missing_subs(lines, missing, snapped_line, sub_lines):
    """缺号机械补挂：文字=清单原文、时间=查表、说话人=待审。连续缺号≥5→红灯不补（疑似截断，整窗重跑）。"""
    ins = []
    if not missing: return ins, False
    run = 1; red = False
    for x, y in zip(missing, missing[1:]):
        run = run + 1 if y == x + 1 else 1
        if run >= 5: red = True
    if red: return ins, True
    for n in missing:
        if not (1 <= n <= len(sub_lines)): continue
        zh, en = split_sub(sub_lines[n - 1])
        a, b = snapped_line[n - 1][0], snapped_line[n - 1][1]
        row = {"type": "dialogue", "unit_id": "a%02d" % n, "speaker": "未知说话人",
               "orig": en, "zh": zh, "t": [a, max(b, a + 0.1)], "t_src": "auto", "sub_ref": n, "auto": True}
        pos = 0
        for i, l in enumerate(lines):
            if isinstance(l, dict) and str(l.get("type")) == "dialogue" and l.get("sub_ref") is not None:
                k = str(l["sub_ref"])
                if k.startswith("s"): continue
                try:
                    if int(k) < n: pos = i + 1
                except ValueError: pass
        lines.insert(pos, row)
        ins.append(n)
    return ins, False


def refine_vad_t(lines, audio_path, win=2.5):
    """v17m·VAD精修：台词起秒吸附到 [t0-0.3, t0+win] 内最近的语音起点（silencedetect 本地测量）。
    命中则平移整段区间保持时长，t_src=vad；失败/无锚则原样保留（ocr/inherit）。"""
    try:
        r=subprocess.run(["ffmpeg","-v","info","-i",str(audio_path),
                          "-af","silencedetect=noise=-35dB:d=0.22","-f","null","-"],
                         capture_output=True,text=True,timeout=120)
        starts=[float(m.group(1)) for m in re.finditer(r"silence_start: ([\d.]+)",r.stderr)]
        ends=[float(m.group(1)) for m in re.finditer(r"silence_end: ([\d.]+)",r.stderr)]
        onsets=[]; prev=0.0
        for a,b in zip(starts,ends):
            if a>prev+0.12: onsets.append(prev)
            prev=b
        onsets.append(prev)
        onsets=sorted(set(round(x,2) for x in onsets))
        if not onsets: return 0,0
    except Exception:
        return 0,0
    hit=tot=0
    for l in lines:
        if not isinstance(l,dict) or str(l.get("type") or "").lower()!="dialogue": continue
        if not l.get("t") or l.get("t_src")=="model": continue
        tot+=1
        t0=float(l["t"][0])
        cand=[x for x in onsets if t0-0.3<=x<=t0+win]
        if not cand: continue
        v=min(cand,key=lambda x:abs(x-t0))
        if abs(v-t0)<0.05: continue
        delta=v-t0
        l["t"]=[round(v,1),round(float(l["t"][1])+delta,1)]
        l["t_src"]="vad"; hit+=1
    return hit,tot


def drop_foreign_dialogue(lines, srt_entries, wstart, wend):
    """闸B 跨窗余音重复：回填后仍无 t 的 dialogue 行，拿文本对全局字幕匹配；
    命中行起始秒落在本窗外 → 判跨窗重复，删除并返回记录；否则保留（无锚待查）。"""
    def toks(x): return set(re.findall(r"[a-z\u4e00-\u9fff]+", str(x).lower()))
    kill_ids=[]; record=[]
    for i,l in enumerate(lines):
        if not isinstance(l,dict) or str(l.get("type") or "").lower()!="dialogue": continue
        if l.get("t"): continue
        x=toks(str(l.get("orig",""))+" "+str(l.get("zh","")))
        if not x: continue
        best=None;bs=0.0
        for a,b,t in srt_entries:
            y=toks(t)
            if not y: continue
            ov=len(x&y)/max(1,min(len(x),len(y)))
            if ov>bs: bs=ov;best=a
        if bs>=0.5 and best is not None and not (wstart<=best<wend):
            kill_ids.append(i); record.append({"orig":str(l.get("orig"))[:48],"srt_start":round(best,1),"window":[round(wstart,1),round(wend,1)]})
    if kill_ids:
        lines[:] = [l for j,l in enumerate(lines) if j not in set(kill_ids)]
    return record


def drop_frameless_actions(lines):
    """闸C 零帧 action 行：无定位的行对下游是纯噪声，删除并记录（覆盖由带帧行保证）。"""
    kill=[]
    for i,l in enumerate(lines):
        if isinstance(l,dict) and str(l.get("type") or "").lower()=="action" and not expand_ids(ids_of(l)[1]):
            kill.append(i)
    rec=[{"text":str(lines[i].get("text"))[:48]} for i in kill]
    if kill:
        lines[:] = [l for j,l in enumerate(lines) if j not in set(kill)]
    return rec


def normalize_edges(lines, shot_of):
    """孤立边缘帧归位：某行在某镜头内只占1帧且该镜头其余帧由另一行整体持有 → 该帧归还 owning 行。"""
    acts=[l for l in lines if isinstance(l,dict) and str(l.get("type") or "").lower()=="action"]
    moves=[]
    for l in acts:
        fr=sorted(expand_ids(ids_of(l)[1]))
        if len(fr)<2: continue
        for pos in (0,-1):
            f=fr[pos]
            s_=shot_of.get(f)
            if s_ is None: continue
            if sum(1 for x in fr if shot_of.get(x)==s_)!=1: continue
            others=[o for o in acts if o is not l and any(shot_of.get(x)==s_ for x in expand_ids(ids_of(o)[1]))]
            if len(others)!=1: continue
            of=sorted(expand_ids(ids_of(others[0])[1]))
            newc=sorted(set(fr)-{f})
            if not newc: continue
            others[0]["frame_ids"]=compress_ids(sorted(set(of)|{f}))
            l["frame_ids"]=compress_ids(newc)
            moves.append(f)
            fr=newc
    return moves


def normalize_times(lines, frame_secs, win_len):
    """v17l 双轨归一：dialogue/sound 以秒 t 为准（缺 t 由 frame_ids 换算）；action 以帧为准（缺帧由 t 换算）。返回告警列表。"""
    import bisect
    warns = []
    def ids_to_t(ids):
        fr = sorted(expand_ids(ids))
        if not fr or not frame_secs: return None
        a = frame_secs[min(fr[0], len(frame_secs)) - 1]
        b = frame_secs[min(fr[-1], len(frame_secs)) - 1]
        return [round(a, 1), round(max(b, a + 0.1), 1)]
    def t_to_ids(t):
        try:
            a, b = float(t[0]), float(t[1])
        except Exception:
            return None
        if b < a: a, b = b, a
        fr = [i + 1 for i, x in enumerate(frame_secs) if a - 0.5 <= x <= b + 0.5]
        if not fr:
            k = min(range(len(frame_secs)), key=lambda i: abs(frame_secs[i] - (a + b) / 2)) + 1
            fr = [k]
        return compress_ids(fr)
    for l in lines:
        if not isinstance(l, dict): continue
        lt = str(l.get("type") or "").lower()
        tt = l.get("t") if isinstance(l.get("t"), list) and len(l.get("t")) >= 2 else None
        if lt in ("dialogue", "sound"):
            if tt is None:
                d = ids_to_t(ids_of(l)[1])
                if d:
                    l["t"] = d; warns.append(f"{lt} {str(l.get('orig') or l.get('text'))[:30]}: 模型未报秒，由帧号换算 t={d}")
            # v17m：dialogue 无 t 无帧属正常（时间由 backfill_dialogue_t 回填），不告警
        elif lt == "action":
            if not expand_ids(ids_of(l)[1]):
                d = t_to_ids(tt) if tt else None
                if d:
                    l["frame_ids"] = d; warns.append(f"action {str(l.get('text'))[:30]}: 模型未报帧，由秒换算 frame_ids={d}")
    return warns


def ids_of(line):
    """行内帧号字段：新口径 frame_ids，兼容旧产物 shot_ids。"""
    key = "frame_ids" if "frame_ids" in line else "shot_ids"
    return key, line.get(key) or []


def expand_ids(vals):
    """[4, "9-12", "13", "15-17,19"] → {4,9,...,19}；裸字符串 "9-12" 同样接受（模型偶尔不写数组）"""
    if isinstance(vals, (str, int)):
        vals = [vals]
    out = set()
    for v in vals or []:
        for part in re.split(r"[,;，]", str(v)):
            part = part.strip()
            if not part:
                continue
            m = re.fullmatch(r"(\d+)\s*[-~—–]+\s*(\d+)", part)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                out.update(range(min(a, b), max(a, b) + 1))
            elif part.isdigit():
                out.add(int(part))
    return out


def compress_ids(nums):
    """{4,9,10,11,12} → [4, '9-12']（连续段折成首-尾，单帧写整数）"""
    seq = sorted(n for n in nums if isinstance(n, int))
    out, i = [], 0
    while i < len(seq):
        j = i
        while j + 1 < len(seq) and seq[j + 1] == seq[j] + 1:
            j += 1
        out.append(seq[i] if j == i else f"{seq[i]}-{seq[j]}")
        i = j + 1
    return out


def fmt_ids(nums):
    return ",".join(str(x) for x in compress_ids(nums)) if nums else "uncertain"


def render_script(parsed):
    """JSON → 可读剧本文本（与主线 plot 版式一致：场景：行 / ▲ 动作行 / 说话人: "orig"（zh））。"""
    out = []
    for line in parsed.get("lines") or []:
        if not isinstance(line, dict):
            continue
        lt = str(line.get("type") or "").strip().lower()
        if lt == "scene":
            title = str(line.get("title") or "").strip()
            title = re.sub(r"^(场景|SCENE)[:：]\s*", "", title)
            if title:
                out.append(f"场景：{title}")
        elif lt == "dialogue":
            speaker = str(line.get("speaker") or "").strip() or "未知说话人"
            paren = str(line.get("paren") or "").strip()
            en = re.sub(r"\s+", " ", str(line.get("orig") or "")).strip()
            zh = str(line.get("zh") or "").strip()
            head = f"{speaker}({paren})" if paren else speaker
            body = f'"{en}"'
            out.append(f"{head}: {body}（{zh}）" if zh else f"{head}: {body}")
        elif lt == "sound":
            text = re.sub(r"^\s*[【\[]?音效[】\]]?\s*", "", str(line.get("text") or "").strip())
            if text:
                out.append(f"【音效】{text}")
        else:
            text = re.sub(r"^\s*▲\s*", "", str(line.get("text") or "").strip())
            if text:
                out.append(f"▲ {text}")
    return "\n".join(out) + "\n"


def collect_names(parsed):
    names = []
    for line in parsed.get("lines") or []:
        if not isinstance(line, dict):
            continue
        nm = str(line.get("speaker") or "").strip()
        base = re.sub(r"\s*[（(](画外|OFF|off)[)）]\s*$", "", nm).strip()
        if base and base != "未知说话人" and base not in names:
            names.append(base)
    return names


def build_prev_block(history, max_chars=5200):
    """history=[(sid, parsed, plot_text)]；返回前情文本（最近一窗成稿＋累计称呼）。"""
    if not history:
        return ""
    sid, parsed, plot = history[-1]
    tail = plot.strip()
    if len(tail) > max_chars:
        tail = "…（前文略）…\n" + tail[-max_chars:]
    names = []
    for _sid, _p, _t in history:
        for nm in collect_names(_p):
            if nm not in names:
                names.append(nm)
    last_scene = ""
    for line in (parsed.get("lines") or []):
        if isinstance(line, dict) and str(line.get("type") or "").lower() == "scene":
            last_scene = str(line.get("title") or "").strip()
    return "\n".join(["【前情（此前窗口的成稿，仅用于场次承接与称呼一致，不属于本段视频，不得据其补写本段画面或台词）】",
                      f"上一窗口＝{sid}；其最后一个场名：{last_scene or '（无）'}（本段帧号自 1 重排，与前段帧号无关）",
                      tail,
                      "【本场已用称呼（累计档案，同一人禁止另立新称）】" + "、".join(names)])


def thinking_options(args):
    if getattr(args, "model", "") == MIMO_MODEL:
        return {"thinking": {"type": "disabled" if args.no_thinking else "enabled"}}
    if getattr(args, "no_thinking", False):
        return {"enable_thinking": False}
    if getattr(args, "reasoning_effort", None):
        return {"reasoning_effort": args.reasoning_effort}
    if args.thinking_budget > 0:
        return {"enable_thinking": True, "thinking_budget": args.thinking_budget}
    return {}


def run(args):
    video = Path(args.video)
    if not video.exists():
        raise RuntimeError(f"视频不存在: {video}")
    args.prompt = args.prompt if Path(args.prompt).is_absolute() else str(Path(__file__).resolve().parent / args.prompt)
    out_dir = Path(args.output_dir)
    for sub in ("audio", "responses", "raw_model", "parsed", "plot", "plot_marked", "coverage", "combined", "logs"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)

    blocked_map, blocked_srcs = load_blocked_frames(getattr(args, "blocked_frames", ""), out_dir)
    blocked_frames = set(blocked_map)
    if blocked_frames:
        _pr = {}
        for _v in blocked_map.values():
            _pr[_v] = _pr.get(_v, 0) + 1
        print(f"{datetime.now().strftime('%H:%M:%S')} [风控] 输入侧黑名单 {len(blocked_frames)} 帧"
              f"（probe {_pr.get('probe',0)}/人工 {_pr.get('manual',0)}）"
              f" ← {' + '.join(x.name for x in blocked_srcs)}（只剔帧，不重切窗）", file=sys.stderr, flush=True)

    prompt_text = load_prompt_text(args.prompt)
    role_text = load_role_table(args.role_reference)
    # ── 前缀缓存 R1（261209 实测采纳）：跨窗逐字节相同的「规则＋角色表」走 system，本窗可变块走 user。
    #    依据：百炼 omni 只支持隐式缓存（命中率不确定、≥1024 token 仅为必要条件）；实测同为 150 图＋音频的
    #    跨窗请求，固定块放 user 时 125 个历史样本最大只有 1792 token；放 system 时出现 8960（小载荷稳定）
    #    与 17920（现状载荷）量级的命中。放法也符合官方建议「不同素材问同一问题 → 文本在前」。
    sys_fixed = prompt_text
    if role_text:
        sys_fixed += "\n\n【角色表（候选姓名与关系先验，不是当前画面事实；人名一律用表内中文名列，见规则1译名优先级）】\n" + role_text + "\n"
    if role_text:
        print(f"[角色表] {args.role_reference}（{len(role_text)} 字，注入每窗）", file=sys.stderr, flush=True)
    plot_text = ""
    if getattr(args, "plot", "") and Path(args.plot).exists():
        try: plot_text = Path(args.plot).read_text(encoding="utf-8", errors="replace").strip()
        except Exception: plot_text = ""
    if plot_text:
        sys_fixed += ("\n\n【剧情介绍（全片故事骨架，仅供理解人物/年代/当前段落位置，不是当前画面事实）】\n"
                      + plot_text +
                      "\n——正文一律以本窗画面与字幕为准，不得把未在本段出现的后续或前情写进 action/dialogue，不得剧透。\n")
        print(f"[剧情] {args.plot}（{len(plot_text)} 字，注入每窗）", file=sys.stderr, flush=True)
    srt_entries = load_srt(args.ocr_srt) if args.ocr_srt else []
    credit_start = None
    if srt_entries:
        c = credits_from(srt_entries)
        credit_start = None if c == float("inf") else c
        _film_end = max([float(x.get("endSeconds") or 0) for x in
                         (json.loads(Path(args.scenes).read_text(encoding="utf-8")).get("sceneSegments") or [{}])] or [0])
        _srt_end = max([b for _a, b, _t in srt_entries] or [0])
        _cov = (_srt_end / _film_end * 100) if _film_end else 0
        print(f"[srt] {args.ocr_srt} 共 {len(srt_entries)} 行｜覆盖到 {int(_srt_end)}s/约 {int(_film_end)}s（{_cov:.0f}%）"
              + ("｜⚠ 字幕不完整" if _cov and _cov < 90 else "")
              + f"｜片尾起点 {('%.1fs' % credit_start) if credit_start else '未检出'}",
              file=sys.stderr, flush=True)
    api_key = os.environ.get(args.api_key_env) or ""
    if not api_key and not getattr(args, "reprocess", False):
        raise RuntimeError(f"缺少环境变量 {args.api_key_env}")
    extra = thinking_options(args)

    scenes = json.loads(Path(args.scenes).read_text(encoding="utf-8"))
    segments = scenes.get("sceneSegments") or scenes.get("scenes") or []
    order = [x.strip() for x in args.scene_ids.split(",") if x.strip()] if args.scene_ids else None
    picked = [(i, sc) for i, sc in enumerate(segments) if order is None or scene_id_of(sc, i) in set(order)]
    if order:
        missing = set(order) - {scene_id_of(sc, i) for i, sc in picked}
        if missing:
            raise RuntimeError(f"窗口清单里找不到: {sorted(missing)}")
        picked.sort(key=lambda x: order.index(scene_id_of(x[1], x[0])))

    kf_root = Path(args.keyframes)
    history, entries, marked_entries = [], [], []
    if args.prev_from and args.prev_ids:
        history = load_prev_seed(args.prev_from, args.prev_ids)
        if history:
            print(f"[prev-from] 前情种子: {args.prev_from} ← {args.prev_ids}｜档案称呼: {collect_names(history[-1][1])}",
                  file=sys.stderr, flush=True)
    for i, sc in picked:
        sid = scene_id_of(sc, i)
        if args.skip_existing and (out_dir / "parsed" / f"{sid}.json").exists():
            pj = out_dir / "parsed" / f"{sid}.json"
            try:
                seed = json.loads(pj.read_text(encoding="utf-8"))
                txt = (out_dir / "plot" / f"{sid}.txt").read_text(encoding="utf-8")
                history.append((sid, seed, txt)); entries.append((sid, txt))
                marked_entries.append((sid, (out_dir / "plot_marked" / f"{sid}.txt").read_text(encoding="utf-8")))
                print(f"[{sid}] 已存在，跳过（不重新计费）", file=sys.stderr, flush=True)
                continue
            except Exception as exc:
                print(f"[{sid}] skip-existing 读取失败，将重跑：{exc}", file=sys.stderr, flush=True)
        start, end = float(sc.get("startSeconds", 0)), float(sc.get("endSeconds", 0))
        _all = window_frames(sc)
        frames = [f for f in _all if (kf_root / f).exists() and f not in blocked_frames]
        _rm = [f for f in _all if f in blocked_frames]
        if _rm:
            plog(sid, "BLOCK", f"输入风控剔除 {len(_rm)}/{len(_all)} 帧（窗内留空洞，帧↔秒不变；"
                              f"名单 {' + '.join(x.name for x in blocked_srcs) or 'blocked.json'}）")
            for _f in _rm:                                   # 逐帧留痕：这张图没送进模型
                print(f"[{sid}]   - 剔除 {_f} @ {_ft_of(_f):.1f}s · {blocked_map.get(_f, '?')}", file=sys.stderr, flush=True)
        if not frames:
            plog(sid, "FAIL", f"可用帧为 0（缺图或全在黑名单）：{kf_root}")
            raise RuntimeError(f"[{sid}] 关键帧全部缺失或全被风控剔除: {kf_root}"
                               f"（黑名单 {' + '.join(str(x) for x in blocked_srcs)}，要复原请删该文件或取消分镜墙标记）")
        audio_path = out_dir / "audio" / f"{sid}.mp3"
        _reproc = bool(getattr(args, "reprocess", False)) and (out_dir / "responses" / f"{sid}.json").exists()
        if getattr(args, "reprocess", False) and not _reproc:
            plog(sid, "NOTE", "重算时间戳：无已存模型输出，跳过（未计费）")
            print(f"[{sid}] --reprocess 无 responses/{sid}.json，跳过", file=sys.stderr, flush=True)
            continue
        if _reproc:
            plog(sid, "NOTE", "重算时间戳：复用已存模型输出，不计费")
        if not _reproc or not audio_path.exists():
            extract_audio(video, start, end, audio_path, args.audio_sample_rate, args.audio_bitrate)
        plog(sid, "START", f"{start:.1f}~{end:.1f}s frames={len(frames)} shots={len(sc.get('shots') or [])}")
        print(f"[{sid}] {start:.1f}~{end:.1f}s frames={len(frames)} "
              f"audio={audio_path.stat().st_size / 1024:.0f}KB shots={len(sc.get('shots') or [])}",
              file=sys.stderr, flush=True)

        _mb = False          # 模型分桶开关（仅在带字幕的 subcopy 模式下生效）
        prev_block = "" if args.no_prev else build_prev_block(history)
        if not prev_block and args.prev_title:
            prev_block = (f"【前情（上一批的结尾所在场）】上一窗结尾停在场「{args.prev_title}」。"
                          "本段开头若与该场存在连桥（延续场），第一行不得输出 scene 行，scene_title 逐字抄该场名；"
                          "若前一摊戏已收束且本段首帧无任何连桥，才另起新 scene 行。")
        if srt_entries:
            (sub_text, sub_card, sub_susp, sub_stat, sub_list, susp_list, sub_times,
             times_line, times_susp) = subtitle_blocks(
                srt_entries, start, end, credit_start, numbered=(args.dialogue_mode in ("sub", "subcopy")))
            _mb = bool(getattr(args, "model_buckets", True)) and args.dialogue_mode == "subcopy"
            if _mb:                       # 模型分桶：整窗一份带秒清单，程序不再预分 line/card/suspect
                man_text, man_rows = subtitle_manifest(srt_entries, start, end)
                sub_text, sub_card, sub_susp = man_text, "", ""
                sub_list, susp_list = [t for _a, _b, t in man_rows], []
                times_line = [(a - start, b - start, t) for a, b, t in man_rows]
                times_susp = []
                sub_times = sorted(times_line)
                sub_stat = {"line": len(man_rows), "card": 0, "suspect": 0, "noise": 0}
            sub_cnt = sub_stat["line"]
            mode = args.dialogue_mode
            if mode == "sub":
                head = (f"＋本段台词字幕 **{sub_cnt} 行（行号 1..{sub_cnt}）**——dialogue 一律用 `sub` 引用行号，"
                        f"**不要写台词文本**，orig/zh 由程序回填。\n\n")
            elif mode == "subcopy" and _mb:
                head = (f"＋本段字幕清单 **{sub_cnt} 行（编号 1..{sub_cnt}，带秒）**——**分桶由你做**，每行四选一："
                        f"①台词→一条 dialogue（orig 逐字照抄该行原文、zh 用该行中文译文）；"
                        f"②画面文字（字卡/文书/演职员/名牌/水印）→编号列进 `cards`；它只作为你写 action 时的参考素材，可写可不写，不强制进正文；"
                        f"③乱码/无意义残片→列进 `noises`，不进正文；"
                        f"④一行里台词与画面文字粘连→列进 `splits`（给 line 与 card 两半，两半拼起来必须就是原行）。"
                        f"**每个编号必须且只能归属一处，一个不落**；行首方括号里的秒**只用于定位**（把 cards 落到正确镜头），"
                        f"**绝不得写进 orig/zh 文本**。时间规则：照抄清单行的 dialogue **不要报时**（程序按编号发秒）；"
                        f"**清单外新增的发言必须自带 `t:[起,止]` 秒**（不报就只能按邻行内插成假时间）；不要推算落帧。\n\n")
            elif mode == "subcopy":
                head = (f"＋本段台词字幕 **{sub_cnt} 行（行号 1..{sub_cnt}）**——每行都必须落到一条 dialogue，orig 逐字照抄该行原文（语种以清单为准）、zh 用该行中文译文；"
                        f"清单不带秒——照抄清单行的台词时间由程序回填，**不要为它们报时、不要推算落帧**；"
                        f"但**清单外新增的发言必须自带 `t:[起,止]` 秒**（否则只能按邻行内插成假时间）；"
                        f"一条字幕内两个说话人交替时拆两条 dialogue；写完全篇后在末尾输出 `subs` 数组，按 dialogue 行序逐条填所抄行号（新增句 null，疑读 s 号）。\n\n")
            else:
                head = (f"＋本段台词字幕 {sub_cnt} 行——每行都必须落到一条 dialogue，orig 逐字照抄该行原文（语种以清单为准）、zh 用该行中文译文；"
                        f"清单不带秒——台词时间全部由程序回填，你**不要为台词报时、不要推算台词落帧**，只需按清单顺序逐行照抄并定说话人/画外。\n\n")
            # 固定块（规则＋角色表）已在 system；此处只拼本窗可变块，文案一字未动。
            system_text = sys_fixed
            intro = (f"【本次输入】本段关键帧 **{len(frames)} 张**（切点帧标签为 F<n> t=<秒>（镜头k起点/镜头k末帧），中段帧仅 F<n>；action 行端点必须落在起点/末帧标记上，照抄标签帧号（连续帧写“首-尾”区间）；**严禁自行数图**；dialogue 行不报时间（程序按字幕清单回填），sound 行与清单外新增发言报 t:[起,止] 秒）"
                      f"＋本段音频轨（长 {end - start:.1f} 秒）" + head)
            if sub_text:
                tag_lab = ("分桶由你做：台词→dialogue／画面文字→cards／乱码→noises／粘连→splits，编号一个不落" if _mb
                           else ("末尾 subs 数组按 dialogue 行序报号：所抄行号 / null=新增 / s号=疑读" if args.dialogue_mode == "subcopy"
                           else ("每个行号必须被至少一条 dialogue 引用" if args.dialogue_mode == "sub"
                                 else "每行都必须逐字照抄成一条 dialogue，一行不落")))
                intro += "\n\n【本段" + ("字幕清单" if _mb else "台词字幕") + "·" + tag_lab + "】\n" + sub_text + "\n"
            if sub_card:
                intro += "\n【本段画面文字·非台词，不得成 dialogue，须由 action 承载】\n" + sub_card + "\n"
            if sub_susp:
                intro += ("\n【本段疑读行（OCR 无中文，可能是画外念白或识别残片）】听音频后自判："
                          "确为人声念白则用其 s 编号成 dialogue；为画面文字则由 action 承载；无法判定则舍弃。\n"
                          + sub_susp + "\n")
        else:
            sub_susp = ""
            sub_list, susp_list, sub_times = [], [], []
            times_line, times_susp = [], []
            system_text = sys_fixed   # 裸跑分支同样发规则（听写版 prompt 随 --prompt 传入；旧行为不发 system 导致模型自由发挥写散文）
            sub_cnt = 0             # 裸跑分支无台词清单，行号统计置 0（修 UnboundLocalError）
            sub_stat, intro = {"line": 0, "card": 0, "suspect": 0, "noise": 0}, (
                f"本次输入＝本段关键帧 {len(frames)} 张（每张图前有标签 F<n> t=<秒>，切点帧标“镜头k起点/末帧”；dialogue/sound 每行自报 t:[起,止] 秒，秒与本段音频同轴）＋本段同一时段的音频轨。\n\n" )
        content = [{"type": "text", "text": intro}]
        if prev_block:
            content.append({"type": "text", "text": prev_block})
        _note = resolve_window_note(getattr(args, "window_note", ""))
        if _note:
            content.append({"type": "text", "text": _note + "\n\n"})
            plog(sid, "NOTE", f"已注入本段表述规则 {_note.count(chr(10)) + 1} 行/{len(_note)} 字（user 可变块）")
        _seen, _seq = set(), []
        for _si, _shot in enumerate(sc.get("shots") or [], 1):
            _first = True
            for _f in _shot.get("frameFiles") or []:
                if _f in _seen:
                    continue
                _seen.add(_f)
                _seq.append((_f, _si, _first))
                _first = False
        _lab = {_f: (i, _s, _st) for i, (_f, _s, _st) in enumerate(_seq, 1)}
        _ft = {}
        _k = 0
        for _shot in sc.get("shots") or []:
            for _f in _shot.get("frameFiles") or []:
                if _f not in _ft:
                    _k += 1
                    import re as _re
                    _ft[_f] = int(_re.search(r"t_(\d+)ms", _f).group(1)) / 1000 - start
        _shot_last = {}
        for _i0, (_f0, _s0, _st0) in sorted(_lab.items(), key=lambda kv: kv[1][0]):
            _shot_last[_s0] = _i0
        for fn in frames:
            _i, _s, _st = _lab.get(fn, (0, 0, False))
            _sec = _ft.get(fn, 0.0)
            _tail = (_i == _shot_last.get(_s))
            _labtxt = (f"F{_i} t={_sec:.1f}s" + ("（镜头%d起点）" % _s if _st else ("（镜头%d末帧）" % _s if _tail else ""))) if (_st or _tail) else f"F{_i}"
            if not _reproc:
                content.append({"type": "text", "text": _labtxt})
                content.append(image_part(kf_root / fn, args.max_pixels))
        if not _reproc:
            content.append(audio_part(audio_path))
        frame_secs = [_ft.get(fn, 0.0) for fn in frames]

        if _reproc:
            _rp = json.loads((out_dir / "responses" / f"{sid}.json").read_text(encoding="utf-8"))
            text = _rp.get("output_text") or ""
            data = {k: _rp.get(k) for k in ("status", "incomplete_details", "usage")}
            plog(sid, "NOTE", f"复用正文 {len(text)} 字 status={data.get('status')}")
        else:
            text, data = call_model(args.api_base, api_key, args.model, content,
                                    args.max_output_tokens, extra or None, system_text,
                                    diag_path=out_dir / "responses" / f"{sid}.diag.json")
        if not _reproc:
            (out_dir / "responses" / f"{sid}.json").write_text(
                json.dumps({"scene_id": sid, "window": [start, end], "frame_count": len(frames),
                            "audio_file": str(audio_path),
                            "subtitle_line_rows": sub_stat["line"], "subtitle_card_rows": sub_stat["card"],
                            "subtitle_suspect_rows": sub_stat.get("suspect", 0),
                            "subtitle_noise_dropped": sub_stat["noise"],
                            "prompt_chars": len(system_text) + len(intro) + len(prev_block), **data},
                           ensure_ascii=False, indent=1), encoding="utf-8")
        _closed = (text or "").strip().endswith(("}", "```"))
        _fin = (data.get("incomplete_details") or {}).get("reason") if data.get("incomplete_details") else "stop"
        parsed = salvage_json(text)
        if isinstance(parsed, dict):
            for _l in parsed.get("lines") or []:      # 字段更名兼容：模型输出 en → orig（261211 起原文不限英语）
                if isinstance(_l, dict) and "en" in _l and "orig" not in _l:
                    _l["orig"] = _l.pop("en")
        if isinstance(parsed, dict) and (data.get("status") != "completed" or not _closed):
            # 服务端没给 finish=stop 或正文没收尾 → 宁可显式失败，也不静默入库一份缺尾部的稿子
            (out_dir / "responses" / f"{sid}.partial.txt").write_text(text, encoding="utf-8")
            _cls = classify_failure(http=200, finish=_fin, content_len=len(text), closed=False, usage=data.get("usage"), reasoning_len=len(data.get("reasoning_text") or ""))
            write_diag(out_dir / "responses" / f"{sid}.diag.json", stage="unclosed", classify=_cls,
                       status=data.get("status"), finish=_fin, content_len=len(text), closed=False,
                       usage=data.get("usage"))
            plog(sid, "FAIL", f"输出未收尾［{_cls}］status={data.get('status')} finish={_fin} 正文={len(text)}字 → 不入库")
            raise RuntimeError(f"[{sid}] 输出未收尾（status={data.get('status')} finish={_fin} 闭合={_closed}）"
                               f"［{_cls}］不入库；原件存 responses/{sid}.partial.txt")
        if not isinstance(parsed, dict) or not isinstance(parsed.get("lines"), list):
            (out_dir / "responses" / f"{sid}.bad.txt").write_text(text, encoding="utf-8")
            _rlen_pf = len(data.get("reasoning_text") or "")
            _cls = classify_failure(http=200, finish=_fin, content_len=len(text), closed=_closed,
                                    usage=data.get("usage"), reasoning_len=_rlen_pf)
            _hint = ("流被中途掐断(未闭合/无usage)＝输出侧审核静默掐流 → 关思考重试" if _cls=="C_output_thinking"
                     else "正文已闭合却解析失败＝未转义引号一类格式问题，修解析器而不是重跑")
            write_diag(out_dir / "responses" / f"{sid}.diag.json", stage="parse_fail", classify=_cls,
                       status=data.get("status"), finish=_fin, content_len=len(text), closed=_closed,
                       usage=data.get("usage"), hint=_hint)
            plog(sid, "FAIL", f"解析失败［{_cls}］正文={len(text)}字 闭合={_closed} 思考={_rlen_pf}字（{_hint}）")
            raise RuntimeError(f"[{sid}] 模型输出无法解析为 JSON 对象［{_cls}］，原件存 responses/{sid}.bad.txt"
                               f"（正文闭合={_closed}；{_hint}）")
        if not _reproc:
            (out_dir / "raw_model").mkdir(exist_ok=True)
            (out_dir / "raw_model" / f"{sid}.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=1), encoding="utf-8")
        twarns = normalize_times(parsed["lines"], frame_secs, end - start)
        sub_ledger = None; _subs_stats = None; _verify_stats = None
        if args.dialogue_mode == "subcopy":
            parsed["lines"], _voids = pop_void_rows(parsed["lines"])
            _subs_raw = list(parsed.get("subs") or []) if isinstance(parsed, dict) else []   # 票1 之前先留底
            _subs_stats = absorb_subs_array(parsed, len(sub_list), len(susp_list), sub_list, susp_list)
            _verify_stats = verify_subs_claims(parsed["lines"], sub_list, susp_list)
            errs, sub_stats = backfill_subs(parsed["lines"], sub_list, susp_list, keep_text=True)
            if errs:
                (out_dir / "failed").mkdir(exist_ok=True)
                (out_dir / "failed" / f"{sid}.txt").write_text("\n".join(errs) + "\n\n--- 模型原始输出 ---\n"
                                                               + json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
                raise RuntimeError(f"[{sid}] 报号校验失败 {len(errs)} 条（行号越界/双缺）→ failed/{sid}.txt，本窗停")
            _on = [] if getattr(args, "no_vad", True) else speech_onsets(audio_path)
            snapped_line = snap_entry_times(times_line, _on)
            snapped_susp = snap_entry_times(times_susp, _on)
            _att = attach_sub_times(parsed["lines"], snapped_line, snapped_susp)
            _pl = verify_placement(parsed["lines"], sub_list, snapped_line, frame_secs)
            sub_ledger = subs_ledger(parsed["lines"], _voids, len(sub_list))
            _kind_stats = absorb_subs_kind(parsed, times_line, parsed["lines"], frame_secs,
                                           len(sub_list), _subs_raw) if _mb else None
            if _kind_stats and _kind_stats.get("kind_source") == "model":
                _ins, _red = [], False                 # 模型分桶模式：未归属号不再机械补挂成台词
                sub_ledger["unassigned"] = _kind_stats.get("unassigned", [])
                sub_ledger["kind_stats"] = _kind_stats
                plog(sid, "KIND", f"守恒 {_kind_stats['coverage']:.0%}｜台词 {_kind_stats['dialogue']}｜画面文字 {_kind_stats['cards']}"
                                  f"（被 action 参考 {_kind_stats['card_in_action']}/{_kind_stats['cards_total']}）｜垃圾 {_kind_stats['noises']}"
                                  f"｜拆行 {_kind_stats['splits']}(废 {_kind_stats['bad_split']})"
                                  f"｜未归属 {len(_kind_stats['unassigned'])}")
                if _kind_stats["unassigned"]:
                    (out_dir / "logs" / f"{sid}_待审.log").write_text(
                        "\n".join(f"#{n} [{times_line[n-1][0]:.1f}~{times_line[n-1][1]:.1f}] {sub_list[n-1]}"
                                   for n in _kind_stats["unassigned"] if 1 <= n <= len(sub_list)), encoding="utf-8")
            else:
                _ins, _red = insert_missing_subs(parsed["lines"], sub_ledger["missing"], snapped_line, sub_list)
                if _kind_stats:
                    _kind_stats["kind_source"] = "fallback"
                    sub_ledger["kind_stats"] = _kind_stats
                    plog(sid, "KIND", f"模型交代不足（覆盖率 {_kind_stats.get('coverage',0):.0%}<60%）或未按新格式返回"
                                      f" → 退回程序分桶＋缺号补挂；未归属 {_kind_stats.get('unassigned')}")
            sub_ledger["auto_inserted"] = _ins
            sub_ledger["red_flag_truncation"] = _red
            sub_ledger["voids_detail"] = _voids
            _ow = overwrite_text_from_subs(parsed["lines"], sub_list, susp_list)
            sub_ledger["placement_stats"] = _pl
            sub_ledger["overwrite_stats"] = _ow
            backfill_lab = (f"报号发秒: 查表{_att['sub']}(含拆行{_att['split']})/自报{_att['model']}/内插{_att['interp']}"
                            f" ｜归宿: 认领{len(sub_ledger['claimed'])}·作废{len(sub_ledger['voided'])}·补挂{len(_ins)}·回退{_att['mono_warn']}"
                            + f" ｜三层票: 位置换挂{_pl['swapped']}·歧义亮灯{_pl['ambiguous']}·越界亮灯{_pl['offbracket']}·覆盖{_ow['overwritten']}行(共拆{_ow['shared_split']})"
                            + ("·⚠截断红灯" if _red else ""))
            print(f"[{sid}] {backfill_lab}", file=sys.stderr, flush=True)
            _gateB = drop_foreign_dialogue(parsed["lines"], srt_entries, start, end)
        else:
            _nocr,_nmodel,_ninh,_nnone = backfill_dialogue_t(parsed["lines"], sub_times)
            _vh,_vt = (0, 0) if getattr(args, "no_vad", True) else refine_vad_t(parsed["lines"], audio_path)
            _gateB = drop_foreign_dialogue(parsed["lines"], srt_entries, start, end)
            backfill_lab = f"秒回填: ocr {_nocr}/inherit {_ninh}/无锚 {_nnone} ｜VAD精修 {_vh}/{_vt} 行"
        _shot_of2 = {}
        _k2 = 0
        for _si2, _sh2 in enumerate(sc.get("shots") or [], 1):
            for _f2 in _sh2.get("frameFiles") or []:
                _k2 += 1
                if _f2 not in _shot_of2: _shot_of2[_k2] = _si2
        _moves = normalize_edges(parsed["lines"], _shot_of2)
        print(f"[{sid}] {backfill_lab}，边缘帧归位 {len(_moves)}: {_moves}", file=sys.stderr, flush=True)
        if twarns:
            (out_dir / "logs").mkdir(exist_ok=True)
            (out_dir / "logs" / f"{sid}_双轨归一.log").write_text("\n".join(twarns) + "\n", encoding="utf-8")
            print(f"[{sid}] 双轨归一告警 {len(twarns)} 条 → logs/{sid}_双轨归一.log", file=sys.stderr, flush=True)
        parsed["lines"] = order_lines_by_time(parsed["lines"], frame_secs)
        _gateC = drop_frameless_actions(parsed["lines"])
        if _gateB or _gateC:
            (out_dir / "logs" / f"{sid}_gates.log").write_text(json.dumps(
                {"闸B_跨窗重复删除": _gateB, "闸C_零帧action删除": _gateC}, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"[{sid}] 闸B删跨窗重复 {len(_gateB)} 行，闸C删零帧行 {len(_gateC)} 行 → logs/{sid}_gates.log", file=sys.stderr, flush=True)
        has_sub = any(isinstance(l, dict) and l.get("sub") is not None for l in parsed["lines"])
        if args.dialogue_mode == "subcopy":
            pass   # v18：早段已校验+发秒
        elif args.dialogue_mode == "sub" or has_sub:
            errs, sub_stats = backfill_subs(parsed["lines"], sub_list, susp_list)
        else:
            errs, sub_stats = [], {"sub_used": 0, "anchor_used": 0, "anchor_miss": 0,
                                   "audio_added": 0, "no_sub": 0, "zh_shared": 0}
        if errs:
            (out_dir / "failed").mkdir(exist_ok=True)
            (out_dir / "failed" / f"{sid}.txt").write_text("\n".join(errs) + "\n\n--- 模型原始输出 ---\n"
                                                           + json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
            raise RuntimeError(f"[{sid}] 回填失败 {len(errs)} 条（锚点未命中／行号越界／缺 sub）→ failed/{sid}.txt，本窗停")
        (out_dir / "parsed" / f"{sid}.json").write_text(
            json.dumps(parsed, ensure_ascii=False, indent=1), encoding="utf-8")
        plot = render_script(parsed)
        (out_dir / "plot" / f"{sid}.txt").write_text(plot, encoding="utf-8")
        rows = [l for l in parsed["lines"] if isinstance(l, dict)]
        covered = set()
        for l in rows:
            if str(l.get("type") or "").lower() == "action":
                covered |= expand_ids(ids_of(l)[1])
        n_fr = len(frames)
        missing = [f for f in range(1, n_fr + 1) if f not in covered]
        outside = sorted(c for c in covered if c < 1 or c > n_fr)
        flat = [l for l in rows if ids_of(l)[1] and len(expand_ids(ids_of(l)[1])) > 12]
        used_subs = {str(l.get("sub_ref")) for l in rows if isinstance(l, dict) and l.get("sub_ref") not in (None, "")}
        miss_subs = [i for i in range(1, sub_cnt + 1) if str(i) not in used_subs]
        (out_dir / "coverage").mkdir(parents=True, exist_ok=True)
        (out_dir / "coverage" / f"{sid}.json").write_text(json.dumps(
            {"scene_id": sid, "frames": n_fr, "covered": len([f for f in covered if 1 <= f <= n_fr]),
             "missing_frames": compress_ids(missing), "out_of_range_frames": compress_ids(outside),
             "over_wide_ranges": [fmt_ids(expand_ids(ids_of(l)[1])) for l in flat],
             "dialogue_mode": args.dialogue_mode,
             "sub_total": (sub_cnt if (args.dialogue_mode == "sub" or used_subs) else None),
             "sub_used": (len(used_subs) if (args.dialogue_mode == "sub" or used_subs) else None),
             "missing_subs": (miss_subs if (args.dialogue_mode == "sub" or used_subs) else None),
             "sub_ledger": sub_ledger,
             "subs_stats": _subs_stats,
             "verify_stats": _verify_stats,
             "anchor_used": sub_stats["anchor_used"], "audio_added": sub_stats["audio_added"],
             "rows_without_sub": sub_stats["no_sub"]},
            ensure_ascii=False), encoding="utf-8")
        print(f"[{sid}] scene_rows={sum(1 for l in rows if l.get('type') == 'scene')} "
              f"action={sum(1 for l in rows if l.get('type') == 'action')} "
              f"dialogue={sum(1 for l in rows if l.get('type') == 'dialogue')} "
              f"sound={sum(1 for l in rows if l.get('type') == 'sound')} "
              f"{('行号覆盖=%d/%d 缺=%s 锚点=%d 音频新增=%d ' % (len(used_subs), sub_cnt, miss_subs or '无', sub_stats['anchor_used'], sub_stats['audio_added'])) if (args.dialogue_mode == 'sub' or used_subs) else ''}"
              f"听不清={plot.count('[听不清]')} scene_title={parsed.get('scene_title')!r} "
              f"names={collect_names(parsed)}", file=sys.stderr, flush=True)
        history.append((sid, parsed, plot))
        entries.append((sid, plot))
        marked = render_marked(parsed)
        (out_dir / "plot_marked" / f"{sid}.txt").write_text(marked, encoding="utf-8")
        marked_entries.append((sid, abs_t(marked, start)))

    if args.no_combine:
        print(f"[no-combine] {len(entries)} 窗 plot 已生成，合并留待 combine_plots.py", file=sys.stderr, flush=True)
        return
    combined = "\n\n".join(t for _, t in entries) + "\n"
    (out_dir / "combined" / "raw_plot_combined.txt").write_text(combined, encoding="utf-8")
    ledger = []
    for _sid, parsed, _plot in history:
        for nm in collect_names(parsed):
            if nm not in ledger:
                ledger.append(nm)
    carry = last_scene_title(history[0][1]) if history and history[0][0] not in {sid for sid, _p, _t in history} else ""
    if not carry:
        # 本批首窗若是延续场（无 scene 行开场），用它自己 scene_title 作场名
        first = marked_entries[0][1].splitlines() if marked_entries else []
        carry = str(json.loads((out_dir / "parsed" / f"{marked_entries[0][0]}.json").read_text(encoding="utf-8")).get("scene_title") or "") if first else ""
    _head = ("<!-- 口径：本文件 t= 为全片绝对秒（已按窗起点重基）；帧号为窗内相对编号（每窗从1起），"
             "行首 Wxx 为窗ID。单窗 plot_marked/Wxx.txt 内 t 为窗相对秒。 -->\n\n")
    (out_dir / "combined" / "raw_plot_combined_marked.txt").write_text(
        _head + build_marked_combined(marked_entries, ledger, carry), encoding="utf-8")
    (out_dir / "combined" / "raw_plot_combined.json").write_text(
        json.dumps({"model": args.model, "video": str(video), "prompt_file": str(PROMPT_FILE),
                    "windows": [{"scene_id": sid, "parsed": p} for sid, p, _t in history]},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"combined={out_dir / 'combined' / 'raw_plot_combined.txt'}", file=sys.stderr, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default="", help="源视频（必传）")
    ap.add_argument("--scenes", default="", help="切窗清单 window_segments.json（必传）")
    ap.add_argument("--keyframes", default="", help="关键帧目录（必传）")
    ap.add_argument("--scene-ids", default="W01,W02,W03,W04")
    ap.add_argument("--model", choices=["qwen3.8-omni-flash", MIMO_MODEL], default="qwen3.8-omni-flash")
    ap.add_argument("--api-base", default=os.environ.get("SP_API_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
    ap.add_argument("--api-key-env", default="QWEN_API_KEY")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--max-output-tokens", type=int, default=32000)
    ap.add_argument("--reasoning-effort", choices=("low","medium","high"))
    ap.add_argument("--thinking-budget", type=int, default=16384)
    ap.add_argument("--max-pixels", type=int, default=int(os.environ.get("SP_MAX_PIXELS", "0")),
                    help=">0 时给每张关键帧加顶层 max_pixels 压 image token（0＝不压，现状不变）")
    ap.add_argument("--no-model-buckets", dest="model_buckets", action="store_false",
                    help="退回程序预分桶（默认由模型分桶：整窗单清单 + cards/noises/splits 守恒审计）")
    ap.set_defaults(model_buckets=True)
    ap.add_argument("--no-thinking", action="store_true",
                    help="显式发 enable_thinking:false（用于验证输出侧审核是否发生在思考流里）")
    ap.add_argument("--window-note", default=os.environ.get("SP_WINDOW_NOTE", ""),
                    help="本段专用表述规则，注入 user 可变块（system 固定块不动，前缀缓存不受影响）；以 @ 开头＝读文件")
    ap.add_argument("--blocked-frames", default=os.environ.get("SP_BLOCKED_FRAMES", ""),
                    help="输入侧风控黑名单 blocked.json（窗口工具/probe_moderation.py 产出）；留空＝自动读 <output-dir>/blocked.json")
    ap.add_argument("--audio-bitrate", default="48k")
    ap.add_argument("--audio-sample-rate", type=int, default=16000)
    ap.add_argument("--prompt", default=os.environ.get("SP_PROMPT", DEFAULT_PROMPT),
                    help="提示词文件名（相对本包），默认 plot_prompt.md；无字幕片用 plot_prompt_听写版.md")
    ap.add_argument("--ocr-srt", default="",
                    help="OCR 字幕 SRT；传空字符串＝不注入字幕表（走听写）")
    ap.add_argument("--prev-from", default="", help="前情种子：另一 run 的 raw_plot 目录")
    ap.add_argument("--prev-ids", default="", help="前情种子窗 ID，逗号分隔（按序取最后一窗作前情）")
    ap.add_argument("--role-reference", default=os.environ.get("SP_ROLE_TABLE", ""), help="角色表 md（留空＝无表）")
    ap.add_argument("--plot", default=os.environ.get("SP_PLOT", ""), help="剧情介绍 md（故事骨架先验，留空＝不注入）")
    ap.add_argument("--prev-title", default=os.environ.get("SP_PREV_TITLE", ""), help="并行分批时，首窗的上一场场名（不注入旧正文）")
    ap.add_argument("--dialogue-mode", choices=("copy", "sub", "subcopy"), default=os.environ.get("SP_DIALOGUE_MODE", "subcopy"),
                    help="copy＝台词由模型照抄（v17h 现行）；sub＝只写行号由程序回填（v17g，保留可切回）")
    ap.add_argument("--skip-existing", action="store_true", help="已有 parsed/Wxx.json 的窗直接跳过（断点续跑不重复计费）")
    ap.add_argument("--no-vad", dest="no_vad", action="store_true", default=True,
                    help="（默认开启）关闭 VAD 吸附：台词秒点逐字用字幕清单的原始秒点，不平移到发声起点、不做 refine_vad 微调")
    ap.add_argument("--vad", dest="no_vad", action="store_false",
                    help="显式恢复 VAD 吸附（不推荐，实测效果差）")
    ap.add_argument("--reprocess", action="store_true",
                    help="只重算后处理（报号对齐/发秒）：复用 responses/Wxx.json 已存模型输出，不调模型、不计费；无缓存的窗跳过")
    ap.add_argument("--no-combine", action="store_true", help="只生成分窗 plot，不做合并（配合 combine_plots.py）")
    ap.add_argument("--no-prev", action="store_true", help="不注入前情（各窗独立成稿）")
    a = ap.parse_args()
    for nm, v in (("--scenes", a.scenes), ("--keyframes", a.keyframes), ("--ocr-srt", a.ocr_srt)):
        if v and not os.path.exists(v):
            sys.exit("[停止] %s 指向的东西不存在：%s\n"
                     "       261209 起数据按项目独立：素材在 projects/<id>/素材/{视频,字幕,分镜}，"
                     "切窗清单在 projects/<id>/产物/剧本/run_*/window_segments.json；旧 output/ 与 input/ 已退役。" % (nm, v))
    run(a)


if __name__ == "__main__":
    main()
