# film-narrator · Movie Narration Pipeline

An end-to-end toolchain that turns **one film** into a **narrated recap video**:
source check → shot/OCR → script generation → narration script → video synthesis.

> Main flow is a local **web studio** (`http://localhost:8800`); CLI is also available.
> **One film = one project**: all data lives under `projects/<id>/`; only scripts/prompts are shared.

## Quick start
```bash
pip install -e ".[dev]"
film-narrator studio     # web studio  -> http://localhost:8800
film-narrator editor     # editor      -> http://localhost:8765
```

## Requirements
- macOS/Linux, `ffmpeg`/`ffprobe` on PATH, Node.js (OCR sidecar).
- API keys in `~/.codex/secrets.env` (see `.env.example`); never committed.
- Pipeline (shot/roles/script) needs a separate Python env with opencv/scenedetect.

## Architecture
```
film -> 0)source-check -> 1)shots+OCR -> 2a)roles -> 2b)script(multimodal) -> 2)narration -> 3)synthesis -> recap.mp4
```
Details in `README.md` and `docs/管线总览.md`.

## Development
```bash
ruff check src tests
mypy src/film_narrator
pytest --cov=film_narrator
```
See [CONTRIBUTING.md](CONTRIBUTING.md).

## License
MIT (see [LICENSE](LICENSE)). Third-party notices in [NOTICE](NOTICE):
`t2s.py` embeds OpenCC data (Apache-2.0); `创作台/icons.spr` uses Lucide icons (ISC).
