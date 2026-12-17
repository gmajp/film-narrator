#!/usr/bin/env bash
# 百度短文本合成 试听脚本
# 用法: ./tools/试听_百度TTS.sh <API_KEY> <SECRET_KEY> [输出目录]
set -u
API_KEY="${1:-}"; SECRET_KEY="${2:-}"; OUT="${3:-/tmp/baidu_tts}"
if [ -z "$API_KEY" ] || [ -z "$SECRET_KEY" ]; then echo "用法: $0 <API_KEY> <SECRET_KEY> [输出目录]"; exit 1; fi
mkdir -p "$OUT"

# 1) 换 access_token
RESP="$(curl -s "https://aip.baidubce.com/oauth/2.0/token?grant_type=client_credentials&client_id=${API_KEY}&client_secret=${SECRET_KEY}")"
TOK="$(printf '%s' "$RESP" | python3 -c 'import sys,json;d=json.load(sys.stdin);print(d.get("access_token",""))' 2>/dev/null)"
if [ -z "$TOK" ]; then echo "换取 access_token 失败: $RESP"; exit 1; fi
echo "access_token=${TOK:0:12}...(len=${#TOK})"

# 2) 音色 (名称:per)。阿龙/度书宁若账号未开通会报错,脚本会打印错误并跳过。
TEX=$(python3 -c "import urllib.parse;print(urllib.parse.quote('大家好,这是百度语音合成的试听。今天的天气不错,我们一起去公园散步吧。'))")
for item in "度怀安:4195" "度涵竹:4189" "度沁遥:4197" "阿龙:4286" "度书宁:SKIP"; do
  name="${item%%:*}"; per="${item##*:}"
  if [ "$per" = "SKIP" ]; then echo "[$name] 跳过: 公开音色列表无 per,需提供具体ID或确认账号已开通"; continue; fi
  code=$(curl -s -o "${OUT}/${name}_${per}.mp3" -w "%{http_code} %{size_download}" \
    "https://tsn.baidu.com/text2audio?tex=${TEX}&tok=${TOK}&cuid=preview&ctp=1&lan=zh&spd=5&pit=5&vol=5&per=${per}&aue=3")
  if head -c 60 "${OUT}/${name}_${per}.mp3" | grep -q "err_no"; then
    echo "[$name per=$per] ERROR: $(cat "${OUT}/${name}_${per}.mp3")"; rm -f "${OUT}/${name}_${per}.mp3"
  else
    echo "[$name per=$per] OK  http/size=$code -> ${OUT}/${name}_${per}.mp3"
  fi
done
echo "输出目录: $OUT"
