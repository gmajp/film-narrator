<div align="center">

# 🎬 film-narrator · 电影解说生产线

**把一部电影，端到端做成带配音、字幕的解说成片。**

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey)](#-环境要求)

> 一部片子＝一个项目：数据全部按项目独立存放在 `projects/<id>/`，只有脚本与提示词跨项目共用。
> 全本地运行，密钥只存仓库外，浏览器只访问本机端口。

</div>

---

## ✨ 核心能力

- 🩺 **片源体检** — 上传即做准入四查（可解析 / 视频轨+时长 / 音频轨 / 缺 PTS≤1），只读元数据、不解码。
- 🎞️ **分镜 + 字幕 OCR** — 关键帧抽取（`帧号↔秒` 全链时间坐标）+ 第三方 OCR 出 `.srt`，配 Web 分镜墙人工删镜。
- 👥 **角色表** — 定名单 → 抓百度/维基/TMDB/猫眼/1905 → 生成 → 后处理 → 对账。
- 🧠 **多模态剧本生成** — 每窗「帧图 + 音频 + 带编号字幕」喂模型纯感知，程序报号发秒，产出带精确秒点的分场剧本。
- 🎙️ **解说稿** — 分场剧本 → 口播稿，支持第一/第三人称多种风格。
- 🎬 **视频合成** — 句子表 → 场匹配 → 剪辑工作台（补 TTS / 句级字幕 / 渲染成片），Excel 式时间线编辑。
- 🔒 **安全** — 密钥经 `keysrc` 从仓库外读取；`pre-commit` 钩子拦截误提交；服务仅绑 `127.0.0.1`。

---

## 🚀 快速开始

### 1. 安装
```bash
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator
pip install -e ".[dev]"          # 安装包 + 开发依赖(pytest/ruff/mypy)
```

### 2. 配置密钥（写到仓库外，绝不入库）
```bash
mkdir -p ~/.codex
cp .env.example ~/.codex/secrets.env   # 填入你的 API Key，然后：
chmod 600 ~/.codex/secrets.env
```

### 3. 启动
```bash
film-narrator studio     # 创作台  → http://localhost:8800
film-narrator editor     # 剪辑工作台 → http://localhost:8765
film-narrator all        # 两者一起起
```
> 不想装包也可以直接跑：`python3 src/film_narrator/studio/studio_server.py 8800`

### 4. 用
浏览器打开 **http://localhost:8800** → 选/建项目 → 材料上传 → ①内容理解 → ②解说稿 → ③视频合成。

---

## 🔄 工作流程

```
源片 ─⓪片源体检─→ ①分镜抽帧 + ①OCR字幕 ─→ ②a角色表
                                              │
      ②b 剧本(多模态: 帧+音频+字幕→报号发秒) ←─┘
              │
      ② 解说稿(剧本→口播稿)
              │
      ③ 视频合成(句子表→场匹配→剪辑工作台: 配音/字幕/渲染) → 成片/*.mp4
```
全链统一时间坐标：**`g 帧号 ↔ t 秒`**。

---

## 📦 环境要求

| 依赖 | 说明 |
|---|---|
| 系统 | macOS / Linux |
| `ffmpeg` / `ffprobe` | 需在 PATH |
| Node.js | 字幕 OCR 的 `lightocr-sidecar` |
| Python ≥ 3.9 | 创作台/剪辑工作台主体**仅标准库** |
| 独立流水线环境 | 分镜/角色表/剧本需 `opencv`/`scenedetect` 等，见 `src/film_narrator/storyboard/scripts/requirements.txt` |
| API 密钥 | 通义千问 / 方舟 / DashScope / 百度TTS 等，按需启用 |

> 流水线用哪个 Python：改 `studio_server.py` 顶部 `ROLE_PY / _EXTRACT_PY / SCRIPT_PY`（或同名环境变量）。

---

## 🗂 项目结构

```
film-narrator/
├── src/film_narrator/          # 单一 Python 包（分层）
│   ├── core/                   # 路径/配置/密钥
│   ├── capabilities/           # 外部适配（媒体/OCR/模型…）
│   ├── services/               # 业务服务（时间轴等）
│   ├── studio/                 # ① 创作台 Web 服务(:8800) + 前端页面
│   ├── scriptgen/              # ② 剧本管线 · 角色表 · 切窗
│   ├── storyboard/             # ① 分镜抽帧
│   ├── sourcecheck/            # ⓪ 片源体检
│   ├── narration/              # ② 解说稿生成
│   ├── synthesis/              # ③ 视频合成 · 剪辑工作台(:8765)
│   └── cli.py                  # film-narrator 命令入口
├── tests/  docs/  .github/     # 测试 / 文档 / CI
├── projects/                   # 【数据·唯一去处，不入 git】每项目自包含
├── 第三方/                      # 【外部依赖，需自行安装，不入 git】
└── pyproject.toml  LICENSE  NOTICE  .env.example  config.example.json
```

---

## ⚙️ 配置

- **密钥**：变量名见 `.env.example`，真值放 `~/.codex/secrets.env`（`keysrc.py` 统一读取，代码/仓库零明文）。
- **项目档案**：`projects/<id>/profile.json`（字段骨架见 `config.example.json`）——换片只改它。
- **运行态**：`src/film_narrator/studio/state/` 等（含密钥，已 `.gitignore` 排除）。

---

## 🧪 开发与自检

```bash
ruff check src tests            # 代码规范
mypy src/film_narrator/core src/film_narrator/cli.py   # 类型检查
pytest                          # 单元测试
bash src/film_narrator/studio/自检/check_web.sh   # 语法/服务/接口冒烟
```
提交前自动跑 `pre-commit`（防泄漏钩子拦截密钥/绝对路径/PII）。

---

## ❗ 注意事项

1. **数据只进 `projects/`**，代码包内不放数据；媒体/运行态/密钥都不入 git（见 `.gitignore`）。
2. **双 Python 环境**：Web 服务用标准库；流水线脚本用带 opencv/scenedetect 的独立环境。
3. **端口仅本机**：创作台/剪辑工作台只绑 `127.0.0.1`，不对外网暴露。
4. **换片 checklist**：选片/传字幕/传片 → ①分镜(过闸+分镜墙) → ②a角色表 → ②b生成+审校 → ②解说稿 → ③合成。

---

## 🤝 反馈与贡献

- 提 Issue / PR：欢迎，先读 [CONTRIBUTING.md](CONTRIBUTING.md)。
- 报漏洞：见 [SECURITY.md](SECURITY.md)（勿开公开 Issue）。

## 📄 许可证

- 本项目代码采用 **MIT License**（见 [LICENSE](LICENSE)）。
- 第三方归属见 [NOTICE](NOTICE)：`core` 内嵌 OpenCC 繁简映射（Apache-2.0）、`studio` 图标源自 Lucide（ISC）；`第三方/` 各组件受其上游协议约束。
- 影片素材/字幕/成片版权归原权利人，本工具不附带任何素材使用许可。

## 🙏 致谢 / 参考

[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC) · [Lucide](https://lucide.dev)
