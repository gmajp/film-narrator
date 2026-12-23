"""导入项目端点回归：从外部 projects/<pid> 目录克隆进本库、重新编号、改写内部绝对路径。"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def test_project_import(tmp_path):
    # 隔离的服务根
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=shutil.ignore_patterns(
        "node_modules", "__pycache__", "state", "*.egg-info"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=str(tmp_path / "src"), VZB_PROJECT="",
               FILM_NARRATOR_ROOT=str(tmp_path))
    cmd = [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)]
    proc = subprocess.Popen(cmd, cwd=tmp_path, env=env)

    def post(path, body):
        return json.loads(urlopen(f"http://127.0.0.1:{port}{path}",
                                  json.dumps(body).encode(), timeout=15).read().decode())

    def wait_import(cid, timeout=30):
        """轮询 /api/projects 直到该导入结束(不再 importing)，返回该项目条目。"""
        import time as _t
        end = _t.time() + timeout
        while _t.time() < end:
            d = json.loads(urlopen(f"http://127.0.0.1:{port}/api/projects",
                               timeout=15).read().decode())
            pr = next((x for x in d["projects"] if x["id"] == cid), None)
            if pr and not pr.get("importing"):
                return pr
            _t.sleep(0.2)
        raise AssertionError(f"导入 {cid} 超时未完成")

    try:
        for _ in range(200):
            assert proc.poll() is None
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.1)

        # 造一个"旧部署"项目目录（在服务根之外），含 profile.json + 一个素材文件
        src = tmp_path / "olddeploy" / "projects" / "p001"
        (src / "素材" / "视频").mkdir(parents=True)
        media = src / "素材" / "视频" / "old.mp4"
        media.write_bytes(b"fake-video-bytes")
        prof = {"name": "旧片", "film": "旧片", "year": "2001",
                "src_video": str(media), "out_dir": ""}
        (src / "profile.json").write_text(json.dumps(prof, ensure_ascii=False), encoding="utf-8")

        # 1) 首次导入：分配 p001、改写绝对路径、克隆素材、登记 index
        r = post("/api/project_import", {"path": str(src)})
        assert r.get("ok"), f"导入失败：{r}"
        assert r.get("importing"), f"应立即返回 importing 态(卡片先出现)：{r}"
        cid = r["id"]
        assert cid == "旧片", f"应分配项目名作为编号，实际 {cid}"
        wait_import(cid)                       # 等后台克隆+改写完成
        dst = tmp_path / "projects" / cid
        assert (dst / "profile.json").is_file(), "目标 profile.json 未生成"
        new_prof = json.loads((dst / "profile.json").read_text(encoding="utf-8"))
        assert str(tmp_path / "olddeploy") not in json.dumps(new_prof, ensure_ascii=False), \
            f"profile 仍残留旧库路径：{new_prof}"
        want = str(dst / "素材" / "视频" / "old.mp4")
        assert new_prof["src_video"] == want, f"src_video 未改写：{new_prof['src_video']}"
        assert (dst / "素材" / "视频" / "old.mp4").read_bytes() == b"fake-video-bytes", "素材未克隆"
        idx = json.loads((tmp_path / "projects" / "index.json").read_text(encoding="utf-8"))
        hit = any(x.get("id") == cid and x.get("name") == "旧片" for x in idx)
        assert hit, f"index 未登记：{idx}"

        # 2) 再次导入同一目录：递增编号 p002，不覆盖
        r2 = post("/api/project_import", {"path": str(src)})
        assert r2.get("ok") and r2["id"] == "旧片_2", f"二次导入编号错误：{r2}"
        wait_import("旧片_2")

        # 3) 跨平台改写：复现 Windows resolve() 规范化导致的前缀分歧。
        #    建一个指向真实部署目录的软链接，profile 里存的是"软链接形态"的绝对路径
        #    （= 用户导入时传入的形态），而 resolve() 会把它展开成真实路径。后端若只用
        #    解析后的前缀替换就漏掉软链接形态，必须"原样+解析后"两种都替换才改写成功。
        real = tmp_path / "realdeploy"
        linkroot = tmp_path / "linkdeploy"
        (real / "projects" / "p001").mkdir(parents=True)
        os.symlink(str(real), str(linkroot))   # linkroot -> real；经软链接读写落到真实目录
        lsrc = linkroot / "projects" / "p001"
        (lsrc / "素材" / "视频").mkdir(parents=True)
        (lsrc / "素材" / "视频" / "old2.mp4").write_bytes(b"link-bytes")
        (lsrc / "profile.json").write_text(json.dumps(
            {"name": "链接片", "film": "链接片",
             "src_video": str(lsrc / "素材" / "视频" / "old2.mp4")},
            ensure_ascii=False), encoding="utf-8")
        r3 = post("/api/project_import", {"path": str(lsrc)})
        assert r3.get("ok"), f"软链接导入失败：{r3}"
        wait_import(r3["id"])
        d3 = tmp_path / "projects" / r3["id"]
        p3 = json.loads((d3 / "profile.json").read_text(encoding="utf-8"))
        assert "linkdeploy" not in json.dumps(p3, ensure_ascii=False), \
            f"软链接形态路径未被改写：{p3['src_video']}"

        # 4) 无效路径：缺 profile.json → ok:false
        bad = tmp_path / "notproj"
        bad.mkdir()
        r4 = post("/api/project_import", {"path": str(bad)})
        assert not r4.get("ok"), f"无效目录应被拒：{r4}"

    finally:
        proc.kill()

def test_rewrite_imported_json_windows_paths(tmp_path):
    """直接测改写函数：Windows 反斜杠路径经 JSON 转义后仍能改写。

    这是 CI windows-latest 首红的根因——文本级 replace 匹配不到 JSON 里的双反斜杠。
    该用例用字面反斜杠路径，在任意平台都能守住，不依赖真实 Windows。
    """
    sys.path.insert(0, str(ROOT / "src"))
    from film_narrator.studio.proj_import import rewrite_imported_json

    proj = tmp_path / "proj"
    proj.mkdir()
    old = r"Z:\synthetic\olddeploy\projects\p001"
    file_val = old + r"\素材\视频\a.mp4"
    (proj / "profile.json").write_text(
        json.dumps({"src_video": file_val, "name": "x"}, ensure_ascii=False),
        encoding="utf-8")

    newroot = r"Z:\synthetic\new\projects\p007"
    n = rewrite_imported_json(proj, [old], newroot)
    assert n == 1, f"应改写 1 个文件，实际 {n}"
    got = json.loads((proj / "profile.json").read_text(encoding="utf-8"))["src_video"]
    assert got == newroot + r"\素材\视频\a.mp4", f"改写结果错误：{got}"
    assert "olddeploy" not in got


def test_rewrite_imported_json_posix_and_nested(tmp_path):
    """POSIX 路径 + 嵌套结构(dict/list)也要改写，非前缀不动。"""
    sys.path.insert(0, str(ROOT / "src"))
    from film_narrator.studio.proj_import import rewrite_imported_json
    proj = tmp_path / "p2"
    proj.mkdir()
    old = "/srv/old/projects/p001"
    (proj / "state.json").write_text(json.dumps(
        {"a": old + "/素材/x", "b": [{"p": old + "/y"}, "/else"]}), encoding="utf-8")
    rewrite_imported_json(proj, [old], "/srv/new/projects/p009")
    d = json.loads((proj / "state.json").read_text(encoding="utf-8"))
    assert d["a"] == "/srv/new/projects/p009/素材/x"
    assert d["b"][0]["p"] == "/srv/new/projects/p009/y"
    assert d["b"][1] == "/else"


def _start_server(tmp_path):
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(ROOT / "src", tmp_path / "src", ignore=shutil.ignore_patterns(
        "node_modules", "__pycache__", "state", "*.egg-info"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=str(tmp_path / "src"), VZB_PROJECT="",
               FILM_NARRATOR_ROOT=str(tmp_path))
    cmd = [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)]
    proc = subprocess.Popen(cmd, cwd=tmp_path, env=env)
    for _ in range(200):
        assert proc.poll() is None
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                break
        except OSError:
            time.sleep(0.1)
    return proc, port, tmp_path


def _raw_get(port, path):
    """返回 (status, location)，不跟随重定向。"""
    from http.client import HTTPConnection
    c = HTTPConnection("127.0.0.1", port, timeout=8)
    c.request("GET", path)
    r = c.getresponse()
    loc = r.getheader("Location") or ""
    r.read()
    c.close()
    return r.status, loc


def test_root_lands_on_projects(tmp_path):
    """裸开 / 一律先落项目库；即使已有当前项目也不例外。带 ?project= 才进工作台。"""
    proc, port, _ = _start_server(tmp_path)
    try:
        # 建一个项目 → projects/current 有值
        pid = json.loads(urlopen(f"http://127.0.0.1:{port}/api/project_create",
                                 json.dumps({"name": "在库片", "film": "在库片"}).encode(),
                                 timeout=15).read().decode())["id"]
        # 裸 / （无 ?project=）→ 302 到 /projects
        st, loc = _raw_get(port, "/")
        assert st == 302 and loc == "/projects", f"裸 / 应跳项目库：{st} {loc}"
        # 带 ?project=（外壳 iframe 形态）→ 200，正常进工作台
        st2, _ = _raw_get(port, f"/?project={quote(pid)}&embed=1")
        assert st2 == 200, f"带 project 参数应进工作台：{st2}"
    finally:
        proc.kill()


def test_browse_endpoint(tmp_path):
    """/api/browse 列目录并标出含 profile.json 的项目目录。"""
    proc, port, root = _start_server(tmp_path)
    try:
        # 造一个含 profile.json 的子目录
        (root / "seedproj").mkdir()
        (root / "seedproj" / "profile.json").write_text('{"name":"x"}', encoding="utf-8")
        (root / "plaindir").mkdir()
        d = json.loads(urlopen(f"http://127.0.0.1:{port}/api/browse?path="
                               + quote(str(root)), timeout=15).read().decode())
        assert d["path"] == str(root)
        by = {x["name"]: x for x in d["dirs"]}
        assert by.get("seedproj", {}).get("has_profile") is True
        assert by.get("plaindir", {}).get("has_profile") is False
        assert not any(x["name"].startswith(".") for x in d["dirs"])  # 隐藏目录过滤
    finally:
        proc.kill()
