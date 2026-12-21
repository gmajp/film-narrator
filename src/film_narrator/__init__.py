"""film-narrator 本地创作台。"""
from film_narrator.paths import find_repo_root

__all__ = ["find_repo_root", "main"]
__version__ = "0.1.0"


def main() -> int:  # 便于 python -m film_narrator 与 [project.scripts] 共用
    from film_narrator.cli import main as _cli_main
    return _cli_main()
