from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher


TRIM_CHARS = "•·_|~`^ "
VALID_PUNCTUATION = "，。！？；：、,.!?;:'\"-()[]（）【】《》“”‘’…"
NORMALIZE_DELETE = str.maketrans("", "", " \t\r\n" + VALID_PUNCTUATION)


@dataclass
class SubtitleEntry:
    text: str
    start: float
    end: float


def clean_text(raw: str | None, min_length: int) -> str | None:
    if not raw:
        return None
    # 保留多行：只压每行内部的多余空白，绝不把换行拍平（双语上下两行必须各成一行）
    lines = [" ".join(ln.split()) for ln in str(raw).splitlines()]
    lines = [ln for ln in lines if ln.strip(TRIM_CHARS)]
    if not lines:
        return None
    text = "\n".join(lines)
    total = sum(len(ln) for ln in lines)
    if total < min_length:
        return None

    real_chars = 0
    for char in text:
        if char.isalnum() or "\u4e00" <= char <= "\u9fff" or char in VALID_PUNCTUATION:
            real_chars += 1
    if real_chars / max(total, 1) < 0.55:
        return None
    return text


def normalize(text: str) -> str:
    return text.lower().translate(NORMALIZE_DELETE)


def is_similar(a: str, b: str, threshold: float) -> bool:
    left = normalize(a)
    right = normalize(b)
    if not left or not right:
        return False
    return SequenceMatcher(None, left, right).ratio() >= threshold


def _consensus_line(texts: list[str], min_support: float = 0.34) -> str:
    """行内逐词跨帧投票：同一视觉行在多个采样帧里的文本，按【词级】统计支持率，
    支持率不足的词判定为该帧的识别碎块并丢弃。

    治的是 min_subtitle_duration 管不到的那一类（碎块被拼进了正确的那一行）：
      'That is 3 one fine frame.'  只有 1/6 样本含 '3'  → 丢
      'One fine f frame that is.'  只有 1/6 样本含 'f'  → 丢

    两个必须注意的实现细节（都是先前踩过的坑）：
      · 支持率必须按【词级相等】算。用子串包含会把 'f' 算成 100% 支持
        （它匹配到了 'fine' 里的 f），单字母碎块就永远删不掉。
      · 基准文本不能选"最长的那条"。样本互不相同时众数计数全是 1，
        比长度就会选中【带碎块的那条】当基准，等于把碎块合法化。
        这里改选"平均词支持率最高"的那条。
    样本数 <3 时不做共识（没有多数可依据，宁可保留原样也不误删）。
    """
    from collections import Counter
    import math

    texts = [t for t in texts if t]
    if len(texts) < 3:
        return texts[0] if texts else ""

    def tokens(text: str) -> list[str]:
        return ["".join(c for c in w.lower() if c.isalnum()) for w in text.split()]

    sample_tokens = [tokens(t) for t in texts]
    support: dict[str, int] = {}
    for tl in sample_tokens:
        for key in set(tl):                      # 同一句里重复的词只计一次
            support[key] = support.get(key, 0) + 1

    counts = Counter(texts)
    n = len(texts)

    def rank(text: str):
        tl = [k for k in tokens(text) if k]
        avg = sum(support.get(k, 0) for k in tl) / len(tl) if tl else 0.0
        return (avg, counts[text], len(tl))

    base = max(texts, key=rank)                  # 平均支持率最高 → 众数 → 词数
    need = max(2, math.ceil(min_support * n))

    def _clean_line(line: str) -> str:
        tks = tokens(line)
        kept = [w for w, k in zip(line.split(), tks) if not k or support.get(k, 0) >= need]
        return " ".join(kept)

    if "\n" in base:                             # 多行(双语)：逐行去碎块，保留换行
        out = "\n".join(_clean_line(ln) for ln in base.split("\n") if ln.strip())
        return out or base
    return _clean_line(base) or base


def _extract_non_chinese_segments(text: str) -> list[tuple[str, str]]:
    """逐字对应 timminator/VideOCR 的 utils.extract_non_chinese_segments：
    把文本切成 (类型, 片段)，中文按【单字】成段、非中文按连续段成段。
    这样 rejoin 只作用于英文部分，绝不会碰到中文字符。"""
    segments: list[tuple[str, str]] = []
    current = ""
    for char in text:
        if "\u4e00" <= char <= "\u9fff":
            if current:
                segments.append(("non_chinese", current))
                current = ""
            segments.append(("chinese", char))
        else:
            current += char
    if current:
        segments.append(("non_chinese", current))
    return segments


def post_process_text(text: str) -> str:
    """对应 timminator models.py finalize_text() 的 post_processing 分支：
    只对非中文片段做 wordninja 的 rejoin。

    为什么用 rejoin 而不是 split：标准 wordninja 只有 split，会把 "It's" 拆成 "Its"
    （它的词表只含小写字母）。timminator 用的是自己 fork 的 wordninja_enhanced.rejoin，
    实测：
      rejoin("It's gettin' cold.") → "It's gettin' cold."   原样保留 ✅
      rejoin('nomore')             → 'no more'              ✅
      rejoin('Dr.Seuss')           → 'Dr. Seuss'            ✅
    wordninja_enhanced 只在上游 venv(py3.12) 里；本模块也会被 py3.9 的服务进程导入，
    所以【必须惰性导入并静默降级】，否则 3.9 侧整个 merge 都不可用。"""
    if not text:
        return text
    try:
        import wordninja_enhanced as _wn
    except Exception:
        return text                                   # 环境没有就原样返回，绝不报错
    if "\n" in text:                                  # 多行：逐行 rejoin，保住换行
        return "\n".join(post_process_text(ln) for ln in text.split("\n"))
    out = []
    for typ, seg in _extract_non_chinese_segments(text):
        if typ == "chinese":
            out.append(seg)
            continue
        try:
            out.append(_wn.rejoin(seg))
        except Exception:
            out.append(seg)
    return "".join(out)


def _merge_gap_splits(entries: list["SubtitleEntry"], max_merge_gap: float, similarity: float) -> list["SubtitleEntry"]:
    """对应 timminator video.py:1028/1051 的
         if self._is_gap_mergeable(last, nxt, max_merge_gap_sec) and last.is_similar_to(nxt): 合并
       _is_gap_mergeable 就是 gap <= max_merge_gap_sec（video.py:1131）。
    治的是【同一句被小间隙切成两条】。"""
    if not entries or max_merge_gap <= 0:
        return entries
    out = [entries[0]]
    for nxt in entries[1:]:
        last = out[-1]
        gap = nxt.start - last.end
        if gap <= max_merge_gap and is_similar(last.text, nxt.text, similarity):
            last.end = max(last.end, nxt.end)
            if len(nxt.text) > len(last.text):
                last.text = nxt.text
        else:
            out.append(nxt)
    return out


def merge_ocr_results(
    samples: list[tuple[float, str | None]],
    fps: float,
    min_length: int,
    similarity: float,
    frame_span: float | None = None,
    min_subtitle_duration: float = 0.2,
    post_processing: bool = True,
    max_merge_gap: float = 0.1,
) -> list[SubtitleEntry]:
    """frame_span：一帧的跨度。VFR 源上 1/fps 是错的，调用方应传入真实 PTS 的中位间隔；
       不传则退回 1/fps 以保持向后兼容。

    min_subtitle_duration：短于该时长（秒）的条目丢弃。默认 0.2s，取自 timminator/VideOCR
       的 --min_subtitle_duration 默认值。这是它替代"文本长度判噪声"的做法：碎块的共性是
       【只活一两帧】，而不是【字数少】——用时间筛就不会误杀 '天呐' 这种真实短字幕。

    代表文本的选择也取自 timminator 的 finalize_text()：按【出现次数取众数】，
    平票时才比长度。原实现是"更长就替换"，会让第一个采样帧的抖动文本钉死整条。"""
    from collections import Counter

    entries: list[SubtitleEntry] = []
    current: SubtitleEntry | None = None
    current_best = ""
    votes: Counter[str] = Counter()
    cue_texts: list[str] = []
    if frame_span is None or frame_span <= 0:
        frame_span = 1.0 / fps

    for timestamp, raw_text in samples:
        text = clean_text(raw_text, min_length)
        if text is None:
            if current:
                current.end = max(current.end, timestamp)
                entries.append(current)
                if current:
                    current.text = _consensus_line(cue_texts) or current.text
                current = None
                current_best = ""
                votes = Counter()
                cue_texts = []
            continue

        end_time = timestamp + frame_span
        if current is None:
            current = SubtitleEntry(text=text, start=timestamp, end=end_time)
            current_best = text
            votes = Counter([text])
            cue_texts = [text]
            continue

        if is_similar(current_best, text, similarity):
            votes[text] += 1
            cue_texts.append(text)
            # 众数优先；出现次数相同才比长度（= 更完整的那一版）
            pick = max(votes, key=lambda k: (votes[k], len(normalize(k))))
            if pick != current.text:
                current.text = pick
                current_best = pick
            current.end = end_time
        else:
            current.text = _consensus_line(cue_texts) or current.text
            entries.append(current)
            current = SubtitleEntry(text=text, start=timestamp, end=end_time)
            current_best = text
            votes = Counter([text])
            cue_texts = [text]

    if current:
        current.text = _consensus_line(cue_texts) or current.text
        entries.append(current)

    merged = _merge_consecutive_identical(_drop_contained_fragments(entries))
    if min_subtitle_duration > 0:
        kept = [e for e in merged if (e.end - e.start) >= min_subtitle_duration]
        if kept:
            merged = kept
    merged = _merge_gap_splits(merged, max_merge_gap, similarity)
    if post_processing:
        for e in merged:
            e.text = post_process_text(e.text)
    return merged


def _drop_contained_fragments(entries: list[SubtitleEntry]) -> list[SubtitleEntry]:
    filtered: list[SubtitleEntry] = []
    for entry in entries:
        entry_norm = normalize(entry.text)
        previous_norm = normalize(filtered[-1].text) if filtered else ""
        if (
            filtered
            and entry_norm
            and entry_norm in previous_norm
            and len(entry_norm) <= len(previous_norm) * 0.8
        ):
            filtered[-1].end = max(filtered[-1].end, entry.end)
            continue
        filtered.append(entry)
    return filtered


def _merge_consecutive_identical(
    entries: list[SubtitleEntry],
    max_gap: float = 0.5,
) -> list[SubtitleEntry]:
    """合并相邻且文本完全一致的字幕条目。
    当跳帧检测把同一句字幕切成两段相邻记录时，合并成一条并延长结束时间。"""
    if not entries:
        return entries
    merged: list[SubtitleEntry] = [entries[0]]
    for entry in entries[1:]:
        prev = merged[-1]
        gap = entry.start - prev.end
        if normalize(entry.text) == normalize(prev.text) and gap <= max_gap:
            prev.end = entry.end
        else:
            merged.append(entry)
    return merged


def srt_timestamp(seconds: float) -> str:
    millis = round(max(seconds, 0) * 1000)
    hours = millis // 3_600_000
    minutes = (millis % 3_600_000) // 60_000
    secs = (millis % 60_000) // 1000
    ms = millis % 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def write_outputs(entries: list[SubtitleEntry], srt_path, txt_path) -> None:
    srt_lines: list[str] = []
    txt_lines: list[str] = []
    for index, entry in enumerate(entries, start=1):
        srt_lines.append(str(index))
        srt_lines.append(f"{srt_timestamp(entry.start)} --> {srt_timestamp(entry.end)}")
        srt_lines.append(entry.text)
        srt_lines.append("")
        txt_lines.append(entry.text)

    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")
    txt_path.write_text("\n".join(txt_lines) + ("\n" if txt_lines else ""), encoding="utf-8")
