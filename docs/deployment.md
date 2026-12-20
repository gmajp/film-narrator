# 部署与访问安全

创作台是一个会花你 API 额度、并且能读写你项目文件的本地服务。本机自用不需要任何额外配置；一旦放进容器或放到别人能访问到的机器上，就要先想清楚谁能连它。

## 本机运行（默认）

```bash
film-narrator studio
```

服务绑定 `127.0.0.1:8800`，只有本机能连，不启用鉴权。多项目隔离模式下的网关（`gateway.py`）同样只绑 `127.0.0.1`。以下内容只针对容器或远程部署。

## 流水线解释器

创作台本身只用标准库，但分镜抽帧、多模态剧本、合成这些环节要 numpy、opencv、av、
scenedetect。子进程用哪个 Python 跑，按下面的优先级解析：

1. 任务专用环境变量（如 `_EXTRACT_PY`）；
2. `FILM_NARRATOR_PYTHON`；
3. 仓库内的 `.venv/bin/python`；
4. 运行创作台的当前解释器。

推荐只维护一个环境：按[快速开始](getting-started.md)建 `.venv` 并装上 `.[pipeline]`，
上面第 3 级会自动命中，无需再设任何环境变量。若你习惯用现成的 conda 环境跑流水线，
就把 `FILM_NARRATOR_PYTHON` 指过去——这是给偏离 README 的部署留的逃生通道，不是默认
要求。

启动时创作台会探测最终解析出的解释器是否真的具备这些依赖，缺了会当场打印告警并给出
修复命令；`film-narrator doctor` 报告同一结果并标明来源。以前解析落空会让子进程在
import 阶段静默崩溃、界面上只剩"点了没反应"，现在这条故障链在启动日志和 doctor 里
都能直接看到。

## 容器运行

```bash
docker compose up --build
```

镜像内置 `FILM_NARRATOR_CONTAINER=1`，服务改绑 `0.0.0.0`（否则宿主机的端口映射进不来），同时**自动启用访问鉴权**。仓库里的 `docker-compose.yml` 把端口发布成 `127.0.0.1:8800:8800`：容器内服务监听所有网卡，宿主机却只把端口开在本机回环上，外部机器连不进来。这是推荐的默认。

挂载两项：`./projects` 是项目数据，`~/.film-narrator` 是密钥与模型配置。项目里记录的素材路径是宿主机绝对路径，换环境后可能需要重新选择素材。

> 已知限制：容器内改用网关模式（`python3 src/film_narrator/studio/gateway.py`）时，网关仍绑定 `127.0.0.1`，外部端口映射无法访问。容器场景请用 `film-narrator studio` 单进程模式。

## 访问鉴权

启用后每个请求都要过一道门，放行方式三选一：

| 方式 | 用法 | 适用 |
|---|---|---|
| 一次性地址 | 打开启动日志里的 `http://<host>:8800/?token=<口令>` | 浏览器首次访问 |
| Cookie | 首次访问后自动种下 `studio_auth`，此后浏览器自动携带 | 浏览器日常使用 |
| 请求头 | `Authorization: Bearer <口令>` | 脚本与 API 调用 |

几个实现细节：

- **口令来源**：设置了 `FILM_NARRATOR_TOKEN` 就用它；否则容器模式下用 `secrets.token_urlsafe(18)` 随机生成并打印到启动日志。未显式设置 `FILM_NARRATOR_TOKEN` 时，每次重启都会换一个新口令，旧链接随之失效。
- **不会裸奔**：`0.0.0.0` 与鉴权启用由同一个条件决定，代码里只有一处判断，不存在"绑了公开地址却忘了开鉴权"的配置组合。
- **口令不留在地址栏**：带 `token` 的 GET 验证通过后返回 302，跳转到不带参数的地址，同时种 Cookie，避免口令进入浏览器历史与访问日志。
- **Cookie 属性**：`HttpOnly; SameSite=Lax; Path=/`。SameSite=Lax 使跨站 POST 不携带该 Cookie，顺带挡住 CSRF 写操作。
- **口令比对**用 `secrets.compare_digest`，不做提前返回的逐字符比较，避免通过响应时延猜测口令。
- **`/healthz` 豁免**：Docker 健康检查与 CI 探针不会带口令，该接口只返回 `{"ok": true}`，不含项目数据。
- 未通过鉴权返回 401，并给出如何携带口令的说明页。

## 从别的机器访问

优先用 SSH 隧道，不改变任何绑定：

```bash
ssh -L 8800:localhost:8800 user@server
# 然后本地浏览器打开 http://localhost:8800
```

需要长期对外提供服务时，在前面放一层反向代理（Nginx / Caddy）并启用 HTTPS，鉴权照常保留——反代只解决传输加密，不等于访问控制。

**不要**把端口直接发布成 `8800:8800` 挂在公网 IP 上。那样同网段任何人都能打开创作台，触发计费任务、读取你上传的片源与剧本、改动项目文件。

## 上传体积上限

上传接口按 `FILM_NARRATOR_MAX_UPLOAD_MB` 限制请求体大小，默认 `8192`（8 GB）。超限会读完请求体再返回 413 与说明，不会静默断连。

```bash
FILM_NARRATOR_MAX_UPLOAD_MB=20480 film-narrator studio
```

网关（`gateway.py`）对请求体和响应都按 1 MB 分块搬运，不整块缓冲。这一点是硬性要求：macOS/BSD 的 `send()`/`write()` 拒绝超过 `INT32_MAX`（2 GiB）的单次请求，早先网关把整个请求体读进内存再一次性发出，2 GB 以上的视频会直接 `EINVAL` 失败，浏览器侧只显示"上传失败"。

## 健康检查

镜像的 `HEALTHCHECK` 与 compose 配置都探测 `http://127.0.0.1:8800/healthz`，该路径不需要口令，因此容器编排平台能正常判断存活，即使鉴权已启用。

## 凭据存放

密钥只放在 `~/.film-narrator/config.toml`（权限 `0600`）或进程环境变量里，仓库只提交不含真实值的模板 `config.example.toml`。文本任务的模型档案（`narration.json` 等）同样落在该目录，密钥不回传浏览器、也不经网页写入。详见[模型与密钥](providers.md)。
