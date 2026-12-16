"""
K2 JOB 핸드셰이크 시험 (가상 로봇 + 가상 PLC, 실기 불필요)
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
    plc = m.plc
    rd = plc.read
    print(f"[주소] REQ {k.job_req} RESET {k.job_reset} CYCLE {k.cycle_id} CODE {k.job_code} | "
          f"READY {k.job_ready} BUSY {k.job_busy} DONE {k.job_done} ERR {k.job_error} "
          f"REASON {k.job_reason_code} ECHO {k.echo_cycle_id}/{k.echo_job_code}")

    print("1. 정상 JOB 201")
    check("READY=1 대기", wait(lambda: rd(k.job_ready) == 1))
    check("ROBOT_CLEAR=1 (HOME 정지)", wait(lambda: rd(k.robot_clear) == 1))
    plc.write(k.cycle_id, 1234); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("BUSY=1, READY=0", wait(lambda: rd(k.job_busy) == 1 and rd(k.job_ready) == 0))
    check("ROBOT_CLEAR=0 (작업 중)", rd(k.robot_clear) == 0)
    check("Echo 일치", rd(k.echo_cycle_id) == 1234 and rd(k.echo_job_code) == 201)
    check("DONE=1, BUSY=0", wait(lambda: rd(k.job_done) == 1 and rd(k.job_busy) == 0, 30))
    check("DONE 동안 READY=0", rd(k.job_ready) == 0)
    plc.write(k.job_req, 0)
    check("REQ OFF → DONE=0, READY=1", wait(lambda: rd(k.job_done) == 0 and rd(k.job_ready) == 1))

    print("2. 같은 제품 JOB 202 (새 요청)")
    plc.write(k.job_code, 202); plc.write(k.job_req, 1)
    check("202 DONE", wait(lambda: rd(k.job_done) == 1, 30))
    check("Echo 202", rd(k.echo_job_code) == 202 and rd(k.echo_cycle_id) == 1234)
    plc.write(k.job_req, 0)
    wait(lambda: rd(k.job_ready) == 1)

    print("3. ST2 에 없는 JOB 301 → 5001")
    plc.write(k.job_code, 301); plc.write(k.job_req, 1)
    check("ERROR=1, REASON=5001", wait(lambda: rd(k.job_error) == 1 and rd(k.job_reason_code) == 5001))
    check("오류 중 READY=0", rd(k.job_ready) == 0)
    plc.write(k.job_reset, 1); time.sleep(0.2)
    check("REQ ON 인 채 RESET → 해제 안 됨", rd(k.job_error) == 1)
    plc.write(k.job_reset, 0); plc.write(k.job_req, 0); time.sleep(0.2)
    plc.write(k.job_reset, 1)
    check("REQ OFF 후 RESET ↑ → 해제, READY=1", wait(lambda: rd(k.job_error) == 0 and rd(k.job_ready) == 1
                                                 and rd(k.job_reason_code) == 0))
    plc.write(k.job_reset, 0)

    print("4. 프로그램 미연결 JOB → 5002")
    k.job_programs["202"] = ""
    plc.write(k.cycle_id, 1235); plc.write(k.job_code, 202); plc.write(k.job_req, 1)   # 1234·202 는 이미 완료 → 다른 제품으로
    check("REASON=5002", wait(lambda: rd(k.job_reason_code) == 5002))
    plc.write(k.job_req, 0); time.sleep(0.1); plc.write(k.job_reset, 1)
    wait(lambda: rd(k.job_ready) == 1); plc.write(k.job_reset, 0)
    k.job_programs["202"] = files[1]

    print("5. 실행 중 REQ OFF → 정지, 5001")
    plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    wait(lambda: rd(k.job_busy) == 1)
    time.sleep(0.2); plc.write(k.job_req, 0)
    check("ERROR 5001, 로봇 정지", wait(lambda: rd(k.job_reason_code) == 5001 and not m.runners[rid].running))
    plc.write(k.job_reset, 1); wait(lambda: rd(k.job_error) == 0); plc.write(k.job_reset, 0)
    m.home(rid); wait(lambda: rd(k.job_ready) == 1)

    print("6. 제한시간 초과 → 4001")
    k.job_timeouts_ms["201"] = 300
    plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("REASON=4001", wait(lambda: rd(k.job_reason_code) == 4001, 10))
    plc.write(k.job_req, 0); time.sleep(0.1); plc.write(k.job_reset, 1)
    wait(lambda: rd(k.job_error) == 0); plc.write(k.job_reset, 0)
    k.job_timeouts_ms["201"] = 0
    m.home(rid)

    print("7. 2워드 CYCLE_ID")
    from plc.k2_gateway import check_config, offset_device
    import copy
    # ST2 표준 배치(D7081 CYCLE_ID, D7082 JOB_CODE)는 1워드 전용 → 2워드로 바꾸면 주소 검사가 막아야 한다
    two = copy.deepcopy(k); two.cycle_id_words = 2
    check("표준 배치에서 2워드 = 주소 겹침 감지", any("같이 사용" in e for e in check_config(two)))
    # 2워드 동작 자체는 빈 주소로 옮겨서 시험 (가상 PLC 만 사용)
    old_cyc = (k.cycle_id, k.echo_cycle_id)
    k.cycle_id, k.echo_cycle_id, k.cycle_id_words = "D1100", "D1110", 2
    m.k2.ch[rid].state = "OFF"
    wait(lambda: rd(k.job_ready) == 1)
    plc.write(k.cycle_id, 0x5678); plc.write(offset_device(k.cycle_id, 1), 0x0012)
    plc.write(k.job_code, 202); plc.write(k.job_req, 1)
    check("2워드 Echo", wait(lambda: rd(k.job_done) == 1, 30) and rd(k.echo_cycle_id) == 0x5678
          and rd(offset_device(k.echo_cycle_id, 1)) == 0x12)
    plc.write(k.job_req, 0)
    wait(lambda: rd(k.job_done) == 0)
    k.cycle_id, k.echo_cycle_id = old_cyc
    k.cycle_id_words = 1

    print("8. 주소 중복 검사")
    bad = copy.deepcopy(k); bad.job_done = bad.job_busy
    check("중복 주소 감지", any("같이 사용" in e for e in check_config(bad)))
    check("현재 설정 정상", check_config(k) == [], str(check_config(k)))

    print("9. 시작 시 이미 켜진 REQ → 실행 안 함 (3004)")
    wait(lambda: rd(k.job_ready) == 1)
    m.k2.stop(); plc.write(k.job_req, 1); m.k2.refresh()
    check("REASON=3004, 로봇 안 움직임", wait(lambda: rd(k.job_reason_code) == 3004) and not m.runners[rid].running)

    ladder_local(m, rid, k)

    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    for f in files:
        try:
            os.remove(os.path.join(config.PROGRAM_DIR, f))
        except OSError:
            pass
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if FAIL else 0)


def ladder_local(m, rid, k):
    """ST2 래더 담당 규칙 (ST2_Gateway_규칙_Python.md): JOB D1040~D1048, CHECK D1060~D1074, 오류 신호 없음"""
    plc, rd = m.plc, m.plc.read
    m.k2.stop()
    plc.write(k.job_req, 0); m.home(rid)
    for key, v in config.K2_ST2_ADDR.items():
        setattr(k, key, v)
    k.job_timeouts_ms = {"201": 0, "202": 0}
    m.k2.ch[rid].state = "OFF"
    m.k2.refresh()
    w = plc.write
    print("10. [래더 주소] 시작: READY=1 (JOB D1044, CHECK D1069)")
    check("주소 검사 통과", __import__("plc.k2_gateway", fromlist=["x"]).check_config(k) == [])
    check("JOB READY=1, VSN_READY=1", wait(lambda: rd("D1044") == 1 and rd("D1069") == 1))

    print("11. [래더 주소] JOB 201: Echo, DONE, REQ OFF → DONE 0·Echo 0·READY 1")
    w("D1041", 77); w("D1042", 201); w("D1040", 1)
    check("READY=0, BUSY=1", wait(lambda: rd("D1045") == 1 and rd("D1044") == 0))
    check("DONE=1 + Echo 77/201", wait(lambda: rd("D1046") == 1, 30) and rd("D1047") == 77 and rd("D1048") == 201)
    time.sleep(0.2)
    check("REQ 유지 중 다시 실행 안 함 (DONE 유지)", rd("D1046") == 1 and rd("D1045") == 0)
    w("D1040", 0)
    check("DONE=0, Echo 0, READY=1", wait(lambda: rd("D1046") == 0 and rd("D1047") == 0 and rd("D1048") == 0
                                          and rd("D1044") == 1))
    check("오류·생존 신호 주소에 안 씀", all(rd(d) == 0 for d in ("D1043", "D1049", "D1050", "D1078")))

    print("12. [래더 주소] CHECK 수동 판정 PASS")
    w("D1061", 77); w("D1062", 0); w("D1063", 1); w("D1064", 1); w("D1060", 1)
    check("VSN_READY=0, 판정 대기", wait(lambda: rd("D1069") == 0 and m.k2.ch[rid].chk.state == "JUDGING"))
    time.sleep(0.2)
    check("판정 전 DONE=0", rd("D1070") == 0)
    ok, msg = m.k2.check_result(rid, 1)
    check("화면 PASS 선택", ok, msg)
    check("DONE=1, Echo 77/1/1, RESULT=1", wait(lambda: rd("D1070") == 1) and
          [rd(d) for d in ("D1071", "D1072", "D1073", "D1074")] == [77, 1, 1, 1])
    w("D1065", 1); w("D1060", 0)
    check("ACK=1 → DONE=0", wait(lambda: rd("D1070") == 0))
    check("ACK 동안 READY=0, RESULT 유지", rd("D1069") == 0 and rd("D1074") == 1)
    w("D1065", 0)
    check("ACK=0 → Echo·RESULT 0, READY=1", wait(lambda: rd("D1069") == 1 and rd("D1074") == 0 and rd("D1071") == 0))

    print("13. [래더 주소] CHECK 자동 NG (시험용), 판정 전 REQ OFF → 취소")
    k.check_mode = "ng"
    w("D1064", 1); w("D1060", 1)
    check("RESULT=2 NG 게시", wait(lambda: rd("D1070") == 1 and rd("D1074") == 2))
    w("D1065", 1); w("D1060", 0); wait(lambda: rd("D1070") == 0); w("D1065", 0)
    wait(lambda: rd("D1069") == 1)
    k.check_mode = "manual"
    w("D1060", 1); wait(lambda: m.k2.ch[rid].chk.state == "JUDGING")
    w("D1060", 0)
    check("REQ OFF → 취소, READY=1, DONE=0", wait(lambda: rd("D1069") == 1 and rd("D1070") == 0))
    check("대기 아닐 때 결과 버튼 거부", not m.k2.check_result(rid, 1)[0])

    print("14. [래더 주소] ST2 에 없는 JOB 301 → 실행 안 함, REQ OFF 로 해제 (오류 주소 없음)")
    w("D1042", 301); w("D1040", 1)
    check("READY=0, BUSY=0, DONE=0", wait(lambda: m.k2.ch[rid].state == "ERROR") and
          rd("D1044") == 0 and rd("D1045") == 0 and rd("D1046") == 0)
    w("D1040", 0)
    check("REQ OFF → READY=1, Echo 0", wait(lambda: rd("D1044") == 1 and rd("D1048") == 0))

    print("14-2. 도착 검사(CHECK 3) 조립불량 4 → 같은 사이클 JOB 201 로봇 안 움직임, 다른 사이클은 됨")
    w("D1061", 55); w("D1063", 3); w("D1064", 1); w("D1060", 1)
    wait(lambda: m.k2.ch[rid].chk.state == "JUDGING")
    check("화면 조립불량 4", m.k2.check_result(rid, 4)[0])
    check("RESULT=4", wait(lambda: rd("D1070") == 1 and rd("D1074") == 4))
    w("D1065", 1); w("D1060", 0); wait(lambda: rd("D1070") == 0); w("D1065", 0); wait(lambda: rd("D1069") == 1)
    w("D1041", 55); w("D1042", 201); w("D1040", 1)
    check("같은 사이클 JOB 201 → 오류, 로봇 안 움직임, DONE 0", wait(lambda: m.k2.ch[rid].state == "ERROR")
          and not m.runners[rid].running and rd("D1046") == 0 and "조립불량" in m.k2.ch[rid].detail, m.k2.ch[rid].detail)
    w("D1040", 0); wait(lambda: rd("D1044") == 1)
    k.asm_ng_block = 0
    w("D1041", 55); w("D1042", 201); w("D1040", 1)
    check("막기 끔 → 같은 사이클도 실행", wait(lambda: rd("D1046") == 1, 30))
    w("D1040", 0); wait(lambda: rd("D1044") == 1)
    k.asm_ng_block = 1
    w("D1041", 56); w("D1042", 201); w("D1040", 1)
    check("다른 사이클 JOB 201 → 실행", wait(lambda: rd("D1046") == 1, 30))
    w("D1040", 0); wait(lambda: rd("D1044") == 1)
    w("D1061", 55); w("D1063", 3); w("D1064", 2); w("D1060", 1)
    wait(lambda: m.k2.ch[rid].chk.state == "JUDGING"); m.k2.check_result(rid, 1)
    wait(lambda: rd("D1070") == 1); w("D1065", 1); w("D1060", 0); wait(lambda: rd("D1070") == 0); w("D1065", 0); wait(lambda: rd("D1069") == 1)
    check("다시 검사해 PASS → 막기 풀림", m.k2.ch[rid].asm_ng_cycle is None)
    w("D1063", 1)

    print("15. [래더 주소] 시작 시 REQ=1 + DONE·Echo 남음 → DONE 유지, 아니면 실행 안 함")
    w("D1041", 88); w("D1042", 202); w("D1040", 1)
    wait(lambda: rd("D1046") == 1, 30)
    m.k2.stop(); m.k2.ch[rid].state = "OFF"; m.k2.refresh()
    time.sleep(0.3)
    check("DONE 유지, 재실행 안 함", rd("D1046") == 1 and m.k2.ch[rid].state == "DONE" and not m.runners[rid].running)
    w("D1040", 0)
    check("REQ OFF → READY=1", wait(lambda: rd("D1044") == 1 and rd("D1046") == 0))
    m.k2.stop(); w("D1041", 89); w("D1042", 201); w("D1040", 1); m.k2.ch[rid].state = "OFF"; m.k2.refresh()
    time.sleep(0.3)
    check("Echo 다름 → 실행 안 함, READY=0", m.k2.ch[rid].state == "ERROR" and rd("D1044") == 0
          and not m.runners[rid].running)
    w("D1060", 1); m.k2.stop(); m.k2.ch[rid].state = "OFF"; m.k2.refresh(); time.sleep(0.3)
    check("CHECK REQ 켜진 채 시작 → 실행 안 함", m.k2.ch[rid].chk.state == "WAIT_REQ_OFF" and rd("D1069") == 0)
    w("D1040", 0); w("D1060", 0)
    check("둘 다 REQ OFF → READY=1", wait(lambda: rd("D1044") == 1 and rd("D1069") == 1))
    m.k2.stop()
    check("종료 시 READY=0", rd("D1044") == 0 and rd("D1069") == 0)


if __name__ == "__main__":
    main()
