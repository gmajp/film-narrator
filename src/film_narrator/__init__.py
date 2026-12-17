"""film_narrator — 电影解说生产线 的入口包。

本包只做两件事：定位仓库根目录、按子命令启动现有的 创作台(:8800) 与
剪辑工作台(:8765) 服务。业务逻辑仍在仓库原有目录中，本包不复制实现。
"""
from film_narrator.paths import find_repo_root

__all__ = ["find_repo_root", "main"]
__version__ = "0.1.0"


def main() -> int:  # 便于 python -m film_narrator 与 [project.scripts] 共用
    from film_narrator.cli import main as _cli_main
    return _cli_main()
