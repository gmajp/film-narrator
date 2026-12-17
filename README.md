# 🎬 film-narrator

[中文](README.md) · [English](README.en.md)

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

把一部电影端到端做成带配音、字幕的解说成片：**片源体检 → 分镜/OCR → 角色表 → 多模态剧本 → 解说稿 → 视频合成**。全本地运行，密钥只存仓库外。

## 🎬 界面预览

**项目库** · 卡片可拖拽排序，色条是各环节进度
![项目库](docs/screenshots/projects.png)

**材料上传** · 片源预览、字幕 OCR、角色名单与角色表
![材料上传](docs/screenshots/upload.png)

**① 内容理解** · 分场剧本，台词／画面／秒点逐条可改
![内容理解](docs/screenshots/studio.png)

**② 解说稿** · 生成口播稿，可编辑、校验、导入
![解说稿](docs/screenshots/step2.png)

**③ 视频合成** · 句级时间轴，配音 → 画面匹配 → 渲染成片
![视频合成](docs/screenshots/step3.png)

## 🚀 快速开始

需自备模型 API Key（会产生调用费用），对应关系见下方「模型与密钥」。

```bash
# 1. 安装
git clone https://github.com/minnichfazzio-creator/film-narrator.git
cd film-narrator && pip install -e ".[dev]"

# 2. 配置密钥（写到仓库外，绝不入库）
mkdir -p ~/.codex && cp .env.example ~/.codex/secrets.env && chmod 600 ~/.codex/secrets.env
#    编辑 ~/.codex/secrets.env，填入你的 API Key

# 3. 启动（一条命令，剪辑台随创作台自动拉起）
film-narrator studio     # → http://localhost:8800
```

在浏览器打开创作台，依次完成 **材料上传 → ① 内容理解 → ② 解说稿 → ③ 视频合成**（左上 `←` 回项目库新建或切换）。

## 🤖 模型与密钥

| 用途 | 需要配置的变量 | 供应商 |
|---|---|---|
| ① 剧本生成、③ 画面匹配、角色表 | `SCRIPT_API_KEY` / `QWEN_API_KEY` / `DASHSCOPE_API_KEY` / `LLM_API_KEY`（任一，按此优先级取） | 通义千问 / DashScope |
| ② 解说稿 | `ARK_API_KEY` | 火山方舟 Doubao |
| ③ 配音 | 留空即用免费 `edge-tts`；或 `BAIDU_API_KEY` + `BAIDU_SECRET_KEY`；或 `MOSS_API_KEY` | 百度 / MOSS |
| 角色表联网资料（可选） | `TAVILY_API_KEY` | Tavily |

跑通整条链路最少只需两个：一个 Qwen/DashScope 系（覆盖 ①③ 与角色表）＋ `ARK_API_KEY`（②）；
配音默认免费、联网资料可选。全部写进仓库外的 `~/.codex/secrets.env`，完整清单见 [.env.example](.env.example)。

## ⚙️ 环境

- macOS / Linux，Python ≥ 3.9（Web 服务仅标准库；CI 验证 3.10–3.12）
- `ffmpeg` / `ffprobe` 在 PATH
- 分镜、OCR、剧本需 `opencv` / `scenedetect` 等重依赖：`pip install -e ".[pipeline]"`
- Node.js 仅字幕 OCR sidecar 需要（可选）

## 📄 许可 · 参考

- [MIT](LICENSE)；第三方归属见 [NOTICE](NOTICE)。
- 参考：[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
