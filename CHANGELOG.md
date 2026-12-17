# 更新日志

本项目遵循[保持标准版本 (Keep a Changelog)](https://keepachangelog.com/zh-CN/1.1.0/)
与[语义化版本 (SemVer)](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## 0.1.0
### Added
- 电影解说生产线端到端工具链：片源体检 → 分镜/OCR → 剧本生成 → 解说稿 → 视频合成。
- 两个本地 Web 服务：创作台(:8800)、剪辑工作台(:8765)。
- `src/film_narrator` 入口包与 `film-narrator` 命令行。
- 工程化：pyproject、pytest、ruff、mypy、GitHub Actions CI、CodeQL、pre-commit、Docker、docs。
- MIT License；NOTICE 第三方归属声明（OpenCC/Apache-2.0、Lucide/ISC）。
