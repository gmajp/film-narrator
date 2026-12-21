# 创作台 · web 服务端（材料上传 / ① 内容理解 / ② 解说稿 / ③ 视频合成）

启动：`python3 studio_server.py 8800` → http://localhost:8800
数据源：`projects/<id>/profile.json` ＋ `projects/<id>/state/`（素材与产物路径都在里面）；
旧 `视频合成/config/影片.json` 只在"无当前项目"时兜底。片源体检与分镜对用户隐身。

## 页面结构
- 左：原片播放器（点任意时间码跳秒）· 质检面板（只报问题）· 操作提示
- 右：场景流——按剧本真实 5 类信息渲染：
  场景卡（场景头+出场人物chips）→ 条目流按时间穿插三种行：
  【画面】▲行(881) / 台词行(854，角色红名+「中文」+英文小字) / 【音效】行(104，紫色)
- 右下：闸门条（审校进度 + 「审校完成→解锁②」硬闸门）

## 分镜墙（/fenjing）
- 入口：材料上传页「分镜」行 → 分镜抽帧完成后出现 `分镜墙` 按钮（或直达 `/fenjing?project=<id>`）
- 镜头卡平铺成墙（密度三档）：删单镜/单帧（单击首→Shift+单击尾 连选）；双向撤回（⌘Z / ⌘⇧Z）；悬停 ↑/↓ 合并相邻镜头；双击展开帧行，✂ 从该帧拆分
- **只有两个状态**：原始分镜（永不改动）+ 最新修订（改动即自动保存，落同目录 `keyframes_edited.json`，与抽取器产物同构）；`start_script` 取最新索引 → 下一次生成自动生效
- 顶栏「复原」＝回到原始分镜（当前修订改名归档 `分镜修订作废_*`，可找回）；重跑分镜抽帧＝天然重置（新索引 mtime 更新，打开墙时旧修订自动归档）

## 人工把控点
- 条目：悬停出 编辑/删除（删除可恢复）；台词改中文，画面/音效改描述
- 场景：审校此场（绿框+计数）；↻重生成（P1 先标记，P1.5 接单窗补跑）
- 搜索（台词/画面/角色）+ 筛选（仅台词/仅画面/仅音效/有改动）
- 闸门：未全审校点确认会二次询问；通过后②入口解锁
- 分镜墙：删片头/片尾/废镜头 + 合并/拆分镜头，改动即自动保存；不满意点「复原」回原始分镜

## 数据落盘（不动原剧本）
- projects/<id>/state/edits.json —— 修订覆盖层（按原文件行号 L 键）
- projects/<id>/state/review_state.json —— 场景审校/重生成标记 + 闸门
- projects/<id>/state/material.json、ocr_job.json、source_facts.json —— 材料与任务态（source_facts＝片源体检留档事实，chatcut execution_facts 同款）
- projects/<id>/素材/分镜/<片名>/keyframes_edited.json —— 分镜墙修订（同构、mtime 最新者优先；原始 keyframes_*.json 永不改动，放弃=改名归档为 分镜修订作废_*）
- 下游(②③)读取 studio 合并视图或原 marked + 覆盖层

## API
GET /api/script（合并视图） /media/movie（Range流）
POST /api/edit /api/scene_review /api/gate
GET /fenjing(墙页面) /api/fenjing_data(在用索引+修订态) /api/kf_img(取帧图)
POST /api/fenjing_save(墙自动保存写 keyframes_edited.json) /api/fenjing_reset(归档放弃，仅 API 兜底)
