"""
단독 실행 스크립트 Export 시험 (가상 로봇 + 가짜 PLC(MC 3E 바이너리 TCP 서버) + pymcprotocol)
    python tests/test_standalone_export.py
"""
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "tests"))
TMP = tempfile.mkdtemp(prefix="sa_test_")
os.environ["INDY_NO_OPEN"] = "1"                 # Export 뒤 탐색기 창을 띄우지 않음
import shutil  # noqa: E402
import core.config as config  # noqa: E402

shutil.copyfile(config.SETTINGS_PATH, os.path.join(TMP, "settings.json"))      # 원본 설정·프로젝트는 건드리지 않음
shutil.copytree(os.path.join(BASE, "projects"), os.path.join(TMP, "projects"))
config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core import standalone_export  # noqa: E402
from core.executor import resolve_ik as st_resolve, validate_program as st_validate  # noqa: E402
from program.commands import normalize_all  # noqa: E402
from gui.api import Api  # noqa: E402
from fake_mc_server import FakeMcServer  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=20.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def load_module(out):
    spec = importlib.util.spec_from_file_location("k2sa", os.path.join(out, "k2_standalone.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    standalone_export.EXPORT_ROOT = os.path.join(TMP, "exports")
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    print("1. Export (Studio API)")
    r = api.export_standalone("R2")
    check("Export 성공", r["ok"], r.get("msg"))
    out = r["path"]
    for f in ("k2_standalone.py", "job_data.json", "README.md", "requirements.txt", "실행.bat",
              "lib/safety.py", "lib/safety_cfg.py", "lib/tcp.py", "lib/sim_indy.py"):
        check(f"파일 {f}", os.path.exists(os.path.join(out, f)))
    data = json.load(open(os.path.join(out, "job_data.json"), encoding="utf-8"))
    check("JOB 201·202 들어감", sorted(data["jobs"]) == ["201", "202"], list(data["jobs"]))
    from program import pyfile
    p201 = pyfile.load_py(pyfile.resolve_program("IndyProg_SEQ_ST2_JOB201.py"), m.projects.context("R2"))
    check("JOB 201 명령 = Studio 펼친 명령 그대로 (좌표 포함)", data["jobs"]["201"]["commands"] == p201["commands"])
    j201 = data["jobs"]["201"]["commands"]
    check("HOME·진공·DI 대기·툴 Z 진입(ik_dir) 포함",
          any(c["type"] == "home" for c in j201) and any(c["type"] == "vacuum" for c in j201)
          and any(c["type"] == "wait_di" for c in j201) and any(c.get("ik_dir") for c in j201))
    check("JOB 202 경유점(via) 포함", any(c["type"] == "via" for c in data["jobs"]["202"]["commands"]))
    k = data["k2"]
    check("핸드셰이크 주소 D1040/D1060 배치", k["job_req"] == "D1040" and k["vsn_result"] == "D1074")
    check("PLC·로봇 접속값", data["plc"]["ip"] == "192.168.3.30" and data["plc"]["port"] == 5010
          and data["robot"]["ip"] == "192.168.3.3" and data["robot"]["tcp"][2] == 213)
    rd = open(os.path.join(out, "README.md"), encoding="utf-8").read()
    check("README: 설치·포트 동시사용 경고", "pip install" in rd and "동시에 켜 두지" in rd)
    sh = subprocess.run([sys.executable, "k2_standalone.py", "--show"], cwd=out, capture_output=True, text=True,
                        encoding="utf-8", timeout=30)
    check("--show 실행", sh.returncode == 0 and "JOB 201" in sh.stdout, sh.stderr[-300:])

    print("2. Studio 와 같은 사전검증 결과 (가상 로봇, 실제 JOB 201·202)")
    sa = load_module(out)
    rc = m.settings.robot("R2")
    rc.simulation = True
    rc.enabled = True
    ok, msg = m.connect("R2")
    check("Studio 가상 로봇 연결", ok, msg)
    rb = sa.Robot(data["robot"], sim=True)
    check("단독 가상 로봇 연결", rb.connect()[0])
    for code in ("201", "202"):
        cmds = data["jobs"][code]["commands"]
        try:
            s_cmds = st_resolve(m.robots["R2"], normalize_all(cmds))
            s_rep = st_validate(m.robots["R2"], s_cmds)
            s_res = ("ok" if s_rep["ok"] else next(x["i"] for x in s_rep["items"] if not x["ok"]))
        except ValueError as e:
            s_res = "ik:" + str(e)[:2]
        try:
            a_cmds = sa.resolve_ik(rb, cmds)
            a_ok, a_err, _ = sa.validate_program(rb, a_cmds)
            a_res = "ok" if a_ok else int(a_err.split("번")[0]) - 1
        except ValueError as e:
            a_res = "ik:" + str(e)[:2]
        check(f"JOB {code}: Studio 결과 = 단독 결과", s_res == a_res, f"{s_res} / {a_res}")
    rb.close()
    m.shutdown()

    print("3. 핸드셰이크 (가짜 PLC TCP + pymcprotocol + 가상 로봇)")
    srv = FakeMcServer().start()
    robot = sa.Robot(data["robot"], sim=True)
    robot.connect()
    kin = robot.validator.kin
    home = list(data["robot"]["home_jpos"])
    qa = [home[0] + 30, home[1] + 15, home[2] + 25, home[3], home[4] - 30, home[5]]
    pa = kin.fk(qa)
    up = list(pa)
    up[2] += 80
    job_a = [{"type": "comment", "text": "시험 A"}, {"type": "home", "label": ""},
             {"type": "movej", "jpos": qa, "ik_tpos": up, "ik_min_z": pa[2] + 20, "ik_ref_z": pa[2], "label": "A 진입80"},
             {"type": "movel", "tpos": pa, "label": "A"}, {"type": "vacuum", "action": "on", "label": ""},
             {"type": "wait_di", "addr": 3, "state": True, "timeout": 5.0, "label": "SLIDE_END"},
             {"type": "movel", "tpos": up, "label": "A 진입80"}, {"type": "vacuum", "action": "off", "label": ""},
             {"type": "home", "label": ""}]
    qb = [home[0] - 60, home[1] + 10, home[2] + 20, home[3], home[4] - 20, home[5]]
    job_b = [{"type": "home", "label": ""}, {"type": "movej", "jpos": qb, "vel": 5, "acc": 5, "label": "B (느리게)"},
             {"type": "home", "label": ""}]
    jobs = {"201": {"name": "A", "commands": job_a}, "202": {"name": "B", "commands": job_b}}
    a_cmds = sa.resolve_ik(robot, job_a)
    check("시험 JOB 사전검증 통과", sa.validate_program(robot, a_cmds)[0], sa.validate_program(robot, a_cmds)[1])
    runner = sa.Runner(robot)
    plc = sa.Plc("127.0.0.1", srv.port)
    gw = sa.Gateway(data["k2"], jobs, plc, robot, runner, "manual", poll_s=0.02)
    import threading
    srv.set("D1040", 1)                                  # 시작할 때 이미 REQ=1
    srv.set("D1042", 201)
    th = threading.Thread(target=gw.loop, daemon=True)
    th.start()
    check("PLC 연결", wait(lambda: plc.connected, 5))
    time.sleep(0.3)
    check("시작 시 REQ=1 → 실행 안 함 (ERROR, READY 0, BUSY 0)",
          gw.state == "ERROR" and srv.get("D1044") == 0 and srv.get("D1045") == 0 and not runner.running, gw.state)
    srv.set("D1040", 0)
    check("REQ=0 → 해제, READY 1", wait(lambda: srv.get("D1044") == 1, 3))
    check("CHECK READY 1", wait(lambda: srv.get("D1069") == 1, 3))

    print("  JOB 201 정상 흐름")
    robot.indy.set_di([(3, False)])
    srv.writes.clear()
    srv.set("D1041", 7)
    srv.set("D1042", 201)
    srv.set("D1040", 1)
    check("BUSY 1", wait(lambda: srv.get("D1045") == 1, 3))
    w = [x for x in srv.writes]
    idx = {k_: next((i for i, x in enumerate(w) if x == k_), 99) for k_ in
           [("D1047", 7), ("D1048", 201), ("D1044", 0), ("D1045", 1)]}
    check("순서: Echo → READY 0 → BUSY 1",
          idx[("D1047", 7)] < idx[("D1044", 0)] < idx[("D1045", 1)] and idx[("D1048", 201)] < idx[("D1044", 0)], str(w[:6]))
    check("진공 ON (DO2)", wait(lambda: robot.indy.do[2], 20))
    time.sleep(0.3)
    check("DI3 대기 중엔 DONE 안 됨", srv.get("D1046") == 0 and runner.running)
    robot.indy.set_di([(3, True)])
    check("DONE 1", wait(lambda: srv.get("D1046") == 1, 30))
    check("BUSY 0, Echo 7/201 유지", srv.get("D1045") == 0 and srv.get("D1047") == 7 and srv.get("D1048") == 201)
    check("진공 OFF·HOME 복귀", not robot.indy.do[2] and max(abs(a - b) for a, b in zip(robot.current_q(), home)) < 0.6)
    time.sleep(0.3)
    check("REQ 유지 중 재실행 없음 / READY 0", not runner.running and srv.get("D1044") == 0 and gw.state == "DONE")
    srv.writes.clear()
    srv.set("D1040", 0)
    check("REQ=0 → READY 1", wait(lambda: srv.get("D1044") == 1, 3))
    w = list(srv.writes)
    check("순서: DONE 0 → Echo 0 → READY 1",
          w.index(("D1046", 0)) < w.index(("D1047", 0)) < w.index(("D1044", 1)) and srv.get("D1048") == 0, str(w))

    print("  CHECK (Camera1)")
    srv.writes.clear()
    srv.set("D1061", 7)
    srv.set("D1063", 1)
    srv.set("D1064", 1)
    srv.set("D1060", 1)
    check("CHECK 요청 → READY 0, JUDGING", wait(lambda: gw.c["state"] == "JUDGING" and srv.get("D1069") == 0, 3))
    ok, msg = gw.check_result(1)
    check("PASS 입력", ok, msg)
    check("결과 게시 DONE 1", wait(lambda: srv.get("D1070") == 1, 3))
    vals = [srv.get(f"D{1069 + i}") for i in range(6)]
    check("일괄 쓰기 [READY0, DONE1, CYC 7, CHECK 1, ATT 1, RESULT 1]", vals == [0, 1, 7, 1, 1, 1], str(vals))
    seq = [x for x in srv.writes if x[0] in ("D1070", "D1074")]
    check("Echo·RESULT 가 DONE 과 같은 한 번 쓰기", seq[:2] == [("D1070", 1), ("D1074", 1)], str(seq))
    srv.set("D1065", 1)
    srv.set("D1060", 0)
    check("ACK 1 → DONE 0", wait(lambda: srv.get("D1070") == 0, 3))
    check("ACK 유지 중 READY 0", srv.get("D1069") == 0 and srv.get("D1074") == 1)
    srv.set("D1065", 0)
    check("ACK 0 → Echo·RESULT 0, READY 1",
          wait(lambda: srv.get("D1069") == 1 and srv.get("D1074") == 0 and srv.get("D1071") == 0, 3))

    print("  없는 JOB_CODE")
    srv.set("D1041", 8)
    srv.set("D1042", 999)
    srv.set("D1040", 1)
    check("ERROR + Echo 기록", wait(lambda: gw.state == "ERROR" and srv.get("D1048") == 999, 3))
    check("READY 0, BUSY 0", srv.get("D1044") == 0 and srv.get("D1045") == 0)
    srv.set("D1040", 0)
    check("REQ 0 → READY 1, Echo 0", wait(lambda: srv.get("D1044") == 1 and srv.get("D1048") == 0, 3))

    print("  실행 중 비상정지(로봇 이상 상태)")
    srv.set("D1041", 9)
    srv.set("D1042", 202)
    srv.set("D1040", 1)
    check("JOB 202 BUSY", wait(lambda: srv.get("D1045") == 1, 3))
    wait(lambda: robot.indy._moving, 10)
    time.sleep(0.3)
    with robot.indy._lock:
        robot.indy.op_state = 2                           # VIOLATE (비상정지 등)
    check("→ JOB ERROR, BUSY 0, DONE 0", wait(lambda: gw.state == "ERROR" and srv.get("D1045") == 0, 5)
          and srv.get("D1046") == 0, gw.detail)
    check("로봇 정지", wait(lambda: not robot.indy._moving, 3))
    srv.set("D1040", 0)
    time.sleep(0.4)
    check("이상 상태 동안 READY 0", srv.get("D1044") == 0 and gw.state == "IDLE")
    robot.indy.recover()
    check("복구 후 READY 1", wait(lambda: srv.get("D1044") == 1, 3))

    print("  실행 중 PLC 통신 끊김")
    srv.set("D1041", 10)
    srv.set("D1042", 202)
    srv.set("D1040", 1)
    check("JOB 202 BUSY", wait(lambda: srv.get("D1045") == 1, 3))
    wait(lambda: robot.indy._moving, 10)
    srv.drop_clients()
    check("→ 로봇 정지 + ERROR", wait(lambda: gw.state == "ERROR" and not runner.running, 5), gw.detail)
    check("자동 재연결", wait(lambda: plc.connected, 6))
    check("재연결 뒤 REQ=1 남아 있으면 실행 안 함", not runner.running)
    srv.set("D1040", 0)
    wait(lambda: not robot.indy._moving, 3)
    check("REQ 0 → READY 1", wait(lambda: srv.get("D1044") == 1, 4))
    gw.stop()
    th.join(3)
    gw.shutdown()
    check("종료 시 READY 0 (JOB·CHECK)", srv.get("D1044") == 0 and srv.get("D1069") == 0)
    plc.close()
    robot.close()

    print("4. 스크립트 실행 + Ctrl+C (가상 로봇, 가짜 PLC)")
    srv2 = FakeMcServer().start()
    p = subprocess.Popen([sys.executable, "k2_standalone.py", "--sim-robot", "--plc-ip", "127.0.0.1",
                          "--plc-port", str(srv2.port), "--check", "pass"], cwd=out,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    check("READY 1 올라옴", wait(lambda: srv2.get("D1044") == 1 and srv2.get("D1069") == 1, 15))
    srv2.set("D1061", 3)
    srv2.set("D1063", 1)
    srv2.set("D1064", 2)
    srv2.set("D1060", 1)
    check("--check pass: 자동 PASS 게시", wait(lambda: srv2.get("D1070") == 1 and srv2.get("D1074") == 1, 5))
    try:
        p.send_signal(signal.SIGINT)
    except ValueError:              # Windows Popen은 SIGINT를 못 보냄 → 단독 실행이 남지 않게 끔 (Ctrl+C 시험은 실패로 남음)
        p.kill()
    try:
        so, _ = p.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
        so, _ = p.communicate()
    check("Ctrl+C → 정상 종료", p.returncode == 0, f"rc={p.returncode} {so[-400:]}")
    check("Ctrl+C → READY 0", srv2.get("D1044") == 0 and srv2.get("D1069") == 0)
    logs = os.listdir(os.path.join(out, "logs"))
    lt = open(os.path.join(out, "logs", logs[0]), encoding="utf-8").read() if logs else ""
    check("로그 파일 기록", "종료 요청" in lt and "READY=1" in lt, str(logs))
    srv.stop()
    srv2.stop()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
