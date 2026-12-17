# 快速开始

## 安装
```bash
pip install -e ".[dev]"
film-narrator studio     # 创作台 http://localhost:8800
film-narrator editor     # 剪辑工作台 http://localhost:8765
```

## 前置
- `ffmpeg`/`ffprobe` 在 PATH；Node.js（OCR sidecar）。
- 密钥写入 `~/.codex/secrets.env`（见 `.env.example`）。
- 流水线（分镜/角色表/剧本）需带 opencv/scenedetect 的独立 Python 环境，
  通过 `ROLE_PY/_EXTRACT_PY/SCRIPT_PY` 或同名环境变量指定。
