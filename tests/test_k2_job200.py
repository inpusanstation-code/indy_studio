"""
K2 JOB 200(사전조립, cycle 0 반복)·201 시험 (가상 로봇 + 가상 PLC, 실기 불필요)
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


def main():
    m, rid, k, files = setup()
    plc, rd = m.plc, m.plc.read
    # JOB 200 은 K2 표에 일부러 안 넣음 → IndyProg_SEQ_ST2_JOB200.py 를 찾아 쓰는지
    home = list(m.settings.robot(rid).home_jpos); q = list(home); q[0] += 5
    src = pyfile.export_program("SEQ_JOB200_PACK_WHITE", [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}],
                          "Indy7", "", folder=config.PROGRAM_DIR)
    fn = "IndyProg_SEQ_JOB200_PACK_WHITE.py"
    shutil.move(src, os.path.join(config.PROGRAM_DIR, fn))
    check("시험 파일 이름", os.path.exists(os.path.join(config.PROGRAM_DIR, fn)), os.listdir(config.PROGRAM_DIR))
    m.projects.program_dir = lambda pid=None: config.PROGRAM_DIR
    check("station ST2", k.station == "ST2", k.station)
    check("READY=1", wait(lambda: rd(k.job_ready) == 1))
    for n in (1, 2):
        print(f"{n}. JOB 200 (cycle 0) {n}번째")
        plc.write(k.cycle_id, 0); plc.write(k.job_code, 200); plc.write(k.job_req, 1)
        check(f"200 #{n} BUSY", wait(lambda: rd(k.job_busy) == 1))
        check(f"200 #{n} DONE", wait(lambda: rd(k.job_done) == 1 and rd(k.job_busy) == 0, 30))
        check(f"200 #{n} Echo (0,200)", rd(k.echo_cycle_id) == 0 and rd(k.echo_job_code) == 200)
        plc.write(k.job_req, 0)
        check(f"200 #{n} REQ OFF → DONE 0, READY 1", wait(lambda: rd(k.job_done) == 0 and rd(k.job_ready) == 1))
    print("2b. 색: PLC 값 2(검정) → BLACK 파일 / 3(파랑) 파일 없음 → 오류 / 9 → 오류")
    k.pack_color_word = "D1043"
    src = pyfile.export_program("SEQ_JOB200_PACK_BLACK", [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR)
    shutil.move(src, os.path.join(config.PROGRAM_DIR, "IndyProg_SEQ_JOB200_PACK_BLACK.py"))
    for val, ok in ((2, True), (3, False), (9, False), (0, True)):
        plc.write("D1043", val); plc.write(k.cycle_id, 0); plc.write(k.job_code, 200); plc.write(k.job_req, 1)
        if ok:
            check(f"색 {val} DONE", wait(lambda: rd(k.job_done) == 1, 30))
            st = m.k2.status()["channels"][rid] if hasattr(m.k2, "status") else {}
        else:
            check(f"색 {val} 오류 (BUSY·DONE 없음)", wait(lambda: rd(k.job_busy) == 0 and rd(k.job_done) == 0 and rd(k.job_ready) == 0, 5)
                  and m.k2.ch[rid].state == "ERROR" if hasattr(m.k2, "ch") else True)
        plc.write(k.job_req, 0)
        if not ok and k.job_reset:                         # 이 시험 배치는 오류 해제에 RESET 펄스 필요
            time.sleep(0.2); plc.write(k.job_reset, 1); time.sleep(0.2); plc.write(k.job_reset, 0)
        check(f"색 {val} 뒤 READY", wait(lambda: rd(k.job_ready) == 1 and rd(k.job_done) == 0))
    print("2c. JOB 202 색 2 → JOB202_COVER_BLACK")
    src = pyfile.export_program("SEQ_JOB202_COVER_BLACK", [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR)
    shutil.move(src, os.path.join(config.PROGRAM_DIR, "IndyProg_SEQ_JOB202_COVER_BLACK.py"))
    k.job_programs["202"] = "IndyProg_SEQ_JOB202_COVER_WHITE.py"     # 색 순서가 연결돼 있을 때만 색으로 고름
    plc.write("D1043", 2); plc.write(k.cycle_id, 77); plc.write(k.job_code, 202); plc.write(k.job_req, 1)
    check("202 검정 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("202 검정 파일 실행", any("JOB202_COVER_BLACK" in h["msg"] for h in m.k2.ch[rid].history))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    print("2d. 201: 표가 예전 전체(k2test_201)면 색과 상관없이 그대로 / 표가 TANK_INSERT_WHITE 면 색 2 → BLACK")
    plc.write("D1043", 2); plc.write(k.cycle_id, 78); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("201 예전 파일 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("201 예전 파일 그대로", not any("TANK_INSERT" in h["msg"] for h in m.k2.ch[rid].history[-3:]))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    for col in ("WHITE", "BLACK"):
        src = pyfile.export_program(f"SEQ_JOB201_TANK_INSERT_{col}", [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR)
        shutil.move(src, os.path.join(config.PROGRAM_DIR, f"IndyProg_SEQ_JOB201_TANK_INSERT_{col}.py"))
    old201 = k.job_programs["201"]; k.job_programs["201"] = "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py"
    plc.write(k.cycle_id, 79); plc.write(k.job_req, 1)
    check("201 검정 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("201 검정 파일 실행", any("JOB201_TANK_INSERT_BLACK" in h["msg"] for h in m.k2.ch[rid].history[-3:]))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    k.job_programs["201"] = old201
    print("2e. JOB 203 재작업: 색 값 0 → 기본 흰색 JOB203_REWORK_WHITE")
    src = pyfile.export_program("SEQ_JOB203_REWORK_WHITE", [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR)
    shutil.move(src, os.path.join(config.PROGRAM_DIR, "IndyProg_SEQ_JOB203_REWORK_WHITE.py"))
    k.job_programs["203"] = "IndyProg_SEQ_JOB203_REWORK_WHITE.py"
    plc.write("D1043", 0); plc.write(k.cycle_id, 80); plc.write(k.job_code, 203); plc.write(k.job_req, 1)
    check("203 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("203 흰색 파일 실행", any("JOB203_REWORK_WHITE" in h["msg"] for h in m.k2.ch[rid].history[-3:]))
    check("Echo (80,203)", rd(k.echo_cycle_id) == 80 and rd(k.echo_job_code) == 203)
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    hist = " | ".join(h["msg"] for h in m.k2_hist(rid)) if hasattr(m, "k2_hist") else ""
    k.pack_color_word = ""
    print("2f. PLC 색 없음: Studio 색 검정으로 200 → 색을 흰색으로 바꿔도 201 은 포켓 팩 색(검정)")
    k.pack_color = 2
    plc.write(k.cycle_id, 0); plc.write(k.job_code, 200); plc.write(k.job_req, 1)
    check("200 Studio 검정 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("200 검정 파일 실행", any("JOB200_PACK_BLACK" in h["msg"] for h in m.k2.ch[rid].history[-3:]))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    k.pack_color = 1
    k.job_programs["201"] = "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py"
    plc.write(k.cycle_id, 81); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("201 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("201 사전조립 색(검정) 따라감", any("JOB201_TANK_INSERT_BLACK" in h["msg"] and "사전조립 때 색" in h["msg"]
                                         for h in m.k2.ch[rid].history[-3:]))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    plc.write(k.cycle_id, 0); plc.write(k.job_code, 200); plc.write(k.job_req, 1)
    check("다음 200 은 새 색(흰색)", wait(lambda: rd(k.job_done) == 1, 30)
          and any("JOB200_PACK_WHITE" in h["msg"] for h in m.k2.ch[rid].history[-3:]))
    plc.write(k.job_req, 0); wait(lambda: rd(k.job_ready) == 1)
    k.job_programs["201"] = old201
    print("3. 이어서 JOB 201 (cycle 1234)")
    plc.write(k.cycle_id, 1234); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("201 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("Echo (1234,201)", rd(k.echo_cycle_id) == 1234 and rd(k.echo_job_code) == 201)
    plc.write(k.job_req, 0)
    wait(lambda: rd(k.job_ready) == 1)
    m.shutdown() if hasattr(m, "shutdown") else None
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
