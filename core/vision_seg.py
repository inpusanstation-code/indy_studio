"""
넣기 보정 - YOLO-seg 로 홈(구멍)·파워팩 찾기 (정답 사진 없이, 색이 바뀌어도)
----------------------------------------------------------------------
- 모델: vision_work/seg/insert_seg.onnx (+ insert_seg.json: 자를 곳, 입력 크기, 높이별 '맞았을 때 차이')
- 작업 자리 카메라 사진에서 홈 둘레만 잘라 넣고, 홈 마스크·팩 마스크의 '맨 아래 변'(왼쪽·오른쪽 아래 모서리)을 직선으로 맞춤
- 잰 값 = (팩 아래 변 가운데 - 홈 아래 변 가운데) - (그 높이에서 맞았을 때 값). 픽셀이라 지금 캘리브레이션 그대로 mm 로 바뀜
- 학습은 Claude 작업 서버(torch)에서 하고 Studio 는 OpenCV dnn 으로만 돌림 (torch 필요 없음)
"""
from __future__ import annotations

import json
import os

try:
    import cv2
    import numpy as np
except Exception:                 # pragma: no cover
    cv2 = np = None

CLASSES = ("hole", "pack")
CONF = 0.4
CONF_USE = 0.72      # 12/21 10:14 검정 팩/흰 탱크: 35 mm 에서 팩 아래 변을 홈 아래 변으로 잘못 읽음(신뢰도 0.52~0.69, 제대로 읽을 때는 0.78 이상)
                     # → 이보다 낮으면 못 잰 것으로 보고 템플릿 값을 씀


def _sig(x):
    return 1.0 / (1.0 + np.exp(-x))


def bottom_corners(mask):
    """마스크(0/1, 원래 픽셀) → 맨 아래 변의 왼쪽·오른쪽 아래 모서리 [(x,y),(x,y)] 또는 None.
    아래 변 = 가운데 70% 칸마다 가장 아래 점을 직선으로, 옆 변 = 아래쪽 절반 줄마다 가장 왼쪽/오른쪽 점을 직선으로 → 교점"""
    ys, xs = np.nonzero(mask)
    if len(xs) < 200:
        return None
    # 겹친 곳(홈 위의 팩)이 마스크에서 빠져 파인 자리를 메움: 볼록 껍질로 채운 뒤 변을 맞춤
    hull = cv2.convexHull(np.stack([xs, ys], 1).astype(np.int32))
    mask = np.zeros_like(mask, np.uint8)
    cv2.fillPoly(mask, [hull], 1)
    x0, x1 = xs.min(), xs.max()
    y0, y1 = ys.min(), ys.max()
    w, h = x1 - x0, y1 - y0
    if w < 20 or h < 10:
        return None
    cols = np.arange(int(x0 + 0.15 * w), int(x1 - 0.15 * w) + 1)
    bot = []
    for c in cols:
        r = np.nonzero(mask[:, c])[0]
        if len(r):
            bot.append((c, r.max() + 0.5))
    bot = np.array(bot, float)
    if len(bot) < 10:
        return None
    kb, cb = np.polyfit(bot[:, 0], bot[:, 1], 1)                 # y = kb x + cb
    rows = np.arange(int(y1 - 0.5 * h), int(y1 - 0.05 * h) + 1)
    L, R = [], []
    for r in rows:
        c = np.nonzero(mask[r])[0]
        if len(c):
            L.append((r, c.min() - 0.5))
            R.append((r, c.max() + 0.5))
    if len(L) < 5:
        return None
    out = []
    for side in (np.array(L, float), np.array(R, float)):
        ks, cs = np.polyfit(side[:, 0], side[:, 1], 1)           # x = ks y + cs
        y = (kb * cs + cb) / (1 - kb * ks)                       # 교점
        out.append((ks * y + cs, y))
    return out


class SegModel:
    def __init__(self, vision_dir):
        self.dir = os.path.join(vision_dir, "seg")
        self.path = os.path.join(self.dir, "insert_seg.onnx")
        self.info_path = os.path.join(self.dir, "insert_seg.json")
        self.net, self.info, self._mtime, self.error = None, {}, None, ""

    def ok(self) -> bool:
        try:
            mt = (os.path.getmtime(self.path), os.path.getmtime(self.info_path))     # 기준값(json)만 바뀌어도 다시 읽음
        except OSError:
            self.net, self.error = None, "넣기 YOLO-seg 모델이 없습니다 (vision_work/seg/insert_seg.onnx)"
            return False
        if mt != self._mtime:
            try:
                with open(self.info_path, encoding="utf-8") as f:
                    self.info = json.load(f)
                self.net = cv2.dnn.readNetFromONNX(self.path)
                self._mtime, self.error = mt, ""
            except Exception as e:
                self.net, self.error = None, f"넣기 YOLO-seg 모델을 읽지 못했습니다: {e}"
        return self.net is not None

    def find(self, frame) -> dict:
        """전체 사진 → {"hole": {"conf", "corners"}, "pack": {...}} (원래 사진 픽셀)"""
        if not self.ok():
            return {"ok": False, "why": self.error}
        x0, y0, cw, ch = self.info["crop"]
        S = int(self.info["imgsz"])
        crop = frame[y0:y0 + ch, x0:x0 + cw]
        if crop.shape[0] != ch or crop.shape[1] != cw:
            return {"ok": False, "why": "카메라 해상도가 모델과 다릅니다"}
        k = S / max(cw, ch)                                     # 학습 때와 같이 비율 유지 + 가운데 회색 채움
        nw, nh = int(round(cw * k)), int(round(ch * k))
        px, py = (S - nw) // 2, (S - nh) // 2
        pad = np.full((S, S, 3), 114, np.uint8)
        pad[py:py + nh, px:px + nw] = crop if (nw, nh) == (cw, ch) else cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_LINEAR)
        self.net.setInput(cv2.dnn.blobFromImage(pad, 1 / 255.0, (S, S), swapRB=True))
        outs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        det = next(o for o in outs if o.ndim == 3)[0]
        proto = next(o for o in outs if o.ndim == 4)[0]         # (32, mh, mw)
        nm, mh, mw = proto.shape
        nc = len(CLASSES)
        if det.shape[0] == 4 + nc + nm and det.shape[1] != 4 + nc + nm:    # (4+nc+32, N): cx cy w h 점수들 계수 → NMS 없이 클래스마다 가장 센 것
            det = det.T
            sc = det[:, 4:4 + nc]
            cls = sc.argmax(1)
            conf = sc[np.arange(len(sc)), cls]
            xy = det[:, :4]
            box = np.stack([xy[:, 0] - xy[:, 2] / 2, xy[:, 1] - xy[:, 3] / 2, xy[:, 0] + xy[:, 2] / 2, xy[:, 1] + xy[:, 3] / 2], 1)
            det = np.concatenate([box, conf[:, None], cls[:, None].astype(np.float32), det[:, 4 + nc:]], 1)
        res = {}
        for c, name in enumerate(CLASSES):
            d = det[(det[:, 5].round() == c) & (det[:, 4] >= CONF)]
            if not len(d):
                continue
            d = d[d[:, 4].argmax()]
            m = _sig((d[6:6 + nm] @ proto.reshape(nm, -1)).reshape(mh, mw))
            m = cv2.resize(m, (S, S), interpolation=cv2.INTER_LINEAR)
            bx0, by0, bx1, by1 = [int(round(v)) for v in d[:4]]
            keep = np.zeros_like(m, np.uint8)
            keep[max(0, by0 - 2):by1 + 2, max(0, bx0 - 2):bx1 + 2] = 1
            mk = ((m > 0.5) & (keep > 0)).astype(np.uint8)[py:py + nh, px:px + nw]
            if (nw, nh) != (cw, ch):
                mk = cv2.resize(mk, (cw, ch), interpolation=cv2.INTER_NEAREST)
            cr = bottom_corners(mk)
            if cr:
                res[name] = {"conf": round(float(d[4]), 3), "corners": [(x + x0, y + y0) for x, y in cr]}
        return res

    def measure(self, frame, at_h=None, pack=None, tank=None) -> dict:
        """vision_guide.find 와 같은 꼴: ok, ex, ey(px), eth(°) = 맞았을 때와의 차이 (팩 - 홈)"""
        r = self.find(frame)
        if r.get("ok") is False:
            return r
        for k, ko in (("pack", "파워팩"), ("hole", "홈")):
            if k not in r:
                return {"ok": False, "why": f"YOLO-seg: {ko}을(를) 못 찾음", "seg": r}
        low = min(r["pack"]["conf"], r["hole"]["conf"])
        if low < CONF_USE:                          # seg 를 안 돌려줌 → 기준값 학습에도 안 들어감
            return {"ok": False, "why": f"YOLO-seg: 흐릿하게 찾음 (신뢰도 {low:.2f} < {CONF_USE}) → 안 씀"}
        dx, dy, dth = offsets(r)
        tg = target(self.info, at_h, pack, tank)
        if tg is None:
            return {"ok": False, "why": f"YOLO-seg: {at_h} mm 높이의 '맞았을 때 값'이 없습니다", "seg": r}
        return {"ok": True, "ex": round(dx - tg[0], 1), "ey": round(dy - tg[1], 1), "eth": round(dth - tg[2], 2), "seg": r,
                "method": "seg"}


def offsets(r):
    (hl, hr), (pl, pr) = r["hole"]["corners"], r["pack"]["corners"]
    hm = ((hl[0] + hr[0]) / 2, (hl[1] + hr[1]) / 2)
    pm = ((pl[0] + pr[0]) / 2, (pl[1] + pr[1]) / 2)
    import math
    ah = math.degrees(math.atan2(hr[1] - hl[1], hr[0] - hl[0]))
    ap = math.degrees(math.atan2(pr[1] - pl[1], pr[0] - pl[0]))
    return pm[0] - hm[0], pm[1] - hm[1], -(ap - ah)                # 각도: 화면 시계 반대 + (vision_guide 와 같은 부호)


def target(info, at_h, pack=None, tank=None, combo_ok=True):
    """높이(가장 가까운 것, ±3 mm 안)마다 '맞았을 때' (dx, dy, dθ).
    찾는 순서: 색 조합(넣기 결과 [잘 들어감]으로 배운 값) → 팩 색 → 전체 (흰 팩은 맨 아래 층이 하얗게 날아가 조금 다름)"""
    for t in (((info.get("targets_by_combo") or {}).get(f"{pack}/{tank}") if combo_ok else None),
              (info.get("targets_by_pack") or {}).get(pack or ""), info.get("targets")):
        v = _pick(t, at_h)
        if v is not None:
            return v
    return None


def _pick(t, at_h):
    if not t:
        return None
    hs = sorted(int(k) for k in t)
    h = hs[0] if at_h is None else min(hs, key=lambda v: abs(v - float(at_h)))
    if at_h is not None and abs(h - float(at_h)) > 3:
        return None
    v = t[str(h)]
    return float(v[0]), float(v[1]), float(v[2])


KEEP_SAMPLES = 15          # 조합·높이마다 최근 몇 개로 기준값을 낼지


def add_ok_samples(vision_dir, stamp, combo, samples, cal) -> int:
    """[잘 들어감] 기록 → seg/target_log.jsonl 에 더하고 조합별 기준값(targets_by_combo) 다시 계산. 반환: 이 조합 기록 수(높이 하나 기준 최대)
    맞았을 때 값 = 그 높이에서 잰 값 + 그 뒤에 더 옮긴 양만큼의 화면 변화 (캘리브레이션 J: 픽셀/mm)"""
    d = os.path.join(vision_dir, "seg")
    J = np.array(cal["J"], float)
    with open(os.path.join(d, "target_log.jsonl"), "a", encoding="utf-8") as fp:
        for s in samples:
            px = J @ np.array(s.get("after") or [0.0, 0.0], float)
            fp.write(json.dumps({"stamp": stamp, "combo": combo, "h": int(round(float(s["h"]))),
                                 "dx": round(float(s["raw"][0] + px[0]), 2), "dy": round(float(s["raw"][1] + px[1]), 2)}, ensure_ascii=False) + "\n")
    return rebuild_targets(vision_dir).get(combo, 0)


def rebuild_targets(vision_dir) -> dict:
    d = os.path.join(vision_dir, "seg")
    info_p = os.path.join(d, "insert_seg.json")
    with open(info_p, encoding="utf-8") as f:
        info = json.load(f)
    rows = []
    try:
        with open(os.path.join(d, "target_log.jsonl"), encoding="utf-8") as f:
            rows = [json.loads(x) for x in f if x.strip()]
    except OSError:
        pass
    groups = {}
    for r in rows:
        if r.get("combo") and "/" in r["combo"]:
            groups.setdefault((r["combo"], int(r["h"])), []).append(r)
    out, count = {}, {}
    for (combo, h), rs in groups.items():
        rs = rs[-KEEP_SAMPLES:]
        pack, tank = combo.split("/", 1)
        base = target(info, h, pack, tank, combo_ok=False)          # 학습 때 정답 세트로 낸 값
        xs = [[r["dx"], r["dy"]] for r in rs] + ([[base[0], base[1]]] if base and len(rs) < 3 else [])   # 기록이 적을 때는 원래 값도 한 표
        m = np.median(np.array(xs, float), 0)
        out.setdefault(combo, {})[str(h)] = [round(float(m[0]), 2), round(float(m[1]), 2), float(base[2]) if base else 0.0]
        count[combo] = max(count.get(combo, 0), len(rs))
    info["targets_by_combo"] = out
    info["targets_combo_n"] = count
    tmp = info_p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    os.replace(tmp, info_p)
    return count


# ---------------------------------------------------------------- 다시 학습 (AI 학습 탭, yolo_venv 로 tools/seg_train.py)
SEG_MODELS = (("", "지금 넣기 모델에서 이어 학습 (기본)"), ("yolo26n-seg.pt", "YOLO26n-seg 처음부터"),
              ("yolo26s-seg.pt", "YOLO26s-seg 처음부터 (더 큼·느림)"), ("yolo11n-seg.pt", "YOLO11n-seg 처음부터"))


def model_version(seg_dir, info) -> tuple:
    """넣기 모델 버전과 바꿔 넣은 시각 → (1, "") / (2, "2026-12-21T14:42:10"). 처음 모델(12/17)이 v1, 다시 학습해 바꿀 때마다 +1.
    시각 기록이 없는 모델(12/21 첫 재학습)은 옛 모델을 보관한 폴더 시각"""
    import time as _t
    at = str(info.get("applied_at") or "")
    mf = str(info.get("model_from") or "")
    if not at and mf:
        try:
            at = _t.strftime("%Y-%m-%dT%H:%M:%S", _t.localtime(os.path.getmtime(os.path.join(seg_dir, "이전_" + mf))))
        except OSError:
            pass
    return int(info.get("model_ver") or (2 if mf else 1)), at


class SegTrainer:
    def __init__(self, vision_dir):
        self.vd = vision_dir
        self.dir = os.path.join(vision_dir, "seg")
        self.log = os.path.join(self.dir, "train.log")
        self.proc = None

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, epochs=15, model=""):
        import subprocess
        from .vision_yolo import VENV_PY as _CPU_PY, PROJECT
        gpu_py = os.path.join(os.path.dirname(PROJECT), "yolo_venv_gpu", "Scripts", "python.exe")
        VENV_PY = gpu_py if os.path.exists(gpu_py) else _CPU_PY      # 12/17: GPU 판 환경이 있으면 그것 (GPU 득 없으면 그 안에서 CPU 로 학습)
        if self.running() or self.progress().get("alive"):
            raise ValueError("이미 학습 중입니다")
        if not os.path.exists(VENV_PY):
            raise ValueError(f"학습 환경이 없습니다: {VENV_PY}")
        if not os.path.exists(os.path.join(self.dir, "base_ds", "meta.json")):
            raise ValueError("기본 학습 세트(vision_work/seg/base_ds)가 없습니다")
        if model and model not in [k for k, _ in SEG_MODELS]:
            raise ValueError("모르는 모델")
        args = [VENV_PY, os.path.join(PROJECT, "tools", "seg_train.py"), "--vision", self.vd, "--epochs", str(int(epochs))]
        if model:
            args += ["--model", model]
        f = open(self.log, "w", encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)   # 로봇·PLC 통신이 밀리지 않게
        self.proc = subprocess.Popen(args, stdout=f, stderr=subprocess.STDOUT, cwd=PROJECT, creationflags=flags,
                                     env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        f.close()

    def stop(self):
        if self.running():
            self.proc.terminate()

    def tail(self, n=14) -> str:
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                lines = [x.rstrip() for x in f.read().replace("\r", "\n").split("\n") if x.strip()]
            keep = [x for x in lines if not x.lstrip().startswith(("Class", "all ", "hole ", "pack ")) and "━" not in x]
            out = (keep or lines)[-n:]
            if lines and lines[-1] not in out:          # 학습 중 진행 줄 (에폭 n/15 · 몇 % · 남은 시간)
                out = out[-(n - 1):] + ["진행: " + lines[-1].replace("\x1b[K", "").strip()[:160]]
            return "\n".join(out)
        except OSError:
            return ""

    def progress(self) -> dict:
        """train.log 로 전체 진행률: 사진 모으기 0~3% · 학습 3~85% (에폭·배치) · 에폭별 채점 85~99% · 끝 100%"""
        import re
        import time as _t
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                txt = f.read()
            age = _t.time() - os.path.getmtime(self.log)
        except OSError:
            return {}
        lines = [x for x in txt.replace("\r", "\n").split("\n") if x.strip()]
        if not lines:
            return {}
        res = next((x.strip() for x in reversed(lines) if x.strip().startswith("결과:")), "")
        if res:
            return {"pct": 100, "stage": "끝", "result": res, "alive": False}
        alive = age < 120 and (self.running() or self.proc is None)
        E = 15
        m = re.search(r"--epochs\D*(\d+)", txt) or re.search(r"epochs=(\d+)", txt)
        if m:
            E = int(m.group(1))
        tr = [re.search(r"^\D*(\d+)/(\d+)\s.*?(\d+)/(\d+)\s+([\d.]+)(s/it|it/s)", x.replace("\x1b[K", "").strip()) for x in lines if "/" in x]
        tr = [t for t in tr if t]
        if "3/4" in txt:
            n_ev = sum(1 for x in lines if x.strip().startswith(("epoch", "best.pt", "last.pt")) and "mm" in x)
            tot = E + 2
            pct = 85 + 14 * min(n_ev, tot) / tot
            return {"pct": round(pct), "stage": f"에폭별 채점 {n_ev}/{tot}", "eta_min": round((tot - n_ev) * 0.5), "alive": alive}
        if tr:
            t = tr[-1]
            e, E2, b, B = int(t.group(1)), int(t.group(2)), int(t.group(3)), int(t.group(4))
            E = E2 or E
            spb = float(t.group(5)) if t.group(6) == "s/it" else 1.0 / max(float(t.group(5)), 1e-6)
            done = (e - 1 + b / max(B, 1)) / max(E, 1)
            eta = ((E - e) * B + (B - b)) * spb / 60 + (E + 2) * 0.5      # 남은 학습 + 채점(에폭당 약 30초)
            return {"pct": round(3 + 82 * done), "stage": f"학습 에폭 {e}/{E} ({b}/{B})", "eta_min": round(eta), "alive": alive}
        return {"pct": 2, "stage": "학습 사진 모으기·준비", "alive": alive}

    def counts(self, since="") -> dict:
        """넣기 결과 버튼 기록: 색 조합별 잘 들어감·안 들어감 수. since 가 있으면 그 시각부터 넣은 것은 new_ok·new_ng 에도 셈"""
        out = {}
        d = os.path.join(self.vd, "insert_check")
        for n in os.listdir(d) if os.path.isdir(d) else []:
            if not n.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    j = json.load(f)
            except Exception:
                continue
            lab = j.get("label")
            if lab in ("ok", "ng") and not j.get("same_run_as") and not j.get("mixed"):      # 같은 넣기의 두 번째 사진은 안 셈
                c = out.setdefault(j.get("combo") or "색 모름", {"ok": 0, "ng": 0, "new_ok": 0, "new_ng": 0})
                c[lab] += 1
                if since and str(j.get("time") or "") >= since:
                    c["new_" + lab] += 1
        return out

    def state(self) -> dict:
        info = {}
        try:
            with open(os.path.join(self.dir, "insert_seg.json"), encoding="utf-8") as f:
                info = json.load(f)
        except Exception:
            pass
        prog = self.progress()
        ver, at = model_version(self.dir, info)
        return {"model_ver": ver, "applied_at": at, "running": self.running() or prog.get("alive", False), "progress": prog, "log": self.tail(), "counts": self.counts(at),
                "models": [list(x) for x in SEG_MODELS],
                "model_from": info.get("model_from", "12/17 오전 (Claude 학습)"), "model_eval": info.get("model_eval"),
                "combo_n": info.get("targets_combo_n") or {}}


# ---------------------------------------------------------------- 파워팩 3단 색 (2026-12-21 Dan: 색이 섞이면 비전 NG)
# 넣기 직전 작업 카메라에는 세 부품의 앞면이 계단처럼 다 보임 (검사 카메라는 위에서 봐서 맨 위 냉각팩만 보임)
LAYER_KO = {"engine": "엔진", "trans": "변속기", "cool": "냉각팩"}
LAYER_BANDS = {"engine": (-18, -6), "trans": (-53, -40), "cool": (-92, -72)}   # 팩 아래 변에서 위로 몇 px (폭 LAYER_W 일 때)
LAYER_W = 165.0
LAYER_CONF = CONF_USE        # 이보다 흐릿하게 찾으면 색도 안 읽음


def paint(c, dark=100, light=140, blue_min=0) -> str:
    """플라스틱 색 (B,G,R) → white / black / blue / ?. dark·light = 이보다 어두우면 검정 / 밝으면 흰색 (카메라마다 다름).
    파란 탱크 안의 흰 팩은 푸르게 비쳐도 빨강이 남음(B/R 1.6) → 진짜 파랑은 B/R 4 이상"""
    b, g, r = [float(x) for x in c]
    m = (b + g + r) / 3.0
    if b - r > 25 and b > 2.5 * r and b > 1.25 * g and b >= blue_min:
        return "blue"
    if max(b, g, r) - min(b, g, r) > 45:
        return "?"
    return "white" if m > light else "black" if m < dark else "?"


LAYER_BLUE_MIN = 55


def layer_colors(img, pack) -> dict:
    """작업 카메라 원본 사진 + find() 의 pack → {"engine","trans","cool": 색}. 팩을 확실히 못 찾았으면 {}"""
    cr = (pack or {}).get("corners")
    if not cr or float((pack or {}).get("conf", 0)) < LAYER_CONF:
        return {}
    (x0, y0), (x1, y1) = cr
    w = float(np.hypot(x1 - x0, y1 - y0))
    if not 0.8 * LAYER_W < w < 1.25 * LAYER_W or abs(y1 - y0) > 0.15 * w:
        return {}
    k = w / LAYER_W
    out = {}
    for name, (a, b) in LAYER_BANDS.items():
        pts = []
        for t in np.linspace(0.32, 0.68, 40):                 # 가운데만 (옆 단·배경 안 섞이게)
            x, yb = int(round(x0 + (x1 - x0) * t)), y0 + (y1 - y0) * t
            ya, yz = int(round(yb + a * k)), int(round(yb + b * k))
            if 0 <= ya < yz <= img.shape[0] and 0 <= x < img.shape[1]:
                pts.append(img[ya:yz, x])
        # 12/22 19:58: 파란 탱크 안의 검정 냉각팩이 파랗게 비쳐 (B 31·G 18·R 3) 파랑으로 읽힘. 진짜 파랑은 B 64 넘음 (12/21~22 사진)
        out[name] = paint(np.median(np.concatenate(pts), 0), blue_min=LAYER_BLUE_MIN) if len(pts) == 40 else "?"
    return out


def mixed_text(layers) -> str:
    """세 부품 색이 서로 다르면 "엔진 검정 · 변속기 검정 · 냉각팩 파랑", 같으면 "" (못 읽은 색은 비교에서 뺌)"""
    seen = {k: v for k, v in (layers or {}).items() if v != "?"}
    if len(set(seen.values())) < 2:
        return ""
    ko = {"white": "흰", "black": "검정", "blue": "파랑"}
    return " · ".join(f"{n} {ko.get(seen[k], seen[k])}" for k, n in LAYER_KO.items() if k in seen)


def vote_layers(rows) -> dict:
    """여러 장의 layer_colors → 부품마다 과반이 같은 색이면 그 색, 아니면 ?"""
    rows = [r for r in rows if r]
    out = {}
    for name in LAYER_BANDS:
        v = [r.get(name, "?") for r in rows]
        best = max(set(v), key=v.count) if v else "?"
        out[name] = best if v and best != "?" and v.count(best) * 2 > len(v) else "?"
    return out
