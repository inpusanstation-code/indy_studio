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
import re
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def _self_ip():
    """이 PC(Studio PC)의 192.168.3.x 주소. 공유기 DHCP 로 IP 가 바뀔 수 있어(12/16 .42 → .240) 실행할 때 확인."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.3.1", 9))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


SELF_IP = _self_ip()
CFG = json.loads(open(os.environ.get("LINE_HMI_CFG") or os.path.join(HERE, "line_hmi.json"), encoding="utf-8").read()
                 .replace("http://SELF:", "http://%s:" % SELF_IP))  # SELF = 이 PC (IP 바뀌어도 자동)
STATIC = os.path.join(HERE, "static")
sys.path.insert(0, HERE)
from st1_plc import St1Plc  # noqa: E402
import scenario_runner as SR  # noqa: E402
ST1 = None  # main()에서 켬
RUN = None  # 시나리오 실행기, main()에서 켬
WEB = None  # 브라우저에서 시나리오 쓰기·실행
STUDIO = None
SYNC = None   # ST2 녹화 → 팀장 PC 공유 동기화 (rec_sync.py)
REC = None    # 비전 녹화 (vision_rec.py), main()에서 켬
from line_log import LogHub, StudioTail  # noqa: E402
LOG = LogHub()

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


ACTIVE = {}          # 역 → 지금 쓰는 주소 (bases 가 있는 역: 응답하는 PC 로 자동 전환)


def _set_base(s, base):
    """bases 가 있는 역의 주소를 base 로 바꿈: 패널 url·state, 시나리오 실행기 주소까지"""
    if ACTIVE.get(s["key"]) == base:
        return
    old = ACTIVE.get(s["key"])
    ACTIVE[s["key"]] = base
    s["url"] = base + s.get("url_path", "")
    s["state"] = base + s.get("state_path", "")
    for urls in (getattr(WEB, "live_line", None) and WEB.live_line.urls, _SCN_URLS):
        if isinstance(urls, dict) and s["key"] in urls:
            urls[s["key"]] = base
    if old:
        LOG.add(s["key"], "통합 서버", "%s 주소 바뀜: %s → %s" % (s.get("name", s["key"]), old, base), level="warn")


ST3_ALTS_LIST = []      # 시나리오 실행기와 같이 쓰는 st3_alts 목록 (제자리에서 바꿈)


def apply_st3_pick():
    """ST3 HMI 에서 고른 Gateway(.41 / .181 / .42 / 자동)를 통합 HMI·시나리오·화면에 적용"""
    try:
        import st3_gw_ctl
        new = st3_gw_ctl.bases_for()
    except Exception as e:  # noqa: BLE001
        print("st3 선택 읽기 실패", e)
        return
    s = next((x for x in CFG["stations"] if x["key"] == "st3" and x.get("bases")), None)
    if not s:
        return
    s["bases"] = list(new)
    ST3_ALTS_LIST[:] = new
    if ACTIVE.get("st3") not in new:
        _set_base(s, new[0])


def _get_station(s):
    """state 읽기. bases 가 있으면 지금 주소 → 안 되면 다른 주소 순서로. 30초마다 맨 앞(우선) 주소로 돌아갈 수 있는지 봄"""
    bases = s.get("bases") or []
    if not bases:
        return _get(s["state"])
    cur = ACTIVE.get(s["key"]) or bases[0]
    order = [cur] + [b for b in bases if b != cur]
    if cur != bases[0] and time.time() - s.get("_pref_t", 0) > 30:
        s["_pref_t"] = time.time()
        order = [bases[0]] + [b for b in order if b != bases[0]]
    err, spare = None, None
    for b in order:
        try:
            j = _get(b + s.get("state_path", ""))
        except Exception as e:  # noqa: BLE001
            err = err or e
            continue
        if _holding(j):                       # 그 PC에서 Gateway가 PLC·로봇을 실제로 잡고 있음
            _set_base(s, b)
            return j
        spare = spare or (b, j)               # 응답은 하지만 아무것도 못 잡음 → 다른 곳이 없을 때만 씀
    if spare:
        _set_base(s, spare[0])
        return spare[1]
    raise err


def _holding(j):
    """ST3 Gateway 상태: 주 PLC·엘리베이터 PLC·로봇 중 하나라도 실제로 붙어 있나"""
    if not isinstance(j, dict) or "main" not in j:
        return True                           # ST3 Gateway 형식이 아니면 응답만으로 판단
    return bool((j.get("main") or {}).get("ok") or (j.get("elev") or {}).get("ok")
                or (j.get("robot") or {}).get("connected"))


# /st3 화면은 static/st3.html (12/21 파일로 옮김: 고치면 서버를 다시 안 켜도 반영)

_SCN_URLS = {}


def _fresh(key, max_age=15.0):
    """마지막으로 읽은 역 상태. 오래 못 읽었으면 None (옛 단계로 녹화가 켜져 있지 않게)"""
    r = _raw.get(key) or {}
    return r.get("data") if time.time() - r.get("t", 0) < max_age else None


def poller():
    pick_t = time.time()
    while True:
        if time.time() - pick_t > 15:      # 켜져 있는 동안 PC IP(Studio·ST3)가 바뀌면 Gateway 주소 목록을 지금 IP 로 (12/21)
            pick_t = time.time()
            apply_st3_pick()
        for s in CFG["stations"]:
            if not s.get("state") and not s.get("bases"):
                continue
            t0 = time.time()
            try:
                j = _get_station(s)
                fn = PARSE.get(s["key"])
                info = fn(j) if fn else {}
                info.update(ok=True, err="", ms=int((time.time() - t0) * 1000))
                if s.get("bases"):
                    info["base"] = ACTIVE.get(s["key"], "")
                    if s["key"] == "st3":
                        try:
                            import st3_gw_ctl
                            info["base_name"] = st3_gw_ctl.name_of(info["base"])
                        except Exception:  # noqa: BLE001
                            pass
                with _lock:
                    _raw[s["key"]] = {"ok": True, "t": time.time(), "data": j}
                LOG.from_raw(s["key"], j)
            except Exception as e:  # 연결 실패도 그대로 보여 준다
                info = {"ok": False, "err": str(e)[:120], "status": "연결 안 됨", "color": "#7f8c8d",
                        "step": "", "detail": "", "alarm": ""}
            info["at"] = time.strftime("%H:%M:%S")
            info["t"] = time.time()
            with _lock:
                _summary[s["key"]] = info
            LOG.from_summary(s["key"], info)
        if ST1 and ST1.enabled:
            st = ST1.status()
            if st["ok"] and "M720" in st["values"]:
                LOG.change("st1", "mode", st["values"]["M720"], "운전 모드: " + ("자동 (MAIN 명령, M720 켜짐)" if st["values"]["M720"] else "수동 (현장·HMI, M720 꺼짐)"))
            LOG.change("st1", "plc10", st["ok"], "PLC10 버튼 연결 " + ("됨 (%s)" % st["plc"] if st["ok"] else "끊김: " + st["err"]),
                       "info" if st["ok"] else "warn")
        try:
            STUDIO.poll()
        except Exception:  # noqa: BLE001  Studio 로그를 못 읽어도 나머지는 계속
            pass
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

    def _vision(self, p):
        """/vision/live.jpg·last.jpg·state.json: Studio(127.0.0.1:8103)에 물어봄.
        Studio 가 꺼졌거나 옛 버전이면 last.jpg·state.json 은 판정 사진 폴더에서 직접"""
        code, body, ctype = 502, "Studio 비전 응답 없음".encode("utf-8"), "text/plain; charset=utf-8"
        try:
            with urllib.request.urlopen(CFG.get("vision_url", "http://127.0.0.1:8103") + self.path, timeout=2.5) as r:
                code, body, ctype = r.status, r.read(), r.headers.get("Content-Type", "application/octet-stream")
        except urllib.error.HTTPError as e:
            code, body = e.code, e.read() or body
        except Exception:  # noqa: BLE001
            pass
        if code != 200 and p in ("/vision/last.jpg", "/vision/state.json"):
            d = next((x for x in (os.path.join(HERE, CFG.get("vision_dir", "../vision_data"), "results"),
                                  os.path.join(HERE, "../indy_studio/vision_data/results")) if os.path.isdir(x)), "")
            names = sorted((x for x in os.listdir(d) if x.endswith(".jpg")), reverse=True)[:10] if d else []
            if p == "/vision/last.jpg" and names:
                with open(os.path.join(d, names[0]), "rb") as fh:
                    code, body, ctype = 200, fh.read(), "image/jpeg"
            elif p == "/vision/state.json":
                rec = [{"file": x, "time": "%s:%s:%s" % (x[9:11], x[11:13], x[13:15]), "result": x[:-4].split("_")[-1]}
                       for x in names]
                code, ctype = 200, "application/json; charset=utf-8"
                body = json.dumps({"ok": True, "studio": False, "camera": False, "last": None, "check": {},
                                   "recent": rec}, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/config":
            pub = [{k: s.get(k, "") for k in ("key", "name", "url", "w", "h", "overview")} for s in CFG["stations"]]
            for s, q in zip(CFG["stations"], pub):
                if s.get("bases"):
                    q.update(url="/go/" + s["key"], bases=s["bases"], base=ACTIVE.get(s["key"], ""))
            return self._send(200, json.dumps(pub, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/summary":
            with _lock:
                out = dict(_summary)
            now = time.time()
            for v in out.values():
                v["age_s"] = round(now - v.get("t", now), 1)
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/logs":
            q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            st = set(q["st"][0].split(",")) if q.get("st") and q["st"][0] else None
            r = LOG.query(int((q.get("after") or ["0"])[0] or 0), st, int((q.get("limit") or ["500"])[0] or 500))
            return self._send(200, json.dumps(r, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/st1/plc":
            st = ST1.status() if ST1 else {"enabled": False, "ok": False, "err": "없음", "values": {}}
            return self._send(200, json.dumps(st, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/scn":
            out = {"list": SR.list_scenarios(), "status": WEB.status() if WEB else {"state": "off"},
                   "urls": WEB.live_line.urls if WEB else {}, "key_needed": bool(WEB and WEB.key), "ai": _ai_providers()}
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/scn/ai/helper":      # 각자 PC에서 돌리는 AI 도우미 (이 서버 주소를 기본값으로 넣어서 줌)
            try:
                with open(os.path.join(HERE, "ai_helper.py"), encoding="utf-8") as fh:
                    src = fh.read()
            except OSError:
                return self._send(404, "ai_helper.py 없음".encode("utf-8"), "text/plain; charset=utf-8")
            host = self.headers.get("Host") or ""
            if host and not host.startswith(("127.", "localhost")):
                src = re.sub(r'HMI = "http://[\d.]+:8100"', lambda m: 'HMI = "http://%s"' % host.replace('"', ""), src, count=1)
            data = src.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/x-python; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=k2_ai_helper.py")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if p == "/api/scn/ai/status":
            try:
                import scenario_ai
                out = scenario_ai.status(refresh="refresh" in self.path)
            except Exception as e:  # noqa: BLE001
                out = {"error": str(e)}
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/scn/guide":
            try:
                with open(os.path.join(SR.SCN_DIR, "시나리오_작성_가이드.md"), "rb") as fh:
                    return self._send(200, fh.read(), "text/plain; charset=utf-8")
            except OSError:
                return self._send(404, "가이드 파일 없음".encode("utf-8"), "text/plain; charset=utf-8")
        if p == "/api/scn/file":
            import urllib.parse as _up
            q = _up.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            try:
                out = {"ok": True, "code": SR.read_scenario((q.get("name") or [""])[0])}
            except SR.Refused as e:
                out = {"ok": False, "msg": str(e)}
            return self._send(200, json.dumps(out, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
        if p == "/api/st3gw":             # ST3 Gateway 선택 상태 (.41·.181 상태, .42 대기 모드)
            import st3_gw_ctl
            return self._send(200, json.dumps(st3_gw_ctl.status(), ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        if p in ("/st3", "/st3/"):         # ST3 HMI PC(.43) 키오스크용: 지금 Gateway 를 잡고 있는 PC 의 패널을 따라감
            with open(os.path.join(STATIC, "st3.html"), encoding="utf-8") as fh:
                page = fh.read().replace("http://SELF:", "http://%s:" % _self_ip())   # 켜진 뒤 IP 가 바뀌어도 지금 주소
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if p.startswith("/go/"):           # 주소가 바뀌는 역 화면: 지금 응답하는 PC 로 보냄
            s = next((x for x in CFG["stations"] if x["key"] == p[4:]), None)
            if not s or not s.get("url"):
                return self._send(404, "없음".encode("utf-8"), "text/plain; charset=utf-8")
            self.send_response(302)
            self.send_header("Location", s["url"])
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if p.startswith("/vision/"):       # Studio 비전 화면 중계 (ST2 웹 HMI 의 [비전] 칸)
            return self._vision(p)
        if p.startswith("/st3v/") or p.startswith("/rec/") or p == "/rec":   # 12/21 ST3 비전 지금 화면·비전 녹화
            return self._rec_get(p)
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
              "css": "text/css; charset=utf-8", "json": "application/json; charset=utf-8", "png": "image/png", "jpg": "image/jpeg", "woff2": "font/woff2"}.get(f.rsplit(".", 1)[-1], "application/octet-stream")
        with open(f, "rb") as fh:
            return self._send(200, fh.read(), ct)


    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _rec_get(self, p):
        """ST3 비전 지금 화면(/st3v/live.mjpg·live.jpg), 녹화 상태·목록·파일·화면(/rec/)"""
        q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        if REC is None:
            return self._json(503, {"ok": False, "msg": "녹화 기능 꺼짐"})
        if p == "/st3v/live.jpg":
            REC.st3.want()
            j = REC.st3.jpeg if REC.st3.t and time.time() - REC.st3.t < 10 else None
            if j is None:
                REC.st3.wait_next(REC.st3.seq, 3.0)
                j = REC.st3.jpeg
            if not j:
                return self._send(503, (REC.st3.err or "화면 없음").encode("utf-8"), "text/plain; charset=utf-8")
            return self._send(200, j, "image/jpeg")
        if p == "/st3v/live.mjpg":        # img 태그에 그대로 넣으면 움직이는 화면. 창을 닫으면 끊김
            w = int((q.get("w") or ["0"])[0] or 0)
            fps = min(10.0, float((q.get("fps") or ["8"])[0] or 8))
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frm")
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            import vision_rec as VR
            seq, last = -1, 0.0
            try:
                while True:
                    REC.st3.want()
                    seq, j = REC.st3.wait_next(seq, 2.0)
                    if not j:
                        continue
                    if time.time() - last < 1.0 / fps - 0.01:
                        continue
                    last = time.time()
                    if w and VR.cv2 is not None:
                        img = VR.cv2.imdecode(VR.np.frombuffer(j, VR.np.uint8), VR.cv2.IMREAD_COLOR)
                        if img is not None and img.shape[1] > w:
                            img = VR.cv2.resize(img, (w, int(img.shape[0] * w / img.shape[1])), interpolation=VR.cv2.INTER_AREA)
                            j = VR.cv2.imencode(".jpg", img, [VR.cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()
                    self.wfile.write(b"--frm\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(j) + j + b"\r\n")
                    self.wfile.flush()
            except (OSError, ConnectionError):
                return
        if p == "/rec/state":
            return self._json(200, REC.state())
        if p == "/rec/list":
            st = (q.get("st") or ["st3"])[0]
            return self._json(200, {"items": REC.listing(st) if st in ("st2", "st3") else [],
                                    "base": "http://%s:%d" % (_self_ip(), self.server.server_address[1])})   # base = 공유 링크용 지금 IP
        if p == "/rec/sync":
            return self._json(200, {"sync": SYNC.state() if SYNC else None})
        if p == "/rec/trash":
            st = (q.get("st") or ["st3"])[0]
            return self._json(200, {"trash": REC.trash(st) if st in ("st2", "st3") else []})
        if p.startswith("/rec/file/"):
            f = REC.file_path(p[len("/rec/file/"):])
            if not f:
                return self._send(404, b"not found", "text/plain")
            size = os.path.getsize(f)
            a, b, code = 0, size - 1, 200
            rng = self.headers.get("Range") or ""
            if rng.startswith("bytes="):
                s, _, e = rng[6:].split(",")[0].partition("-")
                try:
                    if s:
                        a, b = int(s), (int(e) if e else size - 1)
                    else:
                        a, b = max(0, size - int(e)), size - 1
                    b = min(b, size - 1)
                    code = 206
                except ValueError:
                    a, b = 0, size - 1
            self.send_response(code)
            self.send_header("Content-Type", "video/mp4" if f.endswith(".mp4") else "video/webm")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(b - a + 1))
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, size))
            if "dl=1" in self.path:
                self.send_header("Content-Disposition", "attachment; filename=\"%s\"" % urllib.parse.quote(os.path.basename(f)))
            self._cors()
            self.end_headers()
            try:
                with open(f, "rb") as fh:
                    fh.seek(a)
                    left = b - a + 1
                    while left > 0:
                        c = fh.read(min(262144, left))
                        if not c:
                            break
                        self.wfile.write(c)
                        left -= len(c)
            except (OSError, ConnectionError):
                pass
            return
        with open(os.path.join(STATIC, "rec.html"), "rb") as fh:     # /rec/ 녹화 목록·재생 화면
            return self._send(200, fh.read(), "text/html; charset=utf-8")

    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
        except ValueError:
            body = {}
        if p == "/rec/sync" and SYNC is not None:       # [동기화]: 뒤에서 한 번 돌고 진행은 GET /rec/sync
            SYNC.start()
            return self._json(200, {"sync": SYNC.state()})
        if p.startswith("/rec/") and REC is not None:   # /rec/st3/start · stop · auto {"on":true}
            if p in ("/rec/delete", "/rec/restore"):      # 녹화 지우기(휴지통) · 되살리기
                items = body.get("items") if isinstance(body, dict) else None
                if not isinstance(items, list) or not items:
                    return self._json(400, {"ok": False, "msg": "고른 녹화가 없음"})
                if p == "/rec/restore":
                    return self._json(200, {"ok": True, "restored": REC.restore(items)})
                done, bad = REC.delete(items)
                return self._json(200, {"ok": not bad, "done": done, "bad": bad})
            parts = p.strip("/").split("/")
            if len(parts) == 3:
                ok, msg = REC.command(parts[1], parts[2], body if isinstance(body, dict) else {})
                return self._json(200 if ok else 400, {"ok": ok, "msg": msg, "state": REC.state()})
        if p == "/api/st3gw":             # ST3 HMI 에서 .42 대기 Gateway 모드 바꾸기 (auto / now / off)
            import st3_gw_ctl
            if "pick" in body:
                ok, msg = st3_gw_ctl.set_pick(str(body.get("pick", "")))
                if ok:
                    apply_st3_pick()
            else:
                ok, msg = st3_gw_ctl.set_mode(str(body.get("mode", "")))
            LOG.add("st3", "Gateway 선택", "%s → %s (%s)" % (body.get("mode"), msg, self.client_address[0]), "info" if ok else "warn")
            return self._send(200 if ok else 409, json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        if p == "/vision/judge":         # ST2 HMI [비전 검사] → Studio 시험 판정 1회 (PLC 로 안 보냄)
            code, out = 502, json.dumps({"ok": False, "msg": "Studio 비전 응답 없음"}, ensure_ascii=False).encode("utf-8")
            try:
                rq = urllib.request.Request(CFG.get("vision_url", "http://127.0.0.1:8103") + "/vision/judge", data=b"{}",
                                            method="POST", headers={"X-From": self.client_address[0]})
                with urllib.request.urlopen(rq, timeout=3) as r:
                    code, out = r.status, r.read()
            except urllib.error.HTTPError as e:
                code, out = e.code, e.read() or out
            except Exception:  # noqa: BLE001
                pass
            LOG.add("st2", "비전 검사 요청", "%s (%s)" % (code, self.client_address[0]), "info" if code == 202 else "warn")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return self.wfile.write(out)
        if p == "/api/st1/press" and ST1:
            r = ST1.press(body.get("i", -1), who=self.client_address[0])
            LOG.add("st1", "통합 HMI 버튼", "%s %s (%s)" % ("보냄" if r["ok"] else "실패", r["msg"], self.client_address[0]),
                    "warn" if not r["ok"] else "info")
            return self._send(200 if r["ok"] else 409, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        if p.startswith("/api/scn/") and RUN:
            r = {"ok": True, "msg": ""}
            try:
                if p == "/api/scn/start":
                    f = os.path.basename(str(body.get("file", "")))
                    mode = str(body.get("mode") or ("nopress" if body.get("nopress") else "live"))
                    if mode not in ("live", "nopress", "fake"):
                        raise SR.Refused("모르는 실행 방식: " + mode)
                    if mode == "live" and body.get("live") is not True:
                        raise SR.Refused("실제 실행은 확인이 필요합니다")
                    WEB.start(f, mode, body.get("key"))
                    r["msg"] = {"live": "실제 라인 실행", "nopress": "누르지 않고 실행", "fake": "가짜 라인 실행"}[mode] + ": " + f
                    _scn_log("%s %s %s" % (self.client_address[0], mode, f))
                elif p == "/api/scn/save":
                    WEB.need_key(body.get("key"))
                    r["name"] = SR.save_scenario(body.get("name", ""), body.get("code", ""))
                    r["msg"] = "저장: " + r["name"]
                    _scn_log("%s 저장 %s" % (self.client_address[0], r["name"]))
                elif p == "/api/scn/ai":
                    import scenario_ai
                    _scn_log("%s AI 요청: %s" % (self.client_address[0], str(body.get("request", ""))[:200]))
                    r.update(scenario_ai.generate(body.get("request", ""), body.get("code", ""),
                                                 provider=str(body.get("provider") or "claude")))
                    r["msg"] = "%s가 썼습니다 (%d초)" % (r["provider"], r["sec"])
                elif p == "/api/scn/ai/login":
                    import scenario_ai
                    _scn_log("%s AI 로그인 창 열기: %s" % (self.client_address[0], body.get("provider")))
                    r["msg"] = scenario_ai.open_login(str(body.get("provider") or ""))
                elif p == "/api/scn/ai/prompt":
                    import scenario_ai
                    r["prompt"] = scenario_ai.build_prompt(body.get("request", ""), body.get("code", ""))
                    _scn_log("%s 내 AI용 부탁문: %s" % (self.client_address[0], str(body.get("request", ""))[:200]))
                elif p == "/api/scn/check":
                    SR.check_code("check.py", body.get("code", ""))
                    r["msg"] = "검사 통과 (문법·허용 기능)"
                elif p == "/api/scn/stop":
                    RUN.stop("통합 HMI에서 정지 (%s)" % self.client_address[0])
                    _scn_log("%s 정지" % self.client_address[0])
                elif p == "/api/scn/confirm":
                    RUN.confirm()
                    _scn_log("%s 확인" % self.client_address[0])
                else:
                    return self._send(404, b"not found", "text/plain")
            except (SR.Refused, OSError, ValueError) as e:
                r = {"ok": False, "msg": str(e)}
            return self._send(200 if r["ok"] else 409, json.dumps(r, ensure_ascii=False).encode("utf-8"),
                              "application/json; charset=utf-8")
        return self._send(404, b"not found", "text/plain")


def _ai_providers():
    try:
        import scenario_ai
        return scenario_ai.providers()
    except Exception:  # noqa: BLE001
        return {}


def _scn_log(text):
    try:
        os.makedirs(SR.LOG_DIR, exist_ok=True)
        with open(os.path.join(SR.LOG_DIR, "scenario_press.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
    except OSError:
        pass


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


def _push_studio_ip_loop():
    """Studio PC IP 가 바뀌면(공유기 DHCP) .36·.43 에 적힌 Studio 주소를 새 IP로 (tools/studio_ip/push_studio_ip.py).
    자기 IP 는 30초마다 보고, 바뀌면 바로 · 안 바뀌어도 10분마다 한 번 실행 (.36 이 재부팅돼 옛 파일이 남은 경우 대비)."""
    import socket
    import subprocess
    script = r"D:\HSJ\Project\tools\studio_ip\push_studio_ip.py"

    def own_ip():
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.168.3.1", 9))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except OSError:
            return ""

    last_ip, last_run = None, 0.0
    while os.path.exists(script):
        ip = own_ip()
        if ip != last_ip or time.time() - last_run >= 600:
            try:
                subprocess.run([sys.executable, script], capture_output=True, timeout=120,
                               creationflags=0x08000000 if os.name == "nt" else 0)
            except Exception:  # noqa: BLE001
                pass
            last_ip, last_run = ip, time.time()
        time.sleep(30)


def _st2_follow_loop():
    """ST2 HMI PC 주소가 바뀌면(.37 을 다른 PC가 차지 → HMI PC 가 DHCP 로, 12/22) MAC 으로 찾아
    통합 HMI 의 ST2 화면·상태·시나리오 주소를 새 주소로 바꾸고, Studio 주소 전달도 바로 한 번 돌림."""
    import subprocess
    sys.path.insert(0, r"D:\HSJ\Project\tools\studio_ip")
    try:
        import st2_hmi_addr as ST2
    except Exception as e:  # noqa: BLE001
        print("st2_hmi_addr 못 읽음", e)
        return
    while True:
        try:
            ip = ST2.find()
        except Exception:  # noqa: BLE001
            ip = None
        s = next((x for x in CFG["stations"] if x["key"] == "st2"), None)
        if ip and s:
            pat = re.compile(r"//192\.168\.3\.\d+(?=:8102)")
            old = pat.search(s.get("url", ""))
            if old and old.group(0) != "//" + ip:
                for k in ("url", "state"):
                    if s.get(k):
                        s[k] = pat.sub("//" + ip, s[k])
                for urls in (getattr(WEB, "live_line", None) and WEB.live_line.urls, _SCN_URLS,
                             getattr(getattr(RUN, "line", None), "urls", None)):
                    if isinstance(urls, dict) and isinstance(urls.get("st2"), str):
                        urls["st2"] = pat.sub("//" + ip, urls["st2"])
                LOG.add("st2", "통합 서버", "ST2 HMI PC 주소 바뀜: %s → %s" % (old.group(0)[2:], ip), level="warn")
                try:
                    subprocess.Popen([sys.executable, r"D:\HSJ\Project\tools\studio_ip\push_studio_ip.py"],
                                     creationflags=0x08000000 if os.name == "nt" else 0)
                except Exception:  # noqa: BLE001
                    pass
        time.sleep(30)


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
    threading.Thread(target=_push_studio_ip_loop, daemon=True).start()
    global ST1
    ST1 = St1Plc(CFG.get("st1_plc"))
    global RUN, WEB
    urls = dict((CFG.get("scenario") or {}).get("urls") or {})
    for s in CFG["stations"]:
        if s.get("bases"):
            urls.setdefault(s["key"] + "_alts", list(s["bases"]))
            if s["key"] == "st3":
                ST3_ALTS_LIST[:] = urls["st3_alts"]
                urls["st3_alts"] = ST3_ALTS_LIST
            _set_base(s, s["bases"][0])        # 처음엔 맨 앞 주소, 읽어 보고 바뀜
    _SCN_URLS.update(urls)
    apply_st3_pick()
    urls.setdefault("st1", "http://127.0.0.1:%d" % port)   # ST1 버튼은 이 서버의 PLC10 연결로
    RUN = SR.Runner(SR.Line(urls), ask=None, echo=False)
    RUN.on_log = lambda lv, text: LOG.add("line", "시나리오", text,
                                          level={"e": "alarm", "w": "warn"}.get(lv, "info"))
    WEB = SR.WebScenarios(RUN, urls, (CFG.get("scenario") or {}).get("edit_key", ""))
    global STUDIO
    d = CFG.get("studio_log_dir", "../indy_studio/logs")
    STUDIO = StudioTail(LOG, d if os.path.isabs(d) else os.path.normpath(os.path.join(HERE, d)))
    LOG.add("line", "통합 서버", "통합 HMI 서버 시작")
    threading.Thread(target=poller, daemon=True).start()
    threading.Thread(target=_st2_follow_loop, daemon=True).start()
    global REC, SYNC
    try:                                   # 12/21 ST3 비전 지금 화면 중계 + ST2·ST3 비전 검사 녹화
        import vision_rec
        rd = CFG.get("rec_dir") or ("../../vision_recordings" if os.path.basename(os.path.dirname(HERE)) == "indy_studio" else "../vision_recordings")  # = D:\HSJ\Project\vision_recordings
        REC = vision_rec.VisionRec(
            rd if os.path.isabs(rd) else os.path.normpath(os.path.join(HERE, rd)),
            st3_base_fn=lambda: ACTIVE.get("st3", ""),
            st3_state_fn=lambda: _fresh("st3"),
            st2_state_fn=lambda: (_fresh("st2") or {}).get("values"),
            vision_url=CFG.get("vision_url", "http://127.0.0.1:8103"),
            log=lambda lv, text: LOG.add("line", "비전 녹화", text, level=lv))
        import rec_sync
        SYNC = rec_sync.RecSync(REC.root, busy_file=lambda: REC.rec["st2"].file if REC.rec["st2"].on else "",
                                log=lambda lv, text: LOG.add("line", "비전 녹화", text, level=lv))
    except Exception as e:  # noqa: BLE001  녹화가 안 돼도 통합 HMI 는 그대로
        LOG.add("line", "비전 녹화", "녹화 기능 시작 실패: %s" % e, level="warn")
    srv = ThreadingHTTPServer((host, port), H)
    print("K2 통합 HMI: http://%s:%d  (끄려면 Ctrl+C)" % ("127.0.0.1" if host == "0.0.0.0" else host, port))
    srv.serve_forever()


if __name__ == "__main__":
    main()
