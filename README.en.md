# 🎬 film-narrator

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Turn a single film into a narrated recap video with voiceover and subtitles: **source check → shots/OCR → cast → multimodal script → narration → synthesis**. Fully local; secrets stay outside the repo.

## 🎬 Preview

| Upload | ① Content |
|:--:|:--:|
| ![upload](docs/screenshots/upload.png) | ![content](docs/screenshots/studio.png) |
| **② Narration** | **③ Synthesis (editor)** |
| ![narration](docs/screenshots/step2.png) | ![editor](docs/screenshots/step3.png) |

## 🚀 Quick start

```bash
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env  # add your API keys

film-narrator studio     # studio → http://localhost:8800
film-narrator editor     # editor → http://localhost:8765
```

Then open the address above in a browser and follow **upload → content → narration → synthesis**.

## 🤖 LLM providers

Supports **Qwen / Volcengine Doubao / DashScope** and more; set the matching key in `~/.codex/secrets.env` (vars in `.env.example`).

## ⚙️ Requirements

macOS / Linux · `ffmpeg`/`ffprobe` · Node.js · Python ≥ 3.9 (web is stdlib-only; pipeline needs opencv/scenedetect).

## 📄 License · Credits

- [MIT](LICENSE); third-party attribution in [NOTICE](NOTICE).
- Credits: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)

> 🇨🇳 中文见 [README.md](README.md)。
