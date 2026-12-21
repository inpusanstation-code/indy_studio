# K2 라인 통합 HMI

각 역이 이미 쓰는 HMI 화면을 그대로 한 창에 묶은 앱입니다. 새로 그린 것은 위의 요약 카드뿐입니다.

| 탭 | 화면 | 값 |
|---|---|---|
| ST1 차체 조립 | ST1 현장 패널(GP-Pro EX, stations/st1/hmi) 배경 7장·부품 위치를 웹으로 옮김. 버튼은 확인 창 뒤 PLC10에 씀 | ST1 모니터 192.168.3.11:8077 /state + PLC10 MC 5103 |
| ST2 파워팩 조립 | http://192.168.3.36:8102/ 그대로 | 원래 HMI |
| ST3 최종 검사 | http://192.168.3.41:8080/panel 그대로 | 원래 HMI |
| ST1 모니터 | http://192.168.3.11:8077/ 그대로 | 원래 HMI |
| MAIN 통신 모니터 | 비어 있음 (MAIN PC 127.0.0.1에서만 열림) | - |

실행: `실행.bat` (또는 `python line_hmi.py`). 다른 PC 브라우저에서 `http://<이 PC IP>:8100` (Studio PC는 IP가 바뀌므로 언제나 열리는 주소 http://192.168.3.36:8102/studio.html 를 씀). 이 PC만: `--local`.
Indy Studio [통합 HMI] 탭도 같은 서버를 켭니다(`indy_studio/line_hmi`는 이 폴더 복사본). 이미 켜져 있으면 그것을 씁니다.

- 전체 보기: 세 역 화면을 나란히 축소, 눌러도 조작되지 않음(누르면 그 역 탭).
- ST2·ST3 탭: 원래 HMI 그대로라 버튼도 원래 규칙대로 동작.
- ST1 탭 버튼: 통합 서버가 PLC10(192.168.3.10) MC 5103(TCP, 바이너리)으로 씀. 쓰는 것은 ST1 패널(GP-Pro)과 같은 스위치 주소·값뿐
  (비트 M680~M684·M693·M694 = 잠깐 ON 뒤 OFF(1초 누름 버튼은 1.2초), 워드 D7225·D7229 = 상수 한 번). 누를 때마다 확인 창, 기록은 st1_press.log.
  5103이 안 열려 있으면 ST1 탭은 보기 전용이고 버튼을 누르면 안내만 뜸. 설정은 line_hmi.json의 st1_plc.
- PLC10 직접 읽기: D7200~D7239·M664·M720 (ST1 모니터가 안 주는 교시 화면 값 포함).
- 통합 서버가 PLC에 붙는 것은 위 ST1 버튼용 PLC10 연결 하나뿐. 주소·포트는 `line_hmi.json`. Python 3.7 이상, 표준 라이브러리만.

## 로그 (탭 [로그])

통합 서버가 모은 ST1·ST2·ST3 기록을 시간순으로 보여 줍니다(역별·경고/알람 거르기·찾기·멈춤·JSONL 받기). 다른 팀 PC는 읽기만 합니다.

| 역 | 가져오는 곳 |
|---|---|
| ST1 | ST1 모니터 /state 의 log (단계 전이·로봇·신호 점검), PLC10 버튼 연결, 통합 HMI에서 누른 버튼 |
| ST2 | 이 PC Indy Studio 일별 로그 `../indy_studio/logs/YYYYMMDD.log` (line_hmi.json studio_log_dir) |
| ST3 | ST3 패널 /api/state 의 events·alarms |
| 공통 | 통합 서버가 본 변화: HMI 연결 끊김/복구, 상태·단계·알람·제어 표시 바뀜 |

저장: `logs/line_YYYYMMDD.jsonl`, 한 줄 = `{"seq","t","ts","st":"st1|st2|st3|line","src","level":"info|warn|alarm","text"}`.
다른 프로그램(시나리오 실행기 등)은 `GET /api/logs?after=<마지막 seq>&st=st1,st2&limit=500` → `{"seq", "items":[...]}` 로 이어 받으면 됩니다.
서버를 다시 켜면 오늘 파일을 읽어 이어 갑니다. ST2 현장 HMI(.36)는 알람 이력을 그 PC 브라우저에만 두어 가져오지 못합니다(ST2 값 변화는 공통 로그로 기록).

## 시나리오 실행 (MAIN 역할: Python 파일로 전체 공정을 순서대로)

시나리오 = `scenarios/*.py` 안의 `run(line)` 함수. 실행기가 세 역 상태를 모아 보고, 순서대로 각 역에 명령합니다(역끼리 신호를 주고받는다고 가정하지 않음).
새 시나리오는 `scenarios/_템플릿.py`를 복사해서 씁니다(쓸 수 있는 값·버튼 목록이 맨 위에 있음).

```python
NAME = "제품 1개 전 공정"
def run(line):
    st1, st2, st3 = line.st1, line.st2, line.st3
    line.fail_if(lambda: st2.step in (90, 98, 99), "ST2 NG·정지·이상")      # 언제든 참이 되면 전체 정지
    line.check(lambda: st1.step == 1010, "ST1 운전 대기")
    st1.start()
    line.wait_until(lambda: st1.step == 1440, timeout=300, what="ST1 넘김 대기")
    line.confirm("ST2 현장 HMI에서 [시작]을 누르세요")
    ...
def on_abort(line):          # 없으면 line.stop_all()
    line.stop_all()
```

| 실행 | |
|---|---|
| `python run_scenario.py` | 목록 |
| `python run_scenario.py 10_제품1_전공정 --fake` | 가짜 라인(`fake_line.py`), 사람 확인은 자동 |
| `python run_scenario.py 10_제품1_전공정 --live` | 실제 라인. `실행` 입력해야 시작, 사람 확인은 Enter, Ctrl+C = 전체 정지 |
| `python run_scenario.py 10_제품1_전공정 --nopress` | 실제 값을 읽으며 흐름만, 버튼은 안 누름 |
| `python run_scenario.py 00_라인_상태_점검` | 누르는 것 없는 시나리오는 그냥 실행 |
| 통합 HMI [시나리오 실행] 탭 | .py 목록 고르기 → 실행(확인 창) / 누르지 않고 실행 · 사람 확인은 [확인, 계속] · 정지 · 기록 보기 |
| `python test_scenario.py` | 가짜 라인 시험 |

안전장치(API 안): `wait_until` 시간 초과, `fail_if`, 통신 끊김 5초, 정지 버튼, 시나리오 코드 오류 → `on_abort` 또는 `stop_all()`(ST1 정지, ST2 정지 요청, ST3 운전 중이면 비상정지).
누르는 경로는 HMI 버튼과 같음: ST1 = 이 서버의 패널 스위치(PLC10 5103), ST2 = ST2 웹 `/api/st2/press`, ST3 = Gateway `/ws`(허용 목록, 로봇 단독 조작 제외).
명령줄 실행도 ST1 버튼은 통합 서버를 거치므로 통합 서버가 켜져 있어야 함(PLC10 5103은 연결 1개). 한 번에 한 곳만 실행(`scenario_running.lock`). 기록 `logs/scenario_*.log` + 통합 로그(src=시나리오).

**ST2 (12/11 10:46 새 PLC30 래더)**: 단독 시작(M3004) 없음. 시작 M3001·정지 M3003은 ST2 제어(M3000) 켜졌을 때만 받고, 정지는 새 사이클만 막음. ST2 웹 HMI(8102)는 M3000이 켜지면 [시작]을 잠금 → 시나리오에서 ST2 시작은 지금 사람 확인 단계. MAIN이 ST2를 직접 시작하려면 웹 잠금을 풀거나 MAIN 명령 블록(D7000) 쓰기 경로가 필요.
