# 快速开始

安装和启动见 [README](../README.md#快速开始)。模型、密钥、字幕和 Windows 部署见[配置指南](providers.md)。

## 多项目隔离（进阶）

需要每个项目独立进程时改用网关：

```bash
python3 src/film_narrator/studio/gateway.py 8800
```

网关按 `?project=pid` 路由到该项目的 创作台进程，按需拉起、闲置 20 分钟回收。

## Docker

先配置 `~/.film-narrator/secrets.env`，在项目根目录运行 `docker compose up --build`，浏览器访问 [项目库](http://localhost:8800/projects)。默认镜像使用外部字幕，不包含本地 OCR。绑定地址、鉴权与远程访问方式见[部署与访问安全](deployment.md)。
