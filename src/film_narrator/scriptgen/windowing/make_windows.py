#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_windows.py — 不分场次的自动分批器（双硬上限版）。

目标：每窗 **帧数 ≤ max_frames(170) 且 台词行 ≤ max_units(40)**。
两级处理：
  ① 镜内预劈：单镜头自身超限（长镜台词密）时，在其内部按"句起点"滚动切开，帧按时间戳分半；
  ② 整镜装箱：正常镜头保持完整装窗，累计帧到 [min_frames, max_frames] 且落在台词间隙≥gap 处优先断窗。
产物为兼容旧 scene_segments 的窗口段 json（sceneId=W01…）。
用法：python3 make_windows.py --kf 关键帧索引.json --transcript 台词本.txt --out 窗口段.json \
      [--exclude probe的blocked.json] [--min-frames 120 --max-frames 170 --max-units 40 --gap 20]
"""
import argparse, json, re
from pathlib import Path

LINE = re.compile(r"^\[([\d.]+)-([\d.]+)\]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kf", type=Path, required=True)
    ap.add_argument("--transcript", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--exclude", type=Path, default=None, help="probe_moderation blocked.json，命中帧剔除")
    ap.add_argument("--min-frames", type=int, default=120)
    ap.add_argument("--max-frames", type=int, default=170)
    ap.add_argument("--max-units", type=int, default=40)
    ap.add_argument("--gap", type=float, default=20.0)
    a = ap.parse_args()

    kf = json.loads(a.kf.read_text(encoding="utf-8"))
    excluded = set()
    if a.exclude and a.exclude.exists():
        excluded = set(json.loads(a.exclude.read_text(encoding="utf-8")).get("blocked", []))
    files_by_shot = {}
    for f in sorted(kf["frames"], key=lambda x: x["timestamp_seconds"]):
        if f["image_filename"] not in excluded:
            files_by_shot.setdefault(f["shot_id"], []).append((f["timestamp_seconds"], f["image_filename"]))

    spans = []
    for line in a.transcript.read_text(encoding="utf-8").splitlines():
        m = LINE.match(line.strip())
        if m:
            spans.append((float(m.group(1)), float(m.group(2))))
    spans.sort()
    starts = [s for s, _ in spans]
    gaps = [(e0, s1) for (s0, e0), (s1, e1) in zip(spans, spans[1:]) if s1 - e0 >= a.gap]

    def in_gap(t):
        return any(s - 5.0 <= t <= e + 5.0 for s, e in gaps)

    # ---- ① 镜内预劈 ----
    budget_lines = max(6, a.max_units - 2)
    budget_frames = max(20, a.max_frames - 2)
    items = []  # {id, start, end, files:[name]}
    for sh in sorted(kf["shots"], key=lambda s: s["start_time_seconds"]):
        sid = sh["shot_id"]
        fl = files_by_shot.get(sid, [])
        s0, e0 = sh["start_time_seconds"], sh["end_time_seconds"]
        if not fl and not any(s0 <= t < e0 for t in starts):
            continue   # 无帧且无台词的镜头（片尾区常见）直接跳过：喂给模型也是空窗，必报“关键帧全部缺失”
        n_lines = sum(1 for t in starts if s0 <= t < e0)
        if n_lines <= budget_lines and len(fl) <= budget_frames:
            items.append({"id": sid, "orig": sid, "part": 0, "start": s0, "end": e0,
                          "files": [n for _, n in fl]})
            continue
        cursor, part = s0, 0
        bounds = [t for t in starts if s0 < t < e0]
        while True:
            seg_end = e0
            for t in (b for b in bounds if b > cursor):
                ln = sum(1 for x in starts if cursor <= x < t)
                fr = sum(1 for ts, _ in fl if cursor <= ts < t)
                if ln >= budget_lines or fr >= budget_frames:
                    seg_end = t
                    break
            seg = [n for ts, n in fl if cursor <= ts < seg_end]
            nxt = cursor
            if seg_end == cursor:                       # 无进展兜底：按帧预算硬切一格
                cand = [ts for ts, _ in fl if ts > cursor]
                seg_end = cand[min(budget_frames, len(cand)) - 1] if cand else e0
            items.append({"id": sid * 1000 + part, "orig": sid, "part": part,
                          "start": cursor, "end": seg_end,
                          "files": [n for ts, n in fl if cursor <= ts < seg_end]})
            part += 1
            cursor = seg_end
            if cursor >= e0:
                break
    # 合并相邻碎子段（同镜劈出的小段凑回预算内）
    merged = []
    for it in items:
        if merged and it["part"] > 0 and merged[-1].get("orig") == it["orig"] \
           and len(merged[-1]["files"]) + len(it["files"]) <= budget_frames \
           and sum(1 for t in starts if merged[-1]["start"] <= t < it["end"]) <= budget_lines:
            merged[-1] = {"id": merged[-1]["id"], "orig": it["orig"], "part": merged[-1]["part"],
                          "start": merged[-1]["start"], "end": it["end"],
                          "files": merged[-1]["files"] + it["files"]}
        else:
            merged.append(it)
    items = merged

    # ---- ② 装箱成窗（整镜优先，超限即在镜界断） ----
    segs, cur, cf = [], [], 0

    def wlines(seg):
        return sum(1 for t in starts if seg[0]["start"] <= t < seg[-1]["end"])

    for it in items:
        # 预判：装进去会破上限且当前窗非空 → 先断窗
        if cur:
            trial = cur + [it]
            if cf + len(it["files"]) > a.max_frames or wlines(trial) > a.max_units:
                segs.append((cur, cf))
                cur, cf = [], 0
        cur.append(it)
        cf += len(it["files"])
        if cf >= a.max_frames or wlines(cur) >= a.max_units or (cf >= a.min_frames and in_gap(it["end"])):
            segs.append((cur, cf))
            cur, cf = [], 0
    if cur:
        if segs:                                   # 尾段并入前窗，但必须双上限复检
            pseg, pcf = segs[-1]
            m_lines = sum(1 for t in starts if pseg[0]["start"] <= t < cur[-1]["end"])
            if pcf + cf <= a.max_frames and m_lines <= a.max_units:
                segs[-1] = (pseg + cur, pcf + cf)
            else:
                segs.append((cur, cf))
        else:
            segs.append((cur, cf))

    out = {"sceneSegments": []}
    for i, (ss, f) in enumerate(segs, 1):
        out["sceneSegments"].append({
            "sceneId": f"W{i:02d}", "title": f"窗口{i}",
            "startSeconds": ss[0]["start"], "endSeconds": ss[-1]["end"],
            "shots": [{"shotId": x["id"], "shotIndex": i2 + 1, "startSeconds": x["start"],
                       "endSeconds": x["end"], "durationSeconds": round(x["end"] - x["start"], 3),
                       "frameCount": len(x["files"]), "keyframeCount": len(x["files"]),
                       "frameFiles": x["files"], "representativeFrame": (x["files"] or [None])[0],
                       "origShotId": x["orig"]}
                      for i2, x in enumerate(ss)],
        })
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")

    c_lines = {}
    for seg in out["sceneSegments"]:
        c_lines[seg["sceneId"]] = sum(1 for t in starts if seg["startSeconds"] <= t < seg["endSeconds"])
    bad = [(g["sceneId"], sum(x["frameCount"] for x in g["shots"]), c_lines[g["sceneId"]])
           for g in out["sceneSegments"]
           if sum(x["frameCount"] for x in g["shots"]) > a.max_frames or c_lines[g["sceneId"]] > a.max_units]
    for g in out["sceneSegments"][:6]:
        print(f"  {g['sceneId']}: {sum(x['frameCount'] for x in g['shots'])}帧 {c_lines[g['sceneId']]}句  {g['startSeconds']:.0f}-{g['endSeconds']:.0f}s")
    print(f"窗口数 {len(out['sceneSegments'])} | 违例 {len(bad)} {bad[:6]}")


if __name__ == "__main__":
    main()
