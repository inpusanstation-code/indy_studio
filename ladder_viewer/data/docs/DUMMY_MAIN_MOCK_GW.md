# ST2 Dummy MAIN · Mock Gateway 래더 (GX Works2)

기준: Dummy_MAIN_명세 §2~§5, 공통_핸드셰이크. 이더넷 방식 미정이라 MAIN↔ST 블록은 ST2 PLC 내부 가상 D 영역으로 둔다.
열거값은 2026-12-03 ST1 기준 공통 숫자표로 맞췄다.

## 1. GX Works2에 넣는 방법

1. 프로젝트 창 → 프로그램 부품 → 프로그램 → 우클릭 → **데이터 신규 추가** → 데이터 종류 "프로그램", 이름 `DUMMY_MAIN` (같은 방법으로 `MOCK_GW`)
2. 파라미터 → PLC 파라미터 → **프로그램 설정** 탭 → `ST2_MAIN`, `DUMMY_MAIN`, `MOCK_GW` 순서로 "스캔"에 등록
3. 프로그램을 열고 **표시 → 리스트 표시**(Alt+F1)로 바꾼 뒤 아래 리스트를 입력 → 다시 래더 표시로 돌아와 **변환(F4)**
4. 시험: 온라인 → 모니터 → 디바이스/버퍼 메모리 일괄 모니터에서 D300(스텝), D1000~D1029를 본다

## 2. 디바이스 할당

### 2.1 Dummy 조작·내부

| 디바이스 | 의미 |
|---|---|
| M3000 | Dummy 사용 (OFF면 Dummy가 블록을 0으로 비우고 쓰지 않음) |
| M3001 | 시작 버튼 (↑에서 2사이클 시작) |
| M3003 | 정지 요청 스위치 (STOP_REQ=1, RUN_PERMIT=0, 새 요청 안 냄) |
| M3002 | 대기 시간 초과 표시 (HOLD 표시용, 스텝이 바뀌면 해제) |
| M3010 | Echo 일치 (ECHO 3개 = 요청 키 3개) |
| D300 | Dummy MAIN 스텝 |
| D301 | 완료 사이클 수 |
| D303 | 직전 스텝 (스텝 변화 감지) |
| D310 | 시간 초과가 난 스텝 번호 |
| D311 | Mock CHECK 결과 (기본 1 PASS, 2 NG 시험, 4 관리자 개입 시험) |
| D320 | Mock JOB 스텝 |
| D330 | Mock CHECK 스텝 |
| D400~D499 | 스텝 변화 로그 (Z9 인덱스) |
| T300 | 대기 시간 초과 30초 |
| T320 | Mock JOB 동작 시간 2초 |
| T330 | Mock CHECK 동작 시간 1초 |

### 2.2 MAIN → ST (Dummy가 씀)

| D | 태그 | 값 |
|---|---|---|
| D1000 | RUN_PERMIT | 0/1 |
| D1001 | STOP_REQ | 0/1 |
| D1002 | SESSION | 시작 시 1 |
| D1003 | TX_ID | 거래마다 +1 |
| D1004 | CYCLE_ID | 제품마다 +1 |
| D1005 | OP | 0 NONE, 1 RUN, 2 SEND, 3 RECEIVE |
| D1006 | PHASE | 0 없음, 1 EXECUTE, 2 PREPARE, 3 GO, 4 COMMIT |

### 2.3 ST → MAIN (ST2 래더가 씀, Dummy는 읽기만)

| D | 태그 | 값 |
|---|---|---|
| D1020 | MODE | 0 LOCAL, 1 REMOTE |
| D1021 | ST_STATE | 0 EMPTY_READY, 1 LOADED, 2 WORKING, 3 COMPLETE_WAIT_TRANSFER, 4 HOLD, 5 ERROR |
| D1022 | OCCUPANCY | 0 빈 구간, 1 제품 있음 |
| D1023 | ACTIVE_CYCLE | 현재 제품 CYCLE_ID |
| D1024~D1026 | ECHO_SESSION / ECHO_TX_ID / ECHO_CYCLE_ID | |
| D1027 | R_PHASE | 0 IDLE, 1 ACCEPTED, 2 OBSERVED, 3 COMMITTED, 4 REFUSED |
| D1028 | DATA_CLASS | 1 TEST |
| D1029 | FAULT_REASON | |

### 2.4 JOB (ST2 ↔ Mock GW)

| D | 쓰는 쪽 | 태그 |
|---|---|---|
| D1040 | ST2 | JOB_REQ (0/1) |
| D1041 | ST2 | JOB_CYCLE_ID |
| D1042 | ST2 | JOB_CODE (201/202) |
| D1044 | GW | JOB_READY (0/1) |
| D1045 | GW | JOB_BUSY (0/1) |
| D1046 | GW | JOB_DONE (0/1) |
| D1047 | GW | JOB_ECHO_CYCLE_ID |
| D1048 | GW | JOB_ECHO_CODE |

### 2.5 CHECK (ST2 ↔ Mock GW)

| D | 쓰는 쪽 | 태그 |
|---|---|---|
| D1060 | ST2 | VSN_REQ (0/1) |
| D1061 | ST2 | CYCLE_ID |
| D1062 | ST2 | VSN_RECOVERY_SEQ |
| D1063 | ST2 | VSN_CHECK_ID (1) |
| D1064 | ST2 | ATTEMPT_NO (1) |
| D1065 | ST2 | VSN_ACK (0/1) |
| D1069 | GW | VSN_READY (0/1) |
| D1070 | GW | VSN_DONE (0/1) |
| D1071~D1073 | GW | ECHO_CYCLE_ID / ECHO_CHECK_ID / ECHO_ATTEMPT_NO |
| D1074 | GW | RESULT (0 NONE, 1 PASS, 2 NG, 3 ERROR, 4 관리자 개입) |

## 3. DUMMY_MAIN 시퀀스

| 스텝 | 하는 일 | 다음으로 가는 조건 |
|---|---|---|
| 0 | 대기. RUN_PERMIT=1 | M3001 ↑ |
| 10 | 새 CYCLE_ID·TX_ID, RECEIVE / PREPARE | ST_STATE=EMPTY_READY, R_PHASE=IDLE 일 때 발행 |
| 11 | ACCEPTED 대기 → GO (이때 팔레트를 ST1 쪽 끝에 손으로 올림) | R_PHASE=1, Echo 일치 |
| 12 | OBSERVED 대기 (ST2가 스토퍼 위치 도착 관측) → COMMIT | R_PHASE=2, Echo 일치 |
| 13 | COMMITTED 대기 → OP=NONE | R_PHASE=3, Echo 일치 |
| 14 | IDLE·LOADED 확인 | R_PHASE=0, ST_STATE=1 |
| 20 | 새 TX_ID, RUN / EXECUTE | |
| 21 | ACCEPTED 대기 (이후 ST2가 JOB201 → CHECK → JOB202를 Mock과 진행) | R_PHASE=1, Echo 일치 |
| 22 | OBSERVED 대기 → OP=NONE | R_PHASE=2, Echo 일치 |
| 23 | IDLE·COMPLETE_WAIT_TRANSFER 확인 | R_PHASE=0, ST_STATE=3 |
| 30 | 새 TX_ID, SEND / PREPARE | |
| 31 | ACCEPTED → GO | R_PHASE=1, Echo 일치 |
| 32 | OBSERVED (X102 이탈) → COMMIT | R_PHASE=2, Echo 일치 |
| 33 | COMMITTED → OP=NONE | R_PHASE=3, Echo 일치 |
| 34 | IDLE·EMPTY_READY 확인 | R_PHASE=0, ST_STATE=0 |
| 40 | 사이클 +1. 1회면 0으로 종료 (2회 연속 시험은 K1→K2) | |

스텝 0과 40을 뺀 모든 대기 스텝에서 30초가 지나면 M3002 ON, D310에 그 스텝 번호를 남긴다. 스텝은 그대로 기다리다가 조건이 들어오면 이어 간다 (DM-05 보류 시험).

## 4. DUMMY_MAIN 리스트

```
; ---- 첫 스캔 초기값 ----
LD SM402
MOV K1 D1002          ; SESSION
MOV K1 D311           ; Mock CHECK 결과 = PASS
MOV K0 Z9             ; 로그 인덱스

; ---- Dummy OFF면 명령 블록 비우기 ----
LDF M3000             ; M3000이 꺼지는 순간 한 번만 비움 (이후 실제 MAIN이 써도 덮어쓰지 않음)
FMOV K0 D1000 K7
MOV K0 D300

; ---- ST2 초기화(M3105)와 같이 Dummy도 처음으로 ----
LDP M3105
FMOV K0 D1000 K7      ; 명령 블록 비움 (허가는 아래 렁이 다시 씀)
MOV K0 D300

; ---- 허가 / 정지 요청 ----
LD M3000
ANI M3003
MOV K1 D1000
MOV K0 D1001
LD M3000
AND M3003
MOV K0 D1000
MOV K1 D1001

; ---- Echo 일치 ----
LD= D1024 D1002
AND= D1025 D1003
AND= D1026 D1004
OUT M3010

; ---- 스텝 0 : 시작 ----
LD M3000
AND= D300 K0
ANI M3003
ANDP M3001
MOV K0 D301
MOV K1 D1002          ; SESSION (M3000 OFF·초기화로 0이 된 뒤에도 다시 1)
MOV K10 D300

; ---- 스텝 10 : RECEIVE / PREPARE ----
LD= D300 K10
ANI M3003
AND= D1021 K0
AND= D1027 K0
INC D1004
INC D1003
MOV K3 D1005
MOV K2 D1006
MOV K11 D300

; ---- 스텝 11 : ACCEPTED → GO ----
LD= D300 K11
AND= D1027 K1
AND M3010
MOV K3 D1006
MOV K12 D300

; ---- 스텝 12 : OBSERVED → COMMIT ----
LD= D300 K12
AND= D1027 K2
AND M3010
MOV K4 D1006
MOV K13 D300

; ---- 스텝 13 : COMMITTED → NONE ----
LD= D300 K13
AND= D1027 K3
AND M3010
MOV K0 D1005
MOV K0 D1006
MOV K14 D300

; ---- 스텝 14 : IDLE + LOADED ----
LD= D300 K14
AND= D1027 K0
AND= D1021 K1
MOV K20 D300

; ---- 스텝 20 : RUN / EXECUTE ----
LD= D300 K20
ANI M3003
INC D1003
MOV K1 D1005
MOV K1 D1006
MOV K21 D300

; ---- 스텝 21 : ACCEPTED ----
LD= D300 K21
AND= D1027 K1
AND M3010
MOV K22 D300

; ---- 스텝 22 : OBSERVED → NONE ----
LD= D300 K22
AND= D1027 K2
AND M3010
MOV K0 D1005
MOV K0 D1006
MOV K23 D300

; ---- 스텝 23 : IDLE + 송출 대기 ----
LD= D300 K23
AND= D1027 K0
AND= D1021 K3
MOV K30 D300

; ---- 스텝 30 : SEND / PREPARE ----
LD= D300 K30
ANI M3003
INC D1003
MOV K2 D1005
MOV K2 D1006
MOV K31 D300

; ---- 스텝 31 : ACCEPTED → GO ----
LD= D300 K31
AND= D1027 K1
AND M3010
MOV K3 D1006
MOV K32 D300

; ---- 스텝 32 : OBSERVED → COMMIT ----
LD= D300 K32
AND= D1027 K2
AND M3010
MOV K4 D1006
MOV K33 D300

; ---- 스텝 33 : COMMITTED → NONE ----
LD= D300 K33
AND= D1027 K3
AND M3010
MOV K0 D1005
MOV K0 D1006
MOV K34 D300

; ---- 스텝 34 : IDLE + EMPTY_READY ----
LD= D300 K34
AND= D1027 K0
AND= D1021 K0
MOV K40 D300

; ---- REFUSED : 요청 거절되면 OP=NONE, 스텝 0으로 (D310에 거절된 스텝) ----
LD= D300 K11
OR= D300 K21
OR= D300 K31
AND= D1027 K4
AND M3010
MOV D300 D310
MOV K0 D1005
MOV K0 D1006
MOV K0 D300

; ---- 스텝 40 : 사이클 카운트 ----
LD= D300 K40
INC D301
LD= D300 K40
AND< D301 K1
MOV K10 D300
LD= D300 K40
AND>= D301 K1
MOV K0 D300

; ---- 스텝 변화: 타이머 리셋 + 로그 ----
LD<> D300 D303
RST T300
RST M3002
MOV D300 D400Z9
INC Z9
MOV D300 D303
LD>= Z9 K100
MOV K0 Z9

; ---- 대기 시간 초과 (30초) ----
LD> D300 K0
AND< D300 K40
OUT T300 K300
LD T300
ANI M3002
MOV D300 D310
SET M3002
```

주의: 스텝 40의 INC D301은 같은 스캔에 스텝이 바뀌므로 한 번만 실행된다. `LD<>` 등 비교 명령은 리스트 입력 시 `LD<> D300 D303` 형태로 넣는다.

## 5. MOCK_GW 리스트

```
; ---- Dummy OFF면 GW 응답 비우기 ----
LDF M3000             ; 꺼지는 순간 한 번만
FMOV K0 D1044 K5
FMOV K0 D1069 K6
MOV K0 D320
MOV K0 D330

; ================= JOB =================
; 0 : READY, REQ 대기
LD M3000
AND= D320 K0
MOV K1 D1044
LD M3000
AND= D320 K0
AND= D1040 K1
MOV K0 D1044          ; READY OFF
MOV K1 D1045          ; BUSY ON
MOV K1 D320

; 1 : 2초 동작 후 Echo + DONE
LD= D320 K1
OUT T320 K20
LD= D320 K1
AND T320
MOV D1041 D1047
MOV D1042 D1048
MOV K0 D1045          ; BUSY OFF
MOV K1 D1046          ; DONE ON
MOV K2 D320

; 2 : REQ 해제 확인 → READY 복귀
LD= D320 K2
AND= D1040 K0
MOV K0 D1046
MOV K0 D1047
MOV K0 D1048
MOV K0 D320

; ================= CHECK =================
; 0 : READY, REQ 대기
LD M3000
AND= D330 K0
MOV K1 D1069
LD M3000
AND= D330 K0
AND= D1060 K1
MOV K0 D1069
MOV K1 D330

; 1 : 1초 후 Echo + 결과 + DONE
LD= D330 K1
OUT T330 K10
LD= D330 K1
AND T330
MOV D1061 D1071
MOV D1063 D1072
MOV D1064 D1073
MOV D311 D1074
MOV K1 D1070
MOV K2 D330

; 2 : ACK 확인 → DONE 해제
LD= D330 K2
AND= D1065 K1
MOV K0 D1070
MOV K3 D330

; 3 : ACK·REQ 해제 확인 → READY 복귀
LD= D330 K3
AND= D1065 K0
AND= D1060 K0
FMOV K0 D1071 K4
MOV K0 D330
```

## 6. ST2 래더 없이 Dummy만 먼저 시험하는 법

ST2_MAIN이 아직 없으니 일괄 모니터에서 ST2 쪽 응답을 손으로 넣어 본다.

1. M3000 ON → D1000=1 확인. D1021=0, D1027=0 그대로 두고 M3001 ON → D300=11, D1005=3, D1006=2 확인
2. D1024=D1002, D1025=D1003, D1026=D1004 값을 손으로 복사, D1027=1 → D300=12, D1006=3(GO)
3. D1027=2 → D300=13, D1006=4(COMMIT) / D1027=3 → D300=14, OP·PHASE=0 / D1027=0, D1021=1 → D300=20 …
4. 아무 값도 안 넣고 30초 두면 M3002 ON, D310에 멈춘 스텝 번호
5. Mock: D1041=1, D1042=201 넣고 D1040=1 → 2초 뒤 D1046=1, D1048=201 / D1040=0 → D1044=1 복귀
6. CHECK: D1061·D1063·D1064 넣고 D1060=1 → 1초 뒤 D1070=1, D1074=1 / D1065=1 → D1070=0 / D1065=0, D1060=0 → D1069=1

## 7. ST2 실기 I/O (참고, ST2_MAIN에서 씀)

| 디바이스 | 의미 |
|---|---|
| X100 | 검사 위치 센서 (인수 때 무시, CHECK 때 역방향 정지 기준) |
| X101 | 조립 위치 센서 |
| X102 | 이탈 센서 (송출 시 하강 = 이탈) |
| X103 | 인버터 알람 |
| X10 | 조립 스토퍼 Stop Sensor Detect (a접점) |
| X11 / X12 | 스토퍼 Up / Down (a접점) |
| Y120~Y125 | STF, STR, RH, RL, MRS, RES |
| Y20 | 조립 스토퍼 (ON = Up 막음, OFF = Down) |