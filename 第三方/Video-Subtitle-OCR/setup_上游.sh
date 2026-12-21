#!/usr/bin/env bash
# 为内置的上游 OCR 建独立 Python 3.12 venv 并装依赖。
# 为什么必须独立解释器：上游 app/main.py 里有
#   @app.get(..., response_model=InstallJobInfo | None)
#   crop_x: float | None = Form(None)
# 这类【运行时求值】的 3.10+ 语法，本项目的 3.9.6 无法导入它们。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROFILE="${1:-onnxruntime}"          # onnxruntime | paddle | easyocr

PYCAND=(python3.13 python3.12 python3.11 python3.10 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12)
PY=""
for c in "${PYCAND[@]}"; do
  if command -v "$c" >/dev/null 2>&1; then PY="$(command -v "$c")"; break; fi
done
[ -n "$PY" ] || { echo "❌ 找不到 Python ≥3.10。先装一个：brew install python@3.12"; exit 1; }
echo "使用解释器: $PY ($($PY -V 2>&1))"

[ -d "$HERE/.venv" ] || "$PY" -m venv "$HERE/.venv"
rm -f "$HERE/.venv/.ready"   # 重新安装期间不得被判为就绪
VP="$HERE/.venv/bin/python"
"$VP" -m pip install -q --upgrade pip >/dev/null 2>&1 || true

echo "→ 安装 core（fastapi/uvicorn/opencv/numpy/imageio-ffmpeg）"
"$VP" -m pip install -q -r "$HERE/requirements-core.txt"

echo "→ 安装引擎档：$PROFILE"
case "$PROFILE" in
  onnxruntime) "$VP" -m pip install -q -r "$HERE/requirements-onnxruntime.txt" ;;
  paddle)      "$VP" -m pip install -q -r "$HERE/requirements.txt" -r "$HERE/requirements-onnxruntime.txt" ;;
  easyocr)     "$VP" -m pip install -q -r "$HERE/requirements.txt" "$HERE/requirements-easyocr.txt" ;;
  *) echo "未知档位 $PROFILE（可选 onnxruntime|paddle|easyocr）"; exit 1 ;;
esac

echo "→ 自检"
"$VP" - <<'PY'
import importlib, os
os.chdir(os.path.dirname(os.path.abspath(__file__))) if '__file__' in dir() else None
mods = ["fastapi","uvicorn","cv2","numpy","rapidocr_onnxruntime","onnxruntime"]
ok=[]; miss=[]
for m in mods:
    (ok if importlib.util.find_spec(m) else miss).append(m)
print("  可导入:", ", ".join(ok) or "-")
print("  缺失  :", ", ".join(miss) or "-")
PY

"$VP" -c "import sys;sys.path.insert(0,'$HERE');from app.resource_planner import build_resource_plan;p=build_resource_plan();print('  上游核数规划: cpu=%d workers=%d cpu_threads=%s (来源 %s)'%(p.cpu_count,p.worker_count,p.cpu_threads,p.worker_source))"
touch "$HERE/.venv/.ready"   # 权威就绪标记：只有全部依赖装成功才算就绪
echo "✅ 完成。回到创作台即可，OCR 会自动走上游（无需重启服务）。"
