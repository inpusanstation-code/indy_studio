"""
PLC 여러 대 시험 (가상 PLC)
    python tests/test_multiplc.py
  - 추가 PLC 목록 저장/검증 (이름·IP:포트 중복 거부), 기본 '읽기만'
  - 'MAIN:D100' 처럼 이름 붙은 디바이스 → 그 PLC 로 분배, 기본 PLC 와 메모리 분리
  - 신호 규칙·K2 JOB·진단 디바이스·PROCESS_STEP·메인 컨트롤 전달에서 PLC 선택
  - 예전 settings.json (plcs 없음) 그대로 읽힘
"""
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="mplctest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.LOG_DIR = TMP
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402
from plc.hub import join_dev, split_dev  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=5.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def main():
    print("0. 예전 settings.json (plcs 없음)")
    with open(config.SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump({"robots": [], "plc": {"enabled": False, "ip": "192.168.3.30", "port": 5010}}, f)
    s = config.SettingsStore().load()
    check("기본 PLC 그대로 + 추가 목록 비어 있음", s.plc.ip == "192.168.3.30" and s.plc.name == "ST_PLC" and s.plcs == [])
    check("이름 분리", split_dev("main:d100") == ("MAIN", "D100") and split_dev("M5") == ("", "M5")
          and join_dev("MAIN", "M1") == "MAIN:M1" and join_dev("", "M1") == "M1")
    os.remove(config.SETTINGS_PATH)

    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    for r in m.settings.data.robots:
        r.enabled = (r.rid == rid)
    m.settings.robot(rid).simulation = True
    m.settings.save()
    H = m.plc

    print("1. 목록 저장·검증")
    main_ = {"name": "main", "enabled": True, "ip": "192.168.3.10", "port": 5011, "plctype": "Q", "commtype": "binary"}
    r = api.plcs_save([main_, dict(main_, name="MAIN")])
    check("이름 중복 거부", not r["ok"])
    r = api.plcs_save([dict(main_, name="ST_PLC")])
    check("기본 PLC 이름과 같으면 거부", not r["ok"])
    r = api.plcs_save([main_, dict(main_, name="ST3")])
    check("같은 IP:포트 거부 (포트 하나 더 열어 달라는 안내)", not r["ok"] and "포트" in r["msg"], r.get("msg"))
    r = api.plcs_save([dict(main_, ip=m.settings.data.plc.ip, port=m.settings.data.plc.port)])
    check("기본 PLC 와 같은 IP:포트 거부", not r["ok"])
    r = api.plcs_save([main_, {"name": "st3_plc", "enabled": True, "ip": "192.168.3.40", "port": 5010}])
    check("저장 (이름 대문자, 기본 읽기만)", r["ok"] and [c.name for c in m.settings.data.plcs] == ["MAIN", "ST3_PLC"]
          and not any(c.allow_write for c in m.settings.data.plcs), r.get("msg"))
    check("둘 다 연결", wait(lambda: H.ok("MAIN:") and H.ok("ST3_PLC:")))
    st = api.status()["plcs"]
    check("상태 목록 3대 (기본 + 2)", [x["name"] for x in st] == ["ST_PLC", "MAIN", "ST3_PLC"] and st[0]["primary"])

    print("2. 이름 붙은 디바이스")
    H.write("M100", 1)
    H.primary.write("D7", 0)
    H.link("MAIN").write("M100", 0)
    check("기본 M100 과 MAIN:M100 은 다른 PLC", H.read("M100") == 1 and H.read("MAIN:M100") == 0)
    check("읽기 전용 PLC 쓰기 막음", H.write("MAIN:M100", 1) is False and H.read("MAIN:M100") == 0)
    check("없는 PLC 이름 → 쓰기 실패", H.write("NOPE:M1", 1) is False)
    try:
        H.read("NOPE:M1")
        check("없는 PLC 읽기 오류", False)
    except KeyError:
        check("없는 PLC 읽기 오류", True)
    lst = [dict(vars(c)) for c in m.settings.data.plcs]
    lst[0]["allow_write"] = True
    api.plcs_save(lst)
    check("쓰기 허용 → 연결 끊지 않고 반영", H.write("MAIN:M100", 1) and H.read("MAIN:M100") == 1 and H.read("M100") == 1)
    check("쓰기 허용 켠 기록", any(e["name"] == "PLC_WRITE_ALLOWED" for e in m.plog.events(0, 999)))
    check("디바이스 테스트 API 도 이름 사용", api.plc_read("MAIN:M100")["value"] == 1 and not api.plc_write("ST3_PLC:M1", 1)["ok"])

    print("3. 신호 규칙: 여러 PLC 동시 감시")
    rc = m.settings.robot(rid)
    d = json.loads(json.dumps(m.settings.as_dict()["robots"][[x.rid for x in m.settings.data.robots].index(rid)]))
    d["signals"] = [{"enabled": True, "name": "MY", "source": "plc", "address": "M300", "action": "stop"},
                    {"enabled": True, "name": "FROM_MAIN", "source": "plc", "plc": "MAIN", "address": "M300", "action": "stop"},
                    {"enabled": True, "name": "FROM_ST3", "source": "plc", "plc": "ST3_PLC", "address": "X10", "action": "stop"}]
    ok, msg = m.apply_robot_config(rid, d)
    check("규칙 저장", ok, msg)
    m.router.start()
    H.write("M300", 0)
    H.write("MAIN:M300", 1)
    H.link("ST3_PLC").write("X10", 1)
    v = None
    check("MAIN·ST3 신호만 ON, 기본 PLC 는 OFF", wait(lambda: (lambda v: v.get(f"{rid}:0") is False and v.get(f"{rid}:1") is True
                                                               and v.get(f"{rid}:2") is True)(m.router.values())), str(m.router.values()))
    H.write("M300", 1)
    H.write("MAIN:M300", 0)
    check("값 바뀌면 각각 따라감", wait(lambda: m.router.values().get(f"{rid}:0") is True and m.router.values().get(f"{rid}:1") is False))
    time.sleep(0.6)                       # 공정 로그 감시(0.25초)가 연결 상태를 한 번 보게
    H.link("ST3_PLC").close()
    check("한 PLC 끊겨도 다른 PLC 신호는 계속", wait(lambda: m.router.values().get(f"{rid}:2") is None
                                                     and m.router.values().get(f"{rid}:0") is True))
    check("추가 PLC 끊김 → 알람 (plc:ST3_PLC)", wait(lambda: (13001, "plc:ST3_PLC") in m.plog.active),
          str([(e["name"], e["msg"]) for e in m.plog.events(0, 999)][-6:]) + str({k: v for k, v in m.plog._prev.items() if "plc_conn" in str(k)}))
    api.plc_reconnect("ST3_PLC")
    check("다시 연결 → 해제", wait(lambda: (13001, "plc:ST3_PLC") not in m.plog.active))
    m.router.stop()
    rc = m.settings.robot(rid)
    check("규칙에 plc 저장됨", rc.signals[1].plc == "MAIN")

    print("4. K2 JOB 핸드셰이크를 다른 PLC 에서")
    d = json.loads(json.dumps(m.settings.as_dict()["robots"][[x.rid for x in m.settings.data.robots].index(rid)]))
    d["k2"]["enabled"] = True
    d["k2"]["plc"] = "MAIN"
    m.robots[rid].connect() if not m.robots[rid].connected else None
    m.apply_robot_config(rid, d)
    m.k2.refresh()
    k2 = m.settings.robot(rid).k2
    check("READY 를 MAIN 에 씀 (기본 PLC 엔 안 씀)", wait(lambda: H.read(f"MAIN:{k2.job_ready}") == 1, 6) and H.read(k2.job_ready) == 0,
          f"{m.k2.ch[rid].state} {m.k2.ch[rid].detail}")
    d["k2"]["enabled"] = False
    m.apply_robot_config(rid, d)
    m.k2.refresh()

    print("5. 진단·PROCESS_STEP·전달 대상")
    c = api.proclog_get()["cfg"]
    c["diag_devices"] = [{"name": "MAIN_ESTOP", "plc": "MAIN", "device": "M700", "level": "ALARM", "code": 14001}]
    c["step_plc"], c["step_device"] = "MAIN", "D2100"
    H.write("MAIN:D2100", 2030)
    api.proclog_save(c)
    H.write("MAIN:M700", 1)
    check("MAIN 진단 디바이스 → 알람", wait(lambda: (14001, "plc:MAIN:M700") in m.plog.active))
    check("MAIN 의 PROCESS_STEP 읽음", wait(lambda: m.plog.step == 2030))
    H.write("M700", 1)
    time.sleep(1.3)
    check("기본 PLC M700 은 상관없음", (14001, "plc:M700") not in m.plog.active)
    H.write("MAIN:M700", 0)
    wait(lambda: (14001, "plc:MAIN:M700") not in m.plog.active)
    r = api.proclog_save({**c, "hmi_enabled": True, "hmi_plc": "MAIN", "hmi_base": "D7000", "hmi_period_ms": 200})
    check("전달 대상 = MAIN (같은 연결 사용) → D7000 블록", wait(lambda: H.read("MAIN:D7001") == 2, 3), str(m.plog.hmi_state))
    check("시험 버튼 (읽기만)", api.proclog_hmi_test({**c, "hmi_plc": "MAIN", "hmi_base": "D7000"})["ok"])
    lst = [dict(vars(x)) for x in m.settings.data.plcs]
    lst[0]["allow_write"] = False
    api.plcs_save(lst)
    time.sleep(0.5)
    check("쓰기 허용 끄면 전달 멈추고 이유 표시", "읽기 전용" in m.plog.hmi_state.get("error", ""), str(m.plog.hmi_state))
    api.proclog_save({**c, "hmi_enabled": False, "step_device": "", "diag_devices": []})

    print("6. 저장·재시작·삭제")
    m.shutdown()
    m2 = RobotManager(virtual_plc=True)
    check("재시작 후 목록 유지·자동 연결", [c.name for c in m2.settings.data.plcs] == ["MAIN", "ST3_PLC"] and wait(lambda: m2.plc.ok("MAIN:")))
    a2 = Api(m2)
    r = a2.plc_add("main", "192.168.3.50", 5011, "Q", "binary")
    check("찾기 결과 추가 (이름 겹치면 _2)", r["ok"] and m2.settings.data.plcs[-1].name == "MAIN_2" and not m2.settings.data.plcs[-1].allow_write, r.get("msg"))
    a2.plcs_save([vars(m2.settings.data.plcs[0])])
    check("목록에서 빼면 연결 닫힘", list(m2.plc.extra) == ["MAIN"])
    m2.shutdown()

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
