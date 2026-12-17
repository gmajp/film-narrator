# 快速开始

## 安装

```bash
pip install -e ".[dev]"          # Web 服务仅需标准库
pip install -e ".[pipeline]"     # 分镜/OCR/剧本重依赖（opencv、scenedetect 等）
film-narrator studio             # → http://localhost:8800
```

`studio` 会按需自动拉起剪辑台（内部端口 8765），无需单独启动；
若 8765 已被占用则复用现有实例，也可用 `--no-editor` 关闭自动拉起。

## 前置

- `ffmpeg`/`ffprobe` 在 PATH；Node.js 仅字幕 OCR sidecar 需要（可选）。
- 密钥写入 `~/.codex/secrets.env`（见 `.env.example`），仓库外、0600。
- 流水线子进程可用 `ROLE_PY/_EXTRACT_PY/SCRIPT_PY` 指定独立 Python 环境。

## 多项目隔离（进阶）

需要每个项目独立进程时改用网关：

```bash
python3 src/film_narrator/studio/gateway.py 8800 8765
```

网关按 `?project=pid` 路由到该项目的 studio/editor worker，按需拉起、闲置 20 分钟回收。
