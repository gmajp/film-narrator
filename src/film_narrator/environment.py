"""Offline diagnostics and explicit installation of optional OCR dependencies."""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

from film_narrator.core.secrets import key

LIGHT = Path(__file__).parent / "studio" / "lightocr"


TASK_LABELS = {"cast": "角色表", "narration": "解说稿", "match": "画面匹配"}


def check_models() -> bool:
    """逐个探测本机已配置的文本模型，只打印结论，不输出密钥。"""
    from film_narrator.core import config as _cfg
    from film_narrator.core import model_check
    from film_narrator.core.secrets import key_for_base
    from film_narrator.narration.generate import resolve_model
    from film_narrator.studio import model_registry as profiles

    ok = True
    print("文本模型清单（config.toml 的 [[models]]）")
    if _cfg.error():
        print(f"  ✗ 配置文件无法解析：{_cfg.CONFIG_PATH}")
        return False
    rows = profiles.pool()
    if not rows:
        print("  未配置模型：在网页「设置 · 大模型设置」添加，或直接编辑 config.toml")
        return True
    used = {profiles.active(t) for t in profiles.TEXT_TASKS}
    for row in rows:
        who = "、".join(TASK_LABELS[t] for t in profiles.TEXT_TASKS
                        if profiles.active(t) == row["model"])
        tag = f"（{who} 正在使用）" if row["model"] in used else ""
        try:
            base = model_check.validate_base(row["base"])
            model = model_check.validate_model(row["model"])
        except ValueError as exc:
            print(f"  {row['model']}{tag}  ✗ {exc}")
            ok = False
            continue
        # 方舟的模型名是别名，真实 id 带日期；管线里会映射，探测也必须先映射
        if model_check.provider(base) == "ark":
            model = resolve_model(model)
        good, msg = model_check.probe(model, base, row.get("key") or key_for_base(base))
        print(f"  {model}{tag}  {'✓' if good else '✗'} {msg}")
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
        print("配置文件 config.toml 未找到：模型与密钥均视为未配置")
    root = Path(__file__).resolve()
    while not (root / "pyproject.toml").is_file() and root != root.parent:
        root = root.parent
    py, src = _rt.pipeline_python(root)
    probe = _rt.probe_interpreter(py)
    print(f"流水线解释器 {probe.get('exe') or py} （来源：{src}）")
    if probe.get("python_version"):
        print("  Python", probe["python_version"])
    checks = {cmd: bool(shutil.which(cmd)) for cmd in ("ffmpeg", "ffprobe")}
    # 渲染烧字幕需 libass：homebrew 精简版 ffmpeg 无，需 brew install ffmpeg-full
    checks["ffmpeg-libass"] = _ffmpeg_has_subtitles_filter()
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
        _up_py = (Path(__file__).resolve().parents[2] / "第三方" / "Video-Subtitle-OCR"
                  / ".venv" / "Scripts" / "python.exe")
        ocr = _up_py.exists() and shutil.which("node")
    else:
        ocr = shutil.which("node") and (LIGHT / "node_modules/@arcships/light-ocr").is_dir()
    print("OCR (可选)", "已安装" if ocr else "未检测到")
    ready = all(checks.values())
    if models:
        ready = check_models() and ready
    return int(not ready)


def _ffmpeg_has_subtitles_filter():
    """任一候选 ffmpeg 具备 subtitles(libass) 滤镜即通过。

    候选顺序：FILM_NARRATOR_FFMPEG → ffmpeg-full(keg-only) → PATH。
    """
    cands = [
        os.environ.get("FILM_NARRATOR_FFMPEG"),
        "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
        shutil.which("ffmpeg"),
    ]
    for exe in cands:
        if not exe or not os.path.isfile(exe):
            continue
        try:
            r = subprocess.run([exe, "-hide_banner", "-h", "filter=subtitles"],
                               capture_output=True, text=True, timeout=10)
            if "Filter subtitles" in (r.stdout or ""):
                return True
        except Exception:
            continue
    return False


def _upstream_python_ok():
    """校验能建上游 venv 的 python 版本在 3.10–3.12。
    按各平台上游安装脚本实际会用的解释器来查：Windows 用 python/py，其余用 python3/python。
    返回 (ok, 描述)。"""
    cands = ["python", "py"] if os.name == "nt" else ["python3", "python"]
    found = []
    for c in cands:
        exe = shutil.which(c)
        if not exe:
            continue
        args = [exe] + (["-3"] if c == "py" else []) + \
            ["-c", "import sys;print('%d.%d' % sys.version_info[:2])"]
        try:
            v = subprocess.check_output(args, text=True, timeout=15).strip()
            major, minor = (int(x) for x in v.split(".")[:2])
        except Exception:
            continue
        found.append((c, v))
        if (3, 10) <= (major, minor) <= (3, 12):
            return True, f"{c} = {v}"
    if found:
        return False, "找到 " + "、".join(f"{c}={v}" for c, v in found) + "，但均不在 3.10–3.12"
    return False, "未找到可调用的 python3/python"


def setup_ocr() -> int:
    ok, desc = _upstream_python_ok()
    if not ok:
        print(f"上游 OCR 需要 Python 3.10–3.12 来建虚拟环境，当前{desc}。")
        print("请安装 Python 3.10–3.12 并使其在 PATH 中可调用后重试。")
        return 1
    print(f"使用 Python：{desc}")
    if sys.platform == "win32":
        # Windows 走"上游"Video-Subtitle-OCR（lightocr sidecar）：装上游 web 依赖；
        # 引擎 @arcships/light-ocr 由 node sidecar 在首次识别时自动 npm 安装。
        ps = (Path(__file__).resolve().parents[2] / "第三方" / "Video-Subtitle-OCR"
              / "scripts" / "install.ps1")
        if not ps.exists():
            print(f"找不到上游安装脚本 {ps}")
            return 1
        return subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                "-File", str(ps), "-Profile", "core"])
    if not shutil.which("node") or not shutil.which("npm"):
        print("请先安装 Node.js 22 或更新版本及 npm")
        return 1
    if int(subprocess.check_output(["node", "-p", "process.versions.node.split('.')[0]"])) < 22:
        print("需要 Node.js 22 或更新版本")
        return 1
    # 建上游 venv（web 依赖），与运行时/preflight 检查的 第三方/.../.venv 一致；
    # LightOCR 引擎(@arcships/light-ocr)由 node sidecar 在首次识别时自动 npm 安装。
    sh = (Path(__file__).resolve().parents[2] / "第三方" / "Video-Subtitle-OCR"
          / "scripts" / "install.sh")
    if not sh.exists():
        print(f"找不到上游安装脚本 {sh}")
        return 1
    return subprocess.call(["bash", str(sh), "--profile", "core"])


def preflight():
    """启动前检查，返回 (blocking, warnings)：blocking 非空则拒绝启动；warnings 仅提示不阻断。

    设计原则：
      - 能自动修的（OCR 依赖）→ 启动时自动装，不拦用户
      - 必须用户做的（装 ffmpeg、装 Node.js）→ 硬拦
      - 可以后补的（API key）→ 降级为警告，页面能打开，用时再提醒
    """
    from film_narrator.core import runtime as _rt

    problems = []
    warnings = []
    if sys.version_info < (3, 10):
        problems.append("Python 版本过低：需要 3.10 或更高（推荐 3.12）")
    for cmd in ("ffmpeg", "ffprobe"):
        if not shutil.which(cmd):
            problems.append(f"缺少 {cmd}：请安装 FFmpeg 并加入 PATH")

    root = Path(__file__).resolve()
    while not (root / "pyproject.toml").is_file() and root != root.parent:
        root = root.parent
    py, _src = _rt.pipeline_python(root)
    probe = _rt.probe_interpreter(py)
    if not probe.get("ok"):
        miss = "、".join(probe.get("missing") or [probe.get("error") or "未知"])
        problems.append(f"流水线依赖缺失：{miss}（运行 python -m pip install -e \".[pipeline]\"）")

    # OCR：Python 依赖已并入 [pipeline]；Node.js sidecar 依赖需单独装。
    # 容器默认外置字幕，跳过该项。
    if os.environ.get("FILM_NARRATOR_CONTAINER") != "1":
        if not shutil.which("node"):
            problems.append("缺少 Node.js：OCR 引擎需要 Node.js 22+，请安装后重试")
        elif not shutil.which("npm"):
            problems.append("缺少 npm：请安装 Node.js 22+（自带 npm）")
        else:
            sidecar_deps = LIGHT / "node_modules" / "@arcships" / "light-ocr"
            if not sidecar_deps.is_dir():
                print("\n📦 正在安装 OCR 引擎依赖（npm install，约 10-30 秒）...")
                ret = subprocess.run(["npm", "install", "--registry=https://registry.npmmirror.com"],
                                     cwd=str(LIGHT), capture_output=True).returncode
                if ret == 0:
                    print("✅ OCR 引擎依赖安装完成\n")
                else:
                    problems.append(
                        "OCR 引擎 npm 依赖安装失败，"
                        "请检查网络后运行: film-narrator setup ocr")

    # 密钥检查：降级为警告（页面能打开，功能入口会提示）
    if not key("DASHSCOPE_API_KEY", "QWEN_API_KEY"):
        warnings.append("未配置百炼/通义密钥：剧本生成不可用。"
                        "在 ~/.film-narrator/config.toml 的 [providers.dashscope] 填 api_key，"
                        "或在创作台设置页填写")
    if not key("TAVILY_API_KEY"):
        warnings.append("未配置 Tavily 密钥：角色表生成不可用（联网核验必需）。"
                        "在 config.toml 的 [tavily] 填 api_key，或在创作台设置页填写")

    return problems, warnings
