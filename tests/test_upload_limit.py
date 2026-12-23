"""上传超限要回 413 和可读原因，而不是把连接掐断。

不读完请求体就关连接，浏览器只会报"上传失败"，用户和维护者都拿不到原因——
>2GB 那次排查正是卡在这里。
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_oversized_upload_returns_413_with_reason(tmp_path):
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(ROOT / "src", tmp_path / "src",
                    ignore=shutil.ignore_patterns("node_modules", "__pycache__", "state"))
    port = _free_port()
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=str(tmp_path / "src"), VZB_PROJECT="",
               FILM_NARRATOR_ROOT=str(tmp_path), FILM_NARRATOR_MAX_UPLOAD_MB="1")
    cmd = [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)]
    proc = subprocess.Popen(cmd, cwd=str(tmp_path), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(160):
            assert proc.poll() is None
            try:
                with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5):
                    break
            except Exception:
                time.sleep(0.25)

        body = json.dumps({"name": "大片", "film": "大片", "note": ""}).encode()
        pid = json.loads(urlopen(Request(f"http://127.0.0.1:{port}/api/project_create",
                                         data=body,
                                         headers={"Content-Type": "application/json"}),
                                 timeout=20).read().decode())["id"]
        req = Request(f"http://127.0.0.1:{port}/api/upload_video?project={quote(pid)}&name=big.mp4",
                      data=bytes(2 * 1024 * 1024), method="POST")
        try:
            urlopen(req, timeout=60)
            raise AssertionError("超限上传竟然成功了")
        except HTTPError as e:
            assert e.code == 413, e.code
            body = json.loads(e.read().decode("utf-8", "ignore"))
        assert "FILM_NARRATOR_MAX_UPLOAD_MB" in body["err"]
        assert not list((tmp_path / "projects" / pid).rglob(".upload_*"))
    finally:
        proc.terminate()
        proc.wait(timeout=10)
