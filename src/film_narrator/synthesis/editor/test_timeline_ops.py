# -*- coding: utf-8 -*-
"""timeline_ops 单元测试：时间轴吸附五规则"""
import unittest, pathlib as _pl, sys as _sy
for _a in [_pl.Path(__file__).resolve(),*_pl.Path(__file__).resolve().parents]:
    if (_a/"pyproject.toml").is_file() and (_a/"src"/"film_narrator").is_dir(): _sy.path.insert(0,str(_a/"src")); break
from film_narrator.services import timeline as T

def row(i,txt,start,end): return {"idx":i,"cid":i,"text":txt,"start":start,"end":end}

class Ops(unittest.TestCase):
    def test_same_beat_accumulate(self):
        BMAP={"10-12":(10,12,5.0,7.0,"10-12")}
        res={1:"g=10-12",2:"g=10-12",3:"g=10-12"}
        L=[row(i,"句子%d"%i,5.0,7.0) for i in (1,2,3)]
        ch=T.pack_timeline(L,res,BMAP,0.08,0.15)
        self.assertEqual([(r["start"],r["end"]) for r in L],[(5.0,7.0),(7.0,9.0),(9.0,11.0)])
        self.assertEqual(ch,L[1:])

    def test_adjacent_beat_pin_head(self):
        BMAP={"10-12":(10,12,5.0,7.0,"10-12"),"13-15":(13,15,7.5,9.0,"13-15")}
        res={1:"g=10-12",2:"g=13-15"}
        L=[row(1,"甲",5.0,7.0),row(2,"乙",8.0,10.0)]
        T.pack_timeline(L,res,BMAP,0.08,0.15)
        self.assertEqual((L[0]["start"],L[0]["end"]),(5.0,7.0))
        self.assertEqual(L[1]["start"],7.5)          # 钉到邻拍切点
        self.assertEqual(L[1]["end"],9.5)

    def test_overflow_no_autofactor(self):
        # AUTO_FACTOR=False：溢出切点不再自动减速钉 _snapf（防闪交给 flash_fix/qc_flash）
        BMAP={"10-12":(10,12,5.0,7.0,"10-12"),"13-15":(13,15,7.5,9.0,"13-15")}
        res={1:"g=10-12",2:"g=13-15"}
        L=[row(1,"甲",5.0,7.8),row(2,"乙",8.0,10.0)]
        T.pack_timeline(L,res,BMAP,0.08,0.15)
        self.assertNotIn("_snapf",L[0])       # 不再自动减速
        self.assertEqual(L[1]["start"],8.0)   # 未重叠则不后移

    def test_raw_anchor_breaks_chain(self):
        BMAP={"10-12":(10,12,5.0,7.0,"10-12")}
        res={1:"g=10-12",3:"g=10-12"}
        L=[row(1,"甲",5.0,7.0),row(2,"【原声】原片",9.0,11.0),row(3,"丙",5.0,7.0)]
        ch=T.pack_timeline(L,res,BMAP,0.08,0.15)
        self.assertEqual(L[2]["start"],5.0)          # 原声行断开累计链
        self.assertEqual(ch,[])

    def test_g_to_time_hit_and_nearest(self):
        G=[(10,12,5.0,7.0,"10-12"),(20,25,30.0,33.0,"20-25")]
        self.assertEqual(T.g_to_time("g=11",G),(5.0,7.0,"10-12"))
        self.assertEqual(T.g_to_time("g=99",G),(30.0,33.0,"20-25"))   # 就近吸附
        self.assertIsNone(T.g_to_time("没有g",G))

    def test_validate_snap_fix(self):
        res={1:"g=99-99"}; hits=[]
        out=T.validate_row(row(1,"甲",0,0),res,{"g=10-12"},{99:"g=10-12"},lambda:hits.append(1))
        self.assertEqual(out,"")
        self.assertEqual(res[1],"g=10-12"); self.assertEqual(hits,[1])


    def test_apply_actions(self):
        L=[row(1,"甲",10.0,12.0),row(2,"乙",13.0,15.0),row(3,"丙",20.0,22.0)]
        for r in L: r["speed"]=""
        seen=set()
        ch,ap=T.apply_actions(L,[{"api":"set","idx":1,"speed":"0.86"},{"api":"f3","before":2,"after":3}],seen)
        self.assertTrue(ap)
        self.assertEqual(L[0]["speed"],"0.86")
        self.assertEqual(L[2]["start"],15.0)      # 后行start=前行end
        self.assertEqual(L[2]["speed"],"")
        self.assertEqual(sorted(r["idx"] for r in ch),[1,3])
        # 幂等：再跑同样动作，seen 去重后无新增
        ch2,ap2=T.apply_actions(L,[{"api":"set","idx":1,"speed":"0.86"}],seen)
        self.assertEqual(ch2,[])

if __name__=="__main__":
    unittest.main(verbosity=2)
