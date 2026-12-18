# film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

film-narrator 能将一部电影整理成可编辑的分场剧本，生成解说稿，并为每句解说匹配原片镜头。

你可以对照原片核对剧情和台词，改写或导入自己的解说稿，在时间轴上调整配音与画面的节奏，最后导出带字幕的解说视频。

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

支持 Windows、macOS 和 Linux。推荐使用 Python 3.11。请先安装 Git 和 FFmpeg，确保终端可以运行 `git`、`ffmpeg` 和 `ffprobe`。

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

仅提取画面中的硬字幕时需要[安装 OCR](docs/providers.md#字幕与-ocr)。已有 SRT 字幕可直接导入。

### 2. 配置密钥

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n .env.example ~/.film-narrator/secrets.env
chmod 600 ~/.film-narrator/secrets.env
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/secrets.env")) {
    Copy-Item .env.example "$HOME/.film-narrator/secrets.env"
}
notepad "$HOME/.film-narrator/secrets.env"
```

在 `~/.film-narrator/secrets.env` 中填写 `DASHSCOPE_API_KEY` 和 `TAVILY_API_KEY`。剧情理解默认使用 `qwen3.8-omni-flash`，也可改用小米 MiMo 开放平台的 `mimo-v2.6-flash`，密钥申请与模型权限详见[配置指南](docs/providers.md)。

默认配置会将关键帧、原声片段和文本发送至在线服务，调用可能产生费用。

### 3. 启动

**macOS / Linux**

```bash
film-narrator studio
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\film-narrator.exe studio
```

### 安全部署（容器 / 远程）

创作台默认只监听 `127.0.0.1`，仅本机可访问。以容器或远程方式部署（环境变量 `FILM_NARRATOR_CONTAINER=1`，监听 `0.0.0.0`）时会**自动启用访问鉴权**：启动日志会打印一条带口令的一次性打开地址（口令通过地址栏 `token` 参数携带），浏览器打开一次后自动记住；API 调用请携带 `Authorization: Bearer <口令>` 请求头。也可用环境变量 `FILM_NARRATOR_TOKEN` 显式指定口令。`/healthz` 为探针豁免接口。**请勿把未启用鉴权的端口直接映射到公网。**

## 许可证

本项目采用 [MIT 许可证](LICENSE)。第三方内容的归属与许可见 [NOTICE](NOTICE)。
