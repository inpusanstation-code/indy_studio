"""ST3 Gateway 선택 (ST3 HMI .43 의 /st3 화면에서)
--------------------------------------------------
- .41·.181: 원격으로 켜고 끌 수 없음 → 상태(응답·PLC·로봇 잡음)만 보여 줌
- .42(이 PC 대기 Gateway, D:\\HSJ\\Project\\ST3_Gateway_대기\\standby.py):
    auto : .41·.181 이 둘 다 20초 넘게 Gateway 없을 때만 켬, 돌아오면 끔 (기본)
    now  : 지금 바로 켬 — .41·.181 이 PLC·로봇을 잡고 있지 않을 때만 (standby.py 가 다시 확인)
    off  : .42 쓰지 않음 — 켜져 있으면 쓰던 비트를 끄고 정상 종료
- 로봇 작업·PLC 요청 중이면 .42 를 끄지 않음
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

STANDBY_DIR = Path(r"D:\HSJ\Project\ST3_Gateway_대기")
MODE_FILE = STANDBY_DIR / "standby_mode.json"
STATE_FILE = STANDBY_DIR / "standby_state.json"
PICK_FILE = STANDBY_DIR / "st3_select.json"      # {"pick": "auto" | base url} 화면에서 고른 Gateway
PYTHON = r"C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe"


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
# 12/21 Dan: IP 가 자주 바뀌니 화면엔 PC 이름만(지금 IP 는 옆에 작게). 앞 두 주소는 MAC 으로 찾는 PC 의 이름표(키)일 뿐.
GATEWAYS = [("http://192.168.3.41:8080", "ST3 작업 PC"),
            ("http://192.168.3.181:8080", "ST3 PC"),
            ("http://%s:8080" % SELF_IP, "Studio PC 대기")]
STUDIO_KEY = "studio"   # 화면·선택 파일에서 Studio PC 를 가리키는 고정 이름 (IP 는 실행할 때 SELF_IP)
LOCAL = "http://%s:8080" % SELF_IP
_SELF_T = [time.time()]


def refresh_self(max_age=5.0):
    """프로그램이 켜져 있는 동안 이 PC IP 가 바뀌어도(DHCP) Studio PC 주소를 따라가게 함 (12/21).
    네트워크가 잠깐 끊겨 IP 를 모르면 마지막으로 알던 주소를 그대로 씀."""
    global SELF_IP, LOCAL
    if time.time() - _SELF_T[0] < max_age:
        return
    _SELF_T[0] = time.time()
    ip = _self_ip()
    if ip != SELF_IP and ip != "127.0.0.1":
        SELF_IP, LOCAL = ip, "http://%s:8080" % ip
        GATEWAYS[2] = (LOCAL, GATEWAYS[2][1])
REQ_KEYS = {"req_assemble": "조립", "req_load": "적재", "req_inspect": "검사", "req_sort_pass": "합격 분류",
            "req_sort_ng": "불량 분류", "req_mark": "마킹", "req_elev_receive": "엘리베이터 수취", "req_elev_home": "엘리베이터 원위치"}


def _state(base, timeout=2.0):
    try:
        with urllib.request.urlopen(base + "/api/state", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def _holding(j):
    return bool(j and ((j.get("main") or {}).get("ok") or (j.get("elev") or {}).get("ok")
                       or (j.get("robot") or {}).get("connected")))


def busy_reason(j):
    """이 Gateway 를 지금 끄면 안 되는 이유 (빈 문자열 = 끌 수 있음)"""
    if not j:
        return ""
    rb = j.get("robot") or {}
    if rb.get("busy") or rb.get("task") or rb.get("plc_job") or rb.get("web_job"):
        return "로봇 작업 중 (%s)" % (rb.get("task") or rb.get("plc_job") or rb.get("web_job") or "동작 중")
    m = j.get("main") or {}
    reqs = [n for k, n in REQ_KEYS.items() if m.get(k)]
    if reqs:
        return "PLC 요청 처리 중: " + ", ".join(reqs)
    if m.get("running") and not m.get("hold"):
        return "사이클 진행 중 (보류 또는 대기일 때 바꿀 수 있음)"
    return ""


def standby_running():
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process -Filter \"name='python.exe' or name='pythonw.exe'\" | "
                              "? CommandLine -match 'standby\\.py' | % ProcessId"],
                             capture_output=True, text=True, timeout=8, creationflags=0x08000000)
        return bool(out.stdout.strip())
    except Exception:  # noqa: BLE001
        return False


def start_standby():
    subprocess.Popen([PYTHON, str(STANDBY_DIR / "standby.py")], cwd=str(STANDBY_DIR),
                     creationflags=0x08000000 | 0x00000008)  # CREATE_NO_WINDOW | DETACHED_PROCESS


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def status():
    refresh_self()
    gws = []
    for base, label in GATEWAYS:
        now = resolve(base)
        j = _state(now)
        gws.append({"base": base, "key": _key(base), "label": label, "ip": now.split("//")[1].split(":")[0], "answer": j is not None, "holding": _holding(j),
                    "plc": bool(j and (j.get("main") or {}).get("ok")),
                    "robot": bool(j and (j.get("robot") or {}).get("connected")),
                    "busy": busy_reason(j), "estop": bool(j and j.get("estop"))})
    st = _read(STATE_FILE)
    pick = get_pick()
    return {"gateways": gws, "mode": _read(MODE_FILE).get("mode", "auto"), "pick": pick, "pick_key": _key(pick),
            "pick_name": dict(GATEWAYS).get(pick, "자동"),
            "standby_running": standby_running(), "standby_role": st.get("role", ""), "standby_t": st.get("t", ""),
            "t": time.strftime("%H:%M:%S")}


def set_mode(mode):
    """(성공, 메시지)"""
    refresh_self()
    if mode not in ("auto", "now", "off"):
        return False, "모르는 선택: %s" % mode
    if mode in ("off", "auto"):
        why = busy_reason(_state(LOCAL))
        if why and _holding(_state(LOCAL)):
            # auto 로 바꿔도 .41·.181 이 살아 있으면 .42 가 꺼질 수 있음
            others = [b for b, _ in GATEWAYS[:2] if _holding(_state(resolve(b)))]
            if mode == "off" or others:
                return False, "Studio PC 대기 Gateway가 지금 " + why + " → 끝난 뒤 바꾸세요"
    if mode == "now":
        others = [lbl for b, lbl in GATEWAYS[:2] if _holding(_state(resolve(b)))]
        if others:
            return False, others[0] + " Gateway가 PLC·로봇을 잡고 있어 Studio PC를 켜지 않습니다"
    MODE_FILE.write_text(json.dumps({"mode": mode, "t": time.strftime("%H:%M:%S")}), encoding="utf-8")
    msg = {"auto": "자동으로 바꿨습니다", "now": "Studio PC 대기 Gateway를 켭니다 (몇 초 걸림)",
           "off": "Studio PC 대기 Gateway를 끕니다 (쓰던 비트를 끄고 정상 종료)"}[mode]
    if mode != "off" and not standby_running():
        start_standby()
        msg += " · 대기 실행기 다시 켬"
    return True, msg


def _key(base):
    return STUDIO_KEY if base == LOCAL else base


def _norm(pick):
    """선택 값 → 내부 주소. "studio"·SELF·예전 Studio IP 로 저장된 값은 지금 Studio PC 로."""
    refresh_self()
    if pick in (STUDIO_KEY, "http://SELF:8080"):
        return LOCAL
    if pick == "auto" or pick in [b for b, _ in GATEWAYS[:2]]:
        return pick
    if pick.startswith("http://192.168.3.") and pick.endswith(":8080"):
        return LOCAL            # IP 가 바뀌기 전에 저장된 Studio PC 주소
    return ""


def get_pick():
    return _norm(str(_read(PICK_FILE).get("pick", "auto"))) or "auto"


def name_of(url):
    """지금 쓰는 Gateway 주소 → PC 이름 (모르면 빈칸)"""
    refresh_self()
    for base, label in GATEWAYS:
        if url and url in (base, resolve(base)):
            return label
    return ""


# 12/16: 공유기 DHCP 로 ST3 PC IP 도 바뀜(.181 → .197). 원래 주소 → 그 PC 랜카드 MAC, ARP 표에서 지금 IP 를 찾아 씀.
GW_MAC = {"http://192.168.3.41:8080": "94-c6-91-5f-ce-4c", "http://192.168.3.181:8080": "94-c6-91-5f-bd-68"}
_ARP = {"t": 0.0, "map": {}}


def _arp_map():
    import subprocess
    import time as _t
    if _t.time() - _ARP["t"] > 20:
        m = {}
        try:
            out = subprocess.run(["arp", "-a"], capture_output=True, timeout=5,
                                 creationflags=0x08000000 if os.name == "nt" else 0).stdout.decode("cp949", "replace")
            for line in out.splitlines():
                p = line.split()
                if len(p) >= 2 and p[0].count(".") == 3 and "-" in p[1]:
                    m[p[1].lower()] = p[0]
        except Exception:  # noqa: BLE001
            pass
        _ARP.update(t=_t.time(), map=m)
    return _ARP["map"]


def resolve(base):
    """원래 주소(.41/.181) 를 그 PC 의 지금 IP 주소로. 모르면 그대로."""
    mac = GW_MAC.get(base)
    ip = mac and _arp_map().get(mac)
    return "http://%s:8080" % ip if ip else base


def bases_for(pick=None):
    """화면·통합 HMI·시나리오가 볼 주소 목록 (IP 가 바뀐 PC 는 지금 주소로)"""
    refresh_self()
    pick = pick or get_pick()
    return [resolve(b) for b, _ in GATEWAYS] if pick == "auto" else [resolve(pick)]


def set_pick(pick):
    """.41 / .181 / .42 / auto 중 하나를 고름. (성공, 메시지)"""
    raw, pick = pick, _norm(pick)
    if not pick:
        return False, "모르는 선택: %s" % raw
    label = dict(GATEWAYS).get(pick, "자동 (ST3 작업 PC → ST3 PC → Studio PC)")
    local = _state(LOCAL)
    if pick != LOCAL and pick != "auto" and _holding(local):
        why = busy_reason(local)
        if why:
            return False, "Studio PC 대기 Gateway가 지금 " + why + " → 끝난 뒤 바꾸세요"
    if pick == LOCAL:
        others = [lbl for b, lbl in GATEWAYS[:2] if _holding(_state(resolve(b)))]
        if others:
            return False, others[0] + " Gateway가 장비를 잡고 있어 Studio PC를 켤 수 없습니다 (그 PC에서 먼저 끄세요)"
        ok, msg = set_mode("now")
    elif pick == "auto":
        ok, msg = set_mode("auto")
    else:
        ok, msg = set_mode("off")
    if not ok:
        return ok, msg
    PICK_FILE.write_text(json.dumps({"pick": _key(pick), "t": time.strftime("%H:%M:%S")}), encoding="utf-8")
    note = ""
    if pick not in (LOCAL, "auto") and not _holding(_state(resolve(pick))):
        note = " · 주의: %s 에 Gateway가 돌고 있지 않습니다. 그 PC에서 켜야 합니다" % label
    return True, label + " 선택. " + msg + note
