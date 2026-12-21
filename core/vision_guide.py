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
            "guide_max_mm": 15.0, "guide_max_deg": 15.0, "guide_tol_mm": 0.5, "guide_tol_deg": 0.5,
            "guide_iters": 3, "guide_vel": 10, "guide_settle_s": 1.0, "guide_min_score": 0.7,
            "guide_cal_mm": 4.0, "guide_cal_deg": 4.0, "guide_cal": None, "guide_rot_on": True,
            "guide_meas_mm": 0.0, "guide_ref_mm": -1.0, "guide_down_vel": 40,
            "guide_ref_taught": False,
            "guide_verify_mm": 1.5, "guide_verify_deg": 2.0, "guide_method": "tpl",
            "guide_rot3": True, "guide_rot_dead": 1.0, "guide_rot_step": 3.0}   # 12/17 회전: 3장 중간값 · 이보다 작으면 안 돌림 · 한 번에 최대 (가장 낮은 높이에서 다시 확인)
   # 처음 잰 보정량이 이보다 작으면 옮긴 뒤 다시 재지 않고 바로 넣음 (0 = 항상 다시 잼)   # 정답 사진을 '실제로 홈에 넣은 자리에서 들어 올려' 찍었나 (그러면 자동 설정이 안 바꿈)   # guide_ref_mm: 정답 사진을 잡은 재는 높이 (-1 = 모름, 예전 것)       # 재는 높이: 놓는 점에서 진입 방향으로 이 mm (0 = 진입 지점 그대로). 진입 지점에서 여기까지 천천히 내려와 잼
RANGE = {"guide_search_px": (20, 400), "guide_rot_deg": (0, 45), "guide_max_mm": (0.5, 30), "guide_max_deg": (0, 30),
         "guide_tol_mm": (0.1, 5), "guide_tol_deg": (0.1, 5), "guide_iters": (1, 5), "guide_vel": (1, 30),
         "guide_settle_s": (0, 3), "guide_min_score": (0.2, 0.95), "guide_cal_mm": (1, 10), "guide_cal_deg": (1, 10),
         "guide_meas_mm": (0, 300), "guide_ref_mm": (-1, 300), "guide_down_vel": (5, 60),
         "guide_verify_mm": (0, 5), "guide_verify_deg": (0, 5),
         "guide_rot_dead": (0, 5), "guide_rot_step": (0.5, 10)}


# 재는 방법: tpl = 템플릿(정답 사진과 비교, 지금 방식) · both = 둘 다 재서 기록만, 움직임은 템플릿대로 · seg = YOLO-seg 로 (못 찾으면 템플릿)
METHODS = ("tpl", "both", "seg")


def norm(c: dict, roi_names) -> dict:
    for k, (lo, hi) in RANGE.items():
        c[k] = type(DEFAULTS[k])(min(max(float(c.get(k, DEFAULTS[k])), lo), hi))
    for k in ("guide_part", "guide_hole"):
        c[k] = c.get(k) if c.get(k) in roi_names else ""
    c["guide_rot_on"] = bool(c.get("guide_rot_on", True))
    c["guide_rot3"] = bool(c.get("guide_rot3", True))
    c["guide_ref_taught"] = bool(c.get("guide_ref_taught", False))
    c["guide_method"] = c.get("guide_method") if c.get("guide_method") in METHODS else "tpl"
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
STEP_HEIGHTS = (35.0, 20.0)   # 넣으며 다시 재는 높이 (mm, 놓는 점에서 툴 방향). 이 아래는 부품이 홈을 가려 카메라로 못 봄
RETRY_TOP = 2          # 내려가다 크게 어긋나거나 못 찾으면 위로 올라가 처음부터 다시 (이만큼)
STEP_TRIES = 4         # 한 높이에서 재고 고치기
STUCK_MM = 0.2         # 옮겼는데 차이가 이만큼도 안 바뀌면 팩이 홈에 걸린 것
FAR_MM = 15.0          # 한 번에 이만큼 넘게 어긋나면 잘못 찾은 것 → 멈춤
STEP_MAX_MM = 3.0             # 내려가며 한 번에 고칠 수 있는 양. 넘으면 멈춤 (부품이 흡착에서 밀렸거나 잘못 찾음)
STEP_VEL = 10
STEP_OK_MM = 1.0       # 35·20 mm 에서 이만큼 안이면 그대로 넣음 (팩이 홈 벽에 닿아 더 안 움직일 때)                 # 내려가며 재는 사이 속도 %
TONE_DIFF_MAX = 70.0      # 파워팩(부품 네모)·탱크(홈 네모 둘레) 평균 색이 정답 사진과 이만큼 넘게 다르면 다른 색 (같은 색 0~25, 흰/검정·파랑/검정 100 넘음)
SEG_POS_MM = 1.0           # 35·20 mm 에서 템플릿·YOLO 위치가 이만큼 넘게 엇갈리면 YOLO 로 (12/17)
SEG_FIRST_MM = 3.0         # 재는 높이(첫 단계)에서 템플릿·YOLO 가 이만큼 넘게 엇갈리면 YOLO 로 (12/18 14:28 흰 팩/검정 탱크: 템플릿이 옛 정답 사진에 맞춰
                           #  3.4 mm 엇갈린 채 템플릿대로 옮겨 안 들어감. 12/17 12:24 이후 잘 들어간 넣기는 첫 단계 차이 2.4 mm 안)
SEG_DEG_PER_DEG = 0.45      # YOLO-seg 회전 읽기: 로봇을 1° 돌리면 약 0.44° 로 읽힘 (12/16~17 로그 39번 비교)
# 맞춘 뒤 마지막에 더 옮기는 양 (팩/탱크 색: 로봇 베이스 X, Y mm). 12/18 Dan OK: 검정 탱크 구멍 뒷라인 안쪽 돌출부를 팩이 눌러 탱크가 솟음
# (14:39 흰 팩, 15:49 검정 팩) → 앞쪽(아래 라인, +Y)으로 1 mm. 기준값 학습에는 안 넣음(넣으면 누를 때마다 쌓임). 끄고 켜기: vision_work/insert_bias.json 의 on (넣을 때마다 읽음, 다시 켤 필요 없음). 파일이 없거나 잘못되면 안 옮김
INSERT_BIAS_MAX = 2.0       # 파일에 잘못 적어도 이보다 크게는 안 옮김 (mm)
FIRST_SETTLE_S = 1.2       # 첫 재기 전 기다림: 빠르게 와서 바로 재면 흡착 컵에서 부품이 아직 흔들림 (자동 설정은 1.5초 기다림)


def height_ok(cfg) -> bool:
    """정답 사진·캘리브레이션이 지금 '재는 높이'에서 잡은 것인가 (예전 것은 진입 지점 = 0 으로 봄)"""
    ref = float(cfg.get("guide_ref_mm", -1))
    return abs((0.0 if ref < 0 else ref) - float(cfg.get("guide_meas_mm") or 0)) < 0.5


def run(vision, robot, abort=None, log=None, start=None, steps=None) -> dict:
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
    m = {}
    if hasattr(vision, "seg_run_start"):
        vision.seg_run_start()
    _meas0 = vision.guide_measure

    def _gm(**kw):                                # 12/17: 잴 때 그때까지 옮긴 양도 남김 (넣기 결과로 YOLO-seg 기준값 보정)
        vision.guide_tot = list(tot)
        return _meas0(**kw)

    rot3 = bool(cfg.get("guide_rot_on", True) and cfg.get("guide_rot3", True) and cal.get("rot", True))
    dead, rstep = float(cfg.get("guide_rot_dead", 1.0)), float(cfg.get("guide_rot_step", 3.0))

    def _med3(m1, **kw):
        """12/17: 한 장의 회전 읽기는 ±1.5° 흔들림(부품도 흡착에서 살짝 흔들림) → 2장 더 찍어 X·Y·회전 각각 중간값"""
        ms = [m1]
        for _ in range(2):
            if abort is not None and abort.is_set():
                break
            mx = _gm(settle=0.15, **kw)
            if mx.get("ok"):
                ms.append(mx)
        if len(ms) < 2:
            return m1
        out = dict(ms[-1])
        for k in ("ex", "ey", "eth"):
            out[k] = round(float(np.median([float(x.get(k) or 0) for x in ms])), 2)
        out["eths"] = [round(float(x.get("eth") or 0), 2) for x in ms]
        se = [float(x["seg"]["eth"]) for x in ms if isinstance(x.get("seg"), dict) and x["seg"].get("ok") and x["seg"].get("eth") is not None]
        if len(se) >= 2:                              # '둘 다 재기'·YOLO-seg 일 때 YOLO 회전도 (방향 확인용)
            out["seg_eth"] = round(float(np.median(se)), 2)
            sx = [x["seg"] for x in ms if isinstance(x.get("seg"), dict) and x["seg"].get("ok") and x["seg"].get("ex") is not None]
            out["seg"] = dict(out.get("seg") or {}, ok=True, ex=round(float(np.median([float(v["ex"]) for v in sx])), 2),
                              ey=round(float(np.median([float(v["ey"]) for v in sx])), 2))
        return out

    def _rot_only(mr):
        """회전만: 작은 값(dead 안)은 0, 한 번에 rstep 까지"""
        th = correction(mr, cal, True)[2]
        if abs(th) < dead:
            return 0.0
        sg = mr.get("seg_eth")                        # 12/17 12:57 흰 팩/파랑 탱크: 20 mm 에서 템플릿 -1.5° / YOLO +0.6° 로 반대 → 템플릿대로 돌려 안 들어감
        if sg is not None and sg * mr.get("eth", 0) <= 0:     # 두 방법이 반대 방향(또는 YOLO 0)이면 돌리지 않음
            if log:
                log(f"놓는 위치 보정: 회전 방향이 템플릿 {mr.get('eth', 0):+.2f}° / YOLO {sg:+.2f}° 로 엇갈려 돌리지 않음")
            return 0.0
        if sg is not None:                            # 13:02 흰 팩: 20 mm 에서 템플릿 +5.25°(돌려도 그대로 = 잘못 읽음) / YOLO +0.5° → 둘 중 작은 쪽만큼만
            ts = abs(sg) / SEG_DEG_PER_DEG
            if ts < abs(th):
                th = math.copysign(ts, th)
            if abs(th) < dead:
                return 0.0
        return max(-rstep, min(rstep, th))

    def done(tries):
        """재는 높이에서 맞춘 뒤: 낮은 높이 사진이 있으면 조금씩 내려가며 다시 재고 고침 (12/16 Dan: 넣으면서 계속 추적)"""
        res = lambda: {"dx": round(tot[0], 2), "dy": round(tot[1], 2), "dth": round(tot[2], 2), "tries": tries}
        key = m.get("ref_key")
        ok_v = bool(steps and key and hasattr(vision, "href_heights") and hasattr(vision, "href_z"))
        have = vision.href_heights(key) if ok_v else []
        zs = vision.href_z(key) if ok_v else {}
        if not steps:
            return res()
        if not have or not zs:
            if log:
                log("놓는 위치 보정: 이 정답 사진은 낮은 높이 사진(찍은 높이 기록)이 없어 내려가며 다시 재지 않음 - [넣은 자리에서 정답 잡기]로 다시 찍으면 생김")
            return res()
        # 12/16 12:24: 놓는 점 Z 를 4.3 mm 높게 다시 교시한 뒤라 '35·20 mm' 자세가 사진 찍은 높이와 달라 가짜 차이(Y +1.8, +2.7 mm)를 따라감
        # → 사진을 찍은 그 높이(절대 Z)로 가서 잼. 재는 높이(50 mm)도 사진 높이와 다르면 먼저 그 높이로 가서 다시 맞춤
        mh_ = float(cfg.get("guide_meas_mm") or 0)
        plan = []
        if int(round(mh_)) in zs and p0 and abs(p0[2] - zs[int(round(mh_))]) > 0.5:
            plan.append((mh_, zs[int(round(mh_))], list(p0)))
        plan += [(hh, zs[int(round(hh))], list(pose)) for hh, pose in steps if int(round(hh)) in have and int(round(hh)) in zs]
        tol_s = max(float(cfg["guide_tol_mm"]), 0.5)
        # 12/16 Dan: "어긋나면 에러내고 멈추지 말고 알아서 맞춰 넣어라"
        #  - 작게 남으면: 고치기를 되풀이, 옮겨도 화면이 안 바뀌면(팩이 홈 벽에 닿음) 그대로 넣음, 몇 번 고친 뒤 남아도 넣음
        #  - 크게 어긋나면(STEP_MAX_MM 넘음): 맨 위(첫 높이)로 다시 올라가 처음부터 다시 맞추며 내려감 (RETRY_TOP 번)
        #  - 멈추는 건: 다시 해도 부품·홈을 못 찾음, 한 번에 FAR_MM 넘게(잘못 찾음) 어긋남, 로봇 이동 실패, 보정 상한
        lost = 0
        low_h = min(p[0] for p in plan) if plan else None
        rot_done = [not rot3]
        for top in range(RETRY_TOP + 1):
            again = False
            for hh, z, pose in plan:
                tgt = list(pose)
                tgt[2] = z
                prev = None
                for k in range(STEP_TRIES):
                    if abort is not None and abort.is_set():
                        raise GuideError("중단됨")
                    ok, msg = robot.movel(shifted(tgt, *tot), vel=STEP_VEL, acc=STEP_VEL, abort=abort)
                    if not ok:
                        raise GuideError(f"놓는 위치 보정: {hh:g} mm 로 못 감: {msg}")
                    mh = _gm(settle=cfg["guide_settle_s"], at_h=hh, key=key)
                    if not mh.get("ok"):
                        lost += 1
                        if lost > RETRY_TOP:          # 12/16 Dan: 멈추지 말 것 → 지금까지 맞춘 대로 넣음
                            if log:
                                log(f"놓는 위치 보정 {hh:g} mm: 다시 해도 {mh.get('why', '못 잼')} → 지금까지 맞춘 대로 넣음")
                            return dict(res(), gave_up=True)
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: {mh.get('why', '못 잼')} → 위로 올라가 처음부터 다시")
                        again = True
                        break
                    if mh.get("tpl_why") and log:
                        log(f"놓는 위치 보정 {hh:g} mm: 정답 사진으로 못 찾음({mh['tpl_why']}) → YOLO 위치로 맞춤")
                    if rot3 and hh == low_h:           # 12/17 12:24 흰 팩/파랑 탱크: 20 mm 에서 템플릿이 한 장씩 튀어(Y -0.9→+2.8) 따라가다 어긋남 → 3장 중간값
                        mh = _med3(mh, at_h=hh, key=key)
                        if not rot_done[0]:            # 가까이(가장 낮은 높이)서 회전 다시 확인: 도착 바로 (위치가 안 맞아도)
                            rot_done[0] = True
                            th = _rot_only(mh)
                            if abs(tot[2] + th) > float(cfg["guide_max_deg"]):
                                th = 0.0
                            if log:
                                log(f"놓는 위치 보정 {hh:g} mm 회전 확인: {mh.get('eths', [mh.get('eth')])}° → 중간 {mh.get('eth', 0):+.2f}°"
                                    + (f" → {th:+.2f}° 더 돌림" if th else f" ({dead:g}° 안이라 그대로)"))
                            if th and k < STEP_TRIES - 1:
                                tot[:] = [tot[0], tot[1], tot[2] + th]
                                prev = None
                                continue
                    dh = correction(mh, cal, False)
                    sg_ = mh.get("seg") if isinstance(mh.get("seg"), dict) else None
                    if sg_ and sg_.get("ok") and sg_.get("ex") is not None:
                        # 12/17 14:2x Dan OK: 흰 팩은 35·20 mm 에서 템플릿이 다른 층 선에 붙어 Y 2 mm 넘게 튐(YOLO 는 안 튐)
                        # → 템플릿·YOLO 위치가 SEG_POS_MM 넘게 엇갈리면 YOLO 값으로 옮김 (비슷하면 템플릿 그대로)
                        ds = correction({"ok": True, "ex": float(sg_["ex"]), "ey": float(sg_["ey"]), "eth": 0.0}, cal, False)
                        if math.hypot(dh[0] - ds[0], dh[1] - ds[1]) > SEG_POS_MM:
                            if log:
                                log(f"놓는 위치 보정 {hh:g} mm: 템플릿 X {dh[0]:+.2f} Y {dh[1]:+.2f} / YOLO X {ds[0]:+.2f} Y {ds[1]:+.2f} mm 로 엇갈려 YOLO 값으로 옮김")
                            dh = ds
                    mmh = math.hypot(dh[0], dh[1])
                    if log:
                        log(f"놓는 위치 보정 {hh:g} mm (Z {z:.1f}){' 확인' if k else ''}: 화면 차이 {mh['ex']:+.1f}, {mh['ey']:+.1f}px → X {dh[0]:+.2f} Y {dh[1]:+.2f} mm")
                    low = hh < mh_ - 1
                    # 12/16 17:36: 20 mm 에서 0.98 mm 남았는데 1.0 안이라 안 고치고 넣어 홈에 안 들어감
                    # → 높이마다 0.5 mm 안으로 고침. 팩이 홈 벽에 걸려 안 움직이면(아래 '옮겨도 그대로') 그때 그대로 넣음
                    if mmh <= tol_s:
                        break
                    if mmh > FAR_MM:                  # 잘못 찾은 것 → 따라가지 않고 위로 올라가 다시
                        again = True
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: {mmh:.1f} mm 로 잘못 읽음 → 따라가지 않고 위로 올라가 다시")
                        break
                    if low and mmh > STEP_MAX_MM:
                        again = True
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: {mmh:.1f} mm 어긋남 → 위로 올라가 처음부터 다시 맞춤")
                        nt = [tot[0] + dh[0], tot[1] + dh[1], tot[2]]
                        if math.hypot(nt[0], nt[1]) <= cfg["guide_max_mm"]:
                            tot[:] = nt
                        break
                    if prev is not None and math.hypot(dh[0] - prev[0], dh[1] - prev[1]) < STUCK_MM and mmh <= STEP_MAX_MM:
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: 옮겨도 그대로 ({mmh:.2f} mm) - 팩이 홈에 걸린 것으로 보고 그대로 넣음")
                        break
                    if k == STEP_TRIES - 1:
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: {mmh:.2f} mm 남았지만 그대로 내려감")
                        break
                    nt = [tot[0] + dh[0], tot[1] + dh[1], tot[2]]
                    if math.hypot(nt[0], nt[1]) > cfg["guide_max_mm"]:
                        if log:
                            log(f"놓는 위치 보정 {hh:g} mm: 더 옮기면 상한({cfg['guide_max_mm']:g} mm)을 넘어 지금 자리로 내려감")
                        break
                    tot[:] = nt
                    prev = dh
                if again:
                    break
            if not again:
                return res()
            if top == RETRY_TOP:
                if log:
                    log(f"놓는 위치 보정: {RETRY_TOP}번 다시 올라가 맞춰도 내려가며 어긋남 → 지금까지 맞춘 대로 넣음")
                return dict(res(), gave_up=True)      # 못 맞춘 채 넣음 → [잘 들어감]을 눌러도 기준값으로 안 배움
            ok, msg = robot.movel(shifted(list(p0), *tot), vel=STEP_VEL, acc=STEP_VEL, abort=abort)   # 재는 높이로 되돌아감
            if not ok:
                raise GuideError(f"놓는 위치 보정: 위로 못 올라감: {msg}")
        return res()

    rot_off, prev_th = False, None
    for i in range(int(cfg["guide_iters"]) + 1):
        if i == 0 and not height_ok(cfg):
            raise GuideError(f"놓는 위치 보정: 재는 높이({cfg['guide_meas_mm']:g} mm)가 정답 사진을 잡은 높이와 다릅니다 → [자동 설정]을 한 번 하세요")
        if abort is not None and abort.is_set():
            raise GuideError("중단됨")
        m = _gm(settle=max(cfg["guide_settle_s"], FIRST_SETTLE_S) if i == 0 else cfg["guide_settle_s"])
        for _ in range(2):                           # 12/16 Dan: 멈추지 말 것 → 못 찾으면 조금 기다렸다 다시 잼
            if m.get("ok"):
                break
            if abort is not None and abort.is_set():
                raise GuideError("중단됨")
            m = _gm(settle=max(cfg["guide_settle_s"], 0.5))
        if not m.get("ok"):
            if log:
                log(f"놓는 위치 보정: 세 번 재도 {m.get('why', '못 잼')} → 지금까지 맞춘 대로 넣음 (X {tot[0]:+.2f} Y {tot[1]:+.2f} mm)")
            return {"dx": round(tot[0], 2), "dy": round(tot[1], 2), "dth": round(tot[2], 2), "tries": i}
        if m.get("tpl_why") and log:
            log(f"놓는 위치 보정 {i + 1}: 정답 사진으로 못 찾음({m['tpl_why']}) → YOLO 위치로 맞춤")
        if rot3 and not rot_off:
            m = _med3(m)
            if log and m.get("eths"):
                log(f"놓는 위치 보정 {i + 1}: 회전 3장 {m['eths']}° → 중간 {m['eth']:+.2f}°")
        if i == 0 and not m.get("combo_same") and max(float(m.get("tone_diff") or 0), float(m.get("tank_diff") or 0)) > TONE_DIFF_MAX and log:
            log(f"놓는 위치 보정: 이 색 조합과 색이 가까운 정답 사진이 없어 가장 비슷한 사진으로 맞춤 (색 차이 파워팩 {float(m.get('tone_diff') or 0):.0f}, 탱크 {float(m.get('tank_diff') or 0):.0f})")
        d = correction(m, cal, cfg.get("guide_rot_on", True))
        sg0 = m.get("seg") if isinstance(m.get("seg"), dict) else None
        if sg0 and sg0.get("ok") and sg0.get("ex") is not None and sg0.get("ey") is not None:
            ds = correction({"ok": True, "ex": float(sg0["ex"]), "ey": float(sg0["ey"]), "eth": 0.0}, cal, False)
            if ds and math.hypot(d[0] - ds[0], d[1] - ds[1]) > SEG_FIRST_MM:
                if log:
                    log(f"놓는 위치 보정 {i + 1}: 템플릿 X {d[0]:+.2f} Y {d[1]:+.2f} / YOLO X {ds[0]:+.2f} Y {ds[1]:+.2f} mm 로 "
                        f"{SEG_FIRST_MM:g} mm 넘게 엇갈려 YOLO 값으로 옮김")
                d = (ds[0], ds[1], d[2])
        # 12/16 15:06 검정 팩+검정 탱크: 회전을 -4.5 → -4.5 → +1.0 → +4.2° 로 읽으며 왔다 갔다, 위치도 같이 흔들려 멈춤
        # → 한 번 돌린 뒤에도 회전이 크게 남거나 부호가 바뀌면 회전 읽기를 믿지 않고 그 뒤로는 위치만 고침
        if rot3:      # 12/17: 3장 중간값 + 한 번 상한이라 '덜 줄었다'는 흔들림이 아님 → 돌렸는데 반대로 크게 넘어간 때만 회전 읽기를 그만 믿음
            shaky = i >= 1 and not rot_off and prev_th is not None and abs(d[2]) > max(dead, 1.5) and d[2] * prev_th < 0
        else:
            shaky = i >= 1 and not rot_off and abs(d[2]) > float(cfg["guide_tol_deg"]) and (prev_th is None or abs(d[2]) >= abs(prev_th) * 0.5 or d[2] * prev_th < 0)
        if shaky:
            rot_off = True
            if log:
                log(f"놓는 위치 보정: 회전 읽기가 흔들림({m.get('eth', 0):+.1f}°) → 회전은 그만 고치고 위치만 맞춤")
        if rot3 and not rot_off:
            d = (d[0], d[1], _rot_only(m))
        if rot_off:
            d = (d[0], d[1], 0.0)
        prev_th = d[2] if not rot_off else prev_th
        mm = math.hypot(d[0], d[1])
        if log:
            log(f"놓는 위치 보정 {i + 1}: 화면 차이 {m['ex']:+.1f}, {m['ey']:+.1f}px {m['eth']:+.1f}° → "
                f"X {d[0]:+.2f} Y {d[1]:+.2f} mm, {d[2]:+.2f}°")
        rt = cfg["guide_tol_deg"]
        if i >= 1:                                   # 한 번 옮긴 뒤 남은 작은 회전은 쫓지 않음: 흰·검정 같은 색끼리는 각도 읽기가 ±2° 흔들려
            rt = max(rt, dead) if rot3 else max(rt, float(cfg.get("guide_verify_deg", 0) or 0))    # 돌릴수록 왔다 갔다 함 (12/15 18:55 위치 0.4 mm 맞고 회전만 +4.8→+1.2→-1.8→-2.0)
            if abs(d[2]) <= rt:
                d = (d[0], d[1], 0.0)
        if mm <= cfg["guide_tol_mm"] and abs(d[2]) <= rt:
            if log and i >= 1 and abs(m.get("eth", 0)) > cfg["guide_tol_deg"]:
                log(f"놓는 위치 보정: 위치는 맞음, 남은 회전 {m.get('eth', 0):+.1f}° 는 {rt:g}° 안이라 그대로 넣음")
            return done(i)
        if i == int(cfg["guide_iters"]):
            if True:                                 # 12/16 Dan: 멈추지 말 것 → 남은 만큼(상한 안) 옮기고 내려가며 다시 잼
                nt = [tot[0] + d[0], tot[1] + d[1], tot[2]]
                if math.hypot(nt[0], nt[1]) <= cfg["guide_max_mm"]:
                    tot = nt
                    ok, msg = robot.movel(shifted(p0, *tot), vel=cfg["guide_vel"], acc=cfg["guide_vel"], abort=abort)
                    if not ok:
                        raise GuideError(f"놓는 위치 보정 이동 실패: {msg}")
                if log:
                    log(f"놓는 위치 보정: {i}번 옮겨도 {mm:.1f} mm 남아 한 번 더 옮기고 그대로 진행")
                return done(i + 1)
        nt = [tot[0] + d[0], tot[1] + d[1], tot[2] + d[2]]
        lim, ld = float(cfg["guide_max_mm"]), float(cfg["guide_max_deg"])
        r_ = math.hypot(nt[0], nt[1])
        if r_ > lim or abs(nt[2]) > ld:              # 12/16 Dan: 멈추지 말 것 → 상한까지만 옮기고 계속
            if r_ > lim:
                nt[0], nt[1] = nt[0] * lim / r_, nt[1] * lim / r_
            nt[2] = max(-ld, min(ld, nt[2]))
            if log:
                log(f"놓는 위치 보정: 보정량이 상한({lim:g} mm / {ld:g}°)을 넘어 상한까지만 옮김 (X {nt[0]:+.1f} Y {nt[1]:+.1f} mm)")
        tot = nt
        ok, msg = robot.movel(shifted(p0, *tot), vel=cfg["guide_vel"], acc=cfg["guide_vel"], abort=abort)
        if not ok:
            raise GuideError(f"놓는 위치 보정 이동 실패: {msg}")
        vm, vd = float(cfg.get("guide_verify_mm", 0) or 0), float(cfg.get("guide_verify_deg", 0) or 0)
        if i == 0 and vm > 0 and mm <= vm and abs(d[2]) <= vd:      # 작은 보정은 캘리브레이션을 믿고 다시 재지 않음 (시간 줄임)
            if log:
                log(f"놓는 위치 보정: 보정량이 작아 다시 재지 않고 넣음 ({mm:.1f} mm ≤ {vm:g}, {d[2]:+.1f}° ≤ {vd:g})")
            return done(1)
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
