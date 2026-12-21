# -*- coding: utf-8 -*-
"""K2 라인 전체 공정 시나리오 실행기 (Python 3.8 이상, 표준 라이브러리만).

시나리오는 Python 파일(scenarios/*.py)이다. 파일 안에 run(line) 함수 하나를 쓴다.

    NAME = "제품 1개 전 공정"

    def run(line):
        st1, st2, st3 = line.st1, line.st2, line.st3
        line.check(lambda: st1.step == 1010, "ST1 운전 대기")
        st1.start()
        line.wait_until(lambda: st1.step == 1440, timeout=300, what="ST1 넘김 대기")
        line.confirm("ST2 현장 HMI에서 [시작]을 누르세요")
        ...

안전장치는 API 안에 있다 (시나리오에서 따로 안 써도 됨):
  - wait_until 시간 초과, line.fail_if(...)로 등록한 이상 조건, 통신 끊김(5초), 사람이 정지,
    시나리오 코드 오류 → 멈추고 on_abort(line)(파일에 있으면) 또는 line.stop_all()로 세 역 정지
  - 누르는 것은 각 역 HMI 버튼과 같은 경로·주소뿐
      ST1: 통합 HMI 서버 POST /api/st1/press  (ST1 현장 패널 스위치 주소·값만, PLC10 5103)
      ST2: ST2 웹 HMI  POST /api/st2/press    (mode/solo_start/link_start/stop/reset/resume/home)
      ST3: ST3 Gateway WebSocket /ws          (패널 명령 중 허용 목록만, 로봇 단독 조작 제외)
  - 읽기: 통합 서버 /api/st1/plc, ST2 /api/st2/values, ST3 /api/state

실행은 run_scenario.py (명령줄) 또는 통합 HMI [시나리오 실행] 탭.
"""
import ast
import base64
import importlib.util
import json
import os
import socket
import struct
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SCN_DIR = os.path.join(HERE, "scenarios")
LOG_DIR = os.path.join(HERE, "logs")
LOCK = os.path.join(HERE, "scenario_running.lock")
sys.path.insert(0, HERE)

ST1_NAMES = {"start": "M680", "stop": "M681", "reset": "M682", "to_st2": "M683", "home": "M684"}
ST2_BUTTONS = ("mode", "solo_start", "link_start", "stop", "reset", "resume", "home")
ST3_CMDS = ("start", "reset", "estop", "product", "inspect", "inspect_mode", "marking", "elev_empty",
            "robot_safe_confirm", "manual")
STATIONS = ("st1", "st2", "st3")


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


DEFAULT_URLS = {"st1": "http://127.0.0.1:8100", "st2": "http://192.168.3.36:8102", "st3": "http://192.168.3.41:8080"}


def st3_alts():
    """ST3 Gateway 가 있을 수 있는 PC 주소 (앞쪽 우선). PC IP 가 바뀌므로(DHCP) 쓸 때마다 지금 주소로 구함 (12/21)"""
    alts = ["http://192.168.3.41:8080", "http://192.168.3.181:8080", "http://%s:8080" % _self_ip()]
    try:  # 12/16 ST3 PC IP 가 DHCP 로 바뀔 수 있음(.181 → .197): MAC 으로 찾은 지금 주소를 앞에 둠
        from st3_gw_ctl import resolve as _gw_resolve
        alts = list(dict.fromkeys([_gw_resolve(u) for u in alts] + alts))
    except Exception:  # noqa: BLE001
        pass
    return alts


FAKE_URLS = {"st1": "http://127.0.0.1:18100", "st2": "http://127.0.0.1:18102", "st3": "http://127.0.0.1:18080"}


class Refused(Exception):
    """역이 명령을 받지 않음"""


class ScenarioStop(Exception):
    """시나리오를 멈추는 이유 (시간 초과·이상·끊김·사람 정지). 시나리오 안에서 잡지 말 것."""

    def __init__(self, msg, by_user=False):
        super().__init__(msg)
        self.by_user = by_user


# ---------------------------------------------------------------- 통신
def http_json(url, body=None, timeout=3.0):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:  # 409 등: 역 HMI가 거절 이유를 JSON으로 준다
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            return e.code, {"ok": False, "msg": "HTTP %d" % e.code}


def ws_command(base, msg, timeout=5.0):
    """ST3 Gateway /ws 에 명령 하나를 보내고 같은 id의 답을 받는다 (최소 WebSocket 클라이언트)."""
    u = urllib.parse.urlsplit(base)
    host, port = u.hostname, u.port or 80
    s = socket.create_connection((host, port), timeout)
    s.settimeout(timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("GET /ws HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (host, port, key)).encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = s.recv(1024)
            if not c:
                raise IOError("ST3 WebSocket 연결 거절")
            head += c
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise IOError("ST3 WebSocket 연결 거절: " + head.split(b"\r\n", 1)[0].decode("latin-1"))
        buf = head.split(b"\r\n\r\n", 1)[1]

        def send(op, payload):
            mask = os.urandom(4)
            n = len(payload)
            hdr = bytes([0x80 | op])
            hdr += bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536
                                                      else bytes([0x80 | 127]) + struct.pack(">Q", n))
            s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

        def need(n):
            nonlocal buf
            while len(buf) < n:
                c = s.recv(65536)
                if not c:
                    raise IOError("ST3 WebSocket 끊김")
                buf += c
            out, buf = buf[:n], buf[n:]
            return out

        mid = int(time.time() * 1000) % 1000000
        send(0x1, json.dumps(dict(msg, id=mid)).encode("utf-8"))
        end = time.time() + timeout
        while time.time() < end:
            b0, b1 = need(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", need(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", need(8))[0]
            mask = need(4) if b1 & 0x80 else None
            p = need(n)
            if mask:
                p = bytes(b ^ mask[i % 4] for i, b in enumerate(p))
            op = b0 & 0x0F
            if op == 0x8:
                raise IOError("ST3 WebSocket 닫힘")
            if op == 0x9:
                send(0xA, p)
                continue
            if op != 0x1:
                continue
            j = json.loads(p.decode("utf-8", "replace"))
            if j.get("type") == "reply" and j.get("id") == mid:
                return j
        raise IOError("ST3 응답 없음 (%.0f초)" % timeout)
    finally:
        try:
            s.close()
        except OSError:
            pass


def _flatten(d, pre="", out=None):
    out = {} if out is None else out
    for k, v in d.items():
        key = pre + str(k)
        if isinstance(v, dict):
            _flatten(v, key + ".", out)
        else:
            out[key] = v
    return out


class Line:
    """세 역 읽기·누르기 (HMI 서버 주소만 씀, PLC에 직접 붙지 않음)."""

    def __init__(self, urls):
        self.urls = dict(DEFAULT_URLS, **(urls or {}))
        self._switches = None

    def st1_switch(self, what):
        """'start' / 'M683' / 'D7225=4' → ST1 패널 스위치 번호"""
        if self._switches is None:
            from st1_plc import load_switches
            self._switches = load_switches()
        addr, val = (str(what).split("=", 1) + [None])[:2]
        addr = ST1_NAMES.get(addr, addr)
        for i, s in sorted(self._switches.items()):
            if s["addr"] != addr:
                continue
            if s["type"] == "bit" and val is None:
                return i, ("%s(%s)" % (what, addr)) if what != addr else addr
            if s["type"] == "word" and val is not None and s["value"] == int(val):
                return i, "%s=%s" % (addr, val)
        raise Refused("ST1 패널에 없는 버튼: %s" % what)

    def read_one(self, st):
        v = self._read_one(st)
        fake = self.urls["st3"].startswith("http://127.") and not self.urls["st3"].endswith(":8080")   # 가짜 라인은 실제 ST3 로 넘어가지 않게 (12/21)
        if st == "st3" and not fake and not v.get("ok"):          # ST3 Gateway 가 다른 PC 로 옮겨졌을 수 있음 → 다른 주소도 읽어 봄
            for base in list(self.urls.get("st3_alts") or st3_alts()):
                if base == self.urls["st3"]:
                    continue
                old, self.urls["st3"] = self.urls["st3"], base
                w = self._read_one(st)
                if w.get("ok"):
                    return w
                self.urls["st3"] = old
        return v

    def _read_one(self, st):
        path = {"st1": "/api/st1/plc", "st2": "/api/st2/values", "st3": "/api/state"}[st]
        try:
            code, j = http_json(self.urls[st] + path, timeout=2.0)
            if st == "st3":
                v = _flatten(j)
                ok = code == 200 and bool((j.get("main") or {}).get("ok"))
                err = (j.get("main") or {}).get("error", "")
            else:
                v = dict(j.get("values") or {})
                ok = bool(j.get("ok")) and code == 200
                err = j.get("err", "")
            v.update(ok=ok, err=err)
        except Exception as e:  # noqa: BLE001
            v = {"ok": False, "err": str(e)[:100]}
        return v

    def press(self, st, what, args=None):
        if st == "st1":
            i, label = self.st1_switch(what)
            code, j = http_json(self.urls["st1"] + "/api/st1/press", {"i": i}, timeout=6.0)
            if not j.get("ok"):
                raise Refused("ST1 %s: %s" % (label, j.get("msg") or "HTTP %d" % code))
            return "ST1 %s → %s" % (label, j.get("msg", ""))
        if st == "st2":
            if what not in ST2_BUTTONS:
                raise Refused("ST2에 없는 버튼: %s" % what)
            code, j = http_json(self.urls["st2"] + "/api/st2/press", {"button": what}, timeout=6.0)
            if not j.get("ok"):
                raise Refused("ST2 %s: %s" % (what, j.get("msg") or "HTTP %d" % code))
            return "ST2 %s → %s" % (what, j.get("msg", ""))
        if st == "st3":
            if what not in ST3_CMDS:
                raise Refused("ST3 허용 목록에 없는 명령: %s" % what)
            j = ws_command(self.urls["st3"], dict(args or {}, cmd=what))
            if not j.get("ok"):
                raise Refused("ST3 %s: %s" % (what, j.get("message") or "거절"))
            return "ST3 %s %s → 받음" % (what, json.dumps(args, ensure_ascii=False) if args else "")
        raise Refused("모르는 역: %s" % st)


# ---------------------------------------------------------------- 시나리오에서 쓰는 API
class _Station:
    """st1 / st2 / st3. 값은 읽을 때마다 새로 (0.2초 안에서는 같은 값), 누르기는 메서드."""
    KEY = ""

    def __init__(self, api):
        self._api = api

    def __getitem__(self, key):
        """st2["D212"], st3["main.pass_count"] 처럼 아무 값이나"""
        return self._api._value(self.KEY, key)

    @property
    def ok(self):
        return bool(self._api._vals(self.KEY, quiet=True).get("ok"))

    def _press(self, what, args=None, label=""):
        return self._api._press(self.KEY, what, args, label)


class ST1(_Station):
    """ST1 차체 조립 (PLC10). 단계 D7203: 1010 운전 대기, 1440 ST2 넘김 대기, 1500 완료. 상태 D7204: 4 = 오류"""
    KEY = "st1"
    step = property(lambda self: self["D7203"])
    status = property(lambda self: self["D7204"])
    auto = property(lambda self: self["M720"])     # 1 = 자동(MAIN 명령으로 돎, 패널 시작·넘김 무시), 0 = 수동

    def manual(self):
        """운전 모드를 수동으로 (M694, 1초 누름). 수동이어야 패널 시작(M680)·ST2 넘김(M683)을 받음. 이미 수동이면 안 누름"""
        if self.auto:
            return self._press("M694", label="ST1 운전 모드 → 수동")

    def start(self):
        return self._press("start")       # M680

    def stop(self):
        return self._press("stop")        # M681

    def reset(self):
        return self._press("reset")       # M682

    def to_st2(self):
        return self._press("to_st2")      # M683 ST2로 넘김

    def home(self):
        return self._press("home")        # M684 원점

    def press(self, addr):
        """패널에 있는 다른 스위치: st1.press("M693"), st1.press("D7225=4")"""
        return self._press(addr)


class ST2(_Station):
    """ST2 파워팩 조립 (PLC30, ST2 웹 HMI 경유). 스텝 D200, 제어 M3000(1 = ST2 현장), 정지 요청 M3003"""
    KEY = "st2"
    step = property(lambda self: self["D200"])
    control = property(lambda self: self["M3000"])
    stop_req = property(lambda self: self["M3003"])
    warn = property(lambda self: self["D212"])

    def set_control(self, st2_field):
        """제어권: True = ST2(현장), False = MAIN. 지금과 같으면 안 누름 (토글 버튼이라)"""
        if bool(self.control) != bool(st2_field):
            self._press("mode", label="제어 → " + ("ST2" if st2_field else "MAIN"))

    def start(self):
        return self._press("link_start")   # M3001

    def solo_start(self):
        return self._press("solo_start")   # M3004

    def reset(self):
        return self._press("reset")        # M3104

    def resume(self):
        return self._press("resume")       # M3104 → M3106

    def home(self):
        return self._press("home")         # M3105 처음으로

    def stop(self, on=True):
        """정지 요청 켬/끔. 토글 버튼이라 지금 값과 다를 때만 누름"""
        if bool(self.stop_req) != bool(on):
            self._press("stop", label="정지 " + ("켬" if on else "풀기"))


class ST3(_Station):
    """ST3 최종 검사 (ST3 Gateway 경유)"""
    KEY = "st3"
    ready = property(lambda self: bool(self["main.ready"]))
    running = property(lambda self: bool(self["main.running"]))
    done = property(lambda self: bool(self["main.done"]))
    hold = property(lambda self: bool(self["main.hold"]))
    estop_on = property(lambda self: bool(self["estop"]))
    step = property(lambda self: self["main.step"])
    product_present = property(lambda self: bool(self["main.product_present"]))
    sensor1 = property(lambda self: bool(self["main.sensor1"]))          # 컨베이어1 끝 센서(X101): ST2에서 온 팔레트 도착
    inspect_req = property(lambda self: bool(self["main.req_inspect"]))  # 검사 요청 (비전 꺼짐 → 사람 판정)
    result = property(lambda self: self["main.result"])                  # 0 없음, 1 합격, 2 불량
    robot_ok = property(lambda self: bool(self["robot.connected"]))     # ST3 로봇 연결

    def inspect(self, ok=True):
        """검사 판정 입력 (비전이 꺼져 있을 때): True 합격, False 불량"""
        return self._press("inspect", {"result": "pass" if ok else "ng"})

    def start(self, product=0):
        return self._press("start", {"product": int(product)})

    def product(self, on=True):
        return self._press("product", {"on": bool(on)})

    def reset(self):
        return self._press("reset")

    def estop(self, on=True):
        return self._press("estop", {"on": bool(on)})

    def cmd(self, name, **args):
        """패널의 다른 명령 (허용 목록만): st3.cmd("inspect", result="pass")"""
        return self._press(name, args)


class LineAPI:
    """시나리오 run(line)이 받는 것"""

    def __init__(self, runner, line, live=True):
        self._r = runner
        self._line = line
        self.live = live
        self.pressed = 0          # 이번 실행에서 실제로 누른 수 (0이면 멈출 때 정지 명령 안 보냄)
        self._cache = {}
        self._bad_since = {}
        self._fail = []
        self.comm_loss_s = 5.0
        self.st1, self.st2, self.st3 = ST1(self), ST2(self), ST3(self)
        self.urls = line.urls

    # -- 값
    def _vals(self, st, quiet=False):
        self._r._check_stop()
        c = self._cache.get(st)
        if c and time.time() - c[0] < 0.2:
            return c[1]
        v = self._line.read_one(st)
        self._cache[st] = (time.time(), v)
        if v.get("ok"):
            self._bad_since.pop(st, None)
        elif not quiet:
            t0 = self._bad_since.setdefault(st, time.time())
            if time.time() - t0 > self.comm_loss_s:
                raise ScenarioStop("통신 끊김: %s (%s)" % (st.upper(), v.get("err", "")))
        return v

    def _value(self, st, key):
        while True:
            v = self._vals(st)       # comm_loss_s 넘게 못 읽으면 여기서 ScenarioStop
            if v.get("ok"):
                return v.get(key)
            time.sleep(0.3)

    def snapshot(self):
        """기록용 한 줄 요약"""
        out = []
        for st, keys in (("st1", ("D7203", "D7204")), ("st2", ("D200", "M3000", "M3003", "D212")),
                         ("st3", ("main.step", "main.ready", "main.running", "main.hold", "estop"))):
            v = self._line.read_one(st)
            out.append("%s %s" % (st.upper(), " ".join("%s=%s" % (k.split(".")[-1], v.get(k)) for k in keys)
                                  if v.get("ok") else "읽기 안 됨"))
        return " · ".join(out)

    # -- 이상 감시
    def fail_if(self, cond, why):
        """조건이 참이 되면 바로 멈춤. wait_until 동안과 누르기 전에 계속 봄.
        line.fail_if(lambda: st2.step in (90, 98, 99), "ST2 NG·정지·이상")"""
        self._fail.append((cond, why))

    def _check_fail(self):
        for cond, why in self._fail:
            if cond():
                raise ScenarioStop("이상 감지: %s  [%s]" % (why, self.snapshot()))

    # -- 동작
    def _press(self, st, what, args=None, label=""):
        self._r._check_stop()
        self._check_fail()
        name = "%s.%s%s" % (st, what, (" " + json.dumps(args, ensure_ascii=False)) if args else "")
        if not self.live:
            self.log("(누르지 않음) " + (label or name), "s")
            return None
        try:
            msg = self._line.press(st, what, args)
        except Refused as e:
            raise ScenarioStop("누르기 거절: %s" % e)
        except Exception as e:  # noqa: BLE001
            raise ScenarioStop("누르기 실패: %s (%s)" % (name, e))
        self._cache.pop(st, None)
        self.pressed += 1
        self.log((label + " · " if label else "") + msg, "s")
        return msg

    def wait_until(self, cond, timeout=30, what="", hold=0.0):
        """cond()가 참이 될 때까지 기다림 (hold초 동안 참 유지). timeout초 넘으면 멈춤.
        line.wait_until(lambda: st1.step == 1440, timeout=300, what="ST1 넘김 대기")"""
        what = what or "조건"
        self.log("기다림: %s (최대 %.0f초)" % (what, timeout))
        self._r._set(waiting=what)
        t0, since = time.time(), None
        try:
            while True:
                self._check_fail()
                if cond():
                    since = since or time.time()
                    if time.time() - since >= hold:
                        self.log("%s · 됨 (%.1f초)" % (what, time.time() - t0), "ok")
                        return
                else:
                    since = None
                if time.time() - t0 >= timeout:
                    raise ScenarioStop("%s · %.0f초 안에 안 됨  [%s]" % (what, timeout, self.snapshot()))
                time.sleep(0.3)
        finally:
            self._r._set(waiting="")

    def check(self, cond, what):
        """지금 맞아야 함. 아니면 멈춤"""
        self._check_fail()
        if not cond():
            raise ScenarioStop("확인 실패: %s  [%s]" % (what, self.snapshot()))
        self.log("%s · 맞음" % what, "ok")

    def confirm(self, text, timeout=0, fake=None):
        """사람 확인 (통합 HMI [확인, 계속] / 명령줄 Enter). fake = 가짜 라인에서 사람 대신 할 일 (시험용)"""
        self._r._ask_person(text, timeout, fake)

    def sleep(self, s):
        end = time.time() + s
        while time.time() < end:
            self._r._check_stop()
            time.sleep(0.1)

    def log(self, text, level="i"):
        self._r.log(text, level)

    def reset_all(self, ask="라인을 처음 상태로 되돌립니다."):
        """세 역을 처음 상태(ST1 1010 · ST2 스텝 0·제어 끔·정지 요청 끔 · ST3 준비 완료)로. 사람 확인 한 번 뒤 누름.
        실행기가 시나리오마다 시작 전에 자동으로 부른다 (시나리오에 AUTO_RESET = False 가 있으면 안 부름).
        - ST1: 자동이면 수동(M694) → 운전 중이면 정지(M681) → 리셋(M682: 원점 복귀 → 1010), 안 되면 원점(M684)
        - ST2: 제어 끔(M3000, 래더가 남은 시작 명령 D7000을 지움) → 98·99면 리셋(M3104) → 처음으로(M3105) → 정지 요청 끔
          (제어를 먼저 끄는 이유: M3000이 켜진 채 처음으로를 누르면 남은 시작 명령으로 바로 다시 출발함)
        - ST3: 운전 중이면 끝날 때까지 → 비상정지 해제 → 보류·준비 안 됨이면 리셋 → 제품 표시 끔"""
        st1, st2, st3 = self.st1, self.st2, self.st3
        self.log("── 처음 상태로 되돌리기 (지금: %s)" % self.snapshot(), "s")
        self.check(lambda: st1.ok, "ST1 값 읽힘 (안 되면 통합 HMI의 PLC10 연결 확인)")
        self.check(lambda: st2.ok, "ST2 값 읽힘 (안 되면 ST2 PC .36의 웹 HMI 8102 확인)")
        self.check(lambda: st3.ok, "ST3 값 읽힘 (안 되면 ST3 Gateway .41/.181/.42:8080 확인)")
        clean = (st1.step == 1010 and st1.status in (0, 5) and not st1.auto and st2.step == 0 and not st2.control
                 and not st2.stop_req and st3.ready and not st3.running and not st3.estop_on and not st3.hold)
        self.confirm(ask + (" 세 역은 이미 처음 상태입니다." if clean else " 남은 단계·정지·이상을 지우고 원점으로 돌립니다.") +
                     " 로봇 주변에 사람이 없고, 컨베이어 위에 남은 제품·팔레트를 치웠고(ST1 컨3 끝·ST2 컨베이어·ST3 판 위),"
                     " ST1 투입부에 이번에 쓸 제품을 놓았나요?", fake="reset_clear")
        if not self.live:
            self.log("(누르지 않음) 처음 상태로 되돌리기는 건너뜀 · 누르지 않는 실행이라 지금 상태 그대로 진행", "w")
            return
        # ST1
        if st1.auto:
            st1.manual()
            self.wait_until(lambda: not st1.auto, timeout=5, what="ST1 운전 모드 = 수동")
        if not (st1.step == 1010 and st1.status in (0, 5)):
            if st1.status in (1, 2):
                st1.stop()
                self.wait_until(lambda: st1.status == 3, timeout=10, what="ST1 정지됨")
            st1.reset()
            try:
                self.wait_until(lambda: st1.step == 1010 and st1.status in (0, 5), timeout=60,
                                what="ST1 리셋 → 원점 복귀 → 운전 대기(1010)")
            except ScenarioStop as e:
                if e.by_user or st1.status == 4:
                    raise ScenarioStop("ST1이 대기로 안 돌아옴: 사유 %s (ST1 탭 [이상 조치]에서 원인 확인 후 다시)  [%s]"
                                       % (st1["D7205"], self.snapshot()), e.by_user)
                st1.home()
                self.wait_until(lambda: st1.step == 1010 and st1.status in (0, 5), timeout=60,
                                what="ST1 원점(M684) → 운전 대기(1010) (안 되면 ST1 사유 번호를 보고 현장 조치)")
        # ST2
        st2.set_control(False)
        self.wait_until(lambda: st2.control == 0, timeout=5, what="ST2 제어 끔 (남은 시작 명령 지움)")
        if st2.step in (98, 99):
            st2.reset()
            self.sleep(1)
        if st2.step != 0:
            st2.home()
        self.wait_until(lambda: st2.step == 0, timeout=10, what="ST2 처음으로 → 스텝 0 (안 되면 ST2 비상정지 확인)")
        if st2.stop_req:
            st2.stop(False)
            self.wait_until(lambda: not st2.stop_req, timeout=5, what="ST2 정지 요청 꺼짐")
        # ST3
        if st3.running:
            self.wait_until(lambda: not st3.running, timeout=120, what="ST3 사이클 끝 (운전 중이라 기다림)")
        if st3.estop_on:
            st3.estop(False)
            self.wait_until(lambda: not st3.estop_on, timeout=5, what="ST3 비상정지 해제")
        if st3.product_present:
            st3.product(False)
        if st3.hold:
            st3.reset()
        if st3.hold or not st3.ready:
            self.wait_until(lambda: st3.ready and not st3.hold, timeout=60,
                            what="ST3 준비 완료 (안 되면 ST3 로봇 연결·안전 위치, 컨베이어1 센서·판 위 비었는지, ST3 HMI 알람 확인)")
        self.check(lambda: st1.step == 1010 and st2.step == 0 and not st2.control and not st2.stop_req and st3.ready,
                   "세 역 모두 처음 상태")
        self.log("── 처음 상태 됨: %s" % self.snapshot(), "ok")

    def stop_all(self):
        """세 역 정지 (하나가 실패해도 나머지는 계속). 시나리오에 on_abort가 없으면 이것이 불린다.
        ST1 정지(M681, 운전 중일 때만), ST2 정지 요청(M3003, 사이클 중이고 꺼져 있을 때만), ST3 비상정지(운전 중일 때만)
        멈춰 있는 역에는 누르지 않는다 (ST2 정지는 토글이라 켜 두면 다음 사이클을 막음)"""
        def st1_stop():
            v = self._line.read_one("st1")
            if v.get("D7203") in (1000, 1010) and v.get("D7204") in (0, 3, 4, 5, None):
                return "운전 중 아님 (단계 %s), 안 누름" % v.get("D7203")
            return self._line.press("st1", "stop")

        def st2_stop():
            v = self._line.read_one("st2")
            if v.get("M3003"):
                return "이미 켜짐"
            if v.get("D200") in (0, 90, 98, 99):
                return "사이클 중 아님 (스텝 %s), 안 누름" % v.get("D200")
            return self._line.press("st2", "stop")

        def st3_stop():
            if not self._line.read_one("st3").get("main.running"):
                return "운전 중 아님, 안 누름"
            return self._line.press("st3", "estop", {"on": True})

        for name, fn in (("ST1 정지", st1_stop),
                         ("ST2 정지 요청", st2_stop), ("ST3 비상정지", st3_stop)):
            if not self.live:
                self.log("(누르지 않음) " + name, "w")
                continue
            try:
                self.log("%s · %s" % (name, fn()), "w")
            except Exception as e:  # noqa: BLE001
                self.log("%s · 실패: %s  ← 현장에서 직접 멈추세요" % (name, e), "e")


# ---------------------------------------------------------------- 실행기
def _load_module(path):
    name = "scn_" + os.path.splitext(os.path.basename(path))[0].encode("utf-8").hex()[:16]
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not callable(getattr(mod, "run", None)):
        raise Refused("%s 에 run(line) 함수가 없습니다" % os.path.basename(path))
    return mod


def list_scenarios():
    out = []
    for f in sorted(os.listdir(SCN_DIR)) if os.path.isdir(SCN_DIR) else []:
        if not f.endswith(".py") or f.startswith("_"):
            continue
        name, desc = f, ""
        try:  # 실행하지 않고 NAME과 맨 위 설명만 읽음
            with open(os.path.join(SCN_DIR, f), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            desc = (ast.get_docstring(tree) or "").strip()
            for n in tree.body:
                if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "NAME" for t in n.targets):
                    name = ast.literal_eval(n.value)
        except Exception as e:  # noqa: BLE001
            desc = "읽기 실패: %s" % e
        out.append({"file": f, "name": name, "desc": desc})
    return out


def find_scenario(path):
    for p in (path, os.path.join(SCN_DIR, path), os.path.join(SCN_DIR, path + ".py")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    raise Refused("시나리오 파일 없음: %s" % path)


def _pid_alive(pid):
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class Runner:
    """시나리오 하나를 끝까지 돌린다. 통합 HMI 서버 안에서도, 명령줄에서도 같은 것을 쓴다."""

    def __init__(self, line, ask=None, echo=True):
        self.line = line
        self.ask = ask              # 명령줄: fn(text, fake) → True(계속)/False(정지). None이면 confirm()을 기다림 (웹)
        self.echo = echo
        self.on_log = None          # 통합 서버: 공통 로그로도 보냄  fn(level, text)
        self.fake_hook = None       # 가짜 라인 실행 때: confirm(fake=...)을 가짜 라인에 전달
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._confirm = threading.Event()
        self._stop_why = ""
        self.thread = None
        self.api = None
        self.st = {"state": "idle", "name": "", "file": "", "live": True, "msg": "", "waiting": "", "confirm": "",
                   "started": "", "log": [], "log_file": ""}
        self._logf = None

    def status(self):
        with self.lock:
            d = dict(self.st)
            d["log"] = list(self.st["log"][-300:])
            return d

    def _set(self, **kw):
        with self.lock:
            self.st.update(kw)

    def log(self, text, level="i"):
        line = "%s %s" % (time.strftime("%H:%M:%S"), text)
        with self.lock:
            self.st["log"].append({"t": line[:8], "lv": level, "text": text})
            if len(self.st["log"]) > 1000:
                del self.st["log"][:200]
        if self._logf:
            self._logf.write(line + "\n")
            self._logf.flush()
        if self.on_log:
            try:
                self.on_log(level, text)
            except Exception:  # noqa: BLE001
                pass
        if self.echo:
            mark = {"i": "  ", "ok": "✓ ", "w": "! ", "e": "✗ ", "s": "▶ "}.get(level, "  ")
            try:
                print(mark + line, flush=True)
            except UnicodeEncodeError:
                print((mark + line).encode("ascii", "replace").decode(), flush=True)

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, path, live=True):
        """live=False: 버튼은 누르지 않고 흐름만 (값은 실제로 읽고, 기다림도 그대로)"""
        if self.running():
            raise Refused("이미 시나리오가 돌고 있습니다: " + self.st["name"])
        path = find_scenario(path)
        with open(path, encoding="utf-8") as f:
            check_code(os.path.basename(path), f.read())   # 허용 안 된 것은 실행 전에 거름
        mod = _load_module(path)
        if live:
            self._take_lock()
        self._stop.clear()
        self._confirm.clear()
        self._stop_why = ""
        self._set(state="running", name=getattr(mod, "NAME", os.path.basename(path)), file=os.path.basename(path),
                  live=live, msg="", waiting="", confirm="", started=time.strftime("%Y-%m-%d %H:%M:%S"), log=[])
        self.thread = threading.Thread(target=self._main, args=(path, mod, live), daemon=True)
        self.thread.start()
        return self.status()

    def stop(self, why="사람이 정지를 누름"):
        if self.running():
            self._stop_why = why
            self._stop.set()
            self._confirm.set()

    def confirm(self):
        self._confirm.set()

    def wait(self):
        while self.running():
            self.thread.join(0.2)

    def _check_stop(self):
        if self._stop.is_set():
            raise ScenarioStop(self._stop_why or "정지", by_user=True)

    def _ask_person(self, text, timeout, fake):
        self._check_stop()
        self.log("사람 확인 기다림: " + text, "w")
        self._set(confirm=text, state="confirm")
        try:
            if self.ask:
                if not self.ask(text, fake):
                    raise ScenarioStop("사람이 정지를 고름", by_user=True)
            else:
                self._confirm.clear()
                t0 = time.time()
                while not self._confirm.wait(0.2):
                    if timeout and time.time() - t0 > timeout:
                        raise ScenarioStop("%.0f초 동안 확인이 없음: %s" % (timeout, text))
                self._check_stop()
                if fake and self.fake_hook:     # 가짜 라인: 사람이 현장에서 할 일을 대신
                    self.fake_hook(fake)
            self.log("확인됨", "ok")
        finally:
            self._set(confirm="", state="running")

    def _take_lock(self):
        try:
            with open(LOCK, encoding="utf-8") as f:
                info = json.load(f)
            pid = int(info.get("pid", 0))
            if pid != os.getpid() and _pid_alive(pid):
                raise Refused("다른 곳에서 시나리오가 돌고 있습니다 (pid %s, %s)" % (pid, info.get("at")))
        except (OSError, ValueError):
            pass
        with open(LOCK, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)

    @staticmethod
    def _drop_lock():
        try:
            with open(LOCK, encoding="utf-8") as f:     # 닫은 뒤에 지움 (Windows는 열린 파일을 못 지움)
                mine = int(json.load(f).get("pid", 0)) == os.getpid()
            if mine:
                os.remove(LOCK)
        except (OSError, ValueError):
            pass

    def _main(self, path, mod, live):
        os.makedirs(LOG_DIR, exist_ok=True)
        fn = os.path.join(LOG_DIR, "scenario_%s_%s%s.log" % (time.strftime("%Y%m%d_%H%M%S"),
                                                            os.path.splitext(os.path.basename(path))[0],
                                                            "" if live else "_누르지않음"))
        self._logf = open(fn, "a", encoding="utf-8")
        self._set(log_file=fn)
        api = self.api = LineAPI(self, self.line, live)
        self.log("%s 시작: %s (%s)" % ("실행" if live else "누르지 않고 실행", self.st["name"], os.path.basename(path)), "s")
        self.log("대상: ST1 %s · ST2 %s · ST3 %s" % (self.line.urls["st1"], self.line.urls["st2"], self.line.urls["st3"]))
        result = "done"
        try:
            if getattr(mod, "AUTO_RESET", True):     # 시나리오마다 시작 전에 라인을 처음 상태로 (지난 실행이 남긴 단계·정지·명령 지움)
                api.reset_all("'%s' 실행 전에 라인을 처음 상태로 되돌립니다." % self.st["name"])
            mod.run(api)
            self.log("끝까지 완료", "ok")
        except ScenarioStop as e:
            result = "stopped" if e.by_user else "failed"
            self._stopped(mod, api, str(e))
        except Exception as e:  # noqa: BLE001 - 시나리오 코드 오류도 전체 정지
            result = "failed"
            tb = traceback.extract_tb(e.__traceback__)
            where = next((f for f in reversed(tb) if os.path.abspath(f.filename) == path), None)
            self._stopped(mod, api, "시나리오 코드 오류: %r%s" % (
                e, " (%s %d줄)" % (os.path.basename(path), where.lineno) if where else ""))
        finally:
            self._set(state=result, waiting="", confirm="")
            self.log("상태: %s · 기록 %s" % ({"done": "완료", "stopped": "정지됨", "failed": "실패로 멈춤"}[result], fn))
            self._logf.close()
            self._logf = None
            if live:
                self._drop_lock()

    def _stopped(self, mod, api, msg):
        self.log(msg, "e")
        self._set(msg=msg, state="aborting")
        self._stop.clear()              # 정지 동작 중에는 정지 플래그로 끊기지 않게
        api._fail = []
        if api.live and not getattr(api, "pressed", 0):
            self.log("시작 전에 멈춤 · 이번 실행에서 아무 버튼도 누르지 않았으므로 정지 명령도 보내지 않음", "w")
            return
        self.log("전체 정지", "w")
        try:
            if callable(getattr(mod, "on_abort", None)):
                mod.on_abort(api)
            else:
                api.stop_all()
        except Exception as e:  # noqa: BLE001
            self.log("on_abort 실패: %r → 기본 전체 정지" % e, "e")
            api.stop_all()


def cfg_urls():
    try:
        with open(os.environ.get("LINE_HMI_CFG") or os.path.join(HERE, "line_hmi.json"), encoding="utf-8") as f:
            return (json.load(f).get("scenario") or {}).get("urls") or {}
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 통합 HMI(브라우저)에서 쓰고 돌리기
import hmac  # noqa: E402
import re  # noqa: E402

NAME_RE = re.compile(r"^[0-9A-Za-z\uac00-\ud7a3_\-]{1,60}\.py$")


def read_scenario(name):
    name = os.path.basename(str(name))
    if not NAME_RE.match(name):
        raise Refused("파일 이름이 맞지 않음: %s" % name)
    p = os.path.join(SCN_DIR, name)
    if not os.path.isfile(p):
        raise Refused("없는 파일: %s" % name)
    with open(p, encoding="utf-8") as f:
        return f.read()


# 시나리오가 쓸 수 있는 것 (가이드 문서와 같음). 이 밖의 것을 쓰면 저장·실행 전에 거른다.
ALLOWED_IMPORTS = {"time", "math", "random", "datetime"}
BANNED_CALLS = {"open", "exec", "eval", "compile", "__import__", "input", "globals", "locals", "setattr", "delattr"}
ALLOWED_ATTRS = {
    "line": {"st1", "st2", "st3", "wait_until", "check", "confirm", "fail_if", "sleep", "log", "stop_all", "reset_all",
             "snapshot", "live", "urls", "comm_loss_s"},
    "st1": {"step", "status", "auto", "manual", "ok", "start", "stop", "reset", "to_st2", "home", "press"},
    "st2": {"step", "control", "stop_req", "warn", "ok", "set_control", "start", "solo_start", "stop", "reset",
            "resume", "home"},
    "st3": {"ready", "running", "done", "hold", "estop_on", "step", "product_present", "sensor1", "inspect_req",
            "result", "robot_ok", "ok", "start", "product", "reset", "estop", "cmd", "inspect"},
}


def check_code(name, code):
    """문법 검사 + run(line) 있는지 + 허용된 것만 쓰는지. 틀리면 Refused(몇째 줄)"""
    try:
        tree = ast.parse(code, filename=name)
    except SyntaxError as e:
        raise Refused("문법 오류 %d줄: %s  %s" % (e.lineno or 0, e.msg, (e.text or "").strip()))
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        raise Refused("run(line) 함수가 없습니다")
    errs = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            bad = [a.name for a in n.names if a.name.split(".")[0] not in ALLOWED_IMPORTS]
            if bad:
                errs.append("%d줄: import %s 는 못 씀 (가능: %s)" % (n.lineno, ", ".join(bad), ", ".join(sorted(ALLOWED_IMPORTS))))
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                errs.append("%d줄: from %s import 는 못 씀 (가능: %s)" % (n.lineno, n.module, ", ".join(sorted(ALLOWED_IMPORTS))))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in BANNED_CALLS:
            errs.append("%d줄: %s() 는 못 씀" % (n.lineno, n.func.id))
        elif isinstance(n, ast.Attribute):
            if n.attr.startswith("_"):
                errs.append("%d줄: 밑줄로 시작하는 내부 이름 .%s 는 못 씀" % (n.lineno, n.attr))
                continue
            v = n.value
            owner = None
            if isinstance(v, ast.Name) and v.id in ALLOWED_ATTRS:
                owner = v.id
            elif isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name) and v.value.id == "line" \
                    and v.attr in ("st1", "st2", "st3"):
                owner = v.attr
            if owner and n.attr not in ALLOWED_ATTRS[owner]:
                errs.append("%d줄: %s.%s 는 없는 기능 (가능: %s)" % (n.lineno, owner, n.attr,
                                                            " ".join(sorted(ALLOWED_ATTRS[owner]))))
    if errs:
        raise Refused("시나리오에 쓸 수 없는 것이 있습니다 (시나리오_작성_가이드.md 참고)\n  - " + "\n  - ".join(errs[:10]))


def save_scenario(name, code):
    name = os.path.basename(str(name))
    if not name.endswith(".py"):
        name += ".py"
    if not NAME_RE.match(name) or name.startswith("_"):
        raise Refused("파일 이름은 한글·영문·숫자·_·- 로, _로 시작하지 않게 (예: 20_제품2개.py)")
    code = str(code).replace("\r\n", "\n")
    check_code(name, code)
    p = os.path.join(SCN_DIR, name)
    if os.path.isfile(p):                      # 이전 판은 .history 에 남김
        h = os.path.join(SCN_DIR, ".history")
        os.makedirs(h, exist_ok=True)
        with open(p, encoding="utf-8") as f:
            old = f.read()
        if old != code:
            with open(os.path.join(h, "%s_%s" % (time.strftime("%Y%m%d_%H%M%S"), name)), "w", encoding="utf-8") as f:
                f.write(old)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(code)
    return name


class WebScenarios:
    """통합 HMI 서버용: 파일 읽기·저장, 실제/누르지 않음/가짜 라인 실행. 저장·실제 실행은 편집 비밀번호."""

    def __init__(self, runner, live_urls, key=""):
        self.r = runner
        self.live_line = Line(live_urls)
        self.key = str(key or "")
        self.fake = None
        self.r.line = self.live_line

    def need_key(self, key):
        if not self.key:
            return
        if not hmac.compare_digest(str(key or ""), self.key):
            raise Refused("편집 비밀번호가 틀립니다")

    def start(self, name, mode, key=""):
        """mode: live(실제 라인) / nopress(실제 값 읽기만) / fake(가짜 라인)"""
        if self.r.running():
            raise Refused("이미 시나리오가 돌고 있습니다: " + self.r.st["name"])
        if mode == "live":
            self.need_key(key)
        path = find_scenario(os.path.basename(str(name)))
        if mode == "fake":
            import fake_line
            if self.fake:
                self.fake.shutdown()
            self.fake = fake_line.start_all()
            self.r.line = Line(FAKE_URLS)
            self.r.fake_hook = self.fake.plant.field
        else:
            self.r.line = self.live_line
            self.r.fake_hook = None
        self.r.start(path, live=(mode != "nopress"))
        if mode == "fake":
            self.r.log("가짜 라인으로 실행 (실제 라인은 건드리지 않음)", "w")
        return mode

    def status(self):
        d = self.r.status()
        d["target"] = "가짜 라인" if self.r.line is not self.live_line else "실제 라인"
        return d
