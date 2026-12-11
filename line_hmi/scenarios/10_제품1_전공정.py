"""제품 1개를 ST1 → ST2 → ST3 끝까지. 이 실행기가 MAIN 역할: 세 역 상태를 모아 보고 순서대로 각 역에 명령 (역끼리 신호 없음, 받는 쪽 먼저·보내는 쪽 나중).

12/11 10:46 새 PLC30 래더 기준
- ST2_SOLO가 스캔에 없어 단독 시작(M3004)은 효과 없음.
- 시작 M3001·정지 M3003은 ST2 제어(M3000) 켜졌을 때만 받음. 정지는 새 사이클만 막음(진행 중 스텝은 계속).
- ST2 웹 HMI(8102)는 M3000이 켜지면 [시작]을 잠금 → 웹으로는 못 누름. 그래서 ST2 시작은 사람 확인 단계.
- ST2는 시작 명령(D7000)이 1로 남아 있으면 제어(M3000)를 켜는 순간 바로 시작함 → 제어는 ST1이 1440에 온 뒤에 켜고, 끝나면 끔(D7000 지움).
ST1은 운전 모드가 자동(M720=1, MAIN)이면 패널 시작·넘김을 무시 → 수동(M694)으로 바꾼 뒤 시작.
ST3는 받는 쪽이 끌어옴: ST2 송출(31) 때 ST3 [시작] → 컨베이어1 → 센서1(X101) 도착. 비전이 꺼져 있어 [제품 있음] 표시와 검사 판정은 실행기·사람이 함.
시작 전 초기화(세 역을 처음 상태로)와 현장 확인은 실행기가 자동으로 함.
"""
NAME = "제품 1개 전 공정 (ST1 → ST2 → ST3)"
PRODUCT = 1


def run(line):
    st1, st2, st3 = line.st1, line.st2, line.st3

    # 시작 전 점검 (아무것도 누르기 전. 안 맞으면 무엇을 하라는지와 함께 멈춤, 정지 명령도 안 보냄)
    line.check(lambda: st1.ok, "ST1 값 읽힘 (안 되면 통합 HMI의 PLC10 연결 확인)")
    line.check(lambda: st2.ok, "ST2 값 읽힘 (안 되면 ST2 PC .36의 웹 HMI 8102가 켜져 있는지 확인)")
    line.check(lambda: st3.ok, "ST3 값 읽힘 (안 되면 ST3 PC .41이 켜져 있고 네트워크·Gateway 8080이 켜져 있는지 확인)")
    line.check(lambda: st1.status != 4, "ST1 오류 아님 (오류면 ST1 현장에서 리셋)")
    line.check(lambda: st1.step == 1010, "ST1 운전 대기(1010) (아니면 ST1 원점 복귀 후 다시)")
    line.check(lambda: st2.step not in (90, 98, 99), "ST2 NG·정지·이상 아님 (90/98/99면 ST2 현장 HMI에서 리셋·원점 후 다시)")
    line.check(lambda: st2.step == 0, "ST2 대기(스텝 0)")
    line.check(lambda: not st2.stop_req, "ST2 정지 요청 꺼짐 (켜져 있으면 ST2 현장 HMI에서 [정지]를 다시 눌러 끄기)")
    line.check(lambda: not st3.estop_on and not st3.hold, "ST3 비상정지·보류 아님 (ST3 HMI에서 해제·리셋)")
    line.check(lambda: st3.ready and not st3.running, "ST3 준비 완료")

    # 여기부터는 어느 단계에서든 이게 참이 되면 바로 멈추고 전체 정지
    line.fail_if(lambda: st1.status == 4, "ST1 오류(ERROR)")
    line.fail_if(lambda: st2.step in (90, 98, 99), "ST2 NG 보류(90)·정지(98)·이상(99)")
    line.fail_if(lambda: st3.estop_on, "ST3 비상정지")
    line.fail_if(lambda: st3.hold, "ST3 보류")
    # (현장 확인은 실행기가 시작 전 '처음 상태로 되돌리기'에서 한 번 받음)

    # ST1: 자동(MAIN) 모드면 패널 시작·넘김(M680·M683)을 무시하므로 수동으로
    if st1.auto:
        st1.manual()
        line.wait_until(lambda: not st1.auto, timeout=5, what="ST1 운전 모드 = 수동")
    st1.start()
    line.wait_until(lambda: st1.step != 1010, timeout=5, what="ST1 시작됨")
    line.wait_until(lambda: st1.step == 1440, timeout=300, what="ST1 작업 끝 · ST2 넘김 대기(1440)")

    # 경계 ①: 받는 쪽(ST2)을 먼저. ST2 스텝 11은 15초 안에 X10에 팔레트가 안 오면 99라서 ST1이 1440에 온 뒤에 시작
    # ST2 제어(M3000)는 여기서 켬: 시작 명령(D7000=1)이 남아 있으면 켜는 순간 ST2가 바로 시작하기 때문
    line.check(lambda: st2.step == 0 and not st2.stop_req, "ST2 아직 대기·정지 요청 꺼짐")
    st2.set_control(True)
    line.wait_until(lambda: st2.control == 1, timeout=5, what="ST2 제어 = ST2")
    line.sleep(0.5)
    if st2.step == 0:
        line.confirm("ST2 현장 HMI에서 [시작]을 누르세요 (M3001). 누른 뒤 계속.", fake="st2.field_start")
    else:
        line.log("ST2가 제어를 켜자마자 시작함 (남아 있던 시작 명령 D7000=1)")
    line.wait_until(lambda: st2.step == 11, timeout=30, what="ST2 받을 준비(스텝 11)")
    st1.to_st2()
    line.wait_until(lambda: st1.step != 1440, timeout=5, what="ST1 넘김 시작")
    line.wait_until(lambda: st2.step >= 21, timeout=20, what="ST2 팔레트 도착(스텝 21 이상)")
    line.wait_until(lambda: st1.step == 1010, timeout=30, what="ST1 사이클 끝(1010)")

    # ST2 조립·검사
    line.wait_until(lambda: st2.step >= 31, timeout=600, what="ST2 조립·검사 끝, 송출 시작(스텝 31 이상)")

    # 경계 ②: ST2 → ST3. ST3는 받는 쪽이 끌어옴: [시작]을 받으면 10번 인수에서 컨베이어1을 돌리다 센서1(X101)에 닿으면 멈춤
    # 준비 완료에는 컨베이어1 센서 꺼짐·판 위 제품 없음이 들어 있으므로 [제품 있음]은 켜지 않고 시작
    line.check(lambda: st3.ready and not st3.sensor1 and not st3.product_present, "ST3 받을 준비 (컨베이어1 비었고 판 위 제품 없음)")
    st3.start(PRODUCT)
    line.wait_until(lambda: st3.running and st3.step >= 10, timeout=10, what="ST3 인수 시작(컨베이어1)")
    line.wait_until(lambda: st2.step == 0, timeout=60, what="ST2 송출 끝(스텝 0)")
    line.wait_until(lambda: st3.sensor1 or st3.step >= 20, timeout=60, what="ST3 팔레트 도착(센서1)")

    # ST3 조립·적재 (로봇 3)
    line.wait_until(lambda: st3.step >= 50, timeout=300, what="ST3 조립·적재 끝(스텝 50)")
    # 비전이 꺼져 있으면 판 위 제품 있음을 사람 대신 표시 (Gateway 화면의 [제품 있음]과 같음)
    if st3.step == 50 and not st3.product_present:
        st3.product(True)
    # 검사: 비전이 꺼져 있으면 사람이 판정
    line.wait_until(lambda: st3.inspect_req or st3.step > 70, timeout=120, what="ST3 검사 위치·검사 요청")
    if st3.inspect_req:
        line.confirm("ST3 검사: 제품이 합격인가요? (확인 = 합격, 불량이면 [정지] 후 ST3 화면에서 불량 판정)",
                  fake="st3.judge_pass")
        st3.inspect(True)
    # 분류 뒤 판 위 제품 없음 표시
    line.wait_until(lambda: st3.step >= 110 or not st3.running, timeout=300, what="ST3 분류 끝(스텝 110)")
    if st3.step == 110 and st3.product_present:
        st3.product(False)
    line.wait_until(lambda: not st3.running and st3.step == 0, timeout=120, what="ST3 사이클 완료")

    # ST2 제어를 끔: 래더가 시작 명령(D7000)을 지워서 다음에 제어를 켤 때 저절로 시작하지 않게
    st2.set_control(False)
    line.wait_until(lambda: st2.control == 0, timeout=5, what="ST2 제어 = MAIN (시작 명령 지움)")
    line.check(lambda: st1.step == 1010 and st2.step == 0 and not st3.running, "끝 상태: 세 역 모두 대기")


# 멈출 때 (시간 초과·이상·정지 버튼). 없으면 line.stop_all()
def on_abort(line):
    line.stop_all()
