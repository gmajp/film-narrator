# 角色表生成工具包

验证链路（45/45 覆盖、骨架锁名单、外部明示陈述零遗漏——实测样本见各项目台账）。
输入只有两类：**台词本 + OCR 结果（字幕 SRT）**；名单和网站资料全部由脚本现抓现做。

## 运行

    cd 角色表
    export LLM_API_KEY=...                 # DashScope key
    zsh 脚本/run_role_table_pipeline.sh 标签 [模型，默认qwen-plus]
    # FORCE_CAST=1 重做名单；FORCE_FETCH=1 重抓网站资料
    # 最终表 → 最终产物/role_table_标签.md

## 目录

- （无输入栏）素材直读全局：台词本→output/02_台词本/merge/run_单轴版/台词本_fused.txt；OCR→input/OCR字幕/
- 脚本/（按环节）
  - run_role_table_pipeline.sh   ★入口，串起 资料→名单→生成→锁定→归一
  - 01_定名单/                   extract_cast_from_srt.py（片尾OCR→权威名单，大模型整理；
                                 注：现行管线名单以 studio/web 写入为准，本脚本供命令行独立定名单）
  - 02_抓取网站资料/              fetch_{wikipedia,baidu_baike,maoyan,1905_browser,tmdb}.py
                                 wikitext_blocks.py（wiki [[ ]] 配平清洗）
  - 03_生成/                     generate_character_table.py
                                 自动注入：骨架表（名单=行结构）+ 对照卡（外文名/演员名双锚
                                 从资料原文逐行抽角色介绍行，三道闸+剪选角前缀）
  - 03_生成/                     build_roster.py（★程序定名单：片尾种子＋猫眼json→roster.md/json，拼音桥合并同人异写）
                                 generate_character_table.py
  - 04_后处理/                   lock_roster.py（★用名单锁死行结构/演员/角色名：顶替改未明确、回退原名、只给中文则补外文括注）
                                 normalize_role_table.py（译名归一＋加序号）
                                 merge_into_skeleton.py（旧两步式，现由 lock_roster 取代）
  - 05_对账/                     audit_cast_coverage.py（覆盖率/格式/重复，只读复核）
- 提示词/                        character_table_prompt.md（当前模板：11列含演员/角色名来源；**名单权只给「片尾种子＋猫眼」**，维基/1905/百度/TMDB 无名单权但有回填权，片尾×猫眼不得重叠；v15~v21、v23 历史）
- 中间产物/                      名单(cast_v13)、网站资料(wiki_v13等，可作抓取失败回退)、
                                 生成(raw/merged/response)、运行日志(对账输出)
- 产物落位：`projects/<id>/产物/角色表/`（包内不留任何项目数据）

## 换电影

1. 素材放全局 `视频转剧本/input/`（台词本=SRT+MOSS 融合产物；OCR 字幕 srt 须出自 CFR 修复后的视频）；
2. 改脚本头部 MOVIE/EN/YEAR/CAST_TAG 或整组环境变量；
3. 跑 pipeline。已有名单/资料会被环节跳过复用，FORCE_* 强制重做。

历史（历代表/脚本备份/停用来源）在 ../角色表_历史/，不属工具包。

## 结构与数据流（包内无输入栏、无产物栏）

- 读：`../../../input/`（OCR字幕，仅名单缺失时用）、`../../../output/02_台词本/merge/run_单轴版/台词本_fused.txt`（台词）
- 写：`../../../output/04_角色表/{资料/{名单,网站资料,生成,运行日志}, 最终表}`
- 包内只有：`scripts/`（01定名单~05对账+管线）、`提示词/`（当前模板 v22）
- 运行：`cd 剧本生成/角色表 && export LLM_API_KEY=... && zsh scripts/run_role_table_pipeline.sh v25 qwen-plus`

## 换电影

1. 素材进全局 `input/`（台词本经台词本包产出于 `output/02_台词本`）；
2. pipeline 顶部改 MOVIE/CAST_TAG 或环境变量；名单/资料缺会自动补做。

历史在 ~/Desktop/历史/角色表_历史/。

## 输出目录（261209 两层目录）
- 管线最终表写入目录由调用方用环境变量 `OUT` 指定：web 生成时传 `projects/<id>/产物/角色表`；命令行直跑不传即回落 `output/04_角色表/最终表`。
- 文件名固定 `role_table_<SLUG>_<版本标签>.md`，`SLUG` 为去符号后的片名（web 传入，命令行用 `MOVIE` 兜底）——池里/项目里都能一眼认出归属。
- 资料（名单/网站资料/生成/运行日志）也已按项目独立：web 生成时传 `GEN`/`LOG` 指向 `projects/<id>/产物/角色表/资料/{生成,运行日志}`；
  命令行直跑不传即回落旧 `output/04_角色表/资料/…`。
