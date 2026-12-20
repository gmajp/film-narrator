#!/bin/zsh
# 角色表管线（环节③a）——包内无输入栏：素材读全局 input/，产物写调用方指定的 OUT（默认 output/04_角色表/）
# 用法：cd 剧本生成/角色表 && export LLM_API_KEY=... TAVILY_API_KEY=... && zsh scripts/run_role_table_pipeline.sh [V标签] [模型]
set -e
HERE=$(dirname "$0")                     # 角色表/scripts
BASE=$(cd "$HERE/../.." && pwd)          # 剧本生成
PIPE_ROOT=$(cd "$BASE/.." && pwd)        # 视频转剧本
PY=${PY:-python3}   # 需 opencv/scenedetect 的环境请用 PY= 或 FILM_NARRATOR_PYTHON 指定
VV=${1:-v25}; MODEL=${2:-qwen-plus}
MOVIE=${MOVIE:?请先指定 MOVIE=片名（本管线为通用工具，不预设任何影片）}
YEAR=${YEAR:-}
DIRECTOR=${DIRECTOR:-}
IN=$PIPE_ROOT/input
CAST=${CAST:-$PIPE_ROOT/output/04_角色表/资料/名单/cast_v13}
W_=${W_:-$PIPE_ROOT/output/04_角色表/资料/网站资料}
GEN=${GEN:-$PIPE_ROOT/output/04_角色表/资料/生成}      # 中间件目录：web 传项目内路径，命令行直跑回落旧池
LOG=${LOG:-$PIPE_ROOT/output/04_角色表/资料/运行日志}
# 261209 两层目录：角色表是"项目产物"，写入目录由调用方(studio)用 OUT 指定（projects/<id>/产物/角色表）；
# 命令行直跑时仍回落旧 output/04_角色表/最终表，老用法不破。文件名一律带片名，池里也能一眼认归属。
OUT=${OUT:-$PIPE_ROOT/output/04_角色表/最终表}
SLUG=${SLUG:-${$(echo "$MOVIE" | sed 's#[^0-9A-Za-z一-龥]##g'):-table}}
TBL=role_table_${SLUG}_${VV}.md
TRANSCRIPT=${TRANSCRIPT:-}          # 不再兜底到任何台词本：studio 传空即不注入
export LLM_API_BASE=${LLM_API_BASE:-https://dashscope.aliyuncs.com/compatible-mode/v1}
export LLM_API_KEY=${LLM_API_KEY:-}
if [[ -z "$LLM_API_KEY" || -z "${TAVILY_API_KEY:-}" ]]; then
  read_secret() {
    PYTHONPATH="$BASE/../..:${PYTHONPATH:-}" "$PY" -c 'import sys; from film_narrator.core.secrets import key; print(key(*sys.argv[1:]))' "$@"
  }
  export LLM_API_KEY=${LLM_API_KEY:-$(read_secret LLM_API_KEY DASHSCOPE_API_KEY QWEN_API_KEY)}
  export TAVILY_API_KEY=${TAVILY_API_KEY:-$(read_secret TAVILY_API_KEY)}
fi
if [[ -z "${TAVILY_API_KEY//[[:space:]]/}" ]]; then echo "生成角色表需要 TAVILY_API_KEY" >&2; exit 1; fi
if [ -z "$LLM_API_KEY" ]; then echo "未找到大模型密钥：请设 LLM_API_KEY 或在 config.toml 的 [providers.dashscope] 填 api_key" >&2; exit 1; fi
# 角色表固定是 12 列表格任务：关掉大模型思考，避免思考吃满输出预算导致"空表/超时"（261214）
export LLM_DISABLE_THINKING=${LLM_DISABLE_THINKING:-1}
echo "=== 角色表 $VV（$MODEL）start $(date '+%F %T') ==="; t0=$(date +%s)
mkdir -p "$W_" "$(dirname "$CAST")" "$GEN" "$OUT" "$LOG"
# [1] 权威名单 = studio 依 web 当前“角色名单”文件写入的 $CAST.*（有=用它；无=不带名单，纯资料生成）。
#     管线本身不再自行 extract_cast 定名单（避免 stale/重复；名单以 web 为准）。
# [2] 网站资料：全部主动抓取（维基/百度/猫眼/1905/TMDB）；已有真料(>200字节)才跳过，单个失败写占位不致命
. "$HERE/scrape_materials.sh"
t1=$(date +%s); echo "--- [1-2 资料] $((t1-t0))s"
# [3] 全部材料直接交给大模型：不建 python 名单、不用骨架；片尾OCR种子(若有)与各站资料都作 --extra 喂入
GARGS=(--model $MODEL --prompt-template $HERE/../prompts/character_table_prompt.md)
if [ -n "${TRANSCRIPT:-}" ] && [ -s "${TRANSCRIPT:-}" ]; then GARGS+=(--transcript $TRANSCRIPT); else GARGS+=(--no-transcript); fi
# 全部走 --extra 统一注入（v18 模板无 {{维基百科资料}}/{{百度百科资料}} 占位符，走 --wikipedia/--baidu 会被静默丢弃）
[ -s $W_/wiki_v13.md ]  && GARGS+=(--extra $W_/wiki_v13.md)
[ -s $W_/baidu_v11.md ] && GARGS+=(--extra $W_/baidu_v11.md)   # 百度整篇正文＝性格/弧光取证源
# 名单主干：程序从「片尾种子＋猫眼json」定名单（＋1905 做拉丁↔中文译名桥）
#   → 模型不再决定有哪些行，只填单元格；同一 json 供后处理逐行锁定
ROSTER=""
if $PY $HERE/03_生成/build_roster.py --maoyan-json $W_/maoyan_v11.json --seed-json $CAST.json \
     --alias-json $W_/1905_v11.json --out-md $GEN/roster_${VV}.md --out-json $GEN/roster_${VV}.json ; then
  [ -s $GEN/roster_${VV}.md ] && GARGS+=(--extra $GEN/roster_${VV}.md) && ROSTER=$GEN/roster_${VV}.json
else
  echo "（名单主干生成失败：猫眼json缺/空 → 本轮不锁名单，交由模型整理）"
fi
[ -s $CAST.txt ] && GARGS+=(--extra $CAST.txt)
# 猫眼＝唯一有名单权的抓取源 → 喂 json：person/kind/role 字段化，
# "role 非空即为角色名"不再纠结"这算不算职务描述"（json 缺才回退 md）
if [ -s $W_/maoyan_v11.json ]; then GARGS+=(--extra $W_/maoyan_v11.json)
else GARGS+=(--extra $W_/maoyan_v11.md); fi
# 维基/1905/百度/TMDB 只有回填权 → 喂 md（md 比 json 多 剧情简介 与 人名外文括注；缺则回退 json）
for x in $W_/1905_v11.md $W_/tmdb_v11.md; do
  if [ -s "$x" ]; then GARGS+=(--extra "$x"); else
    j="${x%.md}.json"; [ -s "$j" ] && GARGS+=(--extra "$j")
  fi
done
[ -s $GEN/roster_${VV}.json ] && GARGS+=(--roster-json $GEN/roster_${VV}.json)   # 剧情事件卡：程序把资料「角色介绍」逐角色经历钉进「参与事件/经历」列
GARGS+=(--movie "$MOVIE" --output $GEN/role_table_${VV}_raw.md --raw-output $GEN/role_table_${VV}_response.json --disable-web)
$PY $HERE/03_生成/generate_character_table.py "${GARGS[@]}"
# [4] 先用程序名单锁死行结构/演员/角色名，再做纯格式归一（列数/译名一致）
ROSTER=${ROSTER:-$GEN/roster_${VV}.json}
if [ -s "$ROSTER" ]; then
  if $PY $HERE/04_后处理/lock_roster.py --roster "$ROSTER" \
       --raw $GEN/role_table_${VV}_raw.md --out $GEN/role_table_${VV}_locked.md ; then
    SRC_TABLE=$GEN/role_table_${VV}_locked.md
  else
    echo "（名单锁定失败 → 退回模型原始输出做归一）"
    SRC_TABLE=$GEN/role_table_${VV}_raw.md
  fi
else
  SRC_TABLE=$GEN/role_table_${VV}_raw.md
fi
NARGS=(--table $SRC_TABLE --out $OUT/$TBL)
[ -s $CAST.json ] && NARGS+=(--cast-json $CAST.json)
$PY $HERE/04_后处理/normalize_role_table.py "${NARGS[@]}"
t2=$(date +%s); echo "--- [3-4 生成/归一] $((t2-t1))s"
t2b=$(date +%s); echo "=== 完成 总耗时 $((t2b-t0))s → $OUT/$TBL ==="
