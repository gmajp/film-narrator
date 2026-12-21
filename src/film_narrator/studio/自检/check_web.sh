#!/usr/bin/env bash
# 前端自检：① 语法/结构 ② 服务与接口 ③ 真浏览器冒烟断言
# 任一阶段失败 → 退出码非 0。改完前端必须先跑绿再交付。
#   用法:  bash 创作台/自检/check_web.sh
#   可覆盖: HTML_DIR=<页面目录>  BASE=http://localhost:8800  PROJ=p004  SYNTAX_ONLY=1
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DIR="${HTML_DIR:-$(dirname "$HERE")}"
BASE="${BASE:-http://localhost:8800}"
PROJ="${PROJ:-p004}"
PAGES="${PAGES:-index.html step2.html step3.html upload.html projects.html fenjing.html}"
RED=$'\033[31m'; GRN=$'\033[32m'; YLW=$'\033[33m'; RST=$'\033[0m'
FAIL=0
echo "════ 前端自检  目录=$DIR  站点=$BASE  项目=$PROJ ════"

# ── ① 语法与结构（不需要服务在跑，正是今天两类事故的拦截点）────────────────
echo; echo "① 语法/结构"
# 0) 层叠护栏：控件层/主题层不得对 textarea 用 !important —— 本项目 textarea 全是内容编辑器，
#    被压一次字幕面板就只剩两行（261209 真踩过，故设为常驻检查）
for lay in 控件.css theme.css; do
  [ -f "$DIR/$lay" ] || continue
  if grep -qE "textarea[^{]*\{[^}]*!important" "$DIR/$lay"; then
    echo "  ${RED}✗ css $lay 对 textarea 用了 !important（会压扁内容编辑器）${RST}"; FAIL=1
  else echo "  ✓ css $lay 未干预 textarea"; fi
done
# 0) CSS 语法/结构护栏：
#    · `}` 后紧跟逗号 → 浏览器会静默丢掉后面整条规则（261209 真踩过：控件高度/字号一直没生效）
#    · 同一分组标记重复 → 说明拼接 CSS 时切错过位置
for lay in 控件.css theme.css; do
  [ -f "$DIR/$lay" ] || continue
  python3 "$HERE/cssguard.py" "$DIR/$lay" || FAIL=1
done
# 0) 跨页一致性：播放器读数格式 fmtF 必须在各页完全一致
#    （本次 ① 显示 .21、② 显示 .213 的根因就是重复代码各自漂移 + 服务端精度只给 2 位）
ff=$(for g in index.html step2.html; do
      python3 -c "
import re,sys
t=open(sys.argv[1],encoding='utf-8').read()
m=re.search(r'function fmtF\\(sec\\)\\{.*?return String\\(h\\).*?;\\}',t,re.S)
print((m.group(0) if m else 'MISSING:'+sys.argv[1]))
" "$DIR/$g" | md5 -q
    done | sort -u | wc -l | tr -d ' ')
if [ "$ff" != "1" ]; then echo "  ${RED}✗ fmtF 在 index.html / step2.html 不一致（时间戳格式会漂移）${RST}"; FAIL=1
else echo "  ✓ fmtF 跨页一致"; fi
# 0) 图标按钮可访问名（静态可查：图标态下没名字，读屏就只剩"按钮"）
python3 "$HERE/btnname.py" $DIR/index.html $DIR/step2.html $DIR/step3.html $DIR/upload.html $DIR/projects.html || FAIL=1
# 0) 服务端 Python 语法（改注入逻辑时最容易写出未闭合字符串，必须挡在交付前）
for py in studio_server.py ../src/film_narrator/narration/generate.py ../src/film_narrator/scriptgen/pipeline/generate_plot.py; do
  if [ -f "$py" ]; then
    if python3 -c "import ast,sys;ast.parse(open(sys.argv[1],encoding='utf-8').read())" "$py" 2>/tmp/_pyerr; then echo "  ✓ py ${py##*/}"
    else echo "  ${RED}✗ py ${py##*/}  $(head -2 /tmp/_pyerr|tail -1)${RST}"; FAIL=1; fi
  fi
done
python3 - "$DIR" $PAGES <<'PY' || FAIL=1
import re,sys,os,subprocess,tempfile,json
d=sys.argv[1]; pages=sys.argv[2:]
bad=0
for fn in pages:
    p=os.path.join(d,fn)
    if not os.path.isfile(p): print("  ⚠ %-14s 文件不存在"%fn); continue
    t=open(p,encoding="utf-8").read()
    # 1) 每个 <script> 块跑 node --check（丢 } / 行尾注释吞掉 }); 都在这一步暴露）
    js=[]
    for i,m in enumerate(re.finditer(r"<script[^>]*>(.*?)</script>",t,re.S)):
        src=m.group(1)
        if len(src.strip())<40: continue
        f=tempfile.NamedTemporaryFile("w",suffix=".js",delete=False,encoding="utf-8"); f.write(src); f.close()
        r=subprocess.run(["node","--check",f.name],capture_output=True,text=True); os.unlink(f.name)
        if r.returncode!=0:
            msg=[l.strip() for l in r.stderr.splitlines() if "Error" in l]
            ln=[l for l in r.stderr.splitlines() if re.search(r":\d+$",l.strip())]
            js.append("块%d %s%s"%(i,msg[0] if msg else "语法错误",(ln[0].strip() if ln else "")))
    # 2) <style> 括号平衡
    css=[]
    for i,m in enumerate(re.finditer(r"<style[^>]*>(.*?)</style>",t,re.S)):
        s=re.sub(r"/\*.*?\*/","",m.group(1),flags=re.S)
        if s.count("{")!=s.count("}"): css.append("块%d 花括号不平衡 %d{/%d}"%(i,s.count("{"),s.count("}")))
    # 3) 重复 id（前端靠 id 取元素，重复即静默错乱）
    # 只查纯字面 id：JS 拼接(id="+it.id+")与模板(id=\"${x}\") 都是运行时生成，同名合法
    ids=re.findall(r'\bid=(?:"([^"]*)"|\'([^\']*)\'|([A-Za-z_][\w-]*))',t)
    ids=[next((x for x in g if x), "") for g in ids]
    ids=[k for k in ids if re.fullmatch(r'[A-Za-z_][\w:.-]*', k)]
    dup=sorted({k for k in ids if ids.count(k)>1})
    # 3.5) 标记区 div 平衡：多/漏 </div> 会把右栏整块甩出容器（261211 真踩过：删卡片留多一个 </div>）
    divbal=[]
    bi=t.find("<body"); si=t.find("<script",bi) if bi>=0 else -1
    mk=t[bi:si] if (bi>=0 and si>bi) else (t[bi:] if bi>=0 else "")
    no,nc=len(re.findall(r"<div\b",mk)),len(re.findall(r"</div>",mk))
    if no!=nc: divbal.append("div不平衡 open%d/close%d"%(no,nc))
    # 4) 常见自伤：行尾 // 注释把同一行的收尾代码吃掉（今天就是这么坏的）
    trail=[]
    for n,l in enumerate(t.split("\n"),1):
        if "//" in l and re.search(r"\}\);?\s*//.*(\}\)\(\);|\};)\s*$",l): trail.append("行%d 注释后仍有代码"%n)
    ok = not (js or css or dup or trail or divbal)
    if not ok: bad=1
    info = ("  ".join(js+css+trail+divbal) + ("  重复id:"+",".join(dup[:6]) if dup else "")) if not ok else \
           ("%d script块/%d style块"%(len(re.findall(r'<script',t)),len(re.findall(r'<style',t))))
    print("  %s %-14s %s"%("✓" if ok else "✗", fn, info))
sys.exit(bad)
PY
[ "${SYNTAX_ONLY:-0}" = "1" ] && { echo; [ $FAIL -eq 0 ] && echo "${GRN}全部通过${RST}" || echo "${RED}有失败项${RST}"; exit $FAIL; }

# ── ② 服务与接口 ────────────────────────────────────────────────────────
echo; echo "② 服务与接口"
if ! curl -s -m 4 -o /dev/null "$BASE/"; then echo "  ${RED}✗ 服务未响应（${BASE}）——②③ 无法验证${RST}"; echo "    只想查语法：SYNTAX_ONLY=1 bash $0"; exit 1; fi
for path in "/?project=$PROJ" "/step2?project=$PROJ" "/step3?project=$PROJ" "/upload?project=$PROJ" "/fenjing?project=$PROJ"; do
  c=$(curl -s -m 8 -o /dev/null -w '%{http_code}' "$BASE$path"); [ "$c" = 200 ] && echo "  ${GRN}✓${RST} $path → 200" || { echo "  ${RED}✗ $path → $c${RST}"; FAIL=1; }
done
for api in "script" "scripts" "script_status" "gen_style" "gen_model" "gen_thinking" "material" "fenjing_data" "fenjing_status"; do
  c=$(curl -s -m 8 -o /dev/null -w '%{http_code}' "$BASE/api/$api?project=$PROJ"); [ "$c" = 200 ] && echo "  ${GRN}✓${RST} /api/$api → 200" || { echo "  ${RED}✗ /api/$api → $c${RST}"; FAIL=1; }
done

# ── ③ 真浏览器冒烟（headless Chrome + CDP：JS 异常＝失败，关键控件状态断言）──
# 按用户要求：真浏览器（CDP）阶段默认关闭，需要时 WITH_BROWSER=1 开启
if [ "${WITH_BROWSER:-0}" = "1" ]; then
echo; echo "③ 浏览器冒烟"
if node "$HERE/smoke.mjs" "$BASE" "$PROJ"; then :; else FAIL=1; fi
else
echo; echo "③ 浏览器冒烟  ${YLW}已跳过（WITH_BROWSER=1 可开启）${RST}"
fi

echo; if [ $FAIL -eq 0 ]; then echo "${GRN}════ 全部通过 ════${RST}"; else echo "${RED}════ 有失败项，别交付 ════${RST}"; fi
exit $FAIL
