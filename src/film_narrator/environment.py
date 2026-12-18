"""Offline diagnostics and explicit installation of optional OCR dependencies."""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

from film_narrator.core.secrets import key

LIGHT = Path(__file__).parent / "studio" / "lightocr"


def doctor() -> int:
    print("Python", sys.version.split()[0])
    checks = {cmd: bool(shutil.which(cmd)) for cmd in ("ffmpeg", "ffprobe")}
    for module in ("av", "cv2", "scenedetect", "edge_tts", "playwright", "requests"):
        checks[module] = importlib.util.find_spec(module) is not None
    checks["默认模型密钥"] = bool(key("DASHSCOPE_API_KEY", "QWEN_API_KEY"))
    checks["Tavily"] = bool(key("TAVILY_API_KEY"))
    for name, ready in checks.items():
        print(name, "OK" if ready else "缺失")
    if sys.platform == "win32":
        ocr = shutil.which("tesseract") and importlib.util.find_spec("videocr")
    else:
        ocr = shutil.which("node") and (LIGHT / "node_modules/@arcships/light-ocr").is_dir()
    print("OCR (可选)", "已安装" if ocr else "未检测到")
    return int(not all(checks.values()))


def setup_ocr() -> int:
    if sys.platform == "win32":
        if not shutil.which("tesseract"):
            print("请先安装 Tesseract 和 chi_sim、eng 语言包，并加入 PATH")
            return 1
        return subprocess.call([sys.executable, "-m", "pip", "install", "videocr==0.1.6",
                                "pytesseract>=0.3.10", "av"])
    if not shutil.which("node") or not shutil.which("npm"):
        print("请先安装 Node.js 22 或更新版本及 npm")
        return 1
    if int(subprocess.check_output(["node", "-p", "process.versions.node.split('.')[0]"])) < 22:
        print("需要 Node.js 22 或更新版本")
        return 1
    return subprocess.call(["npm", "ci", "--no-audit", "--no-fund", "--ignore-scripts"], cwd=LIGHT)
