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

Supported platforms include Windows, macOS and Linux. **Python 3.9 or newer is required**, 3.11 recommended. Install Git and FFmpeg and make sure `git`, `ffmpeg` and `ffprobe` are on your PATH. Before creating the venv, run `python3 --version` to confirm it is 3.9+ — the `python3` in a conda base is often 3.8 and will fail to install.

### 1. Install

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

> Run these one at a time. If `git clone` can't reach GitHub (on Windows this usually shows `schannel: failed to receive handshake, SSL/TLS connection failed`), the later commands fail in the wrong directory and look like install errors when the real problem is the failed clone. Fix the clone first: retry once; or run `git config --global http.version HTTP/1.1` and retry; make sure the system date and time are correct (clock skew breaks the TLS handshake); if it still fails, download **Code → Download ZIP** from the repository page, extract it, and continue inside that folder.

Run a health check to confirm the dependencies are in place:

```bash
film-narrator doctor
```

[Install OCR](docs/providers.md#字幕与-ocr) only to extract burned-in subtitles. You can import SRT files directly.

### 2. Configure API keys

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n .env.example ~/.film-narrator/secrets.env
chmod 600 ~/.film-narrator/secrets.env
"${EDITOR:-nano}" ~/.film-narrator/secrets.env   # open the file and fill in your API keys
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/secrets.env")) {
    Copy-Item .env.example "$HOME/.film-narrator/secrets.env"
}
notepad "$HOME/.film-narrator/secrets.env"
```

Set `DASHSCOPE_API_KEY` and `TAVILY_API_KEY` in `~/.film-narrator/secrets.env`. **This file holds keys only, not model choices** — which model runs is decided by the `~/.film-narrator/{cast,narration,match}.json` profiles generated on first launch and switchable from the studio's step ② dropdown (scene analysis is fixed to `qwen3.8-omni-flash`). See the [configuration guide](docs/providers.md) for API keys and model setup.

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

### Container and remote deployment

Run `docker compose up --build`. In a container the studio binds `0.0.0.0` and enables access authentication automatically; the startup log prints a one-time URL with the token. Port mapping, SSH tunnelling, reverse proxy and credential storage are covered in [Deployment and access security](docs/deployment.md) (Chinese).

## License

[MIT](LICENSE). See [NOTICE](NOTICE) for third-party attribution.
