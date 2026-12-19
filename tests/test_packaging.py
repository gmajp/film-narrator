"""打包完整性：创作台页面、提示词模板与抓取脚本必须进包。

这些资源散落在没有 __init__.py 的子目录里（PEP 420 命名空间导入可用，
但 setuptools 不会自动收），漏声明的后果是 `pip install film-narrator`
装出来的包没有页面和模板，而 `pip install -e .` 一切正常——本地根本发现不了。
"""

import fnmatch
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "film_narrator"
SKIP_DIRS = {"node_modules", "state", "__pycache__", ".git", "screenshots"}


def _declared():
    """从 pyproject 读出 package-data 声明，返回 {包名: [相对 glob]}。"""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"\[tool\.setuptools\.package-data\]\n(.*?)(\n\[|\Z)", text, re.S)
    assert block, "pyproject.toml 缺少 [tool.setuptools.package-data]"
    out = {}
    for pkg, body in re.findall(r'"([^"]+)"\s*=\s*\[([^\]]*)\]', block.group(1)):
        out[pkg] = re.findall(r'"([^"]+)"', body)
    return out


def _assets():
    for p in SRC.rglob("*"):
        if not p.is_file() or p.suffix == ".py" or p.name == "py.typed":
            continue
        if p.name.startswith(".") or p.suffix in {".Rhistory", ".DS_Store"}:
            continue
        if SKIP_DIRS & set(p.parts):
            continue
        yield p


def test_every_asset_is_declared():
    declared = _declared()
    missing = []
    for path in _assets():
        rel = path.relative_to(SRC.parent)                  # film_narrator/...
        for pkg, patterns in declared.items():
            base = pathlib.Path(*pkg.split("."))
            if not rel.parts[:len(base.parts)] == base.parts:
                continue
            sub = pathlib.PurePath(*rel.parts[len(base.parts):])
            if any(fnmatch.fnmatch(str(sub), pat) for pat in patterns):
                break
        else:
            missing.append(str(path.relative_to(ROOT)))
    assert not missing, "以下资源未声明，装出来的包会缺文件：" + ", ".join(sorted(missing))


def test_no_local_only_dirs_leak_into_package_data():
    for pkg, patterns in _declared().items():
        for pat in patterns:
            assert "node_modules" not in pat and "state/" not in pat, f"{pkg}: {pat}"
