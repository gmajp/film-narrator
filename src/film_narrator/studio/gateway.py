#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 pid 路由的多租户网关（process-per-tenant / actor 模型）。

- 占住对外端口（默认 studio 8800 / editor 8765）。
- 每个项目(pid)一对被 VZB_PROJECT 钉死的 worker：studio_worker + editor_worker，绑内部端口。
- 请求按 ?project=pid 路由到该项目的 worker；没有则按需拉起；闲置超时回收。
- 全局状态由构造隔离：一个 worker 进程终生只碰一个项目，永不切项目。

启动：python3 gateway.py 8800 8765
"""
import os, sys, json, time, socket, threading, subprocess, pathlib, urllib.parse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
ROOT = next(_a for _a in [HERE, *HERE.parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())
PY = sys.executable
STUDIO_PY = HERE / "studio_server.py"
EDITOR_PY = ROOT / "src/film_narrator/synthesis" / "剪辑工作台" / "editor_server.py"
STUDIO_CWD = str(HERE)
EDITOR_CWD = str(EDITOR_PY.parent)
IDLE_TTL = 20 * 60          # 闲置 20 分钟回收 worker
LOCK = threading.RLock()
POOL = {}                    # pid -> {"studio":int,"editor":int,"sp":Popen,"ep":Popen,"last":float}
_ext_lock = threading.Lock()

def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p

def _up(port, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=1); c.request("GET", "/"); r = c.getresponse(); r.read(); c.close(); return True
        except Exception:
            time.sleep(0.3)
    return False

def _alive(w):
    return w["sp"].poll() is None and w["ep"].poll() is None

def _kill(w):
    for p in (w.get("sp"), w.get("ep")):
        if p and p.poll() is None:
            try: p.terminate()
            except Exception: pass

def _spawn(pid):
    ep = _free_port(); sp = _free_port()
    env = dict(os.environ); env["VZB_PROJECT"] = pid
    ep_proc = subprocess.Popen([PY, str(EDITOR_PY), str(ep)], env=env, cwd=EDITOR_CWD)
    env2 = dict(os.environ); env2["VZB_PROJECT"] = pid; env2["EDITOR_PORT"] = str(ep)
    sp_proc = subprocess.Popen([PY, str(STUDIO_PY), str(sp)], env=env2, cwd=STUDIO_CWD)
    ok = _up(sp) and _up(ep)
    w = {"studio": sp, "editor": ep, "sp": sp_proc, "ep": ep_proc, "last": time.time(), "ready": ok}
    if not ok:
        _kill(w); return None
    return w

def ensure(pid):
    with LOCK:
        w = POOL.get(pid)
        if w and _alive(w):
            w["last"] = time.time(); return w
        if w: _kill(w)
        w = _spawn(pid)
        if w: POOL[pid] = w
        return w

def _reaper():
    while True:
        time.sleep(60)
        now = time.time()
        with LOCK:
            for pid in list(POOL):
                if now - POOL[pid]["last"] > IDLE_TTL:
                    _kill(POOL.pop(pid))

class Proxy(BaseHTTPRequestHandler):
    target_key = "studio"      # 子类/实例覆盖：路由到 worker 的 studio 还是 editor 端口
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass

    def _pid(self):
        q = urllib.parse.urlparse(self.path).query
        pid = (urllib.parse.parse_qs(q).get("project") or [""])[0]
        if not pid: pid = self.headers.get("X-VZB-Project", "")
        if not pid:
            try: pid = (ROOT / "projects" / "current").read_text(encoding="utf-8").strip()
            except Exception: pid = ""
        return pid

    def _proxy(self):
        pid = self._pid()
        if not pid:
            self.send_response(400); self.end_headers(); self.wfile.write(b"missing project"); return
        w = ensure(pid)
        if not w:
            self.send_response(503); self.end_headers(); self.wfile.write(b"worker start failed"); return
        port = w[self.target_key]
        length = self.headers.get("Content-Length")
        body = self.rfile.read(int(length)) if length else None
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "connection")}
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
            c.request(self.command, self.path, body=body, headers=hdrs)
            r = c.getresponse()
            self.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() in ("transfer-encoding", "connection", "content-length"): continue
                self.send_header(k, v)
            data = r.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            c.close()
        except Exception as e:
            try: self.send_response(502); self.end_headers(); self.wfile.write(("proxy error: %s" % e).encode())
            except Exception: pass

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _proxy

def _mk(target):
    return type("H_" + target, (Proxy,), {"target_key": target})

def main():
    sport = int(sys.argv[1]) if len(sys.argv) > 1 else 8800
    eport = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
    # 先同步绑两个端口：任一失败就整体退出（非零），交给 launchd KeepAlive 重试，避免"半死不活只起一个口"
    ThreadingHTTPServer.allow_reuse_address = True
    try:
        srv_studio = ThreadingHTTPServer(("127.0.0.1", sport), _mk("studio"))
        srv_editor = ThreadingHTTPServer(("127.0.0.1", eport), _mk("editor"))
    except OSError as e:
        print("gateway bind failed: %s" % e, file=sys.stderr, flush=True)
        sys.exit(1)
    threading.Thread(target=_reaper, daemon=True).start()
    t1 = threading.Thread(target=srv_studio.serve_forever, daemon=True)
    t2 = threading.Thread(target=srv_editor.serve_forever, daemon=True)
    t1.start(); t2.start()
    print("gateway: studio=%d editor=%d" % (sport, eport), flush=True)
    t1.join(); t2.join()

if __name__ == "__main__":
    main()
