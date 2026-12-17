# 🎬 film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Turn one film into a narrated recap with voiceover and subtitles: **source check → shots/OCR → cast → multimodal script → narration → synthesis**. Runs fully local; secrets stay outside the repo.

## 🎬 Preview

| Upload | ① Understand |
|:--:|:--:|
| ![upload](docs/screenshots/upload.png) | ![understand](docs/screenshots/studio.png) |
| **② Narration** | **③ Synthesis** |
| ![narration](docs/screenshots/step2.png) | ![synthesis](docs/screenshots/step3.png) |

## 🚀 Quick start

Bring your own API keys for models and TTS (metered cost); variable names in [.env.example](.env.example).

```bash
# 1. Install
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

# 2. Secrets (outside the repo, never committed)
mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env
#    edit ~/.codex/secrets.env with your API keys

# 3. Run (one command; the editor starts with the studio)
film-narrator studio     # → http://localhost:8800
```

Open the studio in a browser and follow **upload → ① understand → ② narration → ③ synthesis**.

## 🤖 LLM providers

Works with **Qwen / Volcengine Doubao / DashScope** and more; set the matching key (empty = backend disabled).

## ⚙️ Requirements

- macOS / Linux, Python ≥ 3.9 (web layer is stdlib-only; CI verified on 3.10–3.12)
- `ffmpeg` / `ffprobe` on PATH
- Heavier pipeline deps (`opencv` / `scenedetect`): `pip install -e ".[pipeline]"`
- Node.js only for the subtitle-OCR sidecar (optional)

## 📄 License · Credits

- [MIT](LICENSE); third-party attribution in [NOTICE](NOTICE).
- Credits: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
