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

# 单次搬运上限。macOS/BSD 的 send()/write() 拒绝超过 INT32_MAX(2GB) 的整块请求，
# 早先把整个请求体读进内存再一次性发出，>2GB 的文件会直接 EINVAL 失败。
CHUNK = 1 << 20
SOCK_TIMEOUT = 120            # 单次 socket 操作超时，不是整请求超时


def stream_copy(read, write, limit=None, chunk=CHUNK):
    """把 read(n) 的字节流分块交给 write(b)，内存占用与总量无关。

    limit 为 None 表示读到 EOF；返回实际搬动的字节数。
    """
    moved = 0
    while limit is None or moved < limit:
        want = chunk if limit is None else min(chunk, limit - moved)
        blk = read(want)
        if not blk:
            break
        write(blk)
        moved += len(blk)
    return moved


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
            pid = "_library"
        w = ensure(pid)
        if not w:
            self.send_response(503); self.send_header("Content-Length", "0"); self.end_headers(); return
        port = w[self.target_key]
        raw = (self.headers.get("Content-Length") or "").strip()
        got = int(raw) if raw.isdigit() else 0
        hdrs = {k: v for k, v in self.headers.items()
                if k.lower() not in ("host", "content-length", "connection", "transfer-encoding")}
        sent_head = False
        c = None
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=SOCK_TIMEOUT)
            c.putrequest(self.command, self.path, skip_accept_encoding=True)
            for k, v in hdrs.items():
                c.putheader(k, v)
            if got:
                c.putheader("Content-Length", str(got))
            c.endheaders()
            if got:
                stream_copy(self.rfile.read, c.send, got)      # 请求方向：边收边转
            r = c.getresponse()
            self.send_response(r.status, r.reason)
            for k, v in r.getheaders():
                if k.lower() in ("connection", "content-length", "transfer-encoding"):
                    continue
                self.send_header(k, v)
            body = (r.headers.get("Content-Length") or "").strip()
            if body.isdigit():
                self.send_header("Content-Length", body)       # 原样透传，播放器依赖它
                self.end_headers(); sent_head = True
                stream_copy(r.read, self.wfile.write, int(body))
            else:
                data = r.read()                                # 无长度（HEAD/空体）：量都很小
                self.send_header("Content-Length", str(len(data)))
                self.end_headers(); sent_head = True
                self.wfile.write(data)
            self.wfile.flush()
        except Exception as e:
            if not sent_head:                                  # 已经开始回吐就只能断连，不能再改状态码
                try:
                    msg = ("proxy error: %s" % e).encode()
                    self.send_response(502); self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(msg))); self.end_headers(); self.wfile.write(msg)
                except Exception:
                    pass
        finally:
            if c is not None:
                try: c.close()
                except Exception: pass


    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = _proxy

def main():
    port = int(sys.argv[1]) if len(sys.argv)>1 else 8800
    if os.environ.get("FILM_NARRATOR_SKIP_CHECK")!="1":
        sys.path.insert(0,str(ROOT)); sys.path.insert(0,str(ROOT/"src"))
        from film_narrator.environment import preflight
        _blocking,_warn=preflight()
        for _w in _warn: print("⚠ "+_w)
        if _blocking:
            print("启动前检查未通过，以下必需项缺失：")
            for _m in _blocking: print("  ✗ "+_m)
            print("\n请补齐后重试；确认要在不完整环境下启动可设 FILM_NARRATOR_SKIP_CHECK=1。")
            raise SystemExit(1)
        os.environ["FILM_NARRATOR_SKIP_CHECK"]="1"   # 已检查，worker 不再重复
    server=ThreadingHTTPServer(("127.0.0.1",port),Proxy)
    threading.Thread(target=_reaper,daemon=True).start()
    server.serve_forever()

if __name__=="__main__":
    main()
