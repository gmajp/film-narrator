# film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/gmajp/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

film-narrator turns a film into an editable scene-by-scene script, drafts a voiceover and matches each line to footage from the film.

Check plot details and dialogue against the original, revise the draft or import your own script, and adjust the timing of the voiceover and shots on the timeline. Export the finished recap with subtitles.

## Preview

### Project library

![Project library](docs/screenshots/projects.png)

### Source materials

![Media and subtitles](docs/screenshots/upload.png)

### Scene analysis

![Scene analysis](docs/screenshots/studio.png)

### Narration

![Narration](docs/screenshots/step2.png)

### Video editing and export

![Video editing and export](docs/screenshots/step3.png)

## Quick start

Supported platforms include Windows, macOS and Linux. We recommend Python 3.11. Install Git and FFmpeg and make sure `git`, `ffmpeg` and `ffprobe` are on your PATH.

### 1. Install

**macOS / Linux**

```bash
git clone https://github.com/gmajp/film-narrator.git
cd film-narrator
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[pipeline]"
python -m playwright install chromium
```

**Windows PowerShell**

```powershell
git clone https://github.com/gmajp/film-narrator.git
Set-Location film-narrator
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[pipeline]"
.\.venv\Scripts\python.exe -m playwright install chromium
```

[Install OCR](docs/providers.md#字幕与-ocr) only to extract burned-in subtitles. You can import SRT files directly.

### 2. Configure API keys

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n .env.example ~/.film-narrator/secrets.env
chmod 600 ~/.film-narrator/secrets.env
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/secrets.env")) {
    Copy-Item .env.example "$HOME/.film-narrator/secrets.env"
}
notepad "$HOME/.film-narrator/secrets.env"
```

Set `DASHSCOPE_API_KEY` and `TAVILY_API_KEY` in `~/.film-narrator/secrets.env`. Scene analysis defaults to `qwen3.8-omni-flash` and can also use `mimo-v2.6-flash` from the Xiaomi MiMo platform. See the [configuration guide](docs/providers.md) for API keys and model access.

By default, the app sends keyframes, audio clips and text to online services. Usage charges may apply.

### 3. Start the studio

**macOS / Linux**

```bash
film-narrator studio
```

**Windows PowerShell**

```powershell
.\.venv\Scripts\film-narrator.exe studio
```

### Secure deployment (container / remote)

By default the studio listens on `127.0.0.1` (local machine only). When deployed as a container or remotely (env `FILM_NARRATOR_CONTAINER=1`, listening on `0.0.0.0`), **access authentication is enabled automatically**: the startup log prints a one-time URL carrying an access token (passed via the `token` query parameter); opening it once makes the browser remember it via a cookie. API calls should carry the `Authorization: Bearer <token>` header. You can also set an explicit token via the `FILM_NARRATOR_TOKEN` env var. `/healthz` is exempt for probes. **Never map an unauthenticated port straight to the public internet.**

## License

[MIT](LICENSE). See [NOTICE](NOTICE) for third-party attribution.
