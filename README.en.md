<div align="center">

# 🎬 film-narrator

**Turn a single film into a narrated recap video — voiceover and subtitles, end to end.**

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

> One film = one project · fully local · secrets live outside the repo

</div>

## ✨ Features

- 🩺 **Source check** — 4-point gate on upload, metadata only (no decode)
- 🎞️ **Shots + OCR** — keyframe extraction (`frame ↔ second`) + subtitle OCR + web storyboard wall
- 👥 **Cast sheet** — cast list → scrape → generate → audit
- 🧠 **Multimodal script** — frames + audio + subtitles → script with precise timestamps
- 🎙️ **Narration** — script → voiceover, multiple styles
- 🎬 **Synthesis** — scene match → editor (TTS / subtitles / render)

## 🚀 Quick start

```bash
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env  # add your API keys

film-narrator studio     # studio → http://localhost:8800
film-narrator editor     # editor → http://localhost:8765
```

## 📖 Usage

Open **http://localhost:8800**: **pick/create project → upload → ① content → ② narration → ③ synthesis → recap.mp4**.

<details>
<summary>CLI (advanced)</summary>

```bash
PY=<python with opencv/scenedetect>
$PY src/film_narrator/scriptgen/管线/single_pass_plot.py --scenes <run>/window_segments.json \
    --keyframes <kf> --ocr-srt <srt> --dialogue-mode subcopy --scene-ids W02 --output-dir <run>/raw_plot
$PY src/film_narrator/scriptgen/管线/combine_plots.py <run>/raw_plot --scenes <run>/window_segments.json
```
</details>

## 🔄 Workflow

```mermaid
flowchart LR
  A[Film] --> B[0 Source check] --> C[1 Shots] & D[1 OCR]
  C & D --> E[2a Cast] --> F[2b Script] --> G[2 Narration] --> H[3 Synthesis] --> I([recap.mp4])
```

## 📁 Project layout

```
src/film_narrator/
├── core/ capabilities/ services/
├── studio/ scriptgen/ storyboard/
├── sourcecheck/ narration/ synthesis/
└── cli.py
```
Data lives in `projects/<id>/` (not in git); `第三方/` installed separately.

## ⚙️ Config & requirements

- **Secrets**: `~/.codex/secrets.env` (var names in `.env.example`; zero plaintext in code)
- **Profile**: `projects/<id>/profile.json` (skeleton in `config.example.json`)
- **Env**: macOS/Linux · `ffmpeg`/`ffprobe` · Node.js · Python ≥ 3.9 (web is stdlib-only; pipeline needs opencv/scenedetect)

## 🤝 Contributing · 📄 License · 🙏 Credits

- See [CONTRIBUTING.md](CONTRIBUTING.md) / [SECURITY.md](SECURITY.md). Checks: `ruff check src tests && mypy src/film_narrator/core && pytest`.
- [MIT](LICENSE); third-party attribution in [NOTICE](NOTICE) (OpenCC/Apache-2.0, Lucide/ISC).
- Credits: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC) · [Lucide](https://lucide.dev)

> 🇨🇳 中文见 [README.md](README.md)。
