"""
비전 카메라 (ST2 Camera 1, USB)
================================
- Camera   : 카메라를 여는 스레드. 끊기면 다시 엶. 최신 프레임 1장만 보관
- judge_images() : 규칙 기반 판정 (학습 없음). 정상 기준 사진과 부품별 네모(ROI)를 비교
- Vision   : 설정·기준 사진·사진 저장·판정을 묶은 진입점 (gui/api.py, plc/k2_gateway.py 가 사용)

판정 결과: 1 PASS / 2 NG / 3 판정 불가 (카메라·기준 사진·네모가 없거나 화면이 너무 달라짐)
판정 불가는 PASS 로도 NG 로도 처리하지 않는다 → K2 CHECK 는 사람이 고를 때까지 기다린다.

지금 쓰는 카메라는 노출·초점을 프로그램에서 바꿀 수 없다(자동 노출). 그래서 네모 밖 배경의 밝기 비율로
현재 사진을 기준 사진 밝기에 맞춘 뒤 비교한다.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from datetime import datetime

from . import config as _config
from .config import safe_replace
from .log import LOG

try:
    import cv2
    import numpy as np
    HAVE_CV = True
except Exception:          # opencv 없는 PC 에서도 Studio 는 떠야 함
    cv2 = np = None
    HAVE_CV = False

PASS, NG, UNDECIDED = 1, 2, 3
RESULT_TEXT = {PASS: "PASS", NG: "NG", UNDECIDED: "판정 불가"}
LABELS = {"normal": "정상", "ng": "NG", "undecidable": "판정불가"}
RESOLUTIONS = [[640, 480], [1280, 720], [1920, 1080]]
PROPS = {"exposure": "CAP_PROP_EXPOSURE", "focus": "CAP_PROP_FOCUS", "brightness": "CAP_PROP_BRIGHTNESS",
         "contrast": "CAP_PROP_CONTRAST", "saturation": "CAP_PROP_SATURATION", "gain": "CAP_PROP_GAIN",
         "sharpness": "CAP_PROP_SHARPNESS"}
STALE_S = 2.0
KEEP_RESULTS = 300
YOLO_BASES = ["yolo26n.pt", "yolo11n.pt", "yolov8n.pt"]          # 판정 사진 보관 장수 (오래된 것부터 지움)

DEFAULTS = {"index": 0, "cam_name": "", "width": 1280, "height": 720, "autostart": False, "settle_s": 0.5,
            "still_s": 0.5, "still_timeout_s": 3.0, "still_pct": 1.0,      # 제품이 멈췄는지 확인 (timeout 0 = 끔)
            "pixel_diff": 40, "max_diff_pct": 25.0, "max_shift_px": 15, "search_px": 40, "min_match": 0.7,
            "adj_dark": 1.0, "adj_bright": 0, "adj_contrast": 1.0,        # 화면 보정 (볼 때만. 저장·판정은 원본)
            "method": "opencv", "yolo_base": "yolo26n.pt",     # 판정 방식: opencv 규칙 / yolo (모델 없으면 opencv)
            "zoom": [0.0, 0.0, 1.0, 1.0],    # 확대해서 볼 곳 (전체 화면에 대한 비율). 부품 네모는 이 안에서의 비율
            "rois": []}
_RANGE = {"index": (0, 9), "settle_s": (0, 5), "still_s": (0.2, 5), "still_timeout_s": (0, 30), "still_pct": (0.1, 50),
          "adj_dark": (0.3, 5), "adj_bright": (-100, 100), "adj_contrast": (0.3, 3), "pixel_diff": (5, 200), "max_diff_pct": (1, 100),
          "max_shift_px": (1, 200), "search_px": (0, 200), "min_match": (0.6, 1)}     # 실제 사진: 정상 0.93 이상, 빠짐 0.55 이하 → 0.6 아래로는 못 내림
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
                    "tol": r.get("tol") if r.get("tol") in TOL else "mid"})
    return out


def norm_cfg(d: dict) -> dict:
    c = {**DEFAULTS, **{k: v for k, v in (d or {}).items() if k in DEFAULTS}}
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
    c["zoom"] = norm_zoom(c["zoom"])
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


def judge_images(ref, cur, cfg) -> dict:
    """ref: 정상 기준 사진, cur: 지금 사진 (BGR). 반환 {result, msg, parts:[{name, ok, why, diff_pct, score, dx, dy}]}"""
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
    parts = []
    for r in cfg["rois"]:
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        rw, rh = x1 - x0, y1 - y0
        tpl = bref[y0:y1, x0:x1]
        s = int(cfg["search_px"])
        sx0, sy0, sx1, sy1 = max(0, x0 - s), max(0, y0 - s), min(w, x1 + s), min(h, y1 + s)
        add, kd, ks = TOL[r["tol"]]
        need = max(0.6, min(0.95, cfg["min_match"] + add))
        textured = float(cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY).std()) >= 5
        if not textured and not _stands_out(bref, x0, y0, x1, y1, cfg["pixel_diff"]):
            return no(f"{r['name']}: 기준 사진에서 부품이 바탕과 구분되지 않습니다 - 네모를 부품 테두리가 들어가게 조금 크게 다시 그리세요")
        score, dx, dy = None, 0, 0
        if textured:                               # 무늬가 있으면 주변에서 같은 모양을 찾아 얼마나 밀렸는지 잼
            mt = cv2.matchTemplate(badj[sy0:sy1, sx0:sx1], tpl, cv2.TM_CCOEFF_NORMED)
            mt = np.nan_to_num(mt, nan=-1.0, posinf=-1.0, neginf=-1.0)
            _, score, _, loc = cv2.minMaxLoc(mt)
            if score >= need:
                dx, dy = sx0 + loc[0] - x0, sy0 + loc[1] - y0
        cx, cy = x0 + dx, y0 + dy
        now = badj[cy:cy + rh, cx:cx + rw]
        sat = (ref[y0:y1, x0:x1].min(axis=2) > 245) & (cur[cy:cy + rh, cx:cx + rw].min(axis=2) > 245)
        diff = 100.0 * float(((cv2.absdiff(tpl, now).max(axis=2) > cfg["pixel_diff"]) & ~sat).mean())
        why = ""
        gone = textured and (score < need or now.std(axis=(0, 1)).max() < MIN_CONTRAST * tpl.std(axis=(0, 1)).max())
        if gone or diff > min(60.0, cfg["max_diff_pct"] * kd):
            why = "빠짐 또는 다른 모양"
        elif max(abs(dx), abs(dy)) > cfg["max_shift_px"] * ks:
            why = f"위치 틀어짐 (가로 {dx:+d}, 세로 {dy:+d} 픽셀)"
        parts.append({"name": r["name"], "ok": not why, "why": why, "diff_pct": round(diff, 1),
                      "score": None if score is None else round(float(score), 2), "dx": int(dx), "dy": int(dy)})
    bad = [p for p in parts if not p["ok"]]
    if not bad:
        return {"result": PASS, "msg": f"부품 {len(parts)}개 모두 정상", "parts": parts}
    return {"result": NG, "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad), "parts": parts}


def judge_multi(ref, alts, cur, cfg) -> dict:
    """기준 사진 + 추가 기준 사진(색이 다른 정상 부품 등). 부품마다 어느 한 장과 맞으면 정상"""
    r = judge_images(ref, cur, cfg)
    if r["result"] != NG or not alts:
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
    if not bad:
        used = sorted({p["ref"] for p in parts if "ref" in p})
        return {"result": PASS, "msg": f"부품 {len(parts)}개 모두 정상 (추가 기준 {', '.join(map(str, used))}번과 맞음)", "parts": parts}
    return {"result": NG, "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad), "parts": parts}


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


def annotate(img, cfg, res):
    """판정 사진에 네모 표시 (cv2 는 한글을 못 그려서 번호만)"""
    out = img.copy()
    h, w = out.shape[:2]
    ok = {p["name"]: p["ok"] for p in res.get("parts", [])}
    for i, r in enumerate(cfg["rois"]):
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        col = {True: (80, 200, 60), False: (60, 60, 240)}.get(ok.get(r["name"]), (200, 200, 200))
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

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, cfg):
        with self._ctl:
            if self.running:
                return
            self._stop = threading.Event()
            self.error = ""
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            args=(self._stop, cfg["index"], cfg["width"], cfg["height"], cfg.get("cam_name", "")))
            self._thread.start()

    def stop(self):
        with self._ctl:
            if self.running:
                self._stop.set()
                self._thread.join(timeout=5)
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
        from . import vision_yolo
        self.yolo = vision_yolo
        self.data = vision_yolo.Dataset(os.path.join(self.dir, "dataset"))
        self.model = vision_yolo.Model(self.dir)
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
        if HAVE_CV and self.cfg["autostart"]:
            self.cam.start(self.cfg)

    def _alt_paths(self):
        try:
            return [os.path.join(self.alt_dir, n) for n in sorted(os.listdir(self.alt_dir)) if n.endswith(".png")]
        except OSError:
            return []

    def _load_alts(self):
        pairs = [(os.path.basename(p), _read_img(p)) for p in self._alt_paths()]
        pairs = [(n, x) for n, x in pairs if x is not None]
        self.alt_names = [n for n, _ in pairs]
        self.alts = [x for _, x in pairs]

    def _ref_items(self):
        items = [("main", "기준 사진", self.ref)] if self.ref is not None else []
        return items + [(n, f"다른 색 {i}", x) for i, (n, x) in enumerate(zip(self.alt_names, self.alts), 1)]

    def ref_list(self) -> list:
        """기준 사진 + 다른 색 기준 작은 사진 (확대한 곳만, 보기 보정 적용)"""
        return [{"id": k, "label": t, "img": _jpg(correct(crop(x, self.cfg), self.cfg), 320, 75)} for k, t, x in self._ref_items()]

    def ref_view(self, rid) -> str:
        for k, _, x in self._ref_items():
            if k == rid:
                return _jpg(correct(crop(x, self.cfg), self.cfg), 1600, 88)
        return ""

    def add_alt_reference(self) -> int:
        """지금 화면을 추가 기준 사진으로 (기준 사진과 같이 씀). 기준 사진이 먼저 있어야 함"""
        if self.ref is None:
            raise ValueError("기준 사진을 먼저 저장하세요")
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

    def stop(self):
        self.cam.stop()

    def state(self) -> dict:
        return {"have_cv": HAVE_CV, "running": self.cam.running, "error": self.cam.error, "cfg": self.cfg,
                "resolutions": RESOLUTIONS, "has_ref": self.ref is not None, "alt_refs": len(self.alts), "last": self.last,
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
        if label not in LABELS:
            raise ValueError("사진 종류는 정상 / NG / 판정불가 중 하나")
        f = self._grab(1)
        d = os.path.join(self.dir, "samples", label)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{LABELS[label]}_{_stamp()}.png")
        _write_img(path, f)
        return path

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

    def judge(self, source="화면") -> dict:
        """사진을 새로 찍어 판정하고 사진을 남김. 오류가 나도 예외 대신 '판정 불가'"""
        with self._jlock:
            f = None
            try:
                self._need_cv()
                cfg, ref, alts = self.cfg, self.ref, list(self.alts)
                if not self.cam.running:
                    self.cam.start(cfg)
                    time.sleep(1.5)            # 켠 직후 자동 노출이 맞을 때까지
                time.sleep(cfg["settle_s"])
                still, sec, pct = (True, 0.0, 0.0)
                if cfg["still_timeout_s"] > 0 and ref is not None and cfg["rois"]:
                    still, sec, pct = self.cam.wait_still(cfg)
                f = self.cam.fresh(3, 6.0)
                if still is False and f is not None:
                    r = {"result": UNDECIDED, "parts": [], "moving": True,
                         "msg": f"제품이 {cfg['still_timeout_s']:g}초 안에 멈추지 않았습니다 (마지막 변화 {pct:.1f}%)"}
                else:
                    r = judge_multi(ref, alts, f, cfg)
                    if cfg["method"] == "yolo" and f is not None:
                        r = self._judge_yolo(f, cfg, r)
                r["still_s"] = round(sec, 1)
                if f is None and self.cam.error:
                    r["msg"] = self.cam.error
            except Exception as e:
                r = {"result": UNDECIDED, "msg": f"판정 오류: {e}", "parts": []}
            r.update(text=RESULT_TEXT[r["result"]], time=datetime.now().strftime("%H:%M:%S"), source=source)
            if f is not None:
                try:
                    self._save_result(f, r)
                except Exception as e:
                    LOG.warn("VISION", f"판정 사진 저장 실패: {e}")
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

    def yolo_state(self) -> dict:
        self.model.load()
        return {"stats": self.data.stats(self.cfg["rois"]), "classes": self.yolo.class_names(self.cfg["rois"]),
                "model": self.model.info if self.model.net is not None else None, "model_error": self.model.error,
                "env_ok": self.trainer.env_ok(), "env": self.yolo.VENV_PY, "training": self.trainer.running(),
                "log": self.trainer.tail(), "bases": YOLO_BASES}

    def train(self, epochs=60, only_reviewed=False):
        if not self.cfg["rois"]:
            raise ValueError("부품 네모가 없습니다")
        self.trainer.start(self.data.root, self.cfg["rois"], epochs, only_reviewed, self.cfg["yolo_base"])

    def _save_result(self, f, r):
        d = os.path.join(self.dir, "results")
        os.makedirs(d, exist_ok=True)
        tag = {PASS: "PASS", NG: "NG", UNDECIDED: "UNDECIDED"}[r["result"]]
        stamp = _stamp()
        try:                                     # 학습용: 확대한 곳 원본 + 미리 채운 라벨
            self.data.add(stamp, crop(f, self.cfg), self.cfg, r, _write_img)
            r["sample"] = stamp
            r["labels"] = [self.yolo.auto_state(p) for p in r.get("parts", [])]
            r["reviewed"] = False
        except Exception as e:
            LOG.warn("VISION", f"학습 사진 저장 실패: {e}")
        _write_img(os.path.join(d, f"{stamp}_{tag}.jpg"), annotate(correct(crop(f, self.cfg), self.cfg), self.cfg, r))
        for old in sorted(n for n in os.listdir(d) if n.endswith(".jpg"))[:-KEEP_RESULTS]:
            os.remove(os.path.join(d, old))
