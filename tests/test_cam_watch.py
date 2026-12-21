"""작업 카메라 움직임 알림 (core/cam_watch.py): 저장된 원본 사진 + 일부러 움직인 화면. 로봇·카메라·PLC 안 씀"""
import glob, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cv2, json, numpy as np, tempfile
from core import cam_watch as W, vision as V

root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vision_work")
ref = V._read_img(os.path.join(root, "reference.png"))
cfg = V.norm_cfg(json.load(open(os.path.join(root, "vision.json"), encoding="utf-8")))
rois = [r["rect"] for r in cfg["rois"]]
bad = n = 0
def ok(name, c):
    global bad, n
    n += 1; bad += not c
    print("  OK " if c else "  실패", name)

def moved(img, px=0.0, deg=0.0):
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0); M[0, 2] += px
    return cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REPLICATE)

name = lambda p: os.path.basename(p)[:15]
fs = [p for p in sorted(glob.glob(os.path.join(root, "insert_check", "*.jpg"))) if "20261218_1530" < name(p) < "20261221_1106"]
fs = fs[::max(1, len(fs) // 40)]
t = time.time(); r = [W.shift(ref, V._read_img(p), rois) for p in fs]; dt = (time.time() - t) / max(1, len(fs))
g = [x for x in r if x["ok"]]
print(f"  카메라 그대로인 원본 {len(fs)}장: 잰 것 {len(g)}, {min(x['mm'] for x in g)}~{max(x['mm'] for x in g)} mm, 1장 {dt * 1000:.0f} ms")
ok("헛알림 없음", len(g) >= 0.9 * len(r) and all(x["mm"] < 2.4 and x["deg"] < 0.8 for x in g))
fm = [p for p in sorted(glob.glob(os.path.join(root, "insert_check", "*.jpg"))) if "20261221_1145" <= name(p) < "20261221_1330"][::8]
g2 = [W.shift(ref, V._read_img(p), rois) for p in fm]            # 12/21 11:05~11:45 사이에 카메라가 실제로 움직인 뒤
ok(f"실제로 움직인 뒤 사진 {len(fm)}장 모두 기준 넘음 ({[x.get('mm') for x in g2]})", bool(g2) and all(x["ok"] and x["mm"] >= 3 for x in g2))
last = V._read_img(fs[-1]); b = W.shift(ref, last, rois)
for px in (10, 25, 60):
    s = W.shift(last, moved(last, px), rois); ok(f"{px} px 옮긴 화면 → {s.get('px')} px", s["ok"] and abs(s["px"] - px) < 1.5)
s = W.shift(last, moved(last, 0, 1.5), rois); ok(f"1.5° 돌린 화면 → {s.get('deg')}°", s["ok"] and abs(s["deg"] - 1.5) < 0.2)

class Cam:
    f = None
    def frame(self): return self.f, 1
class Vis: pass
v = Vis(); v.cam = Cam(); v.ref = ref; v.cfg = cfg; v.dir = tempfile.mkdtemp()
w = W.CamWatch(v)
v.cam.f = last
for _ in range(4): w.check()
ok("지금 화면은 알림 없음", not w.state()["warn"])
big = moved(last, 20)
v.cam.f = big; w.check(); w.check(); ok("2번까지는 안 울림", not w.warn)
w.check(); ok("3번 이어지면 울림: " + w.text, w.warn)
v.cam.f = np.full_like(last, 128)
for _ in range(3): w.check()
ok("잠깐 가려져도 알림 그대로", w.warn)
v.cam.f = last
for _ in range(3): w.check()
ok("제자리면 풀림", not w.warn)
v.cam.f = np.full_like(last, 128)
for _ in range(W.NEED_LOST): w.check()
ok("오래 못 찾으면 울림", w.warn)
v.cam.f = None; w.check(); ok("카메라 꺼짐 = 그대로", w.warn)
json.dump({"on": False}, open(os.path.join(v.dir, "cam_watch.json"), "w")); w.check(); ok("on=false 면 끔", not w.warn)
print(f"\n결과: {n - bad} 통과 / {bad} 실패"); sys.exit(bool(bad))
