"""
비전 시험 (가짜 카메라 + 가상 PLC, 실기·카메라 불필요)
    python tests/test_vision.py
"""
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="vistest_한글_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from core import vision  # noqa: E402
from core.manager import RobotManager  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=10.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


W, H = 1280, 720
rng = np.random.default_rng(1)
NOISE_BG = cv2.GaussianBlur(rng.integers(50, 110, (H, W, 3), dtype=np.uint8), (9, 9), 0)


def scene(gear=True, pack=True, gear_dx=0, gain=1.0, seed=0):
    """회색 판 위에 부품 2개: 변속기(무늬 있음), 냉각팩(민무늬 파랑)"""
    img = NOISE_BG.copy()
    if gear:
        x = 300 + gear_dx
        cv2.rectangle(img, (x, 200), (x + 200, 400), (150, 150, 150), -1)
        cv2.circle(img, (x + 100, 300), 70, (40, 40, 40), 12)
        cv2.circle(img, (x + 60, 250), 12, (200, 200, 200), -1)
    if pack:
        cv2.rectangle(img, (800, 250), (950, 400), (180, 90, 30), -1)
    f = img.astype(np.float32) * gain + np.random.default_rng(seed).normal(0, 3, img.shape)
    return np.clip(f, 0, 255).astype(np.uint8)


ROIS = [{"name": "변속기", "rect": [290 / W, 190 / H, 220 / W, 220 / H]},
        {"name": "냉각팩", "rect": [810 / W, 260 / H, 130 / W, 130 / H]}]


class FakeCap:
    img = scene()
    alive = True
    make = None          # 움직이는 화면 (시간 → 사진)

    def read(self):
        time.sleep(0.02)
        if FakeCap.make and FakeCap.alive:
            return True, FakeCap.make(time.time())
        return (True, FakeCap.img.copy()) if FakeCap.alive else (False, None)

    def get(self, p):
        return 1.0

    def set(self, p, v):
        return p != cv2.CAP_PROP_EXPOSURE

    def release(self):
        pass


def opener(i, w, h):
    return (FakeCap(), "") if FakeCap.alive else (None, "카메라 없음")


def rules():
    print("1. 판정 규칙")
    cfg = vision.norm_cfg({"rois": ROIS})
    ref = scene()

    def j(**k):
        return vision.judge_images(ref, scene(seed=5, **k), cfg)
    r = j()
    check("정상 → PASS", r["result"] == 1, r)
    for g in (0.75, 1.3):
        r = j(gain=g)
        check(f"밝기 x{g} 정상 → PASS", r["result"] == 1, r)
    r = j(gear=False)
    check("변속기 빠짐 → NG, 변속기만", r["result"] == 2 and [p["name"] for p in r["parts"] if not p["ok"]] == ["변속기"], r)
    r = j(pack=False)
    check("냉각팩(민무늬) 빠짐 → NG, 냉각팩만", r["result"] == 2 and [p["name"] for p in r["parts"] if not p["ok"]] == ["냉각팩"], r)
    r = j(gear=False, gain=1.3)
    check("밝아진 상태에서 빠짐 → NG", r["result"] == 2, r)
    ca = vision.norm_cfg({"rois": [ROIS[0], {**ROIS[1], "asm": True}]})       # 냉각팩 = ST1 조립 부위로 표시
    check("조립 부위 표시 저장", ca["rois"][1].get("asm") is True and "asm" not in ca["rois"][0], ca["rois"])
    r = vision.judge_images(ref, scene(seed=5, pack=False), ca)
    check("조립 부위 틀림 → 조립불량 NG 4", r["result"] == 4, r)
    r = vision.judge_images(ref, scene(seed=5, gear=False), ca)
    check("다른 부품만 틀림 → NG 2", r["result"] == 2, r)
    r = vision.judge_images(ref, scene(seed=5, gear=False, pack=False), ca)
    check("둘 다 틀림 → 조립불량 NG 4 우선", r["result"] == 4, r)
    check("조립불량 NG 글자", vision.RESULT_TEXT[4] == "조립불량 NG")
    r = vision.only_asm(vision.judge_images(ref, scene(seed=5, gear=False), ca), ca)
    check("도착 검사: 변속기(ST2) 없음 무시 → PASS", r["result"] == 1 and [p["name"] for p in r["parts"]] == ["냉각팩"], r)
    r = vision.only_asm(vision.judge_images(ref, scene(seed=5, gear=False, pack=False), ca), ca)
    check("도착 검사: 조립 부위 없음 → 4", r["result"] == 4, r)
    check("도착 검사: ST1 조립 네모 없으면 판정 불가", vision.only_asm(vision.judge_images(ref, scene(seed=5), cfg), cfg)["result"] == 3)
    r = j(gear_dx=6)
    check("6픽셀 밀림 (허용 안) → PASS", r["result"] == 1, r)
    r = j(gear_dx=28)
    check("28픽셀 밀림 → NG 위치 틀어짐", r["result"] == 2 and "위치 틀어짐" in r["msg"], r)
    for adj in ({"adj_dark": 2.5}, {"adj_dark": 2.0, "adj_contrast": 1.4, "adj_bright": 20}, {"adj_bright": -30}):
        c2 = vision.norm_cfg({"rois": ROIS, **adj})
        rs = [vision.judge_images(ref, scene(seed=5, **k), c2)["result"] for k in ({}, {"gain": 1.3}, {"gear": False}, {"pack": False}, {"gear_dx": 28})]
        check(f"화면 보정 {adj}: 정상 PASS, 빠짐·틀어짐 NG", rs == [1, 1, 2, 2, 2], rs)
    white()
    zc = vision.norm_cfg({"zoom": [200 / W, 120 / H, 800 / W, 400 / H],
                          "rois": [{"name": r["name"], "rect": [(r["rect"][0] * W - 200) / 800, (r["rect"][1] * H - 120) / 400, r["rect"][2] * W / 800, r["rect"][3] * H / 400]} for r in ROIS]})
    rs = [vision.judge_images(ref, scene(seed=5, **k), zc)["result"] for k in ({}, {"gain": 1.3}, {"gear": False}, {"pack": False}, {"gear_dx": 28})]
    check("확대한 곳 안 네모: 정상 PASS, 빠짐·틀어짐 NG", rs == [1, 1, 2, 2, 2], rs)
    check("확대 = 원본 해상도로 자름", vision.crop(ref, zc).shape[:2] == (400, 800) and vision.crop(ref, cfg) is ref)
    check("보정 없음 → 원본 그대로", vision.correct(ref, cfg) is ref)
    check("밝은 곳 어둡게 → 어두워짐", vision.correct(ref, vision.norm_cfg({"adj_dark": 2})).mean() < ref.mean())
    def dark(seed, dx=0, pack=True):              # 같은 모양, 색만 검은 변속기 (색이 다른 정상 부품)
        img = scene(gear=False, pack=pack, seed=seed)
        x = 300 + dx
        cv2.rectangle(img, (x, 200), (x + 200, 400), (35, 35, 35), -1)
        cv2.circle(img, (x + 100, 300), 70, (190, 190, 190), 12)
        cv2.circle(img, (x + 60, 250), 12, (90, 90, 90), -1)
        return img
    check("색 다른 정상 부품: 기준 1장이면 NG", vision.judge_images(ref, dark(5), cfg)["result"] == 2)
    alt = dark(1)
    rs = [vision.judge_multi(ref, [alt], c, cfg) for c in (dark(5), scene(seed=5), scene(gear=False, seed=5), dark(5, pack=False), dark(5, dx=28))]
    check("추가 기준: 검은·흰 정상 PASS, 빠짐·다른 부품 빠짐·틀어짐 NG", [r["result"] for r in rs] == [1, 1, 2, 2, 2], [(r["result"], r["msg"]) for r in rs])
    check("추가 기준과 맞으면 메시지에 표시", "추가 기준 1번" in rs[0]["msg"] and rs[0]["parts"][0].get("ref") == 1, rs[0]["msg"])
    check("추가 기준 없으면 그대로", vision.judge_multi(ref, [], dark(5), cfg)["result"] == 2)

    # 카메라 흔들림: 화면 전체가 옮겨지고 살짝 돌아감 (제품·배경 같이)
    def cam(img, dx, dy, deg):
        M = cv2.getRotationMatrix2D((W / 2, H / 2), deg, 1.0)
        M[:, 2] += (dx, dy)
        return cv2.warpAffine(img, M, (W, H), borderMode=cv2.BORDER_REFLECT)
    def frame(img):                                # 실제 화면처럼 배경에 프레임·레일·케이블 (제품 자리 밖)
        img = img.copy()
        r = np.random.default_rng(7)
        for _ in range(60):
            x, y = int(r.integers(0, W)), int(r.integers(0, H))
            if 250 < x < 1000 and 150 < y < 460:
                continue
            c = tuple(int(v) for v in r.integers(0, 255, 3))
            if r.random() < 0.5:
                cv2.rectangle(img, (x, y), (x + int(r.integers(10, 80)), y + int(r.integers(10, 80))), c, -1)
            else:
                cv2.line(img, (x, y), (x + int(r.integers(-150, 150)), y + int(r.integers(-150, 150))), c, int(r.integers(2, 8)))
        return img
    sref = frame(ref)
    off = vision.norm_cfg({**cfg, "align": False})
    rs = [vision.judge_images(sref, cam(frame(scene(seed=5, **k)), 22, -14, 1.0), cfg) for k in ({}, {"gear": False}, {"pack": False})]
    check("흔들림 보정: 22·-14픽셀·1° 움직여도 정상 PASS, 빠짐 NG", [r["result"] for r in rs] == [1, 2, 2], [(r["result"], r["msg"]) for r in rs])
    al = rs[0].get("align") or {}
    check("흔들림 보정: 움직인 양을 알려 줌", al.get("ok") and abs(al["deg"] - 1.0) < 0.3 and abs(al["dx"] - 22) < 3 and abs(al["dy"] + 14) < 3 and al["move"] > 15 and "흔들림 보정" in rs[0]["msg"], al)
    check("보정 끄면 같은 사진이 PASS 아님", vision.judge_images(sref, cam(frame(scene(seed=5)), 22, -14, 1.0), off)["result"] != 1)
    r = vision.judge_images(sref, cam(frame(scene(seed=5)), 130, 0, 0), cfg)
    check("너무 많이 움직이면 판정 불가 (카메라 고정 안내)", r["result"] == 3 and "카메라" in r["msg"], r["msg"])
    # 컨베이어 추가 기준: 이동·회전·거리·기울기를 나눠서 알려 주고 맞춤
    cc = vision.norm_cfg({**cfg, "align_rects": [[0.0, 0.0, 0.18, 1.0], [0.8, 0.0, 0.2, 1.0]]})
    src = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    tilt = lambda img: cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, np.float32([[20, 10], [W - 20, -10], [W, H + 10], [0, H - 10]])), (W, H), borderMode=cv2.BORDER_REFLECT)
    r = vision.judge_images(sref, tilt(frame(scene(seed=5))), cc)
    al = r.get("align", {})
    check("컨베이어 기준: 기울어진 카메라 → '기울기'로 알고 맞춰서 PASS", r["result"] == 1 and al.get("base") == "컨베이어" and any(k.startswith("기울기") for k in al.get("kinds", [])), (r["msg"], {k: al.get(k) for k in ("kinds", "how", "tilt_x")}))
    near = lambda img: cv2.warpAffine(img, cv2.getRotationMatrix2D((W / 2, H / 2), 0, 1.04), (W, H), borderMode=cv2.BORDER_REFLECT)
    r = vision.judge_images(sref, near(frame(scene(seed=5))), cc)
    al = r.get("align", {})
    check("컨베이어 기준: 카메라가 가까워짐 → '거리'로 알고 PASS", r["result"] == 1 and any(k.startswith("거리") for k in al.get("kinds", [])), (r["msg"], al.get("kinds")))
    r = vision.judge_images(sref, cam(frame(scene(seed=5)), 22, -14, 1.0), cc)
    al = r.get("align", {})
    check("컨베이어 기준: 이동·회전만 → 기울기·거리 아님", r["result"] == 1 and "이동" in al.get("kinds", []) and "회전" in al.get("kinds", []) and not any(k.startswith(("기울기", "거리")) for k in al["kinds"]), al.get("kinds"))
    r = vision.judge_images(sref, frame(scene(seed=5)), cfg)
    check("안 움직였으면 보정 안 함", r["result"] == 1 and (r.get("align") or {}).get("move", 99) < 1.5 and "흔들림" not in r["msg"], r.get("align"))

    # 탱크(기준 부품): 제품 전체가 컨베이어 위에서 조금 다른 자리에 옴
    def product(dx, gear=True, pack=True, pack_dx=0):
        img = NOISE_BG.copy()
        if gear:
            x = 300 + dx
            cv2.rectangle(img, (x, 200), (x + 200, 400), (150, 150, 150), -1)
            cv2.circle(img, (x + 100, 300), 70, (40, 40, 40), 12)
            cv2.circle(img, (x + 60, 250), 12, (200, 200, 200), -1)
        if pack:
            cv2.rectangle(img, (800 + dx + pack_dx, 250), (950 + dx + pack_dx, 400), (180, 90, 30), -1)
        return np.clip(img.astype(np.float32) + np.random.default_rng(5).normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    anc = vision.norm_cfg({**cfg, "anchor": "변속기", "search_px": 20})
    noanc = vision.norm_cfg({**cfg, "search_px": 20})
    check("기준 부품 이름은 네모 중 하나만", anc["anchor"] == "변속기" and vision.norm_cfg({**cfg, "anchor": "없는것"})["anchor"] == "")
    rs = [vision.judge_images(ref, product(*a, **k), anc) for a, k in (((60,), {}), ((60,), {"pack": False}), ((60,), {"pack_dx": 70}), ((-50,), {}))]
    check("탱크 기준: 제품이 60·-50픽셀 와도 PASS, 다른 부품 빠짐·틀어짐 NG", [r["result"] for r in rs] == [1, 2, 2, 1], [(r["result"], r["msg"]) for r in rs])
    check("탱크 기준: 탱크 위치를 알려 줌", "탱크 위치 +60" in rs[0]["msg"] and rs[0]["parts"][1]["ox"] == 60, rs[0]["msg"])
    check("탱크 기준 없으면 같은 사진이 NG", vision.judge_images(ref, product(60), noanc)["result"] == 2)
    check("탱크 없으면 NG", vision.judge_images(ref, product(60, gear=False), anc)["result"] == 2)
    # 탱크 네모 안에 파워팩 네모: 파워팩 색이 바뀌어도 탱크는 정상, 파워팩만 따로 판정
    TW = [{"name": "탱크", "rect": [280 / W, 180 / H, 700 / W, 240 / H]}, {"name": "팩", "rect": [790 / W, 240 / H, 170 / W, 170 / H]}]
    def tankscene(pack_col=(180, 90, 30), pack=True):
        img = NOISE_BG.copy()
        cv2.rectangle(img, (300, 200), (960, 400), (150, 150, 150), -1)
        cv2.circle(img, (400, 300), 70, (40, 40, 40), 12)
        cv2.circle(img, (360, 250), 12, (200, 200, 200), -1)
        if pack:
            cv2.rectangle(img, (800, 250), (950, 390), pack_col, -1)
            cv2.circle(img, (875, 320), 15, (20, 20, 20), -1)
        return np.clip(img.astype(np.float32) + np.random.default_rng(5).normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    tc = vision.norm_cfg({"rois": TW, "anchor": "탱크"})
    tref = tankscene()
    r1 = vision.judge_images(tref, tankscene((235, 235, 235)), tc)
    check("팩 색만 바뀜: 탱크는 정상, 팩만 NG", [p["ok"] for p in r1["parts"]] == [True, False], r1["msg"])
    r2 = vision.judge_multi(tref, [tankscene((235, 235, 235))], tankscene((235, 235, 235)), tc)
    check("팩 다른 색을 추가 기준으로 → PASS", r2["result"] == 1, r2["msg"])
    r3 = vision.judge_multi(tref, [tankscene((235, 235, 235))], tankscene(pack=False), tc)
    check("추가 기준 있어도 팩 빠지면 NG", r3["result"] == 2 and [p["ok"] for p in r3["parts"]] == [True, False], r3["msg"])
    # ST1 조립 누락: 탱크 중간 바디가 없음 (12-15 Dan 시나리오). 탱크 네모에 기준+ST1 조립 둘 다 → 조립불량 NG 4
    def nobody():
        img = tankscene()
        img[200:401, 480:780] = NOISE_BG[200:401, 480:780]
        return img
    ta = vision.norm_cfg({"rois": [{**TW[0], "asm": True}, TW[1]], "anchor": "탱크"})
    r4 = vision.judge_images(tref, nobody(), ta)
    check("탱크 중간 바디 없음 + 탱크에 ST1 조립 → 4", r4["result"] == 4 and not r4["parts"][0]["ok"], r4["msg"])
    r5 = vision.judge_multi(tref, [tankscene((235, 235, 235))], nobody(), ta)
    check("추가 기준 있어도 바디 없음 → 4", r5["result"] == 4, r5["msg"])
    check("ST1 조립 표시 없으면 같은 사진이 NG 2", vision.judge_images(tref, nobody(), tc)["result"] == 2)
    # 조립불량 사진과 비교: 정상 기준보다 조립불량 사진과 더 비슷하면 4, 정상은 그대로
    rp = vision.judge_multi(tref, [], tankscene(), ta)
    check("정상 + 조립불량 사진 있음 → 그대로 PASS", vision.check_asm_negatives(rp, [tref], [nobody()], tankscene(), ta)["result"] == 1)
    rn = vision.judge_multi(tref, [], nobody(), ta)
    rn = {**rn, "result": 1, "parts": [{**q, "ok": True} for q in rn["parts"]]}   # 정상으로 잘못 본 경우를 만들어 봄
    rn["parts"][0]["score"] = 0.8
    rq = vision.check_asm_negatives(rn, [tref], [nobody()], nobody(), ta)
    check("정상으로 봤어도 조립불량 사진과 더 비슷 → 4", rq["result"] == 4 and "조립불량 사진" in rq["msg"], rq["msg"])
    check("조립불량 사진 없으면 그대로", vision.check_asm_negatives(rn, [tref], [], nobody(), ta)["result"] == 1)
    img = vision.annotate(product(60), anc, rs[0])
    check("판정 사진의 네모가 찾은 자리에", img.shape == ref.shape)
    check("기준 사진 없음 → 판정 불가", vision.judge_images(None, ref, cfg)["result"] == 3)
    check("네모 없음 → 판정 불가", vision.judge_images(ref, ref, vision.norm_cfg({}))["result"] == 3)
    check("화면 없음 → 판정 불가", vision.judge_images(ref, None, cfg)["result"] == 3)
    check("해상도 다름 → 판정 불가", vision.judge_images(ref, ref[:480, :640], cfg)["result"] == 3)
    check("캄캄함 → 판정 불가", vision.judge_images(ref, np.zeros_like(ref), cfg)["result"] == 3)
    check("하얗게 날아감 → 판정 불가", vision.judge_images(ref, np.full_like(ref, 255), cfg)["result"] == 3)


def white():
    """실제 ST2 모양: 하얀 판 위 연한 하늘색 원통. 조명이 바뀌어도 있으면 PASS, 없으면 NG"""
    def plate(part=True, dx=0, top=(250, 235, 200), side=(215, 175, 150), seed=3):
        img = NOISE_BG.copy()
        cv2.rectangle(img, (500, 240), (860, 600), (255, 248, 254), -1)
        if part:
            cv2.circle(img, (675 + dx, 425), 55, side, -1)
            cv2.circle(img, (675 + dx, 395), 55, top, -1)
        return np.clip(img + np.random.default_rng(seed).normal(0, 2, img.shape), 0, 255).astype(np.uint8)
    rect = [610 / W, 330 / H, 130 / W, 160 / H]
    bright = {"top": (255, 255, 222), "side": (235, 205, 185)}
    for a, b in (({}, bright), (bright, {})):
        for tol in vision.TOL:
            for adj in ({}, {"adj_dark": 2.5, "adj_bright": -16, "adj_contrast": 0.9}):
                c = vision.norm_cfg({"rois": [{"name": "원통", "rect": rect, "tol": tol}], **adj})
                ref = plate(**a)
                rs = [vision.judge_images(ref, x, c)["result"] for x in (plate(**a, seed=7), plate(**b, seed=7), plate(False, seed=7), plate(dx=32, **b, seed=7))]
                check(f"하얀 판 {tol} 보정{len(adj)} 기준{'밝음' if a else '보통'}: 정상·조명 변화 PASS, 빠짐·밀림 NG", rs == [1, 1, 2, 2], rs)
    c = vision.norm_cfg({"rois": [{"name": "흰", "rect": [560 / W, 290 / H, 30 / W, 30 / H]}]})
    check("바탕과 같은 흰 네모 → PASS 대신 판정 불가", vision.judge_images(plate(), plate(), c)["result"] == 3)
    check("옛 설정(min_score 0.5) → 새 기준 0.7", vision.norm_cfg({"min_score": 0.5})["min_match"] == 0.7)


def camera():
    print("2. 카메라·사진 저장 (한글 경로)")
    v = vision.Vision(os.path.join(TMP, "비전"), opener)
    check("기본은 꺼짐", not v.cam.running)
    try:
        v.capture("normal")
        check("꺼진 채 촬영 거부", False)
    except ValueError:
        check("꺼진 채 촬영 거부", True)
    v.start()
    check("화면 들어옴", wait(lambda: v.cam.frame()[0] is not None) and bool(v.frame_jpg()["img"]))
    for k in vision.LABELS:
        v.capture(k)
    check("정상/NG/조립불량NG/판정불가 저장", v.counts() == {"normal": 1, "ng": 1, "asm_ng": 1, "undecidable": 1}, v.counts())
    v.set_reference()
    v.set_reference()
    v.save({"rois": ROIS, "settle_s": 0})
    check("이전 기준 사진 보관", any(n.startswith("reference_이전") for n in os.listdir(v.dir)))
    samp = v.capture("normal")
    ds = v.last_capture_ds
    m = v.data.meta(ds) if ds else {}
    check("[사진 저장] 정상 → 학습 사진에도, 부품 모두 정상·확인함", ds and [p["state"] for p in m["parts"]] == ["ok", "ok"] and m["reviewed"], m)
    v.capture("ng")
    m2 = v.data.meta(v.last_capture_ds)
    check("[사진 저장] NG → 판정한 라벨(확인 전)", len(m2["parts"]) == 2 and not m2["reviewed"] and m2["source"] == "사진 저장(NG)", m2)
    sl = v.sample_list()
    check("저장한 사진 목록", len(sl) == 6 and sl[0]["label"] == "NG" and v.sample_img(sl[0]["id"], 200), sl[:1])
    nid = v.sample_relabel(sl[0]["id"], "asm_ng")
    sl2 = v.sample_list()
    check("저장한 사진 종류 바꾸기 NG → 조립불량NG", nid.startswith("asm_ng/조립불량NG_") and sl2[0]["id"] == nid and v.counts()["asm_ng"] == 2 and v.counts()["ng"] == 1, sl2[:1])
    v.sample_relabel(nid, "ng")
    check("다시 NG 로", v.counts()["ng"] == 2 and v.counts()["asm_ng"] == 1)
    c0 = v.counts()["ng"]
    n = v.sample_remove([sl[0]["id"]])
    check("저장한 사진 빼기 → samples_예전 + 학습 사진도 dataset_예전", n == 1 and v.counts()["ng"] == c0 - 1
          and os.path.isdir(os.path.join(v.dir, "samples_예전", "ng")) and os.path.exists(os.path.join(v.dir, "dataset_예전", "meta", v.last_capture_ds + ".json")))
    try:
        v.sample_remove(["normal/../../x.png"])
        check("이상한 저장 사진 이름 거부", False)
    except ValueError:
        check("이상한 저장 사진 이름 거부", True)
    old = v.ref
    v.reference_from_file(samp)
    check("저장된 사진을 기준으로, 네모 유지", v.ref is not old and np.array_equal(v.ref, vision._read_img(v.ref_path)) and len(v.cfg["rois"]) == 2)

    def refused(path):
        before = v.ref
        try:
            v.reference_from_file(path)
            return False
        except ValueError:
            return v.ref is before
    r = v.judge()
    res = os.path.join(v.dir, "results")
    ds = v.data
    st = r.get("sample")
    check("판정마다 학습 사진·라벨 저장", st and os.path.exists(os.path.join(ds.img_dir, st + ".jpg")) and
          open(os.path.join(ds.lbl_dir, st + ".txt"), encoding="utf-8").read().split()[0] == "0" and r["labels"] == ["ok", "ok"], r)
    v.label(st, 1, "missing")
    lines = open(os.path.join(ds.lbl_dir, st + ".txt"), encoding="utf-8").read().split("\n")
    check("라벨 고치면 YOLO 파일·확인 표시 바뀜", lines[1].split()[0] == "3" and ds.meta(st)["reviewed"] and v.last["labels"] == ["ok", "missing"], lines)
    v.label(st, 0, "shifted")
    check("틀어짐 = '있음' 클래스", open(os.path.join(ds.lbl_dir, st + ".txt"), encoding="utf-8").read().split()[0] == "0")
    try:
        v.label("../x", 0, "ok")
        check("이상한 사진 이름 거부", False)
    except ValueError:
        check("이상한 사진 이름 거부", True)
    its = v.dataset_list()
    check("학습 사진 목록: 라벨·확인 표시", its and its[0]["stamp"] == st and its[0]["states"] == ["shifted", "missing"] and its[0]["reviewed"], its[:1])
    check("학습 사진 크게 보기·작은 사진", v.dataset_view(st)["img"] and v.dataset_thumb(st))
    r_extra = v.judge()
    n = v.dataset_remove([r_extra["sample"]])
    old = os.path.join(v.dir, "dataset_예전")
    check("학습에서 빼기: 사진·라벨·기록을 dataset_예전 으로", n == 1 and os.path.exists(os.path.join(old, "images", r_extra["sample"] + ".jpg"))
          and os.path.exists(os.path.join(old, "meta", r_extra["sample"] + ".json")) and not os.path.exists(os.path.join(ds.img_dir, r_extra["sample"] + ".jpg")))
    bx = os.path.join(v.dir, "dataset_boxed")
    check("박스 그린 사본 (dataset_boxed)", os.path.exists(os.path.join(bx, st + ".jpg")) and
          sorted(os.listdir(bx)) == sorted(os.listdir(ds.img_dir)), (len(os.listdir(bx)), len(os.listdir(ds.img_dir))))
    t0 = os.path.getmtime(os.path.join(bx, st + ".jpg"))
    time.sleep(0.05)
    v.label(st, 0, "ok")
    check("라벨 고치면 사본 다시 그림", os.path.getmtime(os.path.join(bx, st + ".jpg")) > t0)
    check("빼면 사본도 dataset_예전 으로", not os.path.exists(os.path.join(bx, r_extra["sample"] + ".jpg"))
          and os.path.exists(os.path.join(old, "boxed", r_extra["sample"] + ".jpg")))
    os.remove(os.path.join(bx, st + ".jpg"))
    check("없는 사본은 다시 채움", v.data.boxed_sync() >= 1 and os.path.exists(os.path.join(bx, st + ".jpg")))
    yst = v.yolo_state()
    check("학습 현황: 부품별 개수", yst["stats"]["usable"] >= 1 and yst["classes"] == ["1_ok", "1_missing", "2_ok", "2_missing"] and yst["model"] is None, yst["stats"])
    v.save({"method": "yolo"})
    r = v.judge()
    check("YOLO 모델 없으면 OpenCV 판정 그대로", r["result"] == 1 and "OpenCV 판정" in r["msg"], r)
    v.save({"method": "opencv"})
    check("판정 방식 기본은 opencv", vision.norm_cfg({})["method"] == "opencv" and vision.norm_cfg({"method": "x"})["method"] == "opencv")
    check("추가 기준 저장", v.add_alt_reference() == 1 and v.state()["alt_refs"] == 1 and len(v._alt_paths()) == 1)
    rl = v.ref_list()
    check("기준 사진 줄: 기준 + 다른 색", [x["label"] for x in rl][:2] == ["기준 사진 (지금 쓰는 것)", "다른 색 1"] and all(x["label"].startswith("이전 기준") for x in rl[2:]) and all(x["img"] for x in rl) and v.ref_view(rl[1]["id"]) and v.ref_view("없음") == "", [x["label"] for x in rl])
    pv = [x for x in rl if x["id"].startswith("prev:")]
    n_prev = len(pv)
    v.ref_restore(pv[-1]["id"])
    check("이전 기준을 다시 기준으로 (지금 것은 이전으로 남김)", len([x for x in v.ref_list() if x["id"].startswith("prev:")]) == n_prev and v.ref_view(pv[0]["id"]))
    check("네모 그려진 판정 사진은 거부", refused(os.path.join(res, os.listdir(res)[0])))
    small = os.path.join(v.dir, "작은.png")
    vision._write_img(small, scene()[:480, :640])
    check("크기 다른 사진 거부", refused(small))
    check("없는·사진 아닌 파일 거부", refused(os.path.join(v.dir, "x.png")) and refused(v.cfg_path))
    real, sent = vision._recycle, []
    vision._recycle = lambda paths: sent.extend(os.path.basename(p) for p in paths)      # 시험에서는 실제로 안 지움
    try:
        n = v.clear_photos("samples")
        check("저장 사진 지우기: 사진만, 기준은 그대로", n == sum(v.counts().values()) > 0 and not any(x.startswith("reference") for x in sent) and v.ref is not None, sent)
        sent.clear()
        v.clear_photos("ref")
        check("기준 사진 전부 지우기: 지금 + 이전 + 추가 기준", "reference.png" in sent and len(sent) > 2 and all(x.startswith(("reference", "추가기준")) for x in sent) and any(x.startswith("추가기준") for x in sent), sent)
        check("못 지웠으면 기준 유지", v.ref is not None)
        keep_path, v.ref_path = v.ref_path, v.ref_path + ".없음"
        keep_ref = v.ref
        v.clear_photos("ref")
        check("지워지면 기준 없음 → 판정 불가, 네모는 유지", v.ref is None and v.judge()["result"] == 3 and len(v.cfg["rois"]) == 2)
        v.ref_path, v.ref = keep_path, keep_ref
    finally:
        vision._recycle = real
    names = ["가상 카메라", "D435 RGB"]
    opened = []
    vn = vision.Vision(os.path.join(TMP, "이름"), lambda i, w, h: (opened.append(i), opener(i, w, h))[1], lambda: names)
    vn.save({"index": 1})
    vn.start()
    check("켜지면 장치 이름 기억", wait(lambda: vn.cfg["cam_name"] == "D435 RGB") and vn.cfg["index"] == 1, vn.cfg)
    vn.stop()
    names[:] = ["D435 RGB", "D435 Depth", "가상 카메라"]       # 다시 켰더니 번호가 바뀜
    opened.clear()
    vn.start()
    check("번호가 바뀌어도 이름으로 찾아 엶 (1 → 0)", wait(lambda: vn.cfg["index"] == 0) and opened[0] == 0 and vn.cam.name == "D435 RGB", (opened, vn.cfg))
    vn.stop()
    names[:] = ["가상 카메라"]                                  # 카메라 USB 가 빠짐
    opened.clear()
    vn.start()
    check("기억한 카메라가 없으면 다른 카메라를 안 열고 알려 줌", wait(lambda: "연결돼 있지 않습니다" in vn.cam.error) and opened == [], (opened, vn.cam.error))
    names[:] = ["D435 Depth", "D435 RGB", "가상 카메라"]       # 다시 꽂음
    check("다시 꽂으면 저절로 켜짐", wait(lambda: vn.cam.name == "D435 RGB" and vn.cfg["index"] == 1, 8), (opened, vn.cfg))
    vn.save({"index": 2})
    check("사람이 번호를 바꾸면 그 장치를 새로 기억", wait(lambda: vn.cfg["cam_name"] == "가상 카메라") and vn.cfg["index"] == 2, vn.cfg)
    vn.stop()
    v2 = vision.Vision(v.dir, opener)
    v.save({"zoom": [0.1, 0.1, 0.5, 0.5]})
    check("확대를 바꾸면 네모 비움, 기준 사진은 그대로", v.cfg["rois"] == [] and v.ref is not None and v.frame_jpg()["view"] == [640, 360])
    v.save({"zoom": [0, 0, 1, 1], "rois": ROIS})
    check("설정·기준 사진 다시 읽음", v2.ref is not None and len(v2.cfg["rois"]) == 2)
    check("지원 안 하는 항목 표시", v.props().get("exposure", {}).get("ok") is False and v.props()["gain"]["ok"])
    FakeCap.alive = False
    check("뽑히면 화면 없음", wait(lambda: v.cam.frame()[0] is None, 8))
    r = v.judge()
    check("뽑힌 채 판정 → 판정 불가", r["result"] == 3, r)
    FakeCap.alive = True
    check("다시 꽂으면 복구", wait(lambda: v.cam.frame()[0] is not None, 8))
    v.stop()
    check("끄기", not v.cam.running)


def gateway():
    print("3. CHECK 1 연결 (가상 PLC)")
    m = RobotManager(virtual_plc=True)
    check("기본 판정은 manual", config.K2_ST2_ADDR["check_mode"] == "manual")
    rid, rc = "R2", m.settings.robot("R2")
    rc.simulation, rc.enabled = True, True
    k = rc.k2
    for key, val in config.K2_ST2_ADDR.items():
        setattr(k, key, val)
    k.enabled, k.check_mode = True, "vision"
    k.color_ng = 0                            # 시험 그림은 부품 색이 원래 다름 (색 조합 NG 는 test_k2_color.py)
    m.vision = v = vision.Vision(os.path.join(TMP, "비전"), opener)
    m.connect(rid)
    m.k2.refresh()
    rd, w = m.plc.read, m.plc.write
    chk = m.k2.ch[rid].chk
    check("VSN_READY=1", wait(lambda: rd("D1069") == 1))

    def request():
        w("D1061", 7); w("D1063", 1); w("D1064", 1); w("D1060", 1)

    def finish():
        w("D1065", 1); w("D1060", 0); wait(lambda: rd("D1070") == 0); w("D1065", 0)
        return wait(lambda: rd("D1069") == 1)
    FakeCap.img = scene(seed=9)
    request()
    check("정상 → RESULT 1", wait(lambda: rd("D1070") == 1) and rd("D1074") == 1, v.last)
    finish()
    FakeCap.img = scene(pack=False, seed=9)
    time.sleep(0.2)
    request()
    check("냉각팩 빠짐 → RESULT 2", wait(lambda: rd("D1070") == 1) and rd("D1074") == 2, v.last)
    finish()
    v.save({"rois": [ROIS[0], {**ROIS[1], "asm": True}]})
    request()
    check("조립 부위 빠짐 → RESULT 4", wait(lambda: rd("D1070") == 1) and rd("D1074") == 4, v.last)
    finish()
    # 도착 검사 (CHECK_ID 3): ST1 조립 네모만 봄 - ST2 부품(변속기) 없음은 무시
    FakeCap.img = scene(gear=False, seed=9)
    time.sleep(0.2)
    w("D1061", 7); w("D1063", 3); w("D1064", 1); w("D1060", 1)
    check("도착 검사: ST2 부품 없어도 조립 부위 정상 → RESULT 1", wait(lambda: rd("D1070") == 1) and rd("D1074") == 1, v.last)
    finish()
    FakeCap.img = scene(gear=False, pack=False, seed=9)
    time.sleep(0.2)
    w("D1061", 7); w("D1063", 3); w("D1064", 1); w("D1060", 1)
    check("도착 검사: 조립 부위 빠짐 → RESULT 4", wait(lambda: rd("D1070") == 1) and rd("D1074") == 4, v.last)
    finish()
    FakeCap.img = scene(gear=False, seed=9)
    time.sleep(0.2)
    request()
    check("CHECK_ID 1 은 전체 판정 → ST2 부품 없음 NG 2", wait(lambda: rd("D1070") == 1) and rd("D1074") == 2, v.last)
    finish()
    FakeCap.img = scene(seed=9)
    v.save({"rois": ROIS})

    v.ref, keep = None, v.ref
    old = v.last
    request()
    wait(lambda: v.last is not old)
    time.sleep(0.3)
    check("판정 불가 → 게시 안 하고 사람 기다림", chk.state == "JUDGING" and rd("D1070") == 0)
    m.k2.check_result(rid, 1)
    check("사람이 PASS → RESULT 1", wait(lambda: rd("D1070") == 1) and rd("D1074") == 1)
    finish()
    v.ref = keep

    print("4. 제품이 멈출 때까지 기다림")
    t0 = time.time()
    FakeCap.make = lambda t: scene(gear_dx=max(0, int(200 - 200 * (t - t0))), seed=int(t * 50))   # 1초 동안 밀려와 멈춤
    request()
    check("1초 밀려와 멈춤 → PASS", wait(lambda: rd("D1070") == 1) and rd("D1074") == 1, v.last)
    check("멈춘 뒤(1초 이후)에 판정", time.time() - t0 > 1.0, time.time() - t0)
    finish()
    t1 = time.time()
    FakeCap.make = lambda t: scene(gear_dx=int(120 * abs((t - t1) % 2 - 1)), seed=int(t * 50))    # 계속 왔다갔다
    request()
    check("계속 움직임 → ERROR 3", wait(lambda: rd("D1070") == 1) and rd("D1074") == 3, v.last)
    check("3초 안팎에서 끝남", 2.8 < time.time() - t1 < 4.5, time.time() - t1)
    finish()
    FakeCap.make = lambda t: scene(gain=1.0 + 0.04 * np.sin(t * 6), seed=int(t * 50))             # 자동 노출 흔들림
    request()
    check("밝기만 조금 흔들림 → PASS", wait(lambda: rd("D1070") == 1) and rd("D1074") == 1, v.last)
    finish()
    t2 = time.time()
    FakeCap.make = lambda t: scene(gear_dx=int(25 * (t - t2)), seed=int(t * 50))                  # 아주 느린 이동
    request()
    check("천천히 움직여도 판정 안 함 → ERROR 3", wait(lambda: rd("D1070") == 1) and rd("D1074") == 3, v.last)
    finish()
    v.cfg["still_timeout_s"] = 0
    t3 = time.time()
    FakeCap.make = lambda t: scene(gear_dx=int(120 * abs((t - t3) % 2 - 1)), seed=int(t * 50))
    request()
    check("확인 끔(0) → 바로 판정", wait(lambda: rd("D1070") == 1, 2) and rd("D1074") in (1, 2), v.last)
    finish()
    v.cfg["still_timeout_s"] = 3.0
    FakeCap.make = None

    v.cfg["settle_s"] = 1.5
    FakeCap.img = scene(seed=9)
    request()
    wait(lambda: chk.state == "JUDGING")
    m.k2.check_result(rid, 2)
    check("카메라보다 사람이 먼저 NG → RESULT 2", wait(lambda: rd("D1070") == 1, 1.2) and rd("D1074") == 2)
    time.sleep(2.2)
    check("늦은 카메라 결과가 덮어쓰지 않음", rd("D1074") == 2)
    finish()

    FakeCap.img = scene(gear=False, seed=9)
    request()
    wait(lambda: chk.state == "JUDGING")
    w("D1060", 0)                                  # 취소 → 곧바로 수동 판정 검사
    wait(lambda: rd("D1069") == 1)
    k.check_mode = "manual"
    request()
    time.sleep(2.5)
    check("취소된 검사의 늦은 결과가 다음 검사에 안 들어감", chk.state == "JUDGING" and rd("D1070") == 0)
    m.k2.check_result(rid, 1)
    wait(lambda: rd("D1070") == 1)
    check("manual 은 예전과 같음", rd("D1074") == 1)
    finish()
    request()
    wait(lambda: chk.state == "JUDGING")
    check("화면에서 5 는 안 받음", not m.k2.check_result(rid, 5)[0])
    m.k2.check_result(rid, 4)
    check("화면에서 조립불량 NG → RESULT 4", wait(lambda: rd("D1070") == 1) and rd("D1074") == 4)
    finish()
    m.shutdown()
    check("종료 시 카메라 꺼짐", not v.cam.running)


if __name__ == "__main__":
    try:
        rules()
        camera()
        gateway()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)
