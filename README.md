# Indy Studio

Neuromeka Indy 로봇암 1~3대를 IndyDCP3로 제어하는 pywebview GUI.
K2 스마트팩토리 라인에서는 각 ST의 로봇을 **K2 Contract v1.4 JOB 핸드셰이크**(JOB_REQ / JOB_CODE / Echo)로 PLC에 연결하는 Gateway 역할도 한다. → 아래 'K2 JOB 핸드셰이크'

## 설치 / 실행

**클릭 실행 (Windows)**
- `run.bat` 더블클릭 → 실제 로봇 모드
- `run_sim.bat` 더블클릭 → 가상 로봇 모드 (실기 없이 테스트)

`run.bat` 동작:
1. `.venv` → `python` → `py -3.12` → `py -3` 순서로, 필요한 패키지가 **이미 깔린** 파이썬을 찾아 사용
2. 없으면 사용 가능한 첫 파이썬에 `install_deps.py` 로 설치 (첫 실행 시 1회)
   - Python 3.9~3.12: `neuromeka` 정상 설치
   - Python 3.13+: neuromeka 가 고정한 `grpcio==1.59.0` 등에 3.13용 빌드가 없어 설치가 실패하므로,
     neuromeka 는 `--no-deps` 로 설치하고 실행에 필요한 grpcio/protobuf(4.25.x)/numpy/Pillow/requests/netifaces2 만 따로 설치
3. `main.py` 실행. 오류로 종료되면 창이 닫히지 않고 메시지를 보여 줌
4. 콘솔 창에 실시간 로그 출력 (같은 내용이 `logs/날짜.log` 에도 저장)

가장 안정적인 구성은 Neuromeka 공식 지원 버전인 **Python 3.12 전용 가상환경**입니다 (이 폴더에서 한 번만):
```
py -3.12 -m venv .venv
.venv\Scripts\python install_deps.py
```
이후 `run.bat` 이 자동으로 `.venv` 를 사용합니다.

**명령줄 실행**
```
python install_deps.py
python main.py            # GUI 창
python main.py --sim      # 실기 없이 앱 내부 가상 로봇으로 전체 기능 테스트 (컨트롤러에 접속하지 않음)
python main.py --web      # 브라우저 모드 http://127.0.0.1:8765/index.html
python main.py --sim --vplc   # 가상 로봇 + 가상 PLC (K2 핸드셰이크를 실기 없이 시험)
python tests/test_k2_gateway.py   # K2 핸드셰이크 자동 시험
```

처음 실행 시 `settings.json`(로봇/안전/IO/PLC 설정), `programs/`(프로그램 파일), `logs/`(일자별 로그)가 생성됩니다.

## 폴더 구조

| 경로 | 역할 |
|---|---|
| `main.py` | 진입점 |
| `core/config.py` | 설정 dataclass, settings.json 저장/로드 |
| `core/safety.py` | **가동범위·명령 사전검증** (관절한계, 작업공간, 직선경로 IK, 특이점, 속도상한) |
| `core/robot.py` | IndyDCP3 래퍼: 연결, 상태폴링, 검증된 movej/movel, 완료대기, DO, Recover, **긴급 HOME** |
| `core/io_control.py` | 그리퍼/진공 |
| `core/jog.py` | 텔레옵 조그 + 데드맨 + 한계 선행검사 |
| `core/executor.py` | 프로그램 전체 사전검증 → 실행 |
| `core/dryrun.py` | 가상 실행 궤적/시간/IO 이벤트 계산 (로봇 미구동) |
| `core/manager.py` | 로봇 3대 + PLC + 신호라우터 묶음 |
| `core/sim_indy.py` | 가상 로봇 (근사 기구학, UI 테스트용) |
| `program/commands.py` | 명령 형식 정의 |
| `program/pyfile.py` | `.py` Import/Export, 자동 파일명, 안전 로딩 |
| `program/palletizing.py` | P1/P2/P3 격자 → 명령 생성 |
| `program/legacy_json.py` | 기존 JSON → 명령 변환 |
| `plc/mc_link.py` | pymcprotocol 3E 링크 |
| `plc/port_scan.py` | PLC 열린 포트 탐색 + MC 프로토콜/통신코드 판별 |
| `plc/signal_router.py` | 로봇 DI / PLC 디바이스 상승엣지 → run/stop/home/recover/estop |
| `plc/k2_gateway.py` | **K2 JOB 핸드셰이크** (JOB_REQ·JOB_CODE → 프로그램 실행 → READY/BUSY/DONE/ERROR·REASON·Echo) |
| `plc/virtual_plc.py` | 가상 PLC (메모리 디바이스, `--vplc`) |
| `tests/test_k2_gateway.py` | K2 핸드셰이크 시험 (가상 로봇·가상 PLC) |
| `gui/api.py`, `gui/web/*` | pywebview 브리지와 화면 |

## 안전 동작 요약

- 모든 이동은 컨트롤러로 보내기 전에 `SafetyValidator` 통과 필수. 프로그램은 실행 전 전체를 현재 자세부터 시뮬레이션해 1건이라도 오류면 시작 안 함.
- movel: 직선 경로를 N등분해 IK 연속 계산 → 도달불가 / 관절한계 / |J5|·|J3| 특이점 / 자세반전(관절 점프) 거부.
- movej: 관절 보간 중간 자세의 FK로 바닥(Z 최소)·작업공간 침범 검사.
- 속도/가속 상한 초과 → 상한으로 낮춤.
- 관절한계는 연결 시 컨트롤러(`get_joint_limit_config`)에서 읽고 여유각만큼 안쪽까지만 허용.
- 프로그램 중 충돌/위반 발생 시 **자동 Recover 하지 않음** (기존 코드는 매 스텝 자동 recover).
- 긴급 HOME: 프로그램·조그 중단 → 감속정지 → **DO 전체 OFF(공압 차단)** → 필요시 Recover → HOME 관절값 검증 후 movej.
- 조그: 버튼을 누르는 동안만 이동, 입력 0.35초 끊기면 정지. 한계 직전에서 멈추고, 이미 밖이면 안쪽 방향만 허용.
- ⚠ 소프트웨어 정지는 하드웨어 비상정지(E-STOP)를 대체하지 않습니다.

## 가상 로봇(--sim)과 Indy 컨트롤러 시뮬레이션 모드는 다르다

- `--sim` / 연결 탭의 '가상 로봇 (앱 내부)': 실제 컨트롤러에 **접속하지 않고** 앱 안의 대역(`core/sim_indy.py`)만 움직인다. 컨트롤러 상태는 바뀌지 않는다. `--sim` 은 settings.json 에도 남지 않는다.
- Indy 컨트롤러의 시뮬레이션 모드(파란불): 컨트롤러는 동작을 받아도 **실기가 움직이지 않는다.** 이 앱은 이 모드를 **켜지 않는다** (`set_simulation_mode` 호출 차단).
- 실제 로봇 연결 시 `get_robot_data()['sim_mode']` 를 계속 감시한다. 켜져 있으면 프로그램·이동·조그·K2 JOB 을 막고(K2는 READY=0, 요청 시 4003), 연결 탭에 경고와 '컨트롤러 시뮬레이션 해제' 버튼(끄기 전용)을 보인다. 움직이지 않았는데 PLC에 DONE 을 보내는 일을 막기 위해서다.
- 시험: `python tests/test_controller_sim.py`

## 가상 실행 (로봇을 움직이지 않는 미리보기)

프로그램 탭 → **◎ 가상 실행**. 실기 연결은 그대로 유지되고, 로봇에는 이동/IO 명령을 보내지 않습니다.
- 연결돼 있으면 컨트롤러의 `forward_kin`/`inverse_kin`(계산 전용 API)으로 실제 기구학 궤적을 계산하고, 현재 실제 자세에서 시작합니다.
- 미연결이면 HOME에서 시작하며 movej 구간 좌표는 표시되지 않습니다.
- 위/옆에서 본 TCP 경로, 관절 위치(한계 여유각 표시), IO 이벤트 시점, 예상 사이클타임을 보여 주고, 검증 오류 구간은 빨간색으로 표시합니다.
- `wait_di`/`wait_plc` 는 즉시 충족으로 가정합니다. 시간은 속도% 기반 추정치입니다.
- 연결 탭의 "가상 로봇으로 대체" 체크박스는 실기 대신 가상 로봇에 접속하는 기능이라 켜면 실기 연결이 끊깁니다. 실기 없이 UI를 시험할 때만 사용하세요.

## .py 프로그램 파일

- `IndyProg_<이름>_<날짜_시간>.py` : 동작 명령 프로그램
- `IndyPos_<이름>_<날짜_시간>.py` : 좌표 테이블
- 첫 줄 `# INDY_STUDIO_FILE` 이 있어야 Import 됨. 직접 편집 가능 (`for`, `range`, `math`, `p.offset()` 사용 가능).
- Import 시 `import`(math 외), `open/exec/eval`, 밑줄 속성 접근은 차단. `build(p)`는 명령 목록만 만들고 로봇을 직접 움직이지 않음.

```python
def build(p):
    p.speed(30, 30)
    p.movej(P["APPROACH"])
    for i in range(3):
        p.movel(p.offset(P["PICK"], dz=50))
        p.movel(P["PICK"], vel=15)
        p.vacuum("on")
        p.movel(p.offset(P["PLACE"], dy=100*i))
        p.vacuum("off")
    p.plc_write("M300", 1)
    p.home()
```

## PLC (GX Works2)

내장 이더넷 포트 설정 → 오픈 설정에 TCP / MC 프로토콜 / 포트(예 5000) 등록, 통신 데이터 코드를 앱의 binary/ascii 와 맞추고, 쓰기를 쓸 경우 'RUN 중 쓰기 허가' 체크.
**열린 포트 탐색** (PLC 탭): PLC IP와 포트 범위(예 `5000-5010, 6000`)를 넣고 탐색하면 열린 포트를 찾고,
각 포트에 MC 프로토콜로 SM400 읽기를 시도해 MC 포트 여부와 PLC 종류/통신코드(binary·ascii)까지 판별합니다.
"이 설정 사용"으로 연결 설정에 바로 채울 수 있습니다. 현재 연결 중인 포트는 건너뛰고, 다른 프로그램이 점유 중인 MC 포트는 '응답없음'으로 보일 수 있습니다.

신호 매핑은 I/O·신호 탭에서 로봇별로 설정: `robot_di`(로봇 DI 포트 번호) 또는 `plc`(M100, X10, D200 …).

## K2 JOB 핸드셰이크 (PLC ↔ Gateway ↔ Robot)

기준: `K2-Smart-Factory/common/interface_contract.json` v1.4 `plc_signals.job_request`, 프로토콜 v2.9 12절.
B안의 MAIN↔ST 신호(RUN/SEND/RECEIVE)는 ST PLC가 처리하고, 이 앱은 **ST PLC ↔ 로봇** 구간만 맡는다.

ST2 주소는 **ST2 래더 담당이 준 'ST2 로컬 임시 주소'**(ST2_Gateway_규칙_Python.md, 2026-12-04)다. 전부 D 워드, 플래그는 0/1.
**이 앱은 PLC30의 D1044~D1048, D1069~D1074 에만 쓴다.** 팀 주소가 확정되면 옮긴다.

| 방향 | 신호 | ST2 주소 | 의미 |
|---|---|---|---|
| PLC → 앱 | JOB_REQ | D1040 | 요청 유지 (레벨, 0/1) |
| PLC → 앱 | CYCLE_ID | D1041 (1워드) | 제품 사이클 ID (MAIN 발급) |
| PLC → 앱 | JOB_CODE | D1042 | 201 파워팩 / 202 덮개 |
| 앱 → PLC | JOB_READY | D1044 | 새 요청 받을 수 있음 (로봇 연결·정상·유휴) |
| 앱 → PLC | JOB_BUSY | D1045 | 실행 중 |
| 앱 → PLC | JOB_DONE | D1046 | JOB 하나 완료 |
| 앱 → PLC | ECHO_CYCLE_ID | D1047 | 받은 CYCLE_ID (REQ OFF 뒤 0) |
| 앱 → PLC | ECHO_JOB_CODE | D1048 | 받은 JOB_CODE (REQ OFF 뒤 0) |
| PLC → 앱 | VSN_REQ | D1060 | 검사 지시 (CHECK, Camera 1) |
| PLC → 앱 | CYCLE_ID / RECOVERY_SEQ / CHECK_ID / ATTEMPT_NO | D1061 / D1062 / D1063 / D1064 | 1차: RECOVERY 0, CHECK_ID 1, ATTEMPT 1 |
| PLC → 앱 | VSN_ACK | D1065 | 결과 받았음 |
| 앱 → PLC | VSN_READY / VSN_DONE | D1069 / D1070 | 검사 받을 수 있음 / 결과 게시 |
| 앱 → PLC | ECHO_CYCLE_ID / ECHO_CHECK_ID / ECHO_ATTEMPT_NO | D1071 / D1072 / D1073 | 받은 값 그대로 |
| 앱 → PLC | VSN_RESULT | D1074 | 1 PASS, 2 NG, 3 ERROR (0은 결과로 안 씀) |

래더에 아직 없는 신호(JOB_ERROR·REASON·RESET, HEARTBEAT, ROBOT_CLEAR, 후보 D1049/D1050/D1043/D1078)는 **빈칸 = 안 씀**이다.
그래서 오류가 나면 READY·BUSY·DONE 을 0으로 두고 앱 로그에만 남긴다. PLC 가 현장 리셋으로 JOB_REQ 를 내리면 해제되어 READY=1 로 돌아온다.
재시도는 없다. CHECK 결과가 NG/ERROR 면 PLC 가 HOLD(ST_STATE=4) 한다.

CHECK 판정(`check_mode`): `manual` = PLC 탭의 CHECK 칸에서 PASS / NG / ERROR 버튼으로 게시, `pass`/`ng` = 시험용 자동 결과. 실제 카메라 판정 연결은 아직 없다.
게시는 D1069~D1074 6워드를 한 번에 쓴다 (READY 0, DONE 1, Echo 3개, RESULT).

(백업) MAIN/ST1 표준 배치안 D7080~D7083 / D7090~D7096 / D7070 / D7100 은 `core/config.py` 의 `K2_ST2_ADDR_ST1STD`, 그 설정 파일은 `backup_ST1기준_20261204/` 에 있다.
ST1은 M140~/D100~, ST3은 M340~/D300~ 임시 후보 그대로이며, PLC 탭 → K2 JOB 핸드셰이크에서 바꾼다 (저장 전 중복 주소 검사).

**정상 흐름** (JOB에는 ACK 없음)
```
READY=1 → PLC: CYCLE_ID, JOB_CODE 쓰고 JOB_REQ=1
→ 앱: Echo 기록, READY=0, BUSY=1, JOB_CODE에 연결된 프로그램 실행
→ 완료: BUSY=0, DONE=1 (Echo 유지)
→ PLC: Echo 확인·DONE 소비 후 JOB_REQ=0
→ 앱: DONE=0, (echo_clear_on_idle 이면 Echo 0), READY=1
REQ 가 켜진 채로는 DONE 을 유지하고 다시 실행하지 않는다 (REQ 상승 한 번에 한 번).
```

**오류** - ERROR=1과 REASON을 유지한다 (주소가 있을 때). PLC가 JOB_REQ=0 → JOB_RESET ↑ 하면 해제된다. JOB_RESET 주소가 없으면 JOB_REQ=0 만으로 해제된다. 로봇 자세는 사람이 확인 후 HOME/Recover.

| REASON | 이름 | 언제 |
|---|---|---|
| 3001 | PLC_COMM_ERROR | JOB 실행 중 PLC 통신 끊김 (로봇 정지) |
| 3002 | ROBOT_COMM_ERROR | 로봇 미연결 |
| 3004 | GATEWAY_ERROR | 앱 시작/재연결 때 JOB_REQ가 이미 ON (어느 요청인지 보장 불가 → 실행 안 함). 단 DONE=1·Echo 가 그 요청과 같으면 이전 완료로 보고 DONE 유지 |
| 3005 / 3006 / 5003 | PATH_SCHEMA / PATH_OUT_OF_RANGE / PATH_NOT_READY | 프로그램 로드 실패 / 가동범위 사전검증 실패 / 명령 없음 |
| 4001 | ROBOT_TIMEOUT | job_timeouts_ms 초과 (0이면 미적용) |
| 4002 / 4003 / 4004 | ROBOT_COLLISION / SAFETY / SDK | 충돌 / 이상 상태·외부 정지 / 기타 실행 오류 |
| 5001 | INVALID_SEQUENCE | 이 ST의 JOB이 아닌 코드, DONE 전에 JOB_REQ OFF, 로봇이 다른 동작 중 |
| 5002 | RECIPE_NOT_FOUND | JOB_CODE에 연결된 프로그램 없음 |

**ST2 사용 순서**
1. `programs/IndyProg_K2_ST2_JOB201_template.py`, `..._JOB202_template.py` 에 교시점을 넣는다 (지금은 HOME만 실행).
2. `python main.py --sim --vplc` → R2 연결 → PLC 탭에서 K2 핸드셰이크 사용 체크·저장 → 디바이스 테스트로 D1041, D1042, D1040을 써서 흐름 확인 (CHECK: D1061·D1063·D1064 → D1060=1 → PASS 버튼 → D1065=1·D1060=0 → D1065=0). 또는 `python tests/test_k2_gateway.py`.
3. 실기: 래더 담당이 PLC 프로그램 설정에서 MOCK_GW 를 뺀 뒤(같은 응답 주소를 씀) 연결한다. 포트는 래더 문서상 TCP 5011(Main PC 와 같이 씀) 또는 UDP 5010 이고 이 앱은 TCP 만 지원하므로, Gateway 전용 TCP 포트를 PLC 에 추가해 달라고 한다. 실측한 JOB 시간으로 `job_timeouts_ms`를 채운다 (Contract: 실사용 전 timeout_ms > 0).
4. 같은 로봇에 '신호 감시'의 run 규칙(DI8 START 등)을 함께 켜지 않는다. 두 경로가 동시에 로봇을 움직이려 하면 뒤 요청은 5001로 거부된다.


## 비전 카메라 (2026-12-09)

비전 탭: 실시간 화면, 해상도, 사진 저장(정상/NG/판정불가), 기준 사진, 부품 네모, 시험 판정. 파일은 `vision_data/` (GitHub 에는 안 올림).
- 도착 검사(CHECK 3)는 `vision_data/ref_arrival/`(arrival.json 과 도착 때 탱크 사진)로 판정한다 (2026-12-23, core/vision_arrival.py). **이 사진은 GitHub 에 없다.** 새 PC 에는 이 폴더를 따로 복사해야 하고, 없으면 예전 방식(기준 사진 + 합격선 0.78)으로 판정한다.

- 판정은 학습 없이 기준 사진과 네모별 비교. 부품 빠짐·위치 틀어짐이면 NG 와 부품 이름을 보여 준다.
- 제품이 멈춘 뒤(화면이 0.5초 동안 거의 같음) 판정한다. 3초 안에 안 멈추면 CHECK 1 에 ERROR(3). 값은 비전 탭 '판정 기준'에서 바꾼다.
- CHECK 1 자동 응답은 기본 꺼짐. PLC 탭 → K2 → 판정 방식 `vision` 으로 켠다. 판정 불가면 사람이 고를 때까지 기다리고, 결과가 나가기 전에는 사람이 먼저 고를 수 있다.
- 지금 USB 카메라는 노출·초점을 프로그램에서 바꿀 수 없다. 초점은 렌즈, 밝기는 조명으로 맞춘다. 비전 탭 '화면 보정'은 보기용이고 저장 사진과 판정은 원본으로 한다. 부품 네모마다 느슨/보통/엄격을 고를 수 있다. '확대할 곳 고르기'로 화면 일부만 원본 해상도로 잘라 보고 판정한다 (기준 사진은 전체로 저장되어 확대를 바꿔도 그대로 쓰고, 네모만 다시 그림). 카메라는 장치 이름을 기억해, PC를 다시 켜 번호가 바뀌어도(D435 컬러가 1번 → 0번) 이름으로 찾아 연다. 판정할 때마다 확대한 곳 원본과 라벨(OpenCV 결과로 미리 채움)이 vision_data/dataset 에 모이고, 비전 탭 결과 표에서 라벨을 고친다. [YOLO 학습]은 D:\HSJ\Project\yolo_venv(torch+ultralytics)에서 tools/yolo_train.py 로 YOLO26n(안 되면 YOLO11n)을 학습해 ONNX 로 내보내고, 판정 방식 'yolo' 는 그 모델을 OpenCV 로 돌린다(모델 없으면 OpenCV 규칙). 해상도를 1920x1080 으로 올리면 확대한 곳의 픽셀이 1.5배가 된다. 하얗게 날아간 곳은 되살릴 수 없다.
- 시험: `python tests/test_vision.py`

## 프로젝트 프로필 (2026-12-02)

왼쪽 **프로젝트** 탭. 프로젝트마다 아래를 묶어 저장하고 바꿔 씁니다.

| 묶는 것 | 내용 |
|---|---|
| 설정 | 로봇 연결·툴 IO·신호 매핑·PLC 피드백·K2 JOB·PLC (settings.json 과 같은 내용) |
| 교시점 | 로봇별 이름 붙은 pick/place 좌표 (관절값 + 좌표). [교시] = 현재 위치 저장 |
| 신호 이름 | 센서·PLC 비트 별칭 (예 `SLIDE_END` = plc `X1A`). 주소가 바뀌면 여기만 수정 |
| 움직임 순서 | 단계 목록(HOME, movej/movel 교시점, 위로 dz, 흡착, 그리퍼, 신호 기다리기/쓰기, 대기, 메모). 저장하면 `IndyProg_SEQ_<이름>.py` 생성 |
| 프로그램 폴더 | `projects/<id>/programs/` (Export·K2 JOB·신호 매핑이 이 폴더를 씀) |

- 저장 위치: `projects/<id>/project.json`, 활성 프로필은 `projects/active.txt`. '기본' = 프로필 없음(기존 settings.json + programs/).
- 사용 중인 프로필에는 다른 탭에서 저장한 설정이 자동으로 같이 저장됩니다. 전환하면 설정이 그 프로필 것으로 바뀌고, 연결 정보가 다르면 다시 연결합니다. 동작 중·K2 JOB 실행 중에는 전환이 막힙니다.
- 프로그램 .py 안에서 `PT["이름"]`(교시점), `IO["이름"]`(신호 주소)를 쓸 수 있습니다. 교시점을 다시 찍으면 파일을 고치지 않아도 다음 실행에 반영됩니다. 교시 안 된 점·주소 빈 신호는 실행 전에 이름과 함께 오류가 납니다.
- 교시점 좌표를 직접 고치면(관절값 없이 좌표만) 관절값은 비워집니다(movej 가 옛 자세로 가지 않게).
- 보관 = `projects/_archive/` 로 이동 (삭제 아님).
- 예시: `projects/K2_ST2` (R2 교시점 10개 미교시, 신호 `SLIDE_END` 주소 TBD, 순서 `ST2_JOB201`·`ST2_JOB202`, K2 JOB 201/202 가 이 순서 파일에 연결됨).
- 시험: `python tests/test_project.py` (33개)


## 이 PC에서 제어 (다른 팀 로봇 간섭 차단, 2026-12-02)

연결 탭의 로봇별 **'이 PC에서 제어'** 체크(예전 '사용'). K2에서는 ST2(R2)만 켜고, ST1(R1)·ST3(R3)은 끕니다.

꺼진 로봇에 대해 이 앱은:
- 컨트롤러에 **접속하지 않음** (IndyDCP3 객체도 만들지 않음). 연결 버튼 비활성
- 이동·조그·DO·툴·HOME·Recover·프로그램/순서 실행 모두 거부 (최하단 `_require` 에서도 차단)
- **전체 정지 / 전체 HOME 명령도 보내지 않음**
- K2 채널 OFF → 그 로봇의 JOB 비트(READY/BUSY/DONE…)를 **PLC에 쓰지 않음**, JOB_REQ 무시
- 신호 매핑 규칙을 읽지도 실행하지도 않음
- 켜져 있던 로봇을 끄면 즉시 연결 해제 (이 앱이 올렸던 K2 READY 만 내림)
- 로봇 선택 바에서 취소선으로 표시, 고를 수 없음

시험: `python tests/test_ownership.py` (18개)
