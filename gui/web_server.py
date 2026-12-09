"""
--web 모드: pywebview 없이 브라우저로 같은 UI 사용 (원격 점검/디버깅용)
POST /api/<method>  body = JSON 배열(인자)
※ 로봇을 움직일 수 있는 서버이므로 기본 127.0.0.1 에서만 열림
"""
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")


def serve(api, host="127.0.0.1", port=8765):
    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=WEB_DIR, **k)

        def log_message(self, *a):
            pass

        def do_POST(self):
            name = self.path.rsplit("/", 1)[-1]
            n = int(self.headers.get("Content-Length", 0))
            try:
                args = json.loads(self.rfile.read(n) or b"[]")
                fn = getattr(api, name, None)
                if name.startswith("_") or not callable(fn):
                    res = {"ok": False, "msg": f"unknown api {name}"}
                else:
                    res = fn(*args)
            except Exception as e:
                res = {"ok": False, "msg": str(e)}
            body = json.dumps(res, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer((host, port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
