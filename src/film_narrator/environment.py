"""Offline diagnostics and explicit installation of optional OCR dependencies."""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

from film_narrator.core.secrets import key

LIGHT = Path(__file__).parent / "studio" / "lightocr"


TASK_LABELS = {"cast": "角色表", "narration": "解说稿", "match": "画面匹配"}


def check_models() -> bool:
    """逐个探测本机已配置的文本模型，只打印结论，不输出密钥。"""
    from film_narrator.core import model_check
    from film_narrator.core.secrets import key_for_base
    from film_narrator.narration.generate import resolve_model
    from film_narrator.studio import model_settings as profiles

    ok = True
    print("文本模型档案")
    for task in profiles.TEXT_TASKS:
        profiles.ensure(task, profiles.seed(task, key_for_base))
        rows, active = profiles.entries(task)
        label = TASK_LABELS.get(task, task)
        if profiles.corrupt(task):
            print(f"  {label}  ✗ 配置文件无法解析：{profiles.path(task)}")
            ok = False
            continue
        if not rows:
            print(f"  {label}  未配置模型档案")
            continue
        for row in rows:
            tag = "（当前生效）" if row["id"] == active else ""
            try:
                base = model_check.validate_base(row["base"])
                model = model_check.validate_model(row["model"])
            except ValueError as exc:
                print(f"  {label}  {row['model']}{tag}  ✗ {exc}")
                ok = False
                continue
            # 方舟的模型名是别名，真实 id 带日期；管线里会映射，探测也必须先映射
            if model_check.provider(base) == "ark":
                model = resolve_model(model)
            good, msg = model_check.probe(model, base, row.get("key") or key_for_base(base))
            print(f"  {label}  {model}{tag}  {'✓' if good else '✗'} {msg}")
            ok = ok and good
    return ok


def doctor(models: bool = False) -> int:
    from film_narrator.core import config as _cfg
    from film_narrator.core import runtime as _rt
    if _cfg.exists():
        _err = _cfg.error()
        print("配置文件 config.toml " + ("解析失败：" + _err if _err else "已加载"))
        for _w in _cfg.warnings():
            print("  ⚠ " + _w)
    else:
        print("配置文件 config.toml 未使用（回落到 secrets.env + <task>.json）")
    root = Path(__file__).resolve()
    while not (root / "pyproject.toml").is_file() and root != root.parent:
        root = root.parent
    py, src = _rt.pipeline_python(root)
    probe = _rt.probe_interpreter(py)
    print(f"流水线解释器 {probe.get('exe') or py} （来源：{src}）")
    if probe.get("python_version"):
        print("  Python", probe["python_version"])
    checks = {cmd: bool(shutil.which(cmd)) for cmd in ("ffmpeg", "ffprobe")}
    for module in _rt.REQUIRED_MODULES:
        checks[module] = module not in probe.get("missing", [module])
    for module in ("edge_tts", "playwright", "requests"):
        checks[module] = importlib.util.find_spec(module) is not None
    checks["默认模型密钥"] = bool(key("DASHSCOPE_API_KEY", "QWEN_API_KEY"))
    checks["Tavily"] = bool(key("TAVILY_API_KEY"))
    if not probe.get("ok"):
        _miss = "、".join(probe.get("missing") or [probe.get("error") or "未知"])
        print(f"  ⚠ 分镜/抽帧子进程缺依赖，界面会启动即报警：{_miss}")
    for name, ready in checks.items():
        print(name, "OK" if ready else "缺失")
    if sys.platform == "win32":
        ocr = shutil.which("tesseract") and importlib.util.find_spec("videocr")
    else:
        ocr = shutil.which("node") and (LIGHT / "node_modules/@arcships/light-ocr").is_dir()
    print("OCR (可选)", "已安装" if ocr else "未检测到")
    ready = all(checks.values())
    if models:
        ready = check_models() and ready
    return int(not ready)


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
