"""
K2 색별 지그 3개 시험 (2026-12-17) (가상 로봇 + 가상 PLC, 실기 불필요)
    python tests/test_k2_jig.py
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



def mk(name, cmds=None):
    src = pyfile.export_program(name, cmds or [{"type": "home"}], "Indy7", "", folder=config.PROGRAM_DIR)
    shutil.move(src, os.path.join(config.PROGRAM_DIR, f"IndyProg_{name}.py"))


def job(m, k, rid, code, cyc, t=30):
    """PLC 흉내: 요청 → DONE 또는 오류 → REQ OFF. 반환 'DONE' / 'ERROR'"""
    plc, rd = m.plc, m.plc.read
    plc.write(k.cycle_id, cyc); plc.write(k.job_code, code); plc.write(k.job_req, 1)
    end = time.time() + t
    res = ""
    while time.time() < end:
        st = m.k2.ch[rid].state
        if rd(k.job_done) == 1:
            res = "DONE"; break
        if st == "ERROR":
            res = "ERROR"; break
        time.sleep(0.02)
    plc.write(k.job_req, 0)
    if res == "ERROR" and k.job_reset:
        time.sleep(0.2); plc.write(k.job_reset, 1); time.sleep(0.2); plc.write(k.job_reset, 0)
    wait(lambda: rd(k.job_ready) == 1 and rd(k.job_done) == 0)
    return res


def last(m, rid, n=4):
    return " | ".join(h["msg"] for h in m.k2.ch[rid].history[-n:])


def main():
    m, rid, k, files = setup()
    rd = m.plc.read
    m.projects.program_dir = lambda pid=None: config.PROGRAM_DIR
    home = list(m.settings.robot(rid).home_jpos); q = list(home); q[0] += 3
    for col in ("WHITE", "BLACK", "BLUE"):
        mk(f"SEQ_JOB200_PACK_{col}", [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}])
        mk(f"SEQ_JOB201_TANK_INSERT_{col}", [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}])
        mk(f"SEQ_JOB202_COVER_{col}")
    k.job_programs = {"200": "IndyProg_SEQ_JOB200_PACK_WHITE.py", "201": "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py",
                      "202": "IndyProg_SEQ_JOB202_COVER_WHITE.py", "203": ""}
    k.jig_mode, k.jig_full_word, k.jig_state_word = "on", "D1049", "D1050"
    gw = m.k2
    check("READY=1", wait(lambda: rd(k.job_ready) == 1))
    print("1. 처음: 지그 상태 모름 → 전부 '확인 필요', 지그 full 1")
    check("처음 확인 필요", all(gw._jig_of(rid, v) == "check" for v in (1, 2, 3)), gw.jig)
    check("지그 full 1", wait(lambda: rd("D1049") == 1))
    check("201 은 확인 필요면 오류 (팩 위에 안 쌓음)", job(m, k, rid, 201, 10) == "ERROR", last(m, rid))
    print("2. 화면에서 전부 '빔' → 지그 full 0")
    for c in ("WHITE", "BLACK", "BLUE"):
        check(f"화면 {c} 빔", gw.set_jig(rid, c, "empty")[0])
    check("지그 full 0", wait(lambda: rd("D1049") == 0))
    print("3. JOB 200 세 번: 흰 → 검정 → 파랑 지그 차례로 채움")
    for i, col in enumerate(("WHITE", "BLACK", "BLUE")):
        check(f"200 #{i + 1} DONE", job(m, k, rid, 200, 0) == "DONE", last(m, rid))
        check(f"200 #{i + 1} {col} 조립", f"JOB200_PACK_{col}" in last(m, rid), last(m, rid))
    check("지그 다 참 → full 1", wait(lambda: rd("D1049") == 1))
    check("상태 워드 0x7", wait(lambda: rd("D1050") == 7), rd("D1050"))
    check("빈 지그 없을 때 200 은 로봇 안 움직이고 DONE", job(m, k, rid, 200, 0) == "DONE" and "빈 지그" in last(m, rid), last(m, rid))
    print("4. 탱크 검정 (PLC 색 워드 D1043=2) → 검정 지그 팩 있음 → 바로 투입, 지그 검정 빔")
    k.pack_color_word = "D1043"; m.plc.write("D1043", 2)
    check("201 DONE", job(m, k, rid, 201, 21) == "DONE", last(m, rid))
    check("검정 바로 투입", "JOB201_TANK_INSERT_BLACK" in last(m, rid) and "JOB200_PACK_BLACK" not in last(m, rid, 3), last(m, rid))
    check("지그 검정 빔", gw._jig_of(rid, 2) == "empty")
    check("full 0 (검정 빔)", wait(lambda: rd("D1049") == 0))
    check("202 덮개 검정", job(m, k, rid, 202, 21) == "DONE" and "JOB202_COVER_BLACK" in last(m, rid), last(m, rid))
    print("5. 다음 탱크도 검정 → 지그 검정 비어 있음 → JOB 201 안에서 조립 → 투입")
    check("201 DONE", job(m, k, rid, 201, 22, 60) == "DONE", last(m, rid, 6))
    h = last(m, rid, 8)
    check("조립 후 투입 순서", "먼저 조립" in h and "이어서 투입" in h and h.index("JOB200_PACK_BLACK") < h.rindex("JOB201_TANK_INSERT_BLACK"), h)
    check("지그 검정 빔 (꺼내 씀)", gw._jig_of(rid, 2) == "empty")
    print("6. 200 → 빈 검정 지그 채움")
    check("200 검정", job(m, k, rid, 200, 0) == "DONE" and "JOB200_PACK_BLACK" in last(m, rid), last(m, rid))
    print("7. 도착 검사 탱크 색 (PLC 색 0): 파랑 기억 → 201 파랑 투입")
    m.plc.write("D1043", 0)
    gw.tank[rid] = {"cycle": 30, "color": 3, "name": "파랑", "t": time.time()}
    check("201 파랑", job(m, k, rid, 201, 30) == "DONE" and "JOB201_TANK_INSERT_BLUE" in last(m, rid) and "도착 검사" in last(m, rid, 6), last(m, rid, 6))
    check("지그 파랑 빔", gw._jig_of(rid, 3) == "empty")
    print("8. 투입 중 중단(REQ OFF) → 지그 '확인 필요'")
    gw.tank[rid] = {"cycle": 31, "color": 1, "name": "흰색", "t": time.time()}
    slow = [{"type": "home"}] + [{"type": "movej", "jpos": q, "vel": 5}, {"type": "movej", "jpos": home, "vel": 5}] * 3
    mk("SEQ_JOB201_TANK_INSERT_WHITE", slow)
    m.plc.write(k.cycle_id, 31); m.plc.write(k.job_code, 201); m.plc.write(k.job_req, 1)
    check("BUSY", wait(lambda: rd(k.job_busy) == 1))
    check("꺼내는 중", wait(lambda: gw._jig_of(rid, 1) == "use"))
    m.plc.write(k.job_req, 0)
    check("오류", wait(lambda: gw.ch[rid].state == "ERROR"))
    check("지그 흰색 확인 필요", gw._jig_of(rid, 1) == "check", gw._jig_of(rid, 1))
    if k.job_reset:
        time.sleep(0.2); m.plc.write(k.job_reset, 1); time.sleep(0.2); m.plc.write(k.job_reset, 0)
    wait(lambda: rd(k.job_ready) == 1)
    print("9. 파일로 남고, 다시 읽으면 조립 중·꺼내는 중은 확인 필요")
    gw.jig[rid][2] = "build"; gw._jig_save()
    j = gw._jig_load()[rid]
    check("다시 읽기", j[1] == "check" and j[2] == "check" and j[3] == "empty", j)
    gw.jig[rid][2] = "full"; gw._jig_save()
    print("10. 지그 방식 끄면 예전대로 (지그 full 안 씀)")
    k.jig_mode = "off"; m.plc.write("D1049", 0)
    check("200 예전 흰색", job(m, k, rid, 200, 0) == "DONE" and "JOB200_PACK_WHITE" in last(m, rid), last(m, rid))
    time.sleep(0.3)
    check("D1049 안 씀", rd("D1049") == 0)
    m.shutdown() if hasattr(m, "shutdown") else None
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
