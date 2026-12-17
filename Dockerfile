# 说明：本镜像提供创作台/剪辑工作台 Web 层与依赖。
# 流水线(分镜/角色表/剧本)需带 opencv/scenedetect 的独立环境，且运行需挂载 projects/ 数据与仓库外密钥。
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -e .
EXPOSE 8800 8765
CMD ["film-narrator", "studio"]
