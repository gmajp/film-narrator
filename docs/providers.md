# 模型与服务配置

## 首次部署

默认流程需要两把 API Key。创作台在本机运行，调用在线服务时会发送相应的关键帧、原声片段、字幕或文稿。请确认你有权处理这些素材。

1. 在[阿里云百炼](https://bailian.console.aliyun.com/)创建与默认接口地域匹配的密钥，确认账号可调用下表中的四个模型。模型调用可能产生费用。
2. 在 [Tavily 控制台](https://app.tavily.com/)获取密钥。Tavily 提供免费额度，额度和超额费用以[官方定价](https://www.tavily.com/pricing)为准。
3. 按 [README](../README.md) 创建配置文件。在 `~/.film-narrator/secrets.env` 中填写以下两项，保留已有的其他配置。每行一个变量，值无需引号，行尾不要写注释。

```dotenv
DASHSCOPE_API_KEY=
TAVILY_API_KEY=
```

也可通过进程环境变量提供密钥。新文件缺少的项仍可从旧版 `~/.codex/secrets.env` 读取。运行 `film-narrator doctor` 离线检查基础依赖及默认凭据是否存在，不验证账号权限。修改文件后请重启创作台。请勿将密钥写入仓库中的 [配置模板](../.env.example)。

## 按任务配置

| 任务 | 默认模型 | 接口要求 |
|---|---|---|
| 角色表 | `qwen-plus` | 非流式文本生成，按指定格式输出表格 |
| 剧情理解 | `qwen3.8-omni-flash` / `mimo-v2.6-flash` | 二选一，需同时接收多图、原声和文本 |
| 解说稿 | `kimi-k3.1-pro` | 流式文本生成，能容纳完整剧本和长篇输出 |
| 画面匹配 | `deepseek-v4-pro` | 流式文本生成，按要求返回镜头编号和匹配表 |

生成角色表前会检查 `TAVILY_API_KEY` 是否已填写。资料收集优先复用缓存或直接抓取网页，维基百科直连失败时可通过 Tavily Extract 提取正文。已有缓存时可能不会产生 Tavily 调用。

**① 内容理解 → 模型设置** 只配置剧情理解。选择「自定义接口」，填写模型、API Key 和接口地址后保存。只填写可信的接口根地址，例如 `https://api.example.com/v1`。程序会自动追加 `/chat/completions`。仅本机地址允许 HTTP。

- 角色表、解说稿和画面匹配默认使用上表模型，解说稿可在 ② 页面的下拉中切换内置模型。如需为这三个任务配置兼容模型，手动编辑 `~/.film-narrator/` 下的 `cast.json`、`narration.json` 或 `match.json`（字段 `model`、`base`、`key`），保存后重启创作台。若使用内置的火山方舟解说稿模型，另填 `ARK_API_KEY`。
- 剧情理解在 `qwen3.8-omni-flash` 和 `mimo-v2.6-flash` 之间切换，填写对应服务的 API Key。`qwen3.8-omni-flash` 使用阿里云百炼密钥；`mimo-v2.6-flash` 在[小米 MiMo 开放平台](https://mimo.mi.com/platform/console/api-keys)获取密钥，接口地址为 `https://api.xiaomimimo.com/v1`（Token Plan 用 `https://token-plan-cn.xiaomimimo.com/v1`），思考模式仅支持开启或关闭。默认每窗最多 170 帧、100 个字幕单元，思考预算 8192，输出上限 32000，并发 6。更改分窗或生成参数可能导致整片重新生成。非默认服务的接口不执行删帧探测和关思考重试。
- 网页设置供本机所有项目共用，下次生成生效。配置及密钥以明文保存在 `~/.film-narrator/`，文件权限为 `0600`。更换地址需重新填写密钥。选择「默认」并保存会移除本机自定义配置。

## 语音合成

| 服务 | 所需凭据 |
|---|---|
| Edge TTS（默认） | 需要联网，无需 API Key |
| 百度语音 | `BAIDU_API_KEY` 和 `BAIDU_SECRET_KEY` |
| MOSS | `MOSS_API_KEY` 及可用的克隆音色 ID |

其他语音服务需要对应的接口适配。文本模型的 Base URL 设置不适用于配音。

## 字幕与 OCR

已有 SRT 时直接上传，无需安装 OCR。无字幕时可用原声听写。字幕和片尾名单均可框选识别区域、设置起止时间。

运行 `film-narrator setup ocr` 安装当前平台的可选依赖。

- macOS / Linux 需要 Node.js 22 或更新版本和 npm。安装命令使用锁文件安装 LightOCR，默认按原片时间戳每 0.3 秒取一帧。已有本地 Video-Subtitle-OCR 适配目录的用户继续使用原流程。
- Windows 使用 [videocr](https://github.com/apm1467/videocr) 的字幕过滤与合并逻辑，结合 PyAV 按原片时间戳逐帧解码、Tesseract 识别。长视频建议先选定起止时间。

### Windows PowerShell

请先完成 [Windows 安装与密钥配置](../README.md#快速开始)。仅需要 OCR 时安装 [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html)，加入 PATH 并安装简体中文和英文语言包，然后执行以下命令。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[ocr-windows]"
tesseract --list-langs
```

默认需要 `chi_sim` 和 `eng`。仅识别英文时可在启动前设置 `$env:VIDEOCR_LANG = "eng"`。最后运行 `.\.venv\Scripts\film-narrator.exe studio`。
