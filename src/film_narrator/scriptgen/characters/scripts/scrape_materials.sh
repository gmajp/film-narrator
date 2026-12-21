#!/bin/zsh
# scrape_materials.sh — 共享、幂等的网站资料抓取。调用前需设 env: HERE W_ MOVIE [YEAR] [DIRECTOR] [PY] [CAST]
# 已有真料(>200字节)则跳过，单个失败写占位不致命。角色表管线与剧情管线都 source 它 → 先点谁谁抓，后者直接复用。
PY=${PY:-python3}
mkdir -p "$W_"
grab () {  # $1=输出文件 $2=占位文案；其余=抓取命令
  local out="$1" ph="$2"; shift 2
  if [ -s "$out" ] && [ "$(wc -c <"$out")" -gt 200 ]; then return 0; fi
  echo "--- 抓取：$ph"
  if "$@"; then :; else echo "$ph" > "$out"; fi
}
# 维基：先 6s 预检可达再抓，避免 SSL 干等
if [ ! -s $W_/wiki_v13.md ] || [ "$(wc -c <$W_/wiki_v13.md)" -le 200 ]; then
  if [ -n "${TAVILY_API_KEY:-}" ]; then
    $PY $HERE/02_抓取网站资料/fetch_wikipedia.py --query "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/wiki_v13.md --json-out $W_/wiki_v13.json || echo "（维基百科抓取失败）" > $W_/wiki_v13.md
  elif curl -s -o /dev/null --max-time 6 https://api.wikimedia.org/core/v1/wikipedia/zh/ 2>/dev/null; then
    $PY $HERE/02_抓取网站资料/fetch_wikipedia.py --query "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/wiki_v13.md --json-out $W_/wiki_v13.json || echo "（维基百科抓取失败，已跳过）" > $W_/wiki_v13.md
  else
    echo "（维基百科不可达且未配 Tavily，已跳过）" > $W_/wiki_v13.md
  fi
fi
grab $W_/baidu_v11.md  "（百度百科抓取失败/不可达，已跳过）"   $PY $HERE/02_抓取网站资料/fetch_baidu_baike.py --title "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/baidu_v11.md --json-out $W_/baidu_v11.json
grab $W_/maoyan_v11.md "（猫眼抓取失败/身份不符，已跳过）"       $PY $HERE/02_抓取网站资料/fetch_maoyan.py --query "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/maoyan_v11.md --json-out $W_/maoyan_v11.json
grab $W_/1905_v11.md   "（1905电影网抓取失败/不可达，已跳过）" $PY $HERE/02_抓取网站资料/fetch_1905_browser.py --query "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/1905_v11.md --json-out $W_/1905_v11.json
grab $W_/tmdb_v11.md   "（TMDB抓取失败/身份不符，已跳过）"       $PY $HERE/02_抓取网站资料/fetch_tmdb.py --query "$MOVIE" --year "$YEAR" --director "$DIRECTOR" --verify --output $W_/tmdb_v11.md --json-out $W_/tmdb_v11.json
echo "--- [资料] 抓取情况："
for _m in wiki_v13.md baidu_v11.md maoyan_v11.json 1905_v11.md tmdb_v11.md; do
  if [ -s "$W_/$_m" ]; then echo "     $_m  ($(wc -c <"$W_/$_m") 字节)"; else echo "     $_m  （缺/失败）"; fi
done
