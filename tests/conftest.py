import os

# 集成测试在最小/临时环境里起创作台，故意不满足 ffmpeg/上游venv/密钥等，
# 故跳过"启动前环境检查"(preflight)——它测的是服务功能，不是环境体检。
os.environ.setdefault("FILM_NARRATOR_SKIP_CHECK", "1")
