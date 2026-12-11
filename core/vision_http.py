"""
비전 화면을 다른 화면(ST2 웹 HMI·통합 HMI)에 보여 주는 작은 HTTP 서버 (읽기 전용)

    127.0.0.1:8103 에서만 받음. 다른 PC 는 통합 HMI 서버(line_hmi, 8100)가 /vision/* 로 중계.
    GET /vision/live.jpg    지금 카메라 화면 (카메라가 켜져 있을 때만. 여기서 카메라를 켜지 않음)
    GET /vision/last.jpg    마지막 판정 사진 (판정 표시 그려진 것)
    GET /vision/state.json  마지막 판정, CHECK 채널 상태, 최근 판정 10개
"""
from __future__ import annotations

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
    def live(self):
        v = self.m.vision
        from . import vision as V
        if not V.HAVE_CV:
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
        return {"ok": True, "camera": v.cam.running, "error": v.cam.error, "fps": round(v.cam.fps, 1),
                "last": {k: last.get(k) for k in ("result", "text", "msg", "time", "source")} if last else None,
                "check": checks, "recent": recent_results(os.path.join(v.dir, "results"))}

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, ctype, body):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                p = self.path.split("?")[0]
                try:
                    if p in ("/vision/live.jpg", "/vision/last.jpg"):
                        b = outer.live() if p.endswith("live.jpg") else outer.last()
                        if b is None:
                            return self._send(404, "text/plain; charset=utf-8", "없음".encode())
                        return self._send(200, "image/jpeg", b)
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
