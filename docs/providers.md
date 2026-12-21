# 模型与服务配置

## 首次部署

默认流程需要两把 API Key。创作台在本机运行，调用在线服务时会发送相应的关键帧、原声片段、字幕或文稿。请确认你有权处理这些素材。

1. 在[阿里云百炼](https://bailian.console.aliyun.com/)创建与默认接口地域匹配的密钥，确认账号可调用下表中的四个模型。模型调用可能产生费用。
2. 在 [Tavily 控制台](https://app.tavily.com/)获取密钥。Tavily 提供免费额度，额度和超额费用以[官方定价](https://www.tavily.com/pricing)为准。
3. 按 [README](../README.md) 复制 `config.example.toml` 为 `~/.film-narrator/config.toml`，填下面两处即可（保留已有的其他配置）。

```toml
[providers.dashscope]
api_key = ""          # 百炼密钥，各能力块共用

[tavily]
api_key = ""          # 联网搜索
```

也可用进程环境变量临时覆盖密钥。运行 `film-narrator doctor` 离线检查基础依赖与凭据是否存在，不验证账号权限。修改配置后请重启创作台。请勿把真实密钥写入仓库里的模板 [config.example.toml](../config.example.toml)。

## 配置优先级与校验

同一项的取值优先级：**进程环境变量 > `config.toml` > 内置默认**。所以临时改一次可用环境变量覆盖，长期配置写 `config.toml`。

`config.toml` 只认已知的段与键（`[providers.*]`、`[plot]`/`[cast]`/`[narration]`/`[match]` 四个能力块、`[tavily]`/`[tts]`/`[advanced]`）。写错名字不会静默失效——`film-narrator doctor` 会列出未知段/键提示，改文件后重跑即可核对。密钥集中在 `[providers.*]` 注册、能力块按名字引用，同一把百炼密钥不需要在每个任务里重复填。

## 按任务配置

| 任务 | 默认模型 | 接口要求 |
|---|---|---|
| 角色表 | `qwen-plus` | 非流式文本生成，按指定格式输出表格 |
| 剧情理解 | `qwen3.8-omni-flash` | 需同时接收多图、原声和文本 |
| 解说稿 | `kimi-k3.1-pro` | 流式文本生成，能容纳完整剧本和长篇输出 |
| 画面匹配 | `deepseek-v4-pro` | 流式文本生成，按要求返回镜头编号和匹配表 |

生成角色表前会检查 `TAVILY_API_KEY` 是否已填写。资料收集优先复用缓存或直接抓取网页，维基百科直连失败时可通过 Tavily Extract 提取正文。已有缓存时可能不会产生 Tavily 调用。

**模型的唯一来源是本机配置文件，代码里不保留可选模型列表。** 创作台第一次读取某个任务时，会按上表生成对应的配置文件，只写入密钥可用的服务商；此后界面与管线都只读这个文件。改模型就改文件，改完重开创作台生效。

② 解说稿的模型下拉列出 `narration.json` 里的全部档案，可以来回切换对比稿子效果。角色表与画面匹配没有下拉，直接采用各自文件里的生效档案。剧情理解受全模态能力限制，只支持 `qwen3.8-omni-flash`，在 **① 内容理解 → 模型设置** 里调整生成参数。

`cast.json`、`narration.json`、`match.json` 共用同一格式：

```json
{
  "v": 1,
  "active": "1a2b3c4d",
  "profiles": [
    {
      "id": "1a2b3c4d",
      "model": "deepseek-v4-pro",
      "base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
      "key": ""
    },
    {
      "id": "5e6f7a8b",
      "model": "glm-4-plus",
      "base": "https://open.bigmodel.cn/api/paas/v4",
      "key": "你的智谱密钥",
      "label": "智谱"
    }
  ]
}
```

- `key` 留空表示复用该服务商在 `config.toml` 的 `[providers.*]` 里注册的密钥（百炼、方舟内置识别）；第三方端点的密钥推荐在 `config.toml` 的 `[providers]` 注册（见下），也可直接写在该档案的 `key` 里。密钥只留在本机，权限 `0600`，不回传页面、不写入仓库。
- `active` 填档案 `id`；留空或指向不存在的 id 时使用第一个档案。`id` 是模型名与地址拼接后的 8 位散列，自动生成的文件里已经写好。
- `label` 可省略，默认与 `model` 相同，用于在下拉里区分同名模型。
- 档案全部删掉后下拉不再回落到任何默认值，界面会提示未配置。

## 接入第三方厂商

除内置的百炼、火山方舟外，任意 OpenAI 兼容端点都可在 `config.toml` 里注册后直接选用，无需再改 JSON：

```toml
[providers.zhipu]
base_url = "https://open.bigmodel.cn/api/paas/v4"
api_key  = "你的智谱key"

[narration]
provider = "zhipu"      # 让解说稿走智谱
model    = "glm-4.7"
```

能力块里写 `provider = "名字"` 即走对应端点与密钥；不写则默认百炼，模型名 `doubao*` 自动走方舟。也可以不注册 provider，直接在块里写行内 `base_url` + `api_key`。程序按 `base_url` 实时命中密钥，改完重开创作台生效。`provider` 指向未注册的名字、或 `providers` 填了 `api_key` 却缺 `base_url`（非内置商），`film-narrator doctor` 会提示。

配置完成后校验：

```bash
film-narrator doctor --models
```

每个档案会发一条单 token 请求，确认端点、密钥与模型 ID 三项都对，避免跑完长任务才发现配置错误。

## 语音合成

| 服务 | 所需凭据 |
|---|---|
| Edge TTS（默认） | 需要联网，无需 API Key |
| 百度语音 | `BAIDU_API_KEY` 和 `BAIDU_SECRET_KEY` |
| MOSS | `MOSS_API_KEY` 及可用的克隆音色 ID |

默认 Edge TTS 免密钥。要**克隆音色**：在 `config.toml` 的 `[tts]` 块填 `api_key`（MOSS）或 `baidu_api_key` + `baidu_secret_key`（百度），并把 `engine` 设为 `moss` 或 `baidu` 作为默认引擎；具体克隆音色 ID 在**剪辑台**里为每个角色挑选。`[tts] engine` 只是默认值，剪辑台可随时切换覆盖。其他语音服务需要对应接口适配，文本模型的 Base URL 设置不适用于配音。

## 字幕与 OCR

已有 SRT 时直接上传，无需安装 OCR。无字幕时可用原声听写。字幕和片尾名单均可框选识别区域、设置起止时间。

运行 `film-narrator setup ocr` 安装当前平台的可选依赖。

- macOS / Linux 需要 Node.js 22 或更新版本和 npm。安装命令使用锁文件安装 LightOCR，默认按原片时间戳每 0.3 秒取一帧。已有本地 Video-Subtitle-OCR 适配目录的用户继续使用原流程。
- Windows 同样走内置的上游 [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR)（LightOCR sidecar），与 macOS 使用同一套识别与字幕合并逻辑，**不再需要 Tesseract 或 videocr**。长视频建议先选定起止时间。

### Windows PowerShell

请先完成 [Windows 安装与密钥配置](../README.md#快速开始)。OCR 依赖 [Node.js](https://nodejs.org/) 22 或更新版本（自带 npm）与 Python 3.10–3.12。安装上游 OCR 依赖：

```powershell
.\.venv\Scripts\film-narrator.exe setup ocr
```

它会调用上游自带的 `第三方\Video-Subtitle-OCR\scripts\install.ps1` 建好上游虚拟环境；LightOCR 引擎（`@arcships/light-ocr`）会在首次识别时由 node sidecar 自动安装。完成后运行 `.\.venv\Scripts\film-narrator.exe studio` 启动。
