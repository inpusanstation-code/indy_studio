# ST2 래더 v2 (기능별 5개 프로그램)

- 기준: 실기 통과한 ST2_MAIN(2026-12-04)과 **동작·주소·숫자표 동일**. 스텝 31개 → 22개, 프로그램 1개 → 5개.
- MAIN↔ST2(D1000~D1029), Gateway(D1040~D1074), I/O, 숫자표는 바뀌지 않았다. DUMMY_MAIN·MOCK_GW·Python Gateway 그대로 쓴다.
- 원본 ST2_MAIN은 그대로 둔다. v2는 다시 시운전한 뒤 바꾼다.
- 2026-12-04 리모트 출력 변경: Y120 STF, Y121 STR, **Y122 MRS, Y123 RES, Y124 검사 스토퍼, Y125 R, Y126 Y, Y127 G**. RH·RL 제거(인버터 Pr.79=3, 패널 설정 주파수 하나로 운전).

## 1. 넣는 법

1. 프로그램 5개를 새로 만든다: `ST2_ALM`, `ST2_HS`, `ST2_SEQ`, `ST2_GW`, `ST2_OUT` (각각 `csv/v2/` CSV 읽기)
2. PLC 파라미터 → 프로그램 설정: **ST2_MAIN을 빼고** 위 순서대로 5개 등록 (+ 시험이면 DUMMY_MAIN, MOCK_GW)
3. 디바이스 코멘트 CSV도 다시 읽기 (새 M 비트 추가)
4. 파라미터 포함 PLC 쓰기 → RESET → RUN

## 2. 프로그램 역할

| 순서 | 프로그램 | 맡는 일 |
|---:|---|---|
| 1 | ST2_ALM | 첫 스캔 초기값, 인버터 알람, 이동 감시 15 s, 리셋 |
| 2 | ST2_HS | MAIN 명령 해석(M3130~M3135), 키 일치, 점유 표시, ST_STATE·고정 응답 |
| 3 | ST2_SEQ | 공정 스텝 D200 (22개) |
| 4 | ST2_GW | JOB(201·202 공용)·CHECK 핸드셰이크 |
| 5 | ST2_OUT | 센서 래치, 정·역방향, 인버터 출력, 신호등 |

## 3. 새 내부 비트

| 디바이스 | 의미 | 쓰는 곳 |
|---|---|---|
| M3111 | 새 요청 받을 수 있음 (RUN_PERMIT=1, STOP_REQ=0, R_PHASE=IDLE) | HS |
| M3130 | RECEIVE/PREPARE 들어옴 | HS |
| M3131 | RUN/EXECUTE 들어옴 | HS |
| M3132 | SEND/PREPARE 들어옴 | HS |
| M3133 | GO (같은 키) | HS |
| M3134 | COMMIT (같은 키) | HS |
| M3135 | OP=NONE | HS |
| M3150 | JOB 시작 요청 (SEQ가 SET, D210에 작업 코드) | SEQ → GW |
| M3151 | JOB REQ 보냄 | GW |
| M3152 | JOB 완료 (GW가 SET, SEQ가 RST) | GW → SEQ |
| M3160 | CHECK 시작 요청 | SEQ → GW |
| M3161 / M3162 / M3163 | CHECK REQ 보냄 / ACK 중 / READY 복귀 대기 | GW |
| M3164 | CHECK 완료, 결과는 D205 (GW가 SET, SEQ가 RST) | GW → SEQ |
| D210 | 이번 JOB 코드 (201/202) | SEQ |
| M3107 | 디버그: ON이면 이동 감시 정지 | 현장 |
| D206 | 이상·HOLD 직전 스텝 | ALM |
| M3106 | 재시작 버튼 (99에서, 알람 없을 때만 D206 스텝으로 복귀) | 현장 |
| D201 | 공정 상태 (ST1 숫자표: 0 대기, 1 운전, 2 대기중, 3 정지, 4 오류, 5 완료) | OUT → MAIN |
| D202 | 생산 수 (송출 완료마다 +1) | OUT → MAIN |
| D204 | 마지막 사이클 시간 (0.1 s, 도착 확정 → 송출 완료) | OUT → MAIN |
| D207 | CHECK NG 연속 횟수 (NG 2와 관리자 개입 4를 셈, PASS면 0) | OUT |
| D208 | CHECK ERROR(검사 오류) 연속 횟수 (PASS면 0) | OUT |
| D209 | ERROR(99) 사이클 연속 횟수 (정상 송출 완료면 0) | OUT |
| D211 | 진행 중 사이클 시간 (0.1 s) | OUT |
| M3170 | 사이클 진행 중 | OUT |
| M3171 | 연속 카운터 3회 도달 (표시용) | OUT |
| M3109 | 카운터·생산 수 수동 해제 (펄스) | 현장 |
| M3104 | 알람 리셋 버튼 (펄스, 인버터 RES 0.5 s만) | 현장 |
| M3103 | RES 펄스 진행 중 | ALM |
| M3172 | 관리자 개입 대상(CHECK 4) 제품이 스텝 24~36에 있음, 노랑 1 s 점멸 | OUT |
| M3102 | 알람 리셋 요청 (2 s 안에 X103 OFF면 98) | ALM |
| T206 | 알람 리셋 확인 2 s | ALM |

기존 그대로: M3105 초기화, M3110 키 일치, M3120/M3122 정·역방향, M3125 감속 래치, D200 스텝, D203 직전 스텝, D205 CHECK 결과, D251/D252 지연, T200~T204·T210.

## 4. 스텝 (D200)

| 스텝 | ST_STATE | 내용 | 다음 조건 | 이전 스텝 |
|---|---|---|---|---|
| 0 | 0 EMPTY_READY | 대기. 점유 중 RECEIVE면 REFUSED | RECEIVE/PREPARE, X10·X101 OFF → Echo, 조립 스토퍼 Up | 0 |
| 5 | 0 | 스토퍼 Up 확인 | X11, 비어 있음 → ACCEPTED | 5 |
| 10 | 0 | GO 대기 (X10 켜지면 99) | GO, X11, X10 OFF | 10 |
| 11 | 0 | 정방향 (한 속도) | X10 0.3 s → OBSERVED | 11 |
| 12 | 1 LOADED | COMMIT 대기 | → COMMITTED | 12 |
| 13 | 1 | NONE 대기 | → IDLE | 13 |
| 20 | 1 | RUN 대기 | RUN/EXECUTE → ACCEPTED, JOB201 시작 | 20·21 |
| 21 | 2 WORKING | JOB201 대기 | JOB 완료 → 검사 스토퍼 Up | 22·23 |
| 22 | 2 | 0.5 s 뒤 역방향 (한 속도) | X100 후 D251 → CHECK 시작 | 24·25 |
| 23 | 2 | CHECK 대기 | PASS·4(관리자 개입) → 검사 스토퍼 Down / NG·ERROR면 90 | 26~28 |
| 24 | 2 | 정방향 (한 속도) | X10 0.3 s → PASS면 JOB202 시작, 4면 JOB202 없이 OBSERVED → 26 | 29·30 |
| 25 | 2 | JOB202 대기 | JOB 완료 → OBSERVED | 31·32 |
| 26 | 3 COMPLETE_WAIT_TRANSFER | NONE 대기 | → IDLE | 33 |
| 30 | 3 | SEND 대기 | SEND/PREPARE → ACCEPTED | 40 |
| 31 | 3 | GO 대기 | GO → 조립 스토퍼 Down | 41 |
| 32 | 3 | Down 확인 | X12 | 42 |
| 33 | 3 | 정방향 | X102 하강(이탈) | 43·44 |
| 34 | 3 | D252 지연 | → 정지, OBSERVED, 빈 구간 | 45 |
| 35 | 3 | COMMIT 대기 | → COMMITTED | 46 |
| 36 | 3 | NONE 대기 | → IDLE, 스텝 0 | 47 |
| 90 | 4 HOLD | CHECK NG/ERROR | 리셋 | 90 |
| 98 | 4 HOLD | 알람 리셋 완료, 재시작 대기 (초록, 모터 정지) | 재시작 M3106 (D206 스텝으로) 또는 초기화 M3105 | 98 |
| 99 | 5 ERROR | 알람·시간초과·GO 전 점유 | 알람이면 M3104 알람 리셋 → 재시작 M3106 (D206 스텝으로) 또는 초기화 M3105 | 99 |

줄인 것: JOB 뒤 READY 복귀 대기(구 23·32)는 다음 요청 때 GW가 READY=1·DONE=0을 확인하므로 뺐다. CHECK의 ACK·READY 단계(구 26~28)는 GW 안으로 옮겼다. X102 ON/OFF 두 스텝은 `ANDF X102` 하나로 합쳤다.

이동 감시 15 s: 스텝 5, 11, 22, 24, 33. FAULT_REASON: 1 알람, 2 CHECK NG/ERROR, 3 시간초과, 4 인수 위치 점유.

## 5. 리스트

### ST2_ALM

```
; ---- 첫 스캔 초기값 ----
LD SM402
MOV K50 D251          ; 검사 저속 유지 0.5 s
MOV K50 D252          ; 이탈 후 정지 0.5 s
MOV K0 D200

; ---- 인버터 알람 ----
LD X103
MOV K1 D1029
MOV K99 D200

; ---- 이동 감시 15 s ----
LD= D200 K5
OR= D200 K11
OR= D200 K22
OR= D200 K24
OR= D200 K33
ANI M3107             ; 디버그: ON이면 이동 감시 정지
OUT T210 K150
LD T210
MOV K3 D1029
MOV K99 D200

; ---- 초기화 M3105 (팔레트 치운 뒤, 스텝 0) ----
; 인버터 알람은 풀지 않는다. X103이 남아 있으면 다시 99 → 먼저 M3104
LDP M3105
MOV K0 D1027
MOV K0 D1029
FMOV K0 D1022 K2
FMOV K0 D1024 K3      ; Echo 3개 (같은 키 재사용 시 유령 일치 방지)
MOV K0 D1040
MOV K0 D1060
MOV K0 D1065
ZRST M3150 M3164
RST Y20
RST Y124
MOV K0 D200

; ---- 재시작 M3106 (98·99에서, 원인 해결 후 이어서) ----
; 알람(X103)이 남아 있으면 받지 않는다. 먼저 M3104
LDP M3106
LD= D200 K98
OR= D200 K99
ANB
ANI X103
MOV K0 D1029
MOV D206 D200         ; 이상 직전 스텝으로 복귀, 모터·감시 다시 시작

; ---- 알람 리셋 M3104 (인버터 RES 펄스만, 스텝·레지스터는 안 건드림) ----
LDP M3104
SET M3103             ; RES 펄스 진행
LD M3103
OUT T203 K5
LD M3103
ANI T203
OUT Y123              ; RES 0.5 s
LD T203
RST M3103

; 알람 리셋 후 X103이 풀리면 99 → 98 (정지, 재시작 대기, 초록)
LDP M3104
AND= D200 K99
SET M3102             ; 알람 리셋 요청 (2 s 안에 X103 OFF 확인)
LD M3102
OUT T206 K20
LD= D200 K99
AND M3102
ANI X103
MOV K0 D1029
MOV K98 D200
LD T206
OR<> D200 K99
RST M3102

; ---- 디버그: 이상 직전 스텝 기록 ----
LD<> D200 K99
AND<> D200 K90
AND<> D200 K98
MOV D200 D206         ; 99/90이 되기 직전 스텝이 남음
```

### ST2_HS

```
; ---- 고정 응답 ----
LD SM400
MOV K1 D1020          ; MODE REMOTE
MOV K1 D1028          ; DATA_CLASS TEST

; ---- 명령 키 = 내 Echo ----
LD= D1002 D1024
AND= D1003 D1025
AND= D1004 D1026
OUT M3110

; ---- 새 요청 받을 수 있음 ----
LD= D1000 K1
AND= D1001 K0
AND= D1027 K0
OUT M3111

; ---- MAIN 명령 해석 ----
LD M3111
AND= D1005 K3
AND= D1006 K2
OUT M3130             ; RECEIVE/PREPARE
LD M3111
AND= D1005 K1
AND= D1006 K1
OUT M3131             ; RUN/EXECUTE
LD M3111
AND= D1005 K2
AND= D1006 K2
OUT M3132             ; SEND/PREPARE
LD M3110
AND= D1006 K3
OUT M3133             ; GO
LD M3110
AND= D1006 K4
OUT M3134             ; COMMIT
LD= D1005 K0
OUT M3135             ; OP=NONE

; ---- 인수 위치 점유 표시 ----
LD= D200 K0
LD X10
OR X101
ANB
MOV K4 D1029
LD= D200 K0
ANI X10
ANI X101
AND= D1029 K4
MOV K0 D1029

; ---- ST_STATE ----
LD= D200 K0
OR= D200 K5
OR= D200 K10
OR= D200 K11
MOV K0 D1021          ; EMPTY_READY
LD>= D200 K12
AND<= D200 K20
MOV K1 D1021          ; LOADED
LD>= D200 K21
AND<= D200 K25
MOV K2 D1021          ; WORKING
LD>= D200 K26
AND<= D200 K36
MOV K3 D1021          ; COMPLETE_WAIT_TRANSFER
LD= D200 K90
MOV K4 D1021          ; HOLD
LD= D200 K99
MOV K5 D1021          ; ERROR
LD= D200 K98
MOV K4 D1021          ; HOLD (알람 해제, 재시작 대기)
```

### ST2_SEQ

```
; ===== 인수 =====
; 0 : RECEIVE/PREPARE 수락 시작
LD= D200 K0
AND M3130
ANI X10
ANI X101
BMOV D1002 D1024 K3   ; Echo
SET Y20               ; 조립 스토퍼 Up
MOV K5 D200

; 0 : 점유 중이면 REFUSED, NONE 후 IDLE
LD= D200 K0
AND M3130
LD X10
OR X101
ANB
BMOV D1002 D1024 K3
MOV K4 D1027          ; REFUSED
LD= D200 K0
AND= D1027 K4
AND M3135
MOV K0 D1027

; 5 : 스토퍼 Up + 비어 있음 → ACCEPTED
LD= D200 K5
AND X11
ANI X10
ANI X101
MOV K1 D1027
MOV K10 D200

; 10 : GO
LD= D200 K10
AND M3133
AND X11
ANI X10
MOV K11 D200
LD= D200 K10
AND X10
MOV K4 D1029          ; GO 전 점유
MOV K99 D200

; 스토퍼 도착 0.3 s (스텝 11, 24 공용)
LD= D200 K11
OR= D200 K24
AND X10
OUT T200 K3

; 11 : 도착 → OBSERVED
LD= D200 K11
AND T200
MOV D1004 D1023       ; ACTIVE_CYCLE
MOV K1 D1022          ; OCCUPANCY
MOV K2 D1027
MOV K12 D200

; 12 : COMMIT
LD= D200 K12
AND M3134
MOV K3 D1027
MOV K13 D200

; 13 : NONE
LD= D200 K13
AND M3135
MOV K0 D1027
MOV K20 D200

; ===== 공정 =====
; 20 : RUN 수락 → JOB201
LD= D200 K20
AND M3131
BMOV D1002 D1024 K3
MOV K1 D1027
MOV K201 D210
SET M3150
MOV K21 D200

; 21 : JOB201 완료 → 검사 스토퍼 Up
LD= D200 K21
AND M3152
RST M3152
SET Y124
MOV K22 D200

; 22 : 역방향, X100 후 D251 → CHECK
LD= D200 K22
AND M3125
OUTH T201 D251
LD= D200 K22
AND T201
SET M3160
MOV K23 D200

; 23 : CHECK 결과
LD= D200 K23
AND M3164
LD= D205 K1
OR= D205 K4
ANB
RST M3164
RST Y124              ; PASS·관리자 개입(4) → 검사 스토퍼 Down
MOV K24 D200
LD= D200 K23
AND M3164
AND<> D205 K1
AND<> D205 K4
RST M3164
MOV K2 D1029
MOV K90 D200

; 24 : 조립 위치 복귀 → JOB202
LD= D200 K24
AND T200
AND= D205 K1
MOV K202 D210
SET M3150
MOV K25 D200

; 24 : 관리자 개입(4) → JOB202 생략, 바로 RUN OBSERVED (송출 대기로)
LD= D200 K24
AND T200
AND= D205 K4
MOV K2 D1027
MOV K26 D200

; 25 : JOB202 완료 → RUN OBSERVED
LD= D200 K25
AND M3152
RST M3152
MOV K2 D1027
MOV K26 D200

; 26 : NONE
LD= D200 K26
AND M3135
MOV K0 D1027
MOV K30 D200

; ===== 송출 =====
; 30 : SEND/PREPARE 수락
LD= D200 K30
AND M3132
BMOV D1002 D1024 K3
MOV K1 D1027
MOV K31 D200

; 31 : GO → 조립 스토퍼 Down
LD= D200 K31
AND M3133
RST Y20
MOV K32 D200

; 32 : Down 확인
LD= D200 K32
AND X12
MOV K33 D200

; 33 : X102 이탈 (하강)
LD= D200 K33
ANDF X102
MOV K34 D200

; 34 : 정지 지연 → OBSERVED
LD= D200 K34
OUTH T202 D252
LD= D200 K34
AND T202
FMOV K0 D1022 K2      ; OCCUPANCY, ACTIVE_CYCLE
MOV K2 D1027
MOV K35 D200

; 35 : COMMIT
LD= D200 K35
AND M3134
MOV K3 D1027
MOV K36 D200

; 36 : NONE → 다음 제품
LD= D200 K36
AND M3135
MOV K0 D1027
MOV K0 D200
```

### ST2_GW

```
; ===== JOB (201·202 공용, 코드는 D210) =====
LD M3150
ANI M3151
AND= D1044 K1         ; JOB_READY
AND= D1046 K0         ; 이전 DONE 해제됨
AND= D1040 K0
MOV D1023 D1041
MOV D210 D1042
MOV K1 D1040          ; JOB_REQ
SET M3151
LD M3151
AND= D1046 K1
AND= D1047 D1023
AND= D1048 D210
MOV K0 D1040          ; REQ OFF = 완료 받음
RST M3150
RST M3151
SET M3152

; ===== CHECK =====
; 요청
LD M3160
ANI M3161
ANI M3162
ANI M3163
AND= D1069 K1         ; VSN_READY
AND= D1070 K0
MOV D1023 D1061
MOV K0 D1062
MOV K1 D1063
MOV K1 D1064
MOV K1 D1060          ; VSN_REQ
SET M3161
; 결과 → ACK, REQ OFF
LD M3161
AND= D1070 K1
AND= D1071 D1023
AND= D1072 K1
AND= D1073 K1
MOV D1074 D205
MOV K1 D1065
MOV K0 D1060
RST M3161
SET M3162
; DONE 해제 → ACK OFF
LD M3162
AND= D1070 K0
MOV K0 D1065
RST M3162
SET M3163
; READY 복귀 → 완료
LD M3163
AND= D1069 K1
RST M3163
RST M3160
SET M3164
```

### ST2_OUT

```
; ===== MAIN 게시 데이터 (D200~D205 블록 안, ST1 D7204·D7207·D7208 방식) =====
; ※ 이 블록은 아래 감속 래치의 MOV D200 D203보다 앞에 둔다 (D203 = 직전 스텝으로 변화 감지)

; ---- D201 공정 상태 (ST1 숫자표 0 대기 1 운전 2 대기중 3 정지 4 오류 5 완료) ----
LD SM400
MOV K2 D201           ; 기본 WAITING (MAIN 명령·센서 대기)
LD= D200 K0
MOV K0 D201           ; IDLE (제품 없음, 인수 대기)
LD= D200 K11
LD>= D200 K21
AND<= D200 K25
ORB
LD>= D200 K32
AND<= D200 K34
ORB
MOV K1 D201           ; RUNNING (이송·JOB·CHECK 중)
LD= D200 K26
OR= D200 K30
MOV K5 D201           ; COMPLETED (조립 완료, 송출 대기)
LD= D200 K90
OR= D200 K98
MOV K3 D201           ; PAUSED (검사 보류, 알람 해제 후 재시작 대기)
LD= D200 K99
MOV K4 D201           ; ERROR

; ---- 사이클 시간 D204 (0.1 s), 생산 수 D202 ----
LD= D200 K12
AND= D203 K11
MOV K0 D211           ; 도착 확정 → 사이클 시작
SET M3170
LD M3170
ANDP SM410
INC D211              ; 0.1 s마다 +1
LD= D200 K0
AND= D203 K36
MOV D211 D204         ; 송출 완료 → 마지막 사이클 시간
INC D202              ; 생산 수
RST M3170
MOV K0 D209           ; 정상 완료 → ERROR 연속 해제
LD M3105
RST M3170             ; 리셋하면 진행 중 사이클 버림

; ---- 연속 카운터 (계약 counters, PLC가 세고 Gateway는 미러) ----
LD= D200 K24
AND= D203 K23
AND= D205 K1
FMOV K0 D207 K2       ; CHECK PASS → NG·검사오류 연속 해제
LD= D200 K90
AND= D203 K23
AND= D205 K2
INC D207              ; NG 연속
LD= D200 K24
AND= D203 K23
AND= D205 K4
INC D207              ; 관리자 개입(4)도 제품 불량이라 NG 연속에 셈
LD= D200 K90
AND= D203 K23
AND= D205 K3
INC D208              ; 검사 오류 연속
LD= D200 K99
AND<> D203 K99
INC D209              ; ERROR 사이클 연속
LD>= D207 K3
OR>= D208 K3
OR>= D209 K3
OUT M3171             ; 연속 3회 도달 (표시용, 시퀀스는 안 멈춤)
LDP M3109
FMOV K0 D207 K3       ; 카운터 수동 해제
LDP M3109
MOV K0 D202           ; 생산 수도 같이 0

; ---- 감속 래치 ----
LD<> D200 D203
RST M3125
MOV D200 D203
LD= D200 K11
OR= D200 K24
LD X101
OR X10
ANB
LD= D200 K22
AND X100
ORB
SET M3125

; ---- 방향 ----
LD= D200 K11
OR= D200 K24
OR= D200 K33
OR= D200 K34
OUT M3120             ; 정방향
LD= D200 K22
OUT T204 K5           ; 검사 스토퍼 Up 대기
LD= D200 K22
AND T204
OUT M3122             ; 역방향

; ---- 인버터 ----
LD M3120
ANI M3122
ANI X103
OUT Y120              ; STF
LD M3122
ANI M3120
ANI X103
OUT Y121              ; STR
LD= D200 K99
OUT Y122              ; MRS

; ---- 신호등 (R Y125, Y Y126, G Y127) ----
LD= D200 K90
OR= D200 K99
LD= D1029 K4
AND SM412
ORB
OUT Y125              ; R: HOLD·ERROR 점등, 인수 위치 점유는 1초 점멸
LD= D205 K4
AND>= D200 K24
AND<= D200 K36
OUT M3172             ; 관리자 개입 대상 제품이 ST2에 있음
LD M3120
OR M3122
OR= D1021 K2
AND< D200 K90
LD M3172
AND SM412
ORB
OUT Y126              ; Y: 이송 중 또는 WORKING
LDI Y125
ANI Y126
ANI M3172             ; 개입 대상이 있는 동안은 초록 끔 (노랑 점멸)
AND< D200 K90
OR= D200 K98          ; 알람 리셋 후 재시작 대기도 초록
AND<> D1029 K4
OUT Y127              ; G: 대기·정상
```

## 6. 다시 시운전할 때 볼 것

- 일괄 모니터: D200, D210, M3150~M3164, D1027, D1029, Y20, Y120~Y127
- JOB: D200=21에서 M3150 → M3151 → M3152 순서. 25도 같음
- CHECK: D200=23에서 M3161 → M3162 → M3163 → M3164
- 송출: D200=33에서 X102가 꺼지는 순간 34로