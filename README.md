# film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

film-narrator 能将一部电影转成剧本，生成解说稿，并合成视频。


## 界面预览

### 项目库

![项目库](docs/screenshots/projects.png)

### 材料上传

![材料上传](docs/screenshots/upload.png)

### 内容理解

![内容理解](docs/screenshots/studio.png)

### 解说稿

![解说稿](docs/screenshots/step2.png)

### 视频合成

![视频合成](docs/screenshots/step3.png)

## 快速开始

支持 Windows、macOS 和 Linux。需要 **Python 3.10 或更高**（推荐 3.12）、Git 与 FFmpeg（须含 **libass** 字幕滤镜；macOS 上 Homebrew 默认 `ffmpeg` 为精简版不含 libass，请 `brew install ffmpeg-full`，或用 `FILM_NARRATOR_FFMPEG` 指定带 libass 的 ffmpeg 路径）。

### 1. 安装

**macOS / Linux**

```bash
git clone https://github.com/gmajp/film-narrator.git
cd film-narrator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[pipeline]"
python -m playwright install chromium
```

**Windows PowerShell**

```powershell
git clone https://github.com/gmajp/film-narrator.git
Set-Location film-narrator
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[pipeline]"
.\.venv\Scripts\python.exe -m playwright install chromium
```

安装 OCR 组件并体检确认依赖齐全：

```bash
film-narrator setup ocr
film-narrator doctor
```

`setup ocr` 安装内置的上游 LightOCR（跨平台，按本机系统拉取对应预编译）；`doctor` 确认依赖齐全。已有 SRT 字幕可直接导入。详见[字幕与 OCR](docs/providers.md#字幕与-ocr)。

### 2. 配置

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n config.example.toml ~/.film-narrator/config.toml
chmod 600 ~/.film-narrator/config.toml
"${EDITOR:-nano}" ~/.film-narrator/config.toml
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/config.toml")) {
    Copy-Item config.example.toml "$HOME/.film-narrator/config.toml"
}
notepad "$HOME/.film-narrator/config.toml"
```
最少填百炼密钥（`[providers.dashscope]`）和 Tavily 密钥（`[tavily]`）两处即可跑默认流程。

### 3. 启动

**macOS / Linux**

```bash
film-narrator studio
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\film-narrator.exe studio
```

### 容器与远程部署

`docker compose up --build` 即可，服务在容器内会自动启用访问鉴权，启动日志给出带口令的一次性地址。端口映射、SSH 隧道、反代与凭据存放见[部署与访问安全](docs/deployment.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。第三方内容的归属与许可见 [NOTICE](NOTICE)。
