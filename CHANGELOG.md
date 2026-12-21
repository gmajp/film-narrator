# 更新日志

本项目遵循[保持标准版本 (Keep a Changelog)](https://keepachangelog.com/zh-CN/1.1.0/)
与[语义化版本 (SemVer)](https://semver.org/lang/zh-CN/)。

## [Unreleased]
### Changed
- 渲染提速（借鉴 Qwen-MM-Plugins omni-chatcut「电影解说」分片模型）：字幕烧录改为 libass `subtitles` 滤镜（段级 ASS，按 cue 时间轴绘制），替代 N 层全幅 PNG overlay——超长多字幕段复杂度从 O(帧×条数) 降为 O(帧)，实测 109s×29 字幕段由 8 分钟+ 未完成降至 14.5s；整片渲染改 4 路并行（对齐「补切」线程池范式）；新增 `fin_fresh` 签名增量复用，未变段直接复用旧产物（改一句不再全片重渲）；`mkpng` 原子写防并发半图；`RENDER_VER` v18→v19 使旧产物作废重渲。实测 p001 全量重渲 242s（含整片拼接），二次渲染段处理秒级命中、仅剩拼接 ~110s。
- Windows OCR 从 videocr+Tesseract 改为与 macOS 一致的内置上游 Video-Subtitle-OCR（LightOCR sidecar）；`upstream.py` 接线跨平台化（venv 路径 / 日志目录 / 起进程 / sidecar 启动）。
- 统一要求 Python 3.10–3.12（原 3.9）；`setup ocr` 增加上游 venv 的 Python 版本校验。
- 新增启动前检查 `preflight`，覆盖 `film-narrator studio`、直接跑 `studio_server.py`、`gateway.py` 三个入口：缺 ffmpeg / 流水线依赖 / 上游 OCR / 百炼 / Tavily 密钥则拒绝启动，可用 `--skip-check` 或 `FILM_NARRATOR_SKIP_CHECK=1` 跳过。
### Added
- `preflight` 新增 `ffmpeg-libass` 检查（探测候选 ffmpeg 是否具备 `subtitles` 滤镜）：渲染烧字幕依赖 libass，macOS Homebrew 默认精简版 `ffmpeg` 不含，需 `brew install ffmpeg-full`，或用环境变量 `FILM_NARRATOR_FFMPEG` 指定带 libass 的二进制；README 同步更新要求。
- 内置上游 Video-Subtitle-OCR 与 lightocr-sidecar 源码进仓库（`第三方/` 不再整体 gitignore，仅排除其 `data/`、`.venv/`、`node_modules/`），克隆后自带 OCR。
### Removed
- 移除 `ocr-windows`（videocr/pytesseract）可选依赖与 Windows 的 Tesseract 安装路径。
### Added
- `config.toml` 改为 NarratoAI 式能力块结构：`[providers.*]` 注册服务商（密钥填一次），`[plot]`/`[cast]`/`[narration]`/`[match]`/`[tavily]`/`[tts]` 各能力块自包含 provider、model 与可选参数；任意 OpenAI 兼容第三方厂商（智谱/DeepSeek/自建等）注册后能力块写 provider 名即可选用，密钥按 base_url 实时解析。除固定的 tavily 与剧情理解模型外，cast/narration/match 均可自定义。
- `config.toml` 增加未知段/键校验（`doctor` 列出拼错项与未引用的 provider）与 `[advanced]` 调优段（`baike_appid`，注入角色表子进程）；providers.md 写明优先级：环境变量 > config.toml > 内置默认。
- 单一配置文件 `~/.film-narrator/config.toml`：密钥与各能力块模型收进一个文件，能力块支持 `alternatives` 比稿备选与行内 `base_url`/`api_key` 端点覆盖；`core/config.py` 负责读取与校验，`config.example.toml` 为模板，`doctor` 报告加载状态。
- 新增 `core/runtime.py`：把流水线子进程的解释器解析、依赖探测、pid 文件登记与跨平台进程终止收敛到一处。创作台启动即探测分镜解释器是否真的具备 numpy/opencv/av/scenedetect，缺依赖当场告警并给出修复命令，不再让子进程在 import 阶段静默崩溃。
- 容器/远程部署访问鉴权：`FILM_NARRATOR_CONTAINER=1` 或显式 `FILM_NARRATOR_TOKEN` 时启用访问口令（一次性地址种 Cookie / `Authorization` Bearer 头 / `studio_auth` Cookie 三种方式），`/healthz` 探针豁免，本地 127.0.0.1 模式行为不变。
- 文本任务改为配置驱动：角色表／解说稿／画面匹配的可选模型完全来自 `~/.film-narrator/<task>.json`，代码里不再保留内置模型名单。创作台首次读取时按默认表生成该文件（只写密钥可用的服务商），此后界面与管线只读文件。每个任务支持多个档案，② 解说稿下拉可来回切换比稿。
- 模型档案的 `key` 留空即复用 `config.toml` 中对应服务商的密钥；密钥只留在本机 `0600` 文件，不入库、不进浏览器、也不经网页写入。
- 新增 `film-narrator doctor --models`，对每个档案发一条单 token 请求，校验端点、密钥与模型 ID。
- 项目页拖拽排序：默认「自定义顺序」档，拖动卡片重排并持久化到 `projects/index.json`，支持键盘 `Alt+←/→`，触屏长按 200ms 进入拖拽。
- CI 新增端到端 `smoke` job：真实起服务、上传两镜头样片、跑完分镜抽帧并断言产物 json，覆盖此前从未被执行过的流水线子进程路径；按 ubuntu + windows 双平台矩阵跑（fail-fast 关闭），把分镜在 Windows 上的进程/进程树管理从「代码正确」变「实测通过」。

### Removed
- 统一配置入口：移除 `.env.example`、`~/.codex/secrets.env` 与 `~/.film-narrator/secrets.env` 的文件读取，以及旧版 `[keys]`/`[models]`/`[models.using]`/`[models.bases]` 段。`~/.film-narrator/config.toml` 是唯一的密钥与模型配置文件（进程环境变量仍可临时覆盖）。`keysrc.py` 改为纯垫片，仅转发到 `core/secrets.py`，不再加载任何密钥文件。

### Changed
- 配置按功能分组，新增 `[tts]` 段：`engine`（edge/moss/baidu）成为剪辑台配音的默认引擎（UI 仍可覆盖）；`config.example.toml` 明确标注文本模型除剧情理解外均可换、以及 MOSS/百度音色克隆的填法。
- 所有用户可见报错与文档（README/README.en/providers/deployment/getting-started/SECURITY/CONTRIBUTING）同步改为指向 `config.toml` 能力块；`<task>.json` 模型档案的首值改由对应能力块生成（`plot` 的生成参数同样来自 `[plot]` 块）。
- 部署与访问安全从 README 移入 `docs/deployment.md`：README 只留三行指引与链接，绑定地址、鉴权细节、SSH 隧道、反代、健康检查与凭据存放集中到部署文档，`docs/index.md` 与 `mkdocs.yml` 导航同步。
- 下拉展开层跟随界面主题：原生 `select` 的弹层由系统绘制（浅色底、选中条跟随 macOS 强调色），与深色界面不符。现在收起态仍是原生控件，展开层由共享片段接管，支持鼠标与键盘操作，创作台与剪辑台共用同一份实现。
- 解说稿生成走 `NARRATION_API_BASE` 时保留服务商语义：方舟映射别名并发送 `thinking`，百炼发送 `enable_thinking`，其它端点不发送思考字段。
- ① 内容理解「导出」下载的文件改为带时间标记的 marked 版，与「导入」要求的格式一致，可直接重新导入。
- `film-narrator studio` 自动拉起剪辑台，移除 `editor` 子命令。
- 新建/复制项目弹窗的「备注」输入框高度减半。
- 移除「第一人称简易版」提示词档位，`gen_style()` 对已删档位自动回落。
- 剧本生成脚本更名 `single_pass_plot.py` → `generate_plot.py`，与 `combine_plots.py` 构成 generate/combine 配对。
- 代码中不再出现本机私有路径，流水线解释器与归档落点改由环境变量指定。

### Fixed
- 网关上传超过 2 GiB 的文件必然失败：`gateway.py` 把整个请求体读进内存再一次性 `send()`，而 macOS/BSD 的 `send()`/`write()` 拒绝超过 `INT32_MAX` 的单次请求，直接 `EINVAL` 断连，浏览器只能报"上传失败"。现改为请求与响应双向 1 MB 分块搬运，实测阈值从 2048 MiB 起消失（2047 MiB 旧版可过、2049 MiB 旧版断连，新版全部通过）。同一处修复也解决了大文件响应被整体缓冲导致的预览卡顿。
- 上传缺少体积上限：新增 `FILM_NARRATOR_MAX_UPLOAD_MB`（默认 8192），超限先读完请求体再返回 413 与可读原因，不再静默掐断连接。
- 前端把上传失败吞成"上传失败"四个字：现在会带出 HTTP 状态码与响应内容前 160 字符，网络中断与上游拒绝也能区分。
- 连接中断类异常逃逸到 socketserver，一次运行日志里刷出 1800+ 条 traceback 埋掉真实错误：写响应改为容忍断连，服务端按异常类型过滤这类噪声。
- 打包缺失资源文件：`pyproject.toml` 未开启 `include-package-data`，构建出的 wheel 只含 `.py`，创作台页面、提示词模板与配置全部落空。`pip install -e .` 不受影响，非可编辑安装会直接不可用。现补齐 package-data 并新增打包回归测试。
- `state/` 目录缺失导致保存失败：该目录不入库，新克隆的仓库里没有它，此前任何一次模型／风格／参数选择都会因父目录不存在而中断请求。
- 停止剧本生成时重复输出两行「已停止」日志；全新重跑不再把上一次的窗口结果混进当前视图。
- ① 内容理解「导出」按钮无反应：`do_export()` 未把结果返回给接口，前端拿不到文件路径。
- 容器模式在 macOS 上因监听地址反查缓慢导致启动超时。
- 分镜/抽帧改用 pid 文件（随产物目录、按视频隔离）判断进程与终止进程树，去掉 Windows 上根本不存在、会静默失效的 pgrep/killpg；重复点击不再叠加多个抽取进程抢同一 `--clean-output` 目录。
- 分镜状态里 `running` 与 `err` 不再同时为真，失败原因（含子进程日志尾部，如 `ModuleNotFoundError`）透到界面并落盘为目录内的失败标记，重启或切项目后仍能如实还原“失败”而非误判运行中。

### Migration
- 若本机已存在旧格式的 `~/.film-narrator/narration.json`（单档案），读取时会自动迁移为档案列表，且该任务的模型下拉此后只显示你登记的模型。想恢复默认名单，删除该文件后重开创作台即可。

## 0.1.0
### Added
- 电影解说生产线端到端工具链：片源体检 → 分镜/OCR → 剧本生成 → 解说稿 → 视频合成。
- 两个本地 Web 服务：创作台(:8800)、剪辑工作台(:8765)。
- `src/film_narrator` 入口包与 `film-narrator` 命令行。
- 工程化：pyproject、pytest、ruff、mypy、GitHub Actions CI、CodeQL、pre-commit、Docker、docs。
- MIT License；NOTICE 第三方归属声明（OpenCC/Apache-2.0、Lucide/ISC）。
