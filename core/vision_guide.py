"""
놓는 위치 카메라 보정 (작업 자리 카메라)
----------------------------------------
놓기 직전 높이(진입 지점)에서 한 장 찍어
  부품 네모(흡착한 부품)와 홈 네모(놓을 자리)를 기준 사진에서 찾고
  기준 사진 때와 비교해 '부품이 홈에서 얼마나 밀렸나(픽셀)·돌아갔나(°)' 를 잰다.
캘리브레이션(로봇을 X·Y 로 몇 mm, 툴을 몇 ° 돌려 보고 화면이 얼마나 바뀌는지 잼)으로
  픽셀 → 로봇 mm·° 로 바꿔서, 진입 지점에서 조금 옮기고 다시 찍어 확인 (최대 몇 번).
카메라가 고정이든 로봇에 달렸든 같은 방식 (부품과 홈의 '차이'만 봄).

기준 사진 = 부품이 홈 바로 위에 제대로 맞은 상태 (진입 지점에서 찍음).
"""
import math
import time

import numpy as np

try:
    import cv2
except Exception:                                   # pragma: no cover
    cv2 = None

from .sim_indy import _mm, rot_to_uvw, uvw_to_rot

DEFAULTS = {"guide_part": "", "guide_hole": "", "guide_search_px": 120, "guide_rot_deg": 20.0,
            "guide_max_mm": 10.0, "guide_max_deg": 15.0, "guide_tol_mm": 0.5, "guide_tol_deg": 0.5,
            "guide_iters": 3, "guide_vel": 10, "guide_settle_s": 1.0, "guide_min_score": 0.7,
            "guide_cal_mm": 4.0, "guide_cal_deg": 4.0, "guide_cal": None, "guide_rot_on": True,
            "guide_meas_mm": 0.0, "guide_ref_mm": -1.0, "guide_down_vel": 40,
            "guide_ref_taught": False,
            "guide_verify_mm": 1.5, "guide_verify_deg": 2.0}   # 처음 잰 보정량이 이보다 작으면 옮긴 뒤 다시 재지 않고 바로 넣음 (0 = 항상 다시 잼)   # 정답 사진을 '실제로 홈에 넣은 자리에서 들어 올려' 찍었나 (그러면 자동 설정이 안 바꿈)   # guide_ref_mm: 정답 사진을 잡은 재는 높이 (-1 = 모름, 예전 것)       # 재는 높이: 놓는 점에서 진입 방향으로 이 mm (0 = 진입 지점 그대로). 진입 지점에서 여기까지 천천히 내려와 잼
RANGE = {"guide_search_px": (20, 400), "guide_rot_deg": (0, 45), "guide_max_mm": (0.5, 30), "guide_max_deg": (0, 30),
         "guide_tol_mm": (0.1, 5), "guide_tol_deg": (0.1, 5), "guide_iters": (1, 5), "guide_vel": (1, 30),
         "guide_settle_s": (0, 3), "guide_min_score": (0.2, 0.95), "guide_cal_mm": (1, 10), "guide_cal_deg": (1, 10),
         "guide_meas_mm": (0, 300), "guide_ref_mm": (-1, 300), "guide_down_vel": (5, 60),
         "guide_verify_mm": (0, 5), "guide_verify_deg": (0, 5)}


def norm(c: dict, roi_names) -> dict:
    for k, (lo, hi) in RANGE.items():
        c[k] = type(DEFAULTS[k])(min(max(float(c.get(k, DEFAULTS[k])), lo), hi))
    for k in ("guide_part", "guide_hole"):
        c[k] = c.get(k) if c.get(k) in roi_names else ""
    c["guide_rot_on"] = bool(c.get("guide_rot_on", True))
    c["guide_ref_taught"] = bool(c.get("guide_ref_taught", False))
    cal = c.get("guide_cal")
    try:
        if cal:
            cal = {"J": [[float(v) for v in row][:2] for row in cal["J"]][:2], "Jr": [float(v) for v in cal["Jr"]][:2],
                   "kth": float(cal["kth"]), "at": str(cal.get("at", "")), "rid": str(cal.get("rid", "")),
                   "px_per_mm": float(cal.get("px_per_mm", 0) or 0),
                   "h": float(cal.get("h", -1)),
                   "rot": bool(cal.get("rot", abs(float(cal["kth"]) - 1.0) > 1e-9 or any(float(v) for v in cal["Jr"])))}
            if len(cal["J"]) != 2 or abs(np.linalg.det(np.array(cal["J"]))) < 1e-6:
                cal = None
    except Exception:
        cal = None
    c["guide_cal"] = cal
    return c


# ------------------------------------------------------------------ 찾기
def _find(ref_g, cur_g, box, excl, search, rot_deg, a0=0.0, shift=(0, 0), fine=False):
    """기준 사진의 box 를 지금 사진에서 찾음 (돌아간 것도). excl: 무시할 네모들 (다른 부품). 반환 dict 또는 None
    a0, shift: 이 각도·이동 근처만 (fine=True 면 0.25° 간격, 봉우리 소수점 위치)"""
    x0, y0, x1, y1 = box
    tpl = ref_g[y0:y1, x0:x1]
    th, tw = tpl.shape
    if tw < 8 or th < 8:
        return None
    m0 = np.full((th, tw), 255, np.uint8)
    for e0, f0, e1, f1 in excl:
        m0[max(0, f0 - y0):max(0, f1 - y0), max(0, e0 - x0):max(0, e1 - x0)] = 0
    if m0.mean() < 255 * 0.15:
        m0[:] = 255
    H, W = cur_g.shape
    ox, oy = int(round(shift[0])), int(round(shift[1]))
    sx0, sy0 = max(0, x0 + ox - search), max(0, y0 + oy - search)
    sx1, sy1 = min(W, x1 + ox + search), min(H, y1 + oy + search)
    win = cur_g[sy0:sy1, sx0:sx1]
    c = ((tw - 1) / 2.0, (th - 1) / 2.0)

    def at(a):
        R = cv2.getRotationMatrix2D(c, a, 1.0)
        t = cv2.warpAffine(tpl, R, (tw, th), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        m = cv2.warpAffine(m0, R, (tw, th), flags=cv2.INTER_NEAREST, borderValue=0)
        if win.shape[0] < th or win.shape[1] < tw:
            return -1.0, (0, 0)
        r = np.nan_to_num(cv2.matchTemplate(win, t, cv2.TM_CCOEFF_NORMED, mask=m), nan=-1.0, posinf=-1.0, neginf=-1.0)
        _, s, _, loc = cv2.minMaxLoc(r)
        lx, ly = float(loc[0]), float(loc[1])
        if fine:                                              # 봉우리 소수점 위치 (포물선)
            x, y = loc
            if 0 < x < r.shape[1] - 1:
                a_, b_, c_ = r[y, x - 1], r[y, x], r[y, x + 1]
                d = a_ - 2 * b_ + c_
                lx += 0.5 * (a_ - c_) / d if d < 0 else 0.0
            if 0 < y < r.shape[0] - 1:
                a_, b_, c_ = r[y - 1, x], r[y, x], r[y + 1, x]
                d = a_ - 2 * b_ + c_
                ly += 0.5 * (a_ - c_) / d if d < 0 else 0.0
        return float(s), (lx, ly)

    best = (-2.0, 0.0, (0, 0))
    if fine:
        angs = np.arange(a0 - 1.0, a0 + 1.01, 0.25) if rot_deg > 0 else [a0]
    else:
        angs = np.arange(-rot_deg, rot_deg + 1e-6, 2.0) if rot_deg > 0 else [0.0]
    for a in angs:
        s, loc = at(float(a))
        if s > best[0]:
            best = (s, float(a), loc)
    if rot_deg > 0 and not fine:
        for a in np.arange(best[1] - 1.5, best[1] + 1.51, 0.5):
            s, loc = at(float(a))
            if s > best[0]:
                best = (s, float(a), loc)
    s, a, (lx, ly) = best
    return {"score": round(s, 3), "ang": round(a, 2), "cx": sx0 + lx + c[0], "cy": sy0 + ly + c[1],
            "x0": x0, "y0": y0, "w": tw, "h": th}


def _feat(img):
    """색 대신 윤곽(밝기 기울기 크기)으로 비교: 부품 색(검정·파랑 등)이 바뀌어도 모양으로 찾음"""
    g = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (0, 0), 1.5).astype(np.float32)
    m = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3))
    m = np.sqrt(m)                                        # 센 윤곽 하나가 다 먹지 않게 눌러 줌
    return cv2.normalize(m, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def find(ref, cur, rois_full, part, hole, cfg, scale=0.5) -> dict:
    """rois_full: {이름: (x0,y0,x1,y1) 원래 해상도 픽셀}. 반환 ex, ey(px, 원래 해상도), eth(°): 기준 사진 때와의 차이
    (부품 - 홈). + 면 부품이 홈 기준으로 화면 오른쪽/아래로, 시계 반대 방향으로 더 돌아감"""
    if ref is None:
        return {"ok": False, "why": "작업 자리 카메라 기준 사진이 없습니다 (부품이 홈 위에 제대로 맞은 상태로 찍으세요)"}
    if cur is None:
        return {"ok": False, "why": "카메라 화면이 없습니다"}
    if ref.shape != cur.shape:
        return {"ok": False, "why": "해상도가 기준 사진과 다릅니다"}
    if part not in rois_full or hole not in rois_full:
        return {"ok": False, "why": "부품 네모·홈 네모를 고르세요 (작업 자리 카메라 ③에서 그리고 아래에서 고름)"}
    g1 = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
    if scale != 1.0:
        g1 = cv2.resize(g1, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        g2 = cv2.resize(g2, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    sc = lambda b: tuple(int(round(v * scale)) for v in b)
    pb, hb = sc(rois_full[part]), sc(rois_full[hole])
    sr = int(cfg["guide_search_px"] * scale)
    hw, hh = hb[2] - hb[0], hb[3] - hb[1]

    def left(gr):                                             # 홈 네모에서 부품 자리를 gr 만큼 넓게 빼면 남는 비율
        ix = max(0, min(hb[2], pb[2] + gr) - max(hb[0], pb[0] - gr))
        iy = max(0, min(hb[3], pb[3] + gr) - max(hb[1], pb[1] - gr))
        return 1.0 - ix * iy / float(max(1, hw * hh))
    grow = sr // 2 + 3                                        # 홈 안의 부품 자리는 넓게 빼고 봄 (부품이 움직여도 홈 테두리만 보게)
    while grow > 2 and left(grow) < 0.3:
        grow = int(grow * 0.7)
    if left(grow) < 0.15:
        return {"ok": False, "why": "홈 네모를 부품 네모보다 크게 그리세요 (홈 테두리가 들어가게)"}
    pe = (pb[0] - grow, pb[1] - grow, pb[2] + grow, pb[3] + grow)
    P = _find(g1, g2, pb, [], sr, cfg["guide_rot_deg"])
    Hh = _find(g1, g2, hb, [pe], sr, cfg["guide_rot_deg"])
    if not P or not Hh:
        return {"ok": False, "why": "네모가 너무 작습니다"}
    if scale != 1.0:                                          # 원래 해상도로 그 근처만 다시 (0.25°, 소수점 픽셀)
        f1, f2 = cv2.cvtColor(ref, cv2.COLOR_BGR2GRAY), cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
        gp = int(round(grow / scale))
        fb = {"p": rois_full[part], "h": rois_full[hole]}
        fe = (fb["p"][0] - gp, fb["p"][1] - gp, fb["p"][2] + gp, fb["p"][3] + gp)
        out2 = []
        for c0, b, ex_ in ((P, fb["p"], []), (Hh, fb["h"], [fe])):
            sh = (c0["cx"] - (c0["x0"] + (c0["w"] - 1) / 2.0)) / scale, (c0["cy"] - (c0["y0"] + (c0["h"] - 1) / 2.0)) / scale
            out2.append(_find(f1, f2, b, ex_, 4, cfg["guide_rot_deg"], c0["ang"], sh, True) or c0)
        P, Hh = out2
        scale = 1.0
    need = cfg["guide_min_score"]
    out = {"part": P, "hole": Hh}
    for k, v in (("부품", P), ("홈", Hh)):
        for kk in ("cx", "cy"):
            v[kk] = round(v[kk] / scale, 1)
        for kk in ("x0", "y0", "w", "h"):
            v[kk] = int(round(v[kk] / scale))
        nd = max(need, 0.7) if k == "부품" else min(need, 0.5)   # 부품은 0.7 이상 (빈 홈을 부품으로 잘못 보지 않게), 홈은 부품이 가려 낮게 나와 0.5
        if v["score"] < nd:
            out.update(ok=False, why=f"{k}을(를) 못 찾음 (일치 {v['score']:.2f} < {nd:.2f})")
            return out
    p0c = ((rois_full[part][0] + rois_full[part][2]) / 2.0, (rois_full[part][1] + rois_full[part][3]) / 2.0)
    h0c = ((rois_full[hole][0] + rois_full[hole][2]) / 2.0, (rois_full[hole][1] + rois_full[hole][3]) / 2.0)
    ex = (P["cx"] - Hh["cx"]) - (p0c[0] - h0c[0])
    ey = (P["cy"] - Hh["cy"]) - (p0c[1] - h0c[1])
    out.update(ok=True, ex=round(ex, 1), ey=round(ey, 1), eth=round(P["ang"] - Hh["ang"], 2))
    return out


def correction(meas, cal, rot_on=True):
    """화면 차이 → 로봇이 더 움직일 양 (dX, dY mm, dθ ° 베이스 Z 기준). cal 없으면 None. rot_on False 면 회전은 안 고침"""
    if not cal or not meas.get("ok"):
        return None
    J = np.array(cal["J"], float)
    Jr = np.array(cal["Jr"], float)
    kth = cal["kth"]
    dth = -meas["eth"] / kth if rot_on and cal.get("rot", True) and abs(kth) > 1e-3 else 0.0   # 회전을 캘리브레이션 안 했으면 회전은 안 고침
    d = -np.linalg.solve(J, np.array([meas["ex"], meas["ey"]], float) + Jr * dth)
    return float(d[0]), float(d[1]), float(dth)


# ------------------------------------------------------------------ 로봇 좌표
def shifted(tpos, dx, dy, dth):
    """tpos 를 베이스 X·Y 로 옮기고, TCP 를 중심으로 베이스 Z 축 둘레로 dth° 돌림"""
    R = uvw_to_rot(*tpos[3:6])
    a = math.radians(dth)
    Rz = [[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]]
    uvw = rot_to_uvw(_mm(Rz, R))
    # 같은 자세의 두 표현(예: U 180 / -180)으로 갑자기 튀지 않게 원래 값 가까운 쪽으로
    uvw = [tpos[3 + i] + ((uvw[i] - tpos[3 + i] + 180.0) % 360.0 - 180.0) for i in range(3)]
    return [tpos[0] + dx, tpos[1] + dy, tpos[2]] + uvw


# ------------------------------------------------------------------ 실행 (로봇 움직임)
class GuideError(Exception):
    pass


INSERT_VEL = 30.0          # 보정 뒤 홈에 넣는 마지막 직선 속도 상한 % (자동 설정과 같음)
FIRST_SETTLE_S = 1.2       # 첫 재기 전 기다림: 빠르게 와서 바로 재면 흡착 컵에서 부품이 아직 흔들림 (자동 설정은 1.5초 기다림)


def height_ok(cfg) -> bool:
    """정답 사진·캘리브레이션이 지금 '재는 높이'에서 잡은 것인가 (예전 것은 진입 지점 = 0 으로 봄)"""
    ref = float(cfg.get("guide_ref_mm", -1))
    return abs((0.0 if ref < 0 else ref) - float(cfg.get("guide_meas_mm") or 0)) < 0.5


def run(vision, robot, abort=None, log=None, start=None) -> dict:
    """지금 자세(진입 지점)에서 재고 → 조금 옮기고 → 다시 재기 (최대 guide_iters 번).
    반환 {"dx","dy","dth","tries"} = 진입 지점에서 옮긴 양 (이후 이 점으로 가는 직선 이동에 같이 적용).
    못 찾거나 상한을 넘으면 GuideError (프로그램 정지)"""
    cfg = vision.cfg
    cal = cfg.get("guide_cal")
    if not cal:
        raise GuideError("놓는 위치 보정: 캘리브레이션이 안 돼 있습니다 (비전 → 작업 자리 카메라 → 놓는 위치 보정)")
    if start is not None:                         # 재는 높이까지 천천히 내려옴
        if log:
            log("놓는 위치 보정: 재는 높이로 내려감")
        dv = cfg.get("guide_down_vel", 40)
        ok, msg = robot.movel(list(start), vel=dv, acc=dv, abort=abort)
        if not ok:
            raise GuideError(f"놓는 위치 보정: 재는 높이로 못 내려감: {msg}")
        p0 = list(start)
    else:
        p0 = robot.current_p()
    if not p0:
        raise GuideError("놓는 위치 보정: 로봇 현재 위치를 못 읽음")
    tot = [0.0, 0.0, 0.0]
    for i in range(int(cfg["guide_iters"]) + 1):
        if i == 0 and not height_ok(cfg):
            raise GuideError(f"놓는 위치 보정: 재는 높이({cfg['guide_meas_mm']:g} mm)가 정답 사진을 잡은 높이와 다릅니다 → [자동 설정]을 한 번 하세요")
        if abort is not None and abort.is_set():
            raise GuideError("중단됨")
        m = vision.guide_measure(settle=max(cfg["guide_settle_s"], FIRST_SETTLE_S) if i == 0 else cfg["guide_settle_s"])
        if not m.get("ok"):
            raise GuideError(f"놓는 위치 보정: {m.get('why', '못 잼')}")
        d = correction(m, cal, cfg.get("guide_rot_on", True))
        mm = math.hypot(d[0], d[1])
        if log:
            log(f"놓는 위치 보정 {i + 1}: 화면 차이 {m['ex']:+.1f}, {m['ey']:+.1f}px {m['eth']:+.1f}° → "
                f"X {d[0]:+.2f} Y {d[1]:+.2f} mm, {d[2]:+.2f}°")
        if mm <= cfg["guide_tol_mm"] and abs(d[2]) <= cfg["guide_tol_deg"]:
            return {"dx": round(tot[0], 2), "dy": round(tot[1], 2), "dth": round(tot[2], 2), "tries": i}
        if i == int(cfg["guide_iters"]):
            raise GuideError(f"놓는 위치 보정: {i}번 옮겨도 안 맞음 (남은 차이 {mm:.1f} mm, {d[2]:+.1f}°)")
        nt = [tot[0] + d[0], tot[1] + d[1], tot[2] + d[2]]
        if math.hypot(nt[0], nt[1]) > cfg["guide_max_mm"] or abs(nt[2]) > cfg["guide_max_deg"]:
            raise GuideError(f"놓는 위치 보정: 보정량이 상한을 넘음 (X {nt[0]:+.1f} Y {nt[1]:+.1f} mm, {nt[2]:+.1f}° · "
                             f"상한 {cfg['guide_max_mm']:g} mm / {cfg['guide_max_deg']:g}°) - 부품이 흡착 컵에서 많이 틀어졌거나 탱크 위치를 확인하세요")
        tot = nt
        ok, msg = robot.movel(shifted(p0, *tot), vel=cfg["guide_vel"], acc=cfg["guide_vel"], abort=abort)
        if not ok:
            raise GuideError(f"놓는 위치 보정 이동 실패: {msg}")
        vm, vd = float(cfg.get("guide_verify_mm", 0) or 0), float(cfg.get("guide_verify_deg", 0) or 0)
        if i == 0 and vm > 0 and mm <= vm and abs(d[2]) <= vd:      # 작은 보정은 캘리브레이션을 믿고 다시 재지 않음 (시간 줄임)
            if log:
                log(f"놓는 위치 보정: 보정량이 작아 다시 재지 않고 넣음 ({mm:.1f} mm ≤ {vm:g}, {d[2]:+.1f}° ≤ {vd:g})")
            return {"dx": round(tot[0], 2), "dy": round(tot[1], 2), "dth": round(tot[2], 2), "tries": 1}
    raise GuideError("놓는 위치 보정: 끝나지 않음")


def calibrate(vision, robot, abort=None, log=None) -> dict:
    """지금 자세(진입 지점, 부품이 홈 위)에서 X +s mm, Y +s mm, 툴 +r° 를 차례로 움직여 보고 제자리로.
    화면이 얼마나 바뀌는지로 픽셀 ↔ mm·° 관계를 구함"""
    cfg = vision.cfg
    s, r, v = cfg["guide_cal_mm"], cfg["guide_cal_deg"], cfg["guide_vel"]
    p0 = robot.current_p()
    if not p0:
        raise GuideError("로봇 현재 위치를 못 읽음")

    def meas(tag):
        """멈춘 뒤 충분히 기다리고 3번 재서 가운데 값 (흡착한 부품이 흔들리는 것 줄임)"""
        ms = []
        for k in range(3):
            m = vision.guide_measure(settle=max(1.0, cfg["guide_settle_s"]) if k == 0 else 0.2)
            if not m.get("ok"):
                raise GuideError(f"{tag}: {m.get('why', '못 잼')}")
            ms.append((m["ex"], m["ey"], m["eth"]))
        a = np.median(np.array(ms, float), axis=0)
        spread = np.ptp(np.array(ms, float), axis=0)
        if log:
            log(f"캘리브레이션 {tag}: {a[0]:+.1f}, {a[1]:+.1f}px {a[2]:+.2f}° (3번 흔들림 {spread[0]:.1f}, {spread[1]:.1f}px {spread[2]:.2f}°)")
        return np.array(a[:2], float), float(a[2])

    def go(t, tag):
        if abort is not None and abort.is_set():
            raise GuideError("중단됨")
        ok, msg = robot.movel(t, vel=v, acc=v, abort=abort)
        if not ok:
            raise GuideError(f"{tag} 이동 실패: {msg}")

    try:
        e0, t0 = meas("제자리")
        go(shifted(p0, s, 0, 0), f"X +{s:g}mm")
        ex, _ = meas(f"X +{s:g}mm")
        go(shifted(p0, 0, s, 0), f"Y +{s:g}mm")
        ey, _ = meas(f"Y +{s:g}mm")
        if cfg.get("guide_rot_on", True):
            go(shifted(p0, 0, 0, r), f"회전 +{r:g}°")
            er, tr = meas(f"회전 +{r:g}°")
        else:
            er, tr = e0, t0 + r                          # 회전 보정 끔: 회전은 안 재고 안 고침
    finally:
        try:
            robot.movel(p0, vel=v, acc=v, abort=None)
        except Exception:
            pass
    J = np.column_stack([(ex - e0) / s, (ey - e0) / s])
    det = float(np.linalg.det(J))
    px_mm = math.sqrt(abs(det))
    if px_mm < 0.5:
        raise GuideError(f"로봇을 {s:g} mm 움직였는데 화면에서 거의 안 움직임 ({px_mm:.2f} 픽셀/mm) - 네모·카메라를 확인하세요")
    kth = (tr - t0) / r
    if not 0.6 <= abs(kth) <= 1.6:
        raise GuideError(f"툴을 {r:g}° 돌렸는데 화면에서 {tr - t0:+.1f}° 돌아감 (보통 비슷해야 함) - 각도를 믿기 어렵습니다. "
                         "부품이 흡착 컵에서 흔들리는지 보거나, 세부 설정에서 '회전도 고침'을 끄고 X·Y 만 캘리브레이션 하세요")
    cal = {"J": [[round(float(x), 4) for x in row] for row in J], "Jr": [round(float(x), 4) for x in (er - e0) / r],
           "kth": round(float(kth), 4), "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "rid": robot.rid,
           "rot": bool(cfg.get("guide_rot_on", True)),
           "h": float(cfg.get("guide_meas_mm") or 0),         # 이 재는 높이에서 잰 것 (색이 바뀌어도 그대로 씀)
           "px_per_mm": round(px_mm, 2)}
    return cal
