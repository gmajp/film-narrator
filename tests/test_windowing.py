"""make_windows 双硬上限单测:帧/台词双上限、覆盖连续、片尾跳过、镜内预劈不丢帧。"""
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"


def _load():
    spec = importlib.util.spec_from_file_location(
        "make_windows", _SRC / "film_narrator/scriptgen/windowing/make_windows.py")
    m = importlib.util.module_from_spec(spec)
    old = sys.path[:]
    sys.path.insert(0, str(_SRC))          # 兼容脚本内可能的相对导入
    spec.loader.exec_module(m)
    sys.path[:] = old
    return m


class MakeWindowsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mw = _load()

    def _build(self, tmp):
        frames, shots = [], []
        def add_shot(sid, s, e, step=None):
            if step:
                t, n = s, 0
                while t < e:
                    frames.append({"image_filename": f"keyframe_{sid}_{n:04d}.jpg",
                                   "timestamp_seconds": round(t, 3), "shot_id": sid})
                    t += step
                    n += 1
            shots.append({"shot_id": sid, "start_time_seconds": s, "end_time_seconds": e})
        add_shot(1, 0, 100, 0.5)       # 200帧 → 超单窗上限,需镜内预劈
        add_shot(2, 100, 130, 1.0)     # 30帧
        add_shot(3, 130, 140, 1.0)     # 10帧
        add_shot(4, 140, 200)          # 无帧(片尾区),且台词止于140 → 应整体跳过
        kf = tmp / "kf.json"
        kf.write_text(json.dumps({"frames": frames, "shots": shots}), encoding="utf-8")
        tr = tmp / "transcript.txt"
        lines = [f"[{t:.1f}-{t + 1.4:.1f}] 台词{int(t // 2)}" for t in range(0, 140, 2)]
        tr.write_text("\n".join(lines), encoding="utf-8")
        return kf, tr, len(frames)

    def _run(self, kf, tr, out, **kw):
        argv = ["make_windows.py", "--kf", str(kf), "--transcript", str(tr), "--out", str(out),
                "--min-frames", str(kw.get("min", 20)), "--max-frames", str(kw.get("maxf", 60)),
                "--max-units", str(kw.get("maxu", 10)), "--gap", "20"]
        old = sys.argv
        sys.argv = argv
        try:
            self.mw.main()
        finally:
            sys.argv = old
        return json.loads(out.read_text(encoding="utf-8"))

    def test_caps_coverage_and_credits(self):
        starts = [float(t) for t in range(0, 140, 2)]
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            kf, tr, nframes = self._build(tmp)
            out = self._run(kf, tr, tmp / "win.json")
            segs = out["sceneSegments"]
            self.assertTrue(segs)
            total = 0
            for g in segs:
                fc = sum(x["frameCount"] for x in g["shots"])
                lc = sum(1 for t in starts if g["startSeconds"] <= t < g["endSeconds"])
                total += sum(len(x["frameFiles"]) for x in g["shots"])
                self.assertLessEqual(fc, 60, f"{g['sceneId']} 帧超上限")
                self.assertLessEqual(lc, 10, f"{g['sceneId']} 台词超上限")
                self.assertLess(g["startSeconds"], g["endSeconds"])
            self.assertEqual(total, nframes, "镜内预劈后帧有丢失")
            self.assertAlmostEqual(segs[0]["startSeconds"], 0)
            self.assertAlmostEqual(segs[-1]["endSeconds"], 140, msg="片尾无帧镜头应被跳过")
            for a, b in zip(segs, segs[1:]):
                self.assertAlmostEqual(a["endSeconds"], b["startSeconds"],
                                   places=3, msg="窗口不连续")

    def test_single_window_small_input(self):
        with tempfile.TemporaryDirectory() as d:
            tmp = pathlib.Path(d)
            kf, tr, out = tmp / "kf.json", tmp / "t.txt", tmp / "w.json"
            kf.write_text(json.dumps({
                "frames": [{"image_filename": f"k{i}.jpg", "timestamp_seconds": i * 1.0,
                            "shot_id": 1} for i in range(10)],
                "shots": [{"shot_id": 1, "start_time_seconds": 0, "end_time_seconds": 10}]}),
                encoding="utf-8")
            tr.write_text("[1.0-2.0] 你好\n[5.0-6.0] 再见", encoding="utf-8")
            outj = self._run(kf, tr, out)
            self.assertEqual(len(outj["sceneSegments"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
