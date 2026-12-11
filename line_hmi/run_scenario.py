# -*- coding: utf-8 -*-
"""전체 공정 시나리오 실행 (명령줄).

  python run_scenario.py                                   시나리오 목록
  python run_scenario.py scenarios\\10_제품1_전공정.py --fake   가짜 라인(fake_line.py)으로 실행, 사람 확인은 자동
  python run_scenario.py scenarios\\10_제품1_전공정.py --live   실제 라인 (실행 이라고 입력해야 시작)
  python run_scenario.py scenarios\\00_라인_상태_점검.py         --live 없이도 되는 것: 누르는 단계가 없는 시나리오
  python run_scenario.py ... --nopress                     실제 값을 읽으며 흐름만 (버튼은 누르지 않음)

Ctrl+C = 전체 정지 후 끝. ST1 버튼은 통합 HMI 서버를 거쳐 누르므로 통합 서버가 켜져 있어야 함.
"""
import argparse
import os
import sys

import scenario_runner as sr


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="K2 라인 전체 공정 시나리오 실행")
    ap.add_argument("file", nargs="?", help="scenarios 안의 .py (이름만 써도 됨)")
    ap.add_argument("--fake", action="store_true", help="가짜 라인으로")
    ap.add_argument("--live", action="store_true", help="실제 라인으로 (버튼을 누름)")
    ap.add_argument("--nopress", action="store_true", help="실제 값만 읽고 버튼은 누르지 않음")
    a = ap.parse_args(argv)
    if not a.file:
        for s in sr.list_scenarios():
            print("%-32s %s\n%34s%s" % (s["file"], s["name"], "", s["desc"].replace("\n", "\n" + " " * 34)))
        return 0
    path = sr.find_scenario(a.file)
    fake = None
    if a.fake:
        import fake_line
        fake = fake_line.start_all(fail=os.environ.get("FAKE_FAIL", ""))
        line = sr.Line(sr.FAKE_URLS)
    else:
        line = sr.Line(sr.cfg_urls())
        src = open(path, encoding="utf-8").read()
        presses = any(k in src for k in (".start(", ".stop(", ".to_st2(", ".press(", ".reset(", ".home(", ".estop(",
                                         ".product(", ".set_control(", ".resume(", ".cmd(", "stop_all("))
        if presses and not (a.live or a.nopress):
            print("이 시나리오는 버튼을 누릅니다. --fake (가짜 라인), --live (실제 라인), --nopress (누르지 않음) 중 하나를 주세요.")
            return 2
        if a.live:
            print("실제 라인에서 실행합니다: %s\n  ST1 %s · ST2 %s · ST3 %s" % (
                os.path.basename(path), line.urls["st1"], line.urls["st2"], line.urls["st3"]))
            print("현장에 사람이 있고 비상정지를 누를 수 있는지 확인하세요. 시작하려면  실행  을 입력:")
            if input("> ").strip() != "실행":
                print("취소")
                return 1

    def ask(text, fake_do=None):
        if fake:
            print("    (가짜 라인: 자동 확인) " + text)
            if fake_do:
                fake.plant.field(fake_do)
            return True
        ans = input("    ▶ %s\n      Enter = 계속, q = 정지 > " % text).strip().lower()
        return ans not in ("q", "ㅂ", "stop", "정지")

    r = sr.Runner(line, ask=ask)
    try:
        r.start(path, live=not a.nopress)
        r.wait()
    except KeyboardInterrupt:
        r.stop("Ctrl+C")
        r.wait()
    except sr.Refused as e:
        print(e)
        return 2
    if fake:
        fake.shutdown()
    return 0 if r.status()["state"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
