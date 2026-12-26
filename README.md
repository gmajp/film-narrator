# film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

film-narrator 能将一部电影转成剧本，生成解说稿，并合成视频。


## 演示

https://github.com/gmajp/film-narrator/releases/tag/v0.1.0 <!-- TODO: 换成 issue 附件的 user-attachments 内联视频链接，观感更好 -->

![流程](docs/flow.png)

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

支持 Windows、macOS 和 Linux。前置要求：**Python ≥ 3.10**（推荐 3.12）、**Node.js ≥ 22**、**FFmpeg**（须含 libass 字幕滤镜；macOS 上 Homebrew 默认精简版不含，请 `brew install ffmpeg-full`）。

### 1. 安装

**macOS / Linux**

```bash
git clone https://github.com/gmajp/film-narrator.git
cd film-narrator
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[pipeline]"
python -m playwright install chromium
```

**Windows PowerShell**

```powershell
git clone https://github.com/gmajp/film-narrator.git
Set-Location film-narrator
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[pipeline]"
python -m playwright install chromium
```

### 2. 启动

**macOS / Linux**

```bash
film-narrator studio
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\film-narrator.exe studio
```

首次启动会自动完成：
- 生成配置文件 `~/.film-narrator/config.toml`（带注释模板）
- 安装 OCR 引擎依赖（npm install，约 10-30 秒）
- 打开浏览器进入创作台

### 3. 配置 API Key

打开创作台后，点击项目库或工序页顶栏的「设置」，填入百炼 API Key 即可使用全部功能。

也可以直接编辑 `~/.film-narrator/config.toml`：

```toml
[providers.dashscope]
api_key = "sk-你的百炼密钥"
```

百炼与 Tavily 两个密钥都是必填：前者驱动剧本生成，后者供角色表生成做联网核验，缺一则对应环节不可用。

### 容器与远程部署

`docker compose up --build` 即可，服务在容器内会自动启用访问鉴权，启动日志给出带口令的一次性地址。端口映射、SSH 隧道、反代与凭据存放见[部署与访问安全](docs/deployment.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。第三方内容的归属与许可见 [NOTICE](NOTICE)。
