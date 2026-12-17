<div align="center">

# 🎬 film-narrator

**把一部电影，端到端做成带配音、字幕的解说成片。**

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey)](#-环境要求)

> 一部片子＝一个项目 · 全本地运行 · 密钥只存仓库外 · 数据按项目独立

</div>

---

## 🎬 Demo

<!-- 待补充：录一段「选片 → 生成 → 成片」的界面动图，放到 docs/demo.gif 后替换本行 -->
> 🚧 Demo GIF 待补充。运行 `film-narrator studio` 打开 `http://localhost:8800` 即可看到创作台 / 分镜墙 / 剪辑工作台界面。

---

## ✨ 特性

| | |
|---|---|
| 🩺 **片源体检** | 上传即做准入四查（可解析 / 视频轨+时长 / 音频轨 / 缺 PTS≤1），只读元数据不解码 |
| 🎞️ **分镜 + OCR** | 关键帧抽取（`帧号↔秒` 全链时间坐标）+ 第三方 OCR 字幕 + Web 分镜墙删镜 |
| 👥 **角色表** | 定名单 → 抓百度/维基/TMDB/猫眼/1905 → 生成 → 后处理 → 对账 |
| 🧠 **多模态剧本** | 每窗「帧图+音频+带编号字幕」喂模型，程序报号发秒，产出带精确秒点的分场剧本 |
| 🎙️ **解说稿** | 分场剧本 → 口播稿，多风格提示词 |
| 🎬 **视频合成** | 句子表 → 场匹配 → 剪辑工作台（补 TTS / 句级字幕 / 渲染成片），Excel 式时间线 |
| 🔒 **安全** | 密钥仓库外读取 · `pre-commit` 拦截误提交 · 服务仅绑 `127.0.0.1` |

---

## 🚀 快速开始

```bash
# 1. 安装
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

# 2. 配置密钥（写到仓库外，绝不入库）
mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env
#    编辑 ~/.codex/secrets.env 填入你的 API Key

# 3. 启动
film-narrator studio     # 创作台   → http://localhost:8800
film-narrator editor     # 剪辑工作台 → http://localhost:8765
film-narrator all        # 两者一起起
```
> 不想装包：`python3 src/film_narrator/studio/studio_server.py 8800`

---

## 📖 使用

浏览器打开 **http://localhost:8800**，按流水线走：

**选/建项目 → 材料上传 → ① 内容理解（分镜墙 + 剧本审校）→ ② 解说稿 → ③ 视频合成 → 成片**

换一部片：`projects/<id>/profile.json` 随之切换（含 `ver`）。

<details>
<summary>命令行直跑（进阶）</summary>

```bash
PY=<带 opencv/scenedetect 的 python>
RUN=projects/<id>/产物/剧本/run_<ts>; KF=projects/<id>/素材/分镜/<片>/keyframes
SRT=projects/<id>/素材/字幕/<片>_OCR.srt

# 生成某窗剧本（需 QWEN_API_KEY）
$PY src/film_narrator/scriptgen/管线/single_pass_plot.py --scenes $RUN/window_segments.json \
    --keyframes $KF --ocr-srt $SRT --dialogue-mode subcopy --scene-ids W02 --output-dir $RUN/raw_plot
# 合并 → studio_view.json
$PY src/film_narrator/scriptgen/管线/combine_plots.py $RUN/raw_plot --scenes $RUN/window_segments.json
# 解说稿
python3 src/film_narrator/narration/generate.py --movie <片名> --input <剧本txt> --out-dir <项目>/产物/解说稿/studio_x
```
完整旗标见 `docs/管线总览.md`。
</details>

---

## ⚙️ 配置

| 项 | 位置 | 说明 |
|---|---|---|
| API 密钥 | `~/.codex/secrets.env` | 变量名见 `.env.example`；`keysrc.py` 统一读取，代码零明文 |
| 项目档案 | `projects/<id>/profile.json` | 字段骨架见 `config.example.json`；换片只改它 |
| 流水线解释器 | 环境变量 `ROLE_PY/_EXTRACT_PY/SCRIPT_PY` | 指向带 opencv/scenedetect 的 Python |

---

## 🔄 工作流程

```mermaid
flowchart LR
  A[源片] --> B[⓪ 片源体检]
  B --> C[① 分镜抽帧]
  B --> D[① OCR 字幕]
  C --> E[②a 角色表]
  D --> E
  C --> F[②b 多模态剧本]
  D --> F
  E --> F
  F --> G[② 解说稿]
  G --> H[③ 视频合成]
  H --> I([成片 *.mp4])
```

## 📁 目录结构

单一 `src/film_narrator/` 包：

```
src/film_narrator/
├── core/  capabilities/  services/     # 基础设施 · 外部适配 · 业务服务
├── studio/        # ① 创作台 Web(:8800) + 前端
├── scriptgen/     # ② 剧本管线 · 角色表 · 切窗
├── storyboard/    # ① 分镜抽帧
├── sourcecheck/   # ⓪ 片源体检
├── narration/     # ② 解说稿生成
├── synthesis/     # ③ 视频合成 · 剪辑工作台(:8765)
└── cli.py         # film-narrator 命令入口
```
数据一律落 `projects/<id>/`（不入 git）；`第三方/` 需自行安装。详见 `docs/`。

---

## 📦 环境要求

- macOS / Linux · `ffmpeg`/`ffprobe` 在 PATH · Node.js（OCR sidecar）
- Python ≥ 3.9（Web 服务仅标准库）；流水线需带 `opencv`/`scenedetect` 的独立环境（见 `src/film_narrator/storyboard/scripts/requirements.txt`）

---

## 🧪 开发与自检

```bash
ruff check src tests
mypy src/film_narrator/core src/film_narrator/cli.py
pytest
bash src/film_narrator/studio/自检/check_web.sh
```

---

## 🤝 贡献 · 📄 许可 · 🙏 致谢

- **贡献**：先读 [CONTRIBUTING.md](CONTRIBUTING.md)；报漏洞见 [SECURITY.md](SECURITY.md)。
- **许可**：[MIT](LICENSE)。第三方归属见 [NOTICE](NOTICE)（OpenCC/Apache-2.0、Lucide/ISC）；素材/成片版权归原权利人。
- **致谢**：[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC) · [Lucide](https://lucide.dev)

<!-- 可选：star-history 图，转 public 后启用
[![Star History Chart](https://api.star-history.com/svg?repos=minnichfazzio-creator/film-narrator&type=Date)](https://star-history.com/#minnichfazzio-creator/film-narrator&Date)
-->
