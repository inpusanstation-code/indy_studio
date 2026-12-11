# -*- coding: utf-8 -*-
"""가짜 라인: 시나리오 실행기를 실제 라인 없이 시험하기 위한 ST1·ST2·ST3 흉내 (표준 라이브러리만).

실제와 같은 HTTP 주소·모양으로 답한다.
  ST1  127.0.0.1:18100  GET /api/st1/plc,   POST /api/st1/press {"i": 패널 스위치 번호}
  ST2  127.0.0.1:18102  GET /api/st2/values, POST /api/st2/press {"button": ...}
  ST3  127.0.0.1:18080  GET /api/state,     WebSocket /ws {"cmd": ...}

공정은 단순화한 흉내다 (단계 번호는 실제 래더와 같은 값을 쓰지만 시간은 짧게).
  ST1  1010 대기 → 시작 → 1020·1140·1320(로봇)·1400 → 1440 넘김 대기 → ST2 넘김(M683) → 1445·1450·1460 → 1500 → 1010
       D7204 상태 0 IDLE 1 RUNNING 2 WAITING 3 PAUSED(정지) 5 COMPLETED
  ST2  (12/11 새 래더) M3000 켜고 현장 [시작](M3001, 웹은 잠김) → 5 → 11 (팔레트가 X10에 올 때까지, 15초 넘으면 99) → 21 JOB201 → 22·24 검사
       → 25 JOB202 → 31~35 송출 → 36 → 0.  정지(M3003)는 새 사이클만 막음
  ST3  ready 상태에서 제품 있음 + 시작 → running 3010…3090 → done, 합격 수 +1 → ready
python fake_line.py 로 따로 띄울 수도 있다 (Ctrl+C로 끔).  --fail st2_job 이면 ST2가 JOB201에서 멈춘 척.
"""
import base64
import hashlib
import json
import os
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SPEED = float(os.environ.get("FAKE_SPEED", "1"))  # 1 = 아래 시간 그대로


class Plant:
    def __init__(self, fail=""):
        self.lock = threading.Lock()
        self.fail = fail
        self.boundary1 = False   # ST1 → ST2 사이 팔레트
        self.boundary2 = False   # ST2 → ST3 사이 팔레트
        self.events = []
        # ST1
        self.st1 = {"D7203": 1010, "D7204": 0, "D7221": 1, "D7207": 0, "D7228": 0, "M720": 0, "M664": 0}
        self.st1_t = time.time()
        # ST2
        self.st2 = {"D200": 0, "D206": 0, "D210": 0, "D212": 0, "M3000": 0, "D7000": 0, "D7001": 0, "M3001": 0, "M3003": 0, "M3004": 0,
                    "M3005": 0, "X10": 0}
        self.st2_t = time.time()
        # ST3
        self.st3 = {"estop": False, "main": {"ok": True, "error": "", "ready": True, "running": False, "done": False,
                                             "hold": False, "step": 0, "process_step": 3000, "product": 0,
                                             "product_present": False, "sensor1": False, "req_assemble": False,
                                             "req_load": False, "req_inspect": False, "hold_reason": 0,
                                             "pass_count": 0, "ng_count": 0, "result": 0, "start_on": False},
                    "elev": {"ok": True, "step": 0},
                    "inspect": {"requested": False, "answer": None, "mode": "manual"},
                    "robot": {"connected": True}}
        self.st3_t = time.time()
        threading.Thread(target=self._loop, daemon=True).start()

    def ev(self, t):
        self.events.append("%s %s" % (time.strftime("%H:%M:%S"), t))

    # -- 버튼
    def st1_press(self, addr, value=None):
        with self.lock:
            s = self.st1
            if addr in ("M680", "M683") and s["M720"]:
                self.ev("ST1 " + addr + " (자동 모드라 무시)")
                return True, "%s 1 → 0.3초 뒤 0 (자동 모드라 PLC가 무시)" % addr
            if addr == "M694":
                s["M720"] = 0
            elif addr == "M693":
                s["M720"] = 1
            elif addr == "M680":
                if s["D7203"] != 1010:
                    return False, "대기(1010)가 아님"
                s["D7203"], s["D7204"] = 1020, 1
                self.st1_t = time.time()
            elif addr == "M681":
                s["D7204"] = 3
            elif addr == "M682":                     # 리셋: 정지·오류면 원점 복귀(1910) → 1010
                if s["D7204"] in (3, 4):
                    s["D7203"], s["D7204"] = 1910, 1
                    self.st1_t = time.time()
            elif addr == "M683":
                if s["D7203"] != 1440:
                    return True, "M683 1 → 0.3초 뒤 0 (1440이 아니라 PLC가 무시)"
                s["D7203"], s["D7204"] = 1445, 1
                self.st1_t = time.time()
            elif addr == "M684":
                s["D7203"], s["D7204"] = 1010, 0
            self.ev("ST1 " + addr)
            return True, "%s 1 → 0.3초 뒤 0" % addr

    def field(self, what):
        """현장 HMI에서 사람이 누른 것 (웹 잠금과 무관)"""
        if what == "reset_clear":                   # 사람이 컨베이어 위를 치움 (가짜 라인은 할 것 없음)
            self.ev("현장 정리")
            return
        if what == "st2.field_start":
            with self.lock:
                s = self.st2
                if s["M3000"] and s["D200"] == 0 and not s["M3003"]:
                    s["M3001"], s["D200"], s["D7000"] = 1, 5, 1
                    self.st2_t = time.time()
                self.ev("ST2 현장 시작")

    def st2_press(self, b):
        with self.lock:
            s = self.st2
            # 12/11 웹 HMI 규칙: ST2 제어(M3000) 켜지면 mode/stop/reset 말고는 잠김
            if s["M3000"] and b not in ("mode", "stop", "reset"):
                return False, "잠김 (ST2 현장 제어 중)"
            if b == "mode":
                s["M3000"] ^= 1
                if not s["M3000"]:
                    s["D7000"], s["D7001"] = 0, 0          # LDF M3000 → FMOV K0 D7000 K2
                elif s.get("D7000") == 1 and s["D200"] == 0 and not s["M3003"]:
                    s["D200"] = 5                           # 래더: M3000·D7000=1 → M3130 → 시작
                    self.st2_t = time.time()
                    self.ev("ST2 D7000 시작 명령이 남아 있어 제어를 켜자마자 시작")
            elif b == "solo_start":
                return True, "M3004 펄스 (12/11 새 래더는 SOLO 없음, 효과 없음)"
            elif b == "link_start":
                return True, "M3001 펄스 (M3000 꺼짐이라 래더가 무시)"
            elif b == "stop":
                s["M3003"] ^= 1          # 12/11 새 래더: 새 사이클만 막음, 진행 중 스텝은 계속
            elif b in ("reset", "resume"):
                if b == "resume" and s["D200"] in (98, 99):
                    s["D200"] = s["D206"]
                s["D212"] = 0
            elif b == "home":
                s.update(D200=0, D212=0, M3003=0, M3004=0)
            self.ev("ST2 " + b)
            return True, "%s 눌림" % b

    def st3_cmd(self, msg):
        with self.lock:
            m = self.st3["main"]
            c = msg.get("cmd")
            if c == "estop":
                self.st3["estop"] = bool(msg.get("on"))
                if self.st3["estop"]:
                    m.update(running=False, hold=True)
            elif c == "product":
                m["product_present"] = bool(msg.get("on"))
            elif c == "start":
                if self.st3["estop"]:
                    raise ValueError("비상정지 중입니다")
                if not m["ready"] or m["product_present"] or m["sensor1"]:
                    raise ValueError("주 PLC가 준비 완료가 아닙니다")
                m.update(ready=False, running=True, done=False, step=10, product=int(msg.get("product", 0)), result=0)
                self.st3_t = time.time()
            elif c == "inspect":
                if not m["req_inspect"]:
                    raise ValueError("검사 요청이 없습니다")
                m["result"] = 1 if msg.get("result") == "pass" else 2
            elif c == "reset":
                if not m["hold"]:
                    raise ValueError("보류나 엘리베이터 이상이 아닙니다")
                m.update(hold=False, ready=not m["sensor1"] and not m["product_present"], running=False, step=0,
                         hold_reason=0, req_assemble=False, req_load=False, req_inspect=False)
            self.ev("ST3 %s" % json.dumps(msg, ensure_ascii=False))

    # -- 시간에 따라 진행
    def _loop(self):
        while True:
            time.sleep(0.1)
            now = time.time()
            with self.lock:
                self._tick1(now)
                self._tick2(now)
                self._tick3(now)

    def _tick1(self, now):
        s, dt = self.st1, (now - self.st1_t) / SPEED
        if s["D7204"] == 3:
            return
        step = s["D7203"]
        nxt = {1910: (0.5, 1010), 1020: (0.5, 1140), 1140: (1.0, 1320), 1320: (2.0, 1400), 1400: (1.0, 1440), 1445: (0.5, 1450),
               1450: (1.0, 1460), 1500: (0.5, 1010)}
        if step in nxt and dt >= nxt[step][0]:
            s["D7203"] = nxt[step][1]
            self.st1_t = now
            s["D7204"] = {1320: 2, 1440: 2, 1010: 0}.get(s["D7203"], 1)
            if s["D7203"] == 1010 and step == 1500:
                s["D7207"] += 1
        elif step == 1460 and dt >= 1.0:
            self.boundary1 = True          # 팔레트가 ST1을 떠나 ST2 쪽으로
            s["D7203"], s["D7204"] = 1500, 5
            self.st1_t = now

    def _tick2(self, now):
        s, dt = self.st2, (now - self.st2_t) / SPEED
        step = s["D200"]
        s["D210"] = step
        if step in (0, 90, 98, 99):
            return
        if step == 5 and dt >= 0.5:
            s["D200"] = 11
            self.st2_t = now
        elif step == 11:
            if self.boundary1 and dt >= 0.5:
                self.boundary1, s["X10"], s["D200"] = False, 1, 21
                self.st2_t = now
            elif dt >= 15:
                s["D206"], s["D200"], s["D212"] = 11, 99, 4
        elif step == 21 and dt >= 2.0 and self.fail != "st2_job":
            s["D200"] = 22
            self.st2_t = now
        else:
            nxt = {22: (1.0, 24), 24: (1.0, 25), 25: (2.0, 31), 31: (0.5, 33), 33: (1.0, 35), 35: (0.5, 36), 36: (0.3, 0)}
            if step in nxt and dt >= nxt[step][0]:
                s["D200"] = nxt[step][1]
                self.st2_t = now
                if step == 33:
                    s["X10"], self.boundary2 = 0, True
                if s["D200"] == 0:
                    s["M3001"] = 0

    def _tick3(self, now):
        """ST3 래더 설계서 메인 스텝(D300): 0 대기 → 10 인수(컨베이어1, X101) → 20 조립 → 40 적재 → 50 제품 있음 확인
        → 60·70 검사(사람 판정) → 90·100 분류 → 110 제품 없음 확인 → 130 완료 → 0"""
        m, dt = self.st3["main"], (now - self.st3_t) / SPEED
        m["process_step"] = 3000 + m["step"]
        if not m["running"]:
            m["ready"] = not (m["hold"] or self.st3["estop"] or m["sensor1"] or m["product_present"])
            return
        if self.st3["estop"]:
            return
        st = m["step"]

        def go(n):
            m["step"] = n
            self.st3_t = now
        if st == 10:
            if self.boundary2 and dt >= 0.5:
                m["sensor1"], self.boundary2 = True, False
                go(20)
            elif dt >= 20:                                   # T302 인수 감시
                m.update(hold=True, running=False, hold_reason=4)
                self.ev("ST3 보류: 인수 시간 초과")
        elif st == 20:
            m["req_assemble"] = True
            if dt >= 1.0:
                m["req_assemble"] = False
                go(40)
        elif st == 40:
            m["req_load"] = True
            if dt >= 1.0:
                m["req_load"], m["sensor1"] = False, False   # 적재 뒤 팔레트는 회수로
                go(50)
        elif st == 50 and m["product_present"]:
            go(70)
        elif st == 70:
            m["req_inspect"] = self.st3["inspect"]["requested"] = True
            if m["result"]:
                m["req_inspect"] = self.st3["inspect"]["requested"] = False
                go(100)
        elif st == 100 and dt >= 1.0:
            go(110)
        elif st == 110 and not m["product_present"]:
            go(130)
        elif st == 130 and dt >= 0.3:
            key = "pass_count" if m["result"] == 1 else "ng_count"
            m.update(running=False, done=True, step=0, **{key: m[key] + 1})


def _handler(plant, which):
    from st1_plc import load_switches
    sw = load_switches()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def do_GET(self):
            p = self.path.split("?")[0]
            with plant.lock:
                if which == "st1" and p == "/api/st1/plc":
                    return self._send(200, {"enabled": True, "ok": True, "err": "", "plc": "fake", "values": dict(plant.st1)})
                if which == "st2" and p == "/api/st2/values":
                    return self._send(200, {"ok": True, "err": "", "plc": "fake", "values": dict(plant.st2)})
                if which == "st3" and p == "/api/state":
                    return self._send(200, json.loads(json.dumps(plant.st3)))
            if which == "st3" and p == "/ws":
                return self._ws()
            if p == "/api/fake/events":
                return self._send(200, plant.events)
            self._send(404, {"error": "없음"})

        def do_POST(self):
            p = self.path.split("?")[0]
            b = self._body()
            if which == "st1" and p == "/api/st1/press":
                s = sw.get(int(b.get("i", -1)))
                if not s:
                    return self._send(409, {"ok": False, "msg": "패널에 없는 버튼"})
                ok, msg = plant.st1_press(s["addr"], s.get("value"))
                return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
            if which == "st2" and p == "/api/st2/press":
                ok, msg = plant.st2_press(str(b.get("button")))
                return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
            self._send(404, {"error": "없음"})

        # -- 최소 WebSocket 서버 (ST3 /ws 흉내)
        def _ws(self):
            key = self.headers.get("Sec-WebSocket-Key", "")
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", acc)
            self.end_headers()
            self.close_connection = True
            r, w = self.rfile, self.wfile

            def send(obj):
                p = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                n = len(p)
                hdr = b"\x81" + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n) if n < 65536
                                 else b"\x7f" + struct.pack(">Q", n))
                w.write(hdr + p)
                w.flush()

            with plant.lock:
                send({"type": "state", "state": json.loads(json.dumps(plant.st3))})
            while True:
                h = r.read(2)
                if len(h) < 2:
                    return
                n = h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", r.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", r.read(8))[0]
                mask = r.read(4) if h[1] & 0x80 else b"\0\0\0\0"
                p = bytes(c ^ mask[i % 4] for i, c in enumerate(r.read(n)))
                if h[0] & 0x0F == 0x8:
                    return
                msg = json.loads(p.decode("utf-8"))
                reply = {"type": "reply", "id": msg.get("id"), "cmd": msg.get("cmd"), "ok": True, "message": ""}
                try:
                    plant.st3_cmd(msg)
                except ValueError as e:
                    reply.update(ok=False, message=str(e))
                send(reply)
    return H


class Fake:
    def __init__(self, plant, servers):
        self.plant, self.servers = plant, servers

    def shutdown(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()


def start_all(fail="", ports=(18100, 18102, 18080)):
    plant = Plant(fail)
    servers = []
    for which, port in zip(("st1", "st2", "st3"), ports):
        srv = ThreadingHTTPServer(("127.0.0.1", port), _handler(plant, which))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
    return Fake(plant, servers)


if __name__ == "__main__":
    f = start_all(fail=sys.argv[sys.argv.index("--fail") + 1] if "--fail" in sys.argv else "")
    print("가짜 라인: ST1 :18100 · ST2 :18102 · ST3 :18080  (Ctrl+C로 끔)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        f.shutdown()
