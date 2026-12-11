"""세 역이 읽히는지, 모두 시작 전 대기 상태인지 확인만 한다. 버튼을 누르지 않아 실제 라인에서 언제든 돌려도 된다."""
AUTO_RESET = False      # 읽기만 하는 점검이라 초기화 안 함
NAME = "라인 상태 점검 (누르지 않음)"


def run(line):
    st1, st2, st3 = line.st1, line.st2, line.st3
    bad = []

    def see(ok, what):
        line.log(("맞음  " if ok else "아님  ") + what, "ok" if ok else "e")
        if not ok:
            bad.append(what)

    see(st1.ok, "ST1 읽힘 (통합 서버 → PLC10 5103)")
    see(st2.ok, "ST2 읽힘 (ST2 웹 HMI → PLC30)")
    see(st3.ok, "ST3 읽힘 (ST3 Gateway → PLC40)")
    if st1.ok:
        see(st1.step == 1010 and st1.status != 4, "ST1 운전 대기(1010), 오류 아님  [단계 %s, 상태 %s]" % (st1.step, st1.status))
    if st2.ok:
        see(st2.step == 0 and not st2.stop_req, "ST2 스텝 0, 정지 요청 없음  [스텝 %s, M3003 %s]" % (st2.step, st2.stop_req))
        line.log("ST2 제어: %s" % ("ST2 현장 (M3000=1)" if st2.control else "MAIN (M3000=0)"))
    if st3.ok:
        see(st3.ready and not st3.estop_on and not st3.hold,
            "ST3 준비 완료, 비상정지·보류 아님  [ready %s, 비상정지 %s, 보류 %s]" % (st3.ready, st3.estop_on, st3.hold))
    line.log(line.snapshot())
    line.log("지금 시작하면 걸리는 곳 %d개: %s" % (len(bad), ", ".join(bad)) if bad else "모두 시작 가능 상태", "w" if bad else "ok")
