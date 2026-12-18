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
    k.jig_mode, k.jig_full_word, k.jig_state_word = "on", "D1049", "D1051"
    gw = m.k2
    check("READY=1", wait(lambda: rd(k.job_ready) == 1))
    def see(v, cyc):   # 도착 검사가 탱크 색을 봄
        gw.tank[rid] = {"cycle": cyc, "color": v, "name": "", "t": time.time(), "pass": True}
    print("1. 처음: 전부 '빔'. 탱크 색 모름 → 지그 full 1 (200 안 옴)")
    check("처음 빔", all(gw._jig_of(rid, v) == "empty" for v in (1, 2, 3)), gw.jig)
    check("색 모름 → full 1", wait(lambda: rd("D1049") == 1))
    check("색 모름 200 → 조립 안 하고 DONE", job(m, k, rid, 200, 0) == "DONE" and "탱크 색 모름" in last(m, rid), last(m, rid))
    see(2, 5)
    check("검정 탱크 봄 → full 0", wait(lambda: rd("D1049") == 0))
    gw.tank.pop(rid, None)
    check("상태 워드 0", wait(lambda: rd("D1051") == 0), rd("D1051"))
    print("2. 화면에서 전부 '빔' → 지그 full 0")
    for c in ("WHITE", "BLACK", "BLUE"):
        check(f"화면 {c} 빔", gw.set_jig(rid, c, "empty")[0])
    print("3. JOB 200 세 번: 탱크 색(흰 → 검정 → 파랑)대로 그 지그 채움")
    for i, col in enumerate(("WHITE", "BLACK", "BLUE")):
        see(i + 1, 10 + i)
        check(f"200 #{i + 1} DONE", job(m, k, rid, 200, 0) == "DONE", last(m, rid))
        check(f"200 #{i + 1} {col} 조립", f"JOB200_PACK_{col}" in last(m, rid), last(m, rid))
    check("지그 다 참 → full 1", wait(lambda: rd("D1049") == 1))
    check("상태 워드 0x7", wait(lambda: rd("D1051") == 7), rd("D1051"))
    check("그 색 지그 참 → 200 은 로봇 안 움직이고 DONE", job(m, k, rid, 200, 0) == "DONE" and "팩 있음" in last(m, rid), last(m, rid))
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
    gw.tank[rid] = {"cycle": 30, "color": 3, "name": "파랑", "t": time.time(), "pass": True}
    check("201 파랑", job(m, k, rid, 201, 30) == "DONE" and "JOB201_TANK_INSERT_BLUE" in last(m, rid) and "도착 검사" in last(m, rid, 6), last(m, rid, 6))
    check("지그 파랑 빔", gw._jig_of(rid, 3) == "empty")
    print("8. 투입 중 중단(REQ OFF) → 지그 '빔'")
    gw.tank[rid] = {"cycle": 31, "color": 1, "name": "흰색", "t": time.time()}
    slow = [{"type": "home"}] + [{"type": "movej", "jpos": q, "vel": 5}, {"type": "movej", "jpos": home, "vel": 5}] * 3
    mk("SEQ_JOB201_TANK_INSERT_WHITE", slow)
    m.plc.write(k.cycle_id, 31); m.plc.write(k.job_code, 201); m.plc.write(k.job_req, 1)
    check("BUSY", wait(lambda: rd(k.job_busy) == 1))
    check("꺼내는 중", wait(lambda: gw._jig_of(rid, 1) == "use"))
    m.plc.write(k.job_req, 0)
    check("오류", wait(lambda: gw.ch[rid].state == "ERROR"))
    check("지그 흰색 빔", gw._jig_of(rid, 1) == "empty", gw._jig_of(rid, 1))
    if k.job_reset:
        time.sleep(0.2); m.plc.write(k.job_reset, 1); time.sleep(0.2); m.plc.write(k.job_reset, 0)
    wait(lambda: rd(k.job_ready) == 1)
    print("9. 파일로 남고, 다시 읽으면 조립 중·꺼내는 중은 빔 (200 DONE 전)")
    gw.jig[rid][2] = "build"; gw._jig_save()
    j = gw._jig_load()[rid]
    check("다시 읽기", j[1] == "empty" and j[2] == "empty" and j[3] == "empty", j)
    gw.jig[rid][2] = "full"; gw._jig_save()
    print("11. 모르는 지그: 탱크 색이 그 색이면 200 이 조립")
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "full")
    gw._jig_set(rid, 2, "check")
    see(2, 35)
    check("검정 모름 + 검정 탱크 → full 0", wait(lambda: rd("D1049") == 0))
    check("200 → 모르는 검정에 조립", job(m, k, rid, 200, 0) == "DONE" and "JOB200_PACK_BLACK" in last(m, rid), last(m, rid))
    check("검정 팩 있음", gw._jig_of(rid, 2) == "full")
    print("12. 모르는 지그 + 201: 집어 봐서 슬라이드 센서가 보면 그대로 투입 → 빔")
    robot = m.robots[rid]
    probe = [{"type": "home"}, {"type": "wait_di", "addr": 3, "state": True, "timeout": 0.5, "label": "SLIDE_END"}, {"type": "home"}]
    mk("SEQ_JOB201_TANK_INSERT_WHITE", probe)
    gw._jig_set(rid, 1, "check")
    robot.indy.set_di([(3, True)])
    gw.tank[rid] = {"cycle": 40, "color": 1, "name": "흰색", "t": time.time()}
    check("201 DONE", job(m, k, rid, 201, 40) == "DONE", last(m, rid, 6))
    check("집어 보기 기록", "상태 모름" in last(m, rid, 6), last(m, rid, 6))
    check("흰색 빔", gw._jig_of(rid, 1) == "empty")
    print("13. 모르는 지그 + 201: 센서가 못 보면 지그 빔이었음 → 조립 → 투입 (한 JOB 안)")
    gw._jig_set(rid, 1, "check")
    robot.indy.set_di([(3, False)])
    import threading
    def on_build():
        wait(lambda: "비어 있었음" in last(m, rid, 3), 20)
        robot.indy.set_di([(3, True)])
    threading.Thread(target=on_build, daemon=True).start()
    gw.tank[rid] = {"cycle": 41, "color": 1, "name": "흰색", "t": time.time()}
    check("201 DONE", job(m, k, rid, 201, 41, 60) == "DONE", last(m, rid, 8))
    h = last(m, rid, 10)
    check("비어 있었음 → 조립 → 투입", "비어 있었음" in h and "이어서 투입" in h, h)
    check("흰색 빔 (조립한 팩 넣음)", gw._jig_of(rid, 1) == "empty")
    print("13b. 팩 있음으로 알았는데 지그가 비었음 → 센서 못 봄 → 조립 → 투입")
    gw._jig_set(rid, 1, "full")
    robot.indy.set_di([(3, False)])
    threading.Thread(target=on_build, daemon=True).start()
    gw.tank[rid] = {"cycle": 42, "color": 1, "name": "흰색", "t": time.time()}
    check("201 DONE", job(m, k, rid, 201, 42, 60) == "DONE", last(m, rid, 8))
    check("흰색 빔", gw._jig_of(rid, 1) == "empty")
    print("15. 200 은 도착한 탱크 색 지그에만 (투입 전). 차 있거나 투입 뒤엔 조립 안 함")
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "empty")
    mk("SEQ_JOB201_TANK_INSERT_WHITE", [{"type": "home"}])
    gw.tank[rid] = {"cycle": 50, "color": 3, "name": "파랑", "t": time.time(), "pass": True}
    check("200 → 파랑 (탱크 색)", job(m, k, rid, 200, 0) == "DONE" and "JOB200_PACK_BLUE" in last(m, rid), last(m, rid))
    gw.tank[rid] = {"cycle": 51, "color": 3, "name": "파랑", "t": time.time(), "pass": True}
    check("파랑 차 있으면 → 조립 안 함, full 1", job(m, k, rid, 200, 0) == "DONE" and "팩 있음" in last(m, rid) and rd("D1049") == 1, last(m, rid))
    gw.tank[rid] = {"cycle": 52, "color": 1, "name": "흰색", "t": time.time(), "pass": True}
    check("201 흰 투입", job(m, k, rid, 201, 52) == "DONE")
    check("투입 뒤 200 → 쓴 탱크 색 안 따라감, 조립 안 함", job(m, k, rid, 200, 0) == "DONE" and "탱크 색 모름" in last(m, rid), last(m, rid, 3))
    check("투입 뒤 full 1", wait(lambda: rd("D1049") == 1))
    print("14. 켤 때 PLC 지그 상태 워드에서 되살림 (0 은 안 믿음)")
    for v in (1, 2, 3):
        gw.jig[rid][v] = "check"
    gw._jig_save()
    m.plc.write("D1051", 0b001 | (1 << 6))          # 흰 팩 있음, 검정 빔, 파랑 확인 필요
    c = gw.ch[rid]; c.jig_restored = False
    check("되살림", wait(lambda: gw._jig_of(rid, 1) == "full" and gw._jig_of(rid, 2) == "empty"), gw.jig[rid])
    check("파랑 그대로 확인 필요", gw._jig_of(rid, 3) == "check")
    for v in (1, 2, 3):
        gw.jig[rid][v] = "check"
    m.plc.write("D1051", 0); c.jig_restored = False
    time.sleep(0.3)
    check("0 이면 안 믿음", all(gw._jig_of(rid, v) == "check" for v in (1, 2, 3)), gw.jig[rid])
    print("16. 라인 초기화 M3105 0→1 → 지그 전부 빔, 탱크 색 잊음")
    k.jig_clear_bit = "M3105"
    m.plc.write("M3105", 0); time.sleep(0.2)
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "full")
    see(2, 60)
    m.plc.write("M3105", 1); time.sleep(0.3); m.plc.write("M3105", 0)
    check("전부 빔", wait(lambda: all(gw._jig_of(rid, v) == "empty" for v in (1, 2, 3))), gw.jig[rid])
    check("탱크 색 잊음", rid not in gw.tank)
    check("D1051 0", wait(lambda: rd("D1051") == 0), rd("D1051"))
    check("색 모름 → D1049 1", wait(lambda: rd("D1049") == 1))
    print("17. 시작 D7000 0→1 → 지그 빔 (켜져 있는 동안엔 다시 안 지움)")
    k.jig_clear_bit = "M3105,D7000"
    m.plc.write("D7000", 0); time.sleep(0.2)
    m.plc.write("D7000", 1)
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "full")
    time.sleep(0.3)
    gw._jig_set(rid, 1, "full")
    m.plc.write("D7000", 0); time.sleep(0.2)
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "full")
    m.plc.write("D7000", 1)
    check("시작 → 전부 빔", wait(lambda: all(gw._jig_of(rid, v) == "empty" for v in (1, 2, 3))), gw.jig[rid])
    gw._jig_set(rid, 2, "full"); time.sleep(0.4)
    check("D7000 1 유지 중엔 안 지움", gw._jig_of(rid, 2) == "full")
    print("18. 도착 검사 PASS + 색 앎 → 200 끝에 HOME 안 감 → 바로 온 201 은 첫 HOME 건너뜀 (2026-12-18)")
    for col in ("WHITE", "BLACK", "BLUE"):
        mk(f"SEQ_JOB200_PACK_{col}", [{"type": "comment", "text": "c"}, {"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "comment", "text": "HOME 복귀"}, {"type": "home"}])
        mk(f"SEQ_JOB201_TANK_INSERT_{col}", [{"type": "comment", "text": "c"}, {"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}])
    k.jig_clear_bit = "M3105"; m.plc.write("M3105", 0)
    robot = m.robots[rid]
    at = lambda p: all(abs(a - b) < 0.5 for a, b in zip(robot.current_q(), p))
    def seep(v, cyc, ok=True):
        gw.tank[rid] = {"cycle": cyc, "color": v, "name": "", "t": time.time(), "pass": ok}
    for v in (1, 2, 3):
        gw._jig_set(rid, v, "empty")
    seep(2, 50)
    check("200 DONE", job(m, k, rid, 200, 0) == "DONE", last(m, rid))
    check("200 끝 HOME 안 감 (포켓 위)", at(q) and not at(home), robot.current_q())
    check("포켓 위 기록", "포켓 위에서 투입 기다림" in last(m, rid, 3), last(m, rid, 3))
    check("201 DONE", job(m, k, rid, 201, 50) == "DONE", last(m, rid, 5))
    check("201 HOME 안 거침", "HOME 안 거치고" in last(m, rid, 5), last(m, rid, 5))
    check("201 끝은 HOME", at(home), robot.current_q())
    print("19. 포켓 위 대기인데 201 이 5초 안에 안 옴 → Studio 가 HOME")
    seep(1, 51)
    check("200 흰색 DONE", job(m, k, rid, 200, 0) == "DONE" and at(q), last(m, rid))
    check("HOME 으로 감", wait(lambda: at(home) and not m.runners[rid].running, 12), robot.current_q())
    check("HOME 기록", wait(lambda: "HOME 도착" in last(m, rid, 3), 3), last(m, rid, 3))
    check("늦은 201 은 HOME 부터 (건너뛰지 않음)", job(m, k, rid, 201, 51) == "DONE" and "HOME 안 거치고" not in last(m, rid, 4), last(m, rid, 4))
    print("20. 도착 검사 NG(PASS 아님) → 예전처럼 200 끝 HOME")
    seep(3, 52, ok=False)
    check("200 파랑 DONE, HOME", job(m, k, rid, 200, 0) == "DONE" and at(home) and "HOME 안 감" not in last(m, rid, 3), last(m, rid, 3))
    gw._jig_set(rid, 3, "empty")
    print("21. 포켓 위 대기 중 라인 초기화(M3105) → 바로 HOME")
    seep(3, 53)
    check("200 파랑 포켓 위", job(m, k, rid, 200, 0) == "DONE" and at(q), robot.current_q())
    m.plc.write("M3105", 1)
    check("초기화 → HOME", wait(lambda: at(home) and not m.runners[rid].running, 4), robot.current_q())
    check("초기화 기록", "라인 초기화 → 포켓 위에서 HOME" in last(m, rid, 4), last(m, rid, 4))
    m.plc.write("M3105", 0); time.sleep(0.2)
    print("22. 201 안에서 조립 → 투입 (도착 검사 PASS) → 사이 HOME 안 거침")
    seep(2, 54)
    gw._jig_set(rid, 2, "empty")
    check("201 DONE", job(m, k, rid, 201, 54, 60) == "DONE", last(m, rid, 6))
    check("사이 HOME 안 거침 기록", "사이 HOME 안 거침" in last(m, rid, 8), last(m, rid, 8))
    k.fast_pack_insert = False
    print("23. 끄면 예전대로")
    seep(1, 55)
    gw._jig_set(rid, 1, "empty")
    check("200 끝 HOME", job(m, k, rid, 200, 0) == "DONE" and at(home), robot.current_q())
    print("24. 도착 검사 판정 전·NG → 색은 알아도 사전조립 안 함 (D1049 지그 full 1), PASS 게시 뒤에만 0")
    k.fast_pack_insert = True
    gw._jig_set(rid, 2, "empty")
    gw.tank[rid] = {"cycle": 60, "color": 2, "name": "", "t": time.time()}
    check("판정 전 → full 1", wait(lambda: rd("D1049") == 1))
    check("판정 전 200 → 조립 안 함", job(m, k, rid, 200, 0) == "DONE" and "JOB200_PACK" not in last(m, rid, 2), last(m, rid, 2))
    gw.tank[rid]["pass"] = False
    time.sleep(0.3)
    check("NG → full 1 유지", rd("D1049") == 1)
    check("NG 색은 남음", gw.tank[rid]["color"] == 2)
    gw.tank[rid]["pass"] = True
    check("PASS → full 0", wait(lambda: rd("D1049") == 0))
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
