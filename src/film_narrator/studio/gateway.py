"""Optional multi-project gateway with one isolated Studio worker per project."""
import os, sys, json, time, socket, threading, subprocess, pathlib, urllib.parse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
ROOT = next(_a for _a in [HERE, *HERE.parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())
PY = sys.executable
STUDIO_PY = HERE / "studio_server.py"
STUDIO_CWD = str(HERE)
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
    return w["sp"].poll() is None

def _kill(w):
    for p in (w.get("sp"),):
        if p and p.poll() is None:
            try: p.terminate()
            except Exception: pass

def _spawn(pid):
    sp = _free_port()
    env = dict(os.environ, VZB_PROJECT="" if pid=="_library" else pid)
    sp_proc = subprocess.Popen([PY, str(STUDIO_PY), str(sp)], env=env, cwd=STUDIO_CWD)
    ok = _up(sp)
    w = {"studio": sp, "sp": sp_proc, "last": time.time(), "ready": ok}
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
            pid="_library"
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

def main():
    port = int(sys.argv[1]) if len(sys.argv)>1 else 8800
    server=ThreadingHTTPServer(("127.0.0.1",port),Proxy)
    threading.Thread(target=_reaper,daemon=True).start()
    server.serve_forever()

if __name__=="__main__":
    main()
