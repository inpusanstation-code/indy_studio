"""도착 검사(CHECK 3, ST1 조립만) 전용 비교 (2026-12-23)
왜: 12/14 기준 사진은 파워팩이 들어 있고 지금보다 56픽셀 위에 멈춘 탱크인 데다, 부품1 네모에 컨베이어 레일이 같이 들어 있어
    멀쩡한 검정 탱크도 0.81 안팎(기준 0.78), 차체 빠진 검정은 0.87 로 거꾸로 나왔다
    → 조금 비뚤거나 흔들리면 조립불량으로 잘못 봄 (12/23 10:44, 10:47, 11:12).
방법: 지금 멈추는 자리에서 찍은 '도착 때 모습' 사진(ref_arrival)에서 탱크만 감싼 네모로 비교한다. 멈춘 위치(위아래 ±150, 좌우 ±80픽셀)와
    비뚤어진 각도(±5.5°)를 같이 찾고, 맞는 첫 장이 아니라 가장 잘 맞는 장을 쓴다.
    정상 사진과 충분히 맞고(min), 조립불량 사진(samples/asm_ng)보다 뚜렷이 더 맞아야(margin) PASS.
    이 사진들은 파워팩이 없는 모습이라 투입 뒤 검사(CHECK 1·2) 기준에는 절대 섞지 않는다 (빈 자리가 정상이 되어 버림).
폴더: vision_data/ref_arrival/arrival.json + png (모두 reference.png 자리에 맞춰 둔 사진). 폴더를 치우면 예전 방식으로 돌아간다."""
import json
import os

import cv2
import numpy as np

K = 0.5                       # 반 크기로 비교 (점수는 같고 빠름)
SEARCH_X, SEARCH_Y = 80, 150  # 멈춘 위치를 찾는 범위 (원래 크기 픽셀). 좌우는 레일이 잡아 주므로 좁게
ANGLES = range(-5, 6)         # 비뚤어진 각도: 1° 간격으로 작게 찾고, 그 둘레 0.5° 를 다시 봄
LOST = 0.6                    # 이보다 덜 맞으면 탱크를 못 찾은 것 → 네모는 보통 멈추는 자리에 그림


def _half(img):
    return cv2.GaussianBlur(cv2.resize(img, None, fx=K, fy=K, interpolation=cv2.INTER_AREA), (3, 3), 0)


def _quarter(img):
    return cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)


class Ref:
    """비교할 사진 한 장. box = 탱크만 감싼 네모 [x0, y0, x1, y1] (원래 크기 픽셀), hole = 그 안에서 안 볼 파워팩 자리"""

    def __init__(self, name, img, box, hole):
        self.name = name
        self.b4 = [int(round(v * K / 2)) for v in box]
        self.b2 = [v * 2 for v in self.b4]
        self.img = _half(img)
        self.t2 = self.img[self.b2[1]:self.b2[3], self.b2[0]:self.b2[2]]
        self.t4 = _quarter(self.img)[self.b4[1]:self.b4[3], self.b4[0]:self.b4[2]]
        self.m2, self.m4 = self._mask(self.t2, box, hole, K), self._mask(self.t4, box, hole, K / 2)

    @staticmethod
    def _mask(tpl, box, hole, k):
        """파워팩 자리는 뺌: ST2 가 넣는 것이라 도착 때는 있든 없든 상관없음"""
        m = np.full(tpl.shape, 255, np.uint8)
        x0, y0, x1, y1 = [int(round((hole[i] - box[i % 2]) * k)) for i in range(4)]
        m[y0:y1, x0:x1] = 0
        return m


class ArrivalRefs:
    def __init__(self, folder):
        self.dir = folder
        self.min, self.margin, self.bad_box, self.bad_hole = 0.7, 0.1, None, None
        self.ok = []
        self._neg_src, self._negs = None, []

    def load(self, read_img, shape):
        """arrival.json 이 없으면 빈 채로 둠. 사진이 하나라도 이상하면 예외 → 부르는 쪽이 예전 방식을 씀"""
        self.ok = []
        p = os.path.join(self.dir, "arrival.json")
        if not os.path.exists(p):
            return self
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        ok = []
        for name in d["files"]:
            img = read_img(os.path.join(self.dir, name))
            if img is None or img.shape != shape:
                raise ValueError(f"도착 기준 사진을 못 읽음: {name}")
            ok.append(Ref(name, img, d["box"], d["hole"]))
        self.min, self.margin, self.bad_box, self.bad_hole = float(d["min"]), float(d["margin"]), d["bad_box"], d["bad_hole"]
        self.ok = ok
        return self

    def negs(self, images):
        """samples/asm_ng 사진 (목록이 바뀌었을 때만 다시 준비)"""
        if self._neg_src is None or len(images) != len(self._neg_src) or any(a is not b for a, b in zip(images, self._neg_src)):
            self._neg_src, self._negs = list(images), [Ref("asm_ng", x, self.bad_box, self.bad_hole) for x in images]
        return self._negs


def _gain(ref, cur, box):
    """네모 밖 배경의 채널별 밝기 비율 (기준/지금). 잴 곳이 없으면 None"""
    m = np.ones(ref.shape[:2], bool)
    m[box[1]:box[3], box[0]:box[2]] = False
    m &= (ref.max(axis=2) < 240) & (cur.max(axis=2) < 240) & (ref.min(axis=2) > 15) & (cur.min(axis=2) > 15)
    if m.sum() < 0.01 * m.size:
        return None
    return np.median(ref[m].astype(np.float32) / cur[m].astype(np.float32), axis=0)


def _match(img, tpl, mask, box, deg, rx, ry, at=(0, 0)):
    """img 를 네모 가운데를 축으로 deg 만큼 돌려서 tpl 을 찾음. 반환 (점수, 옮겨진 x, y)"""
    h, w = img.shape[:2]
    if deg:
        M = cv2.getRotationMatrix2D(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), deg, 1)
        img = cv2.warpAffine(img, M, (w, h), borderMode=cv2.BORDER_REPLICATE)
    x0, y0 = max(0, box[0] + at[0] - rx), max(0, box[1] + at[1] - ry)
    x1, y1 = min(w, box[2] + at[0] + rx), min(h, box[3] + at[1] + ry)
    if x1 - x0 < tpl.shape[1] or y1 - y0 < tpl.shape[0]:
        return -1.0, 0, 0
    m = np.nan_to_num(cv2.matchTemplate(img[y0:y1, x0:x1], tpl, cv2.TM_CCOEFF_NORMED, mask=mask), nan=-1.0, posinf=-1.0, neginf=-1.0)
    _, s, _, loc = cv2.minMaxLoc(m)
    return float(s), x0 + loc[0] - box[0], y0 + loc[1] - box[1]


def compare(ref, now):
    """now = 지금 사진 반 크기. 반환 (점수, dx, dy, 각도) 원래 크기 픽셀, 각도 = 탱크가 돌아간 양(+ = 시계 방향). 밝기가 너무 다르면 None"""
    g = _gain(ref.img, now, ref.b2)
    if g is None or g.min() < 0.4 or g.max() > 2.5:
        return None
    im = np.clip(now.astype(np.float32) * g, 0, 255).astype(np.uint8)
    small, rx, ry = _quarter(im), int(SEARCH_X * K / 2), int(SEARCH_Y * K / 2)
    (_, ox, oy), a = max((_match(small, ref.t4, ref.m4, ref.b4, a, rx, ry), a) for a in ANGLES)
    (s, ox, oy), a = max((_match(im, ref.t2, ref.m2, ref.b2, d, 6, 6, (2 * ox, 2 * oy)), d) for d in (a - 0.5, a, a + 0.5))
    t = np.radians(a)                            # 돌린 사진에서 찾은 자리 → 돌리기 전 사진에서의 자리
    dx, dy = ox * np.cos(t) - oy * np.sin(t), ox * np.sin(t) + oy * np.cos(t)
    return s, int(round(dx / K)), int(round(dy / K)), float(a)


def _quad(box, dx, dy, deg):
    """실제로 비교한 자리의 네 꼭짓점 (비뚤어진 각도까지)"""
    cx, cy = (box[0] + box[2]) / 2 + dx, (box[1] + box[3]) / 2 + dy
    w, h, t = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2, np.radians(deg)
    return [[int(round(cx + x * np.cos(t) - y * np.sin(t))), int(round(cy + x * np.sin(t) + y * np.cos(t)))]
            for x, y in ((-w, -h), (w, -h), (w, h), (-w, h))]


def judge(V, refs, ref, negs, cur, cfg) -> dict:
    """V = core.vision 모듈. 반환 모양은 only_asm() 과 같음. 카메라 흔들림 맞춤은 기준 사진에 한 번만"""
    asm = [r for r in cfg["rois"] if r.get("asm")]
    if ref is None or cur is None or ref.shape != cur.shape or len(asm) != 1 or list(cfg["zoom"]) != [0.0, 0.0, 1.0, 1.0]:
        raise ValueError("도착 기준 사진을 쓸 수 없는 설정 (기준 사진·네모·확대가 바뀜)")
    al, im = None, cur
    if cfg.get("align"):
        im, al = V.align_images(ref, cur, cfg)
        if al["ok"] and (al["move"] > cfg["align_max_px"] or abs(al["deg"]) > 5):
            return {"result": V.UNDECIDED, "parts": [], "align": al, "msg": "도착 검사: 카메라가 기준 사진 때보다 많이 움직였습니다 "
                    f"(가로 {al['dx']:+.0f}, 세로 {al['dy']:+.0f}픽셀, 회전 {al['deg']:+.1f}°) - 카메라를 고정하고 기준 사진을 다시 찍으세요"}
    extra = {"align": al} if al else {}
    now = _half(im)
    good = [(x, r) for x, r in ((compare(r, now), r) for r in refs.ok) if x]
    poor = [x[0] for x in (compare(r, now) for r in refs.negs(negs)) if x]
    if not good:
        return {"result": V.UNDECIDED, "parts": [], "msg": "도착 검사: 화면 밝기가 기준 사진과 너무 다릅니다 - 조명 확인", **extra}
    (so, dx, dy, deg), best = max(good, key=lambda x: x[0][0])
    sb = max(poor, default=0.0)
    if so < LOST:
        dx, dy, deg = 0, 0, 0.0
    why = ""
    if so < refs.min:
        why = f"정상 기준과 덜 맞음 ({so:.2f} < {refs.min:.2f}, 빈 팔레트·조립불량 의심)"
    elif so - sb < refs.margin:
        why = f"조립불량 사진과 비슷함 (조립불량 {sb:.2f} / 정상 {so:.2f})"
    roi = asm[0]
    h, w = im.shape[:2]
    rx0, ry0, rx1, ry1 = V._px(roi["rect"], w, h)
    box = [2 * v for v in best.b2]
    sx, sy = (box[0] + box[2] - rx0 - rx1) // 2 + dx, (box[1] + box[3] - ry0 - ry1) // 2 + dy    # 부품1 네모 → 실제로 본 자리
    part = {"name": roi["name"], "ok": not why, "why": why, "diff_pct": 0.0, "score": round(so, 2), "asm_ok": round(so, 3),
            "asm_ng": round(sb, 3), "dx": sx, "dy": sy, "ox": 0, "oy": 0, "anchor": True, "tilt": deg, "quad": _quad(box, dx, dy, deg)}
    parts = [part if r is roi else {"name": r["name"], "ok": False, "why": "도착 검사에서는 아직 없음", "diff_pct": 0.0, "score": None,
                                    "dx": 0, "dy": 0, "ox": sx, "oy": sy} for r in cfg["rois"]]
    msg = f"{part['name']}: {why}" if why else f"{part['name']} 정상 (정상 {so:.2f} / 조립불량 {sb:.2f}, 비뚤어짐 {deg:+.1f}°)"
    return {"result": V.ASM_NG if why else V.PASS, "parts": [dict(part)], "parts_all": parts, "msg": "도착 검사(ST1 조립만): " + msg, **extra}
