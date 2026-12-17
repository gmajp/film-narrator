# 模型与密钥

密钥只放在**仓库外**的 `~/.codex/secrets.env`（0600）。代码统一按「环境变量 → secrets.env」
顺序查找，取不到返回空串，由调用方明确报错——仓库内不存在任何第二份副本。
完整变量名清单见根目录 [.env.example](../.env.example)。

## 按能力准备

| 能力 | 用在哪一步 | 必需 | 需要的变量（按优先级） | 缺失时的实际行为 |
|---|---|---|---|---|
| **多模态模型**（读关键帧 + 听原声） | ① 剧本生成、输入侧违规帧探测 | 必需 | `SCRIPT_API_KEY` → `QWEN_API_KEY` → `DASHSCOPE_API_KEY` → `LLM_API_KEY` | 子进程报 `缺少环境变量 QWEN_API_KEY` |
| **文本模型**（长文写作） | ② 解说稿 | 必需 | `ARK_API_KEY` | ② 页面 `haskey` 为假，生成返回 `nokey` |
| **文本模型**（逐句对齐） | ③ 画面匹配、角色表归并 | 必需 | `DASHSCOPE_API_KEY` → `QWEN_API_KEY` | 画面匹配直接退出并提示；角色表报「未配置模型密钥…」 |
| **联网搜索** | 角色表前置资料收集（按片名/角色检索公开资料） | 可选 | `TAVILY_API_KEY` | 自动跳过联网，资料视为未获取，不阻断流程 |
| **语音合成 TTS** | ③ 配音 | 可选 | 留空＝免费 `edge-tts`；或 `BAIDU_API_KEY` + `BAIDU_SECRET_KEY`；或 `MOSS_API_KEY` | 默认走免费 edge-tts，不配也能出片；选了后端却缺 Key 会报「未配置百度 Key/Secret」／「未配置 MOSS_API_KEY」 |

## 最小配置

```bash
# ~/.codex/secrets.env
QWEN_API_KEY=<你的通义千问 Key>   # 多模态：① 剧本 / 违规帧探测
ARK_API_KEY=<你的火山方舟 Key>    # 文本：② 解说稿
```

③ 画面匹配与角色表复用 `QWEN_API_KEY`/`DASHSCOPE_API_KEY` 这一组，配音默认免费，
所以**两个 Key 就能跑完整条链路**。

## 关于多模态模型

① 剧本生成把每窗的关键帧（`image_url`）和该窗原声片段（`input_audio`）一起发出，
音频部分是**无条件附带**的，没有「只发图不发音」的开关（`single_pass_plot.py:1932`）。
因此所选模型必须同时支持图像与音频输入，仅支持图像的模型无法用于 ①。

## 字幕 OCR（不需要 API Key）

字幕台词秒点有三条来源，任选其一：

1. **上传现成字幕**：材料上传页「上传字幕」直接给 `.srt`（最省事）；
2. **本地 OCR**：把上游 [Video-Subtitle-OCR](https://github.com/wm1634208243/Video-Subtitle-OCR)
   放到仓库根的 `第三方/Video-Subtitle-OCR/`（该目录**不随本仓库分发**，见 [NOTICE](../NOTICE)），
   需要 Node.js；未放置时相关操作会明确报「缺少 …」；
3. **不用字幕**：① 会以 `copy` 模式生成（无逐句秒点，精度略降），仍可出片。

## 其它

- `AI_API_KEY` 是 `state/llm_config.json` 里通用文本模型的 Key 别名，一般不用手填。
- `SCRIPT_API_KEY` 用于把多模态与文本模型分账计费，可选。
- 具体模型 ID（omni / 文本 / TTS 音色）都在创作台界面里选，不写进配置文件，换供应商无需改代码。
