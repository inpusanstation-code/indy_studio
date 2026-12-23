"""
비전 카메라 (ST2 Camera 1, USB)
================================
- Camera   : 카메라를 여는 스레드. 끊기면 다시 엶. 최신 프레임 1장만 보관
- judge_images() : 규칙 기반 판정 (학습 없음). 정상 기준 사진과 부품별 네모(ROI)를 비교
- Vision   : 설정·기준 사진·사진 저장·판정을 묶은 진입점 (gui/api.py, plc/k2_gateway.py 가 사용)

판정 결과: 1 PASS / 2 NG / 3 판정 불가 (카메라·기준 사진·네모가 없거나 화면이 너무 달라짐)
           / 4 조립불량 NG (ST1 조립 부위 네모가 틀림 → 공정 밖으로 배출. 2026-12-15 Dan 결정)
판정 불가는 PASS 로도 NG 로도 처리하지 않는다 → K2 CHECK 는 사람이 고를 때까지 기다린다.

지금 쓰는 카메라는 노출·초점을 프로그램에서 바꿀 수 없다(자동 노출). 그래서 네모 밖 배경의 밝기 비율로
현재 사진을 기준 사진 밝기에 맞춘 뒤 비교한다.
"""
from __future__ import annotations

import base64
import json
import math
import os
import sys
import threading
import time
from datetime import datetime

from . import config as _config
from .config import safe_replace
from .log import LOG
from . import vision_guide
from . import vision_seg

try:
    import cv2
    import numpy as np
    HAVE_CV = True
except Exception:          # opencv 없는 PC 에서도 Studio 는 떠야 함
    cv2 = np = None
    HAVE_CV = False

PASS, NG, UNDECIDED, ASM_NG = 1, 2, 3, 4          # 4 = 조립불량 NG (예전 PLC '관리자 개입' 자리, 12-15 Dan)
RESULT_TEXT = {PASS: "PASS", NG: "NG", UNDECIDED: "판정 불가", ASM_NG: "조립불량 NG"}
RESULT_TAG = {PASS: "PASS", NG: "NG", UNDECIDED: "UNDECIDED", ASM_NG: "ASMNG"}
LABELS = {"normal": "정상", "ng": "NG", "asm_ng": "조립불량NG", "undecidable": "판정불가"}
RESOLUTIONS = [[640, 480], [1280, 720], [1920, 1080]]
PROPS = {"exposure": "CAP_PROP_EXPOSURE", "focus": "CAP_PROP_FOCUS", "brightness": "CAP_PROP_BRIGHTNESS",
         "contrast": "CAP_PROP_CONTRAST", "saturation": "CAP_PROP_SATURATION", "gain": "CAP_PROP_GAIN",
         "sharpness": "CAP_PROP_SHARPNESS"}
STALE_S = 2.0
HANG_S = 8.0                    # 카메라가 이만큼 새 화면을 안 주면 (read() 가 멈춤) 새로 엶
KEEP_RESULTS = 300
YOLO_BASES = ["yolo26n.pt", "yolo11n.pt", "yolov8n.pt"]          # 판정 사진 보관 장수 (오래된 것부터 지움)

DEFAULTS = {"index": 0, "cam_name": "", "width": 1280, "height": 720, "autostart": False, "settle_s": 0.5,
            "still_s": 0.5, "still_timeout_s": 3.0, "still_pct": 1.0,      # 제품이 멈췄는지 확인 (timeout 0 = 끔)
            "pixel_diff": 40, "max_diff_pct": 25.0, "max_shift_px": 15, "search_px": 40, "min_match": 0.7,
            # 도착 검사(ST1 조립만)에서 ST1 조립 네모가 정상 기준과 이만큼은 맞아야 PASS (2026-12-16: 검정 빈 팔레트가 0.72,
            # 정상 차체는 가장 낮은 것이 0.82 → 그 사이). 0 이면 끔
            "adj_dark": 1.0, "adj_bright": 0, "adj_contrast": 1.0,        # 화면 보정 (볼 때만. 저장·판정은 원본)
            "method": "opencv", "yolo_base": "yolo26n.pt",     # 판정 방식: opencv 규칙 / yolo (모델 없으면 opencv)
            "align": True, "align_max_px": 80,                 # 카메라 흔들림 자동 보정, 이보다 많이 움직이면 판정 불가
            "anchor": "", "anchor_px": 150,                    # 기준 부품(탱크) 이름: 넓게 찾고 다른 부품은 거기에 붙여 찾음
            "align_rects": [],               # 흔들림 보정 기준 영역(컨베이어 프레임·레일). 비우면 부품 네모 주변 뺀 배경 전체
            "arrival_min": 0.78,
            "zoom": [0.0, 0.0, 1.0, 1.0],    # 확대해서 볼 곳 (전체 화면에 대한 비율). 부품 네모는 이 안에서의 비율
            "rois": [], **vision_guide.DEFAULTS}         # guide_*: 놓는 위치 보정 (작업 자리 카메라)
_RANGE = {"index": (0, 9), "settle_s": (0, 5), "still_s": (0.2, 5), "still_timeout_s": (0, 30), "still_pct": (0.1, 50),
          "adj_dark": (0.3, 5), "adj_bright": (-100, 100), "adj_contrast": (0.3, 3), "pixel_diff": (5, 200), "max_diff_pct": (1, 100),
          "max_shift_px": (1, 200), "search_px": (0, 200), "min_match": (0.6, 1),
          "align_max_px": (5, 400), "anchor_px": (10, 400)}     # 실제 사진: 정상 0.93 이상, 빠짐 0.55 이하 → 0.6 아래로는 못 내림
# 부품별 엄격함: (모양 일치 최소값에 더할 값, 달라져도 되는 면적 배수, 허용 위치 차이 배수)
TOL = {"loose": (-0.1, 1.6, 1.6), "mid": (0.0, 1.0, 1.0), "strict": (0.1, 0.6, 0.6)}
MIN_CONTRAST = 0.35        # 네모 안 명암이 기준 사진의 이 배수보다 약하면 빠진 것으로 봄


# ---------------------------------------------------------------- 설정 정리
def norm_rois(lst) -> list:
    """네모 좌표는 사진 크기에 대한 0~1 비율 [x, y, w, h]. 이름은 겹치지 않게"""
    out, seen = [], set()
    for i, r in enumerate(lst or []):
        x, y, w, h = [float(v) for v in r["rect"]]
        x, y = min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)
        w, h = min(w, 1.0 - x), min(h, 1.0 - y)
        if w < 0.01 or h < 0.01:
            raise ValueError(f"네모 {i + 1} 이 너무 작습니다")
        name = str(r.get("name") or "").strip()[:30] or f"부품{i + 1}"
        base, k = name, 2
        while name in seen:
            name, k = f"{base}_{k}", k + 1
        seen.add(name)
        out.append({"name": name, "rect": [round(v, 5) for v in (x, y, w, h)],
                    "tol": r.get("tol") if r.get("tol") in TOL else "mid",
                    **({"asm": True} if r.get("asm") else {})})     # ST1 조립 부위: 틀리면 조립불량 NG(4)
    return out


def ng_result(parts, rois) -> int:
    """틀린 부품 중 ST1 조립 부위(asm) 네모가 하나라도 있으면 조립불량 NG, 아니면 NG"""
    asm = {r["name"] for r in rois if r.get("asm")}
    return ASM_NG if any(not p["ok"] and p["name"] in asm for p in parts) else NG


def norm_cfg(d: dict) -> dict:
    c = {**DEFAULTS, **{k: v for k, v in (d or {}).items() if k in DEFAULTS}}
    if d and "guide_verify_mm" not in d and "guide_vel" in d:     # 12/15 빠르게: 한 번만 보정 속도·회전 허용을 올림
        c.update(guide_vel=max(float(d.get("guide_vel", 10)), 30), guide_down_vel=max(float(d.get("guide_down_vel", 40)), 60),
                 guide_tol_deg=max(float(d.get("guide_tol_deg", 0.5)), 1.0), guide_rot_deg=min(float(d.get("guide_rot_deg", 20)), 12.0))
    for k, (lo, hi) in _RANGE.items():
        c[k] = type(DEFAULTS[k])(min(max(float(c[k]), lo), hi))
    c["width"], c["height"] = int(c["width"]), int(c["height"])
    if [c["width"], c["height"]] not in RESOLUTIONS:
        c["width"], c["height"] = DEFAULTS["width"], DEFAULTS["height"]
    c["autostart"] = bool(c["autostart"])
    c["cam_name"] = str(c["cam_name"] or "")[:120]
    c["method"] = c["method"] if c["method"] in ("opencv", "yolo") else "opencv"
    c["yolo_base"] = c["yolo_base"] if c["yolo_base"] in YOLO_BASES else DEFAULTS["yolo_base"]
    c["rois"] = norm_rois(c["rois"])
    c["align"] = bool(c["align"])
    c["align_rects"] = [r["rect"] for r in norm_rois([{"name": "a", "rect": x} for x in (c["align_rects"] or [])
                                                      if isinstance(x, (list, tuple))])][:8]
    c["anchor"] = c["anchor"] if c["anchor"] in [r["name"] for r in c["rois"]] else ""
    c["zoom"] = norm_zoom(c["zoom"])
    vision_guide.norm(c, [r["name"] for r in c["rois"]])
    return c


def norm_zoom(z):
    try:
        x, y, w, h = [min(max(float(v), 0.0), 1.0) for v in z]
    except Exception:
        return [0.0, 0.0, 1.0, 1.0]
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    if w < 0.05 or h < 0.05:
        raise ValueError("확대할 곳이 너무 작습니다")
    return [round(v, 5) for v in (x, y, w, h)]


def crop(img, cfg):
    """확대할 곳만 원본 해상도 그대로 잘라 냄 (판정·화면·판정 사진 모두 이 사진으로)"""
    z = cfg.get("zoom") or [0.0, 0.0, 1.0, 1.0]
    if img is None or z == [0.0, 0.0, 1.0, 1.0]:
        return img
    h, w = img.shape[:2]
    x0, y0, x1, y1 = _px(z, w, h)
    return img[y0:max(y1, y0 + 8), x0:max(x1, x0 + 8)]


# ---------------------------------------------------------------- 화면 보정
def correct(img, cfg):
    """밝은 곳 어둡게(감마) → 대비 → 밝기. 이미 하얗게 날아간 곳(255)의 무늬는 되살릴 수 없다"""
    g, b, c = cfg["adj_dark"], cfg["adj_bright"], cfg["adj_contrast"]
    if (g, b, c) == (1.0, 0, 1.0):
        return img
    y = 255.0 * (np.arange(256) / 255.0) ** g
    return cv2.LUT(img, np.clip((y - 128) * c + 128 + b, 0, 255).astype(np.uint8))


# ---------------------------------------------------------------- 판정
def _px(rect, w, h):
    x0, y0 = int(round(rect[0] * w)), int(round(rect[1] * h))
    x1, y1 = int(round((rect[0] + rect[2]) * w)), int(round((rect[1] + rect[3]) * h))
    return max(0, x0), max(0, y0), min(w, x1), min(h, y1)


def _gain(ref, cur, rois):
    """네모 밖 배경에서 잰 채널별 밝기 비율 (기준/현재). 하얗게 날아간 곳·아주 어두운 곳은 뺌. 잴 곳이 부족하면 None"""
    h, w = ref.shape[:2]
    m = np.ones((h, w), bool)
    for r in rois:
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        m[y0:y1, x0:x1] = False
    m &= (ref.max(axis=2) < 240) & (cur.max(axis=2) < 240) & (ref.min(axis=2) > 15) & (cur.min(axis=2) > 15)
    if m.sum() < 0.01 * h * w:
        return None
    return np.median(ref[m].astype(np.float32) / cur[m].astype(np.float32), axis=0)


def _stands_out(img, x0, y0, x1, y1, limit):
    """민무늬 네모의 색이 바로 바깥과 다른가. 같으면 빠져도 알 수 없다"""
    h, w = img.shape[:2]
    m = max(6, int(0.4 * max(x1 - x0, y1 - y0)))
    X0, Y0, X1, Y1 = max(0, x0 - m), max(0, y0 - m), min(w, x1 + m), min(h, y1 + m)
    ring = np.ones((Y1 - Y0, X1 - X0), bool)
    ring[y0 - Y0:y1 - Y0, x0 - X0:x1 - X0] = False
    if not ring.any():
        return False
    out = np.median(img[Y0:Y1, X0:X1][ring], axis=0)
    return float(np.abs(out - img[y0:y1, x0:x1].mean(axis=(0, 1))).max()) > limit


class _NoJudge(Exception):
    pass


def _roi_full(rect, cfg):
    """확대한 곳 기준 네모 → 전체 화면 기준 비율"""
    z = cfg.get("zoom") or [0.0, 0.0, 1.0, 1.0]
    return [z[0] + rect[0] * z[2], z[1] + rect[1] * z[3], rect[2] * z[2], rect[3] * z[3]]


ALIGN_BG_GAP_PX, ALIGN_BG_GAP_DEG = 5.0, 0.5   # 컨베이어 무늬 맞춤이 배경과 이보다 다르면 배경 값


def align_images(ref, cur, cfg):
    """카메라가 조금 움직이거나 기울어도 맞춰 줌. 부품 네모 주변(제품이 놓이는 곳)은 빼고 배경(프레임·레일·바닥)의
    특징점으로 지금 사진 → 기준 사진 이동·회전을 구해 지금 사진을 기준 사진 자리로 옮긴다.
    반환 (옮긴 사진, 정보). 정보 ok=False 면 못 맞춘 것 (사진은 그대로)"""
    h, w = ref.shape[:2]
    k = 640.0 / w if w > 640 else 1.0
    sw, sh = int(round(w * k)), int(round(h * k))
    g1 = cv2.cvtColor(cv2.resize(ref, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    g2 = cv2.cvtColor(cv2.resize(cur, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    mask = np.full((sh, sw), 255, np.uint8)       # 배경: 부품 네모 주변 뺀 나머지
    pad = int((cfg["search_px"] + cfg.get("anchor_px", 0) + 20) * k)
    for r in cfg["rois"]:
        x0, y0, x1, y1 = _px(_roi_full(r["rect"], cfg), sw, sh)
        mask[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad] = 0
    if mask.mean() < 255 * 0.08:                 # 배경이 너무 적으면 네모 쪽도 씀 (RANSAC 이 움직인 제품은 걸러 냄)
        mask[:] = 255
    conv = None                                   # 추가 기준: 사람이 그린 컨베이어 프레임·레일 (케이블·조명 바뀜에 안 흔들림)
    if cfg.get("align_rects"):
        conv = np.zeros((sh, sw), np.uint8)
        for rc in cfg["align_rects"]:
            x0, y0, x1, y1 = _px(_roi_full(rc, cfg), sw, sh)
            conv[y0:y1, x0:x1] = 255
        for r in cfg["rois"]:                     # 제품 자리는 빼되 넓게 빼지 않음 (레일이 제품 바로 옆이라)
            x0, y0, x1, y1 = _px(_roi_full(r["rect"], cfg), sw, sh)
            conv[max(0, y0 - 4):y1 + 4, max(0, x0 - 4):x1 + 4] = 0
        if not conv.any():
            conv = None

    def fail(why):
        return cur, {"ok": False, "why": why}

    def by_points(mask):
        """특징점 짝 + RANSAC (움직인 제품 등 안 맞는 점은 버림). 반환 (M 지금→기준, 맞은 점 수) 또는 None"""
        orb = cv2.ORB_create(3000)
        k1, d1 = orb.detectAndCompute(g1, mask)
        k2, d2 = orb.detectAndCompute(g2, mask)
        if d1 is None or d2 is None or len(k1) < 30 or len(k2) < 30:
            return None
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d2, d1, k=2)
        good = [m for m, *n in pairs if n and m.distance < 0.8 * n[0].distance]
        if len(good) < 20:
            return None
        src = np.float32([k2[m.queryIdx].pt for m in good])
        dst = np.float32([k1[m.trainIdx].pt for m in good])
        M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=3.0, maxIters=3000, confidence=0.995)
        n_in = int(inl.sum()) if inl is not None else 0
        return (M, n_in) if M is not None and n_in >= 15 else None

    def by_texture(mask):
        """특징점이 부족할 때: 위상 상관으로 이동을 먼저 잡고 ECC 로 회전까지 (배경 무늬 전체로 맞춤)"""
        f1, f2 = g1.astype(np.float32), g2.astype(np.float32)
        m = mask > 0
        f1[~m], f2[~m] = float(f1[m].mean()), float(f2[m].mean())
        (sx, sy), _ = cv2.phaseCorrelate(f1, f2)
        W = np.float32([[1, 0, sx], [0, 1, sy]])
        try:
            cc, W = cv2.findTransformECC(f1, f2, W, cv2.MOTION_EUCLIDEAN,
                                         (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 100, 1e-5), mask, 5)
        except cv2.error:
            return None
        return (cv2.invertAffineTransform(W).astype(np.float64), round(float(cc), 2)) if cc >= 0.6 else None

    c = np.array([w / 2.0, h / 2.0])

    def solve(m):
        got, how = by_points(m), "points"
        if got is None:
            got, how = by_texture(m), "texture"
        if got is None:
            return None
        M, n_in = got
        M = np.array(M, np.float64)
        M[:, 2] /= k                              # 작은 사진 → 원래 크기
        sc = float(np.hypot(M[0, 0], M[1, 0]))
        if abs(sc - 1.0) > 0.05:
            return None
        deg = float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))
        dx, dy = c - (M[:, :2] @ c + M[:, 2])     # 화면이 움직인 양 (기준 사진 → 지금, 가운데 기준). 회전 + = 화면에서 시계 반대 방향
        return M, {"ok": True, "dx": round(float(dx), 1), "dy": round(float(dy), 1), "deg": round(deg, 2),
                   "move": round(float(np.hypot(dx, dy)), 1), "how": how, "points" if how == "points" else "match": n_in,
                   "scale_pct": round((1.0 / sc - 1.0) * 100, 1)}

    def conveyor_h(m):
        """컨베이어(평평한 한 면)로 원근까지: 호모그래피 → 이동·회전·거리(크기)·기울기를 나눠서 봄. 반환 (H 지금→기준, 정보) 또는 None"""
        orb = cv2.ORB_create(3000)
        k1, d1 = orb.detectAndCompute(g1, m)
        k2, d2 = orb.detectAndCompute(g2, m)
        if d1 is None or d2 is None or len(k1) < 30 or len(k2) < 30:
            return None
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d2, d1, k=2)
        good = [a for a, *n in pairs if n and a.distance < 0.8 * n[0].distance]
        if len(good) < 30:
            return None
        src = np.float32([k2[a.queryIdx].pt for a in good])
        dst = np.float32([k1[a.trainIdx].pt for a in good])
        H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 3.0, maxIters=3000, confidence=0.995)
        if H is None or inl is None or int(inl.sum()) < 25:
            return None
        sel = inl.ravel() > 0                     # 원근이 정말 필요한가: 같은 점들에서 원근 vs 이동·회전만 오차 비교
        A, _ = cv2.estimateAffinePartial2D(src[sel], dst[sel])
        if A is not None:
            e_h = float(np.linalg.norm(cv2.perspectiveTransform(src[sel][None], H)[0] - dst[sel], axis=1).mean())
            e_a = float(np.linalg.norm(src[sel] @ A[:, :2].T + A[:, 2] - dst[sel], axis=1).mean())
            need = e_a > 0.8 and e_h < 0.7 * e_a   # 640 폭 기준 픽셀
        else:
            need = True
        S = np.diag([k, k, 1.0])
        H = np.linalg.inv(S) @ H @ S              # 작은 사진 → 원래 크기
        H /= H[2, 2]

        def local(x, y):                          # 그 점 근처의 크기 배율 (기준 ← 지금)
            q = np.array([x, y, 1.0]); d = H[2] @ q
            J = (H[:2, :2] * d - np.outer(H[:2] @ q, H[2, :2])) / d ** 2
            return float(np.sqrt(abs(np.linalg.det(J))))
        sc = local(*c)
        tx = (local(0, c[1]) - local(w, c[1])) / sc * 100    # 좌우가 다르게 커짐 = 좌우로 기울어짐
        ty = (local(c[0], 0) - local(c[0], h)) / sc * 100    # 위아래 = 앞뒤로 기울어짐
        q = H @ np.array([c[0], c[1], 1.0])
        dx, dy = c - q[:2] / q[2]
        a = (H[:2, :2] * (H[2] @ [c[0], c[1], 1.0]) - np.outer(H[:2] @ [c[0], c[1], 1.0], H[2, :2]))
        deg = float(np.degrees(np.arctan2(a[1, 0] - a[0, 1], a[0, 0] + a[1, 1])))
        return H, {"dx": round(float(dx), 1), "dy": round(float(dy), 1), "deg": round(deg, 2),
                   "scale_pct": round((1.0 / sc - 1.0) * 100, 1), "tilt_x": round(tx, 1), "tilt_y": round(ty, 1),
                   "points_h": int(inl.sum()), "need": need}

    bg = solve(mask)
    cv_ = solve(conv) if conv is not None else None
    ch = conveyor_h(conv) if conv is not None else None
    conv_gap = None
    if cv_ is not None and bg is not None and cv_[1]["how"] == "texture" and bg[1]["how"] == "points":
        # 12/21 Dan OK: 컨베이어에 특징점이 모자라 무늬(texture)로 맞추면 엉뚱한 자리에 맞춰짐 (12/21 09:19 검정 탱크: 실제 0° 인데 -1.7°)
        # → 배경 특징점으로 맞춘 값과 크게 다르면 배경 값을 씀
        g_ = float(np.hypot(bg[1]["dx"] - cv_[1]["dx"], bg[1]["dy"] - cv_[1]["dy"]))
        if g_ > ALIGN_BG_GAP_PX or abs(bg[1]["deg"] - cv_[1]["deg"]) > ALIGN_BG_GAP_DEG:
            conv_gap, cv_ = round(g_, 1), None
    if cv_ is not None:                           # 컨베이어로 맞춘 걸 씀. 배경과 많이 다르면 알려 줌
        M, info = cv_
        info["base"] = "컨베이어"
        if ch is not None:
            Hc, hi = ch
            kinds = []
            if info["move"] >= 1.5:
                kinds.append("이동")
            if abs(info["deg"]) >= 0.2:
                kinds.append("회전")
            if abs(hi["scale_pct"]) >= 1.0:
                kinds.append("거리(크기 " + f"{hi['scale_pct']:+.1f}%)")
            if max(abs(hi["tilt_x"]), abs(hi["tilt_y"])) >= 1.0:
                kinds.append(f"기울기(좌우 {hi['tilt_x']:+.1f}%, 앞뒤 {hi['tilt_y']:+.1f}%)")
            if not hi["need"]:                    # 원근 안 써도 맞음 → 기울기는 바뀐 것 아님 (작은 값은 계산 흔들림). 거리는 이동·회전·크기로 맞춤
                kinds = [x for x in kinds if not x.startswith(("거리", "기울기"))]
                if abs(info["scale_pct"]) >= 1.0:
                    kinds.append(f"거리(크기 {info['scale_pct']:+.1f}%)")
                info.update(tilt_x=0.0, tilt_y=0.0, kinds=kinds)
            else:
                info.update(scale_pct=hi["scale_pct"], tilt_x=hi["tilt_x"], tilt_y=hi["tilt_y"], kinds=kinds)
            if hi["need"] and (abs(hi["scale_pct"]) >= 1.0 or max(abs(hi["tilt_x"]), abs(hi["tilt_y"])) >= 1.0):
                if abs(hi["scale_pct"]) > 20 or max(abs(hi["tilt_x"]), abs(hi["tilt_y"])) > 30:
                    return fail(f"카메라 거리·기울기가 너무 많이 바뀜 (크기 {hi['scale_pct']:+.0f}%, 기울기 {hi['tilt_x']:+.0f}/{hi['tilt_y']:+.0f}%)")
                info["H"] = [[round(float(v), 9) for v in row] for row in Hc]
                info.update(dx=hi["dx"], dy=hi["dy"], deg=hi["deg"], move=round(float(np.hypot(hi["dx"], hi["dy"])), 1), how="perspective")
        if bg is not None:
            gap = float(np.hypot(bg[1]["dx"] - info["dx"], bg[1]["dy"] - info["dy"]))
            info["bg_gap"] = round(gap, 1)
    elif bg is not None:
        M, info = bg
        info["base"] = "배경"
        if conv is not None:
            info["conv_fail"] = True
            if conv_gap is not None:
                info["conv_gap"] = conv_gap         # 컨베이어 무늬 값이 배경과 이만큼 달라 버림
    else:
        return fail("기준 사진과 같은 곳을 못 찾음 (배경이 많이 바뀌었거나 무늬가 부족함)")
    deg = info["deg"]
    if "H" in info:
        return apply_align(cur, info), info
    if info["move"] < 0.7 and abs(deg) < 0.05 and abs(info.get("scale_pct", 0)) < 0.3:
        return cur, info                          # 거의 안 움직임 → 흐려지지 않게 그대로
    info["M"] = [[round(float(v), 6) for v in row] for row in M]
    return apply_align(cur, info), info


def apply_align(img, al):
    if img is None or not al:
        return img
    h, w = img.shape[:2]
    if al.get("H"):                               # 거리·기울기까지 (컨베이어 기준)
        return cv2.warpPerspective(img, np.array(al["H"], np.float64), (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    if not al.get("M"):
        return img
    return cv2.warpAffine(img, np.array(al["M"], np.float64), (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def judge_images(ref, cur, cfg) -> dict:
    """ref: 정상 기준 사진, cur: 지금 사진 (BGR). 카메라 흔들림을 맞춘 뒤 판정.
    반환 {result, msg, parts:[{name, ok, why, diff_pct, score, dx, dy, ox, oy}], align}"""
    al = None
    if cfg.get("align") and ref is not None and cur is not None and cfg["rois"] and ref.shape == cur.shape:
        try:
            cur2, al = align_images(ref, cur, cfg)
        except cv2.error as e:
            al = {"ok": False, "why": f"계산 오류 {e}"}
            cur2 = cur
        if al["ok"]:
            if al["move"] > cfg["align_max_px"] or abs(al["deg"]) > 5:
                return {"result": UNDECIDED, "parts": [], "align": al,
                        "msg": f"카메라가 기준 사진 때보다 많이 움직였습니다 (가로 {al['dx']:+.0f}, 세로 {al['dy']:+.0f}픽셀, 회전 {al['deg']:+.1f}°) - 카메라를 고정하고 기준 사진을 다시 찍으세요"}
            cur = cur2
    r = _judge_core(ref, cur, cfg)
    if al:
        r["align"] = al
        if al["ok"] and al.get("kinds"):
            r["msg"] += f" · 카메라 보정(컨베이어 기준): {', '.join(al['kinds'])} ({al['dx']:+.0f}, {al['dy']:+.0f}픽셀, {al['deg']:+.1f}°)"
        elif al["ok"] and (al["move"] >= 1.5 or abs(al["deg"]) >= 0.2):
            r["msg"] += f" · 카메라 흔들림 보정 ({al['dx']:+.0f}, {al['dy']:+.0f}픽셀, {al['deg']:+.1f}°)"
    return r


def _judge_core(ref, cur, cfg) -> dict:
    def no(msg):
        return {"result": UNDECIDED, "msg": msg, "parts": []}
    if ref is None:
        return no("기준 사진이 없습니다 - 정상 제품을 놓고 [기준 사진으로 저장]")
    if cur is None:
        return no("카메라 화면이 없습니다")
    if not cfg["rois"]:
        return no("부품 네모가 없습니다 - 기준 사진 위에 부품마다 네모를 그리세요")
    if ref.shape != cur.shape:
        return no(f"기준 사진({ref.shape[1]}x{ref.shape[0]})과 지금 해상도({cur.shape[1]}x{cur.shape[0]})가 다릅니다 - 기준 사진을 다시 저장하세요")
    ref, cur = crop(ref, cfg), crop(cur, cfg)
    g = _gain(ref, cur, cfg["rois"])
    if g is None:
        return no("밝기를 비교할 배경이 부족합니다 - 화면이 너무 밝거나 어둡지 않은지, 네모가 너무 크지 않은지 확인")
    if g.min() < 0.4 or g.max() > 2.5:
        return no(f"화면 밝기가 기준 사진과 너무 다릅니다 (x{float(g.mean()):.1f}) - 조명 확인")
    adj = np.clip(cur.astype(np.float32) * g, 0, 255).astype(np.uint8)
    # 화면 보정은 하지 않는다: 밝은 곳의 작은 밝기 변화를 크게 부풀려 정상도 NG 가 됐음 (2026-12-09)
    bref, badj = cv2.GaussianBlur(ref, (5, 5), 0), cv2.GaussianBlur(adj, (5, 5), 0)
    h, w = ref.shape[:2]

    def inner_mask(r, x0, y0, rw, rh):
        """이 네모 안에 들어 있는 다른 부품 네모는 뺀다 (탱크 판정이 파워팩 색·유무에 흔들리지 않게). 뺄 게 없으면 None"""
        m = np.full((rh, rw), 255, np.uint8)
        for o in cfg["rois"]:
            if o is r:
                continue
            a0, b0, a1, b1 = _px(o["rect"], w, h)
            ix0, iy0, ix1, iy1 = max(a0, x0), max(b0, y0), min(a1, x0 + rw), min(b1, y0 + rh)
            if ix1 > ix0 and iy1 > iy0 and (ix1 - ix0) * (iy1 - iy0) >= 0.6 * max(1, (a1 - a0) * (b1 - b0)):
                m[max(0, iy0 - y0 - 4):iy1 - y0 + 4, max(0, ix0 - x0 - 4):ix1 - x0 + 4] = 0
        return None if m.all() or m.mean() < 255 * 0.3 else m

    def one(r, ox, oy, s, anchor):
        """부품 하나. (ox, oy): 기준 부품(탱크)이 옮겨진 만큼 이 부품도 거기서 찾음"""
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        rw, rh = x1 - x0, y1 - y0
        tpl = bref[y0:y1, x0:x1]
        im = inner_mask(r, x0, y0, rw, rh)
        keep = im > 0 if im is not None else np.ones((rh, rw), bool)
        ox, oy = int(min(max(ox, -x0), w - x1)), int(min(max(oy, -y0), h - y1))
        bx, by = x0 + ox, y0 + oy
        sx0, sy0, sx1, sy1 = max(0, bx - s), max(0, by - s), min(w, bx + rw + s), min(h, by + rh + s)
        add, kd, ks = TOL[r["tol"]]
        need = max(0.6, min(0.95, cfg["min_match"] + add))
        textured = float(cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)[keep].std()) >= 5
        if not textured and not _stands_out(bref, x0, y0, x1, y1, cfg["pixel_diff"]):
            raise _NoJudge(f"{r['name']}: 기준 사진에서 부품이 바탕과 구분되지 않습니다 - 네모를 부품 테두리가 들어가게 조금 크게 다시 그리세요")
        score, dx, dy = None, 0, 0
        if textured:                               # 무늬가 있으면 주변에서 같은 모양을 찾아 얼마나 밀렸는지 잼
            mt = (cv2.matchTemplate(badj[sy0:sy1, sx0:sx1], tpl, cv2.TM_CCOEFF_NORMED) if im is None else
                  cv2.matchTemplate(badj[sy0:sy1, sx0:sx1], tpl, cv2.TM_CCOEFF_NORMED, mask=cv2.merge([im, im, im])))
            mt = np.nan_to_num(mt, nan=-1.0, posinf=-1.0, neginf=-1.0)
            _, score, _, loc = cv2.minMaxLoc(mt)
            if score >= need:
                dx, dy = sx0 + loc[0] - bx, sy0 + loc[1] - by
        cx, cy = bx + dx, by + dy
        now = badj[cy:cy + rh, cx:cx + rw]
        sat = (ref[y0:y1, x0:x1].min(axis=2) > 245) & (cur[cy:cy + rh, cx:cx + rw].min(axis=2) > 245)
        diff = 100.0 * float(((cv2.absdiff(tpl, now).max(axis=2) > cfg["pixel_diff"]) & ~sat & keep).sum()) / max(1, int(keep.sum()))
        why = ""
        gone = textured and (score < need or now[keep].std(axis=0).max() < MIN_CONTRAST * tpl[keep].std(axis=0).max())
        if gone or diff > min(60.0, cfg["max_diff_pct"] * kd):
            why = "빠짐 또는 다른 모양"
        elif not anchor and max(abs(dx), abs(dy)) > cfg["max_shift_px"] * ks:
            why = f"위치 틀어짐 (가로 {dx:+d}, 세로 {dy:+d} 픽셀)"
        return {"name": r["name"], "ok": not why, "why": why, "diff_pct": round(diff, 1),
                "score": None if score is None else round(float(score), 2), "dx": int(dx), "dy": int(dy),
                "ox": ox, "oy": oy, **({"anchor": True} if anchor else {})}

    s = int(cfg["search_px"])
    rois = cfg["rois"]
    names = [r["name"] for r in rois]
    ai = names.index(cfg.get("anchor")) if cfg.get("anchor") in names else -1
    parts, ax, ay = [None] * len(rois), 0, 0
    try:
        if ai >= 0:                                # 탱크(기준 부품)를 넓게 찾아, 다른 부품은 탱크에 붙어 있는 자리에서 찾음
            parts[ai] = one(rois[ai], 0, 0, max(s, int(cfg["anchor_px"])), True)
            if parts[ai]["ok"]:
                ax, ay = parts[ai]["dx"], parts[ai]["dy"]
        for i, r in enumerate(rois):
            if i != ai:
                parts[i] = one(r, ax, ay, s, False)
    except _NoJudge as e:
        return no(str(e))
    bad = [p for p in parts if not p["ok"]]
    tank = f" (탱크 위치 {ax:+d}, {ay:+d}픽셀)" if ai >= 0 and (ax or ay) else ""
    if not bad:
        return {"result": PASS, "msg": f"부품 {len(parts)}개 모두 정상{tank}", "parts": parts}
    return {"result": ng_result(parts, rois), "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad) + tank, "parts": parts}

def judge_multi(ref, alts, cur, cfg) -> dict:
    """기준 사진 + 추가 기준 사진(색이 다른 정상 부품 등). 부품마다 어느 한 장과 맞으면 정상"""
    r = judge_images(ref, cur, cfg)
    if r["result"] not in (NG, ASM_NG) or not alts:
        return r
    parts = [dict(p) for p in r["parts"]]
    for n, alt in enumerate(alts, 1):
        if all(p["ok"] for p in parts):
            break
        r2 = judge_images(alt, cur, cfg)
        if len(r2["parts"]) != len(parts):
            continue
        for i, p2 in enumerate(r2["parts"]):
            if not parts[i]["ok"] and p2["ok"]:
                parts[i] = {**p2, "ref": n}            # 몇 번째 추가 기준과 맞았나
    bad = [p for p in parts if not p["ok"]]
    extra = {"align": r["align"]} if "align" in r else {}
    if not bad:
        used = sorted({p["ref"] for p in parts if "ref" in p})
        return {"result": PASS, "msg": f"부품 {len(parts)}개 모두 정상 (추가 기준 {', '.join(map(str, used))}번과 맞음)", "parts": parts, **extra}
    return {"result": ng_result(parts, cfg["rois"]), "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad), "parts": parts, **extra}


ASM_NEG_MAX = 12        # 조립불량 사진은 최근 것 이만큼만 비교 (한 장에 약 0.25초)


def _asm_score(ref, cur, cfg, roi):
    """ST1 조립 네모 하나만 ref 와 비교한 모양 일치 (흔들림 보정·탱크 넓게 찾기 포함). 못 재면 None"""
    one = {**cfg, "rois": [{k: v for k, v in roi.items() if k != "asm"}],
           "anchor": roi["name"] if cfg.get("anchor") == roi["name"] else ""}
    try:
        p = judge_images(ref, cur, one)["parts"]
    except Exception:  # noqa: BLE001
        return None
    return p[0]["score"] if p else None


def check_asm_negatives(r, refs, negs, cur, cfg):
    """조립불량 사진(samples/asm_ng)과 비교: ST1 조립 네모가 정상 기준보다 조립불량 사진과 더 비슷하면 조립불량 NG.
    어두운 검정 탱크는 바디가 빠져도 정상 기준과 0.8 넘게 맞고, 스티커·위치 차이로 정상도 0.85 쯤이라
    점수 하나로는 못 가름 → 두 쪽 중 어디와 더 비슷한지로 봄 (2026-12-15)"""
    if not negs or r.get("result") not in (PASS, NG) or cur is None:
        return r
    asm = {x["name"]: x for x in cfg["rois"] if x.get("asm")}
    parts = [dict(p) for p in r.get("parts", [])]
    hit = False
    for p in parts:
        roi = asm.get(p["name"])
        if roi is None or not p["ok"]:
            continue
        bads = [s for s in (_asm_score(n, cur, cfg, roi) for n in negs) if s is not None]
        if not bads or max(bads) < 0.6:
            continue
        sb = max(bads)
        so = p["score"] if p.get("score") is not None else 0.0
        if sb >= so:                               # 정상 쪽 점수를 모든 기준(다른 색 포함)에서 다시 재 봄
            so = max([so] + [s for s in (_asm_score(x, cur, cfg, roi) for x in refs) if s is not None])
        p["asm_ok"], p["asm_ng"] = round(float(so), 2), round(float(sb), 2)
        if sb >= so:
            p.update(ok=False, why=f"조립불량 사진과 더 비슷함 (조립불량 {sb:.2f} / 정상 {so:.2f})")
            hit = True
    if not hit:
        return {**r, "parts": parts}
    bad = [p for p in parts if not p["ok"]]
    return {**r, "result": ASM_NG, "parts": parts, "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad)}


COMBO_COLORS = ("white", "black", "blue")
COMBO_KO = {"white": "흰", "black": "검정", "blue": "파랑", "?": "?"}


def classify_color(bgr, ref_level=0.0) -> str:
    """평균 색(B,G,R) → white / black / blue / ?. ref_level = 둘레(탱크)가 흰색일 때 그 밝기 (흰 탱크 위 검정 팩은 둘레 빛이 섞여 회색으로 나옴)"""
    b, g, r = [float(x) for x in bgr]
    m = (b + g + r) / 3.0
    if b - r > 35 and b - g > 10 and m < 200:
        return "blue"
    if m < max(40.0, 0.55 * ref_level):
        return "black"
    if max(b, g, r) - min(b, g, r) < 45:
        return "white"
    return "?"


_NAME_PACK = (("흰팩", "white"), ("검정팩", "black"), ("파랑팩", "blue"), ("파란팩", "blue"))
_NAME_TANK = (("흰탱크", "white"), ("검정탱크", "black"), ("파랑탱크", "blue"), ("파란탱크", "blue"))


def combo_from_name(name):
    """파일 이름에 '검정팩흰탱크'처럼 적힌 색 조합. 없으면 None"""
    p = next((c for k, c in _NAME_PACK if k in name), None)
    t = next((c for k, c in _NAME_TANK if k in name), None)
    return (p, t) if p and t else None


def ref_colors(img, pack_box, tank_box):
    """정답 사진 한 장의 (파워팩 색, 탱크 색). tank_box 에서 pack_box 를 뺀 곳 = 탱크"""
    h, w = img.shape[:2]
    mk = np.zeros((h, w), bool)
    tank = "?"
    lvl = 0.0
    if tank_box:
        x0, y0, x1, y1 = [int(v) for v in tank_box]
        mk[y0:y1, x0:x1] = True
        if pack_box:
            x0, y0, x1, y1 = [int(v) for v in pack_box]
            mk[y0:y1, x0:x1] = False
        if mk.any():
            tc = img[mk].reshape(-1, 3).mean(0)
            tank = "blue" if (tc[0] - tc[2] > 35 and tc[0] - tc[1] > 10) else "black" if tc.mean() < 90 else "white"
            lvl = float(tc.mean()) if tank == "white" else 0.0
    pack = "?"
    if pack_box:
        x0, y0, x1, y1 = [int(v) for v in pack_box]
        # 가운데 절반만 봄: 네모 가장자리에 탱크 색이 섞이면 흰 팩이 파랗게, 검정 팩이 파랗게 읽힘 (12/16 파란 탱크)
        cx0, cy0, cx1, cy1 = (3 * x0 + x1) // 4, (3 * y0 + y1) // 4, (x0 + 3 * x1) // 4, (y0 + 3 * y1) // 4
        pc = img[cy0:max(cy1, cy0 + 1), cx0:max(cx1, cx0 + 1)].reshape(-1, 3).mean(0)
        pack = classify_color(pc, lvl)
    return pack, tank


def color_diffs(f, ref, part_box, hole_box):
    """(부품 네모 안 평균 색 거리, 홈 네모에서 부품 네모를 뺀 곳 평균 색 거리) BGR. 같은 색 0~25, 흰/검정·파랑/검정 100 넘음"""
    def mean_part(im):
        x0, y0, x1, y1 = [int(v) for v in part_box]
        return im[y0:y1, x0:x1].reshape(-1, 3).mean(0)

    def mean_ring(im):
        mk = np.zeros(im.shape[:2], bool)
        x0, y0, x1, y1 = [int(v) for v in hole_box]
        mk[y0:y1, x0:x1] = True
        x0, y0, x1, y1 = [int(v) for v in part_box]
        mk[y0:y1, x0:x1] = False
        return im[mk].mean(0) if mk.any() else np.zeros(3)
    d = lambda a, b: round(float(np.linalg.norm(a.astype(float) - b.astype(float))), 1)
    return d(mean_part(f), mean_part(ref)), d(mean_ring(f), mean_ring(ref))


def only_asm(r, cfg) -> dict:
    """도착 검사(ST1→ST2 인수, ST2 부품은 아직 안 넣음): ST1 조립 네모만 봄. 틀리면 조립불량 NG, 아니면 PASS.
    ST2 부품(파워팩 등) 빠짐은 이때 당연하므로 무시. 판정 불가(3)는 그대로"""
    if r.get("result") not in (PASS, NG, ASM_NG):
        return r
    asm = {x["name"] for x in cfg["rois"] if x.get("asm")}
    if not asm:
        return {**r, "result": UNDECIDED, "parts": [],
                "msg": "도착 검사인데 'ST1 조립' 네모가 없습니다 - 비전 탭 부품 표에서 ST1 조립 부위에 체크하세요"}
    allp = r.get("parts", [])                 # 학습 사진 라벨용: 모든 네모 결과는 따로 남김 (판정은 ST1 조립만)
    parts = [dict(p) for p in allp if p["name"] in asm]
    lim = float(cfg.get("arrival_min", 0) or 0)
    for p in parts:                           # 빈 팔레트(특히 검정)가 낮은 점수로 '정상'에 걸치는 것 막기
        sc = p.get("asm_ok", p.get("score"))
        if p["ok"] and lim > 0 and sc is not None and float(sc) < lim:
            p.update(ok=False, why=f"정상 기준과 덜 맞음 ({float(sc):.2f} < {lim:.2f}, 빈 팔레트·조립불량 의심)")
    bad = [p for p in parts if not p["ok"]]
    r = {**r, "parts_all": allp}
    if bad:
        return {**r, "result": ASM_NG, "parts": parts,
                "msg": "도착 검사(ST1 조립만): " + " / ".join(f"{p['name']}: {p['why']}" for p in bad)}
    return {**r, "result": PASS, "parts": parts, "msg": f"도착 검사(ST1 조립만): {', '.join(sorted(asm))} 정상"}


def _small_area(img, rois):
    """부품 네모 전체를 둘러싼 영역(여유 10%)만 작고 흐린 흑백으로. 화면 가장자리의 케이블·사람 움직임은 안 봄"""
    h, w = img.shape[:2]
    if rois:
        x0 = max(0.0, min(r["rect"][0] for r in rois) - 0.1)
        y0 = max(0.0, min(r["rect"][1] for r in rois) - 0.1)
        x1 = min(1.0, max(r["rect"][0] + r["rect"][2] for r in rois) + 0.1)
        y1 = min(1.0, max(r["rect"][1] + r["rect"][3] for r in rois) + 0.1)
        img = img[int(y0 * h):max(int(y0 * h) + 8, int(y1 * h)), int(x0 * w):max(int(x0 * w) + 8, int(x1 * w))]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    k = 240.0 / max(g.shape)
    if k < 1:
        g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(g, (3, 3), 0).astype(np.float32)


def motion_pct(a, b) -> float:
    """두 화면 사이에 달라진 면적(%). 자동 노출로 전체가 같이 밝아진 것은 움직임으로 안 봄"""
    if a.shape != b.shape:
        return 100.0
    k = float(a.mean() + 1) / float(b.mean() + 1)
    k = min(max(k, 0.8), 1.25)
    return 100.0 * float((np.abs(a - b * k) > 15).mean())


def guide_lines(m) -> list:
    """놓는 위치 보정에서 잰 값 글자 줄 (보정 사진·녹화 영상이 같이 씀)"""
    lines = [f"{m['time']}  " + (f"d {m['ex']:+.1f},{m['ey']:+.1f}px {m['eth']:+.2f}deg" if m.get("ok") else "NOT FOUND")
             + ("  [seg]" if m.get("method") == "seg" else "")]
    sg = m.get("seg")
    if sg:
        lines.append("seg " + (f"d {sg['ex']:+.1f},{sg['ey']:+.1f}px" if sg.get("ok") else "not found"))
    a = m.get("align")
    if a:
        lines.append(f"camera shift {a['dx']:+.0f},{a['dy']:+.0f}px {a['deg']:+.1f}deg (aligned)" if a.get("ok") else "camera align failed (raw)")
    if m.get("part") and m.get("hole"):
        lines.append(f"score part {m['part']['score']} hole {m['hole']['score']}" + (f"  ref#{m['ref'][-1] if m.get('ref', '').startswith('다른') else 0}" if m.get("ref") else ""))
    if "dx_mm" in m:
        lines.append(f"robot X {m['dx_mm']:+.2f} Y {m['dy_mm']:+.2f} mm  {m['dth_deg']:+.2f} deg")
    return lines


def annotate(img, cfg, res):
    """판정 사진에 네모 표시 (cv2 는 한글을 못 그려서 번호만)"""
    out = img.copy()
    h, w = out.shape[:2]
    ok = {p["name"]: p["ok"] for p in res.get("parts", [])}
    mv = {p["name"]: (p.get("ox", 0) + p.get("dx", 0), p.get("oy", 0) + p.get("dy", 0)) for p in res.get("parts", [])}
    for i, r in enumerate(cfg["rois"]):
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        mx, my = mv.get(r["name"], (0, 0))           # 찾은 자리에 그림
        x0, x1, y0, y1 = x0 + mx, x1 + mx, y0 + my, y1 + my
        col = {True: (80, 200, 60), False: (60, 60, 240)}.get(ok.get(r["name"]), (200, 200, 200))
        if res.get("forced"):                        # 부품은 제자리지만 색 조합 등으로 NG
            col = (60, 60, 240)
        quad = next((p["quad"] for p in res.get("parts", []) if p["name"] == r["name"] and p.get("quad")), None)
        if quad:                                     # 도착 검사: 실제로 비교한 자리·각도 그대로
            cv2.polylines(out, [np.array(quad, np.int32)], True, col, 3)
            x0, y0 = quad[0]
        else:
            cv2.rectangle(out, (x0, y0), (x1, y1), col, 3)
        cv2.putText(out, str(i + 1), (x0 + 5, y0 + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.9, col, 2)
    return out


# ---------------------------------------------------------------- 카메라
def _open_camera(index, width, height):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(index)
    if not cap.isOpened():
        cap.release()
        return None, f"카메라 {index}번을 열 수 없습니다 (USB 연결, 다른 프로그램이 쓰는지 확인)"
    if os.name == "nt" and cap.get(cv2.CAP_PROP_BRIGHTNESS) == -1 and cap.get(cv2.CAP_PROP_CONTRAST) == -1:
        cap.release()         # USB 카메라가 빠지면 OBS 가상 카메라가 0번이 된다 → 그 화면으로 판정하면 안 됨
        return None, f"카메라 {index}번은 가상 카메라(OBS 등)로 보입니다 - USB 카메라 연결과 번호를 확인하세요"
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap, ""


def dshow_names():
    """DirectShow 영상 장치 이름 목록 (OpenCV DSHOW 번호와 같은 순서). 못 읽으면 []"""
    if os.name != "nt":
        return []
    import ctypes as C
    import uuid
    ole = C.oledll.ole32
    P = C.c_void_p

    def G(s):
        return (C.c_byte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)

    def vt(p, i, *types):
        return C.WINFUNCTYPE(C.c_long, P, *types)(C.cast(C.cast(p, C.POINTER(P))[0], C.POINTER(P))[i])

    def rel(p):
        if p:
            vt(p, 2)(p)

    class VARIANT(C.Structure):
        _fields_ = [("vt", C.c_ushort), ("r1", C.c_ushort), ("r2", C.c_ushort), ("r3", C.c_ushort), ("val", P), ("pad", P)]
    try:
        ole.CoInitializeEx(None, 0)
    except OSError:
        pass
    out, de, en = [], P(), P()
    try:
        ole.CoCreateInstance(G("62BE5D10-60EB-11d0-BD3B-00A0C911CE86"), None, 1, G("29840822-5B84-11D0-BD3B-00A0C911CE86"), C.byref(de))
        hr = vt(de, 3, P, C.POINTER(P), C.c_uint)(de, C.cast(G("860BB310-5D01-11d0-BD3B-00A0C911CE86"), P), C.byref(en), 0)
        if hr != 0 or not en:
            return []
        while True:
            mk, n = P(), C.c_ulong()
            if vt(en, 3, C.c_ulong, C.POINTER(P), C.POINTER(C.c_ulong))(en, 1, C.byref(mk), C.byref(n)) != 0 or not mk:
                break
            bag, name = P(), ""
            if vt(mk, 9, P, P, P, C.POINTER(P))(mk, None, None, C.cast(G("55272A00-42CB-11CE-8135-00AA004BB851"), P), C.byref(bag)) == 0:
                v = VARIANT()
                if vt(bag, 3, C.c_wchar_p, C.POINTER(VARIANT), P)(bag, "FriendlyName", C.byref(v), None) == 0 and v.vt == 8:
                    name = C.wstring_at(v.val)
                    C.oledll.oleaut32.VariantClear(C.byref(v))
                rel(bag)
            out.append(name)
            rel(mk)
    except Exception:
        return []
    finally:
        rel(en)
        rel(de)
    return out


class Camera:
    def __init__(self, opener=_open_camera, names=None):
        self._open = opener
        self._names = names or dshow_names
        self.on_open = None              # (번호, 장치 이름) - 켜질 때마다 알림
        self.index, self.name = None, ""
        self._lock = threading.Lock()
        self._ctl = threading.Lock()
        self._stop = None
        self._thread = None
        self._frame, self._t, self._n = None, 0.0, 0
        self._jobs = []
        self.error, self.fps, self.size = "", 0.0, None
        self._args = None
        self._t_start = 0.0
        self._beat = 0.0
        self._dog = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg):
        with self._ctl:
            if self.running:
                return
            self.error = ""
            self._args = (cfg["index"], cfg["width"], cfg["height"], cfg.get("cam_name", ""))
            self._spawn()
            if self._dog is None or not self._dog.is_alive():
                self._dog = threading.Thread(target=self._watch, daemon=True)
                self._dog.start()

    def _spawn(self):
        self._stop = threading.Event()
        self._t_start = time.time()
        with self._lock:
            self._t = 0.0
        self._thread = threading.Thread(target=self._loop, daemon=True, args=(self._stop,) + self._args)
        self._thread.start()

    def _watch(self):
        """카메라 스레드가 read()·열기에서 멈추면 (USB·드라이버) 그 스레드는 버리고 새로 엶. 사람이 끈 것은 건드리지 않음"""
        while True:
            time.sleep(1.0)
            with self._ctl:
                if self._stop is None or self._stop.is_set() or not self.running:
                    continue
                last = max(self._beat, self._t_start)       # 카메라 스레드가 마지막으로 살아 움직인 때
                if time.time() - last < HANG_S * (1 if self._t else 2):
                    continue
                self.error = "카메라 화면이 멈춤 - 다시 여는 중"
                LOG.warn("VISION", f"카메라 {self.index}번 ({self.name}) 화면이 {time.time() - last:.0f}초 멈춤 → 다시 엶")
                self._stop.set()                 # 멈춘 스레드는 풀리면 스스로 끝남
                self._spawn()

    def stop(self):
        with self._ctl:
            if self.running:
                self._stop.set()
                self._thread.join(timeout=5)
                if self._thread.is_alive():      # read() 에서 멈춰 안 끝남 → 버림 (다음 켜기가 새로 열 수 있게)
                    LOG.warn("VISION", "카메라 스레드가 멈춰 있어 버리고 끔")
                    self._thread = None
            with self._lock:
                self._frame, self._t = None, 0.0
            self.fps, self.size = 0.0, None

    def _pick(self, index, want):
        """Windows 를 다시 켜면 카메라 번호가 바뀔 수 있다 → 지난번에 쓴 장치 이름으로 번호를 다시 찾음"""
        box = []                         # COM 은 따로 짧은 스레드에서 (카메라 스레드의 OpenCV COM 설정을 건드리지 않게)
        t = threading.Thread(target=lambda: box.append(list(self._names())), daemon=True)
        t.start()
        t.join(3.0)
        names = box[0] if box else []
        if want and want in names and names.index(want) != index:
            i = names.index(want)
            LOG.info("VISION", f"카메라 '{want}' 번호가 {index}번 → {i}번으로 바뀌어 {i}번을 엽니다")
            return i, want
        if want and names and want not in names:
            return None, want                # 기억한 카메라가 PC에 없음 → 다른 카메라(OBS 등)를 대신 열지 않음
        return index, names[index] if 0 <= index < len(names) else ""

    def _loop(self, stop, index, width, height, want=""):
        cap, t_fps, n_fps, fails = None, time.time(), 0, 0
        try:
            while not stop.is_set():
                self._beat = time.time()
                if cap is None:
                    i, name = self._pick(index, want)
                    if i is None:
                        cap, err = None, f"카메라 '{name}' 가 PC에 연결돼 있지 않습니다 - USB 선·포트를 확인하세요 (다시 꽂으면 저절로 켜짐)"
                    else:
                        cap, err = self._open(i, width, height)
                    if cap is None:
                        if err != self.error:
                            LOG.warn("VISION", err)
                        self.error = err
                        stop.wait(2.0)
                        continue
                    self.index, self.name = i, name
                    LOG.info("VISION", f"카메라 {i}번 켜짐" + (f" ({name})" if name else ""))
                    if self.on_open:
                        try:
                            self.on_open(i, name)
                        except Exception as e:
                            LOG.warn("VISION", f"카메라 번호 저장 실패: {e}")
                    fails, t_fps, n_fps = 0, time.time(), 0
                with self._lock:
                    jobs, self._jobs = self._jobs, []
                for fn, ev, box in jobs:
                    try:
                        box.append(fn(cap))
                    except Exception as e:
                        LOG.warn("VISION", f"카메라 설정 오류: {e}")
                    ev.set()
                ok, f = cap.read()
                if not ok or f is None:
                    fails += 1
                    if fails >= 10:
                        self.error = "카메라 화면 끊김 - 다시 여는 중"
                        LOG.warn("VISION", self.error)
                        cap.release()
                        cap = None
                        stop.wait(1.0)
                    else:
                        stop.wait(0.05)
                    continue
                fails = 0
                self.error = ""
                with self._lock:
                    self._frame, self._t = f, time.time()
                    self._n += 1
                self.size = [f.shape[1], f.shape[0]]
                n_fps += 1
                el = time.time() - t_fps
                if el >= 1.0:
                    self.fps, t_fps, n_fps = n_fps / el, time.time(), 0
        except Exception as e:
            self.error = f"카메라 오류: {e}"
            LOG.error("VISION", self.error)
        finally:
            if cap is not None:
                cap.release()

    def frame(self):
        """(프레임, 번호). 2초 넘게 새 화면이 없으면 (None, 0)"""
        with self._lock:
            if self._frame is None or time.time() - self._t > STALE_S:
                return None, 0
            return self._frame, self._n

    def fresh(self, count=3, timeout=4.0):
        """지금부터 새로 찍힌 count 장의 평균 (잡음 줄임). 못 받으면 None"""
        with self._lock:
            last = self._n + 1          # 호출 순간 이미 찍히던 1장은 버림
        got, end = [], time.time() + timeout
        while len(got) < count and time.time() < end:
            f, n = self.frame()
            if f is not None and n > last:
                if got and got[0].shape != f.shape:
                    got = []
                got.append(f)
                last = n
            time.sleep(0.01)
        if len(got) < count:
            return None
        return np.mean(np.stack(got).astype(np.float32), axis=0).astype(np.uint8)

    def wait_still(self, cfg):
        """제품이 멈출 때까지 기다림: 기준 화면과 still_s 동안 계속 거의 같으면 멈춘 것.
        달라지면 그 화면을 새 기준으로 삼아 다시 잼 (천천히 움직이는 것도 잡음).
        반환 (True 멈춤 / False 시간 안에 안 멈춤 / None 화면 없음, 걸린 시간, 마지막 변화 %)"""
        t0 = time.time()
        anchor, t_anchor, same, last_n, pct, seen = None, 0.0, 0, 0, 0.0, 0.0
        while time.time() - t0 <= cfg["still_timeout_s"]:
            f, n = self.frame()
            if f is not None and n != last_n:
                last_n, now = n, time.time()
                s = _small_area(crop(f, cfg), cfg["rois"])
                if anchor is None or seen and now - seen > 0.5:    # 화면이 끊겼다 왔으면 처음부터
                    anchor, t_anchor, same = s, now, 0
                else:
                    pct = motion_pct(anchor, s)
                    if pct > cfg["still_pct"]:
                        anchor, t_anchor, same = s, now, 0
                    else:
                        same += 1
                        if same >= 4 and now - t_anchor >= cfg["still_s"]:
                            return True, now - t0, pct
                seen = now
            time.sleep(0.02)
        return (None if not seen or time.time() - seen > 1.0 else False), time.time() - t0, pct

    def do(self, fn, timeout=3.0):
        """카메라 스레드에서 fn(cap) 실행. 꺼져 있거나 응답 없으면 None"""
        if not self.running:
            return None
        ev, box = threading.Event(), []
        with self._lock:
            self._jobs.append((fn, ev, box))
        ev.wait(timeout)
        return box[0] if box else None


# ---------------------------------------------------------------- 사진 파일
def _jpg(img, width=0, q=80) -> str:
    if width and img.shape[1] > width:
        img = cv2.resize(img, (width, int(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    ok, b = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return base64.b64encode(b.tobytes()).decode() if ok else ""


def _write_img(path, img):
    """한글 경로에서도 저장되게 (cv2.imwrite 는 Windows 한글 경로에서 실패)"""
    ok, b = cv2.imencode(os.path.splitext(path)[1], img)
    if not ok:
        raise ValueError("사진 저장 실패")
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(b.tobytes())
    safe_replace(tmp, path)


def _read_img(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return cv2.imdecode(np.frombuffer(f.read(), np.uint8), cv2.IMREAD_COLOR)


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]


# ---------------------------------------------------------------- 검사 기록 (2026-12-16 MAIN 4차 지시: 원본 사진·판정 표시본·시각, 재전송도 같은 ID)
CHECK_TYPES = {3: "ST1 차체 선검사(도착)", 1: "팩 검사"}


def _now_ms():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class CheckRecords:
    """PLC CHECK 요청 1건 = 기록 1건. vision_data/checks/YYYYMMDD/<검사 ID>/ 에
    meta.json(제품·검사종류·시도번호·요청/판정/게시/ACK 시각·결과) + shotN_original.jpg(카메라 원본) + shotN_annotated.jpg(판정 표시본).
    같은 (CYCLE_ID, CHECK_ID, ATTEMPT) 요청이 다시 오면(재전송) 같은 검사 ID 를 쓰고 사진은 shot2, shot3 … 으로 더함.
    CYCLE_ID 0 은 제품을 가를 수 없어 요청마다 새 ID. 하루 목록은 checks/index_YYYYMMDD.jsonl (바뀔 때마다 한 줄)"""

    def __init__(self, root):
        self.root = os.path.join(root, "checks")
        self._lock = threading.Lock()

    def _dir(self, rec):
        return os.path.join(self.root, rec["day"], rec["id"])

    def open(self, station="ST2", rid="", cycle_id=0, check_id=0, attempt=0, recovery=0, mode="") -> dict:
        now = datetime.now()
        day = now.strftime("%Y%m%d")
        base = f"{station}-{day}-C{int(cycle_id)}-K{int(check_id)}-A{int(attempt)}"
        rid_ = base if int(cycle_id) else f"{base}-{now.strftime('%H%M%S%f')[:-3]}"
        with self._lock:
            d = os.path.join(self.root, day, rid_)
            rec = None
            if os.path.exists(os.path.join(d, "meta.json")):
                # 읽기 실패 시 기존 이력을 새 검사로 덮어쓰지 않는다.
                with open(os.path.join(d, "meta.json"), encoding="utf-8") as f:
                    rec = json.load(f)
                if not isinstance(rec, dict) or not isinstance(rec.get("requests"), list):
                    raise ValueError(f"검사 기록 형식 오류: {rid_}")
            if rec is None:
                rec = {"id": rid_, "day": day, "station": station, "robot": rid, "cycle_id": int(cycle_id),
                       "check_id": int(check_id), "check_type": CHECK_TYPES.get(int(check_id), f"CHECK {check_id}"),
                       "attempt": int(attempt), "recovery": int(recovery), "mode": mode, "requests": []}
            req = {"req_ts": _now_ms()}
            if station == "ST2" and int(check_id) == 3:
                req["color_code"] = None  # 이 촬영의 실측값만 사용. 이전 촬영·지그·기본 색은 사용하지 않음
            rec["requests"].append(req)
            rec["retransmit"] = len(rec["requests"]) - 1
            self._save(rec, "req")
        return rec

    def add_shot(self, rec, original, annotated, r, *, judged_ts=None):
        with self._lock:
            cur = rec["requests"][-1]
            # 늦게 끝난 검사나 동일 요청의 재호출이 기존 촬영·색인을 덮지 않게 한다.
            if any(key in cur for key in ("judged_ts", "aborted_ts", "posted_ts", "acked_ts")):
                return
            d = self._dir(rec)
            n = max((q.get("shot") or 0 for q in rec["requests"]), default=0) + 1
            files = {}
            if original is not None:
                files["original"] = f"shot{n}_original.jpg"
                _write_img(os.path.join(d, files["original"]), original)
            if annotated is not None:
                files["annotated"] = f"shot{n}_annotated.jpg"
                _write_img(os.path.join(d, files["annotated"]), annotated)
            if "color_code" in cur:
                color = r.get("color_code")
                cur["color_code"] = color if color in COMBO_COLORS and r.get("result") in (PASS, NG, ASM_NG) else None
            cur.update(shot=n, judged_ts=judged_ts or _now_ms(), vision_result=r.get("result"), vision_text=r.get("text"),
                       vision_msg=r.get("msg", ""), parts=[{"name": p.get("name"), "ok": p.get("ok")} for p in r.get("parts", [])],
                       **files)
            self._save(rec, "judged")

    def mark(self, rec, what, **kw):
        with self._lock:
            cur = rec["requests"][-1]
            cur[what + "_ts"] = _now_ms()
            cur.update(kw)
            if "result" in kw:
                rec["result"], rec["result_name"] = kw["result"], kw.get("result_name", "")
            self._save(rec, what)

    def _save(self, rec, what):
        d = self._dir(rec)
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "meta.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        safe_replace(tmp, os.path.join(d, "meta.json"))
        cur = rec["requests"][-1]
        # MAIN은 색인으로 meta.json을 찾는다. 파일 교체가 끝난 뒤 같은 판정 시각을 게시한다.
        ts = cur["judged_ts"] if what == "judged" and "color_code" in cur else _now_ms()
        line = {"ts": ts, "what": what, "id": rec["id"], "cycle_id": rec["cycle_id"], "check_id": rec["check_id"],
                "check_type": rec["check_type"], "attempt": rec["attempt"], "retransmit": rec.get("retransmit", 0),
                "result": cur.get("result", cur.get("vision_result")), "msg": cur.get("vision_msg", "")}
        with open(os.path.join(self.root, f"index_{rec['day']}.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def list(self, day=None, limit=200):
        day = day or datetime.now().strftime("%Y%m%d")
        d = os.path.join(self.root, day)
        out = []
        if os.path.isdir(d):
            for n in sorted(os.listdir(d))[-limit:]:
                try:
                    with open(os.path.join(d, n, "meta.json"), encoding="utf-8") as f:
                        out.append(json.load(f))
                except (OSError, ValueError):
                    pass
        return out


def _recycle(paths):
    """Windows 휴지통으로 보냄 (되살릴 수 있게). 휴지통이 없는 환경이면 지우지 않고 오류"""
    if os.name != "nt":
        raise ValueError("휴지통으로 보내기는 Windows 에서만 됩니다")
    import ctypes
    from ctypes import wintypes as wt

    class Op(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("func", wt.UINT), ("src", ctypes.c_void_p), ("dst", ctypes.c_void_p), ("flags", wt.WORD),
                    ("aborted", wt.BOOL), ("maps", ctypes.c_void_p), ("title", wt.LPCWSTR)]
    buf = ctypes.create_unicode_buffer("\0".join(os.path.abspath(p) for p in paths) + "\0")
    op = Op(func=3, src=ctypes.addressof(buf), flags=0x0040 | 0x0010 | 0x0004 | 0x0400)     # 휴지통 | 묻지 않음 | 조용히
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) or op.aborted:
        raise ValueError("휴지통으로 보내지 못한 사진이 있습니다")


def work_camera_folder():
    """작업 자리 카메라 폴더 (settings.json 옆 vision_work). 처음이면 'USB CAMERA' 이름으로 찾게 해 둠 (D435 를 잡지 않게)"""
    d = os.path.join(os.path.dirname(_config.SETTINGS_PATH), "vision_work")
    p = os.path.join(d, "vision.json")
    if not os.path.exists(p):
        os.makedirs(d, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"cam_name": "USB CAMERA", "index": 2, "autostart": True, "align": False}, f, ensure_ascii=False, indent=1)
    return d


class Vision:
    def __init__(self, folder=None, opener=_open_camera, names=None):
        # settings.json 옆 (시험에서는 임시 폴더가 되어 실제 설정·카메라를 건드리지 않음)
        self.dir = folder or os.path.join(os.path.dirname(_config.SETTINGS_PATH), "vision_data")
        self.cfg_path = os.path.join(self.dir, "vision.json")
        self.ref_path = os.path.join(self.dir, "reference.png")
        self.alt_dir = os.path.join(self.dir, "ref_extra")        # 추가 기준 사진 (색이 다른 정상 부품 등)
        self.alts, self.alt_names = [], []
        self._lock = threading.RLock()
        self._jlock = threading.Lock()
        self.cam = Camera(opener, names)
        self.cam.on_open = self._remember
        from . import vision_yolo, vision_arrival
        self.arrival = vision_arrival.ArrivalRefs(os.path.join(self.dir, "ref_arrival"))   # 도착 검사 전용 기준 (2026-12-23)
        self.yolo = vision_yolo
        self.data = vision_yolo.Dataset(os.path.join(self.dir, "dataset"))
        self.last_capture_ds = None
        self.guide_last = None
        threading.Thread(target=self.data.boxed_sync, daemon=True).start()     # 박스 그린 사본 (dataset_boxed) 채우기
        self.model = vision_yolo.Model(self.dir)
        self.checks = CheckRecords(self.dir)
        self.trainer = vision_yolo.Trainer(self.dir)
        self.last = None
        self.ref = None
        self.cfg = norm_cfg({})
        try:
            if os.path.exists(self.cfg_path):
                with open(self.cfg_path, encoding="utf-8") as f:
                    self.cfg = norm_cfg(json.load(f))
            if HAVE_CV:
                self.ref = _read_img(self.ref_path)
                self._load_alts()
        except Exception as e:
            LOG.error("VISION", f"비전 설정 읽기 실패: {e}")
        try:
            if self.ref is not None:
                self.arrival.load(_read_img, self.ref.shape)
        except Exception as e:
            LOG.error("VISION", f"도착 검사 기준 사진 읽기 실패 → 예전 방식으로 판정: {e}")
        if HAVE_CV and self.cfg["autostart"]:
            self.cam.start(self.cfg)

    def _alt_paths(self):
        try:
            return [os.path.join(self.alt_dir, n) for n in sorted(os.listdir(self.alt_dir)) if n.endswith(".png")]
        except OSError:
            return []

    def _asm_negs(self):
        """samples/asm_ng 최근 사진 (바뀌었을 때만 다시 읽음)"""
        d = os.path.join(self.dir, "samples", "asm_ng")
        names = sorted(n for n in os.listdir(d) if n.endswith(".png"))[-ASM_NEG_MAX:] if os.path.isdir(d) else []
        if names != getattr(self, "_neg_names", None):
            imgs = [_read_img(os.path.join(d, n)) for n in names]
            self._neg_names, self._negs = names, [x for x in imgs if x is not None]
        return self._negs

    def _load_alts(self):
        pairs = [(os.path.basename(p), _read_img(p)) for p in self._alt_paths()]
        pairs = [(n, x) for n, x in pairs if x is not None]
        self.alt_names = [n for n, _ in pairs]
        self.alts = [x for _, x in pairs]

    PREV_SHOW = 6

    def _prev_names(self):
        """이전 기준 사진 (새 기준을 저장할 때 남겨 둔 것), 새것부터"""
        try:
            return sorted((n for n in os.listdir(self.dir) if n.startswith("reference_이전_") and n.endswith(".png")), reverse=True)
        except OSError:
            return []

    def _ref_items(self, with_prev=False):
        items = [("main", "기준 사진 (지금 쓰는 것)" if with_prev else "기준 사진", self.ref)] if self.ref is not None else []
        items += [(n, f"다른 색 {i}", x) for i, (n, x) in enumerate(zip(self.alt_names, self.alts), 1)]
        if with_prev:
            for n in self._prev_names()[:self.PREV_SHOW]:
                s = n[len("reference_이전_"):-4]                 # 20261214_163927_571 = 이 사진이 밀려난 때
                t = f"{s[4:6]}/{s[6:8]} {s[9:11]}:{s[11:13]}:{s[13:15]}" if len(s) >= 15 else s
                x = _read_img(os.path.join(self.dir, n))
                if x is not None:
                    items.append(("prev:" + n, f"이전 기준 (~{t})", x))
        return items

    def ref_combos(self) -> dict:
        """색 조합(파워팩 × 탱크)마다 정답 사진이 몇 장 있나. 사진 색은 네모 안 평균 색으로 자동 판별"""
        cfg = self.cfg
        work = bool(cfg.get("guide_part") and cfg.get("guide_hole"))
        marks = self._combo_marks()
        items = []
        for k, label, x in self._ref_items(False):
            h, w = x.shape[:2]
            R = self._rois_full_px(w, h)
            if work:
                pk, tk = R.get(cfg["guide_part"]), R.get(cfg["guide_hole"])
            else:                                   # 검사 카메라: 탱크 = 기준(탱크) 네모, 파워팩 = 그 밖의 첫 네모
                an = cfg.get("anchor") or (cfg["rois"][0]["name"] if cfg["rois"] else "")
                tk = R.get(an)
                pk = next((R[r["name"]] for r in cfg["rois"] if r["name"] != an), None)
            if k == "main":
                p = os.path.join(self.dir, "reference.png")
                t = time.strftime("%Y%m%d_%H%M%S", time.localtime(os.path.getmtime(p))) if os.path.exists(p) else ""
            else:
                t = k[len("추가기준_"):len("추가기준_") + 15] if k.startswith("추가기준_") else ""
            src = "auto"
            fixed = marks.get(self._combo_key(k)) or combo_from_name(k)
            if fixed:                                   # 사람이 정한 색 (우클릭 [색 고치기]) 또는 파일 이름
                pack, tank = fixed[0], fixed[1]
                src = "set"
            else:
                try:
                    pack, tank = ref_colors(x, pk, tk)
                except Exception:
                    pack, tank = "?", "?"
            h3 = False
            if work:
                try:
                    h3 = bool(self.href_z(k))
                except Exception:
                    h3 = False
            items.append({"id": k, "label": label, "pack": pack, "tank": tank, "stamp": t, "src": src, "h3": h3})
        grid = [{"pack": p, "tank": t, "ids": [i["id"] for i in items if i["pack"] == p and i["tank"] == t]}
                for t in COMBO_COLORS for p in COMBO_COLORS]
        unknown = [i for i in items if i["pack"] == "?" or i["tank"] == "?"]
        asm = []                                   # 조립불량 NG 사진 (samples/asm_ng): ST1 조립 부위라 탱크 색별로
        if not work:
            d = os.path.join(self.dir, "samples", "asm_ng")
            for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
                if not n.endswith(".png"):
                    continue
                x = _read_img(os.path.join(d, n))
                if x is None:
                    continue
                h, w = x.shape[:2]
                R = self._rois_full_px(w, h)
                an = cfg.get("anchor") or (cfg["rois"][0]["name"] if cfg["rois"] else "")
                pk = next((R[r["name"]] for r in cfg["rois"] if r["name"] != an), None)
                try:
                    pack, tank = ref_colors(x, pk, R.get(an))
                except Exception:
                    pack, tank = "?", "?"
                asm.append({"id": f"asm_ng/{n}", "pack": pack, "tank": tank})
        asm_grid = [{"tank": t, "ids": [a["id"] for a in asm if a["tank"] == t]} for t in COMBO_COLORS]
        return {"kind": "work" if work else "insp", "items": items, "grid": grid, "unknown": unknown,
                "asm": asm, "asm_grid": asm_grid, "colors": list(COMBO_COLORS), "ko": COMBO_KO}

    def ref_prev_to_alt(self, rid):
        """이전 기준 사진을 '다른 색' 기준으로 추가 (지금 기준은 그대로)"""
        n = rid[5:] if rid.startswith("prev:") else ""
        if not n or n not in self._prev_names():
            raise ValueError("그 이전 기준 사진이 없습니다")
        f = _read_img(os.path.join(self.dir, n))
        if f is None or self.ref is None or f.shape != self.ref.shape:
            raise ValueError("사진을 읽을 수 없거나 크기가 기준 사진과 다릅니다")
        os.makedirs(self.alt_dir, exist_ok=True)
        _write_img(os.path.join(self.alt_dir, f"추가기준_{_stamp()}.png"), f)
        os.remove(os.path.join(self.dir, n))
        self._load_alts()
        LOG.info("VISION", f"이전 기준 사진 {n} 을 다른 색 기준으로 추가")
        return len(self.alts)

    def alt_remove(self, rid):
        """다른 색 기준 하나 빼기 → 이전 기준으로 옮김 (지우지 않음, 다시 살릴 수 있음)"""
        if rid not in self.alt_names:
            raise ValueError("그 사진이 없습니다")
        safe_replace(os.path.join(self.alt_dir, rid), os.path.join(self.dir, f"reference_이전_{_stamp()}.png"))
        self._load_alts()
        return len(self.alts)

    def _combo_key(self, rid):
        """색 표시 열쇠: 다른 색 사진은 파일 이름, 지금 기준 사진은 그 파일 시각 (바뀌면 다시 자동)"""
        if rid == "main":
            p = os.path.join(self.dir, "reference.png")
            return "main@%d" % int(os.path.getmtime(p)) if os.path.exists(p) else "main"
        return rid

    def _combo_marks(self) -> dict:
        try:
            with open(os.path.join(self.dir, "ref_colors.json"), encoding="utf-8") as fp:
                return json.load(fp)
        except (OSError, ValueError):
            return {}

    def ref_set_combo(self, ids, pack, tank):
        """정답 사진 색 조합을 사람이 정함 (자동 판별이 틀릴 때). ref_colors.json 에 적음"""
        if pack not in COMBO_COLORS or tank not in COMBO_COLORS:
            raise ValueError("색이 이상합니다")
        m = self._combo_marks()
        for rid in ids:
            if rid != "main" and rid not in self.alt_names:
                continue
            m[self._combo_key(rid)] = [pack, tank]
        p = os.path.join(self.dir, "ref_colors.json")
        with open(p + ".tmp", "w", encoding="utf-8") as fp:
            json.dump(m, fp, ensure_ascii=False, indent=1)
        safe_replace(p + ".tmp", p)

    def ref_prev_remove(self, rid):
        """이전 기준 사진 빼기 → reference_뺀것 폴더로 옮김 (지우지 않음)"""
        n = rid[5:] if rid.startswith("prev:") else ""
        if not n or n not in self._prev_names():
            raise ValueError("그 이전 기준 사진이 없습니다")
        d = os.path.join(self.dir, "reference_뺀것")
        os.makedirs(d, exist_ok=True)
        safe_replace(os.path.join(self.dir, n), os.path.join(d, n))

    def ref_restore(self, rid):
        """이전 기준 사진을 다시 기준으로. 지금 기준은 이전 기준으로 남김. 네모는 그대로"""
        n = rid[5:] if rid.startswith("prev:") else ""
        if not n or n not in self._prev_names():
            raise ValueError("그 이전 기준 사진이 없습니다")
        p = os.path.join(self.dir, n)
        f = _read_img(p)
        if f is None:
            raise ValueError("사진 파일을 읽을 수 없습니다")
        self._put_reference(f)
        os.remove(p)                                             # 같은 사진이 reference.png 로 들어갔으니 사본은 뺌
        LOG.info("VISION", f"이전 기준 사진 {n} 을 다시 기준으로")

    def ref_list(self) -> list:
        """기준 사진 + 다른 색 기준 작은 사진 (확대한 곳만, 보기 보정 적용)"""
        return [{"id": k, "label": t, "img": _jpg(correct(crop(x, self.cfg), self.cfg), 320, 75)} for k, t, x in self._ref_items(True)]

    def ref_view(self, rid) -> str:
        for k, _, x in self._ref_items(rid.startswith("prev:")):
            if k == rid:
                return _jpg(correct(crop(x, self.cfg), self.cfg), 1600, 88)
        return ""

    def add_alt_reference(self) -> int:
        """지금 화면을 추가 기준 사진으로 (기준 사진과 같이 씀). 기준 사진이 먼저 있어야 함"""
        if self.ref is not None and not os.path.exists(self.ref_path):
            self.ref = None                    # 기준 사진 파일을 밖에서 치웠으면 메모리의 옛 사진도 버림
        if self.ref is None:
            self._put_reference(self._grab(5))     # 기준 사진이 없으면 지금 화면이 기준 사진
            LOG.info("VISION", "기준 사진이 없어 지금 화면을 기준 사진으로 저장")
            return 0
        f = self._grab(5)
        if f.shape != self.ref.shape:
            raise ValueError("해상도가 기준 사진과 다릅니다")
        os.makedirs(self.alt_dir, exist_ok=True)
        _write_img(os.path.join(self.alt_dir, f"추가기준_{_stamp()}.png"), f)
        self._load_alts()
        return len(self.alts)

    def _need_cv(self):
        if not HAVE_CV:
            raise ValueError("opencv 가 없습니다 - 명령창에서 pip install opencv-python")

    def _remember(self, index, name):
        """켜진 카메라의 번호·이름을 기억 (다음에 번호가 바뀌어도 이름으로 찾게). 카메라 스레드에서 불림 → 다시 열지 않음"""
        if name and (self.cfg["index"] != index or self.cfg["cam_name"] != name):
            self.save({"index": index, "cam_name": name}, restart=False)

    def save(self, d: dict, restart=True):
        """바뀐 항목만 저장. 카메라 번호·해상도가 바뀌면 다시 엶"""
        with self._lock:
            old = self.cfg
            d = dict(d or {})
            if restart and "index" in d and int(d["index"]) != old["index"] and "cam_name" not in d:
                d["cam_name"] = ""               # 사람이 번호를 직접 바꾸면 그 번호의 장치를 새로 기억
            new = norm_cfg({**old, **d})
            if new["zoom"] != old["zoom"] and "rois" not in (d or {}):
                new["rois"] = []                 # 네모는 확대한 곳 기준이라 확대가 바뀌면 다시 그려야 함
            os.makedirs(self.dir, exist_ok=True)
            tmp = self.cfg_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(new, f, ensure_ascii=False, indent=2)
            safe_replace(tmp, self.cfg_path)
            self.cfg = new
        if restart and self.cam.running and any(old[k] != new[k] for k in ("index", "width", "height")):
            self.cam.stop()
            self.cam.start(new)

    def start(self):
        self._need_cv()
        self.cam.start(self.cfg)

    # ---------------------------------------------------------- 놓는 위치 보정 (작업 자리 카메라)
    @property
    def icfg(self):
        """검사·학습용 설정: 놓는 위치 보정용 네모(부품·홈)는 빼고 (검사 부품이 아님)"""
        c = self.cfg
        skip = {c.get("guide_part"), c.get("guide_hole")} - {"", None}
        return {**c, "rois": [r for r in c["rois"] if r["name"] not in skip]} if skip else c

    def _rois_full_px(self, w, h):
        return {r["name"]: _px(_roi_full(r["rect"], self.cfg), w, h) for r in self.cfg["rois"]}

    # ---- 높이별 정답 사진 (넣으면서 다시 재기): ref_h/<사진 이름>@<높이>.png
    def _href_name(self, key):
        if key == "main":
            return "main_%d" % int(os.path.getmtime(self.ref_path)) if os.path.exists(self.ref_path) else None
        if not key:
            return None
        return key[:-4] if key.endswith(".png") else key

    def href_path(self, key, h):
        n = self._href_name(key)
        return os.path.join(self.dir, "ref_h", f"{n}@{int(round(float(h)))}.png") if n else None

    def href_heights(self, key) -> list:
        """이 정답 사진에 딸린 낮은 높이 사진들 (mm, 높은 것부터)"""
        n, d = self._href_name(key), os.path.join(self.dir, "ref_h")
        if not n or not os.path.isdir(d):
            return []
        out = []
        for f in os.listdir(d):
            if f.startswith(n + "@") and f.endswith(".png"):
                try:
                    out.append(int(f[len(n) + 1:-4]))
                except ValueError:
                    pass
        return sorted(out, reverse=True)

    def href_z(self, key) -> dict:
        """정답 사진을 찍을 때 로봇 툴 높이(절대 Z, mm) {높이: Z}. 놓는 점 Z 를 다시 교시해도 사진 찍은 높이 그대로 가려고"""
        n = self._href_name(key)
        p = os.path.join(self.dir, "ref_h", f"{n}.json") if n else None
        try:
            with open(p, encoding="utf-8") as fp:
                return {int(k): float(v) for k, v in (json.load(fp).get("z") or {}).items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def save_href_z(self, key, zs: dict, pose=None):
        n = self._href_name(key)
        if not n:
            raise ValueError("정답 사진 이름을 모릅니다")
        d = os.path.join(self.dir, "ref_h")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{n}.json"), "w", encoding="utf-8") as fp:
            json.dump({"z": {str(int(round(k))): round(float(v), 3) for k, v in zs.items()}, "inserted": pose,
                       "at": datetime.now().isoformat(timespec="seconds")}, fp, ensure_ascii=False)

    def save_href(self, key, h, frame):
        p = self.href_path(key, h)
        if not p:
            raise ValueError("정답 사진 이름을 모릅니다")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        _write_img(p, frame)

    def ref_key(self, label):
        """보정 결과의 ref 이름('정답 사진' / '다른 색 N') → 파일 열쇠 ('main' / 추가기준_….png)"""
        if label == "정답 사진":
            return "main"
        if isinstance(label, str) and label.startswith("다른 색 "):
            try:
                i = int(label.split()[-1]) - 1
            except ValueError:
                return None
            return self.alt_names[i] if 0 <= i < len(self.alt_names) else None
        return None

    def guide_measure(self, settle=0.0, at_h=None, key=None) -> dict:
        """한 장 찍어 부품이 홈에서 얼마나 밀렸나·돌아갔나 (로봇은 안 움직임).
        at_h·key: 넣으며 내려가는 중 - 그 정답 사진(key)을 at_h mm 높이에서 찍은 사진과만 비교"""
        self._need_cv()
        cfg = self.cfg
        if not self.cam.running:
            self.cam.start(cfg)
            time.sleep(1.5)
        if settle:
            time.sleep(settle)
        f = self.cam.fresh(3, 6.0)
        if f is None:
            m = {"ok": False, "why": self.cam.error or "카메라 화면이 없습니다"}
        else:
            raw = f                                    # YOLO-seg 는 카메라 맞추기 전 원래 화면으로 (팩·홈 차이만 봄)
            h, w = f.shape[:2]
            rois = self._rois_full_px(w, h)
            refs = ([("정답 사진", self.ref)] if self.ref is not None else []) + \
                [(f"다른 색 {i}", x) for i, x in enumerate(self.alts, 1)]
            # 12/18 14:28 Dan OK: 흰 팩/검정 탱크(정답 사진 없는 조합)가 옛 기본 정답 사진(낮은 높이 사진 없음)에 맞춰져
            # 3 mm 빗나가고 내려가며 다시 재지도 않아 안 들어감 → 낮은 높이 사진이 있는 다른 색 사진이 하나라도 있으면 기본 사진은 후보에서 뺌
            if at_h is None and self.ref is not None and not self.href_heights("main") \
                    and any(self.href_heights(n) for n in self.alt_names):
                refs = [r for r in refs if r[0] != "정답 사진"]
            if at_h is not None:
                hp = self.href_path(key, at_h)
                hx = _read_img(hp) if hp and os.path.exists(hp) else None
                if hx is None and abs(float(at_h) - float(cfg.get("guide_meas_mm") or 0)) < 0.5:   # 재는 높이 = 그 정답 사진 자체
                    hx = self.ref if key == "main" else (self.alts[self.alt_names.index(key)] if key in self.alt_names else None)
                refs = [(f"{key}@{int(round(float(at_h)))}", hx)] if hx is not None else []
            m, best = {"ok": False, "why": "작업 자리 카메라 정답 사진이 없습니다 (부품을 든 채 홈 위에서 찍으세요)" if at_h is None
                       else f"{at_h:g} mm 높이 정답 사진이 없습니다"}, -1.0
            al, back = None, None
            if cfg.get("align") and self.ref is not None and f.shape == self.ref.shape:
                # 카메라가 움직여도: 컨베이어(그려 둔 보정 기준, 없으면 배경)로 지금 화면을 정답 사진 찍을 때 자리로 옮긴 뒤 잼
                # → 부품·홈 위치와 캘리브레이션(픽셀→mm)이 정답 사진 기준 그대로 맞음
                try:
                    f2, al = align_images(self.ref, f, cfg)
                except cv2.error as e:
                    f2, al = f, {"ok": False, "why": f"계산 오류 {e}"}
                if al.get("ok"):
                    if al["move"] > cfg["align_max_px"] or abs(al["deg"]) > 5:
                        refs = []
                        m = {"ok": False, "why": f"카메라가 정답 사진 때보다 너무 많이 움직였습니다 (가로 {al['dx']:+.0f}, 세로 {al['dy']:+.0f}픽셀, "
                                                f"회전 {al['deg']:+.1f}°, 한도 {cfg['align_max_px']}픽셀) - 카메라를 고정하고 정답 사진·캘리브레이션을 다시 하세요"}
                    else:
                        T = al.get("H") if al.get("H") is not None else al.get("M")
                        if T is not None:
                            T = np.asarray(T, np.float64)
                            T = np.vstack([T, [0, 0, 1]]) if T.shape == (2, 3) else T
                            Ti = np.linalg.inv(T)            # 맞춘 화면 → 지금 실시간 화면 (화면에 네모 그릴 때)

                            def back(x, y, Ti=Ti):
                                q = Ti @ np.array([x, y, 1.0])
                                return float(q[0] / q[2]), float(q[1] / q[2])
                        f = f2
            # 12/16 11:54: 파란 팩이 흑백으로는 검정 팩 사진과 더 잘 맞아 그 사진이 뽑히고 '색이 다름'으로 멈췄음
            # → 먼저 색이 같은 정답 사진(파워팩·탱크 색 차이 둘 다 TONE_DIFF_MAX 이하)만 골라 그 안에서 가장 잘 맞는 것. 없으면 전부
            combo_same = None
            try:
                tol = float(vision_guide.TONE_DIFF_MAX) if at_h is None else -1.0
                same = [(n, x) for n, x in refs if x is not None and x.shape == f.shape
                        and max(color_diffs(f, x, rois[cfg["guide_part"]], rois[cfg["guide_hole"]])) <= tol]
                # 12/16 14:49: 검정 팩+흰 탱크 정답 사진(12/15)이 탱크 밝기 차이 97 로 걸러져, 파란 팩 사진이 뽑히고 멈췄음
                # → 색 숫자가 멀어도 색 이름(흰·검정·파랑)이 같은 조합이면 같은 색으로 봄
                if at_h is None:
                    fc = tuple(ref_colors(f, rois[cfg["guide_part"]], rois[cfg["guide_hole"]]))
                    cmb = {i["id"]: (i["pack"], i["tank"]) for i in self.ref_combos().get("items", [])}
                    named = [(n, x) for n, x in refs if x is not None and x.shape == f.shape and cmb.get(self.ref_key(n)) == fc]
                    # 12/16 재생 검사: 어두울 때 검정 팩이 파란 팩 사진과 색 숫자로 70 안에 들어 파랑 사진이 뽑힘
                    # → 색 이름(흰·검정·파랑)까지 같은 사진이 있으면 그것만. 없으면 숫자로 가까운 것, 그것도 없으면 이름 같은 것
                    if named and "?" not in fc:
                        nn = [y for y in same if y in named] or named
                        if not [y for y in same if y in named]:
                            combo_same = f"{fc[0]}/{fc[1]}"
                        same = nn
                if same:
                    refs = same
                # 12/16 12:16: 같은 색 사진이 여럿이면 예전 사진(50 mm 한 장)이 0.001 차이로 뽑혀 내려가며 다시 재기가 안 됐음
                # → 낮은 높이 사진까지 있는(새로 잡은) 정답 사진이 있으면 그것만 (같은 색 안에서만. 다른 색 새 사진으로 넘어가지 않게)
                # 12/18: 같은 색 사진이 하나도 없을 때도(전부 후보) 낮은 높이 사진이 있는 것만 (옛 사진에 맞춰 다시 재기 없이 넣는 것 막음)
                if at_h is None:
                    newer = [(n, x) for n, x in refs if self.href_heights(self.ref_key(n))]
                    if newer:
                        refs = newer
            except Exception:
                pass
            for name, ref in refs:                     # 색마다 정답 사진 → 가장 잘 맞는 것으로
                try:
                    r = vision_guide.find(ref, f, rois, cfg["guide_part"], cfg["guide_hole"], cfg)
                except Exception as e:
                    r = {"ok": False, "why": f"계산 오류: {e}"}
                sc = min((r.get("part") or {}).get("score", 0), (r.get("hole") or {}).get("score", 0)) + (1.0 if r.get("ok") else 0.0)
                if sc > best:
                    best, m = sc, dict(r, ref=name)
                    try:                               # 색 차이: 부품 네모 안(파워팩), 홈 네모에서 부품 네모 뺀 곳(탱크). 크면 이 색 조합 정답 사진이 없는 것
                        m["tone_diff"], m["tank_diff"] = color_diffs(f, ref, rois[cfg["guide_part"]], rois[cfg["guide_hole"]])
                    except Exception:
                        pass
            for k in ("part", "hole"):                 # 화면에 그릴 네모 (전체 화면 비율, 실시간 화면 자리)
                b = m.get(k)
                if b:
                    cx, cy = back(b["cx"], b["cy"]) if back else (b["cx"], b["cy"])
                    b["box"] = [cx / w, cy / h, b["w"] / w, b["h"] / h, b["ang"] - ((al or {}).get("deg", 0) if back else 0)]
            if al is not None:
                m["align"] = {k: al[k] for k in ("ok", "dx", "dy", "deg", "move", "why", "base", "kinds") if k in al}
            m["ref_key"] = key if at_h is not None else self.ref_key(m.get("ref"))
            if combo_same and m.get("ok"):
                m["combo_same"] = combo_same
        if f is not None and cfg.get("guide_method", "tpl") in ("both", "seg"):
            m = self._guide_seg(raw, m, at_h)
        d = vision_guide.correction(m, cfg.get("guide_cal"), cfg.get("guide_rot_on", True))
        if d:
            m.update(dx_mm=round(d[0], 2), dy_mm=round(d[1], 2), dth_deg=round(d[2], 2))
        m["time"] = datetime.now().strftime("%H:%M:%S")
        if f is not None:                     # 사진 저장은 뒤에서 (로봇을 안 기다리게)
            st = _stamp() + ("" if m.get("ok") else "_못찾음")
            m["photo"] = st
            threading.Thread(target=self._guide_photo, args=(f, dict(m), st), daemon=True, name="guide-photo").start()
        self.guide_last = m
        return m

    GUIDE_KEEP = 1000
    INSERT_KEEP = 2000

    @property
    def seg_trainer(self):
        if getattr(self, "_seg_trainer", None) is None:
            self._seg_trainer = vision_seg.SegTrainer(self.dir)
        return self._seg_trainer

    def insert_img(self, stamp, width=640) -> str:
        img = _read_img(os.path.join(self.dir, "insert_check", os.path.basename(str(stamp)) + ".jpg"))
        return _jpg(img, width, 82) if img is not None else ""

    def insert_mark(self, stamp, ok) -> dict:
        """넣기 결과 표시. 잘 들어감 + YOLO-seg 기록이 있으면 그 색 조합의 '맞았을 때 값'에 더하고 기준값 다시 계산"""
        stamp = os.path.basename(str(stamp))
        p = os.path.join(self.dir, "insert_check", stamp + ".json")
        with open(p, encoding="utf-8") as fp:
            d = json.load(fp)
        before = d.get("label", "")
        d["label"] = "ok" if ok else "ng"
        d["label_at"] = datetime.now().isoformat(timespec="seconds")
        with open(p, "w", encoding="utf-8") as fp:
            json.dump(d, fp, ensure_ascii=False, default=str)
        if getattr(self, "insert_last", None) and self.insert_last.get("stamp") == stamp:
            self.insert_last = dict(self.insert_last, label=d["label"])
        msg = "안 들어감으로 표시 (기준값에는 안 씀)" if not ok else "잘 들어감으로 표시"
        if d.get("mixed"):
            msg += " · 색 혼합 NG라 학습 제외 (기준값 그대로)"
        elif ok and before != "ok" and d.get("seg_samples") and self.cfg.get("guide_cal"):
            n = vision_seg.add_ok_samples(self.dir, stamp, d.get("combo", ""), d["seg_samples"], self.cfg["guide_cal"])
            msg += f" · {d.get('combo') or '?'} 기준값 다시 계산 (이 조합 기록 {n}개)"
        elif ok and not d.get("seg_samples"):
            msg += " (YOLO-seg 기록이 없어 기준값은 그대로)"
        LOG.info("VISION", f"넣기 결과 {stamp}: {msg}")
        return {"ok": True, "msg": msg, "insert_last": getattr(self, "insert_last", None)}

    def insert_shot(self, tag=""):
        """보정해서 홈에 넣은 직후 사진 → vision_work/insert_check (넣기 성공 판정 학습용, 로봇은 안 기다림)"""
        def go():
            try:
                time.sleep(0.4)
                f = self.cam.fresh(2, 3.0) if self.cam.running else None
                if f is None:
                    return
                d = os.path.join(self.dir, "insert_check")
                os.makedirs(d, exist_ok=True)
                st = _stamp()
                _write_img(os.path.join(d, f"{st}.jpg"), f)
                g = self.guide_last or {}
                pend = getattr(self, "insert_pending", None) or {}
                # 12/17 13:19 Dan: 한 번 넣기에 사진이 두 번 찍혀(10초 안) 버튼이 두 번 눌려 같은 넣기가 두 번 기록됨
                # → 같은 넣기의 두 번째 사진은 첫 사진에 딸린 사진으로만 저장 (기록·버튼은 첫 사진 하나)
                now = time.time()
                prev = getattr(self, "_ins_prev", None)
                same = prev is not None and prev[0] == tag and now - prev[1] < 10.0
                first = prev[2] if same else None
                with open(os.path.join(d, f"{st}.json"), "w", encoding="utf-8") as fp:
                    json.dump({"tag": tag, "time": datetime.now().isoformat(timespec="seconds"), "label": "",
                               "last_measure": {k: g.get(k) for k in ("ok", "ex", "ey", "eth", "ref", "method", "seg")},
                               "seg_samples": [] if same else (pend.get("samples") or []), "combo": pend.get("combo", ""),
                               **({"mixed": pend["mixed"]} if pend.get("mixed") else {}),
                               **({"same_run_as": first} if same else {})},
                              fp, ensure_ascii=False, default=str)
                if not same:
                    self._ins_prev = (tag, now, st)
                    self.insert_last = {"stamp": st, "label": "", "combo": pend.get("combo", ""), "n": len(pend.get("samples") or []),
                                        "mixed": pend.get("mixed", ""),
                                        "time": datetime.now().strftime("%H:%M:%S"), "tag": tag}
                names = sorted(x for x in os.listdir(d) if x.endswith(".jpg"))
                for x in names[:max(0, len(names) - self.INSERT_KEEP)]:
                    for ext in (".jpg", ".json"):
                        try:
                            os.remove(os.path.join(d, x[:-4] + ext))
                        except OSError:
                            pass
            except Exception as e:
                LOG.warn("VISION", f"넣은 뒤 사진 저장 실패: {e}")
        threading.Thread(target=go, daemon=True, name="insert-shot").start()

    RELEASE_GRAB_S = 0.5

    def release_shot(self, tag=""):
        """12/22 보정해서 넣고 흡착을 끈 직후 사진 → vision_work/insert_release (놓는 순간 틀어짐 확인용, 학습에는 안 씀)
        로봇이 올라가기 전에 찍어야 해서 사진 한 장은 여기서 받고(최대 RELEASE_GRAB_S초), 저장은 따로"""
        try:
            f = self.cam.fresh(1, self.RELEASE_GRAB_S) if self.cam.running else None
        except Exception:
            f = None
        if f is None:
            return
        prev = getattr(self, "_ins_prev", None)
        of = prev[2] if prev is not None and prev[0] == tag and time.time() - prev[1] < 30.0 else ""
        def go():
            try:
                d = os.path.join(self.dir, "insert_release")
                os.makedirs(d, exist_ok=True)
                st = _stamp()
                _write_img(os.path.join(d, f"{st}.jpg"), f)
                with open(os.path.join(d, f"{st}.json"), "w", encoding="utf-8") as fp:
                    json.dump({"tag": tag, "time": datetime.now().isoformat(timespec="seconds"), "insert_check": of},
                              fp, ensure_ascii=False)
                names = sorted(x for x in os.listdir(d) if x.endswith(".jpg"))
                for x in names[:max(0, len(names) - self.INSERT_KEEP)]:
                    for ext in (".jpg", ".json"):
                        try:
                            os.remove(os.path.join(d, x[:-4] + ext))
                        except OSError:
                            pass
            except Exception as e:
                LOG.warn("VISION", f"놓은 뒤 사진 저장 실패: {e}")
        threading.Thread(target=go, daemon=True, name="release-shot").start()

    def _guide_seg(self, raw, m, at_h) -> dict:
        """12/17 YOLO-seg 넣기 보정. both: 템플릿 값 그대로 쓰고 YOLO-seg 값은 기록만 / seg: YOLO-seg 값으로 (못 찾으면 템플릿 값)"""
        cfg = self.cfg
        meth = cfg.get("guide_method", "tpl")
        if getattr(self, "seg", None) is None:
            self.seg = vision_seg.SegModel(self.dir)
        hh = float(at_h) if at_h is not None else float(cfg.get("guide_meas_mm") or 0)
        try:
            pk = tk = None
            try:
                hgt, wid = raw.shape[:2]
                rr = self._rois_full_px(wid, hgt)
                pk, tk = ref_colors(raw, rr[cfg["guide_part"]], rr[cfg["guide_hole"]])[:2]
            except Exception:
                pass
            s = self.seg.measure(raw, at_h=hh, pack=pk, tank=tk)
            sg = s.get("seg") or {}
            if at_h is None and "pack" in sg:          # 재는 높이에서만 세 단이 다 보임
                self._layer_rows = (getattr(self, "_layer_rows", None) or [])[-20:] + [
                    (time.time(), vision_seg.layer_colors(raw, sg["pack"]))]
            if "hole" in sg and "pack" in sg:          # 넣기 결과 버튼용: 이 높이에서 잰 값(기준값 빼기 전)과 그때까지 옮긴 양
                self._seg_run = (getattr(self, "_seg_run", None) or [])[-20:] + [
                    {"h": hh, "raw": [round(float(x), 2) for x in vision_seg.offsets(sg)],
                     "tot": [float(x) for x in (getattr(self, "guide_tot", None) or [0.0, 0.0, 0.0])][:2], "pack": pk, "tank": tk}]
        except Exception as e:
            s = {"ok": False, "why": f"YOLO-seg 계산 오류: {e}"}
        cal = cfg.get("guide_cal")
        def mm(x):
            d = vision_guide.correction(x, cal, False) if x.get("ok") else None
            return (f"X {d[0]:+.2f} Y {d[1]:+.2f} mm, 회전 {float(x.get('eth') or 0):+.2f}°" if d else (x.get("why") or "못 잼"))   # 12/17 회전도 같이 비교
        LOG.info("VISION", f"넣기 보정 비교 ({hh:g} mm): 템플릿 {mm(m)} / YOLO-seg {mm(s)}"
                 + (f" ({s['ex']:+.1f}, {s['ey']:+.1f}px)" if s.get("ok") else ""))
        keep = {k: s.get(k) for k in ("ok", "ex", "ey", "eth", "why")}
        if meth == "seg" and s.get("ok"):
            out = dict(m)
            out.pop("why", None)
            # 회전: YOLO-seg 아래 변 기울기는 ±1° 쯤 흔들려(12/17 검증) 위치만 고침. 회전은 템플릿이 잰 값이 있으면 그것, 없으면 0
            out.update(ok=True, ex=s["ex"], ey=s["ey"], eth=float(m.get("eth") or 0.0) if m.get("ok") else 0.0, method="seg",
                       tpl={k: m.get(k) for k in ("ok", "ex", "ey", "eth", "why")})
            out["seg_draw"] = s.get("seg")
            return out
        if meth == "both" and s.get("ok") and not m.get("ok") and m.get("ref"):
            # 12/21 Dan OK: 색이 섞인 팩은 정답 사진과 달라 템플릿이 못 찾음 → 보정 없이 넣지 말고 YOLO 위치로 (회전은 안 고침).
            # ref 가 없으면(카메라가 많이 움직임·정답 사진 없음) 예전대로 못 잼
            out = dict(m, ok=True, ex=s["ex"], ey=s["ey"], eth=0.0, method="seg(템플릿 못 찾음)", tpl_why=str(m.get("why") or "못 잼"), seg=keep)
            out.pop("why", None)
            out["seg_draw"] = s.get("seg")
            return out
        m["seg"] = keep
        if s.get("seg"):
            m["seg_draw"] = s["seg"]
        if meth == "seg":
            m["method"] = "tpl(seg 실패)"
        return m

    def guide_auto_reference(self, taught=False, same_h=False) -> dict:
        """자동 설정: 지금 자리(교시점 진입 지점)를 '제대로 맞은 자리'로 보고 정답 사진을 새로 잡음.
        예전 정답 사진의 부품 모양으로 지금 화면에서 부품을 찾아 부품 네모를 옮기고(크기도 맞춤),
        지금 화면을 정답 사진으로 (예전 것과 다른 색 사진은 '이전 기준'으로 옮김, 지우지 않음). 홈 네모는 그대로"""
        self._need_cv()
        cfg = self.cfg
        if self.ref is None:
            raise ValueError("처음 한 번은 정답 사진과 부품 네모가 있어야 합니다 (부품 모양을 알아야 함)")
        f = self._grab(5)
        h, w = f.shape[:2]
        rois = self._rois_full_px(w, h)
        if cfg.get("guide_part") not in rois:
            raise ValueError("부품 네모가 없습니다 - 3번 [부품 네모 그리기]를 한 번 해 주세요")
        x0, y0, x1, y1 = rois[cfg["guide_part"]]
        tpl = cv2.cvtColor(self.ref[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        k = 0.5
        g = cv2.cvtColor(cv2.resize(f, None, fx=k, fy=k, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        best = (-1.0, 1.0, (0, 0))
        for s in np.arange(0.6, 1.45, 0.05):                   # 높이가 다르면 크기도 다름
            t = cv2.resize(tpl, None, fx=k * s, fy=k * s, interpolation=cv2.INTER_AREA)
            if t.shape[0] < 12 or t.shape[1] < 12 or t.shape[0] >= g.shape[0] or t.shape[1] >= g.shape[1]:
                continue
            r = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
            _, mx, _, loc = cv2.minMaxLoc(r)
            if mx > best[0]:
                best = (float(mx), float(s), loc)
        sc, s, (lx, ly) = best
        jump = math.hypot(lx / k + (x1 - x0) * s / 2 - (x0 + x1) / 2, ly / k + (y1 - y0) * s / 2 - (y0 + y1) / 2)
        if sc >= 0.5 and same_h and (jump > 0.12 * w or not 0.85 <= s <= 1.18):
            if taught:
                sc = 0.0                                       # 넣은 자리 잡기: 네모는 그린 그대로
            else:
                raise ValueError(f"부품을 엉뚱한 자리에서 찾았습니다 ({jump:.0f}픽셀 떨어짐, 크기 x{s:.2f}) - 같은 높이라 부품 네모를 옮기지 않습니다. "
                                 f"색이 바뀌었으면 '다른 색 정답 사진'으로 추가하세요")
        if sc < 0.5 and not taught:
            raise ValueError(f"지금 화면에서 부품을 못 찾았습니다 (일치 {sc:.2f}) - 부품을 물고 있는지, 화면에 보이는지 확인하세요")
        if sc >= 0.5:                                       # 부품 네모를 찾은 자리로 (못 찾으면 그린 네모 그대로)
            nx, ny = lx / k, ly / k
            nw, nh = (x1 - x0) * s, (y1 - y0) * s
            z = cfg.get("zoom") or [0.0, 0.0, 1.0, 1.0]
            rect = [round(((nx / w) - z[0]) / z[2], 5), round(((ny / h) - z[1]) / z[3], 5), round(nw / w / z[2], 5), round(nh / h / z[3], 5)]
        else:
            rect = next(r["rect"] for r in cfg["rois"] if r["name"] == cfg["guide_part"])
        new = [dict(r, rect=rect) if r["name"] == cfg["guide_part"] else r for r in cfg["rois"]]
        self.save({"rois": new, "guide_ref_mm": float(cfg.get("guide_meas_mm") or 0), "guide_ref_taught": bool(taught)}, restart=False)
        if not same_h:                                       # 다른 높이에서 찍은 다른 색 사진은 이제 안 맞음
            for a in list(self.alt_names):                   # (같은 높이면 다른 색 정답 사진은 그대로 둠: 12/15 19:50 넣은 자리 정답 잡기가 다른 색 3장을 치웠음)
                self.alt_remove(a)
        self._put_reference(f)
        LOG.info("VISION", ("넣은 자리에서 들어 올려" if taught else "자동 설정:") + f" 정답 사진 새로 잡음 (부품 찾음 일치 {sc:.2f}, 크기 x{s:.2f})")
        return {"score": round(sc, 2), "scale": round(s, 2), "rect": rect}

    def guide_photo_list(self, n=60):
        """재기·JOB 보정 때 남긴 박스 사진 (최근 것부터)"""
        d = os.path.join(self.dir, "guide_photos_boxed")
        names = sorted((x for x in os.listdir(d) if x.endswith(".jpg")), reverse=True) if os.path.isdir(d) else []
        return [{"id": x, "stamp": x[:-4], "ok": "_못찾음" not in x} for x in names[:n]]

    def guide_photo_remove(self, names) -> int:
        """재기·보정 사진 빼기 → guide_photos_뺀것 으로 옮김 (박스 사본과 원본 같이, 지우지 않음)"""
        n = 0
        for name in names:
            name = os.path.basename(str(name))
            if not name.endswith(".jpg"):
                continue
            for sub_ in ("guide_photos_boxed", "guide_photos"):
                p = os.path.join(self.dir, sub_, name)
                if os.path.exists(p):
                    d = os.path.join(self.dir, "guide_photos_뺀것", sub_)
                    os.makedirs(d, exist_ok=True)
                    safe_replace(p, os.path.join(d, name))
                    n += sub_ == "guide_photos_boxed"
        return n

    def guide_photo_img(self, name, width) -> str:
        name = os.path.basename(str(name))
        img = _read_img(os.path.join(self.dir, "guide_photos_boxed", name))
        return _jpg(img, width, 82) if img is not None else ""

    def _guide_photo(self, f, m, st=None):
        """재기·JOB 보정 때 찍은 사진: 원본(guide_photos) + 부품·홈 박스와 잰 값을 그린 사본(guide_photos_boxed)"""
        try:
            st = st or (_stamp() + ("" if m.get("ok") else "_못찾음"))
            d0, d1 = os.path.join(self.dir, "guide_photos"), os.path.join(self.dir, "guide_photos_boxed")
            os.makedirs(d0, exist_ok=True)
            os.makedirs(d1, exist_ok=True)
            _write_img(os.path.join(d0, st + ".jpg"), f)
            b = f.copy()
            for k, col in (("hole", (0, 210, 255)), ("part", (255, 220, 40))):
                p = m.get(k)
                if p:
                    box = cv2.boxPoints(((p["cx"], p["cy"]), (p["w"], p["h"]), -p.get("ang", 0.0)))
                    cv2.polylines(b, [np.int32(np.round(box))], True, col, 2, cv2.LINE_AA)
                    cv2.drawMarker(b, (int(p["cx"]), int(p["cy"])), col, cv2.MARKER_CROSS, 14, 2)
            for k, col in (("hole", (0, 140, 255)), ("pack", (255, 255, 0))):          # YOLO-seg 가 찾은 아래 변
                cr = ((m.get("seg_draw") or {}).get(k) or {}).get("corners")
                if cr:
                    cv2.line(b, tuple(int(round(v)) for v in cr[0]), tuple(int(round(v)) for v in cr[1]), col, 2, cv2.LINE_AA)
                    for q in cr:
                        cv2.circle(b, tuple(int(round(v)) for v in q), 4, col, -1, cv2.LINE_AA)
            lines = guide_lines(m)
            for i, t in enumerate(lines):
                y = 28 + i * 30
                (tw, th), _ = cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, 0.75, 2)
                cv2.rectangle(b, (6, y - th - 6), (12 + tw, y + 6), (0, 0, 0), -1)
                cv2.putText(b, t, (9, y), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255) if m.get("ok") else (80, 80, 255), 2, cv2.LINE_AA)
            _write_img(os.path.join(d1, st + ".jpg"), b)
            for d in (d0, d1):                           # 오래된 것부터 정리
                names = sorted(os.listdir(d))
                for n in names[:max(0, len(names) - self.GUIDE_KEEP)]:
                    os.remove(os.path.join(d, n))
            return st
        except Exception as e:
            LOG.warn("VISION", f"보정 사진 저장 실패: {e}")
            return ""

    def guide_run(self, robot, abort=None, start=None, steps=None) -> dict:
        r = vision_guide.run(self, robot, abort, log=lambda s: LOG.info(robot.rid, s), start=start, steps=steps)
        LOG.info(robot.rid, f"놓는 위치 보정 끝: X {r['dx']:+.2f} Y {r['dy']:+.2f} mm, {r['dth']:+.2f}° ({r['tries']}번 옮김)")
        try:                                           # 높이마다 마지막에 잰 값 + 그 뒤 더 옮긴 양 → [잘 들어감] 이면 '맞았을 때 값'
            last = {}
            for x in getattr(self, "_seg_run", None) or []:
                last[int(round(x["h"]))] = x
            # 12/21 Dan: 색이 섞인 팩은 모양이 정상 팩과 달라 [잘 들어감]을 눌러도 기준값·학습에 안 씀
            mixed = vision_seg.mixed_text(self.pack_layers(getattr(self, "_run_t0", 0.0)))
            if mixed:
                LOG.info(robot.rid, f"색 섞인 팩({mixed}) → 넣기 결과를 눌러도 YOLO 학습에서 뺌")
            learn = not r.get("gave_up") and not mixed         # 12/21: 못 맞춘 채 넣은 것까지 배워 검정 팩/흰 탱크 기준값이 3 mm 틀어졌음
            self.insert_pending = {"samples": [dict(x, after=[round(r["dx"] - x["tot"][0], 3), round(r["dy"] - x["tot"][1], 3)]) for x in last.values()] if learn else [],
                                   "combo": next((f"{x['pack']}/{x['tank']}" for x in last.values()), ""), "rid": robot.rid,
                                   "final": [r["dx"], r["dy"], r["dth"]]} if last else {"samples": [], "combo": "", "rid": robot.rid}
            self.insert_pending["mixed"] = mixed
        except Exception as e:
            self.insert_pending = None
            LOG.warn("VISION", f"넣기 기록 실패: {e}")
        return self._insert_bias(robot, r, abort)

    def _insert_bias(self, robot, r, abort=None) -> dict:
        """색 조합별로 마지막에 조금 더 옮김 (vision_work/insert_bias.json, on=false 면 안 옮김). 비스듬히 내려가지 않게 지금 높이에서 먼저 옆으로 옮긴 뒤 넣음.
        기준값 기록(insert_pending samples)은 옮기기 전 값 그대로"""
        combo = (getattr(self, "insert_pending", None) or {}).get("combo", "")
        bx = by = 0.0
        try:
            with open(os.path.join(self.dir, "insert_bias.json"), encoding="utf-8") as fp:
                b = json.load(fp)
            if b.get("on") is True and combo in b.get("mm", {}):
                lim = vision_guide.INSERT_BIAS_MAX
                bx, by = (max(-lim, min(lim, float(x))) for x in b["mm"][combo])
        except FileNotFoundError:
            pass
        except Exception as e:
            bx = by = 0.0
            LOG.warn("VISION", f"insert_bias.json 을 못 읽어 더 옮기지 않음: {e}")
        if not bx and not by:
            return r
        p = robot.current_p()
        if not p:
            raise vision_guide.GuideError("놓는 위치 보정: 로봇 현재 위치를 못 읽음")
        ok, msg = robot.movel(vision_guide.shifted(list(p), bx, by, 0.0), vel=vision_guide.STEP_VEL, acc=vision_guide.STEP_VEL, abort=abort)
        if not ok:
            raise vision_guide.GuideError(f"놓는 위치 보정: 마지막 옮김 실패: {msg}")
        r = dict(r, dx=round(r["dx"] + bx, 2), dy=round(r["dy"] + by, 2))
        self.insert_pending = dict(self.insert_pending, bias=[bx, by], final=[r["dx"], r["dy"], r["dth"]])
        LOG.info(robot.rid, f"놓는 위치 보정: {combo} 는 X {bx:+.1f} Y {by:+.1f} mm 더 옮겨 넣음 → 최종 X {r['dx']:+.2f} Y {r['dy']:+.2f} mm")
        return r

    def seg_run_start(self):
        self._seg_run = []
        self._run_t0 = time.time()
        self.insert_pending = None

    def guide_calibrate(self, robot, abort=None) -> dict:
        cal = vision_guide.calibrate(self, robot, abort, log=lambda s: LOG.info(robot.rid, s))
        self.save({"guide_cal": cal}, restart=False)
        LOG.info(robot.rid, f"놓는 위치 보정 캘리브레이션 저장: {cal['px_per_mm']} 픽셀/mm, 회전 비 {cal['kth']}")
        return cal

    def stop(self):
        self.cam.stop()

    def state(self) -> dict:
        return {"have_cv": HAVE_CV, "running": self.cam.running, "error": self.cam.error, "cfg": self.cfg,
                "resolutions": RESOLUTIONS, "has_ref": self.ref is not None, "alt_refs": len(self.alts), "last": self.last,
                "guide_last": self.guide_last, "insert_last": getattr(self, "insert_last", None),
                "counts": self.counts()}

    def counts(self):
        out = {}
        for k in LABELS:
            try:
                out[k] = sum(n.endswith(".png") for n in os.listdir(os.path.join(self.dir, "samples", k)))
            except OSError:
                out[k] = 0
        return out

    def frame_jpg(self):
        f, n = self.cam.frame() if HAVE_CV else (None, 0)
        if f is None:
            return {"ok": True, "img": "", "error": self.cam.error}
        f = crop(f, self.cfg)
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
        s = cv2.resize(g, (640, int(640 * g.shape[0] / g.shape[1])), interpolation=cv2.INTER_AREA)
        return {"ok": True, "img": _jpg(correct(f, self.cfg), 1280), "n": n, "error": "", "fps": round(self.cam.fps, 1),
                "size": self.cam.size, "view": [f.shape[1], f.shape[0]], "bright": round(float(g.mean())),
                "sat_pct": round(100.0 * float((g >= 250).mean()), 1),
                "focus": round(float(cv2.Laplacian(s, cv2.CV_64F).var()))}

    def ref_jpg(self):
        return _jpg(correct(crop(self.ref, self.cfg), self.cfg), 1280, 88) if self.ref is not None else ""

    def props(self) -> dict:
        if not HAVE_CV:
            return {}
        ids = {k: getattr(cv2, v) for k, v in PROPS.items()}

        def probe(cap):      # 지금 값을 그대로 다시 써 봐서 받아 주는지만 확인
            out = {}
            for k, p in ids.items():
                v = cap.get(p)
                out[k] = {"value": v, "ok": bool(v != -1 and cap.set(p, v))}
            return out
        return self.cam.do(probe) or {}

    def set_prop(self, name, value):
        self._need_cv()
        if name not in PROPS:
            raise ValueError(f"모르는 항목: {name}")
        p = getattr(cv2, PROPS[name])
        r = self.cam.do(lambda cap: (bool(cap.set(p, float(value))), cap.get(p)))
        if r is None:
            raise ValueError("카메라가 꺼져 있습니다")
        return r

    def _grab(self, count):
        self._need_cv()
        f = self.cam.fresh(count)
        if f is None:
            raise ValueError("카메라 화면이 없습니다 - [카메라 켜기]를 누르세요")
        return f

    def capture(self, label) -> str:
        """[사진 저장] 정상/NG/판정불가: samples 에 원본 + 학습 사진(dataset)에도 같이.
        정상 → 부품 모두 '정상' 라벨(확인함). NG/판정불가 → 판정해서 부품마다 미리 채운 라벨(나중에 고치기)"""
        if label not in LABELS:
            raise ValueError("사진 종류는 정상 / NG / 조립불량NG / 판정불가 중 하나")
        f = self._grab(1)
        d = os.path.join(self.dir, "samples", label)
        os.makedirs(d, exist_ok=True)
        stamp = _stamp()
        path = os.path.join(d, f"{LABELS[label]}_{stamp}.png")
        _write_img(path, f)
        self.last_capture_ds = None
        try:
            cfg, ref, alts = self.icfg, self.ref, list(self.alts)
            r = judge_multi(ref, alts, f, cfg) if ref is not None and cfg["rois"] else {"result": UNDECIDED, "parts": [], "msg": "기준 사진·네모 없음"}
            fa = apply_align(f, r.get("align"))
            if label == "normal" and cfg["rois"]:
                r = {**r, "result": PASS, "parts": [{"name": x["name"], "ok": True} for x in cfg["rois"]]}
            r["source"] = f"사진 저장({LABELS[label]})"
            self.data.add(stamp, crop(fa, cfg), cfg, r, _write_img)
            if label == "normal" and cfg["rois"]:
                self.data.confirm(stamp)
            self.last_capture_ds = stamp
        except Exception as e:
            LOG.warn("VISION", f"학습 사진 저장 실패: {e}")
        return path

    def sample_list(self) -> list:
        out = []
        for k, t in LABELS.items():
            d = os.path.join(self.dir, "samples", k)
            for n in (os.listdir(d) if os.path.isdir(d) else []):
                if n.endswith(".png"):
                    out.append({"id": f"{k}/{n}", "label": t, "stamp": n[len(t) + 1:-4]})
        return sorted(out, key=lambda x: x["stamp"], reverse=True)

    def _sample_path(self, sid):
        k, _, n = str(sid).partition("/")
        if k not in LABELS or not n or os.path.basename(n) != n or not n.endswith(".png"):
            raise ValueError("사진 이름이 이상합니다")
        return os.path.join(self.dir, "samples", k, n)

    def sample_img(self, sid, width) -> str:
        img = _read_img(self._sample_path(sid))
        return _jpg(img, width, 80) if img is not None else ""

    def sample_relabel(self, sid, label) -> str:
        """저장한 사진의 종류 바꾸기 (정상/NG/조립불량NG/판정불가). 파일을 그 종류 폴더로 옮기고 이름 앞부분만 바꿈.
        같이 들어간 학습 사진(dataset)은 이름(시각)이 같아 그대로 이어짐"""
        if label not in LABELS:
            raise ValueError("사진 종류는 정상 / NG / 조립불량NG / 판정불가 중 하나")
        p = self._sample_path(sid)
        if not os.path.exists(p):
            raise ValueError("사진이 없습니다")
        k = os.path.basename(os.path.dirname(p))
        if k == label:
            return str(sid)
        n = f"{LABELS[label]}_{os.path.basename(p)[len(LABELS[k]) + 1:]}"
        d = os.path.join(self.dir, "samples", label)
        os.makedirs(d, exist_ok=True)
        os.replace(p, os.path.join(d, n))
        LOG.info("VISION", f"저장한 사진 종류 바꿈 {LABELS[k]} → {LABELS[label]}: {n}")
        return f"{label}/{n}"

    def sample_remove(self, ids) -> int:
        """저장한 사진 빼기: 지우지 않고 samples_예전 으로. 같이 들어간 학습 사진도 dataset_예전 으로"""
        n = 0
        for sid in ids:
            p = self._sample_path(sid)
            if not os.path.exists(p):
                continue
            k = os.path.basename(os.path.dirname(p))
            dst = os.path.join(self.dir, "samples_예전", k)
            os.makedirs(dst, exist_ok=True)
            os.replace(p, os.path.join(dst, os.path.basename(p)))
            self.data.remove([os.path.basename(p)[len(LABELS[k]) + 1:-4]])
            n += 1
        LOG.info("VISION", f"저장한 사진 {n}장 samples_예전 으로 옮김")
        return n

    def set_reference(self):
        self._put_reference(self._grab(5))

    def reference_from_file(self, path):
        """저장해 둔 사진을 기준 사진으로. 네모는 그대로 둔다"""
        self._need_cv()
        path = os.path.abspath(path)
        if os.path.normcase(os.path.dirname(path)) == os.path.normcase(os.path.abspath(os.path.join(self.dir, "results"))):
            raise ValueError("results 폴더의 판정 사진은 네모가 그려져 있어 기준으로 쓸 수 없습니다 - samples 폴더의 사진을 고르세요")
        f = _read_img(path)
        if f is None:
            raise ValueError("사진 파일을 읽을 수 없습니다")
        want = self.cam.size or [self.cfg["width"], self.cfg["height"]]
        if [f.shape[1], f.shape[0]] != want:
            raise ValueError(f"사진 크기 {f.shape[1]}x{f.shape[0]} 가 지금 해상도 {want[0]}x{want[1]} 와 다릅니다")
        self._put_reference(f)

    def clear_photos(self, kind) -> int:
        """ref: 기준 사진 전부(지금 것 + 이전 것), samples: 저장한 정상/NG/판정불가 사진 전부. 휴지통으로. 부품 네모는 그대로"""
        if kind == "ref":
            paths = [os.path.join(self.dir, n) for n in (os.listdir(self.dir) if os.path.isdir(self.dir) else [])
                     if n == "reference.png" or n.startswith("reference_이전_") and n.endswith(".png")] + self._alt_paths()
        elif kind == "samples":
            dirs = [os.path.join(self.dir, "samples", k) for k in LABELS]
            paths = [os.path.join(d, n) for d in dirs if os.path.isdir(d) for n in os.listdir(d) if n.endswith(".png")]
        else:
            raise ValueError(f"모르는 종류: {kind}")
        if paths:
            try:
                _recycle(paths)
                end = time.time() + 2.0            # 파일이 늦게 없어지는 경우가 있음
                while any(os.path.exists(x) for x in paths) and time.time() < end:
                    time.sleep(0.05)
            finally:
                if not os.path.exists(self.ref_path):
                    self.ref = None
                self._load_alts()
            LOG.info("VISION", f"사진 {len(paths)}장 휴지통으로 ({kind})")
        return len(paths)

    def _put_reference(self, f):
        os.makedirs(self.dir, exist_ok=True)
        if os.path.exists(self.ref_path):      # 이전 기준 사진은 남겨 둠
            safe_replace(self.ref_path, os.path.join(self.dir, f"reference_이전_{_stamp()}.png"))
        _write_img(self.ref_path, f)
        self.ref = f

    def _top_colors(self, f, res=None) -> dict:
        """조립 후 검사 사진(맞춘 뒤)에서 {"cool": 맨 위 냉각팩 색, "tank": 탱크 색}. 못 보면 ?
        12/22: 탱크가 정답 사진보다 아래(약 56 px)에 멈춰 냉각팩 자리에 탱크가 들어와 색을 잘못 읽음 →
        판정에서 찾은 자리(res 의 부품별 ox+dx, oy+dy, 판정 사진 네모와 같음)로 옮겨서 읽음"""
        try:
            cfg = self.icfg
            g = crop(f, cfg)
            h, w = g.shape[:2]
            mv = {p["name"]: (p.get("ox", 0) + p.get("dx", 0), p.get("oy", 0) + p.get("dy", 0))
                  for p in (res or {}).get("parts", []) if p}
            boxes = {}
            for r in cfg["rois"]:
                x0, y0, x1, y1 = _px(r["rect"], w, h)
                mx, my = mv.get(r["name"], (0, 0))
                boxes[r["name"]] = (max(0, x0 + mx), max(0, y0 + my), min(w, x1 + mx), min(h, y1 + my))
            anchor = cfg.get("anchor") or next(iter(boxes), "")
            pack = next((box for name, box in boxes.items() if name != anchor), None)
            if not pack or anchor not in boxes:
                return {}
            x0, y0, x1, y1 = [int(v) for v in pack]
            c = g[(3 * y0 + y1) // 4:(y0 + 3 * y1) // 4, (3 * x0 + x1) // 4:(x0 + 3 * x1) // 4].reshape(-1, 3).mean(0)
            return {"cool": vision_seg.paint(c, 55, 80), "tank": ref_colors(g, pack, boxes[anchor])[1]}
        except Exception as e:
            LOG.warn("VISION", f"팩·탱크 색 못 봄: {e}")
            return {}

    def pack_layers(self, since=0.0) -> dict:
        """작업 카메라: since 뒤 넣기 직전에 본 파워팩 3단 색 {"engine","trans","cool"}. 못 봤으면 {}"""
        rows = [r for t, r in list(getattr(self, "_layer_rows", None) or []) if t >= since and r]
        return vision_seg.vote_layers(rows) if rows else {}

    def _arrival_color(self):
        """선검사 직후 한 장으로 실측. MAIN 기록과 K2 지그 선택에 같은 색을 사용한다."""
        try:
            f = self.cam.fresh(1, 2.0)
            if f is None:
                return None
            cfg = self.icfg
            h, w = f.shape[:2]
            boxes = {r["name"]: _px(_roi_full(r["rect"], cfg), w, h) for r in cfg["rois"]}
            anchor = cfg.get("anchor") or next(iter(boxes), "")
            pack = next((box for name, box in boxes.items() if name != anchor), None)
            tank = ref_colors(f, pack, boxes.get(anchor))[1]
            return tank if tank in COMBO_COLORS else None
        except Exception as e:
            LOG.warn("VISION", f"탱크 색 못 봄: {e}")
            return None

    def _judge_arrival(self, ref, f, cfg):
        """도착 검사 전용 기준(ref_arrival)으로 판정. 기준이 없거나 못 쓰면 None → 예전 방식"""
        if not self.arrival.ok or f is None:
            return None
        from . import vision_arrival
        try:
            return vision_arrival.judge(sys.modules[__name__], self.arrival, ref, self._asm_negs(), f, cfg)
        except Exception as e:
            LOG.warn("VISION", f"도착 전용 판정 오류 → 예전 방식으로 판정: {e}")
            return None

    def judge(self, source="화면", asm_only=False, record=None, verdict=None) -> dict:
        """사진을 새로 찍어 판정하고 사진을 남김. 오류가 나도 예외 대신 '판정 불가'.
        asm_only: 도착 검사 - ST1 조립 네모만 보고 PASS / 조립불량 NG"""
        with self._jlock:
            f = None
            try:
                self._need_cv()
                cfg, ref, alts = self.icfg, self.ref, list(self.alts)
                if not self.cam.running:
                    self.cam.start(cfg)
                    time.sleep(1.5)            # 켠 직후 자동 노출이 맞을 때까지
                time.sleep(cfg["settle_s"])
                still, sec, pct = (True, 0.0, 0.0)
                if cfg["still_timeout_s"] > 0 and ref is not None and cfg["rois"]:
                    still, sec, pct = self.cam.wait_still(cfg)
                f = self.cam.fresh(3, 6.0)
                f_raw = f
                if still is False and f is not None:
                    r = {"result": UNDECIDED, "parts": [], "moving": True,
                         "msg": f"제품이 {cfg['still_timeout_s']:g}초 안에 멈추지 않았습니다 (마지막 변화 {pct:.1f}%)"}
                elif asm_only and (ra := self._judge_arrival(ref, f, cfg)) is not None:
                    r = ra
                    f = apply_align(f, r.get("align"))
                else:
                    r = judge_multi(ref, alts, f, cfg)
                    if any(x.get("asm") for x in cfg["rois"]):
                        r = check_asm_negatives(r, [ref] + alts, self._asm_negs(), f, cfg)
                    f = apply_align(f, r.get("align"))      # 저장·YOLO 도 흔들림 맞춘 사진으로
                    if cfg["method"] == "yolo" and f is not None:
                        r = self._judge_yolo(f, cfg, r)
                    if asm_only:
                        r = only_asm(r, cfg)
                r["still_s"] = round(sec, 1)
                if f is None and self.cam.error:
                    r["msg"] = self.cam.error
            except Exception as e:
                r = {"result": UNDECIDED, "msg": f"판정 오류: {e}", "parts": []}
            if f is not None and not asm_only:
                r["colors"] = self._top_colors(f, r)    # K2 색 조합 검사용 (맨 위 냉각팩, 탱크) - 판정에서 찾은 자리로
            if verdict is not None:                     # K2: 색 조합 다름·투입 안 함 → 화면·사진·기록도 NG 로 (12/21 Dan: PLC 에는 NG 가 갔는데 화면은 PASS)
                try:
                    why = verdict(r)
                except Exception as e:
                    why = ""
                    LOG.warn("VISION", f"색 조합 확인 오류: {e}")
                r["checked"] = True
                if why:
                    r.update(result=NG, forced=True, msg=why + (f" · {r['msg']}" if r["result"] == NG else ""))
            r.update(text=RESULT_TEXT[r["result"]], time=datetime.now().strftime("%H:%M:%S"), source=source)
            if f is not None:
                try:
                    self._save_result(f, r)
                except Exception as e:
                    LOG.warn("VISION", f"판정 사진 저장 실패: {e}")
            # 기존 도착 검사 직후의 색 촬영을 기록 저장 앞으로 옮김. 추가 촬영 대기로 판정 시각을 미루지 않는다.
            judged_ts = None
            if asm_only:
                judged_ts = _now_ms()
                r["color_code"] = self._arrival_color()
            if record is not None:                  # PLC CHECK 기록: 원본·표시본·시각 (사진이 없어도 판정 시각·결과는 남김)
                try:
                    raw = locals().get("f_raw")
                    ann = annotate(correct(crop(f, self.cfg), self.cfg), self.icfg, r) if f is not None else None
                    self.checks.add_shot(record, raw, ann, r, judged_ts=judged_ts)
                    r["check_record"] = record["id"]
                except Exception as e:
                    LOG.warn("VISION", f"검사 기록 사진 저장 실패: {e}")
            self.last = r
            LOG.info("VISION", f"판정({source}) {r['text']}: {r['msg']}")
            return r

    def _judge_yolo(self, f, cfg, r_cv):
        """YOLO 판정. 모델이 없거나 못 쓰면 OpenCV 결과를 그대로 쓰고 이유를 붙임"""
        if not self.model.load():
            r_cv["msg"] += f" · {self.model.error} → OpenCV 판정"
            return r_cv
        try:
            r = self.yolo.judge_yolo(self.model, crop(f, cfg), cfg)
        except Exception as e:
            r_cv["msg"] += f" · YOLO 오류({e}) → OpenCV 판정"
            return r_cv
        r["opencv"] = RESULT_TEXT[r_cv["result"]]       # 비교용
        return r

    def drift(self) -> dict:
        """지금 화면이 기준 사진 때보다 얼마나 움직였나 (판정 안 함)"""
        self._need_cv()
        if self.ref is None:
            raise ValueError("기준 사진이 없습니다")
        f = self._grab(1)
        if f.shape != self.ref.shape:
            raise ValueError("해상도가 기준 사진과 다릅니다")
        _, al = align_images(self.ref, f, self.cfg)
        al.pop("M", None)
        al.pop("H", None)
        al["limit"] = self.cfg["align_max_px"]
        return al

    def label(self, stamp, index, state):
        m = self.data.set_label(stamp, index, state)
        if self.last and self.last.get("sample") == stamp:
            self.last["labels"] = [p["state"] for p in m["parts"]]
            self.last["reviewed"] = True
        return m

    def label_ok(self, stamp):
        m = self.data.confirm(stamp)
        if self.last and self.last.get("sample") == stamp:
            self.last["reviewed"] = True
        return m

    def dataset_list(self):
        return self.data.items(self.icfg["rois"])

    def dataset_view(self, stamp) -> dict:
        """학습 사진 크게 (지금 네모를 그려서)"""
        if not stamp or os.path.basename(stamp) != stamp:
            raise ValueError("사진 이름이 이상합니다")
        img = _read_img(os.path.join(self.data.img_dir, stamp + ".jpg"))
        if img is None:
            raise ValueError("사진이 없습니다")
        m = self.data.meta(stamp)
        res = {"parts": [{"name": p["name"], "ok": p["state"] == "ok"} for p in m.get("parts", [])]}
        cfg = {**self.cfg, "rois": m.get("rois") or [], "zoom": [0.0, 0.0, 1.0, 1.0]}
        return {"img": _jpg(annotate(img, cfg, res), 1280, 85), "meta": m}

    def dataset_thumb(self, stamp) -> str:
        if not stamp or os.path.basename(stamp) != stamp:
            raise ValueError("사진 이름이 이상합니다")
        img = _read_img(os.path.join(self.data.img_dir, stamp + ".jpg"))
        return _jpg(img, 200, 70) if img is not None else ""

    def dataset_remove(self, stamps) -> int:
        n = self.data.remove(list(stamps))
        LOG.info("VISION", f"학습 사진 {n}장 dataset_예전 으로 옮김")
        return n

    def yolo_state(self) -> dict:
        self.model.load()
        return {"stats": self.data.stats(self.icfg["rois"]), "classes": self.yolo.class_names(self.icfg["rois"]),
                "model": self.model.info if self.model.net is not None else None, "model_error": self.model.error,
                "env_ok": self.trainer.env_ok(), "env": self.yolo.VENV_PY, "training": self.trainer.running(),
                "log": self.trainer.tail(), "bases": YOLO_BASES}

    def train(self, epochs=60, only_reviewed=False):
        if not self.icfg["rois"]:
            raise ValueError("부품 네모가 없습니다")
        self.trainer.start(self.data.root, self.icfg["rois"], epochs, only_reviewed, self.cfg["yolo_base"])

    def _save_result(self, f, r):
        d = os.path.join(self.dir, "results")
        os.makedirs(d, exist_ok=True)
        tag = RESULT_TAG.get(r["result"], str(r["result"]))
        stamp = _stamp()
        try:                                     # 학습용: 확대한 곳 원본 + 미리 채운 라벨
            self.data.add(stamp, crop(f, self.cfg), self.icfg, r, _write_img)
            r["sample"] = stamp
            r["labels"] = [self.yolo.auto_state(p) for p in r.get("parts", [])]
            r["reviewed"] = False
        except Exception as e:
            LOG.warn("VISION", f"학습 사진 저장 실패: {e}")
        _write_img(os.path.join(d, f"{stamp}_{tag}.jpg"), annotate(correct(crop(f, self.cfg), self.cfg), self.icfg, r))
        for old in sorted(n for n in os.listdir(d) if n.endswith(".jpg"))[:-KEEP_RESULTS]:
            os.remove(os.path.join(d, old))
