#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe_moderation.py — 输入侧内容风控（绿网）应对：定位被拒关键帧 → blocked.json → 只重跑命中窗。

背景（261212）：qwen-omni 走百炼时，输入图片在进入模型推理【之前】被绿网判为疑似违规即整请求拒收
      HTTP 400 / code=data_inspection_failed / "Input image data may contain inappropriate content"。
      一窗打包 160~170 帧，任一帧命中就丢整窗（p006《刻在你心底的名字》W06/W07 即此，15:06~20:45 浴室/淋浴戏）。
      本工具把"整窗损失"降成"逐帧损失"。

判定与成本口径：
      · 审核发生在推理前 → 是否开思考【不影响判定】，只影响烧多少 token；本工具固定不开思考、max_tokens=8、非流式、不发音频。
      · 探针必须与生产同 endpoint、同 model（护栏"按模型自动匹配"，换 model＝换审核策略），否则判定不可迁移。
      · message 里的 text part 是协议必需的中性占位串（纯图请求不规范），与内容测试无关。

流程（镜级粗筛 → 命中镜内逐帧；成本最省且帧级精确）：
      ① 粗筛：--group-by shot 时以切窗清单里的镜头为一组（W06=24 镜 / W07=12 镜）
      ② 下钻：命中镜内【一帧一请求】。镜内帧数小，逐帧比二分更省：n=9 全脏 → 逐帧 9 请求/9 次图发送，二分 15 请求/~36 次
      ③ 整窗终判交给生产调用：逐帧都 200 推不出整窗 200（绿网非确定、可能与同批帧数相关），
         但生产调用本来就要跑、跑通即终判 → 默认 --rounds 1、--verify 不开（预检≈50k 图 token 只换个提前失败信号）
      ④ 第二轮定位由生产结果驱动：生产重跑该窗仍 400 → 再跑一次本脚本（**不加 --resume**），
         镜级组测优先、命中镜才逐帧，专抓"单帧都过、凑在一起过阈值"的帧；镜组全过则报"图侧已穷尽"

安全阀：
      · 三态：200→pass ／ 400 且含 data_inspection_failed（或 inappropriate content）→block ／
        429·5xx·其它 400→unknown（退避重探，仍 unknown 一律【保留】该帧，宁留不误删）
      · 单窗剔除比例 > --max-drop-ratio（默认 0.5）→ 停手报告"整段命中，逐帧等于删戏"，指向工单加白名单/换后端
      · 每次探测都记 http / request_id / 耗时 → 提工单材料现成
      · 只写 blocked.json + blocked_frames.md，【不动】keyframes_edited.json、【不重切窗】、【不影响别的窗】

用法：
      export SCRIPT_API_KEY=sk-...      # 或写进 ~/.codex/secrets.env（走 keysrc 统一读取）
      python3 probe_moderation.py --run ../../../projects/p006/产物/剧本/run_web_261211_221522 \
              --scene-ids W06,W07 --dry-run          # 零网络看计划
      python3 probe_moderation.py --run <run目录> --scene-ids W06,W07
      # 照常点"生成剧本"：只补缺窗，single_pass_plot.py 自动读 raw_plot/blocked.json 剔帧
      # 该窗仍 400 → 再跑一次本脚本（不加 --resume）更新 blocked 后重跑；镜组全过＝图侧已穷尽
"""
import argparse, base64, json, os, random, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

try:
    import requests
except ImportError:
    sys.exit("需要 requests：python3 -m pip install requests")

ROOT = next(_a for _a in [Path(__file__).resolve(), *Path(__file__).resolve().parents] if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir())   # 仓库根（keysrc 在这）
BLOCK_MARK = ("data_inspection_failed", "DataInspectionFailed", "inappropriate content")
RETRYABLE_HTTP = (408, 409, 429, 500, 502, 503, 504)
PROBE_TEXT = "回复OK"                                 # 中性占位文本，纯图请求在多数网关不规范


# ────────────────────────── 取数与密钥 ──────────────────────────
def resolve_key(names):
    for n in names:
        v = os.environ.get(n)
        if v:
            return v.strip()
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from keysrc import key               # 环境变量 → ~/.codex/secrets.env
        v = key(*names)
        if v:
            return str(v).strip()
    except Exception:
        pass
    return ""


def auto_keyframes_dir(run_dir):
    """run 目录 projects/<id>/产物/剧本/run_* → 素材/分镜/<片名>/keyframes（mtime 最新者优先）。"""
    for up in (2, 3, 4):
        try:
            proj = run_dir.parents[up]
        except IndexError:
            break
        base = proj / "素材" / "分镜"
        if base.is_dir():
            cand = sorted(base.glob("*/keyframes"), key=lambda p: p.stat().st_mtime, reverse=True)
            if cand:
                return cand[0]
    return None


def load_windows(scenes_path, kf_root, scene_ids):
    segs = json.loads(Path(scenes_path).read_text(encoding="utf-8"))
    segs = segs.get("sceneSegments") or segs.get("scenes") or []
    want = [x.strip() for x in scene_ids.split(",") if x.strip()] if scene_ids else None
    out = []
    for i, sc in enumerate(segs):
        sid = sc.get("sceneId") or "W%02d" % (i + 1)
        if want and sid not in want:
            continue
        shots = []
        for sh in sc.get("shots") or []:
            files = [f for f in (sh.get("frameFiles") or []) if (kf_root / f).exists()]
            if files:
                shots.append({"shotId": sh.get("shotId") or len(shots) + 1,
                              "start": float(sh.get("startSeconds") or 0),
                              "end": float(sh.get("endSeconds") or 0), "files": files})
        out.append({"sid": sid, "start": float(sc.get("startSeconds") or 0),
                    "end": float(sc.get("endSeconds") or 0), "shots": shots,
                    "frames": [f for s in shots for f in s["files"]]})
    if want:
        miss = set(want) - {w["sid"] for w in out}
        if miss:
            sys.exit("[停止] 切窗清单里找不到这些窗：%s" % sorted(miss))
    return out


SV_RANK = {"pass": 0, "unknown": 1, "block": 2}


def put_sv(sv, shot, verdict, sid, n, res=None):
    """记镜级结论；同一镜跨窗取最严重的一档（block > unknown > pass）。"""
    if shot is None:
        return
    k = str(shot); old = sv.get(k)
    if old and SV_RANK.get(old.get("group"), 0) >= SV_RANK.get(verdict, 0):
        if sid not in old.setdefault("win", []):
            old["win"].append(sid)
        return
    new = dict(old or {}); new.update({"group": verdict, "frames": n, "ts": datetime.now().strftime("%y%m%d_%H%M")})
    if res:
        new["http"] = res.get("http"); new["rid"] = res.get("request_id")
    new["win"] = list(old.get("win") if old and old.get("win") else [])
    if sid not in new["win"]:
        new["win"].append(sid)
    new.setdefault("drilled", False)
    sv[k] = new


def t_of(fname):
    """帧名 keyframe_0789_t_0000906144ms.jpg → 片内秒。"""
    try:
        return int(fname.split("_t_")[1].split("ms")[0]) / 1000.0
    except Exception:
        return -1.0


# ────────────────────────── 送审探针 ──────────────────────────
def img_part(path, max_pixels=0):
    b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    p = {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
    if max_pixels:
        p["max_pixels"] = int(max_pixels)          # 必须放 content part 顶层（生产同款口径）
    return p


def needs_stream(txt):
    t = (txt or "").lower()
    return ("stream" in t and any(k in t for k in ("only support", "must be", "required", "unsupported"))) \
        or ("非流式" in (txt or "")) or ("必须使用流式" in (txt or ""))


def thinking_param_reject(txt):
    t = (txt or "").lower()
    return "enable_thinking" in t and any(k in t for k in ("not support", "unsupported", "invalid", "only support stream"))


class Prober:
    def __init__(self, api, key, model, kf_root, max_pixels=0, tries=3, quiet=False, stream="auto", max_tokens=8):
        self.api, self.key, self.model = api, key, model
        self.kf, self.max_pixels, self.tries, self.quiet = Path(kf_root), max_pixels, tries, quiet
        self.stream, self.max_tokens = stream, max_tokens
        self.use_stream, self.stream_ok = (stream == "on"), ""
        self.hdr = {"Authorization": f"Bearer {key}"}
        self.n_calls, self.n_bytes = 0, 0

    def _post(self, body):
        """发一次探测。流式时把 SSE 读成一段文本（只回几个 token，量很小），错误块也在其中。"""
        rid = ""
        if not self.use_stream:
            r = requests.post(self.api, headers=self.hdr, json=body, timeout=(20, 120))
            rid = r.headers.get("x-request-id") or r.headers.get("X-DashScope-Request-Id") or ""
            txt = r.text or ""
            if not rid:
                try:
                    jj = r.json() or {}
                    rid = (jj.get("error") or {}).get("id") or jj.get("id") or ""
                except Exception:
                    rid = ""
            return r.status_code, str(txt)[:4000], str(rid)[:64]
        acc = []
        r = requests.post(self.api, headers=self.hdr, json=body, timeout=(20, 120), stream=True)
        try:
            rid = r.headers.get("x-request-id") or r.headers.get("X-DashScope-Request-Id") or ""
            if r.status_code != 200:
                return r.status_code, (r.text or "")[:4000], str(rid)[:64]
            for ln in r.iter_lines(decode_unicode=True):
                if not ln:
                    continue
                acc.append(ln[:600])
                if len(acc) > 400 or "[DONE]" in ln:
                    break
        finally:
            try:
                r.close()
            except Exception:
                pass
        return 200, "\n".join(acc)[:4000], str(rid)[:64]

    def probe(self, files, label=""):
        paths = [(Path(f) if Path(f).is_absolute() else self.kf / f) for f in files]
        paths = [q for q in paths if q.exists()]
        if not paths:
            return {"verdict": "unknown", "http": 0, "msg": "无图", "request_id": "", "ms": 0, "label": label, "n": 0}
        self.n_calls += 1
        self.n_bytes += sum(q.stat().st_size for q in paths)
        content = [{"type": "text", "text": PROBE_TEXT}] + [img_part(q, self.max_pixels) for q in paths]
        base = {"model": self.model, "messages": [{"role": "user", "content": content}],
                "max_tokens": self.max_tokens, "temperature": 0}
        last = {"verdict": "unknown", "http": 0, "msg": "未发起", "request_id": "", "ms": 0}
        seq = [("off", False), ("off", None), ("on", False), ("on", None)]   # 形态依次退化
        if self.stream == "on":
            seq = [x for x in seq if x[0] == "on"]
        elif self.stream == "off":
            seq = [x for x in seq if x[0] == "off"]
        for stm, think in seq:
            self.use_stream = (stm == "on")
            body = dict(base, stream=self.use_stream)
            if think is False:
                body["enable_thinking"] = False
            for k in range(self.tries):
                t0 = time.time()
                try:
                    code, txt, rid = self._post(body)
                except Exception as exc:                        # 网络层失败 ≠ 内容违规
                    last = {"verdict": "unknown", "http": 0, "msg": str(exc)[:160], "request_id": "",
                            "ms": int((time.time() - t0) * 1000)}
                    time.sleep(min(2 ** k * 3, 30) + random.random()); continue
                ms = int((time.time() - t0) * 1000)
                if code == 200:
                    if any(m in txt for m in BLOCK_MARK):       # 200 里塞错误块（流式常见形态）
                        last = {"verdict": "block", "http": 200, "msg": txt[:200], "request_id": rid, "ms": ms}
                    else:
                        last = {"verdict": "pass", "http": 200, "msg": "", "request_id": rid, "ms": ms}
                    break
                if code == 400 and any(m in txt for m in BLOCK_MARK):
                    last = {"verdict": "block", "http": 400, "msg": txt[:200], "request_id": rid, "ms": ms}
                    break
                if code == 400 and needs_stream(txt):           # 端点要求流式 → 换形态，不作判定
                    last = {"verdict": "unknown", "http": 400, "msg": "需流式→已切换" if stm == "off" else txt[:140],
                            "request_id": rid, "ms": ms}
                    break
                if code == 400 and thinking_param_reject(txt):  # 参数不被接受 → 换写法，不作判定
                    last = {"verdict": "unknown", "http": 400, "msg": "参数退化:" + txt[:120], "request_id": rid, "ms": ms}
                    break
                if code in RETRYABLE_HTTP:
                    last = {"verdict": "unknown", "http": code, "msg": txt[:160], "request_id": rid, "ms": ms}
                    time.sleep(min(2 ** k * 5, 60) + random.random()); continue
                last = {"verdict": "unknown", "http": code, "msg": txt[:200], "request_id": rid, "ms": ms}  # 其它 4xx：绝不判违规
                break
            if last["verdict"] in ("pass", "block"):
                self.stream_ok = stm
                if not self.quiet:
                    print(f"      {'✓' if last['verdict'] == 'pass' else '✗'} {label}×{len(paths)} {last['ms']}ms [{stm}]", flush=True)
                return dict(last, label=label, n=len(paths))
        return dict(last, label=label, n=len(paths))


def main():
    ap = argparse.ArgumentParser(description="输入侧内容风控：镜级粗筛＋逐帧下钻定位被拒关键帧（不重切窗）")
    ap.add_argument("--run", default="", help="run 目录（自动找 window_segments.json / raw_plot/blocked.json / 关键帧目录）")
    ap.add_argument("--scenes", default="", help="切窗清单（留空＝<run>/window_segments.json）")
    ap.add_argument("--keyframes", default="", help="关键帧目录（留空＝自动找 素材/分镜/*/keyframes）")
    ap.add_argument("--scene-ids", default="", help="要探的窗，逗号分隔（留空＝全部）")
    ap.add_argument("--out", default="", help="blocked.json 输出（留空＝<run>/raw_plot/blocked.json）")
    ap.add_argument("--model", default=os.environ.get("SP_PROBE_MODEL") or os.environ.get("SP_MODEL", "qwen3.8-omni-flash"),
                    help="必须与生产同 model")
    ap.add_argument("--api-base", default=os.environ.get("SP_API_BASE", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
    ap.add_argument("--api-key-env", default="SCRIPT_API_KEY,QWEN_API_KEY,DASHSCOPE_API_KEY,LLM_API_KEY")
    ap.add_argument("--max-pixels", type=int, default=int(os.environ.get("SP_MAX_PIXELS", "0")))
    ap.add_argument("--stream", choices=("auto", "on", "off"), default="auto",
                    help="auto=先非流式，端点要求流式则自动切流式（omni 系常要求 stream=true）")
    ap.add_argument("--group-by", choices=("shot", "fixed"), default="shot", help="粗筛分组：shot=按镜头（结果可映射成分镜墙删镜）")
    ap.add_argument("--group-size", type=int, default=40, help="--group-by fixed 时的每组帧数")
    ap.add_argument("--concurrency", type=int, default=6)
    ap.add_argument("--tries", type=int, default=3, help="单请求内 unknown 的退避重探次数")
    ap.add_argument("--rounds", type=int, default=1,
                    help="脚本内轮数，默认 1 遍到底。第二轮定位请由『生产重跑仍 400』触发后重跑本脚本，且【不要加 --resume】——否则上轮判干净的帧会被全跳过，等于没测")
    ap.add_argument("--verify", action="store_true",
                    help="探完再发一次整窗组测预检。默认不开：生产调用本身就是整窗终判且本来就要跑，预检只是多花 ~50k 图 token/十几秒换一个提前的失败信号")
    ap.add_argument("--max-drop-ratio", type=float, default=0.5, help="单窗剔除比例超此值即停手")
    ap.add_argument("--only-shots", default="", help="只探这些 shotId（调试）")
    ap.add_argument("--limit-shots", type=int, default=0, help="只探前 N 组（冒烟）")
    ap.add_argument("--resume", action="store_true", help="读已有 blocked.json：已判干净的帧不再重探（省第二轮成本）")
    ap.add_argument("--no-persist", dest="persist", action="store_false",
                    help="不写进分镜目录的 frame_blocklist.json（默认写：分镜墙立刻显示标记、后续每个 run 都沿用）")
    ap.add_argument("--prune-probe", action="store_true",
                    help="清理：删掉上次 probe 标的、这次没命中的帧（人工 manual 标记永远保留）")
    ap.add_argument("--dry-run", action="store_true", help="零网络：只打印计划")
    a = ap.parse_args()

    run_dir = Path(a.run).expanduser().resolve() if a.run else None
    scenes = Path(a.scenes) if a.scenes else (run_dir / "window_segments.json" if run_dir else None)
    if not scenes or not scenes.is_file():
        sys.exit("[停止] 缺切窗清单：给 --scenes 或 --run")
    kf = Path(a.keyframes) if a.keyframes else (auto_keyframes_dir(run_dir) if run_dir else None)
    if not kf or not Path(kf).is_dir():
        sys.exit("[停止] 缺关键帧目录：给 --keyframes（projects/<id>/素材/分镜/<片名>/keyframes）")
    out = Path(a.out) if a.out else ((run_dir / "raw_plot" / "blocked.json") if run_dir else Path("blocked.json"))

    wins = load_windows(scenes, Path(kf), a.scene_ids)
    total = sum(len(w["frames"]) for w in wins)
    print(f"[计划] 窗 {len(wins)} 个｜帧 {total} 张｜粗筛 {a.group_by}"
          + (f"(每组≤{a.group_size})" if a.group_by == "fixed" else "")
          + f"｜命中镜逐帧｜model={a.model}\n       kf={kf}\n       out={out}")
    for w in wins:
        print(f"  {w['sid']}: {w['start']:.1f}~{w['end']:.1f}s  镜 {len(w['shots'])} 个｜帧 {len(w['frames'])} 张")
    if a.dry_run:
        n_g = sum(len(w["shots"]) for w in wins) if a.group_by == "shot" else \
            sum((len(w["frames"]) + a.group_size - 1) // a.group_size for w in wins)
        print(f"[干跑] 预计请求数 ≈ 粗筛 {n_g} + 命中镜逐帧（经验 2~6 镜 ×6~15 帧 ≈ 20~90）"
              + (f" + 整窗终判 {len(wins)}" if a.verify else "") + "；未发起任何网络请求。")
        return

    key = resolve_key([x.strip() for x in a.api_key_env.split(",") if x.strip()])
    if not key:
        sys.exit("[停止] 取不到密钥（试过的名字：%s）" % a.api_key_env)
    pb = Prober(a.api_base.rstrip("/") + "/chat/completions", key, a.model, kf, a.max_pixels, a.tries,
                stream=a.stream)

    blocked, unknown, clean, probes, resume_clean = set(), set(), set(), [], set()
    sv = {}          # 镜级结论 {"group","win","frames","http","rid","drilled","blocked","ghost","ts"}
    ev = {}          # 帧级【被拒】证据 {frame:{"src","http","rid","win","shot","ts"}}
    cl = {}          # 帧级【已验通过】证据 {frame:{"via":"group|frame","http","rid","win","shot","ts"}}
    uk = {}          # 帧级【未判定】证据 {frame:{"http","msg","rid","win","shot","ts"}}
    winmeta = {}     # 窗级结论 {sid:{"blocked","total","verify":{...},"ts"}}
    if a.resume and out.exists():
        try:
            old = json.loads(out.read_text(encoding="utf-8"))
            blocked |= set(old.get("blocked", []))
            clean = set(old.get("clean_frames", []))
            resume_clean = set(clean)
            for _k, _v in (old.get("shot_verdicts") or {}).items():      # 镜级结论也沿用，免得 --resume 少报被拒镜
                put_sv(sv, _k, _v.get("group", "unknown"), _v.get("win", ["?"])[0] if _v.get("win") else "?", _v.get("frames", 0))
            print(f"[resume] 沿用上次：黑名单 {len(blocked)} 帧｜已判干净 {len(clean)} 帧（仅第 1 轮跳过）")
        except Exception as exc:
            print(f"[resume] 旧档读失败，忽略：{exc}")

    def rec(res, kind, sid, shot=None):
        probes.append(dict(res, kind=kind, window=sid, shot=shot))
        mark = {"pass": "✓", "block": "✗", "unknown": "!"}.get(res["verdict"], "?")
        scope = f"{sid}/镜{shot}" if shot is not None else sid
        print(f"  {mark} {kind:6s} {scope:16s} n={res['n']:3d} http={res['http']} {res['ms']}ms "
              f"rid={str(res['request_id'])[:16]}"
              + (f"  {res['msg'][:64]}" if res["verdict"] == "unknown" else ""), flush=True)
        return res

    def groups_of(w, cset):
        if a.group_by == "shot":
            gs = [{"shotId": s["shotId"], "files": [f for f in s["files"] if f in cset]} for s in w["shots"]]
        else:
            fl = [f for f in w["frames"] if f in cset]
            gs = [{"shotId": None, "files": fl[i:i + a.group_size]} for i in range(0, len(fl), a.group_size)]
        gs = [g for g in gs if g["files"]]
        if a.only_shots:
            keep = {int(x) for x in a.only_shots.split(",") if x.strip().isdigit()}
            gs = [g for g in gs if g["shotId"] in keep]
        return gs[:a.limit_shots] if a.limit_shots else gs

    stop_all = False
    for rnd in range(1, a.rounds + 1):
        print(f"\n════ 第 {rnd} 轮 ════")
        new_block = 0
        for w in wins:
            if stop_all:
                break
            # 第 1 轮可用 --resume 跳过上次已判干净的帧；第 2 轮一律重探全部未删帧（绿网非确定、组合效应）
            cset = {f for f in w["frames"] if f not in blocked and not (rnd == 1 and f in resume_clean)}
            if not cset:
                print(f"  [{w['sid']}] 无待判帧，跳过")
                continue
            gs = groups_of(w, cset)
            if not gs:
                continue
            print(f"  [{w['sid']}] 粗筛 {len(gs)} 组（{len(cset)} 帧待判）")
            with ThreadPoolExecutor(max_workers=a.concurrency) as ex:
                r1 = [rec(r, "shot", w["sid"], g["shotId"]) for r, g in
                      zip(ex.map(lambda g: pb.probe(g["files"], "镜"), gs), gs)]
            hit = [g for g, r in zip(gs, r1) if r["verdict"] == "block"]
            unk = [g for g, r in zip(gs, r1) if r["verdict"] == "unknown"]
            for g, r in zip(gs, r1):
                put_sv(sv, g["shotId"], r["verdict"], w["sid"], len(g["files"]), r)
                if r["verdict"] == "pass":
                    clean |= set(g["files"])
                    for _f in g["files"]:
                        cl[_f] = {"via": "group", "http": r["http"], "rid": r["request_id"], "win": w["sid"],
                                  "shot": g["shotId"], "ts": datetime.now().strftime("%y%m%d_%H%M")}
            if unk:
                print(f"  [{w['sid']}] ⚠ {len(unk)} 组 unknown（不是违规，未删帧）→ 一并逐帧复探")
                hit += [g for g in unk if g not in hit]
            per = [(g["shotId"], f) for g in hit for f in g["files"]]
            if per:
                print(f"  [{w['sid']}] 逐帧下钻 {len(per)} 帧")
                with ThreadPoolExecutor(max_workers=a.concurrency) as ex:
                    r2 = [rec(r, "frame", w["sid"], sh) for r, (sh, f) in
                          zip(ex.map(lambda t: pb.probe([t[1]], "帧"), per), per)]
                for (sh, f), r in zip(per, r2):
                    _ts = datetime.now().strftime("%y%m%d_%H%M")
                    if r["verdict"] == "block":
                        blocked.add(f); clean.discard(f); new_block += 1; cl.pop(f, None); uk.pop(f, None)
                        ev[f] = {"src": "probe", "http": r["http"], "rid": r["request_id"],
                                 "win": w["sid"], "shot": sh, "ts": _ts}
                    elif r["verdict"] == "unknown":
                        unknown.add(f)
                        uk[f] = {"http": r["http"], "msg": (r.get("msg") or "")[:120], "rid": r["request_id"],
                                 "win": w["sid"], "shot": sh, "ts": _ts}
                    else:
                        clean.add(f); uk.pop(f, None)
                        cl[f] = {"via": "frame", "http": r["http"], "rid": r["request_id"],
                                 "win": w["sid"], "shot": sh, "ts": _ts}
                for _k in {g["shotId"] for g in hit if g["shotId"] is not None}:
                    if str(_k) in sv:
                        sv[str(_k)]["drilled"] = True
            nblk = len([f for f in blocked if f in set(w["frames"])])
            winmeta[w["sid"]] = {"blocked": nblk, "total": len(w["frames"]),
                                 "verify": (w.get("_verify") or {"verdict": "未测"}), "ts": datetime.now().strftime("%y%m%d_%H%M")}
            ratio = nblk / max(1, len(w["frames"]))
            print(f"  [{w['sid']}] 黑名单 {nblk}/{len(w['frames'])} 帧（{ratio:.0%}）")
            if ratio > a.max_drop_ratio:
                print(f"  [{w['sid']}] ✋ 超阈值 {a.max_drop_ratio:.0%}：整段命中，逐帧剔除等于删戏 → 停手。"
                      f"请走工单加白名单或换后端（request_id 已存 {out.name}）。")
                stop_all = True
                continue
            if a.verify:
                rest = [f for f in w["frames"] if f not in blocked]
                if rest:
                    v = rec(pb.probe(rest, "窗"), "verify", w["sid"])
                    w["_verify"] = v
                    if v["verdict"] == "block" and rnd < a.rounds:
                        print(f"  [{w['sid']}] 整窗终判仍被拒 → 下一轮再判剩余帧（绿网非确定/组合效应）")
        if new_block == 0 and all(w.get("_verify", {}).get("verdict") != "block" for w in wins):
            break

    blocked_s = sorted(blocked)
    for _k in sv:
        _nb = len([1 for f in blocked_s if str((ev.get(f) or {}).get("shot")) == str(_k)])
        sv[_k]["blocked"] = _nb
        if sv[_k].get("group") == "block":
            sv[_k]["ghost"] = bool(sv[_k].get("drilled")) and not _nb     # 组拒·逐帧全过＝删不动
    doc = {"generated": datetime.now().isoformat(timespec="seconds"),
           "model": a.model, "api_base": a.api_base, "windows": [w["sid"] for w in wins],
           "blocked": blocked_s, "unknown_kept": sorted(unknown), "clean_frames": sorted(clean),
           "frame_evidence": ev, "cleared_evidence": cl, "unknown_evidence": uk,
           "shot_verdicts": sv, "windows": winmeta,
           "per_window": {w["sid"]: {"start": round(w["start"], 1), "end": round(w["end"], 1),
                                     "frames_total": len(w["frames"]),
                                     "blocked": len([f for f in blocked_s if f in set(w["frames"])]),
                                     "verify": {k: w.get("_verify", {}).get(k) for k in ("verdict", "http", "request_id")}}
                          for w in wins},
           "probes": probes,
           "stats": {"calls": pb.n_calls, "upload_mb": round(pb.n_bytes / 1048576, 1),
                     "blocked": len(blocked_s), "unknown_kept": len(unknown)}}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")

    # ── 同步进分镜墙档（人工标记优先保留；分镜墙与后续每个 run 都读它）──
    wall, wall_note = None, ""
    if a.persist:
        wall = Path(kf) / ".." / "frame_blocklist.json"
        try:
            wall = wall.resolve()
        except Exception:
            pass
        items = {}
        if wall.is_file():
            try:
                items = (json.loads(wall.read_text(encoding="utf-8")).get("items") or {})
            except Exception as exc:
                print(f"[persist] 旧墙档读失败，按空档继续：{exc}")
                items = {}
        hit = set(blocked_s)
        for k in list(items):
            if (items[k] or {}).get("src") != "manual" and k not in hit:
                if a.prune_probe:
                    items.pop(k)
        for f in blocked_s:
            _e = dict(ev.get(f) or {"src": "probe", "ts": datetime.now().strftime("%y%m%d_%H%M")})
            _e.setdefault("note", "probe_moderation")
            if (items.get(f) or {}).get("src") == "manual":     # 人工不被机器覆盖，但补机器证据
                _e["src"] = "manual"; _e["note"] = (items[f] or {}).get("note") or ""
            items[f] = _e; cl.pop(f, None)
        wsv = {}
        try:
            wsv = (json.loads(wall.read_text(encoding="utf-8")).get("shots") or {}) if wall.is_file() else {}
        except Exception:
            wsv = {}
        for _k, _v in sv.items():
            if SV_RANK.get((wsv.get(_k) or {}).get("group"), -1) <= SV_RANK.get(_v.get("group"), 0):
                _m = dict(wsv.get(_k) or {}); _m.update(_v); wsv[_k] = _m
        _wd = {}
        try:
            _wd = json.loads(wall.read_text(encoding="utf-8")) if wall.is_file() else {}
        except Exception:
            _wd = {}
        wcl = dict(_wd.get("cleared") or {})
        for _k, _v in cl.items():
            if _k not in items:
                wcl[_k] = _v
        wuk = dict(_wd.get("unknown") or {})
        for _k, _v in uk.items():
            if _k not in items:
                wuk[_k] = _v
        wwn = dict(_wd.get("windows") or {}); wwn.update(winmeta)
        try:
            tmp = wall.with_name(wall.name + ".tmp")
            tmp.write_text(json.dumps({"updated": datetime.now().isoformat(timespec="seconds"),
                                       "items": items, "shots": wsv, "cleared": wcl,
                                       "unknown": wuk, "windows": wwn}, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(wall)
            wall_note = "已同步分镜墙黑名单 %s（人工 %d · 探测 %d｜镜组结论 %d 条）" % (
                wall.name, sum(1 for v in items.values() if (v or {}).get("src") == "manual"),
                sum(1 for v in items.values() if (v or {}).get("src") != "manual"), len(wsv))
        except Exception as exc:
            wall_note = "写分镜墙黑名单失败：%s" % str(exc)[:120]

    md = Path(out).with_name("blocked_frames.md")
    L = ["# 输入侧风控命中帧\n",
         f"- 生成：{doc['generated']}｜model：{a.model}｜探测 {pb.n_calls} 次｜上传 {doc['stats']['upload_mb']}MB",
         f"- 拦截 **{len(blocked_s)}** 帧｜unknown（已保留不删）{len(unknown)} 帧\n",
         "| 窗 | 区间 | 命中/总帧 | 整窗终判 | 命中帧秒点 |", "|---|---|---|---|---|"]
    for w in wins:
        bf = [f for f in blocked_s if f in set(w["frames"])]
        vv = w.get("_verify", {}).get("verdict") or "未测"
        L.append(f"| {w['sid']} | {w['start']:.0f}~{w['end']:.0f}s | {len(bf)}/{len(w['frames'])} | {vv} "
                 f"| {' '.join('%.0fs' % t_of(f) for f in bf[:12])}{' …' if len(bf) > 12 else ''} |")
    sh_of = {}
    for w in wins:
        for s_ in w["shots"]:
            for fn in s_["files"]:
                sh_of.setdefault(fn, (w["sid"], s_["shotId"]))
    bs = [k for k, v in sv.items() if v.get("group") == "block"]
    us = [k for k, v in sv.items() if v.get("group") == "unknown"]
    def _shot_blocks(k):
        return [f for f in blocked_s if str(sh_of.get(f, ("", None))[1]) == str(k)]
    ghost = [k for k in bs if not _shot_blocks(k)]      # 镜组被拒但逐帧全过＝组合/阈值型，删不动
    L += ["\n## 镜组判定（整批送镜的结论）", "",
          "- 镜组被拒 **%d** 个：%s" % (len(bs), ", ".join("镜%s" % x for x in bs) or "无"),
          "- 镜组未判定（限流/超时，**未删帧**）**%d** 个：%s" % (len(us), ", ".join("镜%s" % x for x in us) or "无"),
          "- ⚠ **镜组被拒、逐帧却全过**（组合/阈值型，逐帧删不动 → 人工：拆窗／原样重发／工单加白名单／换后端）：**%d** 个 → %s"
          % (len(ghost), ", ".join("镜%s(%d帧)" % (k, (sv[k] or {}).get("frames", 0)) for k in ghost) or "无"), ""]
    L += ["\n## 逐帧命中清单", ""]
    if blocked_s:
        L.append("| 窗 | 镜 | 秒点 | 帧文件 |\n|---|---|---|---|")
        for fn in blocked_s:
            sid, sh = sh_of.get(fn, ("?", "?"))
            L.append(f"| {sid} | {sh} | {t_of(fn):.1f}s | `{fn}` |")
    else:
        L.append("（无命中帧）")
    L += ["\n## 下一步",
          "1. 照常点『生成剧本』：断点续跑只补跑缺窗；`single_pass_plot.py` 自动读同目录 blocked.json 剔帧（窗内留空洞，不重切窗、不影响别的窗；"
          "被剔帧会在 logs/<窗>.log 里逐帧报告）。",
          "1b. 重跑后该窗**仍 400** → 视为『图侧已穷尽』，不再删帧：残余失败点是组合/批大小或审核非确定，"
          "转人工（原样重发一次排除限流 → 拆窗 → 提工单加白名单 / 换后端）。",
          "2. 要复原：删掉本 blocked.json，或在【分镜墙】里点掉紫/橙标记（墙上的标记存在分镜目录 frame_blocklist.json，跨 run 沿用）。",
          "2b. 想手工加/减剔除帧：开 /fenjing 悬停帧或镜头点 ◍（紫＝人工），或 ◍ 标记条只看这些镜头——不删文件、不重切窗。",
          "3. 误拦申诉（唯一官方『关掉』通道）：提工单，材料＝probes 里的 `request_id`＋HTTP 400＋`data_inspection_failed`＋模型名＋时间点。",
          "   参考：https://help.aliyun.com/zh/model-studio/content-security （申请内容审核→指定内容加入允许名单）"]
    md.write_text("\n".join(L), encoding="utf-8")
    _bs = sum(1 for v in sv.values() if v.get("group") == "block")
    print(f"\n[完成] 拦截 {len(blocked_s)} 帧｜镜组被拒 {_bs} 个｜unknown 保留 {len(unknown)} 帧｜"
          f"探测 {pb.n_calls} 次（{doc['stats']['upload_mb']}MB）")
    if wall_note:
        print(f"  [persist] {wall_note}" + (f" → {wall}" if wall else ""))
    print(f"  {out}\n  {md}")
    if blocked_s:
        print("  → 直接重跑命中窗即可（studio 点『生成剧本』只补缺窗）。")


if __name__ == "__main__":
    main()
