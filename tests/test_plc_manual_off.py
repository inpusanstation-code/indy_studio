"""
[해제] 버튼 시험: 수동 해제하면 자동 재연결(3초마다)이 다시 붙이지 않아야 함
    python tests/test_plc_manual_off.py
가짜 MC 서버(tests/test_proclog.py 의 FakeMain)에 실제 PlcLink 로 연결한다.
"""
import importlib.util
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
spec = importlib.util.spec_from_file_location("tp", os.path.join(BASE, "tests", "test_proclog.py"))
tp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tp)          # 임시 폴더 설정 + FakeMain

from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def main():
    f1 = tp.FakeMain("127.0.0.31", 5031)
    f2 = tp.FakeMain("127.0.0.31", 5032)
    m = RobotManager(virtual_plc=False)
    api = Api(m)
    for r in m.settings.data.robots:
        r.enabled = False
    m.settings.save()
    api.save_plc({**m.settings.as_dict()["plc"], "ip": "127.0.0.31", "port": 5031, "enabled": True}, True)  # 자동 연결 + 신호 감시
    r = api.plc_connect()
    check("기본 PLC 연결", r["ok"], r.get("msg"))
    api.plcs_save([{"name": "MAIN", "enabled": True, "ip": "127.0.0.31", "port": 5032}])
    end = time.time() + 3
    while time.time() < end and not m.plc.ok("MAIN:"):
        time.sleep(0.05)
    check("추가 PLC 연결", m.plc.ok("MAIN:"))
    time.sleep(0.5)

    api.plc_disconnect()
    time.sleep(4.5)                  # 자동 재연결 주기(3초)보다 길게
    st = api.status()
    check("기본 PLC [해제] → 4.5초 뒤에도 끊긴 상태", not m.plc.connected and st["plc"]["manual_off"], str(st["plc"]))
    ev = [e["name"] for e in m.plog.events(0, 999)]
    check("고장이 아니라 수동 해제로 기록", "PLC_DISCONNECT" in ev and (13001, "plc") not in m.plog.active, str(ev[-5:]))

    api.plc_disconnect("MAIN")
    time.sleep(4.0)
    check("추가 PLC [해제] → 다시 안 붙음", not m.plc.ok("MAIN:") and (13001, "plc:MAIN") not in m.plog.active)

    r = api.plc_connect()
    check("[연결] → 다시 연결, 수동 해제 풀림", r["ok"] and m.plc.connected and not api.status()["plc"]["manual_off"], r.get("msg"))
    r = api.plc_connect("MAIN")
    check("추가 PLC [연결]", r["ok"] and m.plc.ok("MAIN:"), r.get("msg"))

    time.sleep(0.6)                  # 공정 로그 감시(0.25초)가 연결된 상태를 한 번 보게
    m.plc.primary.cfg.port = 5039    # 진짜 끊김 흉내: 아무도 안 듣는 포트 → 재연결 실패가 이어짐
    m.plc.primary._fail(Exception("시험: 통신 끊김"))
    time.sleep(0.6)
    check("진짜 끊김은 고장(FAULT)으로 기록", (13001, "plc") in m.plog.active, str([(e["name"], e["level"], e["msg"][:50]) for e in m.plog.events(0, 999)][-4:]) + str(m.plc.connected))
    m.plc.primary.cfg.port = 5031    # PLC 다시 살아남
    end = time.time() + 6
    while time.time() < end and not m.plc.connected:
        time.sleep(0.1)
    check("진짜 끊김은 자동 재연결", m.plc.connected)
    m.shutdown()
    f1.close()
    f2.close()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
