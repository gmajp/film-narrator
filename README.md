# 🎬 film-narrator

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

把一部电影端到端做成带配音、字幕的解说成片：**片源体检 → 分镜/OCR → 角色表 → 多模态剧本 → 解说稿 → 视频合成**。全本地运行，密钥只存仓库外。

## 🎬 界面预览

| 材料上传 | ① 内容理解 |
|:--:|:--:|
| ![材料上传](docs/screenshots/upload.png) | ![内容理解](docs/screenshots/studio.png) |
| **② 解说稿** | **③ 视频合成（剪辑工作台）** |
| ![解说稿](docs/screenshots/step2.png) | ![剪辑工作台](docs/screenshots/step3.png) |

## 🚀 快速开始

```bash
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env  # 填入 API Key

film-narrator studio     # 创作台   → http://localhost:8800
film-narrator editor     # 剪辑工作台 → http://localhost:8765
```

启动后浏览器打开上方地址，依次完成 **上传 → 内容理解 → 解说稿 → 视频合成**。

## 🤖 模型供应商

支持 **通义千问 (Qwen) / 火山方舟 (Doubao) / DashScope** 等；在 `~/.codex/secrets.env` 配置对应 Key（变量见 `.env.example`）。

## ⚙️ 环境

macOS / Linux · `ffmpeg`/`ffprobe` · Node.js · Python ≥ 3.9（Web 服务仅标准库；流水线需 opencv/scenedetect 独立环境）。

## 📄 许可 · 参考

- [MIT](LICENSE)；第三方归属见 [NOTICE](NOTICE)。
- 参考：[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
