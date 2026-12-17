> **注（261209）**：本文是 10 月"分镜墙整理包"的说明，仓库里现在只保留 `scripts/` 抽取脚本；
> 抽取产物已按项目独立 → `projects/<id>/素材/分镜/<片名>/`（含 `_fenjing.log` 进度源）。
# 分镜墙整理版：no_ads_no_motion_veto_thr35_fps_passthrough

本目录整理了这一版关键帧抽取结果、分镜墙查看器、生成/校验脚本和分镜缓存。

## 结果概览

- 源 JSON：`data/keyframes_1790940641473_9iay.json`
- 运行参数快照：`data/keyframes_1790940641473_9iay.params.json`
- 关键帧图片：`data/keyframes/`
- 概览拼图：`data/keyframe_overviews/`
- 镜头数：706
- 关键帧数：3493
- 概览图：117 张
- 视频时长：01:46:51.405
- 分镜参数：`scene_threshold=0.35`、`fps_floor=4.0`、`image_width=640`

完整清单见 `manifest.json`。

## 查看分镜墙

进入 `viewer` 目录启动本地服务：

```powershell
cd "<你的项目路径>/分镜墙v1_整理版_20261002/viewer"
python server.py --port 9877
```

浏览器会打开 `http://localhost:9877/viewer/index.html`。页面中依次导入：

1. `data/keyframes/` 图片目录
2. `data/keyframes_1790940641473_9iay.json`
3. 需要场景分组时，再导入 `viewer/scene_segments_major.json`

也可以直接使用页面中的“导入项目”。

## 脚本说明

- `extract_keyframes.py`：本版关键帧抽取器，已去除 motion veto。
- 历史上还有 `extract_keyframes_psd_only*.py` 系列对比版本，均已退役归档（现行唯一入口 `scripts/extract_keyframes.py`，git 历史可查）。
- `remove_ads.py`：按广告时间区间删除片段并重新拼接视频。
- `validate_keyframes_json.py`：检查关键帧 JSON 的结构、计数和图片引用。
- `check_kf_images.py`：检查关键帧图片文件是否存在。
- `requirements.txt`：抽取器依赖。

## 分镜缓存

`cache/` 中保存了与本版镜头数 706 对应的分镜缓存：

- `shots_cache_no_motion_veto_thr35_v2.json`
- `shots_cache_no_motion_veto_thr35_unified.json`

缓存签名显示：`scene_threshold=0.35`、`min_shot_seconds=0.4`、`decoder=pyav`、`detector_pipeline=ffmpeg-scale`。

## 复现说明

本项目目录只含产物，不含源视频（源文件名见产物内 `run_command.txt`）。若要重新抽取，请先在①选定同一份源视频，再参考其命令模板。

`remove_ads.py` 需要明确的广告时间区间；本次整理未提供原始广告区间映射文件，因此只归档了脚本，没有伪造广告删除参数。
