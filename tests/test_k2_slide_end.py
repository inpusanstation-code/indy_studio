"""
슬라이드 끝 센서(SLIDE_END) 없을 때 세 가지 설정 시험 (가상 로봇 + 가상 PLC, 실기 불필요)
    python tests/test_k2_gateway.py
PLC 쪽 래더가 할 일을 이 스크립트가 대신한다: CYCLE_ID·JOB_CODE 쓰기 → JOB_REQ → DONE 확인 → REQ OFF.
"""
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="k2test_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP                       # 공정 로그(logs/events)도 임시 폴더로
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")      # 시험 파일이 실제 programs/ 에 남지 않게
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")      # 실제 projects/ 를 건드리지 않음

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


def setup():
    m = RobotManager(virtual_plc=True)
    rid = "R2"
    rc = m.settings.robot(rid)
    rc.simulation = True
    rc.enabled = True
    k2 = rc.k2
    # 시험 프로그램: HOME → 관절 하나 살짝 이동 → HOME
    home = list(rc.home_jpos)
    q2 = list(home); q2[0] += 10
    cmds = [{"type": "home"}, {"type": "movej", "jpos": q2, "vel": 60}, {"type": "home"}]
    f201 = os.path.basename(pyfile.export_program("k2test_201", cmds, "Indy7", "", folder=config.PROGRAM_DIR))
    f202 = os.path.basename(pyfile.export_program("k2test_202", [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR))
    # 1~9: 모든 신호가 있는 배치(ST1 표준 백업안)로 오류·리셋까지 시험. 10~: ST2 래더 담당 주소
    for key, v in config.K2_ST2_ADDR_ST1STD.items():
        setattr(k2, key, v)
    k2.echo_clear_on_idle, k2.check_enabled = False, False
    k2.enabled = True
    k2.job_programs = {"201": f201, "202": f202}
    k2.job_timeouts_ms = {"201": 0, "202": 0}
    m.settings.save()
    ok, msg = m.connect(rid)
    assert ok, msg
    m.k2.refresh()
    return m, rid, k2, (f201, f202)


def prog(name, cmds):
    src = pyfile.export_program(name, cmds, "Indy7", "", folder=config.PROGRAM_DIR)
    fn = f"Indy{'Prog'}_{name}.py".replace("IndyProg_", "IndyProg_")
    dst = os.path.join(config.PROGRAM_DIR, f"IndyProg_{name}.py")
    shutil.move(src, dst)
    return os.path.basename(dst)


def run_job(m, k, code, cyc):
    plc, rd = m.plc, m.plc.read
    plc.write(k.cycle_id, cyc); plc.write(k.job_code, code); plc.write(k.job_req, 1)
    ok = wait(lambda: rd(k.job_done) == 1 or rd(k.job_error) == 1, 30)
    res = "DONE" if rd(k.job_done) == 1 else ("ERROR" if rd(k.job_error) == 1 else "?")
    reason = rd(k.job_reason_code)
    plc.write(k.job_req, 0)
    if res == "ERROR" and k.job_reset:
        time.sleep(0.2); plc.write(k.job_reset, 1); time.sleep(0.2); plc.write(k.job_reset, 0)
    wait(lambda: rd(k.job_ready) == 1)
    return res, reason


def main():
    m, rid, k, files = setup()
    m.projects.program_dir = lambda pid=None: config.PROGRAM_DIR
    wait_on = [{"type": "home"}, {"type": "wait_di", "addr": 3, "state": True, "timeout": 0.5, "label": "SLIDE_END"}, {"type": "home"}]
    f201 = prog("SEQ_JOB201_TANK_INSERT_WHITE", wait_on)
    k.job_programs = {"201": f201, "203": "IndyProg_SEQ_JOB203_REWORK_WHITE.py"}
    check("READY", wait(lambda: m.plc.read(k.job_ready) == 1))

    print("1. stop: 센서 없으면 멈춤")
    k.slide_end_mode = "stop"
    prog("SEQ_JOB203_REWORK_WHITE", [{"type": "home"}])
    res, _ = run_job(m, k, 201, 11)
    check("stop → ERROR", res == "ERROR", res)

    print("2. retry: 재작업 순서가 끝나면 DONE")
    k.slide_end_mode = "retry"
    res, _ = run_job(m, k, 201, 12)
    check("retry 성공 → DONE", res == "DONE", res)
    check("재작업 순서 실행 기록", any("JOB203_REWORK_WHITE" in h["msg"] for h in m.k2.ch[rid].history[-6:]))

    print("3. retry: 재작업도 센서 없으면 멈춤 + 4101")
    prog("SEQ_JOB203_REWORK_WHITE", wait_on)
    res, reason = run_job(m, k, 201, 13)
    check("retry 2번 실패 → ERROR", res == "ERROR", res)
    check("REASON 4101", reason == 4101 or not k.job_reason_code, reason)
    check("logs/slide_end.log 기록", os.path.exists(os.path.join(config.LOG_DIR, "slide_end.log")))

    print("4. ignore: 센서 무시 → DONE (기다림 0.3s)")
    k.slide_end_mode, k.slide_ignore_wait_s = "ignore", 0.3
    t0 = time.time()
    res, _ = run_job(m, k, 201, 14)
    check("ignore → DONE", res == "DONE", res)
    check("기다림 0.3s 이상", time.time() - t0 >= 0.3)

    m.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
