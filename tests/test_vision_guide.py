"""놓는 위치 카메라 보정 시험 (가짜 로봇 + 그린 사진, 실제 로봇·카메라 안 씀)
python tests/test_vision_guide.py"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cv2
import numpy as np

from core import vision as vision_mod
from core import vision_guide as g

PASS = FAIL = 0


def check(name, ok, info=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  OK  {name}")
    else:
        FAIL += 1
        print(f"  NG  {name}  {info}")


W, H = 1280, 720
RNG = np.random.default_rng(3)
BG = cv2.GaussianBlur(RNG.integers(60, 200, (H, W, 3), dtype=np.uint8), (0, 0), 3)
PX_MM = 4.0                                   # 1 mm = 4 픽셀
CAM_DEG = 30.0                                # 카메라가 로봇 X 축에서 30° 돌아 달림
SKEW = {"x": 0.0, "y": 0.0, "a": 0.0}         # 흡착 컵에서 부품이 틀어진 양 (mm, °)


def scene(rx, ry, rth):
    """로봇 진입 지점에서 rx, ry mm, rth° 옮긴 상태의 화면 (카메라 고정, 홈은 그대로)"""
    img = BG.copy()
    hc = (640, 380)
    cv2.rectangle(img, (hc[0] - 150, hc[1] - 110), (hc[0] + 150, hc[1] + 110), (200, 80, 20), -1)   # 탱크(파랑)
    cv2.rectangle(img, (hc[0] - 90, hc[1] - 65), (hc[0] + 90, hc[1] + 65), (30, 30, 30), -1)      # 홈
    cv2.circle(img, (hc[0] - 120, hc[1] + 85), 12, (240, 240, 240), -1)                          # 탱크 무늬
    cv2.rectangle(img, (hc[0] + 100, hc[1] - 100), (hc[0] + 135, hc[1] - 80), (90, 200, 250), -1)
    a = math.radians(CAM_DEG)
    mx, my = rx + SKEW["x"], ry + SKEW["y"]
    u = PX_MM * (math.cos(a) * mx - math.sin(a) * my)
    v = PX_MM * (math.sin(a) * mx + math.cos(a) * my)
    pc = (hc[0] + u, hc[1] + v)
    box = cv2.boxPoints(((pc[0], pc[1]), (140, 100), -(rth + SKEW["a"])))
    cv2.fillPoly(img, [np.int32(np.round(box))], (235, 235, 235))
    R = cv2.getRotationMatrix2D(pc, rth + SKEW["a"], 1.0)
    for d in ((-40, -25), (35, 20)):
        q = R @ np.array([pc[0] + d[0], pc[1] + d[1], 1.0])
        cv2.circle(img, (int(round(q[0])), int(round(q[1]))), 9, (40, 40, 40), -1)
    cv2.circle(img, (int(pc[0]), int(pc[1])), 14, (150, 150, 150), -1)                         # 파이프 끝
    return img


class FakeRobot:
    rid = "R2"

    def __init__(self):
        self.p = [500.0, 380.0, 200.0, 180.0, 0.0, 90.0]
        self.p0 = list(self.p)
        self.moves = []

    def current_p(self):
        return list(self.p)

    def offset(self):
        d = [self.p[0] - self.p0[0], self.p[1] - self.p0[1]]
        R0, R1 = g.uvw_to_rot(*self.p0[3:]), g.uvw_to_rot(*self.p[3:])
        x0, x1 = [R0[i][0] for i in range(3)], [R1[i][0] for i in range(3)]
        th = math.degrees(math.atan2(x1[1], x1[0]) - math.atan2(x0[1], x0[0]))
        return d[0], d[1], (th + 180) % 360 - 180

    def movel(self, p, vel=None, acc=None, abort=None):
        self.moves.append(list(p))
        self.vels = getattr(self, "vels", []) + [vel]
        self.p = list(p)
        return True, ""


class FakeVision:
    def __init__(self, robot, cfg):
        self.robot, self.cfg = robot, cfg
        self.ref = scene(0, 0, 0)

    def guide_measure(self, settle=0.0):
        cur = scene(*self.robot.offset())
        rois = {r["name"]: vision_mod._px(r["rect"], W, H) for r in self.cfg["rois"]}
        return g.find(self.ref, cur, rois, self.cfg["guide_part"], self.cfg["guide_hole"], self.cfg)


def main():
    print("1. 찾기 · 캘리브레이션 · 보정")
    cfg = vision_mod.norm_cfg({"rois": [{"name": "부품", "rect": [(640 - 80) / W, (380 - 60) / H, 160 / W, 120 / H]},
                                        {"name": "홈", "rect": [(640 - 115) / W, (380 - 85) / H, 230 / W, 170 / H]}],
                               "guide_part": "부품", "guide_hole": "홈"})
    check("부품·홈 네모 고름", cfg["guide_part"] == "부품" and cfg["guide_hole"] == "홈")
    bad = vision_mod.norm_cfg({**cfg, "guide_part": "없는것"})
    check("없는 네모 이름은 비움", bad["guide_part"] == "")
    r = FakeRobot()
    v = FakeVision(r, cfg)
    m = v.guide_measure()
    check("제자리 → 차이 0", m["ok"] and abs(m["ex"]) < 1 and abs(m["ey"]) < 1 and abs(m["eth"]) < 0.5, m)
    cal = g.calibrate(v, r)
    check("캘리브레이션: 약 4픽셀/mm", abs(cal["px_per_mm"] - PX_MM) < 0.3 and 0.8 < abs(cal["kth"]) < 1.2, cal)
    check("캘리브레이션 뒤 제자리로", np.allclose(r.p, r.p0, atol=1e-6), r.p)
    cfg["guide_cal"] = cal
    SKEW.update(x=3.0, y=-2.0, a=5.0)                 # 컵에서 부품이 3, -2 mm, 5° 틀어짐
    m = v.guide_measure()
    d = g.correction(m, cal)
    check("재기만: 보정량 = 틀어진 만큼 반대로", abs(d[0] + 3) < 0.5 and abs(d[1] - 2) < 0.5 and abs(d[2] + 5) < 0.7, d)
    res = g.run(v, r)
    check("보정 실행: 맞춰짐", abs(res["dx"] + 3) < 0.5 and abs(res["dy"] - 2) < 0.5 and abs(res["dth"] + 5) < 0.7 and res["tries"] <= 3, res)
    check("보정·캘리브레이션 이동은 저속 (10%)", r.vels and all(x == 10 for x in r.vels), r.vels)
    r.p = [500.0, 380.0, 250.0, 180.0, 0.0, 90.0]     # 재는 높이: 진입 지점(위)에서 start 까지 내려와 그 자리를 기준으로 맞춤
    n0 = len(r.moves)
    res2 = g.run(v, r, start=list(r.p0))
    check("재는 높이: 먼저 그 자리로 천천히 내려감", r.moves[n0] == r.p0 and r.vels[n0] == 40, r.moves[n0:n0 + 1])
    check("재는 높이: 거기서 맞춤", abs(res2["dx"] + 3) < 0.5 and abs(res2["dy"] - 2) < 0.5, res2)
    r.p = list(r.p0)
    SKEW.update(x=6.0, y=0.0, a=0.0)                  # 상한을 5 mm 로 낮추고 6 mm 틀어짐
    v.cfg = {**cfg, "guide_max_mm": 5.0}
    try:
        g.run(v, r)
        check("상한 넘어도 멈추지 않고 상한까지 옮겨 넣음", True)
    except g.GuideError as e:
        check("상한 넘어도 멈추지 않고 상한까지 옮겨 넣음", False, str(e))
    check("상한 넘으면 상한 밖으로는 안 움직임", math.hypot(r.p[0] - r.p0[0], r.p[1] - r.p0[1]) <= 5.0 + 1e-6, r.p)
    v.cfg = cfg
    SKEW.update(x=0.0, y=0.0, a=25.0)                 # 찾는 각도 범위(20°) 밖
    try:
        rr = g.run(v, r)
        check("못 찾아도 멈추지 않고 그대로 넣음", rr.get("dx", 9) == 0 and rr.get("dy", 9) == 0, rr)
    except g.GuideError as e:
        check("못 찾아도 멈추지 않고 그대로 넣음", False, str(e))
    SKEW.update(x=0.0, y=0.0, a=0.0)
    v.cfg = {**cfg, "guide_cal": None}
    try:
        g.run(v, r)
        check("캘리브레이션 없으면 멈춤", False)
    except g.GuideError as e:
        check("캘리브레이션 없으면 멈춤", "캘리브레이션" in str(e))
    v.cfg = cfg
    v.ref = None
    check("기준 사진 없으면 못 잼", not v.guide_measure()["ok"])

    print("2. 좌표 옮기기")
    t = [100.0, 200.0, 300.0, 180.0, 0.0, 90.0]
    s = g.shifted(t, 1.5, -2.0, 10.0)
    check("X·Y 만 옮기고 Z 그대로", s[0] == 101.5 and s[1] == 198.0 and s[2] == 300.0)
    Rz = g.uvw_to_rot(*s[3:])
    R0 = g.uvw_to_rot(*t[3:])
    ang = math.degrees(math.atan2(Rz[1][0], Rz[0][0]) - math.atan2(R0[1][0], R0[0][0]))
    check("툴이 베이스 Z 둘레로 10° 돎, 아래 방향 그대로", abs((ang + 180) % 360 - 180 - 10) < 1e-6 and abs(Rz[2][2] - R0[2][2]) < 1e-9, (ang, s))
    check("UVW 가 원래 값 가까운 표현", all(abs(s[3 + i] - t[3 + i]) < 20 for i in range(3)), s)

    print("3. 프로그램: 교시점 '카메라 보정' 켜면 내려가기 직전에 보정")
    from program.pyfile import ProgramBuilder
    PT = {"TANK_INSERT": {"name": "TANK_INSERT", "joint": [0] * 6, "task": [500, 380, 150, 180, 0, 90], "vision_guide": True,
                          "approach_dir": "base_z"},
          "OTHER": {"name": "OTHER", "joint": [0] * 6, "task": [300, 300, 150, 180, 0, 90]}}
    p = ProgramBuilder()
    p.movel(p.approach(PT["TANK_INSERT"], 30), label="진입")
    p.movel(PT["TANK_INSERT"], label="내려감")
    p.vacuum("off")
    p.movel(p.approach(PT["TANK_INSERT"], 30), label="올라옴")
    p.movel(PT["OTHER"])
    ts = [c["type"] for c in p.commands]
    check("진입 → 보정 → 내려감 순서", ts == ["movel", "vision_guide", "movel", "vacuum", "movel", "movel"], ts)
    check("이 점 직선 이동에만 보정 표시", [c.get("guide") for c in p.commands if c["type"] == "movel"] == ["TANK_INSERT"] * 3 + [None])
    PT["TANK_INSERT"]["vision_guide"] = False
    p = ProgramBuilder()
    p.movel(p.approach(PT["TANK_INSERT"], 30))
    p.movel(PT["TANK_INSERT"])
    check("끄면(기본) 보정 없음", [c["type"] for c in p.commands] == ["movel", "movel"] and not any(c.get("guide") for c in p.commands))

    print("4. 실행기: 보정한 만큼 이후 이동에 적용")
    from core.executor import ProgramRunner

    class R2(FakeRobot):
        def add_abort_hook(self, fn):
            pass
    rr = R2()
    run = ProgramRunner(rr)
    run.guide = lambda robot, ab, point=None: {"dx": 1.0, "dy": -2.0, "dth": 3.0}
    ok, _ = run._exec({"type": "vision_guide", "point": "TANK_INSERT"})
    run._exec({"type": "movel", "tpos": [500, 380, 150, 180, 0, 90], "guide": "TANK_INSERT"})
    a = rr.moves[-1]
    run._exec({"type": "movel", "tpos": [300, 300, 150, 180, 0, 90]})
    b = rr.moves[-1]
    check("보정 단계 성공", ok)
    check("보정 표시 이동은 옮겨서", abs(a[0] - 501) < 1e-6 and abs(a[1] - 378) < 1e-6 and a[2] == 150, a)
    check("다른 점은 그대로", b == [300, 300, 150, 180, 0, 90], b)

    def boom(robot, ab, point=None):
        raise g.GuideError("놓는 위치 보정: 부품을 못 찾음")
    run.guide = boom
    ok, msg = run._exec({"type": "vision_guide", "point": "TANK_INSERT"})
    check("못 찾으면 그 단계 실패 (프로그램 정지)", not ok and "못 찾음" in msg, msg)
    run.guide = None
    ok, msg = run._exec({"type": "vision_guide", "point": "TANK_INSERT"})
    check("작업 자리 카메라 없으면 실패", not ok)

    # 12/16 넣으며 다시 재기: 35·20 mm 에서 다시 재고 고침, 한도 넘으면 멈춤
    import json as _j
    cal = {"J": [[-5.35, 0.0], [-0.075, 4.425]], "Jr": [0.625, 0.45], "kth": 0.9375, "px_per_mm": 4.87, "h": -1.0, "rot": True}

    class SV:
        cfg = dict(g.DEFAULTS, guide_cal=None, guide_meas_mm=50, guide_settle_s=0)
        low = {35: 7.0, 20: -2.4}
        fix = True

        def href_heights(self, k):
            return [35, 20]

        def href_z(self, k):
            return {50: 50.0, 35: 35.0, 20: 20.0}

        def guide_measure(self, settle=0, at_h=None, key=None):
            if at_h is None:
                return {"ok": True, "ex": 0, "ey": 0, "eth": 0, "ref": "정답 사진", "ref_key": "main", "tone_diff": 1, "tank_diff": 1}
            self.seen = getattr(self, "seen", {})
            k = int(at_h)
            self.seen[k] = self.seen.get(k, 0) + 1
            ex = self.low[k] if self.seen[k] == 1 else (0.0 if self.fix else self.low[k])   # 고친 뒤 다시 재면 맞음 (fix=False 면 그대로 어긋남)
            return {"ok": True, "ex": ex, "ey": 0, "eth": 0}

    class SR:
        def __init__(s):
            s.moves = []

        def movel(s, p, vel=None, acc=None, abort=None):
            s.moves.append(list(p))
            return True, ""

    sv = SV()
    sv.cfg["guide_cal"] = cal
    ho, fs = g.height_ok, g.FIRST_SETTLE_S
    g.height_ok, g.FIRST_SETTLE_S = (lambda c: True), 0
    try:
        sr = SR()
        steps = [(35, [0, 0, 35, 180, 0, 180]), (20, [0, 0, 20, 180, 0, 180])]
        try:
            res = g.run(sv, sr, None, None, start=[0, 0, 50, 180, 0, 180], steps=steps)
        except Exception as e:
            res = {"err": str(e)}
        check("넣으며 35·20 mm 로 내려가며 잼", [round(m[2]) for m in sr.moves][-1] == 20 and any(round(m[2]) == 35 for m in sr.moves), sr.moves)
        check("35 mm 에서 고친 양이 결과에 들어감", abs(abs(res.get("dx", 0)) - 1.31) < 0.2, res)
        sv2 = SV()
        sv2.cfg = sv.cfg
        sv2.low, sv2.fix = {35: 7.0, 20: 0.0}, False
        try:
            g.run(sv2, SR(), None, None, start=[0, 0, 50, 180, 0, 180], steps=steps)
            stopped = ""
        except g.GuideError as e:
            stopped = str(e)
        check("1 mm 남짓 남고 옮겨도 그대로면 멈추지 않고 넣음", stopped == "", stopped)
        sv.seen = {}
        sv.low = {35: 30.0, 20: 0.0}
        sr3 = SR()
        try:
            g.run(sv, sr3, None, None, start=[0, 0, 50, 180, 0, 180], steps=steps)
            stopped = ""
        except g.GuideError as e:
            stopped = str(e)
        zs3 = [round(m[2]) for m in sr3.moves]
        check("내려가며 3 mm 넘게 어긋나면 위로 올라가 다시 맞추고 넣음", stopped == "" and 50 in zs3[1:] and zs3[-1] == 20, (stopped, zs3))
        sv.seen = {}
        sv.low = {35: 200.0, 20: 0.0}
        sr5 = SR()
        try:
            r5 = g.run(sv, sr5, None, None, start=[0, 0, 50, 180, 0, 180], steps=steps)
            stopped = ""
        except g.GuideError as e:
            r5, stopped = {}, str(e)
        check("15 mm 넘게(잘못 읽음) 나오면 따라가지 않고 다시 재서 넣음", stopped == "" and max(abs(m[0]) for m in sr5.moves) < 15, (stopped, r5))
    finally:
        g.height_ok, g.FIRST_SETTLE_S = ho, fs

    # 12/21 정답 사진(템플릿)으로 못 찾으면 YOLO 위치로 맞춤 (색 섞인 팩)
    import core.vision as V

    class Seg:
        r = {"ok": True, "ex": 10.7, "ey": -4.4, "eth": 1.0, "seg": {}}

        def measure(self, raw, **kw):
            return dict(self.r)
    vv = V.Vision.__new__(V.Vision)
    vv.cfg, vv.seg = dict(g.DEFAULTS, guide_cal=cal, guide_method="both", guide_meas_mm=50, guide_settle_s=0), Seg()
    img = np.zeros((720, 1280, 3), np.uint8)
    bad = {"ok": False, "why": "부품을 못 찾음", "ref": "다른 색 1", "ref_key": "a"}
    r = vv._guide_seg(img, dict(bad), None)
    check("템플릿 못 찾음 + YOLO 찾음 → YOLO 위치, 회전 0", r["ok"] and r["ex"] == 10.7 and r["eth"] == 0 and r["ref_key"] == "a" and r.get("tpl_why"), r)
    r = vv._guide_seg(img, {"ok": True, "ex": 1.0, "ey": 1.0, "eth": 2.0, "ref": "x"}, None)
    check("템플릿이 찾으면 예전 그대로", r["ex"] == 1.0 and r["eth"] == 2.0 and not r.get("tpl_why"), r)
    r = vv._guide_seg(img, {"ok": False, "why": "카메라가 움직임"}, None)
    check("비교한 정답 사진이 없으면 YOLO 로 대신하지 않음", not r["ok"], r)
    vv.seg.r = {"ok": False, "why": "x"}
    check("둘 다 못 찾으면 못 잼", not vv._guide_seg(img, dict(bad), None)["ok"])

    class MV(SV):                              # 템플릿은 늘 못 찾음, YOLO 는 로봇이 옮긴 만큼 줄어듦
        def guide_measure(self, settle=0, at_h=None, key=None):
            t = self.guide_tot
            vv.seg.r = {"ok": True, "ex": 21.4 - 5.35 * abs(t[0]), "ey": 0.0, "eth": 0.0, "seg": {}}
            return vv._guide_seg(img, dict(bad), at_h)
    mv, sr6, logs = MV(), SR(), []
    mv.cfg = dict(vv.cfg)
    g.height_ok, g.FIRST_SETTLE_S = (lambda c: True), 0
    try:
        res = g.run(mv, sr6, None, logs.append, start=[0, 0, 50, 180, 0, 180], steps=steps)
    finally:
        g.height_ok, g.FIRST_SETTLE_S = ho, fs
    check("YOLO 만으로 4 mm 고치고 35·20 mm 까지 내려감", abs(abs(res["dx"]) - 4.0) < 0.3 and round(sr6.moves[-1][2]) == 20
          and not res.get("gave_up") and any("YOLO 위치로 맞춤" in x for x in logs), (res, logs[-4:]))

    # 12/21 색 섞인 팩: [잘 들어감]을 눌러도 학습 제외
    import tempfile
    import time as _t
    from core import vision_seg as vs
    tmp = tempfile.mkdtemp(prefix="insmix_")
    os.makedirs(os.path.join(tmp, "insert_check"))
    added = []
    keep = (g.run, vs.add_ok_samples)
    vs.add_ok_samples = lambda *a: added.append(a[1]) or 1

    class Cam2:
        running = True

        def fresh(self, *a):
            return img

    class Rb:
        rid = "R2"
    lay = [{}]

    def fake(v, *a, **k):
        v.seg_run_start()
        v._seg_run = [{"h": 20.0, "raw": [1.0, 2.0], "tot": [0.0, 0.0], "pack": "black", "tank": "black"}]
        v._layer_rows = [(_t.time(), lay[0])]
        return {"dx": 0.0, "dy": 0.0, "dth": 0.0, "tries": 1}
    g.run = fake
    try:
        for name, col, n in (("섞임", {"engine": "black", "trans": "black", "cool": "blue"}, 0), ("같은 색", {"engine": "black", "trans": "black", "cool": "black"}, 1),
                             ("냉각팩 색 못 읽음", {"engine": "black", "trans": "black", "cool": "?"}, 1)):
            vi = V.Vision.__new__(V.Vision)
            vi.dir, vi.cfg, vi.cam, vi.guide_last = tmp, dict(vv.cfg), Cam2(), {}
            lay[0] = col
            added.clear()
            vi.guide_run(Rb())
            vi.insert_shot("시험")
            for _ in range(100):
                if getattr(vi, "insert_last", None):
                    break
                _t.sleep(0.05)
            rr = vi.insert_mark(vi.insert_last["stamp"], True)
            check(f"{name} → [잘 들어감] 학습 {n}번", len(added) == n and bool(vi.insert_last["mixed"]) == (n == 0) and ("학습 제외" in rr["msg"]) == (n == 0),
                  (added, rr))
        check("넣기 결과 표에도 섞인 팩은 안 셈", vs.SegTrainer(tmp).counts() == {"black/black": {"ok": 2, "ng": 0, "new_ok": 0, "new_ng": 0}}, vs.SegTrainer(tmp).counts())
    finally:
        g.run, vs.add_ok_samples = keep

    print(f"\n결과: {PASS} 통과 / {FAIL} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
