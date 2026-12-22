"""라인 처음으로 + 화면에서 등록한 초기화 값 적용. K2 라인 도우미가 자동으로 만든 파일 (직접 고치지 마세요)."""
NAME = "라인 처음으로 + 설정값"
AUTO_RESET = False


def run(line):
    st1, st2, st3 = line.st1, line.st2, line.st3
    line.log("── 처음 상태로 되돌리기 (지금: %s)" % line.snapshot(), "s")
    line.check(lambda: st1.ok, "ST1 값 읽힘 (안 되면 통합 HMI의 PLC10 연결 확인)")
    line.check(lambda: st2.ok, "ST2 값 읽힘 (안 되면 ST2 PC의 웹 HMI 8102 확인)")
    line.check(lambda: st3.ok, "ST3 값 읽힘 (안 되면 ST3 Gateway 8080 확인)")
    line.confirm("라인을 처음 상태로 되돌립니다. 남은 단계·정지·이상을 지우고 원점으로 돌립니다. (기본 순서를 고쳐서 씀: 끈 단계 1개) 로봇 주변에 사람이 없고, 컨베이어 위에 남은 제품·팔레트를 치웠고(ST1 컨3 끝·ST2 컨베이어·ST3 판 위), ST1 투입부에 이번에 쓸 제품을 놓았나요?", fake="reset_clear")
    if not line.live:
        line.log("(누르지 않음) 처음 상태로 되돌리기는 건너뜀 · 누르지 않는 실행이라 지금 상태 그대로 진행", "w")
        return _values(line)
    line.log("기본 순서에서 끈 단계라 건너뜀: ST3 제품 표시", "w")
    if st1.auto:
        st1.manual()
        line.wait_until(lambda: not st1.auto, timeout=5, what="ST1 운전 모드 = 수동")
    if not (st1.step == 1010 and st1.status in (0, 5)):
        if st1.status in (1, 2):
            st1.stop()
            line.wait_until(lambda: st1.status == 3, timeout=10, what="ST1 정지됨")
        st1.reset()
        try:
            line.wait_until(lambda: st1.step == 1010 and st1.status in (0, 5), timeout=90, what="ST1 리셋 → 원점 복귀 → 운전 대기(1010)")
        except Exception as e:
            if getattr(e, "by_user", False) or st1.status == 4:
                raise
            st1.home()
            line.wait_until(lambda: st1.step == 1010 and st1.status in (0, 5), timeout=60, what="ST1 원점(M684) → 운전 대기(1010)")
    st2.set_control(False)
    line.wait_until(lambda: st2.control == 0, timeout=5, what="ST2 제어 끔 (남은 시작 명령 지움)")
    if st2.step in (98, 99):
        st2.reset()
        line.sleep(1)
    if st2.step != 0:
        st2.home()
    line.wait_until(lambda: st2.step == 0, timeout=10, what="ST2 처음으로 → 스텝 0 (안 되면 ST2 비상정지 확인)")
    if bool(st2.stop_req) != False:
        st2.stop(False)
        line.wait_until(lambda: bool(st2.stop_req) == False, timeout=5, what="ST2 정지 요청 꺼짐")
    if st3.running:
        line.wait_until(lambda: not st3.running, timeout=120, what="ST3 사이클 끝 (운전 중이라 기다림)")
    if st3.estop_on:
        st3.estop(False)
        line.wait_until(lambda: not st3.estop_on, timeout=5, what="ST3 비상정지 해제")
    if st3.hold:
        st3.reset()
    if st3.hold or not st3.ready:
        line.wait_until(lambda: st3.ready and not st3.hold, timeout=60, what="ST3 준비 완료 (안 되면 ST3 로봇 연결·안전 위치, 판 위 비었는지, ST3 HMI 알람 확인)")
    line.log("── 기본 순서 끝: %s" % line.snapshot(), "ok")
    return _values(line)


def _values(line):
    st1, st2, st3 = line.st1, line.st2, line.st3
    line.log("등록한 값 0개 적용 끝")


def on_abort(line):
    line.log("초기화 중단: " + line.snapshot())
