# -*- coding: utf-8 -*-
"""upstream.py — OCR 全部委托给 第三方/Video-Subtitle-OCR（MIT，上游 commit bfb5de20e3af）。

本服务（stdlib http.server，跑在系统 python ≥3.10）只做四件事：
  1) 用上游自己的独立 venv 把它作为子进程拉起来。
     独立 venv 是为依赖隔离：上游带 fastapi/uvicorn/opencv 等重依赖，不并入创作台进程；
     上游代码也用到运行时求值的 3.10+ 语法（如 `response_model=InstallJobInfo | None`）。
  2) 反向代理：浏览器只跟 8800 说话，8801 只监听 127.0.0.1，用户不跳转。
  3) 参数映射：我们的 roi/采样/置信 → 上游的 crop_x/y/w/h/fps/VSO_RAPIDOCR_MIN_SCORE。
  4) 时间范围：上游 create_job【没有】start/end 参数，所以短区间先用 ffmpeg 精切一段
     再上传，产出的 SRT 时间戳整体 +start 还原；长区间直接传全片、事后裁剪 SRT。

不改上游一行代码（MIT 允许原样内置）。
"""
import json, os, re, shutil, socket, subprocess, tempfile, threading, time, bisect
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[2]
UP_DIR = ROOT / "第三方" / "Video-Subtitle-OCR"
_IS_WIN = os.name == "nt"
# 优先用主项目环境（pip install -e ".[pipeline]" 已装好 OCR 依赖）；
# 兼容旧版：若独立 venv 存在且主环境缺包，仍回落到独立 venv。
import sys as _sys
import importlib.util as _ilu

def _has_ocr_deps():
    """主项目环境是否已具备 OCR 所需包。"""
    try:
        for m in ("fastapi", "uvicorn", "cv2", "numpy", "multipart"):
            if _ilu.find_spec(m) is None:
                return False
        return True
    except Exception:
        return False

VENV_PY = Path(_sys.executable) if _has_ocr_deps() else (UP_DIR / ".venv" / ("Scripts/python.exe" if _IS_WIN else "bin/python"))

HOST, PORT = "127.0.0.1", 8801
BROKER = "http://%s:%d" % (HOST, PORT)
UP_ENGINE = os.environ.get("UP_ENGINE", "lightocr")   # 261202：lightocr(Apple原生PP-OCRv6 sidecar)实测最快最省(短片4.4s/0.27GB)；其崩溃根因是旧run()把整窗所有帧band囤进kept→OOM→jetsam，现已改为单趟流式修复。paddle路径也已一并加固(OMP=1+small+rolling-best+分片)备用：export UP_ENGINE=paddle
UP_MODE = os.environ.get("UP_MODE", "balanced")
LIGHTOCR_PORT = int(os.environ.get("LIGHTOCR_PORT", "8802"))
LIGHTOCR_DIR = UP_DIR.parent / "lightocr-sidecar"
_lightocr_proc_note = ""          # fast | balanced | accurate
MIN_SCORE = float(os.environ.get("VSO_RAPIDOCR_MIN_SCORE", "0.70"))                                       # 区间占全片不足 60% 才精切，否则直接传全片

_lock = threading.Lock()
_proc = None
_last_spawn_err = ""

SETUP_PROFILE = os.environ.get("UP_PROFILE", "core")   # 上游 web 依赖档；LightOCR 引擎由 node sidecar 运行时装
AUTO_SETUP = os.environ.get("UP_AUTO_SETUP", "1") not in {"0", "false", "no"}
_TMPDIR = tempfile.gettempdir() if _IS_WIN else "/tmp"   # mac/Linux 维持原 /tmp，仅 Windows 用系统临时目录
SETUP_LOG = Path(_TMPDIR) / "upstream_setup.log"
UP_LOG = Path(_TMPDIR) / "upstream_8801.log"
_setup = {"running": False, "done": False, "err": "", "code": None,
          "started": 0.0, "finished": 0.0, "tail": []}


_inst_cache = (0.0, False)


def installed(force=False):
    """上游依赖是否真的可用。

    ⚠ 不能用 VENV_PY.exists() 判断：`python -m venv` 在 pip 安装【之前】就把目录和
      .venv/bin/python 建好了，那时依赖还没装，spawn uvicorn 会立刻退出。
    判据 = .ready 标记（setup 脚本成功后写）或真的能 import 上游的运行时依赖。"""
    global _inst_cache
    now = time.time()
    if not force and now - _inst_cache[0] < 5.0:
        return _inst_cache[1]
    ok = False
    if VENV_PY.exists():
        if (UP_DIR / ".venv" / ".ready").exists():
            ok = True
        else:
            try:
                probe = ("import fastapi, uvicorn, cv2, numpy, multipart;"
                         "import rapidocr_onnxruntime, onnxruntime" if UP_ENGINE == "onnxruntime"
                         else "import fastapi, uvicorn, cv2, numpy, multipart;import paddle, paddleocr" if UP_ENGINE == "paddle"
                         else "import fastapi, uvicorn, cv2, numpy, multipart")
                r = subprocess.run([str(VENV_PY), "-c", probe],
                                   cwd=str(UP_DIR), capture_output=True, timeout=25)
                ok = (r.returncode == 0)
            except Exception:
                ok = False
    _inst_cache = (now, ok)
    return ok


def setup_running():
    return bool(_setup["running"])


def setup_status():
    tail = []
    try:
        if SETUP_LOG.exists():
            tail = SETUP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
    except Exception:
        pass
    return {"running": _setup["running"], "done": _setup["done"], "err": _setup["err"],
            "code": _setup["code"], "profile": SETUP_PROFILE,
            "elapsed": round(time.time() - _setup["started"], 1) if _setup["running"] else
                       (round(_setup["finished"] - _setup["started"], 1) if _setup["done"] else 0.0),
            "tail": tail}


def _watch_setup(p):
    try:
        code = p.wait()
        _setup["code"] = code
        _setup["done"] = True
        if code != 0:
            _setup["err"] = "安装脚本退出码 %s" % code
    except Exception as ex:
        _setup["err"] = str(ex)[:200]
        _setup["done"] = True
    finally:
        _setup["running"] = False
        _setup["finished"] = time.time()


def start_setup(profile=None):
    """后台跑 setup_上游.sh。返回 True 表示已开始（或已就绪无需开始）。"""
    global _setup
    if VENV_PY.exists():
        return True
    if _setup["running"]:
        return True
    if _IS_WIN:
        script = UP_DIR / "scripts" / "install.ps1"
        if not script.exists():
            _setup.update(running=False, done=True, err="缺少 %s" % script)
            return False
        prof = profile or "core"          # Windows 上游 web 用 core 依赖；lightocr 引擎走 node sidecar
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(script), "-Profile", prof]
    else:
        script = UP_DIR / "scripts" / "install.sh"
        if not script.exists():
            _setup.update(running=False, done=True, err="缺少 %s" % script)
            return False
        prof = profile or "core"          # 与 setup ocr 一致：只装上游 web 依赖，引擎走 node sidecar
        cmd = ["bash", str(script), "--profile", prof]
    try:
        SETUP_LOG.write_text("", encoding="utf-8")
        logf = SETUP_LOG.open("ab", buffering=0)
        popen_kw = {} if _IS_WIN else {"start_new_session": True}
        p = subprocess.Popen(cmd, cwd=str(UP_DIR),
                             stdout=logf, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, **popen_kw)
        _setup = {"running": True, "done": False, "err": "", "code": None,
                  "started": time.time(), "finished": 0.0, "tail": []}
        threading.Thread(target=_watch_setup, args=(p,), daemon=True).start()
        return True
    except Exception as ex:
        _setup.update(running=False, done=True, err=str(ex)[:200])
        return False


# ────────────────────────── 子进程生命周期 ──────────────────────────
def _log_tail(path, n=3):
    try:
        p = Path(path)
        return p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:] if p.exists() else []
    except Exception:
        return []


def _port_open():
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex((HOST, PORT)) == 0


def healthy():
    if not _port_open():
        return False
    try:
        with urllib.request.urlopen(BROKER + "/api/health", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def ensure():
    """拉起上游服务；已就绪则直接返回 True。"""
    global _proc, _last_spawn_err
    if healthy():
        return True
    with _lock:
        if healthy():
            return True
        if not installed():
            if AUTO_SETUP and start_setup():
                _last_spawn_err = "首次使用：正在自动安装 OCR 依赖（后台，约 2~5 分钟）"
            else:
                _last_spawn_err = ("上游 venv 未创建，且自动安装已关闭"
                                   "（UP_AUTO_SETUP=0）。可手动运行 第三方/Video-Subtitle-OCR/setup_上游.sh")
            return False
        env = dict(os.environ)
        env.update(
            VSO_ALLOW_WEB_INSTALL="0",              # 不允许在页面里 pip 装东西
            VSO_MAX_UPLOAD_MB="20480",              # 默认 4096，避免大文件 413
            VSO_RAPIDOCR_MIN_SCORE=str(MIN_SCORE),
            PYTHONUNBUFFERED="1",
            # 关键修复：NumPy2.2.1 + OpenBLAS 多线程在整片 OCR 时 SIGSEGV 打死 broker
            # （崩溃报告 _aligned_contig_cast_ubyte_to_float/astype）。强制单线程 BLAS 即不再崩。
            OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
            NUMEXPR_NUM_THREADS="1", PADDLE_NUM_THREADS="1",
        )
        logf = open(str(UP_LOG), "ab", buffering=0)
        popen_kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                    if _IS_WIN else {"start_new_session": True})
        _proc = subprocess.Popen(
            [str(VENV_PY), "-m", "uvicorn", "app.main:app",
             "--host", HOST, "--port", str(PORT), "--log-level", "warning"],
            cwd=str(UP_DIR), env=env, stdout=logf, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, **popen_kw)
        for _ in range(90):                          # 最多等 45s（首次要加载 OCR 模型）
            if healthy():
                _last_spawn_err = ""
                return True
            if _proc.poll() is not None:
                _last_spawn_err = "上游进程已退出：%s" % (" / ".join(_log_tail(str(UP_LOG), 3)))[:220]
                return False
            time.sleep(0.5)
        _last_spawn_err = "上游服务启动超时（45s）：%s" % (" / ".join(_log_tail(str(UP_LOG), 3)))[:220]
        return False


def spawn_error():
    return _last_spawn_err


def stop():
    """停掉上游子进程。VSO_RAPIDOCR_MIN_SCORE（我们的"置信"）是上游 import 时读的
       环境变量，只能重启才生效，所以改置信度时走这里。"""
    global _proc
    with _lock:
        if _proc and _proc.poll() is None:
            try:
                os.killpg(os.getpgid(_proc.pid), 15)
                _proc.wait(timeout=8)
            except Exception:
                try:
                    _proc.kill()
                except Exception:
                    pass
        _proc = None


def set_min_score(v):
    """改置信下限并重启上游。"""
    global MIN_SCORE
    MIN_SCORE = float(max(0.05, min(0.99, float(v))))
    stop()
    return MIN_SCORE


def restart():
    return ensure()


# ────────────────────────── HTTP（stdlib，不引新依赖）──────────────────────────
def _get(path, timeout=10):
    with urllib.request.urlopen(BROKER + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _multipart(fields, file_field, file_path, chunk=1 << 20):
    """手工拼 multipart/form-data（stdlib，不引 requests/httpx）。

    正确的分帧是：
        --BOUNDARY CRLF
        Content-Disposition: form-data; name="k" CRLF
        CRLF
        value CRLF
    之前把 boundary 和第一个头之间少了 CRLF，写成了 "BOUNDARYContent-Disposition…"，
    上游直接断连（Broken pipe）。"""
    b = "----upstream" + os.urandom(8).hex()
    B = ("--" + b).encode()
    CRLF = b"\r\n"

    def part(k, v):
        return (B + CRLF
                + ('Content-Disposition: form-data; name="%s"' % k).encode("utf-8") + CRLF + CRLF
                + str(v).encode("utf-8") + CRLF)

    head = (B + CRLF
            + ('Content-Disposition: form-data; name="%s"; filename="%s"'
               % (file_field, Path(file_path).name)).encode("utf-8") + CRLF
            + b"Content-Type: application/octet-stream" + CRLF + CRLF)
    # 文件内容之后必须先补 CRLF：multipart 的分隔符必须出现在"行首"，
    # 否则解析器认为 file 字段缺失（实测上游返回 422 {"loc":["body","file"],"msg":"Field required"}）
    tail = CRLF + B + b"--" + CRLF
    fsize = Path(file_path).stat().st_size
    total = sum(len(part(k, v)) for k, v in fields.items() if v is not None) + len(head) + fsize + len(tail)

    def body():
        for k, v in fields.items():
            if v is not None:
                yield part(k, v)
        yield head
        with open(file_path, "rb") as f:
            while True:
                d = f.read(chunk)
                if not d:
                    break
                yield d
        yield tail

    req = urllib.request.Request(BROKER + "/api/jobs", data=body(), method="POST",
                                 headers={"Content-Type": "multipart/form-data; boundary=" + b,
                                          "Content-Length": str(total)})
    with urllib.request.urlopen(req, timeout=1800) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ────────────────────────── 时间范围：ffmpeg 精切 ──────────────────────────
def probe_duration(p):
    try:
        o = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(p)], capture_output=True, text=True).stdout
        return float(o.strip())
    except Exception:
        return 0.0


# ────────────────────────── SRT 时间戳平移 / 裁剪 ──────────────────────────
_TS = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")


# ────────────────────────── 对外：提交 / 状态 / 取结果 ──────────────────────────

def _find_node():
    """定位一个 >=22 的 node：PATH → nvm → 常见托管运行时目录。"""
    import shutil as _sh
    cand = [_sh.which("node")] if _sh.which("node") else []
    cand += [str(Path.home()/".nvm/versions/node/v24.21.0/bin/node"),
             # 以下为已知托管运行时的实际安装位置，仅作候选探测路径，删掉会让这些
             # 环境下只在该目录装了 node 的机器找不到运行时（OCR 起不来）
             str(Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node")]
    for n in cand:
        if not n:
            continue
        try:
            v = subprocess.run([n, "-v"], capture_output=True, text=True, timeout=8).stdout.strip()
            major = int(v.lstrip("v").split(".")[0]) if v else 0
            if major >= 22:
                return n
        except Exception:
            continue
    return None


def _win_start_sidecar(node, env):
    """Windows：无 fork/setsid，先按需 npm 装依赖，再 detached 后台起 node sidecar.mjs。"""
    here = str(LIGHTOCR_DIR)
    log = open(str(Path(_TMPDIR) / "lightocr_sidecar.log"), "a")
    if not (LIGHTOCR_DIR / "node_modules" / "@arcships" / "light-ocr").is_dir():
        npm = os.path.join(os.path.dirname(node), "npm.cmd")
        subprocess.run([npm, "install", "--registry=https://registry.npmmirror.com"],
                       cwd=here, stdout=log, stderr=log, timeout=600)
    DETACHED = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([node, "sidecar.mjs"], cwd=here, stdout=log, stderr=log,
                     stdin=subprocess.DEVNULL, env=env, creationflags=DETACHED)


def _lightocr_health():
    try:
        import urllib.request as _u
        with _u.urlopen("http://127.0.0.1:%d/health" % LIGHTOCR_PORT, timeout=4) as r:
            return bool(json.loads(r.read().decode()).get("ok"))
    except Exception:
        return False


def ensure_lightocr(timeout=40.0):
    """确保 node light-ocr sidecar 常驻可用；起不来返回 False（调用方回退 paddle）。"""
    global _lightocr_proc_note
    if _lightocr_health():
        return True
    node = _find_node()
    if not node:
        _lightocr_proc_note = "未找到 Node>=22"
        return False
    launcher = LIGHTOCR_DIR / "launch_sidecar.py"
    if not launcher.exists():
        _lightocr_proc_note = "缺少 launch_sidecar.py"
        return False
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(node) + os.pathsep + env.get("PATH", "")
    env["NODE_BIN"] = node
    env["LIGHTOCR_PORT"] = str(LIGHTOCR_PORT)
    try:
        if _IS_WIN:
            _win_start_sidecar(node, env)
        else:
            subprocess.run([str(VENV_PY) if VENV_PY.exists() else "python3", str(launcher)],
                           cwd=str(LIGHTOCR_DIR), env=env, timeout=20)
    except Exception as e:
        _lightocr_proc_note = "启动失败:%s" % str(e)[:120]
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _lightocr_health():
            _lightocr_proc_note = ""
            return True
        time.sleep(1.0)
    _lightocr_proc_note = _lightocr_proc_note or "sidecar 启动超时"
    return False


def submit(video, roi, start=0.0, end=0.0, sample=0.3, conf=0.70, language="zh_en", mode=None, engine=None, zone_mode="auto", restart=False):
    """向上游提交一个 OCR 任务。

    时间戳来源：上游已被打上 PTS 补丁（app/pts.py + processing.py 的 _extract_frames），
    它自己就按【真实解码 PTS】选帧并输出真实 PTS，所以这里
      · 不做 ffmpeg 预切片（预切会改写时间线，破坏 PTS 精确性）
      · 不做任何事后时间戳映射
    起/止通过 time_start/time_end 直接传给上游。
    """
    if not ensure():
        raise RuntimeError(spawn_error() or "上游服务不可用")
    _eng = engine or UP_ENGINE
    if _eng == "lightocr" and not ensure_lightocr():
        raise RuntimeError("light-ocr sidecar 启动失败：node sidecar(:8802) 未就绪。paddle/onnx 已从本 web 移除。")
    xywh = [float(t) for t in str(roi).split(",")]
    assert len(xywh) == 4, "roi 需要 x,y,w,h 四个百分比值"
    s = max(0.0, float(start or 0))
    e = float(end or 0)
    fps = round(1.0 / max(0.1, float(sample or 0.3)), 4)
    # 只发 lightocr 真正读取的字段（其余死参数已删）
    fields = {
        "fps": fps, "similarity": 0.72, "min_length": 2,
        "crop_x": xywh[0] / 100.0, "crop_y": xywh[1] / 100.0,
        "crop_w": xywh[2] / 100.0, "crop_h": xywh[3] / 100.0,
        "time_start": round(s, 3), "time_end": round(e, 3),
        "conf_threshold": float(conf),
        "zone_mode": zone_mode or "auto",
        "restart": "true" if restart else "false",
        "llm_correction": "false",
    }
    info = _multipart(fields, "file", video)
    return {"job_id": info["id"], "offset": 0.0, "tmp": None, "whole": True,
            "start": s, "end": e, "engine": info.get("engine"),
            "status": info.get("status"), "ts": "decoded-pts(上游原生)",
            "fps": fps, "similarity": 0.72}


_STATUS_MAP = {"queued": "排队中", "running": "识别中", "done": "已完成",
               "failed": "失败", "canceled": "已停止"}


def job_info(job_id):
    """上游 JobInfo 原样返回，含 options（autotune 实际算出的 fps/similarity/batch）。"""
    return _get("/api/jobs/%s" % job_id)


def status(job_id):
    j = _get("/api/jobs/%s" % job_id)
    return {"state": _STATUS_MAP.get(j.get("status"), j.get("status") or ""),
            "raw_status": j.get("status"), "running": j.get("status") in ("queued", "running"),
            "pct": round(float(j.get("progress") or 0) * 100, 1),
            "phase": j.get("phase") or "", "message": j.get("message") or "",
            "err": j.get("error") or "", "engine": j.get("engine") or ""}


def status_soft(job_id):
    """status() 的容错版：网络抖动/超时返回 {"transient": True}，任务不存在返回 {"gone": True}。

    上游服务忙或瞬时不可达时，调用方应继续等待而不是把任务判死——
    否则本地状态回滚、用户重点开始，会在上游排队出一堆重复任务。
    """
    try:
        return status(job_id)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"gone": True, "raw_status": "missing", "running": False, "pct": 0,
                    "state": "", "phase": "", "message": "",
                    "err": "上游任务不存在（404）", "engine": ""}
        return {"transient": True, "err": str(e)[:120]}
    except Exception as e:
        return {"transient": True, "err": str(e)[:120]}


def rows(job_id, limit=300):
    """上游的 OCR 样本日志：timestamp/text/empty/reused/reviewed/diff"""
    d = _get("/api/jobs/%s/ocr-log?limit=%d" % (job_id, min(max(1, limit), 300)))
    return d.get("rows") or []


def collect(job_id, out_path, offset=0.0, pts=None, orig_pts=None, j0=0):
    """下载上游产出的 SRT 并落到我们的目标路径。

    时间戳不再做任何加工：上游（打过 PTS 补丁后）输出的每一秒都来自真实解码帧 PTS。
    offset/pts/orig_pts/j0 参数保留只为兼容旧调用点，已不参与计算。
    """
    u = BROKER + "/api/jobs/%s/download/srt" % job_id
    with urllib.request.urlopen(u, timeout=300) as r:
        text = r.read().decode("utf-8", "replace")
    p = Path(out_path); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return (text.count("-->") if text.strip() else 0), str(p)


def cancel(job_id):
    try:
        req = urllib.request.Request(BROKER + "/api/jobs/%s/cancel" % job_id, data=b"{}",
                                     method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            json.loads(r.read().decode("utf-8", "replace"))
        return True
    except Exception:
        return False


def cleanup(tmp_path):
    if tmp_path:
        try:
            shutil.rmtree(Path(tmp_path).parent, ignore_errors=True)
        except Exception:
            pass


def health():
    """上游 /api/health：worker_count / worker_source / cpu_threads /
       total_memory_gb / available_memory_gb / queue_size / max_upload_mb。
       这就是上游 resource_planner 的实测输出，直接拿给我们的界面显示。"""
    try:
        return _get("/api/health", timeout=8)
    except Exception as ex:
        return {"status": "down", "_err": str(ex)[:160]}


def engines():
    try:
        return _get("/api/engines", timeout=8)
    except Exception as ex:
        return [{"_err": str(ex)}]
