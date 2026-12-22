# 剧本管线（现行主线 · 三层票方法）

**prompt≈v18**（仅区间写法示例微调，任务口径不变：交错成稿+末尾subs），粒度与归属保持 v18 实测水平；三层票+覆盖全在程序侧。

## 程序保证链（absorb→票1/2→backfill→attach→票3→台账→补挂→覆盖）

| 层 | 治什么 | 实测（v18全片W07已知串位raw离线重放） |
|---|---|---|
| 票1 文字包含 | 串位/错挂 | 11 fail 全抓出 |
| 票2 重锚 | 同上 | 9 行捋直（Wanna sit?→19号@1297.1s） |
| 票3 位置区间 | 同文重复条目挂错份 | 换挂0·越界亮灯3（待审，不静默） |
| 台账+补挂 | 漏句 | 缺号[32,33]自动补挂 |
| 覆盖 | 文字真值 | 33行 := srt 原文，字节校验 0 差异 |

## 保证声明（精确版）
- 不漏 100%（构造）；文字 100% 字节真值（清单来源行）；时间戳=条目查表定值，错配要么被修、要么有界且必进待审（位置票亮灯）；
- 不保证：sub=null 新增行（无真值，标 text_src 空）、相邻同文双歧义（亮灯）、VAD 测量残差（±2.5s 封顶）。

## 输入侧内容风控（绿网 data_inspection_failed）
百炼对输入图片做**推理前**审核（`HTTP 400 / code=data_inspection_failed / "Input image data may contain inappropriate content"`），
一窗打包 160~170 帧时任一帧命中即丢整窗（261211 p006 W06/W07 即此，浴室/淋浴戏 15:06~20:45）。

```bash
cd 剧本生成/窗口工具
python3 probe_moderation.py --run ../../../projects/<id>/产物/剧本/run_<tag> --scene-ids W06,W07 --dry-run   # 零网络看计划
python3 probe_moderation.py --run ... --scene-ids W06,W07   # 镜级粗筛→命中镜逐帧，落 raw_plot/blocked.json

### 文本侧脱敏（redact.py）
绿网拦得狠的片子，先脱敏再喂模型，回来再还原（词表自维护，map=还原密钥留本机不入库）：
```bash
python3 redact.py stats  plot.txt -d terms.json          # 看命中
python3 redact.py mask   plot.txt -d terms.json -o plot.mask.txt -m plot.map.json
python3 redact.py check  plot.mask.txt -d terms.json     # 残留=0 再送模型
python3 redact.py unmask out.mask.txt -m plot.map.json -o 解说稿_真实.txt
```
# 然后照常点『生成剧本』：只补缺窗；generate_plot.py 自动读 raw_plot/blocked.json 剔帧（--blocked-frames / SP_BLOCKED_FRAMES 可显式指定）
```

### 标识与人工标记（261212 加）
两层黑名单取**并集**，都在"拼本窗 content"时过滤，**不删文件、不改分镜索引、不重切窗**：

| 档 | 位置 | 谁写 | 生命周期 |
|---|---|---|---|
| `blocked.json` | `产物/剧本/run_*/raw_plot/` | probe_moderation 探测结果 | 只对这个 run 有效 |
| `frame_blocklist.json` | `素材/分镜/<片名>/` | 分镜墙人工标记 ＋ probe 同步（含 `shots` 镜级结论） | **跨 run 常驻**（人工条目不被机器覆盖） |

- **帧级标识**（`/fenjing`）：命中帧带角标 **橙「风」＝探测 / 紫「人」＝人工** ＋ 同色描边；悬停出现 `◍`（帧级标记），大图浮层有「◍ 标记/取消 剔除本帧」。
- **镜级标识**（常驻，不必展开就能看到是哪个镜头）：镜缩略图左上角徽标＋卡片描边——
  | 徽标 | 含义 |
  |---|---|
  | <span>⚠ 镜组被拒 · 已标 n 帧</span>（红） | 整批送该镜被绿网拒，已定位到 n 张违规帧 |
  | ⚠ 镜组被拒 · 逐帧全过，删不动（红） | **组合/阈值型**：镜组挂但每张帧单发都过 → 只能人工处置（拆窗／原样重发／工单加白名单／换后端） |
  | ◍ 标记 n（橙） | 该镜有 n 帧被标记剔除（探测或人工），无镜组结论 |
  | ? 未判定（灰） | 该镜组探测遇到限流/超时，**未删任何帧** |
  数据来自 `blocked.json → shot_verdicts` / `frame_blocklist.json → shots`（按原始 `shot_id` 记，**拆分/合并后的新镜也能回溯认得**）。
- 顶部 `◍ 标记 N / ⚠R` 点一下＝**只看带标记或镜组被拒的镜头**；统计条显示「◍ 标记 N（人工 x · 探测 y）· ⚠ 镜组被拒 R」。
- 悬停镜头/帧出现 `◍ 剔除` 按钮＝整镜级人工标记。
- 接口 `/api/fenjing_block`（POST files/on/note）；**改动 studio 需重启 8800 才生效**，`fenjing.html` 刷新即可。
- 与墙上的 `× 删除此帧` 区别要分清：`×`＝真改 `keyframes_edited.json`（会重切窗、旧窗可能被错误复用）；`◍`＝只在拼窗时跳过该帧，随时点掉复原。
- 生产日志逐帧留痕：`[W06] 输入风控剔除 7/161 帧` ＋每帧一行 ` - 剔除 keyframe_xxx.jpg @ 1234.6s · probe|manual`。
- 删完仍 400 → 脚本/文档一律**只报告不硬扛**：视为"图侧已穷尽"（残余是组合/批大小或审核非确定），转人工原样重发排除限流 → 拆窗 → 工单加白名单／换后端。

- **只剔帧、不重切窗**：`window_segments.json` 与 `keyframes_edited.json` 都不动（重切会顺移编号，且复用只认索引文件名→会张冠李戴复用旧窗）；F 编号按文件名查表、`frame_secs` 由过滤后 frames 派生，窗内留空洞自洽，别的窗一个字节不变。
- 探针口径：同 endpoint/同 model（护栏按模型匹配）、非流式、`max_tokens=8`、不开思考、不发音频——审核在推理前，思考开关只影响成本不影响判定。
- 三态防误删：429/5xx/其它 400 一律 unknown 并**保留该帧**；`--max-drop-ratio`（默认 0.5）超阈值即停手（整段命中＝逐帧等于删戏）。
- 逐帧都过 ≠ 整窗过（绿网非确定、可能与同批帧数相关），但**整窗终判交给生产调用**（它本来就要跑）：
  默认 `--rounds 1`、`--verify` 不开（预检≈50k 图 token 换一个提前失败信号，不值）；生产重跑仍 400 → 再跑一次本脚本
  （**不加 --resume**，否则上轮判干净的帧会被全跳过），它镜级组测优先、命中镜才逐帧，专抓"单帧都过、凑一起过阈值"。
- 唯一的"关掉"通道是提工单把内容加进允许名单（<https://help.aliyun.com/zh/model-studio/content-security>）；`probes[].request_id` 就是工单材料。
- 复原：删 `blocked.json`。注：`X-DashScope-DataInspection` 那个头是**启用**护栏（值须为 JSON 串 `{"input":"cip","output":"cip"}`，需厂商白名单），不是关审核，别指望它。

## 失败分派（决策树，261212 定稿）
每次调用失败都会落 `responses/<窗>.diag.json`（含 `classify/content_len/closed/finish/usage/err_chunk/tail/http/rid`），
报错文案直接带类别标签，例如 `模型没有返回可见输出［C_output_thinking］`、`模型 HTTP 400［B_input_block］`。

| classify | 判据 | 处置 | 状态 |
|---|---|---|---|
| `B_input_block` | 报文含 `Input image/text data …` | 跑 `probe_moderation` 二分定位违规帧 → 删帧重发该窗 | ✅ 已建（W06/W07 实证） |
| `C_output_thinking` | 报文含 `Output data …` 且**正文 0 字** | 关思考重发：`--no-thinking` | ✅ 已建（W04 实证） |
| `D_output_content` | 报文含 `Output data …` 且**正文已产出** | 切分该窗（按镜分段），非违规段照常输出 | 🔴 未实现 |
| `A_drop` / `A_throttle` | 无审核报文／限流·超时·5xx | 退避重发（`A_drop` 已自动重发 1 次；降并发需 studio 层） | 🟡 部分 |
| `E_format` | `finish=stop`＋正文闭合＋解析失败 | **不是风控**：修解析器（白名单已放宽，W28 坏档现可解析） | ✅ 已修 |
| `F_quota_length` | `finish=length` | 提 `--max-output-tokens` 或分段，别当审核 | 🟡 已识别未自动处置 |
| `AUTH_billing` | `Arrearage`／`good standing` | 充值/权限，与内容无关 | ✅ 已区分 |

硬门槛：`status≠completed` 或正文未闭合 → **不入库**，落 `responses/<窗>.partial.txt`（防静默缺戏）。
注意：C 与 D 的报文**完全相同**，唯一区分是正文有没有开始产出 → `content_len` 是这棵树的咽喉字段。

## 已知待完善
- 拆行共号重锚（"Here's how it works"类合并格后半句现走降级，可改共享条目号）；
- 待审清单含 placement 亮灯行（combine 已接）。

## 用法
日常入口＝创作台（自动切窗→分波并行→合并→写回）。命令行单窗：
`zsh -c 'export QWEN_API_KEY=... && python3 generate_plot.py --scene-ids W07 --output-dir ../../projects/<项目id>/产物/剧本/run_manual'`
（run/并行 shell 入口与 replay 已归档，不在仓库内。）

## 成本注意（261206）
- 消息拼装：固定块（prompt+角色表）置顶吃前缀缓存，可变块（帧数/秒数/字幕清单/前情）后置。
- 思考档由调用方 --thinking-budget 决定（studio 现 8192，实测每窗顶满；降本先小样本 A/B，勿直接砍）。
