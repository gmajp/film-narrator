#!/usr/bin/env python3
# 双 fork 脱离会话，常驻启动 剪辑工作台 editor_server（8765）
import os, sys, subprocess
PY = sys.executable
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = "/tmp/editor_8765.log"
if os.fork() > 0: sys.exit(0)
os.setsid()
if os.fork() > 0: os._exit(0)
os.chdir(HERE)
f = open(LOG, "a")
subprocess.Popen([PY, "-u", "editor_server.py", "8765"], stdout=f, stderr=f,
                 stdin=subprocess.DEVNULL, env=os.environ, close_fds=True)
