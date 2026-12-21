# 第三方内置组件

## Video-Subtitle-OCR/  —— 本项目唯一的 OCR 后端

| 项 | 值 |
|---|---|
| 来源 | https://github.com/wm1634208243/Video-Subtitle-OCR |
| 分支/commit | `main` @ `bfb5de20e3af`（2026-07-15） |
| 许可证 | MIT（`LICENSE` 原样保留，版权方 BootTrace and contributors） |
| 改动 | **零改动**。已纳入本仓库版本库、随仓库发布；建 venv 装依赖改用上游自带的 `scripts/install.sh`/`install.ps1`（由 `film-narrator setup ocr` 调用） |

### 接线方式
`创作台/upstream.py` 把上游作为**子进程**跑在 `127.0.0.1:8801`，
`创作台/studio_server.py` 的 `/api/ocr_*` 全部转调它，浏览器只访问 8800，**不跳转**。
**macOS 与 Windows 都走这套上游**（Windows 接线已跨平台化：`.venv\Scripts\python.exe`、`install.ps1`、系统临时目录、detached 起 node sidecar）。

### 为什么用独立 venv
上游带 fastapi/uvicorn/opencv 等重依赖，独立 venv 做**依赖隔离**，不并入创作台进程；
上游代码也用到运行时求值的 3.10+ 语法（`response_model=InstallJobInfo | None`、
`crop_x: float | None = Form(None)`）。上游用 `第三方/Video-Subtitle-OCR/.venv`
（Python 3.10–3.12）单独起进程。

### 首次使用
一条命令即可（跨平台，内部调用上游自带安装脚本，只装 web 依赖；
LightOCR 引擎由 node sidecar 在首次识别时自动 npm 安装）：
```bash
film-narrator setup ocr
```
macOS/Linux 走 `scripts/install.sh --profile core`，Windows 走 `scripts/install.ps1 -Profile core`。
装完直接 `film-narrator studio` 启动即可，无需手动跑上游脚本。

### 我们额外实现的两件事（上游 API 没有的能力）
1. **起/止时间范围**：上游 `create_job` 没有 start/end 参数，所以先用 ffmpeg 精切一段上传，
   产出 SRT 后整体平移 +start。已验证切片第 0 帧 == 原片 t=200 帧（PSNR 31.6dB）。
2. **框选透传**：我们页面的框（百分比）→ 上游 `crop_x/y/w/h`（0~1）。已验证换算精确。

### 回退
旧 OCR 实现在 `创作台/备份/OCR替换前_261127_182448/`（含 `ocr_region.py` 与当时的
`studio_server.py`/`upload.html`），拷回即可恢复。
