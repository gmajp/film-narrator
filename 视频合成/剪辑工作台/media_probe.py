# -*- coding: utf-8 -*-
"""媒体探测：唯一的 ffprobe 封装（帧率/宽高）。editor_server 与 qc_flash 共用，避免重复解析。"""
import subprocess

def src_fps(src, default=23.976):
    try:
        out=subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries",
          "stream=r_frame_rate","-of","default=nw=1:nk=1",str(src)],
          capture_output=True,text=True,timeout=15).stdout.strip()
        a,b=out.split("/")[:2]
        if float(b)>0: return float(a)/float(b)
    except Exception: pass
    return default

def src_wh(src, default=(1080,606)):
    try:
        r=subprocess.run(["ffprobe","-v","error","-select_streams","v:0","-show_entries",
          "stream=width,height","-of","csv=s=x:p=0",str(src)],capture_output=True,text=True,timeout=15)
        a,b=r.stdout.strip().split("x")[:2]; return (int(a),int(b))
    except Exception: return default
