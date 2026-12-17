"""向后兼容再导出：实现见 film_narrator.core.paths。"""
from film_narrator.core.paths import repo_root, synthesis_dir

# 旧名兼容（cli 等仍可用 find_repo_root）
find_repo_root = repo_root

__all__ = ["repo_root", "find_repo_root", "synthesis_dir"]
