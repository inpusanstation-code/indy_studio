"""
비전 YOLO (기본 YOLO26n · YOLO11n · YOLOv8n) - 학습 사진 모으기 · 라벨 · 학습 실행 · 판정
==================================================================
- 판정할 때마다 확대한 곳의 원본 사진을 vision_data/dataset 에 모으고, OpenCV 결과로 부품마다 라벨을 미리 채운다.
  사람은 틀린 것만 고친다 (비전 탭 결과 표의 선택 칸).
- 클래스 = 부품 네모 순서 x 상태(정상/빠짐/틀어짐). 박스 = 부품 네모 (틀어졌으면 찾은 위치만큼 옮김).
- 학습은 Studio 파이썬이 아니라 따로 만든 환경(D:\\HSJ\\Project\\yolo_venv, torch+ultralytics)에서 tools/yolo_train.py 로.
  끝나면 ONNX 로 내보내 Studio 는 OpenCV(dnn)만으로 판정한다 → Studio 에 torch 를 깔 필요 없음.
- 모델이 없거나 못 읽으면 판정은 OpenCV 규칙 그대로 (vision.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

try:
    import cv2
    import numpy as np
except Exception:          # vision.py 와 같이: opencv 없어도 Studio 는 뜸
    cv2 = np = None

STATES = ["ok", "missing", "shifted"]
STATE_KO = {"ok": "정상", "missing": "빠짐", "shifted": "틀어짐"}
IMGSZ = 640
CONF = 0.35
KEEP = 3000                 # 모으는 사진 최대 장수 (오래된 것부터, 사람이 확인한 것은 남김)
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_PY = os.path.join(os.path.dirname(PROJECT), "yolo_venv", "Scripts", "python.exe")


CLASS_STATES = ["ok", "missing"]      # 틀어짐은 모양이 아니라 위치라서 클래스로 안 둠: '있음' 박스가 네모에서 얼마나 벗어났나로 판정


def class_names(rois) -> list:
    return [f"{i + 1}_{s}" for i in range(len(rois)) for s in CLASS_STATES]


def auto_state(part) -> str:
    """OpenCV 판정 결과 → 라벨"""
    if part.get("ok"):
        return "ok"
    return "shifted" if "위치" in part.get("why", "") else "missing"


def _yolo_lines(rois, parts, w, h):
    """부품 네모 → YOLO 한 줄씩 (class cx cy bw bh, 0~1)"""
    out = []
    for i, (r, p) in enumerate(zip(rois, parts)):
        x, y, rw, rh = r["rect"]
        st = p["state"]
        if st == "shifted":
            x, y = x + p.get("dx", 0) / w, y + p.get("dy", 0) / h
        cx, cy = min(max(x + rw / 2, 0.0), 1.0), min(max(y + rh / 2, 0.0), 1.0)
        cls = i * 2 + (1 if st == "missing" else 0)        # 틀어짐 = '있음' 클래스, 옮긴 위치의 박스
        out.append(f"{cls} {cx:.6f} {cy:.6f} {min(rw, 1.0):.6f} {min(rh, 1.0):.6f}")
    return out


BOX_COL = {"ok": (60, 200, 80), "missing": (60, 60, 240), "shifted": (0, 160, 255)}


def boxed_image(img, meta):
    """학습 사진에 라벨 박스·클래스를 그린 확인용 사진 (원본은 그대로)"""
    out = img.copy()
    h, w = out.shape[:2]
    rois, parts = meta.get("rois") or [], meta.get("parts") or []
    texts = []
    if parts and len(parts) == len(rois):
        for i, (ln, r, p) in enumerate(zip(_yolo_lines(rois, parts, w, h), rois, parts)):
            cls, cx, cy, bw, bh = ln.split()
            cx, cy, bw, bh = float(cx) * w, float(cy) * h, float(bw) * w, float(bh) * h
            x0, y0, x1, y1 = int(cx - bw / 2), int(cy - bh / 2), int(cx + bw / 2), int(cy + bh / 2)
            col = BOX_COL.get(p["state"], (200, 200, 200))
            cv2.rectangle(out, (x0, y0), (x1, y1), col, 3)
            texts.append(((x0 + 3, max(18, y0 - 6)), f"{cls}:{i + 1}_{p['state']}", col))
        head = f"{meta.get('stamp', '')}  " + ("checked" if meta.get("reviewed") else "auto label (not checked)")
    else:                                     # 라벨 없음: 네모 자리만 회색 점선 느낌으로 (빈 사진처럼 보이지 않게)
        for i, r in enumerate(rois):
            try:
                x, y, bw, bh = r["rect"]
                x0, y0, x1, y1 = int(x * w), int(y * h), int((x + bw) * w), int((y + bh) * h)
            except Exception:
                continue
            cv2.rectangle(out, (x0, y0), (x1, y1), (160, 160, 160), 2)
            texts.append(((x0 + 3, max(18, y0 - 6)), f"{i + 1}_no_label", (160, 160, 160)))
        head = f"{meta.get('stamp', '')}  no label (not used for training)"
    texts.append(((6, 22), head, (255, 255, 255)))
    # 글자는 영어·숫자만 (이 PC 의 PIL 글꼴 그리기가 멈춰서 cv2 로). 클래스 이름 = 학습에 쓰는 이름 그대로 (부품 번호_상태)
    sc = max(0.5, h / 900.0)
    for (x, y), t, col in texts:
        (tw, th), _ = cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, sc, 2)
        cv2.rectangle(out, (x - 3, y - th - 5), (x + tw + 3, y + 5), (0, 0, 0), -1)
        cv2.putText(out, t, (x, y), cv2.FONT_HERSHEY_SIMPLEX, sc, col, 2, cv2.LINE_AA)
    return out


class Dataset:
    def __init__(self, root):
        self.root = root
        self.img_dir = os.path.join(root, "images")
        self.lbl_dir = os.path.join(root, "labels")
        self.meta_dir = os.path.join(root, "meta")
        self.box_dir = os.path.join(os.path.dirname(root), os.path.basename(root) + "_boxed")   # 박스 그린 확인용 사본
        self._lock = threading.Lock()

    def _boxed(self, stamp, meta=None):
        """확인용 사본 다시 그림 (실패해도 학습 사진에는 영향 없음)"""
        try:
            img = cv2.imdecode(np.fromfile(os.path.join(self.img_dir, stamp + ".jpg"), np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return
            os.makedirs(self.box_dir, exist_ok=True)
            ok, buf = cv2.imencode(".jpg", boxed_image(img, meta or self.meta(stamp)), [cv2.IMWRITE_JPEG_QUALITY, 85])
            if ok:
                buf.tofile(os.path.join(self.box_dir, stamp + ".jpg"))
        except Exception:
            pass

    def boxed_sync(self) -> int:
        """박스 사본이 없거나 학습 사진보다 오래된 것을 그림, 학습 사진이 없는 사본은 지움 (처음 한 번 채우기)"""
        n = 0
        try:
            stamps = [x[:-5] for x in os.listdir(self.meta_dir) if x.endswith(".json")]
        except OSError:
            return 0
        for s in stamps:
            b = os.path.join(self.box_dir, s + ".jpg")
            m = os.path.join(self.meta_dir, s + ".json")
            if not os.path.exists(b) or os.path.getmtime(b) < os.path.getmtime(m):
                with self._lock:
                    self._boxed(s)
                n += 1
        try:
            keep = set(stamps)
            for x in os.listdir(self.box_dir):
                if x.endswith(".jpg") and x[:-4] not in keep:
                    os.remove(os.path.join(self.box_dir, x))
        except OSError:
            pass
        return n

    def add(self, stamp, img, cfg, res, write_img) -> str | None:
        """판정 1번 → 사진 + 미리 채운 라벨. 판정 불가(부품 결과 없음)는 라벨 없이 사진만 남김"""
        for d in (self.img_dir, self.lbl_dir, self.meta_dir):
            os.makedirs(d, exist_ok=True)
        parts = [{"name": p["name"], "state": auto_state(p), "auto": auto_state(p), "dx": p.get("dx", 0), "dy": p.get("dy", 0)}
                 for p in (res.get("parts_all") or res.get("parts", []))]   # 도착 검사는 판정에 일부 네모만 쓰지만 라벨은 전부
        if len(parts) != len(cfg["rois"]):
            parts = []
        meta = {"stamp": stamp, "source": res.get("source", ""), "result": res.get("result"), "msg": res.get("msg", ""),
                "rois": cfg["rois"], "parts": parts, "reviewed": False, "size": [img.shape[1], img.shape[0]]}
        with self._lock:
            write_img(os.path.join(self.img_dir, stamp + ".jpg"), img)
            self._write(stamp, meta)
            self._boxed(stamp, meta)
            self._trim()
        return stamp

    def _write(self, stamp, meta):
        with open(os.path.join(self.meta_dir, stamp + ".json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
        lp = os.path.join(self.lbl_dir, stamp + ".txt")
        if meta["parts"]:
            w, h = meta["size"]
            with open(lp, "w", encoding="utf-8") as f:
                f.write("\n".join(_yolo_lines(meta["rois"], meta["parts"], w, h)) + "\n")
        elif os.path.exists(lp):
            os.remove(lp)

    def meta(self, stamp):
        with open(os.path.join(self.meta_dir, stamp + ".json"), encoding="utf-8") as f:
            return json.load(f)

    def set_label(self, stamp, index, state) -> dict:
        """사람이 부품 하나의 라벨을 고침. state: ok/missing/shifted. 고친 사진은 '확인함'"""
        if state not in STATES:
            raise ValueError(f"라벨은 {', '.join(STATE_KO.values())} 중 하나")
        if not stamp or os.path.basename(stamp) != stamp:
            raise ValueError("사진 이름이 이상합니다")
        with self._lock:
            m = self.meta(stamp)
            if not 0 <= int(index) < len(m["parts"]):
                raise ValueError("부품 번호가 이상합니다")
            m["parts"][int(index)]["state"] = state
            m["reviewed"] = True
            self._write(stamp, m)
            self._boxed(stamp, m)
        return m

    def confirm(self, stamp) -> dict:
        """라벨이 맞다고 확인만"""
        with self._lock:
            m = self.meta(stamp)
            m["reviewed"] = True
            self._write(stamp, m)
            self._boxed(stamp, m)
        return m

    def _trim(self):
        try:
            names = sorted(n[:-5] for n in os.listdir(self.meta_dir) if n.endswith(".json"))
        except OSError:
            return
        extra = len(names) - KEEP
        for s in names:
            if extra <= 0:
                break
            try:
                if self.meta(s).get("reviewed"):
                    continue
            except Exception:
                pass
            for p in (os.path.join(self.img_dir, s + ".jpg"), os.path.join(self.lbl_dir, s + ".txt"), os.path.join(self.meta_dir, s + ".json"),
                      os.path.join(self.box_dir, s + ".jpg")):
                if os.path.exists(p):
                    os.remove(p)
            extra -= 1

    def _paths(self, stamp):
        return (os.path.join(self.img_dir, stamp + ".jpg"), os.path.join(self.lbl_dir, stamp + ".txt"),
                os.path.join(self.meta_dir, stamp + ".json"))

    def items(self, rois) -> list:
        """사진 목록 (새것부터): stamp, 판정, 라벨, 확인 여부, 학습에 쓰이나"""
        try:
            names = sorted((n[:-5] for n in os.listdir(self.meta_dir) if n.endswith(".json")), reverse=True)
        except OSError:
            return []
        out = []
        for s in names:
            try:
                m = self.meta(s)
            except Exception:
                continue
            parts = m.get("parts", [])
            out.append({"stamp": s, "source": m.get("source", ""), "result": m.get("result"), "msg": m.get("msg", ""),
                        "states": [p["state"] for p in parts], "names": [p["name"] for p in parts],
                        "reviewed": bool(m.get("reviewed")), "usable": bool(parts) and len(parts) == len(rois)})
        return out

    def remove(self, stamps) -> int:
        """학습에서 뺌: 사진·라벨·기록을 지우지 않고 dataset_예전 폴더로 옮김 (되돌리려면 다시 옮기면 됨)"""
        old = os.path.join(os.path.dirname(self.root), "dataset_예전")
        n = 0
        with self._lock:
            for s in stamps:
                if not s or os.path.basename(s) != s:
                    raise ValueError("사진 이름이 이상합니다")
                moved = False
                for src, sub in zip(self._paths(s) + (os.path.join(self.box_dir, s + ".jpg"),), ("images", "labels", "meta", "boxed")):
                    if os.path.exists(src):
                        os.makedirs(os.path.join(old, sub), exist_ok=True)
                        os.replace(src, os.path.join(old, sub, os.path.basename(src)))
                        moved = True
                n += moved
        return n

    def stats(self, rois) -> dict:
        """사진 수, 확인한 수, 클래스별 박스 수 (지금 부품 네모와 개수가 같은 사진만 학습에 씀)"""
        names = class_names(rois)
        cnt = {f"{i + 1}_{s}": 0 for i in range(len(rois)) for s in STATES}
        total = usable = reviewed = 0
        try:
            files = [n for n in os.listdir(self.meta_dir) if n.endswith(".json")]
        except OSError:
            files = []
        for n in files:
            total += 1
            try:
                m = self.meta(n[:-5])
            except Exception:
                continue
            if len(m.get("parts", [])) != len(rois) or not m["parts"]:
                continue
            usable += 1
            reviewed += bool(m.get("reviewed"))
            for i, p in enumerate(m["parts"]):
                cnt[f"{i + 1}_{p['state']}"] = cnt.get(f"{i + 1}_{p['state']}", 0) + 1
        return {"total": total, "usable": usable, "reviewed": reviewed, "classes": cnt}


# ---------------------------------------------------------------- 학습 실행 (별도 환경)
class Trainer:
    def __init__(self, vision_dir):
        self.dir = os.path.join(vision_dir, "yolo")
        self.log = os.path.join(self.dir, "train.log")
        self.proc = None

    def env_ok(self) -> bool:
        return os.path.exists(VENV_PY)

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, dataset_root, rois, epochs=60, only_reviewed=False, base="yolo26n.pt"):
        if self.running():
            raise ValueError("이미 학습 중입니다")
        if not self.env_ok():
            raise ValueError(f"학습 환경이 없습니다: {VENV_PY}")
        os.makedirs(self.dir, exist_ok=True)
        args = [VENV_PY, os.path.join(PROJECT, "tools", "yolo_train.py"), "--data", dataset_root, "--out", self.dir,
                "--classes", json.dumps(class_names(rois)), "--epochs", str(int(epochs)), "--model", base]
        if only_reviewed:
            args.append("--reviewed")
        f = open(self.log, "w", encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # 학습은 CPU 를 많이 씀 → 우선순위를 낮춰 로봇·PLC 통신이 밀리지 않게
        flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        self.proc = subprocess.Popen(args, stdout=f, stderr=subprocess.STDOUT, cwd=PROJECT, creationflags=flags,
                                     env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        f.close()

    def stop(self):
        if self.running():
            self.proc.terminate()

    def tail(self, n=12) -> str:
        try:
            with open(self.log, encoding="utf-8", errors="replace") as f:
                lines = [x.rstrip() for x in f.read().replace("\r", "\n").split("\n") if x.strip()]
            return "\n".join(lines[-n:])
        except OSError:
            return ""


# ---------------------------------------------------------------- 판정 (OpenCV dnn 으로 ONNX)
class Model:
    def __init__(self, vision_dir):
        self.dir = os.path.join(vision_dir, "yolo")
        self.path = os.path.join(self.dir, "model.onnx")
        self.info_path = os.path.join(self.dir, "model.json")
        self.net, self.info, self._mtime, self.error = None, {}, None, ""

    def load(self) -> bool:
        """파일이 바뀌었으면 다시 읽음"""
        try:
            mt = os.path.getmtime(self.path)
        except OSError:
            self.net, self.error = None, "YOLO 모델이 없습니다 (학습 전)"
            return False
        if mt != self._mtime:
            try:
                with open(self.info_path, encoding="utf-8") as f:
                    self.info = json.load(f)
                self.net = cv2.dnn.readNetFromONNX(self.path)
                self._mtime, self.error = mt, ""
            except Exception as e:
                self.net, self.error = None, f"YOLO 모델을 읽지 못했습니다: {e}"
        return self.net is not None

    def detect(self, img):
        """[(class, conf, x0, y0, x1, y1)] 픽셀"""
        h, w = img.shape[:2]
        k = IMGSZ / max(h, w)
        nw, nh = int(round(w * k)), int(round(h * k))
        pad = np.full((IMGSZ, IMGSZ, 3), 114, np.uint8)
        pad[:nh, :nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = cv2.dnn.blobFromImage(pad, 1 / 255.0, (IMGSZ, IMGSZ), swapRB=True)
        self.net.setInput(blob)
        out = self.net.forward()
        out = np.squeeze(out, 0)
        if out.ndim == 2 and out.shape[1] == 6 and out.shape[0] <= 1000:     # YOLO26 (NMS 없음): x0 y0 x1 y1 conf class
            res = []
            for x0, y0, x1, y1, cf, c in out:
                if cf >= CONF:
                    res.append((int(c), float(cf), x0 / k, y0 / k, x1 / k, y1 / k))
            return res
        if out.shape[0] < out.shape[1]:
            out = out.T                                  # (8400, 4+nc)
        sc = out[:, 4:]
        cls = sc.argmax(1)
        conf = sc[np.arange(len(sc)), cls]
        keep = conf >= CONF
        boxes, cls, conf = out[keep, :4], cls[keep], conf[keep]
        rects = [[float(cx - bw / 2) / k, float(cy - bh / 2) / k, float(bw) / k, float(bh) / k] for cx, cy, bw, bh in boxes]
        idx = cv2.dnn.NMSBoxes(rects, conf.astype(float).tolist(), CONF, 0.5) if rects else []
        res = []
        for i in np.array(idx).reshape(-1):
            x, y, bw, bh = rects[i]
            res.append((int(cls[i]), float(conf[i]), x, y, x + bw, y + bh))
        return res


def judge_yolo(model: Model, img, cfg) -> dict:
    """확대한 곳 사진(img)에서 부품 네모마다 그 부품 클래스 중 가장 확실한 것을 고름"""
    from .vision import PASS, UNDECIDED, _px, ng_result
    names = model.info.get("classes", [])
    if names != class_names(cfg["rois"]):
        return {"result": UNDECIDED, "parts": [], "msg": "YOLO 모델이 지금 부품 네모와 다릅니다 (네모 수가 바뀜) - 다시 학습하세요"}
    h, w = img.shape[:2]
    dets = model.detect(img)
    s = int(cfg["search_px"])
    parts = []
    for i, r in enumerate(cfg["rois"]):
        x0, y0, x1, y1 = _px(r["rect"], w, h)
        best = None
        for c, conf, a, b, c2, d in dets:
            if c // 2 != i:
                continue
            cx, cy = (a + c2) / 2, (b + d) / 2
            if x0 - s <= cx <= x1 + s and y0 - s <= cy <= y1 + s and (best is None or conf > best[1]):
                best = (c, conf, cx - (x0 + x1) / 2, cy - (y0 + y1) / 2)
        if best is None:
            why = "찾지 못함"
            dx = dy = 0
            score = None
        else:
            from .vision import TOL
            dx, dy, score = int(best[2]), int(best[3]), round(best[1], 2)
            if best[0] % 2 == 1:
                why = "빠짐"
            elif max(abs(dx), abs(dy)) > cfg["max_shift_px"] * TOL[r.get("tol", "mid")][2]:
                why = f"위치 틀어짐 (가로 {dx:+d}, 세로 {dy:+d} 픽셀)"
            else:
                why = ""
        parts.append({"name": r["name"], "ok": not why, "why": why, "diff_pct": "-", "score": score, "dx": dx, "dy": dy})
    bad = [p for p in parts if not p["ok"]]
    if not bad:
        return {"result": PASS, "msg": f"부품 {len(parts)}개 모두 정상 (YOLO)", "parts": parts}
    return {"result": ng_result(parts, cfg["rois"]), "msg": " / ".join(f"{p['name']}: {p['why']}" for p in bad) + " (YOLO)", "parts": parts}
