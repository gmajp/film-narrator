from __future__ import annotations

import queue
import json
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import (
    ALLOW_WEB_INSTALL,
    ALLOWED_VIDEO_SUFFIXES,
    CPU_THREADS,
    JOBS_DIR,
    MAX_UPLOAD_MB,
    RESOURCE_PLAN,
    STATIC_DIR,
    WORKER_COUNT,
    ensure_data_dirs,
)
from app.ffmpeg_tools import ffmpeg_exe
from app.installer import (
    INSTALL_HEADER,
    INSTALL_HEADER_VALUE,
    InstallerBusyError,
    InstallerError,
    get_current_install,
    list_install_profiles,
    start_install,
)
from app.job_store import JobRecord, store
from app.llm_correction import LlmCorrectionError, test_llm_connection
from app.models import (
    EngineInfo,
    HealthInfo,
    InstallJobInfo,
    InstallProfileInfo,
    JobInfo,
    JobOptions,
    LlmConfigInfo,
    LlmConfigUpdate,
    LlmTestResult,
    OcrLogInfo,
    OcrLogRow,
)
from app.processing import process_job
from app.user_config import get_llm_config, reset_llm_config, save_llm_config


APP_VERSION = "1.7.1"
job_queue: queue.Queue[JobRecord] = queue.Queue()


@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_data_dirs()
    store.load_from_disk(JOBS_DIR)
    for index in range(WORKER_COUNT):
        worker = threading.Thread(target=_worker_loop, name=f"ocr-worker-{index + 1}", daemon=True)
        worker.start()
    yield


app = FastAPI(title="Video Subtitle OCR", version=APP_VERSION, lifespan=lifespan)


@app.get("/api/health", response_model=HealthInfo)
def health() -> HealthInfo:
    ffmpeg_path: str | None = None
    ffmpeg_error: str | None = None
    try:
        ffmpeg_path = ffmpeg_exe()
    except Exception as exc:
        ffmpeg_error = str(exc)

    return HealthInfo(
        status="ok" if ffmpeg_path else "degraded",
        version=APP_VERSION,
        queue_size=job_queue.qsize(),
        worker_count=WORKER_COUNT,
        worker_source=RESOURCE_PLAN.worker_source,
        max_workers=RESOURCE_PLAN.max_workers,
        cpu_count=RESOURCE_PLAN.cpu_count,
        cpu_threads=CPU_THREADS,
        total_memory_gb=RESOURCE_PLAN.total_memory_gb,
        available_memory_gb=RESOURCE_PLAN.available_memory_gb,
        estimated_worker_memory_gb=RESOURCE_PLAN.estimated_worker_memory_gb,
        max_upload_mb=MAX_UPLOAD_MB,
        ffmpeg_available=bool(ffmpeg_path),
        ffmpeg_path=ffmpeg_path,
        ffmpeg_error=ffmpeg_error,
    )


@app.get("/api/engines", response_model=list[EngineInfo])
def engines() -> list[EngineInfo]:
    # 本 web 只用 lightocr（node sidecar, PP-OCRv6, cpu 档, 离线）
    from app import lightocr_backend as _lo
    ok = _lo._sidecar_up()
    return [EngineInfo(
        id="lightocr", name="light-ocr (PP-OCRv6, Apple 原生)",
        available=ok, default=True,
        description="常驻 node sidecar 整行识别，中英齐全、无碎词框。",
        reason=None if ok else "sidecar 未就绪（node 8802 未启动）",
        install_hint=None if ok else "启动 lightocr-sidecar/sidecar.mjs",
    )]


@app.get("/api/install/profiles", response_model=list[InstallProfileInfo])
def install_profiles() -> list[InstallProfileInfo]:
    return [InstallProfileInfo(**profile) for profile in list_install_profiles()]


@app.get("/api/install/current", response_model=InstallJobInfo | None)
def current_install() -> InstallJobInfo | None:
    job = get_current_install()
    return InstallJobInfo(**job) if job else None


@app.get("/api/config/llm", response_model=LlmConfigInfo)
def read_llm_config() -> LlmConfigInfo:
    return LlmConfigInfo(**get_llm_config(include_secret=False))


@app.put("/api/config/llm", response_model=LlmConfigInfo)
def update_llm_config(config: LlmConfigUpdate) -> LlmConfigInfo:
    return LlmConfigInfo(**save_llm_config(config.model_dump()))


@app.post("/api/config/llm/reset", response_model=LlmConfigInfo)
def reset_saved_llm_config() -> LlmConfigInfo:
    return LlmConfigInfo(**reset_llm_config())


@app.post("/api/config/llm/test", response_model=LlmTestResult)
def test_saved_or_submitted_llm_config(config: LlmConfigUpdate) -> LlmTestResult:
    saved = get_llm_config(include_secret=True)
    provider = _normalize_llm_provider(config.provider or str(saved.get("provider") or "openai"))
    model = (config.model or str(saved.get("model") or "")).strip()
    base_url = (config.base_url or str(saved.get("base_url") or "")).strip()
    api_key = "" if provider == "ollama" else (config.api_key or str(saved.get("api_key") or "")).strip()
    try:
        result = test_llm_connection(provider, model, base_url, api_key)
    except LlmCorrectionError as exc:
        return LlmTestResult(ok=False, message=str(exc), provider=provider, model=model)
    except Exception as exc:
        return LlmTestResult(ok=False, message=f"Connection test failed: {exc}", provider=provider, model=model)
    return LlmTestResult(ok=True, message="LLM connection test passed.", **result)


@app.post("/api/install/{profile}", response_model=InstallJobInfo)
def install_engine(profile: str, request: Request) -> InstallJobInfo:
    _guard_install_request(request)
    try:
        job = start_install(profile)
    except InstallerBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InstallerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return InstallJobInfo(**job)


@app.post("/api/jobs", response_model=JobInfo)
async def create_job(
    file: UploadFile = File(...),
    fps: float = Form(3.3),
    similarity: float = Form(0.72),
    min_length: int = Form(2),
    conf_threshold: float = Form(0.75),
    crop_x: float | None = Form(None),
    crop_y: float | None = Form(None),
    crop_w: float | None = Form(None),
    crop_h: float | None = Form(None),
    time_start: float = Form(0.0),
    time_end: float = Form(0.0),
    zone_mode: str = Form("auto"),
    restart: bool = Form(False),
    llm_correction: bool = Form(False),
    llm_provider: str = Form("openai"),
    llm_model: str = Form(""),
    llm_base_url: str = Form(""),
    llm_api_key: str = Form(""),
) -> JobInfo:
    filename = Path(file.filename or "video").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_VIDEO_SUFFIXES:
        raise HTTPException(status_code=400, detail="Unsupported video format")
    # 唯一引擎 = lightocr（node sidecar, PP-OCRv6, 内置中英自动识别）；强制 ROI。
    if None in (crop_x, crop_y, crop_w, crop_h):
        raise HTTPException(status_code=400, detail="缺少字幕区域(ROI)：请先在页面框选再识别")
    from app import lightocr_backend as _lo
    if not _lo._sidecar_up():
        raise HTTPException(status_code=400,
                            detail="light-ocr sidecar 未就绪：请确认 node sidecar(:8802) 已随 web 启动")
    if zone_mode not in {"single", "dual", "auto"}:
        zone_mode = "auto"

    job_id = uuid.uuid4().hex
    job_dir = JOBS_DIR / job_id
    input_dir = job_dir / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    input_path = input_dir / filename
    size = 0
    with input_path.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_MB * 1024 * 1024:
                raise HTTPException(status_code=413, detail=f"File exceeds {MAX_UPLOAD_MB}MB limit")
            out.write(chunk)
    try:
        saved_llm = get_llm_config(include_secret=True)
        effective_llm_provider = _normalize_llm_provider(llm_provider or str(saved_llm.get("provider") or "openai"))
        effective_llm_model = (llm_model or str(saved_llm.get("model") or "")).strip()
        effective_llm_base_url = (llm_base_url or str(saved_llm.get("base_url") or "")).strip()
        effective_llm_api_key = (llm_api_key or str(saved_llm.get("api_key") or "")).strip()
        options = JobOptions(
            engine="lightocr", fps=fps, similarity=similarity, min_length=min_length,
            conf_threshold=conf_threshold, crop_x=crop_x, crop_y=crop_y, crop_w=crop_w, crop_h=crop_h,
            time_start=time_start, time_end=time_end, zone_mode=zone_mode, restart=restart,
            llm_correction=llm_correction, llm_provider=effective_llm_provider,
            llm_model=effective_llm_model, llm_base_url=effective_llm_base_url,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record = JobRecord(
        id=job_id, filename=filename, input_path=str(input_path), job_dir=str(job_dir),
        options=options.model_dump(),
        secrets={"llm_api_key": effective_llm_api_key} if effective_llm_api_key else {},
    )
    store.add(record)
    job_queue.put(record)
    return store.to_info(record)


@app.get("/api/jobs", response_model=list[JobInfo])
def list_jobs(limit: int = 30) -> list[JobInfo]:
    limit = min(max(limit, 1), 100)
    return [store.to_info(job) for job in store.list_recent(limit)]


@app.delete("/api/jobs")
def clear_jobs_history() -> dict[str, Any]:
    count = store.clear_history()
    return {"status": "ok", "cleared": count}


@app.get("/api/jobs/{job_id}", response_model=JobInfo)
def get_job(job_id: str) -> JobInfo:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return store.to_info(job)


@app.post("/api/jobs/{job_id}/cancel", response_model=JobInfo)
def cancel_job(job_id: str) -> JobInfo:
    job = store.cancel(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return store.to_info(job)


@app.get("/api/jobs/{job_id}/ocr-log", response_model=OcrLogInfo)
def read_ocr_log(job_id: str, limit: int = 80) -> OcrLogInfo:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if not job.ocr_log_path.exists():
        return OcrLogInfo(rows=[], total=0)

    limit = min(max(limit, 1), 300)
    raw_lines = job.ocr_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    rows: list[OcrLogRow] = []
    for line in raw_lines[-limit:]:
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        rows.append(OcrLogRow(**data))
    return OcrLogInfo(rows=rows, total=len(raw_lines))


@app.get("/api/jobs/{job_id}/download/{kind}")
def download(job_id: str, kind: str) -> FileResponse:
    job = store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    path_map = {
        "srt": job.srt_path,
        "txt": job.txt_path,
        "preview": job.preview_path,
        "ocr-log": job.ocr_log_path,
    }
    path = path_map.get(kind)
    if path is None:
        raise HTTPException(status_code=404, detail="Download type not found")
    if not path.exists():
        raise HTTPException(status_code=404, detail="File has not been generated")

    suffix = {"preview": "debug-preview.jpg", "ocr-log": "ocr-samples.jsonl"}.get(kind, kind)
    return FileResponse(path, filename=f"{Path(job.filename).stem}.{suffix}")


def _worker_loop() -> None:
    while True:
        job = job_queue.get()
        try:
            process_job(job)
        finally:
            job_queue.task_done()


def _guard_install_request(request: Request) -> None:
    client_host = request.client.host if request.client else ""
    if not ALLOW_WEB_INSTALL and client_host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=403, detail="Install actions are local-only")
    if request.headers.get(INSTALL_HEADER) != INSTALL_HEADER_VALUE:
        raise HTTPException(status_code=403, detail="Install action header is required")



def _normalize_llm_provider(provider: str) -> str:
    value = (provider or "openai").strip().lower()
    if value in {"openai", "anthropic", "ollama", "openai-compatible"}:
        return value
    return "openai"







app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
