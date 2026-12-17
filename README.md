# 视频转剧本 · 电影解说生产线

[![CI](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/ci.yml)
[![CodeQL](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/codeql.yml/badge.svg)](https://github.com/minnichfazzio-creator/film-narrator/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

[English](README.en.md) · 中文


把**一部电影**端到端转化为**解说成片**的工具链：片源体检 → 分镜/字幕 → 剧本生成 → 解说稿 → 视频合成。

> 现行主线 = 本地 **Web 创作台**（`http://localhost:8800`），同时保留命令行直跑方式。
> **一部片子＝一个项目**：数据全部按项目独立存放在 `projects/<id>/`，只有脚本与提示词跨项目共用（2026-12-09 定稿）。

---

## 一、项目解决的问题

手动把电影剪成带解说的短视频，要经历看片、抄台词、理剧情、写口播稿、配音、对齐画面、逐句字幕、渲染等繁琐步骤。本项目把这条流水线工具化：

- 用多模态模型自动把"画面+音频+OCR字幕"转成**带精确秒点的分场剧本**；
- 由剧本生成**第一/第三人称解说稿**；
- 把解说稿自动**匹配到原片镜头**，在工作台里人工微调后**配音、加句级字幕、渲染成片**。

适用对象：影视解说内容创作者、需要批量做解说短片的团队。产物含中间数据，最终以 `成片/*.mp4` 交付（可导剪映）。

---

## 二、主要功能

| 环节 | 功能 | 代码位置 |
|---|---|---|
| **⓪ 片源体检** | 上传/选定视频时的一次性准入四查：ffprobe 可解析 / 有视频轨+时长 / 有音频轨 / 缺 PTS≤1；只读元数据+包级 PTS 全扫（≈2s），不合格拒收 | `片源体检/scripts/check_source.py` |
| **① 分镜+抽帧** | 关键帧抽取（`g 帧号↔t 秒` 是全链时间坐标）；Web 分镜墙人工删镜/合拆镜头 | `分镜/scripts/extract_keyframes.py`、`创作台/fenjing.html` |
| **① 字幕 OCR** | 通过第三方 `Video-Subtitle-OCR` 作为子进程产出 `<片名>_OCR.srt`；浏览器只访问 8800，不跳转 | `第三方/Video-Subtitle-OCR`、`创作台/upstream.py` |
| **②a 角色表** | 定名单→抓取网站资料（百度/维基/TMDB/猫眼/1905）→生成角色表→后处理→对账 | `剧本生成/角色表/scripts/01~05` |
| **②b 剧本生成** | 每窗（帧图+音频+带编号字幕清单）送多模态模型纯感知，末尾报字幕号→程序发秒→合并成 `studio_view.json` + `*_marked.txt` | `剧本生成/管线/{single_pass_plot,combine_plots}.py`、`窗口工具/make_windows.py` |
| **② 解说稿** | 分场剧本→口播稿（方舟 Doubao / DashScope），三种风格提示词 | `解说稿生成/generate.py` + `提示词/*.md` |
| **③ 视频合成** | 句子表→场匹配(LLM)→剪辑表→剪辑工作台（补 TTS / 句级字幕 / 渲染）→ `成片/解说_*.mp4` | `视频合成/脚本/*.py`、`视频合成/剪辑工作台/editor_server.py` |

两个常驻 Web 服务：

| 端口 | 服务 | 职责 |
|---|---|---|
| **:8800 创作台** | `创作台/studio_server.py` | 材料上传（含分镜墙）→ ①内容理解(剧本审校) → ②解说稿 → ③合成入口 |
| **:8765 剪辑工作台** | `视频合成/剪辑工作台/editor_server.py` | ③时间线剪辑、配音、字幕、渲染成片 |

---

## 三、技术栈

- **后端 / 管线**：Python。创作台与③剪辑工作台主体**仅用标准库**（`http.server.ThreadingHTTPServer`，绑定 `127.0.0.1`）；分镜、角色表、剧本走带 `opencv / scenedetect / playwright` 等的独立解释器环境。
- **版本约束**：核心代码须同时在 **Python 3.8 与 3.11** 编译通过（曾踩 `dict|dict` 等 3.9+ 语法坑）。
- **多模态/AI**：剧本默认模型 `qwen3.8-omni-flash`；解说稿默认 `doubao-seed-2.1-lite`（方舟），亦支持 DashScope 通道。
- **TTS**：`edge-tts`（免费兜底），可切换方舟 / 百度 TTS。
- **媒体**：`ffmpeg` / `ffprobe`（系统级，需在 PATH）。
- **第三方组件**：`第三方/Video-Subtitle-OCR`（Python ≥3.10 独立 venv，MIT，零改动内置）作 OCR 后端；`lightocr-sidecar`（Node.js）。
- **前端**：原生 HTML/CSS/JS 多页面（无打包框架）。

---

## 四、项目目录结构

```
视频转剧本/
├── README.md / docs/管线总览.md      本文件 + 跨包管线地图（环节顺序、数据流、CLI 直跑用法）
├── requirements.txt             Python 依赖（不含系统级 ffmpeg / OCR 大环境）
├── config.example.json          项目档案 profile.json 的字段骨架示例（不含真实路径/密钥）
├── .env.example                 密钥变量名清单（真值写在仓库外 ~/.codex/secrets.env）
├── keysrc.py                    统一密钥读取：环境变量 → ~/.codex/secrets.env → 旧落盘
├── t2s.py                       中文繁→简单字归一（纯标准库，供台词匹配）
│
├── 创作台/                       【①② web 服务 + 页面】
│   ├── studio_server.py           :8800 主服务
│   ├── gateway.py                 按 pid 钉死 worker 的网关（多项目隔离）
│   ├── upstream.py                OCR 子进程转调（127.0.0.1:8801）
│   ├── launch_studio.py           双 fork 后台常驻启动
│   ├── index.html / step2.html / step3.html / shell.html / upload.html / fenjing.html / projects.html
│   ├── theme.css / 控件.css / icons.spr   主题 / 控件层 / 图标精灵
│   ├── qc_scan.py                 质检扫描
│   └── 自检/                      语法/结构/服务/浏览器冒烟自检
├── 剧本生成/                     【② 代码】
│   ├── 管线/                      single_pass_plot.py / combine_plots.py / redact.py + 提示词/
│   ├── 窗口工具/                  make_windows.py（切窗）/ probe_moderation.py（违规帧探测）
│   └── 角色表/scripts/            01_定名单 → 05_对账 全流程
├── 分镜/                         scripts/extract_keyframes.py（关键帧抽取）
├── 片源体检/                     scripts/check_source.py（环节⓪准入四查）
├── 解说稿生成/                   generate.py + 提示词/（第一人称 / 第一人称_简易版 / 第三人称顺叙）
├── 视频合成/                     【③ 代码】
│   ├── 脚本/                      profile.py / build_sentences.py / scene_match.py / match_from_table.py
│   ├── 剪辑工作台/                editor_server.py（:8765）+ timeline_ops.py + 自检/测试
│   ├── 提示词/ config/           场匹配提示词 / 兜底影片档案
│   └── 中间产物/                  工作台运行时生成（audio/png/clips）
├── tools/                        运维小工具（试听_百度TTS.sh）
├── 第三方/                        【外部依赖】Video-Subtitle-OCR + lightocr-sidecar（字幕 OCR 用，需自行安装）
│
└── projects/                     【数据·唯一去处，默认不入 git】一部片一个自包含项目
    ├── index.json / README.md     项目台账
    ├── current                    当前项目 id
    └── <id>/
        ├── profile.json           项目清单：素材与产物绝对路径都写在这里
        ├── state/                 运行态：material、ocr_job、source_facts、edits、任务号…
        ├── 素材/{视频,字幕,分镜}/   源视频 / OCR字幕 / keyframes+_fenjing.log
        ├── 产物/{剧本,定稿,角色表,解说稿,成片}/  + 索引.json
        └── 合成/                   ③剪辑工程（rows/subs/anchors/音频/画面/字幕图/历史/报告）
```

> **数据只进 `projects/`，代码包内不放数据**（硬规矩）。路径一律经 `studio_server.py` 的 `out_write()/out_dirs()/src_write()/fj_dir()` 与 `视频合成/脚本/profile.py`，不手写绝对路径。

---

## 五、安装方法

1. **系统依赖**（macOS / Linux）：
   - `ffmpeg` 与 `ffprobe` 需在 PATH 中；
   - Node.js（用于字幕 OCR 的 `lightocr-sidecar`）。
2. **Python 基础环境**（跑创作台/③，仅标准库即可）：`python3`。
3. **安装管线 Python 依赖**：
   ```bash
   pip install -r requirements.txt
   # 角色表用 playwright 抓网站资料，需额外：
   playwright install chromium
   # 分镜抽帧独立环境依赖：
   pip install -r 分镜/scripts/requirements.txt
   ```
4. **第三方 OCR 环境**（`第三方/` 默认不进 git，需自行准备）：
   ```bash
   bash 第三方/Video-Subtitle-OCR/setup_上游.sh onnxruntime   # 轻档 RapidOCR
   ```
   详见 `第三方/README.md`。
5. **多解释器环境**（分镜/角色表/剧本用带 opencv/scenedetect 的环境）：见下节"环境配置"。
6. **装防泄漏钩子（首次 clone 后执行一次）**：仓库带 `.githooks/pre-commit`，提交前自动扫描暂存内容、拦截密钥/绝对路径/PII 泄漏：
   ```bash
   cp .githooks/pre-commit .githooks/post-commit .git/hooks/ && chmod +x .git/hooks/pre-commit
   # 或改用共享目录： git config core.hooksPath .githooks   （注意：会同时接管 post-commit，二选一）
   ```

---

## 六、环境配置方法

- **密钥**（仓库内不存明文密钥，真值走仓库外文件）：
  ```bash
  # 写入 ~/.codex/secrets.env 并 chmod 600，或 export 环境变量（下面是真实读取的变量名，仅占位勿写密钥）
  SCRIPT_API_KEY=            # omni 剧本生成专用（优先；缺省回落 QWEN/DASHSCOPE/LLM）
  QWEN_API_KEY= / DASHSCOPE_API_KEY= / LLM_API_KEY= / AI_API_KEY=   # 模型 key，按需
  ARK_API_KEY=               # 方舟 Doubao（解说稿生成）
  TAVILY_API_KEY=            # 角色表联网搜资料（可选）
  BAIDU_API_KEY= / BAIDU_SECRET_KEY=   # 百度 TTS（代码读此名）
  MOSS_API_KEY=              # MOSS TTS（也可填 state/tts_config.json）
  ```
  完整清单见 `.env.example`（与代码同步维护），读取逻辑见 `keysrc.py`。
- **管线子进程解释器**：在 `创作台/studio_server.py` 顶部的 `ROLE_PY / _EXTRACT_PY / SCRIPT_PY`（或同名环境变量）指定，指向带 opencv/scenedetect 的 Python（示例：`~/opt/anaconda3/envs/cv_env/bin/python`）。
- **OCR sidecar 端口**：`upstream.py` 默认在 `127.0.0.1:8801` 起子进程；studio→editor 内部端口由网关分配的 `EDITOR_PORT`（单实例回落 8765）。
- **TTS/模型等运行态配置**：位于 `创作台/state/`（`tts_config.json / llm_config.json / ark_key.json` 等，含密钥，已在 `.gitignore` 中排除）。

---

## 七、启动方法

**方式 0 · 作为包安装（推荐，标准用法）**
```bash
pip install -e ".[dev]"          # 安装 film-narrator 包 + 开发依赖(pytest/ruff)
film-narrator studio             # 启动 创作台 → http://localhost:8800
film-narrator editor             # 启动 剪辑工作台 → http://localhost:8765
film-narrator all                # 两者一起起
# 开发：pytest（tests/ 包测试）· ruff check src tests（新代码 lint）
```
> 说明：本仓库是"从 checkout 运行"的本地应用（依赖 gitignore 掉的数据与独立流水线 venv），`film-narrator` 入口会自动定位仓库根再拉起原有服务，不改变既有启动方式。

**方式 A · 前台启动（任何机器通用）**
```bash
python3 创作台/studio_server.py 8800            # 创作台 → http://localhost:8800
python3 视频合成/剪辑工作台/editor_server.py 8765   # 剪辑工作台 → http://localhost:8765
```

**方式 B · 后台常驻**
```bash
python3 创作台/launch_studio.py                 # 双 fork 脱离会话，日志 /tmp/studio_8800.log
# macOS 本机 launchd（可选）：
launchctl kickstart -k gui/$(id -u)/com.<user>.studio8800
launchctl kickstart -k gui/$(id -u)/com.<user>.editor8765
```

**自检**
```bash
bash 创作台/自检/check_web.sh        # 语法/结构 → 服务与接口 → 浏览器冒烟（WITH_BROWSER=1 开第三段）
```

> 改 `studio_server.py` 需重启服务生效；改 `single_pass_plot.py` 不需重启（子进程每次新起）。

---

## 八、使用方法

### 主力：Web 创作台（`http://localhost:8800`）
选/建项目 → 材料上传 → **①生成剧本**（自动切窗+并行全片+合并+写回）→ 审校 → **②解说稿** → **③视频合成**。换电影 checklist：
`选片/传字幕/传片 → ①分镜(过闸+分镜墙删镜) → ②a角色表 → ②b生成+审校 → ②解说稿 → ③合成`，`profile.json`（含 `ver`）随之切换。

### ③ 剪辑工作台（`http://localhost:8765`）
Excel 式编辑时间线；流水线：改文字 →「音频生成」→「画面匹配」(先配音) → 双红点清零 → 可渲染。

### CLI 备用（关键命令）
```bash
PY=/path/to/cv_env/bin/python          # 管线子进程解释器（带 opencv/scenedetect）
RUN=projects/<id>/产物/剧本/run_<ts>; KF=projects/<id>/素材/分镜/<片>/keyframes
SRT=projects/<id>/素材/字幕/<片>_OCR.srt

# ②b 生成某窗剧本（有字幕=subcopy，需 QWEN_API_KEY）
$PY 剧本生成/管线/single_pass_plot.py --scenes $RUN/window_segments.json --keyframes $KF \
    --ocr-srt $SRT --dialogue-mode subcopy --role-reference <role_table.md> \
    --scene-ids W02,W03 --model qwen3.8-omni-flash --output-dir $RUN/raw_plot

# 合并 → studio_view.json
$PY 剧本生成/管线/combine_plots.py $RUN/raw_plot --scenes $RUN/window_segments.json

# ② 解说稿（方舟 Doubao）
python3 解说稿生成/generate.py --movie <片名> --input <剧本txt绝对路径> \
    --out-dir projects/<id>/产物/解说稿/studio_<ts>

# ③ 视频合成（取句之后的步骤都在剪辑工作台里做）
cd 视频合成 && python3 脚本/build_sentences.py
LINES=v23_lines.tsv TABOUT=剪辑表.tsv python3 脚本/scene_match.py
TAB=剪辑表.tsv VER=v23 RSV=v23_R.tsv python3 脚本/match_from_table.py
python3 剪辑工作台/editor_server.py 8765
```
完整旗标与各包细节见 `docs/管线总览.md` 及各包 `README.md`。

---

## 九、输入 / 输出示例

**输入**：一部电影源片（`.mp4/.mov/.mkv/.webm` 等 ffmpeg 可解析、含视频+音频轨、缺 PTS≤1）。

**项目档案** `projects/<id>/profile.json`（骨架见 `config.example.json`）：
```json
{
  "name": "灵异第六感", "film": "第六感", "year": "1999", "ver": "v23",
  "src_video": ".../素材/视频/灵异第六感 HD中字_单轴版.mp4",
  "script_marked": ".../产物/剧本/run_.../raw_plot/combined/raw_plot_combined_marked.txt",
  "script_json": ".../raw_plot/combined/studio_view.json",
  "draft": ".../产物/解说稿/studio_1216_1716/解说稿_第六感.md",
  "out_dir": ".../产物/成片",
  "voice": "zh-CN-YunxiNeural", "rate": "+18%", "gap": 0.08
}
```

**②b 剧本输出**（`*_marked.txt` 片段，每行带帧号 `g` 与绝对秒 `t`）：
```
1.场景：夜 内 克罗宅
出场人物：安娜、麦尔康·克罗
<!--g=13-25 t=162.4-187.2s-->▲ 酒窖内，木架横档间排列着深色酒瓶；安娜身穿紫红色蛇纹吊带裙从木门后走出…
<!--unit_id=101 sub=1 t=221.3-223.3-->安娜: "It's gettin' cold."（天气转凉了）
```

**② 解说稿输出**（`解说稿_<片名>.md` 片段）：
```
一个男人中枪后醒来
妻子不再和他说话
直到一个男孩告诉他原因

儿童心理学家马尔科姆刚获得市长嘉奖
妻子安娜终于觉得他的付出被看见
…
```

**③ 最终输出**：`projects/<id>/产物/成片/解说_*.mp4`（句级字幕 + TTS 配音 + 原片画面，可导剪映）。

---

## 十、注意事项

1. **数据/环境/运行态不进 git**：`.gitignore` 已排除 `projects/`、`output/`、`第三方/`、`创作台/state/`、`*.log`、媒体大文件——本仓库定位是**只发布代码**。项目数据（约 GB 级）随 `projects/<id>/` 整目录打包/迁移，不走 git。
2. **不删文件**：历史约定为改动前先备份（本地 git 镜像 `backup` + tag），清理一律 `mv` 到 `~/Desktop/历史/<动作>_<时间戳>/` 并留 `MANIFEST.json` + `restore.sh`；仓库内残留的 `_backup_*` / `备份_*` 目录属历史快照，非现行功能代码。
3. **slug 目录名是程序真值**：网站资料/名单目录由 `_role_slug()` 生成，手工改名会导致下次生成另开目录。
4. **代码不带版本号、不写片名**：文件名用功能名，版本/方法写 README。
5. **台词时间可信度看每行 `t_src`**：`sub`=字幕真值、`interp`=内插假时间、`model`=模型自报；无字幕/新增句只能是后两者。
6. **fused 台词本已停用**：③原声秒点优先采信解说稿原片行自带秒点，缺失自动降级用剧本窗口（精度略降，有警告）。
7. **端口固定绑 `127.0.0.1`**：创作台/剪辑工作台仅本机可访问，不对外网暴露。
8. **双 Python 版本兼容**：改核心代码须确保 py3.8 与 py3.11 均编译通过。

---

## 十一、License

- **本仓库（工具代码）**：采用 **MIT License**，全文见根目录 `LICENSE` 文件。Copyright © 2026 shuying。
- **部件级第三方归属**：仓库内嵌的第三方数据/素材（`t2s.py` 的 OpenCC 繁简映射·Apache-2.0、`创作台/icons.spr` 的 Lucide 图标·ISC）仍归原权利人所有、受各自上游许可约束，本仓库 MIT **不**对其重新授权；详见根目录 `NOTICE`。
- **第三方组件**：`第三方/Video-Subtitle-OCR` 以 **MIT License**（Copyright © BootTrace and Video Subtitle OCR contributors）零改动内置，其许可证随该目录 `LICENSE` 原样保留，仍受各自上游协议约束。
- **数据/产物**：`projects/` 内的影片素材、字幕、解说稿、成片版权归原权利人所有，本工具不附带任何素材内容的使用许可。
