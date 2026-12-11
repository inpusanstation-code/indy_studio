# -*- coding: utf-8 -*-
"""시나리오 실행기 시험 (가짜 라인만 씀). python -X utf8 test_scenario.py"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fake_line  # noqa: E402
import scenario_runner as sr  # noqa: E402

SCN = os.path.join(HERE, "scenarios", "10_제품1_전공정.py")
PORT = [18600]


def run(path, fail="", stop_after=None, kill_st3=False, pre=None, live=True):
    PORT[0] += 10
    ports = (PORT[0], PORT[0] + 2, PORT[0] + 4)
    fake = fake_line.start_all(fail=fail, ports=ports)
    if pre:
        pre(fake.plant)
    if kill_st3:
        fake.servers[2].shutdown()
        fake.servers[2].server_close()
    urls = {k: "http://127.0.0.1:%d" % p for k, p in zip(("st1", "st2", "st3"), ports)}

    def ask(text, fake_do=None):
        if fake_do:
            fake.plant.field(fake_do)
        return True
    r = sr.Runner(sr.Line(urls), ask=ask, echo=False)
    r.start(path, live)
    t0 = time.time()
    while r.running():
        if stop_after and time.time() - t0 > stop_after:
            r.stop("시험: 사람이 정지")
            stop_after = None
        time.sleep(0.1)
    st = r.status()
    fake.shutdown()
    return st, list(fake.plant.events), fake.plant


def edited(old, new):
    src = open(SCN, encoding="utf-8").read()
    assert old in src, old
    f = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8")
    f.write(src.replace(old, new))
    f.close()
    return f.name


def main():
    ok = True

    def check(cond, what):
        nonlocal ok
        print(("OK  " if cond else "NG  ") + what)
        ok = ok and cond

    st, ev, _ = run(SCN)
    check(st["state"] == "done", "정상: 끝까지 완료 %s" % st["msg"])

    st, ev, plant = run(SCN, pre=lambda pl: pl.st1.update(M720=1))
    check(st["state"] == "done" and any("ST1 M694" in e for e in ev), "ST1 자동 모드: 수동으로 바꾸고 끝까지")

    st, ev, plant = run(SCN, pre=lambda pl: pl.st2.update(D7000=1))
    check(st["state"] == "done" and any("켜자마자 시작" in e for e in ev) and plant.st2["D7000"] == 0,
          "ST2 시작 명령(D7000) 남음: ST1 1440 뒤에 제어를 켜서 그대로 받고, 끝에 지움 (%s)" % st.get("msg", "")[:60])

    p = edited("timeout=600", "timeout=4")
    st, ev, plant = run(p, fail="st2_job")
    check(st["state"] == "failed" and "안 됨" in st["msg"], "시간 초과: 실패로 멈춤 (%s)" % st["msg"][:80])
    check(plant.st2["M3003"] == 1, "시간 초과: 사이클 중인 ST2에 정지 요청 눌림")
    check(not any("ST1 M681" in e for e in ev) or plant.st1["D7203"] not in (1000, 1010),
          "시간 초과: 이미 대기 중인 ST1에는 정지 안 누름")

    # 시작 전 점검에서 걸리면 아무것도 안 누름 (멈춰 있는 ST2에 정지 토글을 켜 두지 않음)
    # 지난 실행이 남긴 상태: 실행기가 시작 전에 처음 상태로 되돌리고 끝까지
    def leftover(pl):
        pl.st1.update(D7203=1440, D7204=3, M720=1)
        pl.st2.update(D200=99, D206=11, M3000=1, D7000=1, M3003=1)
        pl.st3["estop"] = True
        pl.st3["main"].update(hold=True, ready=False)
    st, ev, plant = run(SCN, pre=leftover)
    check(st["state"] == "done" and any("ST1 M682" in e for e in ev) and any("ST2 home" in e for e in ev),
          "남은 상태(ST1 정지 1440·ST2 99·ST3 비상정지): 자동 초기화 후 끝까지 (%s)" % st.get("msg", "")[:80])
    hi = next((i for i, e in enumerate(ev) if "ST2 home" in e), None)
    check(hi is not None and not any("켜자마자 시작" in e for e in ev[:hi + 1]),
          "초기화 때 ST2가 남은 시작 명령으로 출발하지 않음")

    # 처음부터 다시 (01) 단독
    st, ev, plant = run(os.path.join(HERE, "scenarios", "01_라인_처음으로.py"), pre=leftover)
    check(st["state"] == "done" and plant.st1["D7203"] == 1010 and plant.st2["D200"] == 0 and not plant.st2["M3000"]
          and plant.st3["main"]["ready"], "[처음부터 다시]: 세 역 처음 상태 (%s)" % st.get("msg", "")[:60])

    # 누르지 않는 실행: 초기화도 건너뜀, 아무것도 안 누름
    st, ev, plant = run(SCN, pre=leftover, live=False)
    check(not [e for e in ev if "현장 정리" not in e], "누르지 않는 실행: 초기화도 안 누름")

    st, ev, plant = run(SCN, stop_after=2.0)
    check(st["state"] == "stopped" and plant.st1["D7204"] == 3, "정지 버튼: 정지됨, ST1 PAUSED")
    check(not any("estop" in e for e in ev), "정지 버튼: ST3 운전 중 아니라 비상정지 안 누름")

    st, ev, _ = run(SCN, kill_st3=True)
    check(st["state"] == "failed" and ("통신 끊김" in st["msg"] or "ST3 값 읽힘" in st["msg"]),
          "통신 끊김: 실패 (%s)" % st["msg"][:60])

    p = edited('    line.confirm("ST2 현장 HMI에서 [시작]을 누르세요 (M3001). 누른 뒤 계속.", fake="st2.field_start")',
               "    st2.start()")
    st, ev, plant = run(p)
    check(st["state"] == "failed" and "잠김" in st["msg"], "웹 ST2 시작 잠김: 실패 (%s)" % st["msg"][:70])

    p = edited("st1.to_st2()", "st1.press('M999')")
    st, ev, _ = run(p)
    check(st["state"] == "failed" and "패널에 없는 버튼" in st["msg"], "없는 ST1 버튼 거절")

    p = edited("st1.to_st2()", "1 / 0")
    st, ev, plant = run(p)
    check(st["state"] == "failed" and "코드 오류" in st["msg"] and plant.st1["D7204"] == 3,
          "시나리오 코드 오류: 전체 정지 (%s)" % st["msg"][:70])

    p = edited("    line.fail_if(lambda: st3.hold", "    line.fail_if(lambda: st2.step == 21, \"시험\")\n    line.fail_if(lambda: st3.hold")
    st, ev, _ = run(p)
    check(st["state"] == "failed" and "이상 감지: 시험" in st["msg"], "fail_if: 걸리면 멈춤")
    print("\n전체", "통과" if ok else "실패")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
