# 更新日志

本项目遵循[保持标准版本 (Keep a Changelog)](https://keepachangelog.com/zh-CN/1.1.0/)
与[语义化版本 (SemVer)](https://semver.org/lang/zh-CN/)。

## [Unreleased]
### Added
- 容器/远程部署访问鉴权：`FILM_NARRATOR_CONTAINER=1` 或显式 `FILM_NARRATOR_TOKEN` 时启用访问口令（地址栏一次性地址种 Cookie / `Authorization` Bearer 头均可），`/healthz` 探针豁免（Docker 健康检查与 CI 经探针或 `Authorization` 头访问）；本地 127.0.0.1 模式行为不变；
- 修复容器模式在 macOS 上因监听地址反查缓慢导致的启动超时；鉴权集成测试改用空闲端口重试启动。
- 剧情理解新增小米 MiMo `mimo-v2.6-flash` 可选模型（在 `~/.film-narrator/secrets.env` 配置 `MIMO_API_KEY` 后即可在模型设置中选择，
  思考模式支持开启/关闭），默认仍为 `qwen3.8-omni-flash`；
- 项目页拖拽排序：默认「自定义顺序」档，像手机挪 app 图标一样拖动卡片，顺序持久化到 `projects/index.json`；
  支持键盘 `Alt+←/→` 调整，触屏长按 200ms 进入拖拽。

### Changed
- ① 内容理解「导出」下载的文件改为带时间标记的 marked 版，与「导入」要求的格式一致，可直接重新导入；

### Fixed
- MiMo 流式响应中文乱码：其 SSE 响应头不带 charset，requests 按 HTTP 规范回退 ISO-8859-1 解码，
  导致整段正文乱码、JSON 解析失败；现对无 charset 的流强制按 UTF-8 解码；
- ① 内容理解「导出」按钮无反应：`do_export()` 未把导出结果返回给接口，前端拿不到文件路径；

### Changed
- 模型设置弹窗只配置剧情理解：模型下拉仅列出密钥已配置的服务（`DASHSCOPE_API_KEY` → `qwen3.8-omni-flash`，`MIMO_API_KEY` → `mimo-v2.6-flash`），接口地址由程序固定；② 解说稿的模型下拉同样按密钥可用性过滤。角色表、画面匹配的兼容模型改为编辑 `~/.film-narrator/` 下对应的 json 文件；
- `film-narrator studio` 自动拉起剪辑台（原需两条命令，且单跑 studio 时 ③ 视频合成不可用）；移除 `editor` 子命令。
- 新建/复制项目弹窗的「备注」输入框高度减半（82px → 40px）。
- 移除「第一人称简易版」提示词档位；`gen_style()` 对已删档位自动回落，避免状态悬空。
- 剧本生成脚本更名：`scriptgen/管线/single_pass_plot.py` → `generate_plot.py`，与 `combine_plots.py` 构成 generate/combine 配对；所有调用点与文档同步。
- 代码中不再出现本机私有路径：流水线解释器与删除归档落点改由环境变量指定。

## 0.1.0
### Added
- 电影解说生产线端到端工具链：片源体检 → 分镜/OCR → 剧本生成 → 解说稿 → 视频合成。
- 两个本地 Web 服务：创作台(:8800)、剪辑工作台(:8765)。
- `src/film_narrator` 入口包与 `film-narrator` 命令行。
- 工程化：pyproject、pytest、ruff、mypy、GitHub Actions CI、CodeQL、pre-commit、Docker、docs。
- MIT License；NOTICE 第三方归属声明（OpenCC/Apache-2.0、Lucide/ISC）。
