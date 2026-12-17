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

## 🤖 Models & keys

| Purpose | Variables to set | Provider |
|---|---|---|
| ① Script, ③ shot matching, cast sheet | `SCRIPT_API_KEY` / `QWEN_API_KEY` / `DASHSCOPE_API_KEY` / `LLM_API_KEY` (any one, tried in this order) | Qwen / DashScope |
| ② Narration script | `ARK_API_KEY` | Volcengine Doubao |
| ③ Voiceover | leave empty for free `edge-tts`; or `BAIDU_API_KEY` + `BAIDU_SECRET_KEY`; or `MOSS_API_KEY` | Baidu / MOSS |
| Cast web references (optional) | `TAVILY_API_KEY` | Tavily |

Two keys are enough to run the whole chain: one Qwen/DashScope key (covers ①③ and the cast sheet) plus
`ARK_API_KEY` (②) — voiceover is free by default and web lookups are optional.
Put them in `~/.codex/secrets.env` (outside the repo); full list in [.env.example](.env.example).

## ⚙️ Requirements

- macOS / Linux, Python ≥ 3.9 (web layer is stdlib-only; CI verified on 3.10–3.12)
- `ffmpeg` / `ffprobe` on PATH
- Heavier pipeline deps (`opencv` / `scenedetect`): `pip install -e ".[pipeline]"`
- Node.js only for the subtitle-OCR sidecar (optional)

## 📄 License · Credits

- [MIT](LICENSE); third-party attribution in [NOTICE](NOTICE).
- Credits: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
