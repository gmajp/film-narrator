<div align="center">

# 🎬 film-narrator

**把一部电影，端到端做成带配音、字幕的解说成片。**

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

> 一部片子＝一个项目 · 全本地运行 · 密钥只存仓库外

</div>

## ✨ 特性

- 🩺 **片源体检** — 上传即做准入四查，只读元数据不解码
- 🎞️ **分镜 + OCR** — 关键帧抽取（`帧号↔秒`）+ 字幕 OCR + Web 分镜墙
- 👥 **角色表** — 定名单 → 抓资料 → 生成 → 对账
- 🧠 **多模态剧本** — 帧+音频+字幕喂模型，产出带精确秒点的分场剧本
- 🎙️ **解说稿** — 剧本 → 口播稿，多风格
- 🎬 **视频合成** — 场匹配 → 剪辑工作台（TTS / 字幕 / 渲染成片）

## 🚀 快速开始

```bash
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env  # 填入 API Key

film-narrator studio     # 创作台   → http://localhost:8800
film-narrator editor     # 剪辑工作台 → http://localhost:8765
```

## 📖 使用

浏览器打开 **http://localhost:8800**：**选/建项目 → 材料上传 → ①内容理解 → ②解说稿 → ③视频合成 → 成片**。

<details>
<summary>命令行直跑（进阶）</summary>

```bash
PY=<带 opencv/scenedetect 的 python>
$PY src/film_narrator/scriptgen/管线/single_pass_plot.py --scenes <run>/window_segments.json \
    --keyframes <kf> --ocr-srt <srt> --dialogue-mode subcopy --scene-ids W02 --output-dir <run>/raw_plot
$PY src/film_narrator/scriptgen/管线/combine_plots.py <run>/raw_plot --scenes <run>/window_segments.json
python3 src/film_narrator/narration/generate.py --movie <片名> --input <剧本txt> --out-dir <项目>/产物/解说稿/studio_x
```
</details>

## 🔄 工作流程

```mermaid
flowchart LR
  A[源片] --> B[⓪ 片源体检] --> C[① 分镜抽帧] & D[① OCR 字幕]
  C & D --> E[②a 角色表] --> F[②b 多模态剧本] --> G[② 解说稿] --> H[③ 视频合成] --> I([成片 *.mp4])
```

## 📁 目录结构

```
src/film_narrator/
├── core/ capabilities/ services/     # 基础设施 · 外部适配 · 业务服务
├── studio/ scriptgen/ storyboard/    # ① 创作台 · ② 剧本/角色表 · ① 分镜
├── sourcecheck/ narration/ synthesis/ # ⓪ 体检 · ② 解说稿 · ③ 合成
└── cli.py                            # film-narrator 入口
```
数据落 `projects/<id>/`（不入 git）；`第三方/` 需自行安装。

## ⚙️ 配置与环境

- **密钥**：`~/.codex/secrets.env`（变量名见 `.env.example`，代码零明文）
- **项目档案**：`projects/<id>/profile.json`（骨架见 `config.example.json`）
- **环境**：macOS/Linux · `ffmpeg`/`ffprobe` · Node.js · Python ≥ 3.9（Web 服务仅标准库；流水线需 opencv/scenedetect 独立环境）

## 🤝 贡献 · 📄 许可 · 🙏 参考

- 贡献见 [CONTRIBUTING.md](CONTRIBUTING.md)，报漏洞见 [SECURITY.md](SECURITY.md)；开发自检：`ruff check src tests && mypy src/film_narrator/core && pytest`。
- [MIT](LICENSE)；第三方归属见 [NOTICE](NOTICE)（OpenCC/Apache-2.0、Lucide/ISC）。
- 参考：[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC) · [Lucide](https://lucide.dev)
