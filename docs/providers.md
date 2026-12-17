# 模型与密钥

密钥只放在**仓库外**的 `~/.codex/secrets.env`（0600）。代码统一按「环境变量 → secrets.env」
顺序查找，取不到返回空串，由调用方明确报错——仓库内不存在任何第二份副本。
完整变量名清单见根目录 [.env.example](../.env.example)。

## 最少配置

跑通 ①→③ 全链只需两个 Key：

```bash
# ~/.codex/secrets.env
QWEN_API_KEY=<你的通义千问 Key>   # ① 剧本生成、③ 画面匹配、角色表
ARK_API_KEY=<你的火山方舟 Key>    # ② 解说稿
```

配音默认走免费的 `edge-tts`，不配任何 TTS Key 也能出片。

## 各环节读取的变量

| 环节 | 变量（按优先级） | 缺失时的实际行为 |
|---|---|---|
| ① 剧本生成 | `SCRIPT_API_KEY` → `QWEN_API_KEY` → `DASHSCOPE_API_KEY` → `LLM_API_KEY` | 子进程报 `缺少环境变量 QWEN_API_KEY` |
| ② 解说稿 | `ARK_API_KEY` | ② 页面 `haskey` 为假，生成返回 `nokey` |
| ②a 角色表 | `DASHSCOPE_API_KEY` / `QWEN_API_KEY` / `LLM_API_KEY` | 提示「未配置模型密钥，请先配置 API 密钥后再生成角色表」 |
| ③ 画面匹配 | `DASHSCOPE_API_KEY` → `QWEN_API_KEY` | 直接退出：`缺 key: 请设 DASHSCOPE_API_KEY 或写 ~/.codex/secrets.env` |
| ③ 配音 | `BAIDU_API_KEY` + `BAIDU_SECRET_KEY`，或 `MOSS_API_KEY`，或留空 | 留空＝用免费 edge-tts；选了后端却缺 Key 会报「未配置百度 Key/Secret」／「未配置 MOSS_API_KEY」 |
| 角色表联网资料 | `TAVILY_API_KEY` | 自动跳过联网，网页资料视为未获取（不阻断流程） |

## 说明

- ①③ 与角色表所需的变量是同一组的**子集**，所以一个 Qwen/DashScope 系 Key 就能覆盖三处。
- `SCRIPT_API_KEY` 用于把 omni 多模态与文本模型分账计费，可选。
- `AI_API_KEY` 是 `state/llm_config.json` 里通用文本模型的 Key 别名，一般不用手填。
- 具体模型 ID（如 omni / 文本 / TTS 音色）都在创作台界面里选，不写进配置文件，
  因此换供应商不需要改代码。
