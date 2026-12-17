# 视频合成 —— 解说视频匹配与渲染

管线：解说稿定稿 → 句子表 → 场匹配(LLM) → 剪辑表 → 摆放自检 → 渲染成片。
**输出约定（261209）：成片 → `../projects/<id>/产物/成片/`（`profile.out_dir`）；③ 工程中间件在 `../projects/<id>/合成/`。旧 `output/07_视频`、`中间产物/` 已退役。**

## 目录结构
```
视频合成/
├── README.md
├── 脚本/                      管线核心（独立脚本只到「摆放自检」；TTS/字幕/渲染已并入工作台）
│   ├── profile.py             影片档案/项目工作目录解析器（所有脚本从这里取路径与参数）
│   ├── build_sentences.py     定稿→句子表(v23_lines/v23_R，原声句fused秒点+合并)
│   ├── scene_match.py         LLM 场匹配：解说句→剪辑表(帧段)。env: LINES/TABOUT
│   └── match_from_table.py    剪辑表→anchors+报告+验收清单。env: TAB/VER/RSV
│      （历史脚本 build_subs.py / tts_prefetch.py / render.py / build_global_desc_index.py
│        已于 261206 清理归档至 ~/Desktop/历史/…/视频合成/脚本/，其功能并入 editor_server.py）
├── config/matching_spec.md    匹配方法论
├── 提示词/match_table.md  场匹配提示词
├── 剪辑工作台/                 人工修表 + TTS + 句级字幕 + 渲染（http://localhost:8765）
│   ├── editor_server.py         启动: python3 editor_server.py [8765]
│   │                          内建：load_subs/regen_subs(字幕)·tts_ensure(配音)·render_row/render(渲染)
│   ├── rows.tsv                 工作数据(6列: idx/text/start/end/note/mtxt)
│   ├── backups/                 留最近3套
│   └── undo/                    自动快照
├── 中间产物/（工作台运行时生成；audio= TTS缓存544M勿删，clips/png 渲染时自动重建可清空）

```

影片档案：脚本不再写死片名——所有路径/参数读 config/影片.json（ver 字段决定中间产物文件名前缀）
历史归档：旧版本zip/工作台backups/undo快照 已移至 `~/Desktop/历史/视频合成/`
解说稿定稿：属解说稿生成环节产物，存放 `../projects/<id>/产物/定稿/`（旧 06_解说稿 定稿已归档）

## 标准流程
```bash
cd 视频合成
python3 脚本/build_sentences.py                                        # 定稿→句子表
LINES=v23_lines.tsv TABOUT=剪辑表_v23.tsv python3 脚本/scene_match.py  # LLM匹配(人工回修标红)
TAB=剪辑表_v23.tsv VER=v23 RSV=v23_R.tsv python3 脚本/match_from_table.py   # →anchors+验收清单
python3 剪辑工作台/editor_server.py 8765                               # 工作台内：补TTS→句级字幕→渲染成片
```
> 取句之后不再跑独立 render.py：TTS缓存、句级字幕、渲染都在剪辑工作台里完成，输出 → `projects/<项目id>/产物/成片/`。

## 剪辑工作台要点
- Excel 式：单击选行/Shift连选/Ctrl加选/左上◢全选；双击单元格编辑；Esc 清选择
- 流水线：改文字→「音频生成」→「画面匹配」(两阶段：先「脉络规划」把解说段落↔剧本场区间，再逐段带场窗口细配；需先配音；全选再点=重匹配)；改时间戳→切片自动刷新
- 「👁 预览」=零渲染按行连播切片；「📺 原片」=源片对照窗；渲染成片有进度/可停止(并发有任务锁)
- 原声行：声画一体(切片自带原音)，句级字幕(subs_v23.json，按句切段无缝拼接)
- 渲染输出 → `../projects/<id>/产物/成片/`；预览(前N句) → `../projects/<id>/合成/`

## 关键参数
音色 Yunxi +18%｜气口0.08｜loudnorm I=-16｜VF=crop=1080:470:0:45(去顶部水印)｜字幕只去首尾标点｜FR 1帧内收
源片: ../projects/<项目id>/素材/视频/<片名>.mp4 (时长, 帧率类型按实探测)

## 历史
v18~v22 及 V1 管线文件已归档 `~/Desktop/历史/视频合成/旧版本_20261117.zip`；v23 为现行版本(297行=289解说+8原声)。

## 已知现状（2026-11-17）
- 原 `output/02_台词本/` 已在目录重组中移除；有效台词本副本在 `~/Desktop/历史/角色表_历史/包内重复/台词本_sixthsense_fused.txt`，config/影片.json 已指向它
- 若该副本也缺失：build_sentences 与工作台字幕会降级为剧本窗口（精度略降）并打印警告，不会崩
