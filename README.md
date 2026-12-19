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

支持 Windows、macOS 和 Linux。需要 **Python 3.9 或更高**，推荐 3.11。请先安装 Git 和 FFmpeg，确保终端可以运行 `git`、`ffmpeg` 和 `ffprobe`。建虚拟环境前先跑 `python3 --version` 确认版本——conda base 里的 `python3` 常常是 3.8，装不上。

### 1. 安装

**macOS / Linux**

```bash
git clone https://github.com/gmajp/film-narrator.git
cd film-narrator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[pipeline]"
python -m playwright install chromium
```

**Windows PowerShell**

```powershell
git clone https://github.com/gmajp/film-narrator.git
Set-Location film-narrator
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[pipeline]"
.\.venv\Scripts\python.exe -m playwright install chromium
```

> 逐条执行。若 `git clone` 连不上 GitHub（Windows 上常见 `schannel: failed to receive handshake, SSL/TLS connection failed`），后面几条会在错误目录里连锁报错，看着像安装失败其实是克隆没成功。先解决克隆再往下：重试一次；或 `git config --global http.version HTTP/1.1` 后重试；确认系统日期时间正确（时钟偏差会让 TLS 握手失败）；仍不行就在仓库页 **Code → Download ZIP** 下载解压，进入该目录再继续。

装好后跑一次体检，确认依赖齐全：

```bash
film-narrator doctor
```

仅提取画面中的硬字幕时需要[安装 OCR](docs/providers.md#字幕与-ocr)。已有 SRT 字幕可直接导入。

### 2. 配置

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n config.example.toml ~/.film-narrator/config.toml
chmod 600 ~/.film-narrator/config.toml
"${EDITOR:-nano}" ~/.film-narrator/config.toml   # 填 [keys]，按需改 [models]
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/config.toml")) {
    Copy-Item config.example.toml "$HOME/.film-narrator/config.toml"
}
notepad "$HOME/.film-narrator/config.toml"
```

最少填 `[keys]` 里的 `dashscope` 和 `tavily` 两项即可跑默认流程。`[models]` 已给出各任务默认模型；想比稿就在 `[models.alternatives]` 里多列几个，创作台 ② 的下拉里可切换（剧情理解固定 `qwen3.8-omni-flash`）。密钥申请与完整配置见[配置指南](docs/providers.md)。

> 老用户可不迁移：没有 `config.toml` 时，程序仍读旧的 `~/.film-narrator/secrets.env` 与 `<task>.json`，行为不变。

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

### 容器与远程部署

`docker compose up --build` 即可，服务在容器内会自动启用访问鉴权，启动日志给出带口令的一次性地址。端口映射、SSH 隧道、反代与凭据存放见[部署与访问安全](docs/deployment.md)。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。第三方内容的归属与许可见 [NOTICE](NOTICE)。
