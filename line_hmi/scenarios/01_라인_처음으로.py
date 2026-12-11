"""라인 전체를 처음 상태(ST1 1010 · ST2 스텝 0·제어 끔 · ST3 준비 완료)로 되돌리기만 함.
통합 HMI [처음부터 다시] 버튼이 이것을 돌린다. 다른 시나리오는 실행기가 시작 전에 이것을 자동으로 하므로 따로 부를 필요 없음.
하는 일은 line.reset_all() 설명 참고 (scenario_runner.py).
"""
NAME = "라인 처음으로 (세 역 초기화)"
AUTO_RESET = False      # 이 파일이 초기화 자체라서 실행기의 자동 초기화는 끔


def run(line):
    line.reset_all("라인을 처음 상태로 되돌립니다.")


def on_abort(line):
    # 초기화 중에 멈추면 더 누르지 않고 그대로 둠 (사람이 현장 확인)
    line.log("초기화 중단: " + line.snapshot())
