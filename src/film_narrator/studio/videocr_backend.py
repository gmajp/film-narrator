"""OCR 后端的共用小工具：识别区域换算与 SRT 时间戳格式化。

原 videocr/Tesseract 后端已移除——Windows 与 macOS 统一走内置上游
Video-Subtitle-OCR（LightOCR sidecar）。本文件仅保留 lightocr_backend 复用的纯函数。
"""


def bounds(roi, width, height):
    x, y, w, h = (float(v) / 100 for v in roi.split(","))
    if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1 and 0 < h <= 1):
        raise ValueError("请重新框选识别区域")
    return (
        int(x * width),
        int(y * height),
        min(width, round((x + w) * width)),
        min(height, round((y + h) * height)),
    )


def stamp(seconds):
    h, rem = divmod(round(seconds * 1000), 3600000)
    m, rem = divmod(rem, 60000)
    sec, ms = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{sec:02},{ms:03}"
