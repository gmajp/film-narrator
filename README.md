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

## 🤖 需要准备什么

| 能力 | 用在哪 | 必需 |
|---|---|---|
| 多模态模型（读关键帧＋听原声） | ① 剧本生成、违规帧探测 | 必需 |
| 文本模型 | ② 解说稿、③ 画面匹配、角色表 | 必需 |
| 联网搜索 | 角色表前置资料收集 | 可选 |
| 语音合成 | ③ 配音 | 可选，默认走免费 `edge-tts` |
| 字幕提取 | ① 前置：拿到带秒点的台词 | 可选，也可直接上传 `.srt` |

```bash
# ~/.codex/secrets.env（仓库外，0600）——两个 Key 即可跑通全链
QWEN_API_KEY=<你的通义千问 Key>   # ① 剧本（多模态）＋ ③ 画面匹配 / 角色表（文本）
ARK_API_KEY=<你的火山方舟 Key>    # ② 解说稿
```

各能力的变量优先级、可选后端与缺失时的具体行为，见
[docs/providers.md](docs/providers.md) 和 [.env.example](.env.example)。

## ⚙️ 环境

- macOS / Linux，Python ≥ 3.9（Web 服务仅标准库；CI 验证 3.10–3.12）
- `ffmpeg` / `ffprobe` 在 PATH
- 分镜、OCR、剧本需 `opencv` / `scenedetect` 等重依赖：`pip install -e ".[pipeline]"`
- Node.js 仅字幕 OCR sidecar 需要（可选）

## 📄 许可 · 参考

- [MIT](LICENSE)；第三方归属见 [NOTICE](NOTICE)。
- 参考：[NarratoAI](https://github.com/linyqh/NarratoAI) · [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR) · [OpenCC](https://github.com/BYVoid/OpenCC)
