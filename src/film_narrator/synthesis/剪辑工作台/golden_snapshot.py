# -*- coding: utf-8 -*-
"""Phase0 金标准快照：把 p001 上"会被重构触及"的行为固化成确定性 JSON，
重构后逐项 diff 必须一致，用来证明"不损害现有功能"。
覆盖: 1) qc_flash findings(detect->diagnose) 2) 每行重复原语 row_factor/hg_for 3) 常量
用法: python3 golden_snapshot.py [p001]         # 生成/覆盖 golden_<pid>.json
      python3 golden_snapshot.py [p001] --verify # 与已存快照比对，不一致退出码非0
"""
import json,sys,glob,pathlib
HERE=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import qc_flash as q

def build(pid):
    root=HERE.parents[1]
    base=root/"projects"/pid
    prof=json.loads((base/"profile.json").read_text(encoding="utf-8"))
    rows=q.load_rows(base/"合成/工程/rows.tsv")
    fps=q.src_fps(prof["src_video"])
    gap=float(prof.get("gap",0.08))
    kj=sorted(glob.glob(str(base/"素材/分镜/*/keyframes_*.json")))[-1]
    shots=q.load_shots(kj)
    prim={r["idx"]:[q.row_factor(r), q.hg_for(r,fps)] for r in rows}
    fnd=q.diagnose(rows,shots,fps,gap,q.detect(rows,shots,fps,gap))
    findings=sorted([(f["type"],f.get("diag",""),f.get("row"),f.get("f_need"),f["detail"]) for f in fnd])
    return {"pid":pid,
        "consts":{"fps":round(fps,6),"gap":gap,"hg":round(max(0.05,3.5/fps),3),"FRAG":q.FRAG,"OVL":q.OVL,"FLOOR":q.FLOOR},
        "primitives":{str(k):[round(x,6) if isinstance(x,float) else x for x in v] for k,v in sorted(prim.items())},
        "findings":[[a,b,c,(round(d,6) if isinstance(d,float) else d),e] for a,b,c,d,e in findings]}

def main():
    args=[a for a in sys.argv[1:]]
    verify="--verify" in args
    pid=next((a for a in args if not a.startswith("--")),"p001")
    out=HERE/("golden_%s.json"%pid)
    cur=build(pid)
    if verify:
        if not out.exists():
            print("缺基准快照 %s，先生成"%out); sys.exit(2)
        old=json.loads(out.read_text(encoding="utf-8"))
        if old==cur:
            print("OK 行为一致: findings=%d primitives=%d 全同"%(len(cur["findings"]),len(cur["primitives"]))); sys.exit(0)
        if old["consts"]!=cur["consts"]: print("X consts:",old["consts"],"->",cur["consts"])
        od,cd=old["primitives"],cur["primitives"]
        d1=[k for k in set(od)|set(cd) if od.get(k)!=cd.get(k)]
        if d1: print("X primitives %d行, 示例:"%len(d1),{k:(od.get(k),cd.get(k)) for k in sorted(d1,key=int)[:5]})
        of,cf=old["findings"],cur["findings"]
        if of!=cf:
            so,sc=set(map(json.dumps,of)),set(map(json.dumps,cf))
            print("X findings: 仅旧%d 仅新%d"%(len(so-sc),len(sc-so)))
            for x in list(so-sc)[:3]: print("  -旧",x[:120])
            for x in list(sc-so)[:3]: print("  +新",x[:120])
        sys.exit(1)
    out.write_text(json.dumps(cur,ensure_ascii=False,indent=1,sort_keys=True),encoding="utf-8")
    print("OK 已生成基准 %s (findings=%d primitives=%d)"%(out,len(cur["findings"]),len(cur["primitives"])))

if __name__=="__main__": main()
