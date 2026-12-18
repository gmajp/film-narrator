# 更新日志

本项目遵循[保持标准版本 (Keep a Changelog)](https://keepachangelog.com/zh-CN/1.1.0/)
与[语义化版本 (SemVer)](https://semver.org/lang/zh-CN/)。

## [Unreleased]
### Added
- 项目页拖拽排序：默认「自定义顺序」档，像手机挪 app 图标一样拖动卡片，顺序持久化到 `projects/index.json`；
  支持键盘 `Alt+←/→` 调整，触屏长按 200ms 进入拖拽。

### Changed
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
