"""(여기에 시나리오 설명. 이 파일은 _로 시작해서 목록에 안 나옴. 복사해서 이름 바꿔 쓰기)
규칙·단계 번호·예시는 scenarios/시나리오_작성_가이드.md (통합 HMI 탭의 [시나리오 작성 가이드])

쓸 수 있는 것
  값      st1.step(D7203) st1.status(D7204, 4=오류) st1["D7207"]
          st2.step(D200) st2.control(M3000) st2.stop_req(M3003) st2.warn(D212) st2["D7020"]
          st3.ready running done hold estop_on step product_present  st3["main.pass_count"]
          st1.ok / st2.ok / st3.ok (읽히는지)
  누르기  st1.start() stop() reset() to_st2() home() press("M693") press("D7225=4")
          st2.set_control(True/False) start() stop(on=True/False) reset() resume() home()
          st3.start(product) product(True) reset() estop(True/False) cmd("inspect", result="pass")
  흐름    line.wait_until(lambda: 조건, timeout=초, what="설명", hold=0)
          line.check(lambda: 조건, "설명")      line.confirm("사람에게 묻기")
          line.fail_if(lambda: 조건, "설명")    line.sleep(초)  line.log("기록")
          line.stop_all()   line.snapshot()
  보통 Python 그대로 (for, if, 함수, 변수). 반복은 for i in range(2): ...
"""
NAME = "새 시나리오"


def run(line):
    st1, st2, st3 = line.st1, line.st2, line.st3
    line.fail_if(lambda: st2.step in (90, 98, 99), "ST2 NG·정지·이상")
    line.check(lambda: st1.step == 1010, "ST1 운전 대기")
    line.log(line.snapshot())
