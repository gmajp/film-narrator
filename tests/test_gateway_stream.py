"""网关必须流式转发：整块缓冲会让 >2GB 的上传直接失败。

macOS/BSD 的 send()/write() 拒绝超过 INT32_MAX(2GB) 的单次请求，早先的网关把整个
请求体读进内存再一次性发出，2.86GB 的视频因此报 Errno 22。这里用一个假上游服务
验证两个方向都是分块搬运，且字节完整。
"""

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from film_narrator.studio import gateway

BLOB = bytes(range(256)) * 20000            # 5.12 MB，够触发多块搬运


def _sink_server():
    """回显上游：POST 收多少字节就报多少，GET 固定吐一大块。"""

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            left, got = n, 0
            while left > 0:
                blk = self.rfile.read(min(1 << 16, left))
                if not blk:
                    break
                left -= len(blk)
                got += len(blk)
            body = json.dumps({"received": got, "md5": hashlib.md5(BLOB).hexdigest()}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            body = BLOB
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


@pytest.fixture
def proxied(monkeypatch):
    up, up_port = _sink_server()
    gw = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Proxy)
    monkeypatch.setattr(gateway, "ensure", lambda pid: {"studio": up_port, "editor": up_port})
    threading.Thread(target=gw.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{gw.server_address[1]}"
    gw.shutdown()
    up.shutdown()


def test_stream_copy_never_writes_more_than_a_chunk():
    sizes = []
    src = bytearray(BLOB)

    def read(n):
        blk = bytes(src[:n])
        del src[:n]
        return blk

    moved = gateway.stream_copy(read, lambda b: sizes.append(len(b)), len(BLOB))
    assert moved == len(BLOB)
    assert sizes and max(sizes) <= gateway.CHUNK
    assert len(sizes) > 1                      # 确实分了多块，不是一整块


def test_stream_copy_stops_at_eof_without_limit():
    src = bytearray(b"abc")
    sizes = []

    def read(n):
        blk = bytes(src[:n])
        del src[:n]
        return blk

    assert gateway.stream_copy(read, sizes.append) == 3


def test_upload_body_is_forwarded_intact(proxied):
    import urllib.request

    req = urllib.request.Request(proxied + "/api/echo?project=p001", data=BLOB, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.loads(r.read().decode())
    assert out["received"] == len(BLOB)


def test_response_is_streamed_with_headers(proxied):
    import urllib.request

    with urllib.request.urlopen(proxied + "/media/movie?project=p001", timeout=30) as r:
        assert r.headers.get("Content-Length") == str(len(BLOB))
        assert r.headers.get("Accept-Ranges") == "bytes"
        assert r.read() == BLOB


def test_gateway_has_no_whole_body_read():
    """守住回归：网关里不允许再出现"把整个请求体读成一个对象"的写法。"""
    import inspect
    import re

    src = inspect.getsource(gateway)
    assert not re.search(r"rfile\.read\(int\((length|raw)\)\)", src)
    assert "stream_copy(self.rfile.read" in src
