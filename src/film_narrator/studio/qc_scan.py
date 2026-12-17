#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""① 剧本质检扫描（只读：不改任何数据、不写任何文件）。

目的：量化「有多少台词行其实是错的、分别是什么类型」，用来判断
      自动 QC 能不能替掉人工审校，以及各条规则的误报有多严重。

运行：
    python3 qc_scan.py                # 扫 projects/ 下全部项目
    python3 qc_scan.py p002 p004      # 只扫指定项目
    python3 qc_scan.py --samples      # 额外打印命中样例（会输出台词，敏感项目慎用）
"""
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))
import studio_server as SS          # 复用线上解析器，避免又造一套
import profile as _pf

# 字幕组/站点/宣发水印特征。宁可漏报也别误伤正常台词，命中时会标出规则名便于核误报。
WATERMARK = re.compile(
    r"(www\.|https?://|\b[a-z0-9-]+\.(com|net|org|cc|tv|me|top|xyz|icu|vip)\b"
    r"|字幕组|原创|译制|压制|首发|独家|禁止|商业|同步更新|论坛|社区|公众号|微博|淘宝|店铺|频道"
    r"|dyrs|雪子|远山|猪猪|日幕|风子|电影人生|仅供|试看|交流|搜集|资源发布)", re.I)
CJK = re.compile(r"[\u4e00-\u9fff]")
LATIN = re.compile(r"^[A-Za-z0-9 .,!?'\":;()\-]+$")


def scan(pr):
    SS.PR = dict(pr)
    SS.PR["script_json"] = ""                       # 结构一律以 marked 文件为准
    SS.EDITS = pathlib.Path("/nonexistent")
    SS.RSTATE = pathlib.Path("/nonexistent")
    scenes = SS.parse_script()
    st = {"scenes": len(scenes), "line": 0, "shot": 0, "sfx": 0}
    hits = []
    flagged = set()

    info = []
    def mark_info(cat, sno, ln, txt):
        info.append((cat, sno, ln, txt))   # 信息级：不进可疑，不计入 flagged
    def mark(cat, sno, ln, txt):
        hits.append((cat, sno, ln, txt))
        flagged.add((sno, ln))

    for sc in scenes:
        castn = [_pf.norm(c) for c in (sc.get("cast") or []) if str(c).strip()]
        shots = [i for i in sc["items"] if i["kind"] == "shot"]
        lines = [i for i in sc["items"] if i["kind"] == "line"]
        st["shot"] += len(shots); st["line"] += len(lines)
        st["sfx"] += sum(1 for i in sc["items"] if i["kind"] == "sfx")
        if not lines:
            # 片头/空镜/纯动作场本就无台词，属正常结构，不算可疑（信息级，不影响切点）
            mark_info("场景无台词", sc["no"], sc.get("src_line", 0), sc.get("place", ""))
        elif float(lines[-1].get("t1") or 0) - float(lines[0].get("t0") or 0) > 900:
            mark("场景跨度过长", sc["no"], sc.get("src_line", 0), "场景")

        prev = None
        for it in lines:
            ln, sno = it.get("ln", 0), sc["no"]
            orig = (it.get("orig") or "").strip()
            cn = (it.get("cn") or "").strip()
            who = (it.get("who") or "").strip()
            body = orig or cn
            t0, t1 = it.get("t0"), it.get("t1")

            if not body:
                mark("空台词", sno, ln, "")
            else:
                if WATERMARK.search(body):
                    mark("水印/站点名当台词", sno, ln, body)
                nk = _pf.norm(body)
                if not nk:
                    mark("纯符号/数字", sno, ln, body)
                elif len(nk) <= 1:
                    mark("单字台词", sno, ln, body)
                if LATIN.match(body) and not CJK.search(body) and not cn:
                    mark("外语台词缺译文", sno, ln, body)
                for s in shots:
                    if _pf.sim(body, s.get("text") or "") >= 0.6:
                        mark("疑似画面文字", sno, ln, body); break

            if not who:
                mark("说话人缺失", sno, ln, body)
            elif WATERMARK.search(who) or len(who) > 16 or re.search(r"\d+[::：]\d", who) or who.strip().isdigit():
                # 只抓真正的字段污染（时间戳混入/纯数字/超长），放过"6岁汉娜/密码学家1"这类合法带数字角色名
                mark("说话人字段可疑", sno, ln, who)
            elif castn and not any(_pf.norm(who) in c or c in _pf.norm(who) for c in castn):
                mark("说话人不在出场人物", sno, ln, who)

            if t0 is None or t1 is None:
                mark("秒点缺失", sno, ln, body)
            else:
                d = float(t1) - float(t0)
                if d < 0.2:
                    mark("时长异常短", sno, ln, "%.2fs" % d)
                elif d > 15:
                    mark("时长异常长", sno, ln, "%.1fs" % d)
                # 只报明显错乱：后一句起点比前一句终点早 1.5s 以上（轻微气口重叠是电影常态，不算错）
                if prev is not None and float(t0) < prev[1] - 1.5:
                    mark("与上一句重叠/倒序", sno, ln, "%.1f→%.1f" % (prev[1], float(t0)))
                prev = (float(t0), float(t1))

    seen = set()
    for sc in scenes:
        for it in sc["items"]:
            if it.get("kind") != "line":
                continue
            k = (_pf.norm(it.get("orig") or ""), it.get("t0"))
            if not k[0]:
                continue
            if k in seen:
                mark("重复台词行", sc["no"], it.get("ln", 0), (it.get("orig") or "")[:20])
            seen.add(k)
    return st, hits, len(flagged), info


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show = "--samples" in sys.argv
    pids = args or sorted(p.parent.name for p in ROOT.glob("projects/*/profile.json"))
    total = {}
    for pid in pids:
        fp = ROOT / "projects" / pid / "profile.json"
        if not fp.is_file():
            continue
        pr = json.loads(fp.read_text(encoding="utf-8"))
        if not (pr.get("script_marked") and pathlib.Path(pr["script_marked"]).is_file()):
            print("%s  无 marked 剧本，跳过" % pid); continue
        st, hits, nf, info = scan(pr)
        cats = {}
        for c, _, _, _ in hits:
            cats[c] = cats.get(c, 0) + 1
        print("\n══ %s (%s)  场景 %d · 台词 %d · 画面 %d · 音效 %d"
              % (pid, (pr.get("name") or "")[:16], st["scenes"], st["line"], st["shot"], st["sfx"]))
        for c, n in sorted(cats.items(), key=lambda x: -x[1]):
            print("   %-22s %4d 条 (%.1f%%)" % (c, n, 100.0 * n / max(1, st["line"])))
            total[c] = total.get(c, 0) + n
        print("   ── 可疑 %d 行 / 台词 %d 行 = %.1f%%" % (nf, st["line"], 100.0 * nf / max(1, st["line"])))
        icats = {}
        for c, _, _, _ in info:
            icats[c] = icats.get(c, 0) + 1
        for c, n in sorted(icats.items(), key=lambda x: -x[1]):
            print("   （信息级·不影响切点）%-14s %4d 条" % (c, n))
        if show:
            for c, sno, ln, txt in hits[:20]:
                print("      [%s] 场%s L%s  %s" % (c, sno, ln, txt[:30]))
    print("\n══ 合计")
    for c, n in sorted(total.items(), key=lambda x: -x[1]):
        print("   %-22s %4d" % (c, n))
    print("   （只读扫描，未修改任何项目数据）")


if __name__ == "__main__":
    main()
