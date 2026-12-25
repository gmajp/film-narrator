"""文本模型的配置边界：档案来自磁盘文件，网页只读与切换，密钥不出本机配置目录。

服务端在隔离 HOME 里跑真实进程，端点用本机 stub，不触网、不碰用户数据。
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
HDRS = {"Content-Type": "application/json", "X-Studio-Settings": "1",
        "Sec-Fetch-Site": "same-origin"}


class _Stub(BaseHTTPRequestHandler):
    """模型名以 no- 开头返回带服务商错误码的 404，其余 200。只验证分支，不产生真实调用。"""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if str(body.get("model", "")).startswith("no-"):
            code = 404
            payload = json.dumps({"error": {"code": "ModelNotOpen",
                                           "message": "not activated"}}).encode()
        else:
            code = 200
            payload = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _request(port, path, body=None, headers=None):
    req = Request(f"http://127.0.0.1:{port}{path}",
                  None if body is None else json.dumps(body).encode(), headers=headers or {})
    try:
        with urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"http": e.code}


def _cfg_text(rows, using=""):
    """config.toml 文本：[[models]] 清单 + 各环节的生效模型（新写法的唯一存储）。"""
    lines = []
    for row in rows:
        lines.append("[[models]]")
        if row.get("provider"):
            lines.append(f'provider = "{row["provider"]}"')
        lines.append(f'model = "{row["model"]}"')
        if row.get("base"):
            lines.append(f'base_url = "{row["base"]}"')
        if row.get("key"):
            lines.append(f'api_key = "{row["key"]}"')
        if row.get("label"):
            lines.append(f'label = "{row["label"]}"')
        lines.append("")
    for task in ("cast", "narration", "match"):
        lines.append(f"[{task}]")
        name = using.get(task, "") if isinstance(using, dict) else ""
        lines.append(f'model = "{name}"')
        lines.append("")
    return "\n".join(lines)


def _write_cfg(home: Path, text):
    folder = home / ".film-narrator"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(text, encoding="utf-8")


def test_dropdown_lists_local_profiles(tmp_path):
    for name in ("pyproject.toml", "keysrc.py"):
        shutil.copy(ROOT / name, tmp_path)
    shutil.copytree(ROOT / "src", tmp_path / "src",
                    ignore=shutil.ignore_patterns("node_modules", "__pycache__", "state"))
    stub = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    base = f"http://127.0.0.1:{stub.server_address[1]}/v1"
    threading.Thread(target=stub.serve_forever, daemon=True).start()

    port = _free_port()
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=str(tmp_path / "src"), VZB_PROJECT="", FILM_NARRATOR_ROOT=str(tmp_path))
    cmd = [sys.executable, "-m", "film_narrator.cli", "studio", "--port", str(port)]
    proc = subprocess.Popen(cmd, cwd=str(tmp_path), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(160):
            assert proc.poll() is None
            try:
                if _request(port, "/healthz").get("ok"):
                    break
            except (URLError, OSError):
                time.sleep(0.25)

        cfg = tmp_path / ".film-narrator"
        cfg.mkdir(parents=True, exist_ok=True)
        config_toml = cfg / "config.toml"
        config_toml.write_text('[providers.dashscope]\napi_key = "dummy"\n', encoding="utf-8")

        # 首次读取：按内置种子把清单写进 config.toml，只写拿得到密钥的厂商
        first = _request(port, "/api/gen_model")
        assert first["configured"] is True and first["thinking"] is True
        got = [o["model"] for o in first["options"]]
        assert got[:1] == ["qwen-plus"]                   # 生效项排在最前
        assert {"qwen3.7-flash", "kimi-k3.1-pro"} <= set(got[1:])
        assert not any(o["model"].startswith("doubao") for o in first["options"])
        assert "[[models]]" in config_toml.read_text(encoding="utf-8")
        assert not (cfg / "narration.json").exists()      # 不再另存档案文件

        # 配置是唯一来源：换成自己的清单后，内置那批不再出现
        rows = [{"model": "deepseek-v4-pro", "base": base, "key": "sk-keepme"},
                {"model": "glm-4-plus", "base": base, "key": "sk-other", "label": "智谱"}]
        config_toml.write_text(
            ('[providers.dashscope]\napi_key = "dummy"\n'
             + _cfg_text(rows, {"narration": "glm-4-plus"})),
            encoding="utf-8")
        listed = _request(port, "/api/gen_model")
        assert [o["label"] for o in listed["options"]] == ["deepseek-v4-pro", "智谱"]
        # 第三方端点不清楚思考字段语义，界面不再提供推理开关
        assert listed["thinking"] is False
        assert "sk-keepme" not in json.dumps(listed)
        assert listed["model"] == listed["options"][1]["id"]      # 界面显示的就是要调用的

        # 选择只改写生效项，不动密钥；未知 id 一律拒绝
        pid = listed["options"][0]["id"]
        assert _request(port, "/api/gen_model", {"model": pid}, HDRS)["ok"] is True
        assert 'model = "deepseek-v4-pro"' in config_toml.read_text(encoding="utf-8")
        assert _request(port, "/api/gen_model", {"model": "nope"}, HDRS)["ok"] is False

        # 清单清空 → 界面给出未配置提示，不偷偷回落到内置名单
        config_toml.write_text(
            '[providers.dashscope]\napi_key = "dummy"\n' + _cfg_text([], {"narration": ""}),
            encoding="utf-8")
        empty = _request(port, "/api/gen_model")
        assert empty["options"] == [] and empty["configured"] is False and empty["model"] == ""
        assert _request(port, "/api/gen", {})["err"].startswith("未配置可用的解说稿模型")
        if os.name != "nt":
            assert config_toml.stat().st_mode & 0o777 == 0o600

        # 网页不接受模型清单的增删改：只有设置页那条路能写
        rejected = _request(port, "/api/model_settings",
                            {"task": "narration", "action": "add", "model": "x",
                             "base": base, "key": "sk-injected"}, HDRS)
        assert "config.toml" in rejected["err"]
        assert "sk-injected" not in config_toml.read_text(encoding="utf-8")
        # 缺自定义头时连剧情理解也写不进去
        blocked = _request(port, "/api/model_settings",
                           {"task": "plot", "model": "qwen3.8-omni-flash"})
        assert blocked.get("err") == "仅允许本机创作台修改配置"
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        stub.shutdown()


def test_cli_probe_never_prints_keys(tmp_path, monkeypatch, capsys):
    """doctor --models 逐个探测清单里的模型，任何输出都不带密钥。"""
    from film_narrator.core import config as cfgmod

    monkeypatch.setattr(cfgmod, "CONFIG_PATH", tmp_path / "config.toml")
    stub = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    good = f"http://127.0.0.1:{stub.server_address[1]}/v1"
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    try:
        (tmp_path / "config.toml").write_text(
            _cfg_text([
                {"model": "ok-model", "base": good, "key": "sk-secret-1"},
                {"model": "no-model", "base": good, "key": "sk-secret-2"},
                {"model": "x", "base": "https://nope.invalid/v1", "key": "sk-secret-3"},
            ], {"cast": "ok-model", "narration": "no-model", "match": "x"}),
            encoding="utf-8")
        from film_narrator import environment

        assert environment.check_models() is False
        out = capsys.readouterr().out
        assert "sk-secret" not in out
        assert "可用" in out and "404" in out and "无法连接" in out
        # 状态码含义由服务端说了算：404 要透传 ModelNotOpen，不能瞎猜成"模型名写错"
        assert "ModelNotOpen" in out and "未开通" in out
    finally:
        stub.shutdown()
