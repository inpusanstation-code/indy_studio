"""
PLC 정지 비트(job_pause, ST2 = M3003)로 JOB 일시정지·이어가기 시험 (가상 로봇 + 가상 PLC)
    python tests/test_k2_pause.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="k2pause_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from program import pyfile  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=10.0):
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
    rc.simulation, rc.enabled = True, True
    k = rc.k2
    check("ST2 기본 정지 비트 M3003", k.job_pause == "M3003", k.job_pause)
    home = list(rc.home_jpos)
    q2 = list(home); q2[0] += 40
    cmds = [{"type": "home"}, {"type": "movej", "jpos": q2, "vel": 10}, {"type": "wait", "sec": 1.0}, {"type": "home"}]
    f = os.path.basename(pyfile.export_program("k2pause_201", cmds, "Indy7", "", folder=config.PROGRAM_DIR))
    k.enabled, k.check_enabled = True, False
    k.job_programs = {"201": f, "202": f}
    k.job_timeouts_ms = {"201": 0, "202": 0}
    m.settings.save()
    ok, msg = m.connect(rid)
    assert ok, msg
    m.k2.refresh()
    plc, rd, r = m.plc, m.plc.read, m.robots[rid]

    def moving():
        return bool(r.indy.get_motion_data().get("is_in_motion"))

    print("1. JOB 중 정지 → 로봇 멈춤, 풀면 이어서 완료")
    check("READY", wait(lambda: rd(k.job_ready) == 1))
    plc.write(k.cycle_id, 7); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("BUSY", wait(lambda: rd(k.job_busy) == 1))
    check("이동 시작", wait(moving, 10))
    plc.write("M3003", 1)
    check("정지 → 움직임 멈춤", wait(lambda: not moving(), 3))
    q_stop = r.current_q()
    time.sleep(2.0)
    check("정지 중 그대로", not moving() and max(abs(a - b) for a, b in zip(q_stop, r.current_q())) < 0.5)
    check("정지 중 BUSY 유지, DONE 아님", rd(k.job_busy) == 1 and rd(k.job_done) == 0)
    check("정지 중 오류 없음", rd(k.job_error) == 0 if k.job_error else m.k2.ch[rid].state == "BUSY", m.k2.ch[rid].state)
    plc.write("M3003", 0)
    check("풀면 다시 움직임", wait(moving, 3))
    check("DONE", wait(lambda: rd(k.job_done) == 1, 60))
    check("HOME 도착", max(abs(a - b) for a, b in zip(home, r.current_q())) < 0.5)
    plc.write(k.job_req, 0)
    check("READY 복귀", wait(lambda: rd(k.job_ready) == 1))

    print("2. 대기(wait) 중 정지 → 시간 멈춤")
    plc.write(k.cycle_id, 8); plc.write(k.job_req, 1)
    check("wait 명령 도달", wait(lambda: m.runners[rid].state.get("index") == 2, 30))
    plc.write("M3003", 1); time.sleep(2.5)
    check("정지 중 wait 안 끝남", m.runners[rid].state.get("index") == 2 and rd(k.job_done) == 0)
    plc.write("M3003", 0)
    check("DONE", wait(lambda: rd(k.job_done) == 1, 60))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)

    print("3. 정지 중에 들어온 요청 → 풀리면 시작")
    plc.write("M3003", 1)
    plc.write(k.cycle_id, 9); plc.write(k.job_req, 1)
    time.sleep(1.0)
    check("정지 중 시작 안 함", rd(k.job_busy) == 0 and not m.runners[rid].running)
    plc.write("M3003", 0)
    check("풀리면 BUSY", wait(lambda: rd(k.job_busy) == 1, 3))
    check("DONE", wait(lambda: rd(k.job_done) == 1, 60))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)

    m.k2.stop() if hasattr(m.k2, "stop") else None
    print(f"\n결과: OK {len(PASS)} / NG {len(FAIL)}")
    os._exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
