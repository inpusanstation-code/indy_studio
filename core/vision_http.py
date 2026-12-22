"""
비전 화면을 다른 화면(ST2 웹 HMI·통합 HMI)에 보여 주는 작은 HTTP 서버 (읽기 전용)

    127.0.0.1:8103 에서만 받음. 다른 PC 는 통합 HMI 서버(line_hmi, 8100)가 /vision/* 로 중계.
    GET /vision/live.jpg    지금 카메라 화면 (카메라가 켜져 있을 때만. 여기서 카메라를 켜지 않음)
    GET /vision/live2.jpg   작업 자리 카메라(두 번째 USB) 지금 화면 (켜져 있을 때만)
    GET /vision/frame.jpg   Studio 비전 탭 실시간 화면 (?cam=2 작업 자리). 밝기·초점값은 X-Frame 머리글(JSON). 카메라가 꺼져 있으면 204
    GET /vision/frame.json  바로 앞에 준 frame.jpg 의 밝기·초점값 (?cam=2 작업 자리)
    GET /vision/boxes.json  ?cam=2 면 작업 자리 카메라. Studio 비전 탭에 그려진 네모 목록 (live.jpg 기준 0~1)
    GET /vision/last.jpg    마지막 판정 사진 (판정 표시 그려진 것)
    GET /vision/overlay.json 녹화 영상에 그릴 것: 두 카메라 네모, 놓는 위치 보정 값·선, 마지막 판정
    GET /vision/align       작업 카메라를 손으로 맞출 때 보는 화면 (align.json·align_ref.jpg, core/cam_align.py)
    GET /vision/state.json  마지막 판정, CHECK 채널 상태, 최근 판정 10개
    POST /vision/judge      시험 판정 1회 (ST2 HMI [비전 검사]). PLC 에 결과를 보내지 않음. CHECK 진행 중이면 거절(409)
"""
from __future__ import annotations

import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .log import LOG

PORT = 8103


def recent_results(folder, n=10):
    """results 폴더의 판정 사진 이름 → [{"file","time","result"}] (새것부터)"""
    try:
        names = sorted((x for x in os.listdir(folder) if x.endswith(".jpg")), reverse=True)[:n]
    except OSError:
        return []
    out = []
    for x in names:
        p = x[:-4].split("_")          # 20261211_161621_986_PASS
        t = p[1] if len(p) >= 4 else ""
        out.append({"file": x, "time": f"{t[0:2]}:{t[2:4]}:{t[4:6]}" if len(t) == 6 else "",
                    "result": p[-1] if p else ""})
    return out


class VisionHttp:
    def __init__(self, manager, port=PORT):
        self.m = manager
        self.port = port
        self.srv = None
        self.judging = False
        self.meta = {}
        self._jl = threading.Lock()

    def start(self):
        if self.srv:
            return
        try:
            self.srv = ThreadingHTTPServer(("127.0.0.1", self.port), self._handler())
        except OSError as e:
            LOG.warn("VISION", f"비전 화면 서버 {self.port} 못 엶: {e}")
            return
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True, name="vision_http").start()
        LOG.info("VISION", f"비전 화면 서버 127.0.0.1:{self.port} (통합 HMI /vision 중계용)")

    # ------------------------------------------------------------ 내용
    @staticmethod
    def boxes(v):
        """Studio 비전 탭(gui/web/vision.js visDraw)과 같은 네모 목록. 좌표는 live.jpg(crop·correct 한 화면) 기준 0~1.
        글자는 받는 쪽이 그림 (여기서 PIL 글꼴을 쓰면 스레드에서 Studio 가 죽을 수 있음 → 그림 그리기 안 함)"""
        if v is None:
            return []
        cfg = v.cfg or {}
        last = ((v.last or {}).get("parts") or []) if isinstance(v.last, dict) else []
        out = []

        def rect(r):
            return [[r[0], r[1]], [r[0] + r[2], r[1]], [r[0] + r[2], r[1] + r[3]], [r[0], r[1] + r[3]]]
        for i, r in enumerate(cfg.get("rois") or []):
            rc = r.get("rect") or [0, 0, 0, 0]
            nm = r.get("name", "")
            p = next((x for x in last if x.get("name") == nm), None)
            gk = "part" if nm and nm == cfg.get("guide_part") else "hole" if nm and nm == cfg.get("guide_hole") else ""
            col = "#22d3ee" if gk == "part" else "#facc15" if gk == "hole" else "#3fa7ff" if not p else "#33c27a" if p.get("ok") else "#f0514a"
            t = f"보정: 부품 ({nm})" if gk == "part" else f"보정: 홈 ({nm})" if gk == "hole" else f"{i + 1} {nm}"
            out.append({"pts": rect(rc), "col": col, "w": 3 if gk else 2, "label": t, "lbl_bottom": gk == "hole"})
        for rc in cfg.get("align_rects") or []:
            out.append({"pts": rect(rc), "col": "#22d3ee", "w": 2, "dash": True, "label": "보정 기준"})
        gl = getattr(v, "guide_last", None)
        if isinstance(gl, dict) and gl.get("ok"):              # 놓는 위치 보정: 찾은 부품·홈 (돌아간 네모)
            z = cfg.get("zoom") or [0, 0, 1, 1]
            for k, c in (("part", "#22d3ee"), ("hole", "#facc15")):
                bx = gl[k].get("box") if isinstance(gl.get(k), dict) else None
                if not bx:
                    continue
                cx, cy, bw, bh = (bx[0] - z[0]) / z[2], (bx[1] - z[1]) / z[3], bx[2] / z[2], bx[3] / z[3]
                # 0~1 좌표에서 돌리면 가로세로 비가 틀어지므로 받는 쪽이 cx,cy,bw,bh,deg 로 그림
                out.append({"rot": [cx, cy, bw, bh, -bx[4]], "col": c, "w": 2, "dash": True, "cross": True, "label": ""})
        return out

    @staticmethod
    def guide(v):
        """작업 자리 카메라에서 마지막으로 잰 놓는 위치 보정: 글자 줄 + YOLO-seg 아래 변 (live2.jpg 기준 0~1). 없으면 None"""
        m = getattr(v, "guide_last", None)
        if not isinstance(m, dict) or not m.get("time"):
            return None
        from . import vision as V
        segs = []
        f, _ = v.cam.frame()
        if f is not None:
            h, w = f.shape[:2]
            z = (v.cfg or {}).get("zoom") or [0, 0, 1, 1]
            for k, c in (("hole", "#ff8c00"), ("pack", "#00ffff")):
                cr = ((m.get("seg_draw") or {}).get(k) or {}).get("corners")
                if cr is not None and len(cr) >= 2:
                    segs.append({"pts": [[(float(q[0]) / w - z[0]) / z[2], (float(q[1]) / h - z[1]) / z[3]] for q in cr[:2]], "col": c})
        return {"time": m["time"], "id": m.get("photo", ""), "ok": bool(m.get("ok")), "lines": V.guide_lines(m), "segs": segs}

    def cam_move(self):
        """작업 카메라 움직임 알림 (core/cam_watch.py)"""
        w = getattr(self.m, "cam_watch", None)
        return w.state() if w is not None else None

    def aligner(self):
        if getattr(self, "_al", None) is None:
            from .cam_align import Aligner

            def src():
                v = self.m.vision2
                f = v.cam.frame()[0]
                if f is None:
                    raise RuntimeError("카메라 꺼짐")
                return f, v.ref, [r["rect"] for r in v.cfg.get("rois") or []], float((v.cfg.get("guide_cal") or {}).get("px_per_mm") or 4.87)
            self._al = Aligner(src)
        return self._al

    def warn_boxes(self, guide=True):
        """작업 카메라 화면에 겹쳐 보일 빨간 테두리·글 (.36 현장 HMI·웹 카메라 창은 boxes.json 을 그대로 그림)"""
        c = self.cam_move() or {}
        if guide and c.get("warn"):                    # 알림 중이면 어느 쪽으로 얼마나 움직일지도
            try:
                b = self.aligner().boxes()
                if b:
                    return b
            except Exception:  # noqa: BLE001
                pass
        return [{"pts": [[0.005, 0.01], [0.995, 0.01], [0.995, 0.99], [0.005, 0.99]], "col": "#f0514a", "w": 5,
                 "label": c["text"]}] if c.get("warn") else []

    def overlay(self):
        """비전 녹화(line_hmi/vision_rec.py)가 영상에 그릴 것 한 번에: 두 카메라 네모 + 보정 값 + 판정"""
        v2 = getattr(self.m, "vision2", None)
        s = self.state()
        return {"ok": True, "boxes": [self.boxes(self.m.vision), self.boxes(v2) + self.warn_boxes(False)], "guide": self.guide(v2) if v2 is not None else None,
                "last": s["last"], "judging": s["judging"], "check": s["check"]}

    def live(self, work=False):
        v = getattr(self.m, "vision2", None) if work else self.m.vision
        from . import vision as V
        if v is None or not V.HAVE_CV:
            return None
        f, _ = v.cam.frame()
        if f is None:
            return None
        img = V.correct(V.crop(f, v.cfg), v.cfg)
        w = 800
        if img.shape[1] > w:
            img = V.cv2.resize(img, (w, int(img.shape[0] * w / img.shape[1])), interpolation=V.cv2.INTER_AREA)
        ok, b = V.cv2.imencode(".jpg", img, [V.cv2.IMWRITE_JPEG_QUALITY, 70])
        return b.tobytes() if ok else None

    def last(self):
        d = os.path.join(self.m.vision.dir, "results")
        r = recent_results(d, 1)
        if not r:
            return None
        try:
            with open(os.path.join(d, r[0]["file"]), "rb") as f:
                return f.read()
        except OSError:
            return None

    def state(self):
        v = self.m.vision
        last = v.last or {}
        checks = {}
        for rid, c in getattr(self.m.k2, "ch", {}).items():
            try:
                k2 = self.m.robots[rid].cfg.k2
                if getattr(k2, "check_enabled", False):
                    checks[rid] = dict(c.chk.snapshot(), mode=getattr(k2, "check_mode", ""))
            except Exception:
                pass
        return {"ok": True, "judge": True, "judging": self.judging, "camera": v.cam.running, "error": v.cam.error, "fps": round(v.cam.fps, 1),
                "camera2": bool(getattr(getattr(self.m, "vision2", None), "cam", None) and self.m.vision2.cam.running), "live2": True,
                "last": {k: last.get(k) for k in ("result", "text", "msg", "time", "source")} if last else None,
                "cam_move": self.cam_move(), "check": checks, "recent": recent_results(os.path.join(v.dir, "results"))}

    def judge_once(self, who=""):
        """HMI [비전 검사]: 사진 1장 찍어 판정만 (결과는 판정 사진 폴더·state.json 으로만, PLC 로 안 보냄)"""
        for c in self.state().get("check", {}).values():
            if c.get("state", "IDLE") not in ("IDLE", "OFF", "", None):
                return 409, "CHECK 진행 중 · 검사가 끝난 뒤 다시 누르세요"
        with self._jl:
            if self.judging:
                return 409, "이미 검사 중"
            self.judging = True

        def run():
            try:
                self.m.vision.judge("HMI 시험" + (f" {who}" if who else ""))
            except Exception as e:  # noqa: BLE001
                LOG.warn("VISION", f"HMI 시험 판정 실패: {e}")
            finally:
                self.judging = False
        threading.Thread(target=run, daemon=True, name="vision_hmi_judge").start()
        LOG.info("VISION", f"HMI [비전 검사] 요청 {who}")
        return 202, "검사 시작"

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, ctype, body, extra=None):
                self.send_response(code)
                for k, x in (extra or {}).items():
                    self.send_header(k, x)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                p = self.path.split("?")[0]
                if p != "/vision/judge":
                    return self._send(404, "text/plain", b"")
                try:
                    code, msg = outer.judge_once(self.headers.get("X-From", ""))
                except Exception as e:  # noqa: BLE001
                    code, msg = 500, str(e)
                self._send(code, "application/json; charset=utf-8",
                           json.dumps({"ok": code == 202, "msg": msg}, ensure_ascii=False).encode())

            def do_GET(self):
                p, _, qs = self.path.partition("?")
                try:
                    if p in ("/vision/live.jpg", "/vision/live2.jpg", "/vision/last.jpg"):
                        b = outer.last() if p.endswith("last.jpg") else outer.live(p.endswith("live2.jpg"))
                        if b is None:
                            return self._send(404, "text/plain; charset=utf-8", "없음".encode())
                        return self._send(200, "image/jpeg", b)
                    if p == "/vision/frame.jpg":      # pywebview 다리로 사진을 넘기면 화면 메모리에 쌓여서 (12/22) 여기로 바로 줌
                        v = getattr(outer.m, "vision2", None) if "cam=2" in qs else outer.m.vision
                        if v is None:
                            return self._send(404, "text/plain", b"")
                        r = v.frame_jpg()
                        b = base64.b64decode(r.pop("img", "") or "")
                        outer.meta["cam=2" in qs] = dict(r, has_img=bool(b))
                        return self._send(200 if b else 204, "image/jpeg", b, {
                            "X-Frame": json.dumps(r), "Access-Control-Expose-Headers": "X-Frame"})
                    if p == "/vision/frame.json":
                        r = outer.meta.get("cam=2" in qs)
                        return self._send(200 if r else 404, "application/json; charset=utf-8", json.dumps(r).encode())
                    if p == "/vision/align":
                        from .cam_align import PAGE
                        return self._send(200, "text/html; charset=utf-8", PAGE.encode())
                    if p == "/vision/align.json":
                        return self._send(200, "application/json; charset=utf-8", outer.aligner().json())
                    if p == "/vision/align_ref.jpg":
                        b = outer.aligner().ref_jpg()
                        return self._send(200 if b else 404, "image/jpeg", b)
                    if p == "/vision/boxes.json":
                        v = getattr(outer.m, "vision2", None) if "cam=2" in qs else outer.m.vision
                        return self._send(200, "application/json; charset=utf-8",
                                          json.dumps({"ok": True, "boxes": outer.boxes(v) + (outer.warn_boxes() if "cam=2" in qs else [])}, ensure_ascii=False).encode())
                    if p == "/vision/overlay.json":
                        return self._send(200, "application/json; charset=utf-8",
                                          json.dumps(outer.overlay(), ensure_ascii=False, default=str).encode())
                    if p == "/vision/state.json":
                        return self._send(200, "application/json; charset=utf-8",
                                          json.dumps(outer.state(), ensure_ascii=False, default=str).encode())
                    self._send(404, "text/plain", b"")
                except Exception as e:
                    try:
                        self._send(500, "text/plain; charset=utf-8", str(e).encode())
                    except Exception:
                        pass

        return H
