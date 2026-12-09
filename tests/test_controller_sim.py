"""
Indy 컨트롤러 시뮬레이션 모드(파란불) 보호 시험 - 실기 불필요
    python tests/test_controller_sim.py
가짜 '실제 컨트롤러'(sim_mode 를 보고하는 대역)로 다음을 확인한다.
  - 이 앱은 컨트롤러 시뮬레이션 모드를 켤 수 없다 (set_simulation_mode 차단)
  - 컨트롤러가 시뮬레이션 모드면 프로그램·이동·조그·K2 JOB 이 실행되지 않는다 (움직인 척 DONE 금지)
  - '컨트롤러 시뮬레이션 해제' 는 끄기만 하고, 해제 후에는 정상 동작
  - 앱 내부 가상 로봇(--sim)은 컨트롤러에 접속하지 않는다
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="ctrlsim_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP                       # 공정 로그(logs/events)도 임시 폴더로
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")      # 시험 파일이 실제 programs/ 에 남지 않게
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import shutil  # noqa: E402

for _fn in ("IndyProg_K2_ST2_JOB201_template.py", "IndyProg_K2_ST2_JOB202_template.py"):
    shutil.copy(os.path.join(BASE, "programs", _fn), config.PROGRAM_DIR)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")      # 실제 projects/ 를 건드리지 않음

import core.robot as robot_mod  # noqa: E402
from core.sim_indy import SimIndy  # noqa: E402

CALLS = []


class FakeController(SimIndy):
    """IndyDCP3 대역: 실제 컨트롤러처럼 sim_mode 를 보고하고 set_simulation_mode 를 받는다"""
    sim_on = True

    def get_robot_data(self):
        d = super().get_robot_data()
        d["sim_mode"] = FakeController.sim_on
        d["is_robot_connected"] = True
        return d

    def set_simulation_mode(self, enable=True):
        CALLS.append(bool(enable))
        FakeController.sim_on = bool(enable)
        return {"code": 0}


robot_mod.IndyDCP3 = lambda ip, index=0: FakeController(ip, index)
robot_mod.HAVE_NEUROMEKA = True

from core.manager import RobotManager  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=8.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def main():
    m = RobotManager(virtual_plc=True)
    rid = "R2"
    rc = m.settings.robot(rid)
    rc.simulation = False            # '실제' 컨트롤러 경로
    rc.enabled = True                # 이 PC에서 제어
    r = m.robots[rid]
    ok, msg = m.connect(rid)
    print("1. 컨트롤러가 시뮬레이션 모드로 연결됨")
    check("연결은 됨", ok, msg)
    check("ctrl_sim 감지", r.ctrl_sim is True)
    check("status 에 표시", r.status().get("ctrl_sim") is True)
    try:
        r.indy.set_simulation_mode(True)
        blocked = False
    except PermissionError:
        blocked = True
    check("앱에서 시뮬레이션 모드 켜기 차단", blocked and CALLS == [])
    q = list(rc.home_jpos)
    ok, msg = m.run_program(rid, "t", [{"type": "home"}])
    check("프로그램 실행 거부", not ok and "시뮬레이션 모드" in msg, msg)
    ok, msg = r.movej(q)
    check("movej 거부", not ok)
    check("조그 거부", "시뮬레이션" in m.jogs[rid].start("joint", 0, 1, False))

    print("2. K2 JOB 도 실행 안 함")
    k = rc.k2
    # 오류 사유(REASON)까지 보려고 모든 신호가 있는 배치(ST1 표준 백업안)로 시험. ST2 래더 주소 시험은 test_k2_gateway 10~15
    import core.config as _cfg
    for _key, _v in _cfg.K2_ST2_ADDR_ST1STD.items():
        setattr(k, _key, _v)
    k.check_enabled = False
    k.enabled = True
    k.job_programs = {"201": "IndyProg_K2_ST2_JOB201_template.py", "202": "IndyProg_K2_ST2_JOB202_template.py"}
    m.k2.refresh()
    plc = m.plc
    time.sleep(0.3)
    check("READY=0", plc.read(k.job_ready) == 0)
    plc.write(k.cycle_id, 7); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("ERROR 4003, DONE 안 보냄", wait(lambda: plc.read(k.job_reason_code) == 4003) and plc.read(k.job_done) == 0)
    plc.write(k.job_req, 0); time.sleep(0.1)

    print("3. 사람이 '컨트롤러 시뮬레이션 해제'")
    ok, msg = m.disable_controller_sim(rid)
    check("해제 성공 (끄기만 호출)", ok and CALLS == [False], f"{msg} {CALLS}")
    check("ctrl_sim False", r.ctrl_sim is False)
    plc.write(k.job_reset, 1)
    check("RESET 후 READY=1", wait(lambda: plc.read(k.job_ready) == 1))
    plc.write(k.job_reset, 0)
    plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("이제 JOB 201 DONE", wait(lambda: plc.read(k.job_done) == 1, 20))
    plc.write(k.job_req, 0)

    print("4. 실행 중 컨트롤러가 다시 시뮬레이션 모드가 되면")
    FakeController.sim_on = True
    check("폴링으로 감지", wait(lambda: r.ctrl_sim is True, 3))
    check("READY=0", wait(lambda: plc.read(k.job_ready) == 0, 3))
    m.shutdown()

    print("5. 앱 내부 가상 로봇은 컨트롤러에 접속하지 않음")
    made = []
    robot_mod.IndyDCP3 = lambda ip, index=0: made.append(ip) or FakeController(ip, index)
    m2 = RobotManager(virtual_plc=True)
    m2.settings.robot("R1").simulation = True
    m2.settings.robot("R1").enabled = True
    ok, _ = m2.connect("R1")
    check("가상 로봇 연결, 컨트롤러 접속 0회", ok and made == [] and m2.robots["R1"].ctrl_sim is False)
    m2.shutdown()

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
