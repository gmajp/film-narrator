# 🎬 film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Turn one film into a narrated recap with voiceover and subtitles: **source check → shots/OCR → cast → multimodal script → narration → synthesis**. Runs fully local; secrets stay outside the repo.

## 🎬 Preview

**Library** · drag cards to reorder; the bars show progress per stage
![library](docs/screenshots/projects.png)

**Upload** · source preview, subtitle OCR, cast list and cast sheet
![upload](docs/screenshots/upload.png)

**① Understand** · scene-by-scene script; lines, shots and timecodes all editable
![understand](docs/screenshots/studio.png)

**② Narration** · generate the voiceover script; edit, check, import
![narration](docs/screenshots/step2.png)

**③ Synthesis** · sentence-level timeline: voiceover → shot matching → render
![synthesis](docs/screenshots/step3.png)

## 🚀 Quick start

Bring your own model API keys (metered cost); see the table below.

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

Open the studio in a browser and follow **upload → ① understand → ② narration → ③ synthesis** (`←` at the top-left goes back to the library).

## 🤖 What you need

| Capability | Used for | Required |
|---|---|---|
| Multimodal model (frames + audio) | ① script, frame moderation | yes |
| Text model | ② narration, ③ shot matching, cast sheet | yes |
| Web search | cast sheet background research | optional |
| Text-to-speech | ③ voiceover | optional, free `edge-tts` by default |
| Subtitle extraction | ① timecoded dialogue | optional, a `.srt` works too |

```bash
# ~/.codex/secrets.env (outside the repo, 0600) — two keys run the whole chain
QWEN_API_KEY=<your Qwen key>   # ① script (multimodal) + ③ matching / cast sheet (text)
ARK_API_KEY=<your Ark key>     # ② narration
```

Variable precedence, optional backends and what happens when a key is missing:
see [docs/providers.md](docs/providers.md) and [.env.example](.env.example).

## ⚙️ Requirements

- macOS / Linux, Python ≥ 3.9 (web layer is stdlib-only; CI verified on 3.10–3.12)
- `ffmpeg` / `ffprobe` on PATH
- Heavier pipeline deps (`opencv` / `scenedetect`): `pip install -e ".[pipeline]"`
- Node.js only for the subtitle-OCR sidecar (optional)

## 📄 License · Credits

- [MIT](LICENSE); third-party attribution in [NOTICE](NOTICE).
- Credits: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
