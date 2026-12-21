"""
작업 카메라 맞추기 화면 열기 (작업카메라_맞추기.bat). 화면은 core/cam_align.py
Studio 가 /vision/align 을 내주면 그것을 열고, 옛 Studio 면 여기서 직접 띄움(127.0.0.1:8111, 이 PC 에서만)
"""
import json, os, sys, threading, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cv2, numpy as np
from core import vision as V
from core.cam_align import PAGE, Aligner

ST, D = "http://127.0.0.1:8103/vision/", os.path.join(ROOT, "vision_work")
R = {"mt": None, "jpg": b""}


def source():
    mt = [os.path.getmtime(os.path.join(D, x)) for x in ("reference.png", "vision.json")]
    if mt != R["mt"]:
        with open(os.path.join(D, "vision.json"), encoding="utf-8") as f:
            c = V.norm_cfg(json.load(f))
        R.update(ref=V._read_img(os.path.join(D, "reference.png")), rois=[r["rect"] for r in c["rois"]],
                 ppm=float((c.get("guide_cal") or {}).get("px_per_mm") or 4.87), mt=mt)
    b = urllib.request.urlopen(ST + "live2.jpg", timeout=2).read()
    R["jpg"] = b
    return cv2.resize(cv2.imdecode(np.frombuffer(b, np.uint8), 1), R["ref"].shape[1::-1]), R["ref"], R["rois"], R["ppm"]


A = Aligner(source)


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        p = self.path.split("?")[0].replace("/vision/", "/")
        c, b = {"/": ("text/html; charset=utf-8", PAGE.encode), "/align": ("text/html; charset=utf-8", PAGE.encode), "/align.json": ("application/json", A.json),
                "/live2.jpg": ("image/jpeg", lambda: R["jpg"]), "/align_ref.jpg": ("image/jpeg", A.ref_jpg)}.get(p, ("", bytes))
        b = b()
        if not b:
            return self.send_error(404)
        self.send_response(200); self.send_header("Content-Type", c); self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a):
        pass


class Srv(ThreadingHTTPServer):
    allow_reuse_address = False        # 윈도우: 두 번 켜지지 않게


if __name__ == "__main__":
    show = "--no-open" not in sys.argv
    try:
        urllib.request.urlopen(ST + "align", timeout=2).read()
        if show:
            webbrowser.open(ST + "align")
        sys.exit()
    except OSError:
        pass
    try:
        srv = Srv(("127.0.0.1", 8111), H)
    except OSError:
        srv = None                      # 이미 켜져 있음 → 화면만 엶
    if show:
        webbrowser.open("http://127.0.0.1:8111/vision/align")
    if srv:
        srv.serve_forever()
