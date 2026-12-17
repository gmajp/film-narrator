# 电影解说 · 全链管线总览（2026-12-13 重写，与磁盘现状一致）

> **现行链路 = 创作台 web（`http://localhost:8800`）**：材料上传 → **①内容理解（分镜墙 + 剧本审校）→ ②解说稿 → ③视频合成**。
> 项目态自包含在 `projects/<项目id>/`（`profile.json` + `state/` + `素材/` + `产物/`）。
> **只有脚本与提示词跨项目共用**；一切数据按项目独立、可整体打包/删除/迁移。旧 `output/…` 池已腾空，仅供无项目系统时命令行兜底回落。
> 命名与目录细则见 `README.md`；各包内细节见各自 `README`。

## 约定（2026-12-09 定稿，2026-12-13 校）
```
projects/<id>/                     一个项目＝一部片，数据全自包含
├── profile.json                   项目清单（src_video/script_marked/script_json/fused/draft/out_dir/ver/voice…）
├── state/                         运行态：material、ocr_job、source_facts、transcript、edits、review_state…
├── 素材/
│   ├── 视频/<片名>.mp4             选定源视频（片源体检过闸后落此）
│   ├── 字幕/<片名>_OCR.srt         OCR 字幕（+ 片尾名单、噪声报告）
│   └── 分镜/<片名>/{keyframes/, keyframe_overviews/, keyframes_<ts>.json, keyframes_edited.json,
│                    frame_blocklist.json, _fenjing.log}
│                    └ _fenjing.log 是服务端算分镜/抽帧进度的输入，勿删；分镜墙删镜→keyframes_edited.json（原始索引不动）
└── 产物/
    ├── 剧本/run_<ts>/             一次生成：window_segments.json + web_run.json + raw_plot/{responses,raw_model,parsed,coverage,combined,logs}
    ├── 定稿/studio_定稿_*         ①导出（txt/json/干净版）
    ├── 角色表/role_table_*.md ＋ 资料/   ②a 产物
    ├── 解说稿/studio_*/解说稿_<片名>.md  ② 产物（生成/导入/转换/手动）
    ├── 成片/                       ③渲染输出（= profile.out_dir）
    └── 索引.json                   本项目资产清单

共用（跨项目，均在 `src/film_narrator/`）：studio/（web+页面）· scriptgen/（窗口工具/管线/角色表 + 提示词）·
storyboard/scripts · sourcecheck/scripts · synthesis/{脚本,剪辑工作台,提示词,config} · narration/
```
**代码入口铁律**：路径一律经 `src/film_narrator/studio/studio_server.py` 的 `out_write()/out_dirs()`（产物）与 `src_write()/src_dirs()/fj_dir()`（素材）；**不要再手写** `output/05_剧本` 这类旧路径。
读侧「项目新位置优先＋回落旧池」，写侧只进项目层（命令行直跑无当前项目才回落旧 `output/`，用环境变量 `OUT/GEN/LOG/CAST` 覆盖）。

## 〇、管线图（现行）
```
源片 .mp4 ──⓪片源体检──→ 素材/视频/ ──①分镜抽帧──→ 素材/分镜/<片>/keyframes*（g 帧号↔t 秒＝全链时间轴）
   源片 .mp4 ──①OCR(第三方 Video-Subtitle-OCR)──→ 素材/字幕/<片>_OCR.srt            │
   源片 .mp4 ──②a角色表──→ 产物/角色表/role_table_*.md ────────────────────────┤
                                                                            ▼
       ②b 剧本（每窗：帧+音频+带编号字幕清单 → 模型纯感知+末尾 subs 报号 → 程序发秒）
            window_segments.json → single_pass_plot.py → combine_plots.py
            → 产物/剧本/run_*/raw_plot/combined/studio_view.json（①创作台直读）+ _marked.txt + 序号待审.txt
                                                                            ▼
       ② 解说稿（generate.py：剧本 → 口播稿） → 产物/解说稿/studio_*/解说稿_<片>.md
                                                                            ▼
       ③ 视频合成（build_sentences → scene_match → match_from_table → 剪辑工作台[补TTS/句级字幕/渲染]）
            → 产物/成片/解说_*.mp4
```

## 一、环节明细（现行）

**⓪ 片源体检**（`src/film_narrator/sourcecheck/scripts/check_source.py`）：选定/上传视频时自动准入，只读元数据＋包级 PTS 全扫（不解码，≈2s/全片），四查＝可解析／视频轨+时长／音频轨／缺PTS≤1；不合格拒收，过闸留档 `state/source_facts.json`。web 侧＝材料上传页「时间轴体检」。旧 `preprocess.py/fix_duration.py/remove_aomen_ads.py` 已归档历史。

**① 分镜 + 抽帧**（`src/film_narrator/storyboard/scripts/extract_keyframes.py`，web 触发）：产物落 `projects/<id>/素材/分镜/<片名>/{keyframes/, keyframes_<ts>.json, _fenjing.log}`。**g 帧号↔t 秒是全链时间坐标系**。人工审片走 **web 分镜墙**（`src/film_narrator/studio/fenjing.html`，`/fenjing`）：删片头/片尾/废镜头 → 同目录落 `keyframes_edited.json`（原始索引不动）；切窗取最新索引 → 下次剧本/匹配自动生效。分镜墙上还能标「违规帧」→ 落 `frame_blocklist.json`（见下「输入侧风控」）。

**②a 角色表**（`src/film_narrator/scriptgen/角色表/`）：`scripts/01_定名单 → 02_抓取网站资料 → 03_生成 → 04_后处理 → 05_对账`，串跑 `scripts/run_role_table_pipeline.sh`；提示词 `提示词/character_table_prompt.md`。产物 `projects/<id>/产物/角色表/role_table_<片>_<标签>.md`，注入 ②b 每一窗（作先验，非画面事实）。

**②b 剧本生成**（`scriptgen/窗口工具/` + `scriptgen/管线/`）：
- **切窗**：`窗口工具/make_windows.py --kf <keyframes_edited.json> --transcript <台词本> --out <run>/window_segments.json`（默认 120–170 帧/窗、≤40 镜、gap 20s；`--exclude blocked.json` 剔违规帧不重切窗）。
- **单趟生成**：`管线/single_pass_plot.py`，子进程解释器由 `FILM_NARRATOR_PYTHON`/`SCRIPT_PY` 指定，模型 `qwen3.8-omni-flash`，`--dialogue-mode` 有字幕走 `subcopy`（模型分桶）、无字幕走 `copy`＋`plot_prompt_听写版.md`；`--max-output-tokens 32000 --thinking-budget 8192`。
- **模型分桶**（默认开，`--no-model-buckets` 退回程序分桶）：整窗一份带秒清单，模型对每条字幕四选一——台词→dialogue／画面文字→cards(仅供参考，不强制进正文)／乱码→noises／粘连→splits；`subtitle_manifest()` 编号、`absorb_subs_kind()` 守恒审计、`subtitle_lang_mode()` 自动判 mono/bilingual。
- **报号发秒**：模型末尾回 `subs` 数组 → `absorb_subs_array()` **内容驱动对齐**（261213 改：按文字匹配游标绑号，不再纯位置 `zip`，位置只作兜底）→ `attach_sub_times()` 查字幕秒表写 `t_src=sub`；同号多行均分、无号才内插 `interp`。**VAD 吸附默认关闭**（`no_vad=True`；`--vad` 显式开回，实测吸附效果差）。
- **硬门槛/取证**：`status≠completed` 或未闭合 → 不入库，落 `responses/<窗>.partial.txt`；所有失败写 `responses/<窗>.diag.json` 并追加 `responses/failures.jsonl`。
- **合并**：`管线/combine_plots.py <run>/raw_plot --scenes <run>/window_segments.json` → `combined/{raw_plot_combined.txt,_marked.txt,_combined.json, studio_view.json, 序号待审.txt}`；`studio_view.json` 供 `:8800` 创作台结构化直读。
- **零成本重算**：`single_pass_plot.py … --reprocess` 复用 `responses/*.json` 的已存正文、只重跑后处理（报号对齐/发秒），**不调模型、不计费**；改了后处理逻辑想刷新旧 run 的时间戳/分桶用它。
- **红线**：并行禁 `--prev-from`；图片禁硬链接；并发 ≤6；行内 sub/自检义务已证伪勿复活（见 `管线/README.md`）。

**输入侧内容风控**（`scriptgen/窗口工具/probe_moderation.py`，手动 CLI）：对判为 `B_input_block` 的窗，**按 shot 分组粗筛 → 命中镜逐帧下钻**（只发帧、默认不开思考），三态防误删，产 `blocked.json` + `blocked_frames.md` 并同步分镜墙；`--rounds 1`、`--verify` 默认关、`--max-drop-ratio 0.5`、`--resume`、`--dry-run`。名单落 **片级 `frame_blocklist.json`**（probe/人工标记），`single_pass_plot` 拼窗时据此**只剔帧、留空洞、不重切窗**；分镜墙帧角标「违规/人工判定违规」、镜徽标、`/api/fenjing_block`。

**输出侧风控分类**（`single_pass_plot.classify_failure()`，报文相同≠同类）：
| 类 | 判据 | 处置 |
|---|---|---|
| `B_input_block` | 报文含 Input image/text data… | probe 定位违规帧 → 删帧重跑 |
| `C_output_thinking` | Output data… 且正文 0 字 | `--no-thinking` 重发该窗 |
| `D_output_content` | Output data… 且正文已产出 | 按镜拆窗分段生成（待样本实现） |
| `A_drop/A_throttle` | 无报文／限流·502·504 | 退避自动重发 |
| `E_format` | finish=stop＋闭合＋解析失败 | 修解析器（不重跑） |
| `F_quota_length` | finish=length | 提 max_tokens 或分段 |
| `AUTH_billing` | Arrearage | 提示充值 |
> 面向用户的失败上报走「一行话」（发生了什么＋你能做什么），http/报文/rid 等细节只进 `diag`。可选注入【内容安全表述规则】`提示词/内容安全表述规则.md`（`--window-note`/`SP_WINDOW_NOTE`）降低输出侧拦截，但不作为主手段。

**③ 台词本**（已停用移出）：原声台词本 fused（英文台词精确 ASR 秒点）属**本地数据，不入库**——
③ 视频合成的原声秒点/句级字幕优先用它（路径填在 `profile.json` 的 `fused`），缺失则自动降级用剧本窗口。

**② 解说稿**（`src/film_narrator/narration/generate.py --movie <片名> --input <剧本txt> --out-dir <项目>/产物/解说稿/studio_<ts>`）：分场剧本→口播稿（方舟 doubao，通用无片名假设）；三档提示词 `narration/提示词/{第一人称,第一人称_简易版,第三人称顺叙}.md`（行长 5–25 字均值~15、行末不加标点、原片块占 10–20%，无总行数约束）；**原片行自带照抄秒点** `【原片】t=起-止 台词`——数值抄自剧本素材该行的 `t=`，③ 载入时优先采信它（不再靠文本反查），缺秒点或秒点不在剧本秒点网格上才退回文本匹配，块内倒序会计数报复核；`①/②` 默认参数经创作台面板传入。人工定稿后进 ③。

**③ 视频合成**（`synthesis/`）：见下节。

## 二、视频合成流水线（含剪辑工作台）

**档案制**：写死电影信息在 `projects/<id>/profile.json`（无项目系统时回落 `config/影片.json`）；换片只改它，所有脚本经 `脚本/profile.py` 取路径与参数。

> 独立脚本只剩 `profile / build_sentences / scene_match / match_from_table`；原 `build_subs / tts_prefetch / render` 的功能已并入 `剪辑工作台/editor_server.py`，旧脚本已归档（不入库）。

| 步 | 工具 | 产物 |
|---|---|---|
| 1 | 脚本/build_sentences.py | v23_lines.tsv 句子表；v23_R.tsv 原声段秒点(fused精确+向前跟踪+相邻≤8s合并) |
| 2 | 脚本/scene_match.py | 剪辑表（LLM 逐句→镜头帧段，人工回修标红） |
| 3 | 脚本/match_from_table.py | anchors 渲染指令 + 报告 + 验收清单（重叠/倒挂/需回修自检） |
| 4 | **剪辑工作台**（由 `film-narrator studio` 自动拉起） | 内建 补TTS缓存 / 句级字幕(原build_subs) / 渲染(原render) → **projects/<id>/产物/成片/解说_*.mp4** |

**工作台语义**：Excel 式编辑（单击选/Shift连选/Ctrl加选/◢全选/双击改单元格/右键插删复制）；流水线 改文字→①音频待生成→「音频生成」→②画面待匹配→「画面匹配」(先配音)→双红点清零可渲染；解说行时长跟音频，原片行 in/out 独立、声画一体、句级字幕逐句无缝；👁预览零渲染连播、📺原片对照、渲染带进度可停+并发锁。历史快照不入库，仅本机留存。

## 三、产物→消费者对照（现行路径）
| 产物 | 生产者 | 消费者 |
|---|---|---|
| projects/\<id\>/素材/视频/\<片\>.mp4 | ⓪/①上传 | ①抽帧·OCR、②拼窗音频、③源片/渲染 |
| projects/\<id\>/素材/分镜/\<片\>/keyframes\*.json · _fenjing.log | ①抽帧 | ②切窗、分镜墙、③帧号语义 |
| projects/\<id\>/素材/分镜/\<片\>/keyframes_edited.json | ①分镜墙 | ②切窗取最新索引 |
| projects/\<id\>/素材/字幕/\<片\>_OCR.srt | ①OCR | ②带编号字幕清单 |
| projects/\<id\>/素材/分镜/\<片\>/frame_blocklist.json | probe/分镜墙 | ②拼窗剔违规帧、分镜墙标注 |
| projects/\<id\>/产物/角色表/role_table_*.md | ②a | ②b 注入每窗 |
| …/产物/剧本/run_\*/window_segments.json | ②切窗 | ②b 逐窗、combine |
| …/run_\*/raw_plot/{responses,raw_model,parsed,coverage} | ②b 单窗 | 排障取证、②b 重算 |
| …/raw_plot/combined/studio_view.json | ②combine | ①创作台(:8800)直读 |
| …/raw_plot/combined/raw_plot_combined_marked.txt | ②combine | ②解说稿写稿、③匹配字典 |
| 本地 fused 台词本（不入库） | ③(停用) | ③原声秒点/句级字幕 |
| projects/\<id\>/产物/解说稿/studio_\*/解说稿_\<片\>.md | ②+人工 | ③build_sentences 输入 |
| projects/\<id\>/产物/成片/解说_\*.mp4 | ③工作台 | 交付/剪映 |

## 四、运行方式

**主力＝web**：`film-narrator studio` → http://localhost:8800
（选项目→材料上传→①生成剧本[自动切窗+并行全片+合并+写回]→审校→②解说稿→③视频合成）。
剪辑台随创作台自动拉起，无需单独启动；常驻方式自选（launchd/systemd/前台进程均可），
重启服务只需重跑该命令。改 `studio_server.py` 需重启服务，改 `single_pass_plot.py` 不需重启（子进程每次新起）。

**CLI 备用（关键旗标）**：
```bash
PY=$FILM_NARRATOR_PYTHON   # 流水线子进程解释器（需 opencv/scenedetect，如 py3.11 虚拟环境）
RUN=projects/<id>/产物/剧本/run_<ts>; KF=projects/<id>/素材/分镜/<片>/keyframes
SRT=projects/<id>/素材/字幕/<片>_OCR.srt

# 生成某窗（有字幕=subcopy，模型分桶+报号发秒默认开，VAD 默认关）
$PY src/film_narrator/scriptgen/管线/single_pass_plot.py --scenes $RUN/window_segments.json --keyframes $KF \
    --ocr-srt $SRT --dialogue-mode subcopy --role-reference <role_table.md> \
    --scene-ids W02,W03 --model qwen3.8-omni-flash --output-dir $RUN/raw_plot   # 需 QWEN_API_KEY

# 零成本重算已存窗的后处理（报号对齐/发秒；不花额度）
$PY src/film_narrator/scriptgen/管线/single_pass_plot.py --scenes $RUN/window_segments.json --keyframes $KF \
    --ocr-srt $SRT --dialogue-mode subcopy --scene-ids W02,W03,W05,W06 --reprocess --output-dir $RUN/raw_plot

# 合并 → studio_view.json
$PY src/film_narrator/scriptgen/管线/combine_plots.py $RUN/raw_plot --scenes $RUN/window_segments.json

# 输入侧违规帧探测（B_input_block 窗）
$PY src/film_narrator/scriptgen/窗口工具/probe_moderation.py --run $RUN --scene-ids W06,W07

# 视频合成（取句之后都在剪辑工作台里）
cd src/film_narrator/synthesis && python3 脚本/build_sentences.py
LINES=v23_lines.tsv TABOUT=剪辑表.tsv python3 脚本/scene_match.py
TAB=剪辑表.tsv VER=v23 RSV=v23_R.tsv python3 脚本/match_from_table.py
# 剪辑台仅调试时才直跑；正常由 `film-narrator studio` 自动拉起
python3 src/film_narrator/synthesis/剪辑工作台/editor_server.py 8765
```

## 五、已知变更 / 风险
- **改动前先备份、只改必要的**；代码须同时在 **py3.8 与 py3.11** 编译通过（曾踩 `dict|dict` 3.9+ 语法坑）。
- 台词时间可信度看每行 `t_src`：`sub`=字幕真值、`interp`=内插假时间、`model`=自报。无字幕/新增句只能是后两者。
- 原 `output/02_台词本/` 已移除（③停用），fused 走历史副本；副本也缺失→自动降级剧本窗口（精度略降，有警告）。
- 源片 VFR 特性由渲染层 1帧内收 + 摆放吸附兜底。
- 换电影 checklist：选片/传字幕/传片 → ①分镜(过闸+分镜墙删镜) → ②a角色表 → ②b生成+审校 → ②解说稿 → ③合成（`profile.json` 随之切换，含 `ver`）。
