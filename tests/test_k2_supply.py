"""
공급 확인(slide_end_mode=supply) 시험 (2026-12-21) (가상 로봇 + 가상 PLC, 실기 불필요)
    python tests/test_k2_supply.py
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


def chk(m, k, rid, cyc, result, check_id=1, t=10):
    """PLC 흉내: CHECK 요청 → 사람이 고른 result → D1074(검사 결과) 돌려줌"""
    p, rd = m.plc, m.plc.read
    wait(lambda: rd(k.vsn_ready) == 1)
    p.write(k.vsn_cycle_id, cyc); p.write(k.vsn_check_id, check_id); p.write(k.vsn_attempt, 1); p.write(k.vsn_req, 1)
    wait(lambda: m.k2.ch[rid].chk.state == "JUDGING")
    m.k2.ch[rid].chk.pending = result
    wait(lambda: rd(k.vsn_done) == 1, t)
    r = rd(k.vsn_result)
    p.write(k.vsn_ack, 1); wait(lambda: rd(k.vsn_done) == 0)
    p.write(k.vsn_req, 0); p.write(k.vsn_ack, 0)
    wait(lambda: rd(k.vsn_ready) == 1)
    return r


def real_tail():
    """실제 K2_ST2 투입 순서 세 색에서 뒷부분이 맞게 잘리는지 (로봇 안 움직임)"""
    import plc.k2_gateway as G
    src = os.path.join(BASE, "projects", "K2_ST2", "programs")

    class T(dict):
        def __missing__(self, n):
            return {"name": n, "joint": [0.0] * 6, "task": [400.0, 0, 300, 180, 0, 180], "approach": 100}

    class I(dict):
        def __missing__(self, n):
            return 3

    class R:
        on = False
        def di(self, a):
            return self.on
    for name in ("JOB201_TANK_INSERT", "JOB203_REWORK"):
        for col in ("WHITE", "BLACK", "BLUE"):
            cm = pyfile.load_py(os.path.join(src, f"IndyProg_SEQ_{name}_{col}.py"), {"PT": T(), "IO": I()})["commands"]
            r = R()
            t = G._supply_tail(cm, "pick", r)
            lab = [x.get("label", "") for x in t if x.get("type") in ("movej", "movel")]
            check(f"{name}_{col} 다시 집기 = 포켓부터", lab[0].startswith(f"PACK_PICK_{col}")
                  and t[-1]["type"] == "home" and not any(G._is_slide_wait(x, False) for x in t), lab[:3])
            check("쌓기 동작 없음", not any("ENGINE" in x or "TRANS" in x or "COOL" in x for x in lab), lab)
            r.on = True
            lab = [x.get("label", "") for x in G._supply_tail(cm, "pick", r) if x.get("type") in ("movej", "movel")]
            check("그 사이 도착 → 슬라이드 끝부터", lab[0].startswith("SLIDE_END_PICK"), lab[:2])


def main():
    import plc.k2_gateway as G
    real_tail()
    G.SUPPLY_WAIT_S = 0.4
    m, rid, k, files = setup()
    rd = m.plc.read
    m.projects.program_dir = lambda pid=None: config.PROGRAM_DIR
    for key in ("vsn_req", "vsn_cycle_id", "vsn_recovery_seq", "vsn_check_id", "vsn_attempt", "vsn_ack", "vsn_ready", "vsn_done",
                "vsn_echo_cycle_id", "vsn_echo_check_id", "vsn_echo_attempt", "vsn_result"):
        setattr(k, key, config.K2_ST2_ADDR[key])
    k.check_enabled, k.check_mode = True, "manual"
    home = list(m.settings.robot(rid).home_jpos); q = list(home); q[0] += 3
    mv = lambda lab: {"type": "movej", "jpos": q, "vel": 60, "label": lab}
    w = lambda st: {"type": "wait_di", "addr": 3, "state": st, "timeout": 0.4, "label": "SLIDE_END"}
    ins = [{"type": "home"}, w(False), mv("PACK_PICK"), {"type": "vacuum", "action": "on"},
           mv("SLIDE_PLACE"), {"type": "vacuum", "action": "off"}, w(True), mv("SLIDE_END_PICK"), {"type": "vacuum", "action": "on"},
           mv("TANK_INSERT"), {"type": "vacuum", "action": "off"}, {"type": "home"}]
    for col in ("WHITE", "BLACK", "BLUE"):
        mk(f"SEQ_JOB200_PACK_{col}", [{"type": "home"}, mv("BUILD"), {"type": "home"}])
        mk(f"SEQ_JOB201_TANK_INSERT_{col}", ins)
    k.job_programs = {"200": "IndyProg_SEQ_JOB200_PACK_WHITE.py", "201": "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py",
                      "202": "", "203": ""}
    k.jig_mode, k.jig_full_word, k.jig_state_word = "on", "D1049", "D1051"
    k.slide_end_mode = "supply"
    gw, robot = m.k2, m.robots[rid]
    c = gw.ch[rid]
    m.k2.refresh()
    def di(on):                               # Studio 가 읽어 간 값까지 바뀐 뒤 진행
        robot.indy.set_di([(3, on)])
        wait(lambda: bool(robot.di(3)) == bool(on), 5)
    at = lambda p: all(abs(a - b) < 0.5 for a, b in zip(robot.current_q(), p))
    names = []
    org = m.run_program
    def rp(r, name, cmds, loop=False):
        names.append((name, [x.get("label", "") for x in cmds]))
        return org(r, name, cmds, loop)
    m.run_program = rp
    def go(code, cyc, v=1, jig=None):
        names.clear()
        gw.tank[rid] = {"cycle": cyc, "color": v, "name": "", "t": time.time(), "pass": True}
        if jig:
            gw._jig_set(rid, v, jig)
        n = len(c.history)
        r = job(m, k, rid, code, cyc, 60)
        return r, " | ".join(h["msg"] for h in c.history[-14:])
    def di_when(text):
        import threading
        threading.Thread(target=lambda: (wait(lambda: text in last(m, rid, 3), 20), di(True)), daemon=True).start()
    def drop_off():          # 집어 가면 센서 꺼짐
        di(False)
    check("READY", wait(lambda: rd(k.job_ready) == 1))

    print("1. 한 번 안 오고 다시 집으니 옴 → 투입, DONE, 카메라 판정 그대로")
    di(False); di_when("한 번 다시 집기")
    r, h = go(201, 11, jig="full")
    check("DONE", r == "DONE", h)
    check("다시 집기 1번, 조립 안 함", sum("다시 집기" in n[0] for n in names) == 1 and not any("JOB200" in n[0] for n in names), names)
    check("투입함", "투입 안 함" not in last(m, rid, 2), last(m, rid, 2))
    drop_off()
    check("PASS 는 PASS", chk(m, k, rid, 11, 1) == 1)

    print("2. 두 번 다 안 옴 → 투입 없이 HOME, DONE, 오류 없음")
    r, h = go(201, 12, jig="full")
    check("DONE", r == "DONE", h)
    check("오류 비트 0", rd(k.job_error) == 0)
    check("투입 동작 없이 HOME", names[-1][0].startswith("공급 안 됨") and at(home), names[-1])
    check("투입 안 함 기록", "투입 안 함" in last(m, rid, 3), last(m, rid, 3))
    check("비전 PASS 여도 NG", chk(m, k, rid, 12, 1) == 2)
    check("비전 NG 는 NG", chk(m, k, rid, 12, 2) == 2)

    print("3. 같은 제품 203: 새로 안 쌓고 다시 집기만, 또 없으면 DONE → NG (제품 수는 안 늘어남)")
    r, h = go(203, 12)
    check("DONE", r == "DONE", h)
    check("조립 안 함", not any("JOB200" in n[0] for n in names), names)
    check("연속 수 1", c.sup_count == 1, c.sup_count)
    check("NG", chk(m, k, rid, 12, 1) == 2)

    print("4. 다음 제품도 실패 → 두 제품 연속 → 오류 4101")
    chk(m, k, rid, 13, 1, check_id=3)
    check("도착 검사 PASS 는 안 바꿈", c.sup_miss is None)
    names.clear(); gw._jig_set(rid, 1, "full")
    gw.tank[rid] = {"cycle": 13, "color": 1, "name": "", "t": time.time(), "pass": True}
    m.plc.write(k.cycle_id, 13); m.plc.write(k.job_code, 201); m.plc.write(k.job_req, 1)
    check("오류", wait(lambda: c.state == "ERROR", 30), last(m, rid))
    check("오류 코드 4101", wait(lambda: rd(k.job_error) == 1 and rd(k.job_reason_code) == 4101), rd(k.job_reason_code))
    check("로봇은 HOME", at(home))
    m.plc.write(k.job_req, 0); time.sleep(0.2)
    if k.job_reset:
        m.plc.write(k.job_reset, 1); time.sleep(0.2); m.plc.write(k.job_reset, 0)
    check("오류 뒤 다시 READY", wait(lambda: rd(k.job_ready) == 1))

    print("5. 201 실패 뒤 팩이 늦게 내려옴 → 203 이 그 팩으로 투입 → PASS 유지")
    di(False)
    r, h = go(201, 14, jig="full"); check("201 DONE", r == "DONE", h)
    di(True)
    r, h = go(203, 14); check("203 DONE", r == "DONE", h)
    check("늦게 온 팩 사용", "늦게 온 팩" in names[-1][0] and "PACK_PICK" not in names[-1][1], names[-1])
    check("투입함 → 기록 지움", c.sup_miss is None and c.sup_count == 0)
    drop_off(); check("PASS", chk(m, k, rid, 14, 1) == 1)

    print("6. 색 모르는 팩이 슬라이드 끝에 있음 → 넣지 않고 NG, 포켓 팩은 그대로")
    di(True)
    r, h = go(201, 15, v=2, jig="full")
    check("DONE, 투입 안 함", r == "DONE" and "투입 안 함" in last(m, rid, 3), h)
    check("검정 지그 팩 있음 그대로", gw._jig_of(rid, 2) == "full", gw._jig_of(rid, 2))
    check("NG", chk(m, k, rid, 15, 1) == 2)

    print("7. 제한시간이 모자라면 다시 집지 않고 바로 투입 없이 DONE")
    di(False); c.sup_count = 0; c.sup_miss = None; k.job_timeouts_ms = {"201": 30000}
    r, h = go(201, 16, jig="full")
    check("다시 안 집음", r == "DONE" and "다시 집지 않음" in h.split("요청")[-1] and not any("다시 집기" in n[0] for n in names), h)
    k.job_timeouts_ms = {"201": 0}

    print("8. 지그 비어 있음(정상 조립+투입)은 예전과 같음")
    c.sup_count = 0; c.sup_miss = None; di_when("이어서 투입")
    k0 = G.SUPPLY_WAIT_S; G.SUPPLY_WAIT_S = 0.4
    names.clear(); di(False)
    r, h = go(201, 17, v=3, jig="empty")
    check("조립 → 투입", r == "DONE" and "먼저 조립" in h, h)

    print("9. 설정 한 번 바꿈: 예전 stop + jig_rev 5 → supply, 이후 화면에서 고른 stop 은 유지")
    import dataclasses
    rc = m.settings.robot(rid)
    d = dataclasses.asdict(rc)
    d["k2"].update(config.K2_ST2_ADDR); d["k2"].update(station="ST2", slide_end_mode="stop", jig_rev=5)
    x = config._robot_from_dict(d)
    check("stop → supply", x.k2.slide_end_mode == "supply" and x.k2.jig_rev == 6, x.k2.slide_end_mode)
    d["k2"].update(jig_rev=6)
    check("고른 stop 유지", config._robot_from_dict(d).k2.slide_end_mode == "stop")

    m.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패 {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
