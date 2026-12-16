"""
JOB 1회 처리·검사 기록 시험 (2026-12-16 MAIN 작업지시 2·4·5번). 가상 로봇 + 가상 PLC, 카메라 안 켬, 실기 불필요
    python tests/test_k2_once.py
  - 같은 REQ 를 계속 읽어도 1회만 실행
  - 완료한 (CYCLE_ID, JOB_CODE) 요청이 다시 오면 로봇 다시 안 움직임 (done: DONE 다시 알림 / error: 3011)
  - 사이에 CHECK 가 있으면 같은 JOB 도 새 작업 (재작업 203 두 번 등)
  - Studio 재시작·PLC 재연결 때 켜져 있던 REQ 는 실행 안 함
  - 했다치고(가짜 완료)는 완료 기억에 안 남김
  - 공정 로그에 REQ ON/OFF·DONE 쓰기 ms 시각
  - 검사 기록: 같은 (CYCLE, CHECK, ATTEMPT) 재전송 = 같은 ID, 원본·표시본·시각
"""
import glob
import json
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

TMP = tempfile.mkdtemp(prefix="k2once_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
import core.vision as vision  # noqa: E402

vision.Camera.start = lambda self, *a, **k: None          # 실제 카메라(Studio 가 쓰는 중)를 열지 않음
vision.work_camera_folder = lambda: os.path.join(TMP, "vision_work")

from core.manager import RobotManager  # noqa: E402
from plc.k2_gateway import K2JobGateway  # noqa: E402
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
    for key, v in config.K2_ST2_ADDR.items():
        setattr(k, key, v)
    home = list(rc.home_jpos); q = list(home); q[0] += 5
    cmds = [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}]
    f201 = os.path.basename(pyfile.export_program("once_201", cmds, "Indy7", "", folder=config.PROGRAM_DIR))
    f203 = os.path.basename(pyfile.export_program("once_203", cmds, "Indy7", "", folder=config.PROGRAM_DIR))
    k.enabled, k.check_mode = True, "pass"
    k.job_programs = {"201": f201, "203": f203}
    k.job_timeouts_ms = {}
    m.settings.save()
    assert m.connect(rid)[0]
    runs = []
    orig = m.run_program_file

    def counting(r, f, loop=False, source="manual"):
        runs.append(f)
        return orig(r, f, loop, source)
    m.run_program_file = counting
    m.k2.refresh()
    plc, rd, w = m.plc, m.plc.read, m.plc.write
    ch = m.k2.ch[rid]
    check("READY=1", wait(lambda: rd("D1044") == 1))

    def job(cyc, code, keep=0.0):
        w("D1041", cyc); w("D1042", code); w("D1040", 1)
        ok = wait(lambda: rd("D1046") == 1 or ch.state == "ERROR", 30)
        time.sleep(keep)
        return ok

    def req_off():
        w("D1040", 0)
        return wait(lambda: rd("D1046") == 0 and (rd("D1044") == 1 or ch.state == "ERROR"))

    def chk(cyc, cid, att):
        w("D1061", cyc); w("D1063", cid); w("D1064", att); w("D1060", 1)
        wait(lambda: rd("D1070") == 1)
        w("D1065", 1); w("D1060", 0); wait(lambda: rd("D1070") == 0); w("D1065", 0)
        return wait(lambda: rd("D1069") == 1)

    print("1. JOB 201 / 458: REQ 를 1.5초 켜 둔 채 계속 읽어도 1회")
    check("DONE", job(458, 201, keep=1.5))
    check("실행 1회", len(runs) == 1, runs)
    check("완료 기억 (458, 201)", ch.last_done == (458, 201), ch.last_done)
    check("REQ OFF → READY", req_off())

    print("2. 같은 요청(458, 201)이 다시 옴 (사이에 CHECK 없음) → 로봇 안 움직이고 DONE 다시")
    n = len(runs)
    check("DONE 다시", job(458, 201))
    check("BUSY 안 켬", rd("D1045") == 0)
    check("로봇 실행 안 함", len(runs) == n, runs)
    check("기록에 '이미 완료'", any("이미 완료" in h["msg"] for h in ch.history[-3:]))
    check("REQ OFF → READY", req_off())

    print("3. CHECK 1 (458, ATTEMPT 1) 뒤 같은 JOB → 새 작업으로 실행")
    check("CHECK 끝", chk(458, 1, 1))
    check("완료 기억 지움", ch.last_done is None, ch.last_done)
    n = len(runs)
    check("DONE", job(458, 201))
    check("실행 1회 더", len(runs) == n + 1, runs)
    req_off()

    print("4. 재작업 203 두 번 (사이에 재검): 둘 다 실행")
    n = len(runs)
    chk(458, 1, 1); job(458, 203); req_off()
    chk(458, 1, 2); job(458, 203); req_off()
    check("203 두 번 실행", len(runs) == n + 2, runs)

    print("5. dup_job_mode=error: 같은 요청 → 오류(3011), 로봇 안 움직임")
    k.dup_job_mode = "error"
    n = len(runs)
    job(458, 203)
    check("ERROR 상태 3011", ch.state == "ERROR" and ch.reason == 3011, (ch.state, ch.reason))
    check("로봇 실행 안 함", len(runs) == n)
    w("D1040", 0)
    check("REQ OFF → 오류 해제, READY", wait(lambda: ch.state == "IDLE" and rd("D1044") == 1))
    k.dup_job_mode = "done"

    print("6. Studio 재시작 흉내: 꺼진 동안 REQ 켜짐(459, 201) → 켜져도 실행 안 함")
    m.k2.stop()
    w("D1041", 459); w("D1042", 201); w("D1040", 1)
    n = len(runs)
    m.k2.refresh()
    check("시작 시 남은 REQ 실행 안 함 (오류)", wait(lambda: ch.state == "ERROR") and len(runs) == n, (ch.state, runs))
    check("DONE 안 냄", rd("D1046") == 0)
    w("D1040", 0)
    check("REQ OFF → 해제", wait(lambda: ch.state == "IDLE" and rd("D1044") == 1))
    check("새 REQ 는 실행", job(459, 201) and len(runs) == n + 1)
    # REQ 켠 채 PLC 재연결
    print("7. REQ 켜진 채 PLC 재연결 → 이미 완료한 JOB 은 DONE 유지, 다시 실행 안 함")
    n = len(runs)
    ch.plc_was = False
    time.sleep(0.5)
    check("재연결 뒤 DONE 유지, 실행 안 함", rd("D1046") == 1 and len(runs) == n, (ch.state, rd("D1046")))
    req_off()
    print("7b. 완료 안 된 REQ 가 켜진 채 재연결 → 실행 안 함")
    m.k2.stop()
    w("D1041", 460); w("D1042", 201); w("D1040", 1)
    m.k2.refresh()
    ch.plc_was = False
    time.sleep(0.5)
    check("실행 안 함·DONE 0", len(runs) == n and rd("D1046") == 0, (ch.state, runs))
    w("D1040", 0); wait(lambda: ch.state == "IDLE")

    print("8. 완료 기억은 파일에도 (Studio 다시 켜도)")
    job(461, 201); req_off()
    g2 = K2JobGateway(m)
    check("새 Gateway 가 (461, 201) 기억", g2.ch[rid].last_done == (461, 201), g2.ch[rid].last_done)

    print("9. 했다치고 DONE 은 완료 기억에 안 남김")
    m.k2.set_skip(rid, True)
    job(462, 201); req_off()
    check("완료 기억 그대로 (461, 201)", ch.last_done == (461, 201), ch.last_done)
    m.k2.set_skip(rid, False)

    print("10. 공정 로그에 ms 시각 (REQ ON → DONE=1 → REQ OFF)")
    evs = []
    for fn in glob.glob(os.path.join(TMP, "events", "*.jsonl")):
        with open(fn, encoding="utf-8") as f:
            evs += [json.loads(x) for x in f if x.strip()]
    names = [e["name"] for e in evs]
    check("JOB_REQ_ON 기록", "JOB_REQ_ON" in names)
    check("JOB_REQ_OFF 기록", "JOB_REQ_OFF" in names)
    done_on = [e for e in evs if e["name"] == "K2_OUT" and e.get("detail", {}).get("signal") == "job_done"
               and e["detail"].get("val") == 1]
    check("DONE=1 쓰기 기록", bool(done_on))
    check("시각이 ms 까지", bool(done_on) and len(done_on[0]["ts"].split(".")[1]) >= 3, done_on[:1])
    check("CYCLE·JOB 같이", bool(done_on) and done_on[0].get("cycle_id") == 458 and done_on[0].get("job_code") == 201,
          done_on[:1])

    print("11. 검사 기록: 원본·표시본·시각, 재전송 같은 ID")
    import numpy as np
    recs = vision.CheckRecords(TMP)
    img = np.zeros((40, 60, 3), np.uint8)
    a = recs.open(cycle_id=458, check_id=3, attempt=1)
    recs.add_shot(a, img, img, {"result": 1, "text": "PASS", "msg": "부품1 정상", "parts": [{"name": "p1", "ok": True}]})
    recs.mark(a, "posted", result=1, result_name="PASS")
    recs.mark(a, "acked")
    b = recs.open(cycle_id=458, check_id=3, attempt=1)
    recs.add_shot(b, img, img, {"result": 1, "text": "PASS", "msg": "다시"})
    check("재전송 같은 ID", a["id"] == b["id"], (a["id"], b["id"]))
    check("재전송 횟수 1", b["retransmit"] == 1)
    d = os.path.join(TMP, "checks", a["day"], a["id"])
    check("사진 4장 (shot1·2 원본·표시본)", sorted(os.listdir(d)) == ["meta.json", "shot1_annotated.jpg", "shot1_original.jpg",
                                                                  "shot2_annotated.jpg", "shot2_original.jpg"], os.listdir(d))
    meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
    r0 = meta["requests"][0]
    check("요청·판정·게시·ACK 시각", all(r0.get(x) for x in ("req_ts", "judged_ts", "posted_ts", "acked_ts")), r0)
    check("검사 종류 이름", meta["check_type"] == "ST1 차체 선검사(도착)", meta["check_type"])
    c1 = recs.open(cycle_id=0, check_id=1, attempt=1)
    time.sleep(0.01)
    c2 = recs.open(cycle_id=0, check_id=1, attempt=1)
    check("CYCLE 0 은 요청마다 새 ID", c1["id"] != c2["id"])
    check("하루 목록 파일", os.path.exists(os.path.join(TMP, "checks", f"index_{a['day']}.jsonl")))

    print("12. Gateway CHECK 요청이 검사 기록을 만듦 (시험용 자동 PASS)")
    n0 = len(recs.list())
    chk(463, 1, 1)
    lst = [r for r in m.vision.checks.list() if r["cycle_id"] == 463]
    check("기록 1건", len(lst) == 1, lst)
    check("게시·ACK 시각", bool(lst) and lst[0]["requests"][-1].get("posted_ts") and lst[0]["requests"][-1].get("acked_ts"), lst)
    check("결과 PASS", bool(lst) and lst[0].get("result") == 1)
    check("기록에 검사 ID", any("검사 ID" in h["msg"] for h in ch.history[-6:]))

    m.k2.stop()
    m.disconnect(rid) if hasattr(m, "disconnect") else None
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    shutil.rmtree(TMP, ignore_errors=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
