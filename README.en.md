<div align="center">

# 🎬 film-narrator

**Turn a single film into a narrated recap video — end to end, with voiceover and subtitles.**

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey)](#-requirements)

> One film = one project · fully local · secrets live outside the repo · data isolated per project

</div>

---

## 🎬 Demo

<!-- TODO: record a UI clip (pick → generate → render) into docs/demo.gif and replace this line -->
> 🚧 Demo GIF coming soon. Run `film-narrator studio` and open `http://localhost:8800` to see the studio / storyboard wall / editor UI.

---

## ✨ Features

| | |
|---|---|
| 🩺 **Source check** | 4-point gate on upload (parseable / video+duration / audio / missing-PTS ≤1), metadata only, no decode |
| 🎞️ **Shots + OCR** | Keyframe extraction (`frame ↔ second` timeline) + third-party subtitle OCR + web storyboard wall |
| 👥 **Cast sheet** | Cast list → scrape Baidu/Wikipedia/TMDB/Maoyan/1905 → generate → post-process → audit |
| 🧠 **Multimodal script** | Per window: frames + audio + numbered subtitles → model perceives → program emits precise timestamps |
| 🎙️ **Narration script** | Scene script → voiceover script, multiple styles |
| 🎬 **Synthesis** | Sentences → scene match → editor (TTS / per-line subtitles / render), Excel-like timeline |
| 🔒 **Safe** | Secrets read from outside the repo · `pre-commit` leak guard · binds `127.0.0.1` only |

---

## 🚀 Quick start

```bash
# 1. Install
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

# 2. Secrets (outside the repo, never committed)
mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env
#    edit ~/.codex/secrets.env with your API keys

# 3. Run
film-narrator studio     # studio        → http://localhost:8800
film-narrator editor     # editor        → http://localhost:8765
film-narrator all        # both
```
> No install? `python3 src/film_narrator/studio/studio_server.py 8800`

---

## 📖 Usage

Open **http://localhost:8800** and follow the pipeline:

**pick/create project → upload → ① content (storyboard wall + script review) → ② narration → ③ synthesis → recap.mp4**

Switch films via `projects/<id>/profile.json`. Advanced CLI flags: see `docs/` (Chinese).

---

## ⚙️ Configuration

| Item | Location | Notes |
|---|---|---|
| API keys | `~/.codex/secrets.env` | var names in `.env.example`; read via `keysrc.py`, zero plaintext in code |
| Project profile | `projects/<id>/profile.json` | skeleton in `config.example.json` |
| Pipeline interpreter | env `ROLE_PY/_EXTRACT_PY/SCRIPT_PY` | a Python with opencv/scenedetect |

---

## 🔄 Workflow

```mermaid
flowchart LR
  A[Film] --> B[0 Source check]
  B --> C[1 Shots]
  B --> D[1 OCR subtitles]
  C --> E[2a Cast sheet]
  D --> E
  C --> F[2b Multimodal script]
  D --> F
  E --> F
  F --> G[2 Narration]
  G --> H[3 Synthesis]
  H --> I([recap.mp4])
```

## 📁 Project layout

Single `src/film_narrator/` package:

```
src/film_narrator/
├── core/  capabilities/  services/     # infra · adapters · business services
├── studio/        # ① studio web (:8800) + frontend
├── scriptgen/     # ② script pipeline · cast · windowing
├── storyboard/    # ① shot extraction
├── sourcecheck/   # 0 source gate
├── narration/     # ② narration script
├── synthesis/     # ③ synthesis · editor (:8765)
└── cli.py         # film-narrator entry point
```
Data lives in `projects/<id>/` (not in git); `第三方/` must be installed separately.

---

## 📦 Requirements

- macOS / Linux · `ffmpeg`/`ffprobe` on PATH · Node.js (OCR sidecar)
- Python ≥ 3.9 (web services are stdlib-only); pipeline needs opencv/scenedetect env (see `src/film_narrator/storyboard/scripts/requirements.txt`)

---

## 🧪 Development

```bash
ruff check src tests
mypy src/film_narrator/core src/film_narrator/cli.py
pytest
bash src/film_narrator/studio/自检/check_web.sh
```

---

## 🤝 Contributing · 📄 License · 🙏 Acknowledgments

- **Contributing**: read [CONTRIBUTING.md](CONTRIBUTING.md); report vulnerabilities via [SECURITY.md](SECURITY.md).
- **License**: [MIT](LICENSE). Third-party attribution in [NOTICE](NOTICE) (OpenCC/Apache-2.0, Lucide/ISC); film assets/copyrights belong to their owners.
- **Thanks**: [NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC) · [Lucide](https://lucide.dev)

> 🇨🇳 中文文档见 [README.md](README.md)。
