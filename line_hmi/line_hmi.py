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


ST3_FOLLOW_SRC = r'''<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>ST3 패널</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>html,body{margin:0;height:100%;overflow:hidden;background:#111;font-family:sans-serif}iframe{border:0;width:100%;height:100%;display:block}
#tag{z-index:5;position:fixed;left:384px;top:46px;font-size:11px;color:rgba(220,232,240,.38);padding:2px 6px;cursor:pointer;white-space:nowrap}
#pn{z-index:6;position:fixed;left:380px;top:66px;width:440px;background:#1d2a33;color:#e8eef2;border:1px solid #4a6170;border-radius:10px;padding:14px;box-shadow:0 6px 24px rgba(0,0,0,.5);display:none}
#pn h3{margin:0 0 10px;font-size:18px}#pn table{width:100%;border-collapse:collapse;font-size:15px}#pn td{padding:6px 4px;border-bottom:1px solid #33454f}
.dot{display:inline-block;width:12px;height:12px;border-radius:6px;margin-right:6px;vertical-align:middle}
.bt{font-size:16px;padding:10px 12px;margin:8px 6px 0 0;border:0;border-radius:8px;color:#fff;cursor:pointer}
.bt:disabled{opacity:.4}.pk{background:#3a4f5c}.pk.on{background:#2d6da3;outline:2px solid #9fd0ff}#msg{margin-top:10px;font-size:14px;min-height:18px;color:#ffd479}.sub{font-size:12px;color:#9ab}</style></head>
<body><iframe id="f"></iframe>
<div id="nogw" style="display:none;position:fixed;left:0;top:0;right:0;bottom:0;background:#14202a;color:#e8eef2;padding:120px 40px 0;font-size:22px">
<div id="nogw-t" style="font-size:28px;font-weight:700;margin-bottom:14px">ST3 Gateway가 응답하지 않습니다</div>
<div>그 PC에서 Gateway가 켜져 있는지 확인하거나, 위 선택 창에서 다른 Gateway([.42] 또는 [자동])를 고르세요.<br>Gateway가 다시 응답하면 화면이 자동으로 돌아옵니다.</div></div><div id="tag">ST3 Gateway 찾는 중…</div>
<div id="pn"><h3>ST3 Gateway 선택</h3><table id="tb"></table>
<div class="sub" id="md"></div>
<div><button class="bt pk" data-p="auto">자동 (.41→.181→.42)</button>
<button class="bt pk" data-p="http://192.168.3.41:8080">.41</button>
<button class="bt pk" data-p="http://192.168.3.181:8080">.181</button>
<button class="bt pk" data-p="http://SELF:8080">Studio PC</button>
<button class="bt" style="background:#5f7581" id="cl">닫기</button></div>
<div id="msg"></div><div class="sub">.41·.181은 여기서 켜고 끌 수 없습니다. 고르면 화면이 그쪽을 보고 .42는 내려갑니다.</div></div>
<script>
// ST3 Gateway 가 지금 있는 PC(.41 → .181 → .42 순, PLC·로봇을 잡고 있는 곳)의 /panel 을 띄우고, 바뀌면 따라감
var cur = "", f = document.getElementById("f"), tag = document.getElementById("tag"), pn = document.getElementById("pn");
function $(i){return document.getElementById(i)}
function req(m, u, body, cb){ var x = new XMLHttpRequest(); x.open(m, u); x.timeout = 15000;
  x.onload = function(){ try { cb(JSON.parse(x.responseText)) } catch(e){} };
  x.onerror = x.ontimeout = function(){ cb(null) };
  if (body) { x.setRequestHeader("Content-Type","application/json"); x.send(JSON.stringify(body)) } else x.send() }
var down = false;
function poll(){
  // 고른 Gateway 가 응답할 때만 그 패널을 띄움. 응답 없으면 빈 화면(시간 초과) 대신 안내 + 선택 창
  req("GET", "/api/summary?t=" + Date.now(), null, function(d){
    if (!d || !d.st3) return;
    var st = d.st3, b = st.base, ok = st.ok && (st.age_s == null || st.age_s < 10);
    tag.textContent = "Gateway " + (b || "?").replace("http://", "") + (ok ? "" : " (응답 없음)") + " ▾";
    if (!ok) {
      if (!down) { down = true; cur = ""; f.src = "about:blank"; $("nogw").style.display = "block";
                   pn.style.display = "block"; show(); }
      $("nogw-t").textContent = "ST3 Gateway " + (b || "").replace("http://", "") + " 이(가) 응답하지 않습니다";
      return;
    }
    if (down) { down = false; $("nogw").style.display = "none"; }
    if (b && b != cur) { cur = b; f.src = b + "/panel"; }
  });
}
var MODE = {auto:"자동 (.41 → .181 → .42)", now:".42 켜는 중", off:".42 쓰지 않음"};
function show(){
  req("GET", "/api/st3gw?t=" + Date.now(), null, function(s){
    if (!s) { $("msg").textContent = "통합 HMI 응답 없음"; return; }
    var h = "";
    s.gateways.forEach(function(g){
      var col = g.holding ? "#2ecc71" : (g.answer ? "#e0a030" : "#6b7b85");
      var txt = g.holding ? ("잡고 있음" + (g.plc ? " · PLC" : "") + (g.robot ? " · 로봇" : "")) : (g.answer ? "켜짐 · 장비 연결 없음" : "꺼짐");
      if (g.busy) txt += " · " + g.busy;
      var on = cur && g.base == cur ? " ◀ 화면" : "";
      h += "<tr><td><span class='dot' style='background:" + col + "'></span>" + g.label + "</td><td>" + txt + on + "</td></tr>";
    });
    $("tb").innerHTML = h;
    var pl = s.pick == "auto" ? "자동 (.41 → .181 → .42)" : s.pick.replace("http://", "").replace(":8080", "");
    $("md").textContent = "지금 선택: " + pl + (s.standby_running ? "" : " · .42 대기 실행기 꺼짐");
    Array.prototype.forEach.call(document.querySelectorAll(".pk"), function(b){ b.className = "bt pk" + (b.getAttribute("data-p") == s.pick ? " on" : ""); });
  });
}
tag.onclick = function(){ pn.style.display = pn.style.display == "block" ? "none" : "block"; $("msg").textContent = ""; show(); };
$("cl").onclick = function(){ pn.style.display = "none"; };
var ASK = {"auto":"자동으로 바꿀까요?\n.41 → .181 → .42 순서로, PLC·로봇을 잡고 있는 Gateway를 따라갑니다. .42는 .41·.181이 20초 넘게 없을 때만 켜집니다.",
  "http://192.168.3.41:8080":".41 Gateway로 바꿀까요?\n.42가 켜져 있으면 쓰던 비트를 끄고 내려갑니다. .41은 여기서 켤 수 없으니, .41에서 Gateway가 돌고 있어야 합니다.",
  "http://192.168.3.181:8080":".181 Gateway로 바꿀까요?\n.42가 켜져 있으면 쓰던 비트를 끄고 내려갑니다. .181은 여기서 켤 수 없으니, .181에서 Gateway가 돌고 있어야 합니다.",
  "http://SELF:8080":"Studio PC(대기) Gateway로 바꿀까요?\n.41·.181이 장비를 잡고 있으면 켜지지 않습니다. 켜지면 PLC40·50과 로봇 3을 .42가 맡습니다."};
Array.prototype.forEach.call(document.querySelectorAll(".pk"), function(b){
  b.onclick = function(){
    var m = b.getAttribute("data-p");
    if (!confirm(ASK[m])) return;
    $("msg").textContent = "보내는 중…";
    req("POST", "/api/st3gw", {pick: m}, function(r){ $("msg").textContent = r ? r.msg : "응답 없음"; cur = ""; poll(); setTimeout(show, 3000); setTimeout(show, 8000); });
  };
});
poll(); setInterval(poll, 3000); setInterval(function(){ if (pn.style.display == "block") show(); }, 5000);
if (location.search.indexOf("open=1") >= 0) tag.onclick();
</script></body></html>'''
ST3_FOLLOW = ST3_FOLLOW_SRC.replace("http://SELF:", "http://%s:" % SELF_IP)

_SCN_URLS = {}


def poller():
    while True:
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
            return self._send(200, ST3_FOLLOW.encode("utf-8"), "text/html; charset=utf-8")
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


    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
        except ValueError:
            body = {}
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
    srv = ThreadingHTTPServer((host, port), H)
    print("K2 통합 HMI: http://%s:%d  (끄려면 Ctrl+C)" % ("127.0.0.1" if host == "0.0.0.0" else host, port))
    srv.serve_forever()


if __name__ == "__main__":
    main()
