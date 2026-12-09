"""
'신호가 오면 동작' 겹침 경고 + 신호 이름 '동작' 시험 (가상 PLC · 가상 로봇, 원본 설정·프로젝트는 복사본 사용)
    python tests/test_trigger_check.py
"""
import copy
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="trig_test_")
import core.config as config  # noqa: E402

shutil.copyfile(config.SETTINGS_PATH, os.path.join(TMP, "settings.json"))
shutil.copytree(os.path.join(BASE, "projects"), os.path.join(TMP, "projects"))
config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.trigger_check import find_overlaps  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=20.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.03)
    return False


def sig(name, source, address, action, program="", plc=""):
    return {"enabled": True, "name": name, "source": source, "address": address, "plc": plc,
            "action": action, "program": program, "loop": False}


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rc = m.settings.robot("R2")
    rc.k2.enabled = True
    base_sigs = [dict(vars(s)) if not isinstance(s, dict) else s for s in rc.signals]
    print("1. 지금 설정 (K2 사용 + START/STOP/HOME 프로그램 없음)")
    w = api.trigger_overlaps(None)["warnings"]
    check("겹침 없음", w == [], str(w))

    print("2. 어제처럼 X101 → JOB201 실행 규칙을 추가하면")
    sigs = base_sigs + [sig("Sensor2", "plc", "X101", "run", "IndyProg_SEQ_ST2_JOB201.py")]
    w = api.trigger_overlaps({"rid": "R2", "signals": sigs})["warnings"]
    check("같은 프로그램 2곳 경고", any("같은 프로그램" in x and "2곳" in x for x in w), str(w))
    check("K2 사용 중 run 경고", any("K2 핸드셰이크를 쓰는데" in x and "Sensor2" in x for x in w), str(w))
    check("저장 안 한 값으로만 검사 (설정은 그대로)", not any(getattr(s, "name", "") == "Sensor2" for s in rc.signals))

    print("3. 같은 주소")
    sigs = base_sigs + [sig("REQ감시", "plc", "D1040", "stop", plc="ST_PLC")]
    w = api.trigger_overlaps({"rid": "R2", "signals": sigs})["warnings"]
    check("K2 JOB_REQ 주소(D1040)와 겹침 경고", any("D1040" in x and "2곳" in x for x in w), str(w))
    sigs = base_sigs + [sig("A", "robot_di", "8", "home")]
    w = api.trigger_overlaps({"rid": "R2", "signals": sigs})["warnings"]
    check("로봇 DI8 두 규칙 겹침 경고", any("robot_di 8" in x for x in w), str(w))

    print("4. K2 끄면 K2 관련 경고 없음")
    k2 = dict(vars(rc.k2))
    k2["enabled"] = False
    sigs = base_sigs + [sig("Sensor2", "plc", "X101", "run", "IndyProg_SEQ_ST2_JOB201.py")]
    w = api.trigger_overlaps({"rid": "R2", "k2": k2, "signals": sigs})["warnings"]
    check("경고 없음", not any("K2" in x for x in w) and not any("같은 프로그램" in x for x in w), str(w))

    print("5. 신호 이름 '동작' 칸")
    io = copy.deepcopy(m.projects.load()["io_names"])
    io["GO_201"] = {"source": "plc", "address": "M500", "desc": "", "action": "run", "target": "ST2_JOB201"}
    w = api.trigger_overlaps({"io_names": io})["warnings"]
    check("신호 이름 run + K2 JOB 201 → 같은 프로그램·K2 경고",
          any("같은 프로그램" in x and "GO_201" in x for x in w) and any("GO_201" in x and "K2" in x for x in w), str(w))
    bad = dict(io)
    bad["X"] = {"source": "robot_do", "address": "3", "action": "home", "target": "R2"}
    check("robot_do 에 동작 → 저장 거부", not api.io_names_save(bad).get("ok", True) or "robot_do" in str(api.io_names_save(bad)))
    bad = dict(io)
    bad["X"] = {"source": "plc", "address": "M1", "action": "run", "target": "없는순서"}
    r = api.io_names_save(bad)
    check("없는 순서 → 저장 거부", r.get("ok") is False and "없습니다" in r.get("msg", ""), str(r.get("msg")))
    io2 = copy.deepcopy(m.projects.load()["io_names"])
    io2["GO_HOME"] = {"source": "plc", "address": "M500", "desc": "시험", "action": "home", "target": "R2"}
    r = api.io_names_save(io2)
    check("HOME 동작 저장", r.get("ok"), r.get("msg"))
    saved = m.projects.load()["io_names"]
    check("기존 신호 그대로 + 동작 저장됨", saved.get("SLIDE_END", {}).get("address") == "3"
          and saved["GO_HOME"]["action"] == "home" and "action" not in saved["SLIDE_END"], str(saved))
    check("io_triggers", [x["name"] for x in m.projects.io_triggers()] == ["GO_HOME"])

    print("6. 신호 감시가 신호 이름 동작을 실행 (가상 PLC + 가상 로봇)")
    rc.simulation = True
    rc.enabled = True
    ok, msg = m.connect("R2")
    check("가상 로봇 연결", ok, msg)
    rb = m.robots["R2"]
    home = list(rc.home_jpos)
    away = [home[0] + 20] + home[1:]
    m.run_program("R2", "t", [{"type": "movej", "jpos": away}])
    wait(lambda: not m.runners["R2"].running)
    m.plc.write("M500", 0)
    api.router_enable(True)
    time.sleep(0.4)
    m.plc.write("M500", 1)
    check("M500 ↑ → HOME", wait(lambda: max(abs(a - b) for a, b in zip(rb.current_q(), home)) < 0.6, 30))
    api.router_enable(False)
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
