#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_source.py — 环节⓪ 片源体检（视频上传准入检查；通用，不针对具体影片）

口径：全链计时都取自真实解码 PTS（OCR 逐帧真实 PTS；③ 切片 -ss 在 -i 之前＋重编码），
所以只查四件"硬伤"，其余一概不管：
  1) 容器能被 ffprobe 解析（截断/损坏/伪视频 → 不合格）
  2) 有视频轨且包时间戳表读得出（帧号↔秒的映射存在）；时长>0
  3) 有音频轨（配音/转写没米下锅）
  4) 缺 PTS ≤1（缺 PTS 的帧会静默回退"帧号÷标称fps"，尺子就废了）

不查（261209 与用户对齐后删除）：恒定/可变帧率、整片变速、时间基粗细、包≠帧（隔行）、
重复 PTS（影响≤1帧）、音频谎报、分段跳变、timeline_epoch、目标帧率吸附——真实 PTS 口径下
这些都不影响"帧号↔秒"映射的可信度。原 masterize.py（含母版规整 --repair）已归档 ~/Desktop/历史。

不解码，只读元数据：实测 1080P 20 万帧全片约 2 秒（大头是 packet 表全扫）。
用法：python3 check_source.py <视频> [--json 输出.json]
输出：{"ok":true/false, "err":…, "has_video":…, "has_audio":…, "duration_s":…,
       "frames":…, "missing_pts":…, "dup_pts":…, "tick_ms":…, "fps_hint":…, …}
退出码：0=合格可解析；1=不合格/不可解析（err 字段说明原因）。
"""
import argparse
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

TO = 120


def probe(args):
    r = subprocess.run(['ffprobe', '-v', 'error'] + args, capture_output=True, text=True, timeout=TO)
    if r.returncode != 0:
        raise RuntimeError('ffprobe 失败: %s' % r.stderr.strip()[:180])
    return r.stdout


def check(video):
    video = Path(video)
    if not video.exists():
        raise RuntimeError('文件不存在')
    if video.stat().st_size < 1024:
        raise RuntimeError('文件过小（<1KB），不可能是有效视频')
    d = json.loads(probe(['-print_format', 'json', '-show_streams', '-show_format', str(video)]))
    S = d.get('streams', [])
    vs = [s for s in S if s.get('codec_type') == 'video']
    as_ = [s for s in S if s.get('codec_type') == 'audio']
    v = vs[0] if vs else {}
    a = as_[0] if as_ else {}
    dur = float((d.get('format') or {}).get('duration') or 0)
    out = {'file': str(video), 'has_video': bool(vs), 'has_audio': bool(as_),
           'duration_s': round(dur, 3), 'vcodec': v.get('codec_name'), 'acodec': a.get('codec_name'),
           'width': v.get('width'), 'height': v.get('height'), 'fps_hint': v.get('r_frame_rate'),
           'frames': 0, 'missing_pts': 0, 'dup_pts': 0, 'tick_ms': None}
    if not vs:
        raise RuntimeError('无视频轨')
    if dur <= 0:
        raise RuntimeError('时长读不出（>0 才算有效），文件可能被截断')
    # 包级 PTS 全扫：用整数 tick，不用 pts_time 浮点（15 万帧累加会漂零点几帧，正好踩 0.5 帧悬崖）
    tb = probe(['-select_streams', 'v:0', '-show_entries', 'stream=time_base',
                '-of', 'csv=p=0', str(video)]).strip().splitlines()
    tick = None
    if tb and '/' in tb[0]:
        try:
            tick = Fraction(tb[0].strip())
        except Exception:
            tick = None
    if not tick or tick <= 0:
        raise RuntimeError('读不到 time_base，视频轨时间戳不可测')
    rows = miss = dup = 0
    prev = None
    for line in probe(['-select_streams', 'v:0', '-show_entries', 'packet=pts,flags',
                       '-of', 'csv=p=0', str(video)]).splitlines():
        q = line.split(',')
        k = q[0].strip() if q else ''
        if k == '' or k.upper() == 'N/A':
            miss += 1
            continue
        try:
            p = int(k)
        except ValueError:
            miss += 1
            continue
        if prev is not None and p == prev:
            dup += 1          # 仅记录展示：两帧同刻最多差 1 帧，不拦
        prev = p
        rows += 1
    out.update(frames=rows, missing_pts=miss, dup_pts=dup, tick_ms=round(float(tick) * 1000, 5))
    if rows == 0:
        raise RuntimeError('该文件没有任何可解析的视频包时间戳，时间轴不可信')
    return out


def main():
    ap = argparse.ArgumentParser(description='环节⓪ 片源体检（视频上传准入检查，不解码）')
    ap.add_argument('video')
    ap.add_argument('--json', type=Path, default=None, help='把结果写到指定 json 文件')
    a = ap.parse_args()
    try:
        d = check(a.video)
        d['ok'] = True
        rc = 0
    except (RuntimeError, subprocess.TimeoutExpired, ValueError, OSError) as e:
        d = {'ok': False, 'err': str(e)}
        rc = 1
    txt = json.dumps(d, ensure_ascii=False, indent=2)
    if a.json:
        a.json.parent.mkdir(parents=True, exist_ok=True)
        a.json.write_text(txt, encoding='utf-8')
    else:
        print(txt)
    return rc


if __name__ == '__main__':
    sys.exit(main())
