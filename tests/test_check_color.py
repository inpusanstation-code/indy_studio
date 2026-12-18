"""ST2 선검사 판정색 전달. 임시 파일과 가상 프레임만 사용한다."""
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import vision as V
from plc.k2_gateway import K2JobGateway


class CheckColorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.records = V.CheckRecords(tmp.name)
        self.root = Path(self.records.root)

    def new(self, check=3, cycle=8):
        return self.records.open(station="ST2", rid="R2", cycle_id=cycle, check_id=check, attempt=1, mode="vision")

    def read(self, rec):
        return json.loads((self.root / rec["day"] / rec["id"] / "meta.json").read_bytes())["requests"]

    def judged(self, rec):
        text = (self.root / ("index_" + rec["day"] + ".jsonl")).read_text(encoding="utf-8")
        return [item for item in map(json.loads, text.splitlines()) if item["what"] == "judged" and item["id"] == rec["id"]]

    def test_existing_timestamp_and_duplicate(self):
        a = self.new()
        self.records.add_shot(a, None, None, {"result": 1, "color_code": "white"})
        first = self.read(a)[0]
        self.records.add_shot(a, None, None, {"result": 1, "color_code": "black"})
        self.assertEqual(self.read(a), [first])
        self.records.mark(a, "posted", result=1)
        self.records.mark(a, "acked")
        before = self.read(a)
        b = self.new()
        self.assertIsNone(self.read(b)[-1]["color_code"])
        self.records.add_shot(b, None, None, {"result": 1, "color_code": "blue"})
        shots = self.read(b)
        self.assertEqual(shots[:-1], before)
        self.assertEqual([(s["shot"], s["color_code"]) for s in shots], [(1, "white"), (2, "blue")])
        self.assertEqual([i["ts"] for i in self.judged(b)], [s["judged_ts"] for s in shots])
        for shot in shots:
            self.assertIsNotNone(datetime.fromisoformat(shot["judged_ts"]).utcoffset())
            self.assertRegex(shot["judged_ts"], r"\.\d{3}[+-]\d\d:\d\d$")

    def test_cancelled_and_unrelated(self):
        a = self.new()
        self.records.mark(a, "aborted")
        b = self.new()
        self.records.add_shot(a, None, None, {"result": 1, "color_code": "black"})
        self.assertEqual(len(self.read(b)), 2)
        self.assertFalse(self.judged(a))
        c = self.new(check=1)
        self.records.add_shot(c, None, None, {"result": 1, "color_code": "blue"})
        self.assertNotIn("color_code", self.read(c)[0])

    def test_unreadable_record_is_preserved(self):
        a = self.new()
        path = self.root / a["day"] / a["id"] / "meta.json"
        path.write_bytes(b'{"requests":[')
        with self.assertRaises(ValueError):
            self.new()
        self.assertEqual(path.read_bytes(), b'{"requests":[')

    def test_no_fallback(self):
        for value, result in [(None, 1), ("?", 1), (3, 1), ("white", 3)]:
            rec = self.new()
            self.records.add_shot(rec, None, None, {"result": result, "color_code": value})
            self.assertIsNone(self.read(rec)[-1]["color_code"])

    def test_publish_after_meta(self):
        r = self.new()
        def replace(tmp, dest):
            self.assertFalse(self.judged(r))
            self.assertEqual(json.loads(Path(tmp).read_bytes())["requests"][0]["color_code"], "black")
            Path(tmp).replace(dest)
        with patch.object(V, "safe_replace", replace):
            self.records.add_shot(r, None, None, {"result": 1, "color_code": "black"})
        self.assertEqual(len(self.judged(r)), 1)
        b = self.new(cycle=77)
        with patch.object(V, "safe_replace", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                self.records.add_shot(b, None, None, {"result": 1, "color_code": "blue"})
        self.assertFalse(self.judged(b))

    def test_gateway_uses_same_measurement(self):
        v = object.__new__(V.Vision)
        v.cfg = dict(settle_s=0, still_timeout_s=0, method="opencv", anchor="tank",
                     rois=[dict(name="tank", rect=[0, 0, 1, 1], asm=True),
                           dict(name="pack", rect=[.4, .4, .2, .2])])
        v.ref, v.alts, v._jlock, v.checks = None, [], threading.Lock(), self.records
        v._save_result, v._asm_negs = Mock(), lambda: []
        g = object.__new__(K2JobGateway)
        g.tank, g._clog = {}, Mock()
        g.m = NS(vision=v, robots={"R2": NS(cfg=NS(k2=NS(check_mode="vision")))})
        for i, (bgr, code, n) in enumerate([((180,180,180), "white", 1), ((25,25,25), "black", 2),
                                             ((160,90,30), "blue", 3), (None, None, None)]):
            frame = np.full((40,60,3), bgr, np.uint8) if bgr else None
            shot = np.full((40,60,3), 240, np.uint8)
            v.cam = NS(running=True, fresh=Mock(side_effect=[shot, frame]), error="")
            req = self.new(cycle=i+1)
            h = NS(check_id=3, cycle_id=i+1, vis=object(), rec=req, state="JUDGING", pending=0)
            c = NS(chk=h, rid="R2")
            with patch.object(V, "LOG"), patch.object(V, "judge_multi", return_value=dict(result=1, parts=[], msg="ok")), \
                    patch.object(V, "annotate", return_value=shot), patch.object(V, "correct", return_value=shot), \
                    patch.object(V, "crop", return_value=shot):
                g._vision_judge(c, h.vis)
            self.assertEqual(v.cam.fresh.call_count, 2)
            self.assertEqual(h.pending, 1)
            self.assertEqual(self.read(req)[0]["color_code"], code)
            self.assertEqual(len(self.judged(req)), 1)
            if n:
                self.assertEqual((g.tank["R2"]["cycle"],g.tank["R2"]["color"]), (i+1,n))


if __name__ == "__main__":
    unittest.main()
