"""
작업 자리 카메라가 정답 사진 때보다 많이 움직였는지 지켜봄 (2026-12-21 Dan 요청) - 알려 주기만 하고 로봇·PLC·라인은 안 건드림
----------------------------------------------------------------------
- 30초마다 지금 화면 한 장을 정답 사진과 비교. 홈·부품 둘레는 빼고 고정된 배경(바닥·프레임)의 특징점만 씀
- 3번 이어서 넘으면 알림, 3번 이어서 기준의 80 % 안이면 풀림 (사람·로봇이 잠깐 가린 것으로 안 울리게)
- 기준값: vision_work/cam_watch.json {"on", "warn_mm", "warn_deg"} (잴 때마다 읽음, 다시 켤 필요 없음)
"""
from __future__ import annotations

import json
import os
import threading
import time

try:
    import cv2
    import numpy as np
except Exception:                 # pragma: no cover
    cv2 = np = None

from .log import LOG

EVERY_S = 30.0
NEED = 3                   # 이만큼 이어서 같아야 바꿈
NEED_LOST = 10             # 정답 사진과 같은 곳을 이만큼(약 5분) 이어서 못 찾으면 알림
DEFAULTS = {"on": True, "warn_mm": 3.0, "warn_deg": 1.0}
MIN_POINTS = 25


# 배경 무늬(대부분 왼쪽 바닥)로 못 찾을 때 대신 보는 고정된 표식 (1280x720 기준 x, y, w, h): 프레임 검은 테이프·브래킷, 노란 화살표
MARKS = [(1055, 170, 75, 75), (1110, 650, 85, 68), (300, 365, 160, 95), (345, 40, 75, 90), (965, 95, 70, 80)]
MARK_SCORE, MARK_NEED, MARK_REACH = 0.7, 4, 60


def shift(ref, cur, rois, px_per_mm=4.87):
    """배경 특징점으로 재고, 바닥이 가려져(사람·물건) 못 찾으면 고정된 표식으로 다시 잼 (2026-12-21)"""
    m = _shift_orb(ref, cur, rois, px_per_mm)
    if m["ok"] or m.get("dark") or ref is None or cur is None or ref.shape != cur.shape:
        return m
    return _shift_marks(ref, cur, rois, px_per_mm) or m


def _shift_marks(ref, cur, rois, px_per_mm):
    """표식 4개 이상이 서로 맞게 움직였을 때만 값을 냄. 아니면 None"""
    h, w = ref.shape[:2]
    sx, sy = w / 1280.0, h / 720.0
    g1, g2 = (cv2.cvtColor(i, cv2.COLOR_BGR2GRAY) for i in (ref, cur))
    rx, ry = int(MARK_REACH * sx), int(MARK_REACH * sy)
    a, b = [], []
    for x, y, mw, mh in MARKS:
        x, y, mw, mh = int(x * sx), int(y * sy), int(mw * sx), int(mh * sy)
        t = g1[y:y + mh, x:x + mw]
        if t.size == 0 or float(t.std()) < 10:
            continue
        x0, y0 = max(0, x - rx), max(0, y - ry)
        r = cv2.matchTemplate(g2[y0:y + mh + ry, x0:x + mw + rx], t, cv2.TM_CCOEFF_NORMED)
        _, score, _, q = cv2.minMaxLoc(r)
        if score >= MARK_SCORE:
            a.append((x + mw / 2.0, y + mh / 2.0))
            b.append((x0 + q[0] + mw / 2.0, y0 + q[1] + mh / 2.0))
    if len(a) < MARK_NEED:
        return None
    M, inl = cv2.estimateAffinePartial2D(np.float32(a), np.float32(b), method=cv2.RANSAC, ransacReprojThreshold=3.0, maxIters=2000, confidence=0.995)
    n = int(inl.sum()) if inl is not None else 0
    if M is None or n < MARK_NEED or not 0.95 < float(np.hypot(M[0, 0], M[1, 0])) < 1.05:
        return None
    return dict(_result(M, rois, w, h, px_per_mm, n), marks=True)


def _shift_orb(ref, cur, rois, px_per_mm=4.87):
    """정답 사진 → 지금 화면이 움직인 양. rois = 움직이는 것(홈·부품) 네모 [(x, y, w, h) 0~1].
    반환 {"ok", "mm", "px", "dx", "dy", "deg", "points"} (mm·px 는 화면 가운데와 홈 자리 중 더 많이 움직인 쪽)"""
    if ref is None or cur is None or ref.shape != cur.shape:
        return {"ok": False, "why": "정답 사진이 없거나 해상도가 다름"}
    h, w = ref.shape[:2]
    if float(cur.mean()) < 15:
        return {"ok": False, "dark": True, "why": "화면이 어두움"}
    mask = np.full((h, w), 255, np.uint8)
    cl = cv2.createCLAHE(3.0, (8, 8))
    for x, y, rw, rh in rois:
        mask[max(0, int(y * h) - 20):int((y + rh) * h) + 20, max(0, int(x * w) - 20):int((x + rw) * w) + 20] = 0
    orb = cv2.ORB_create(3000, fastThreshold=8)
    (k1, d1), (k2, d2) = (orb.detectAndCompute(cl.apply(cv2.cvtColor(i, cv2.COLOR_BGR2GRAY)), m)
                          for i, m in ((ref, mask), (cur, None)))
    if d1 is None or d2 is None or len(k1) < MIN_POINTS or len(k2) < MIN_POINTS:
        return {"ok": False, "why": "배경 무늬가 부족함"}
    good = [a for a, *n in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d1, d2, k=2) if n and a.distance < 0.8 * n[0].distance]
    if len(good) < MIN_POINTS:
        return {"ok": False, "why": "정답 사진과 같은 곳을 못 찾음"}
    a = np.float32([k1[m.queryIdx].pt for m in good])
    b = np.float32([k2[m.trainIdx].pt for m in good])
    M, inl = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=3.0, maxIters=3000, confidence=0.995)
    n = int(inl.sum()) if inl is not None else 0
    if M is None or n < MIN_POINTS or not 0.9 < float(np.hypot(M[0, 0], M[1, 0])) < 1.1:
        return {"ok": False, "why": "정답 사진과 같은 곳을 못 찾음"}
    return _result(M, rois, w, h, px_per_mm, n)


def _result(M, rois, w, h, px_per_mm, n):
    pts = [(w / 2.0, h / 2.0)] + [((x + rw / 2) * w, (y + rh / 2) * h) for x, y, rw, rh in rois]
    mv = [M[:, :2] @ np.array(p) + M[:, 2] - np.array(p) for p in pts]
    v = max(mv, key=lambda q: float(np.hypot(*q)))
    px = float(np.hypot(*v))
    return {"ok": True, "dx": round(float(v[0]), 1), "dy": round(float(v[1]), 1), "px": round(px, 1), "mm": round(px / max(px_per_mm, 0.1), 1),
            "deg": round(abs(float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))), 2), "points": n,
            "rot": round(float(np.degrees(np.arctan2(M[1, 0], M[0, 0]))), 2),              # + = 화면이 시계 방향으로 돌아감
            "scale": round(float(np.hypot(M[0, 0], M[1, 0])), 4)}


class CamWatch:
    def __init__(self, vision, every=EVERY_S):
        self.v = vision
        self.every = every
        self.warn, self.text, self.last, self.since = False, "", None, ""
        self._over = self._under = self._lost = 0
        self._ref = None
        self._stop = threading.Event()
        self._th = None

    def cfg(self) -> dict:
        c = dict(DEFAULTS)
        try:
            with open(os.path.join(self.v.dir, "cam_watch.json"), encoding="utf-8") as f:
                d = json.load(f)
            c["on"] = d.get("on", True) is True
            for k, lo, hi in (("warn_mm", 0.5, 50.0), ("warn_deg", 0.2, 20.0)):
                c[k] = min(max(float(d.get(k, c[k])), lo), hi)
        except FileNotFoundError:
            pass
        except Exception:
            c = dict(DEFAULTS)
        return c

    def start(self):
        if self._th is None:
            self._th = threading.Thread(target=self._loop, daemon=True, name="cam_watch")
            self._th.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(self.every):
            try:
                self.check()
            except Exception as e:  # noqa: BLE001
                LOG.warn("VISION", f"작업 카메라 움직임 확인 실패: {e}")
                self._stop.wait(300)

    def _set(self, warn, text):
        if warn and not self.warn:
            self.since = time.strftime("%H:%M:%S")
            LOG.warn("VISION", text)
        elif self.warn and not warn:
            LOG.info("VISION", "작업 카메라 움직임 알림 풀림 (정답 사진 자리로 돌아왔거나 정답 사진을 새로 잡음)")
            self.since = ""
        self.warn, self.text = warn, text if warn else ""

    def check(self, frame=None):
        c, v = self.cfg(), self.v
        if not c["on"]:
            self._over = self._under = self._lost = 0
            self.last = None
            return self._set(False, "")
        f = frame if frame is not None else v.cam.frame()[0]
        if f is None or v.ref is None:             # 카메라 꺼짐·정답 사진 없음 = 모름 → 그대로 둠
            return None
        if v.ref is not self._ref:                 # 정답 사진을 새로 잡음 → 처음부터 셈
            self._ref, self._over, self._under, self._lost = v.ref, 0, 0, 0
        rois = [r["rect"] for r in v.cfg.get("rois") or []]
        m = shift(v.ref, f, rois, float((v.cfg.get("guide_cal") or {}).get("px_per_mm") or 4.87))
        self.last = dict(m, time=time.strftime("%H:%M:%S"))
        if not m["ok"]:
            self._over = self._under = 0
            self._lost = 0 if m.get("dark") else self._lost + 1
            if self._lost >= NEED_LOST:
                self._set(True, "작업 카메라 화면이 정답 사진과 너무 다름 (많이 틀어졌거나 가려짐) → 카메라를 확인하세요")
            return m
        self._lost = 0
        over = m["mm"] >= c["warn_mm"] or m["deg"] >= c["warn_deg"]
        under = m["mm"] < 0.8 * c["warn_mm"] and m["deg"] < 0.8 * c["warn_deg"]
        self._over = self._over + 1 if over else 0
        self._under = self._under + 1 if under else 0
        if self._over >= NEED or (self.warn and over):
            self._set(True, f"작업 카메라가 움직임: 정답 사진보다 약 {m['mm']:.1f} mm, {m['deg']:.1f}° (알림 기준 {c['warn_mm']:g} mm·{c['warn_deg']:g}°) → 카메라 고정을 확인하세요")
        elif self._under >= NEED:
            self._set(False, "")
        return m

    def state(self) -> dict:
        m = self.last or {}
        return {"warn": self.warn, "text": self.text, "since": self.since, "mm": m.get("mm"), "deg": m.get("deg"), "time": m.get("time", ""),
                "ok": bool(m.get("ok"))}
