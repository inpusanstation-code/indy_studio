"""
같이 쓰는 로봇 (ST3) 제어권 넘겨받기·돌려주기
------------------------------------------
ST3 로봇(192.168.3.4)은 팀 ST3 Gateway(192.168.3.181:8080)와 Conty 도 쓴다.
IndyDCP3 는 여러 곳이 동시에 붙을 수 있어서 컨트롤러가 막아 주지 않는다 → Studio 가 스스로 지킨다.

- 연결 전: 로봇이 쉬는지(op_state·is_in_motion·Conty 프로그램), Gateway 가 로봇을 쓰는지(/api/state) 확인
- 연결 중: 1초마다 같은 것을 보고, 남이 로봇을 쓰기 시작하면 Studio 동작을 멈추고 연결을 놓는다
- 해제: Studio 가 시작한 조그·프로그램만 멈춘다. 로봇·Gateway 에는 설정을 하나도 쓰지 않는다
Gateway 에는 GET /api/state 만 보낸다 (명령·설정 변경 없음).
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from typing import Optional, Tuple

from .log import LOG

# 남이 로봇을 쓰는 중으로 보는 op_state: MOVING, TEACHING(직접교시), TELE_OP(조그), TRAJ_MOVING
BUSY_OPS = {6: "움직이는 중", 7: "직접교시 중", 17: "조그(텔레옵) 중", 18: "궤적 이동 중"}
GW_REQ_KEYS = {"req_assemble": "조립 301", "req_load": "적재 302", "req_sort_pass": "합격 분류 303",
               "req_sort_ng": "불량 분류 303", "req_mark": "마킹 304"}


def gateway_state(url: str, timeout: float = 3.0) -> Tuple[Optional[dict], str]:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/state", timeout=timeout) as f:
            return json.loads(f.read().decode("utf-8")), ""
    except Exception as e:
        return None, str(e)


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


# ST3 Gateway 가 돌 수 있는 PC (앞쪽 우선). 12/14 Dan: .41 → .181 → .42(Studio PC 대기 Gateway)
try:  # 12/16 ST3 PC IP 가 DHCP 로 바뀜(.181 → .197): MAC 으로 지금 주소도 같이 봄
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "line_hmi"))
    from st3_gw_ctl import resolve as _gw_resolve
except Exception:  # noqa: BLE001
    def _gw_resolve(u):
        return u


def st3_gateways():
    """Studio 를 켜 둔 동안 이 PC·ST3 PC 의 IP 가 바뀌어도 따라가게 쓸 때마다 구함 (12/21)"""
    base = ["http://192.168.3.41:8080", "http://192.168.3.181:8080", "http://%s:8080" % _self_ip()]
    return list(dict.fromkeys([_gw_resolve(u) for u in base] + base))


def _gw_urls(url: str):
    """설정값(쉼표로 여러 개 가능). 예전 기본값(.181 하나)이면 세 곳 목록으로 봄"""
    urls = [u.strip().rstrip("/") for u in (url or "").split(",") if u.strip()]
    if urls == ["http://192.168.3.181:8080"]:
        return st3_gateways()
    return urls


def _holding(st: dict) -> bool:
    """그 Gateway 가 PLC(주·엘리베이터)나 로봇을 실제로 잡고 있나"""
    return bool((st.get("main") or {}).get("ok") or (st.get("elev") or {}).get("ok")
                or (st.get("robot") or {}).get("connected"))


def find_gateway(url: str, timeout: float = 3.0) -> Tuple[Optional[dict], str, str]:
    """(상태, 그 주소, 오류). PLC·로봇을 잡고 있는 Gateway 를 앞쪽 우선으로 고름.
    응답만 하고 아무것도 못 잡은 곳은 다른 곳이 없을 때만. 아무도 응답 없으면 (None, "", 오류)"""
    spare, errs = None, []
    for u in _gw_urls(url):
        st, err = gateway_state(u, timeout)
        if st is None:
            errs.append(f"{u.replace('http://', '')}: {err}")
            continue
        if _holding(st):
            return st, u, ""
        spare = spare or (st, u)
    if spare:
        return spare[0], spare[1], ""
    return None, "", "; ".join(errs)


def gateway_busy(st: dict) -> str:
    """Gateway 가 로봇을 쓰고 있거나 곧 쓸 이유 (빈 문자열 = 쉬는 중)"""
    rb = st.get("robot") or {}
    if rb.get("busy"):
        return f"Gateway가 로봇 사용 중 ({rb.get('task') or rb.get('plc_job') or rb.get('web_job') or 'busy'})"
    for k in ("task", "plc_job", "web_job"):
        if rb.get(k):
            return f"Gateway 로봇 작업 진행 중 ({k}={rb.get(k)})"
    main = st.get("main") or {}
    reqs = [n for k, n in GW_REQ_KEYS.items() if main.get(k)]
    if reqs:
        return "PLC40이 로봇 JOB 요청 중: " + ", ".join(reqs)
    sig = [f"{s.get('label')} {s.get('job')}" for s in (st.get("signals") or []) if s.get("req")]
    if sig:
        return "PLC40이 로봇 JOB 요청 중: " + ", ".join(sig)
    return ""


def robot_busy(indy) -> str:
    """컨트롤러 기준: 남(Conty·티치펜던트·Gateway)이 로봇을 쓰는 중인지"""
    rd = indy.get_robot_data()
    op = int(rd.get("op_state", -1))
    if op in BUSY_OPS:
        return f"로봇이 {BUSY_OPS[op]} (op_state {op})"
    try:
        if indy.get_motion_data().get("is_in_motion"):
            return "로봇이 움직이는 중"
    except Exception:
        pass
    try:
        ps = indy.get_program_data().get("program_state")
        if ps not in (None, 0, "0", "IDLE", "PROG_IDLE"):
            return f"컨트롤러(Conty) 프로그램 실행 중 (program_state {ps})"
    except Exception:
        pass
    return ""


def takeover_check(robot, force_no_gateway: bool = False) -> str:
    """연결 직후(아무 명령도 보내기 전) 제어권을 가져와도 되는지. 빈 문자열 = 가능"""
    try:
        why = robot_busy(robot.indy)
    except Exception as e:
        return f"로봇 상태 읽기 실패: {e}"
    if why:
        return why
    url = robot.cfg.gateway_url
    if url:
        st, base, err = find_gateway(url)
        if st is None:
            if not force_no_gateway:
                where = ", ".join(u.replace("http://", "") for u in _gw_urls(url))
                return f"GATEWAY_UNREACHABLE: ST3 Gateway({where}) 상태를 못 읽었습니다 ({err})"
        else:
            why = gateway_busy(st)
            if why:
                return f"{why} [Gateway {base.replace('http://', '')}]"
    return ""


class SharedWatch:
    """Studio 가 같이 쓰는 로봇을 잡고 있는 동안 남이 쓰기 시작하는지 감시"""

    def __init__(self, manager, rid: str):
        self.m, self.rid = manager, rid
        self._stop = threading.Event()
        self.since = time.time()
        self.note = ""
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        r = self.m.robots[self.rid]
        gw_fail = 0
        last_mine = time.time()
        while not self._stop.wait(1.0):
            if not r.connected:
                return
            if r.owner or self.m.runners[self.rid].running:
                last_mine = time.time()
            why = ""
            url = r.cfg.gateway_url
            if url:
                st, _base, err = find_gateway(url, timeout=1.5)
                if st is None:
                    gw_fail += 1
                    self.note = f"Gateway 상태 못 읽음 ({gw_fail}회)"
                else:
                    gw_fail, self.note = 0, ""
                    why = gateway_busy(st)
            if not why and time.time() - last_mine > 2.5:
                try:   # Studio 가 움직이지 않는데 로봇이 움직이면 = 남이 움직이는 것
                    why = robot_busy(r.indy)
                except Exception:
                    why = ""
            if why:
                LOG.warn(self.rid, f"다른 곳이 로봇을 쓰기 시작함 → Studio 제어 해제: {why}")
                self.m.release_shared(self.rid, reason=why)
                return
