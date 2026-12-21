#!/usr/bin/env python3
# 双 fork 脱离会话，常驻启动 node light-ocr sidecar（mac 无 setsid 的替代）。
# 缺依赖时先自动 npm install（走 npmmirror），用户全程无需手动操作。
import os, sys, subprocess
NODE = os.environ.get("NODE_BIN", "/Users/lesley/.nvm/versions/node/v24.21.0/bin/node")
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = "/tmp/lightocr_sidecar.log"

def _ensure_deps():
    if os.path.exists(os.path.join(HERE, "node_modules", "@arcships", "light-ocr")):
        return True
    npm = os.path.join(os.path.dirname(NODE), "npm")
    with open(LOG, "a") as f:
        f.write("\n[launcher] node_modules 缺失，自动安装 @arcships/light-ocr ...\n"); f.flush()
        r = subprocess.run([npm, "install", "--registry=https://registry.npmmirror.com"],
                           cwd=HERE, stdout=f, stderr=f, timeout=600)
    return r.returncode == 0

if os.fork() > 0:
    sys.exit(0)
os.setsid()
if os.fork() > 0:
    os._exit(0)
os.chdir(HERE)
_ensure_deps()
env = dict(os.environ); env["PATH"] = os.path.dirname(NODE) + ":" + env.get("PATH", "")
f = open(LOG, "a")
subprocess.Popen([NODE, "sidecar.mjs"], stdout=f, stderr=f, stdin=subprocess.DEVNULL, env=env, close_fds=True)
