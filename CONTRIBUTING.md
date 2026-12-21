# 贡献指南

感谢参与 **film-narrator**！

## 环境准备
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"          # 含 pytest / pytest-cov / ruff / mypy
```

## 开发流程
1. 从 `main` 切分支：`git checkout -b feat/<简述>`。
2. 改动后本地自检：
   ```bash
   ruff check src tests
   mypy src/film_narrator/core src/film_narrator/cli.py
   pytest --cov=film_narrator.core --cov=film_narrator.cli --cov-fail-under=50
   bash src/film_narrator/studio/自检/check_web.sh   # 改了 web 层时
   ```
3. 提交遵循 Conventional Commits（`feat:`/`fix:`/`docs:`/`chore:`…）。
4. 提 PR，CI 必须全绿（lint / type / test / coverage / security）。

## 约定
- 数据一律落在 `projects/<id>/`，**不要**把媒体/运行态提交进仓库（见 `.gitignore`）。
- 密钥只放仓库外 `~/.film-narrator/config.toml`，禁止写入代码或配置。
- 新逻辑请附最小测试；`src/film_narrator` 需通过 mypy。
