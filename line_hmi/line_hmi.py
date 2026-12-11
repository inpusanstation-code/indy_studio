# -*- coding: utf-8 -*-
"""K2 라인 통합 HMI (Python 3.8 이상, 표준 라이브러리만).

각 역이 이미 쓰고 있는 웹 HMI 화면을 그대로 한 창에 묶는다.
- 화면: 각 역 HMI 주소를 그대로 띄운다 (iframe). 버튼 동작·권한은 원래 HMI 규칙 그대로.
- 요약: 이 서버가 각 역 HMI의 상태 주소를 GET으로만 읽어 /api/summary 로 모은다.
  PLC에는 직접 붙지 않고, 어떤 값도 쓰지 않는다.

실행: python line_hmi.py  →  http://<이 PC IP>:8100 (다른 PC 브라우저에서도 열림, --local 이면 이 PC만)
설정: line_hmi.json (역 주소·포트)
"""
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "line_hmi.json"), encoding="utf-8"))
STATIC = os.path.join(HERE, "static")

_lock = threading.Lock()
_summary = {}
_raw = {}  # 역 HMI 상태 원본 (ST1 패널 화면이 씀)


def _get(url, timeout=1.5):
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _st1(j):
    st = j.get("st") or {}
    return {
        "status": j.get("status_name") or "",
        "color": j.get("status_color") or "",
        "step": j.get("step_name") or str(st.get("step", "")),
        "detail": j.get("cycle_text") or "",
        "alarm": j.get("reason_name") or j.get("error") or "",
    }


def _st2(j):
    v = j.get("values") or {}
    if not j.get("ok"):
        return {"status": "PLC 값 없음", "color": "#c0392b", "step": "", "detail": "", "alarm": j.get("err") or ""}
    warn = {1: "스토퍼 올림", 2: "스토퍼 내림", 3: "인수", 4: "조립 위치", 5: "검사 뒤 복귀", 6: "검사 위치 복귀", 7: "송출 이탈"}
    w = v.get("D212") or 0
    stop = bool(v.get("M3003"))
    ctrl = "ST2 현장" + (" · 연계" if v.get("M3005") else " · 단독") if v.get("M3000") else "MAIN"
    return {
        "status": "정지 요청" if stop else ("경고" if w else "동작 가능"),
        "color": "#c0392b" if stop else ("#f0c419" if w else "#27ae60"),
        "step": "단계 " + str(v.get("D210", "")),
        "detail": "제어: " + ctrl + " · PLC " + str(j.get("plc", "")),
        "alarm": ("경고 %d %s (시간 초과)" % (w, warn.get(w, ""))) if w else "",
    }


def _st3(j):
    m = j.get("main") or {}
    if j.get("estop"):
        status, color = "비상정지", "#c0392b"
    elif m.get("hold"):
        status, color = "보류", "#e67e22"
    elif m.get("running"):
        status, color = "운전 중", "#27ae60"
    elif m.get("ready"):
        status, color = "준비 완료", "#2e86c1"
    else:
        status, color = "대기", "#f0c419" if m.get("lamp_yellow") else "#7f8c8d"
    return {
        "status": status,
        "color": color,
        "step": m.get("process_name") or m.get("step_name") or "",
        "detail": ("수동" if m.get("manual_on") else "자동") + (" · PLC 오류: " + m.get("error") if m.get("error") else ""),
        "alarm": "" if m.get("ok", True) else (m.get("error") or "PLC 연결 끊김"),
    }


PARSE = {"st1": _st1, "st2": _st2, "st3": _st3}


def poller():
    while True:
        for s in CFG["stations"]:
            if not s.get("state"):
                continue
            t0 = time.time()
            try:
                j = _get(s["state"])
                fn = PARSE.get(s["key"])
                info = fn(j) if fn else {}
                info.update(ok=True, err="", ms=int((time.time() - t0) * 1000))
                with _lock:
                    _raw[s["key"]] = {"ok": True, "t": time.time(), "data": j}
            except Exception as e:  # 연결 실패도 그대로 보여 준다
                info = {"ok": False, "err": str(e)[:120], "status": "연결 안 됨", "color": "#7f8c8d",
                        "step": "", "detail": "", "alarm": ""}
            info["at"] = time.strftime("%H:%M:%S")
            info["t"] = time.time()
            with _lock:
                _summary[s["key"]] = info
        time.sleep(CFG.get("poll_s", 1.0))


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/config":
            pub = [{k: s.get(k, "") for k in ("key", "name", "url", "w", "h", "overview")} for s in CFG["stations"]]
            return self._send(200, json.dumps(pub, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/summary":
            with _lock:
                out = dict(_summary)
            now = time.time()
            for v in out.values():
                v["age_s"] = round(now - v.get("t", now), 1)
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p.startswith("/api/raw/"):
            with _lock:
                r = dict(_raw.get(p[9:]) or {"ok": False, "t": 0, "data": {}})
                cur = _summary.get(p[9:]) or {}
            r["ok"] = bool(cur.get("ok")) and r.get("ok", False)
            r["err"] = cur.get("err", "")
            r["age_s"] = round(time.time() - r.get("t", 0), 1) if r.get("t") else None
            return self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        name = "index.html" if p in ("/", "") else p.lstrip("/")
        if name.endswith("/"):
            name += "index.html"
        f = os.path.normpath(os.path.join(STATIC, name))
        if not f.startswith(STATIC) or not os.path.isfile(f):
            return self._send(404, b"not found", "text/plain")
        ct = {"html": "text/html; charset=utf-8", "js": "application/javascript; charset=utf-8",
              "css": "text/css; charset=utf-8", "json": "application/json; charset=utf-8", "png": "image/png", "jpg": "image/jpeg"}.get(f.rsplit(".", 1)[-1], "application/octet-stream")
        with open(f, "rb") as fh:
            return self._send(200, fh.read(), ct)


def _watch_parent(pid):
    """Studio가 켠 서버: Studio가 꺼지면 같이 끈다 (Windows)"""
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not h:
            return
        k.WaitForSingleObject(h, 0xFFFFFFFF)
    except Exception:
        return
    os._exit(0)


def main():
    host = CFG.get("host", "127.0.0.1")
    port = int(CFG.get("port", 8100))
    if "--lan" in sys.argv:
        host = "0.0.0.0"
    if "--local" in sys.argv:
        host = "127.0.0.1"
    if "--parent-pid" in sys.argv:
        pid = int(sys.argv[sys.argv.index("--parent-pid") + 1])
        threading.Thread(target=_watch_parent, args=(pid,), daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    srv = ThreadingHTTPServer((host, port), H)
    print("K2 통합 HMI: http://%s:%d  (끄려면 Ctrl+C)" % ("127.0.0.1" if host == "0.0.0.0" else host, port))
    srv.serve_forever()


if __name__ == "__main__":
    main()
