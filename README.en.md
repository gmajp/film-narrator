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

Supported on Windows, macOS and Linux. Requires **Python 3.10 or newer** (3.12 recommended), Git and FFmpeg **with libass** (the `subtitles` filter). On macOS the default Homebrew `ffmpeg` bottle lacks libass — run `brew install ffmpeg-full`, or point `FILM_NARRATOR_FFMPEG` to a libass-enabled build.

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

Install the OCR component, then run a health check:

```bash
film-narrator setup ocr
film-narrator doctor
```

`setup ocr` installs the built-in upstream LightOCR (cross-platform; `npm` fetches the matching prebuilt per OS). `doctor` confirms everything is in place. You can still import SRT files directly. `film-narrator studio` runs a pre-flight check and refuses to start if dependencies, LightOCR, or required keys are missing. See [Subtitles & OCR](docs/providers.md#字幕与-ocr).

### 2. Configure

**macOS / Linux**

```bash
mkdir -p ~/.film-narrator
cp -n config.example.toml ~/.film-narrator/config.toml
chmod 600 ~/.film-narrator/config.toml
"${EDITOR:-nano}" ~/.film-narrator/config.toml
```

**Windows PowerShell**

```powershell
New-Item -ItemType Directory -Force "$HOME/.film-narrator" | Out-Null
if (!(Test-Path "$HOME/.film-narrator/config.toml")) {
    Copy-Item config.example.toml "$HOME/.film-narrator/config.toml"
}
notepad "$HOME/.film-narrator/config.toml"
```

Filling the DashScope key under `[providers.dashscope]` and the Tavily key under `[tavily]` is enough for the default flow. On first run the app writes a ready-to-use model list into `[[models]]` in the same file, so you can switch models from any studio step's dropdown and compare drafts; add or remove entries there (or in Settings) to change the choices. Each step's active model is set by its own `[cast]` / `[narration]` / `[match]` block. Scene analysis is fixed to `qwen3.8-omni-flash`. See the [configuration guide](docs/providers.md) for where to get keys and full setup.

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
