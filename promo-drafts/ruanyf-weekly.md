Title: 【开源自荐】film-narrator：把电影变成解说视频，每一步可人工审校的开源生产线（AI 工具）

film-narrator 是一个开源的电影解说制作工具（https://github.com/gmajp/film-narrator）。给它一部电影原片，它把分镜、剧本、解说稿、配音、剪辑合成整条流程搬到浏览器里，每一步都先生成结果，你检查、修改、确认后再进入下一步。

![demo gif](https://github.com/user-attachments/assets/635fac38-8c3c-49b9-b33d-b1322770d159)

## 核心特性

- 🎬 分镜抽帧：原片自动切成镜头墙，片头片尾广告可以直接删掉
- 💬 字幕识别：在画面上框选字幕区域，提取台词和时间戳，作为剧本生成的依据
- 📋 结构化剧本：先把电影变成逐条可编辑的分镜剧本，点哪条改哪条。这是它和「一键成片」类工具最大的区别：机器出初稿，人来审稿
- 🎙 解说稿生成：目前提供第一人称和第三人称两种写法，也可以导出剧本让别的 AI 改写，保持格式即可
- 🔊 视频合成：多家 TTS 服务商可选音色，画面自动匹配解说词，时间戳不对手动改，预览满意后渲染成片
- 🖥 全流程本地运行，素材不出自己机器

## 安装

有 Docker 的话一条命令：

```bash
git clone https://github.com/gmajp/film-narrator.git && cd film-narrator
docker compose up --build
```

或源码运行（Python ≥ 3.10、Node.js ≥ 22、FFmpeg 含 libass）：

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[pipeline]"
python -m playwright install chromium
```

另外需要自备一个 LLM API key。

技术栈：Python + React + FFmpeg。协议：MIT。以《降临》为例的成片 demo 和 2 分钟介绍视频见 [Releases](https://github.com/gmajp/film-narrator/releases)。
