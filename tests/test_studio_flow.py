"""Run the actual CLI in an empty checkout, without user data or online services."""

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
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def test_single_port(tmp_path):
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(
        ROOT / "src",
        tmp_path / "src",
        ignore=shutil.ignore_patterns("node_modules", "__pycache__", "state", "*.egg-info"),
    )
    # Reject the synthetic upload before starting background analysis.
    check = tmp_path / "src/film_narrator/sourcecheck/scripts/check_source.py"
    check.write_text(
        "import json, sys, pathlib\n"
        "pathlib.Path(sys.argv[-1]).write_text(json.dumps("
        "{'ok': False, 'err': sys.executable}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        os.environ,
        HOME=str(tmp_path),
        USERPROFILE=str(tmp_path),
        PYTHONPATH=str(tmp_path / "src"),
        VZB_PROJECT="",
        FILM_NARRATOR_ROOT=str(tmp_path),
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)],
        cwd=tmp_path,
        env=env,
    )

    def request(path, body=None):
        url = f"http://127.0.0.1:{port}{path}"
        with urlopen(url, None if body is None else json.dumps(body).encode(), timeout=8) as r:
            return r.read().decode()

    try:
        for _ in range(120):
            assert proc.poll() is None
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        assert request("/projects")
        for i in (1, 2):
            result = json.loads(
                request("/api/project_create",
                        {"name": f"电影{i}", "film": f"电影{i}", "note": "备注"})
            )
            pid = result["id"]
            folder = tmp_path / "projects" / pid
            assert (
                json.loads((folder / "profile.json").read_text(encoding="utf-8"))["note"] == "备注"
            )
            rows = folder / "合成/工程/rows.tsv"
            rows.parent.mkdir(parents=True, exist_ok=True)
            rows.write_text(f"1\t解说词{i}\t1.000\t2.000\t\t\n", encoding="utf-8")
            assert json.loads(request("/editor/api/reload", {}))["rows"] == 1
            assert json.loads(request("/editor/api/rows"))[0]["text"] == f"解说词{i}"
        try:
            request("/api/upload_video?name=sample.mp4", {})
        except HTTPError as exc:
            assert exc.code == 400
            assert sys.executable in json.load(exc)["err"]
        else:
            raise AssertionError("Invalid upload accepted")
        assert "/editor/" in request("/step3?embed=1")
        assert "/editor/api/rows" in request("/editor/")
        assert "busy" in json.loads(request("/editor/api/status"))
        r1 = json.loads(request(f"/editor/api/rows?project={quote('电影1')}"))
        assert r1[0]["text"] == "解说词1"
        r2 = json.loads(request(f"/editor/api/rows?project={quote('电影2')}"))
        assert r2[0]["text"] == "解说词2"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
