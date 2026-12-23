"""
설정(Settings) 관리
--------------------
- settings.json 하나에 로봇(최대 3대), 안전 한계, IO 맵, PLC 설정, 신호 매핑을 저장
- dataclass <-> dict 변환만 담당. 로직은 다른 모듈에서.
"""
from __future__ import annotations

import json
import os
import stat
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional


def safe_replace(tmp: str, path: str):
    """os.replace 를 Windows 에서 안전하게.
    대상 파일을 백신·인덱서·편집기·동기화 프로그램이 잠깐 열고 있거나 읽기 전용이면
    WinError 5(액세스 거부)가 난다 → 잠깐 기다렸다 재시도, 읽기 전용 해제, 그래도 안 되면 내용을 직접 덮어씀"""
    last = None
    for i in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            if i == 2 and os.path.exists(path):
                try:
                    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)   # 읽기 전용 속성 해제
                except OSError:
                    pass
            time.sleep(0.1 * (i + 1))
    try:   # 마지막 수단: 이름 바꾸기 대신 내용 덮어쓰기 (파일을 '읽기'만 하는 프로그램이면 이건 됨)
        with open(tmp, "rb") as src, open(path, "wb") as dst:
            dst.write(src.read())
    except OSError:
        raise PermissionError(f"{path} 저장 실패: 다른 프로그램(메모장·VS Code·백신·OneDrive 등)이 이 파일을 잠그고 있습니다. "
                              f"그 프로그램을 닫고 다시 저장하세요. ({last})")
    try:
        os.remove(tmp)
    except OSError:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")
PROGRAM_DIR = os.path.join(BASE_DIR, "programs")
LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(PROGRAM_DIR, exist_ok=True)
os.makedirs(LOG_DIR, exist_ok=True)

# 활성 프로젝트 프로필의 programs 폴더 (None = 기본 programs/). core/project.py 가 바꾼다
_program_dir_override = None


def set_program_dir(path):
    global _program_dir_override
    _program_dir_override = path
    if path:
        os.makedirs(path, exist_ok=True)


def program_dir() -> str:
    return _program_dir_override or PROGRAM_DIR

MAX_ROBOTS = 3
ROBOT_IDS = ["R1", "R2", "R3"]


# ------------------------------------------------------------------ 안전 한계
@dataclass
class SafetyConfig:
    # 관절 한계(deg). 연결 시 컨트롤러 값으로 자동 갱신(read_limits_from_controller=True)
    joint_lower: List[float] = field(default_factory=lambda: [-175.0] * 6)
    joint_upper: List[float] = field(default_factory=lambda: [175.0] * 6)
    read_limits_from_controller: bool = True
    joint_margin_deg: float = 5.0          # 한계에서 이만큼 안쪽까지만 허용

    # 작업 공간(Base 좌표, mm) - 설비/펜스에 맞게 수정
    x_min: float = -900.0
    x_max: float = 900.0
    y_min: float = -900.0
    y_max: float = 900.0
    z_min: float = 0.0                     # 바닥/테이블 아래 금지
    z_max: float = 1300.0
    reach_max_mm: float = 800.0            # 베이스 중심으로부터 최대 반경 (Indy7 ≈ 800)
    reach_min_mm: float = 120.0            # 베이스 기둥 근처 금지 반경 (XY 평면)

    # 속도/가속 상한 (%)
    vel_max: int = 60
    acc_max: int = 100
    default_vel: int = 30
    default_acc: int = 30

    # 동작 판단 기준
    warn_joint_step_deg: float = 120.0     # movej 한 번에 이 이상 도는 관절 → 경고
    max_joint_step_deg: float = 300.0      # 이 이상 → 거부
    path_samples: int = 12                 # movel 직선 경로 IK 샘플 수
    ik_jump_deg: float = 25.0              # 샘플 사이 관절 점프 → 자세 반전(특이점) 판정
    singular_j5_deg: float = 4.0           # |J5| < 값 → 손목 특이점 (movel 경로)
    singular_j3_deg: float = 4.0           # |J3| < 값 → 팔꿈치 완전 펴짐 (movel 경로)
    move_timeout_s: float = 60.0           # 한 동작 최대 대기시간
    # 직선(작업좌표) 이동 허용. False = movel·작업좌표 조그 거부, 관절 이동만 (ST3: 12/02 충돌 뒤 팀 규칙)
    task_motion_enabled: bool = True


# ------------------------------------------------------------------ 툴 IO
@dataclass
class ToolIOConfig:
    gripper_close_do: int = 0
    gripper_open_do: int = 1
    double_solenoid: bool = True
    gripper_close_delay: float = 0.6
    gripper_open_delay: float = 0.5
    vacuum_do: int = 2
    blow_do: int = 3
    use_blow: bool = True
    vacuum_delay: float = 0.3
    blow_time: float = 0.3
    # HOME 시 OFF 할 DO. 빈 리스트 = 컨트롤러가 보고하는 모든 DO OFF
    home_off_do: List[int] = field(default_factory=list)


# ------------------------------------------------------------------ 신호 매핑
@dataclass
class SignalRule:
    """입력 신호 1개 -> 동작 1개.
    source: "robot_di" (로봇 DI 포트, PLC 출력 배선) | "plc" (MC프로토콜 디바이스, 예 M100)
    action: run | stop | home | recover | estop
    """
    enabled: bool = True
    name: str = "START"
    source: str = "robot_di"
    address: str = "8"          # robot_di: 포트번호 / plc: "M100", "X10", "D200" 등
    plc: str = ""               # source=plc 일 때 어느 PLC (빈칸 = 기본 PLC, 예 "MAIN")
    action: str = "run"
    program: str = ""           # action=run 일 때 programs/ 안의 파일명
    loop: bool = False


@dataclass
class PlcFeedback:
    """로봇 상태를 PLC 비트로 되돌려 쓰기 (빈 문자열 = 사용 안 함)"""
    busy_device: str = ""
    done_device: str = ""
    error_device: str = ""
    home_device: str = ""


# ------------------------------------------------------------------ K2 JOB 핸드셰이크
# K2 Interface Contract v1.4 plc_signals.job_request (PLC ↔ Gateway) 를 로봇별로 연결.
# 주소는 팀 주소표(PLC_주소_점유_및_할당계획.md)에서 아직 TBD 이므로,
# 아래 기본값은 ST별 M/D 구획 안에서 고른 '임시 후보'다. 확정되면 settings.json 에서 바꾼다.
K2_STATIONS = {"R1": "ST1", "R2": "ST2", "R3": "ST3"}
K2_STATION_JOBS = {"ST1": ["101"], "ST2": ["200", "201", "202", "203"], "ST3": ["301", "401"]}
K2_JOB_NAMES = {"101": "LOWER_HULL_ASSEMBLY", "200": "POWERPACK_PREASSEMBLY", "201": "POWERPACK_INSERT", "203": "POWERPACK_REWORK",
                "202": "ENGINE_COVER_ASSEMBLY", "301": "TURRET_ASSEMBLY", "401": "MARKING_EXECUTE"}


@dataclass
class K2JobConfig:
    enabled: bool = False
    station: str = ""            # ST1 / ST2 / ST3
    plc: str = ""                # 핸드셰이크할 PLC (빈칸 = 기본 PLC)
    # 'bit' 신호도 D 워드 주소를 줄 수 있다 (0/1 로 읽고 씀. ST2 래더가 이 방식)
    # PLC → Gateway (PLC가 쓰고 이 앱이 읽음)
    job_req: str = ""            # bit
    job_reset: str = ""          # bit
    cycle_id: str = ""           # word (cycle_id_words=2 면 이 주소부터 2워드, 하위 워드 먼저)
    job_code: str = ""           # word
    cycle_id_words: int = 1
    # Gateway → PLC (이 앱이 쓰고 PLC가 읽음)
    job_ready: str = ""          # bit
    job_busy: str = ""           # bit
    job_done: str = ""           # bit
    job_error: str = ""          # bit
    job_reason_code: str = ""    # word
    echo_cycle_id: str = ""      # word(s)
    echo_job_code: str = ""      # word
    robot_clear: str = ""        # bit, 선택: 로봇이 HOME 자세에서 정지 (예: ST2 st2RobotClear)
    heartbeat: str = ""          # bit, 선택: 1초마다 반전 (Contract heartbeat_period_ms=1000)
    # 파워팩 색 (JOB 200 사전조립, 2026-12-15): 1 흰색 / 2 검정 / 3 파랑 → 움직임 순서 JOB200_PACK_<색>
    pack_color_word: str = ""    # word, 선택: PLC 가 JOB 200 요청 때 색 번호를 쓰는 주소. 비우거나 0 이면 pack_color
    pack_color: int = 1          # PLC 값이 없을 때 쓸 색 (Studio 에서 고름)
    # 색별 지그 3개 (2026-12-17 래더 담당 요청). off = 예전 방식 (JOB 200 이 Studio 색으로 조립, 201 은 그 팩 투입)
    #   on = Studio 가 지그 3개(흰·검정·파랑) 상태를 기억: 200 은 빈 지그 하나를 골라 조립,
    #        201·203 은 탱크 색(PLC 색 워드 → 도착 검사 카메라 → 기본 색) 지그에 팩 있으면 투입, 없으면 그 색 조립 → 투입
    jig_mode: str = "off"
    jig_full_word: str = ""      # word 0/1 (→PLC): 1 = 빈 지그 없음 → PLC 가 JOB 200 을 안 보냄. ST2 D1049
    jig_clear_bit: str = ""      # bit (PLC→, 선택): 0→1 이면 지그 상태 전부 빔·탱크 색 잊음 (라인 초기화). ST2 M3105,D7000 (초기화·시작)
    # 2026-12-18 Dan: 도착 검사 PASS·색 앎 → JOB 200 은 HOME 안 가고 포켓 위에서 끝, 바로 이어 온 201 은 HOME 안 거치고 포켓으로.
    #   201 이 PARK_WAIT_S 안에 안 오거나 라인 초기화가 오면 Studio 가 HOME 으로 보냄. False = 예전처럼 매번 HOME
    fast_pack_insert: bool = True
    jig_state_word: str = ""     # word (→PLC), 선택: bit0~2 팩 있음(흰·검·파), bit4~6 확인 필요, bit8~10 조립·꺼내는 중. ST2 D1051 (D1050 은 래더가 오류 상세 코드로 읽음)
    # ST2 색별 지그 기본값을 한 번 넣었는지 (2026-12-17 Dan: 켬·D1049·D1050 을 적용해 두되 화면에서 계속 바꿀 수 있게).
    #   0 = 아직 → 읽을 때 한 번만 켬·D1049·D1050 으로 채우고 1 로 바꿈. 그 뒤로는 화면에서 바꾼 값을 그대로 둠
    jig_rev: int = 0
    # 슬라이드 끝 센서(신호 이름 SLIDE_END, R2 DI3)가 안 잡힐 때 (2026-12-15 Dan):
    #   stop   = 지금처럼 정해진 시간 기다리고 없으면 멈춤 (JOB 오류)
    #   retry  = JOB 201·203 에서 한 번 더 '사전조립+투입'(JOB203_REWORK_<색>), 그래도 없으면 멈춤 + MAIN 알림 + 로그
    #   ignore = 센서를 보지 않음: 슬라이드에 놓은 뒤 slide_ignore_wait_s 만 기다리고 계속 (빈 슬라이드 확인도 안 함)
    #   supply = 공급 확인 (2026-12-21 Dan): JOB 201·203 에서 안 오면 같은 JOB 안에서 한 번 다시 집기, 그래도 없으면
    #            투입 없이 HOME → DONE. 불량 판정은 비전(CHECK 1)만, 투입 안 한 제품은 PASS 여도 NG. 두 제품 연속이면 오류 4101
    slide_end_mode: str = "stop"
    # 도착 검사(CHECK_ID 3)에서 조립불량 NG(4)를 보낸 사이클(CYCLE_ID)에는 JOB 201·202·203 을 실행하지 않고 오류로 답함 (2026-12-15 Dan:
    # "조립불량으로 4를 보내면 indy 가 작동하면 안 된다"). 1 = 켬(기본), 0 = 끔. JOB 200(사전조립, 사이클 없음)은 막지 않음
    asm_ng_block: int = 1
    # 조립 후 검사(CHECK_ID 1)에서 파워팩 세 부품·탱크 색이 서로 다르면 NG(2) (2026-12-21 Dan). 1 = 켬(기본), 0 = 끔. 카메라 판정(vision)일 때만
    color_ng: int = 1
    # 색 조합 NG 뒤 JOB 203 에서 섞인 팩을 빼서(TANK_PULL) 버리고(NG_DROP) 그 색 지그로 다시 조립·투입 (2026-12-23 Dan). 0 = 끔(기본: 로봇 안 움직이고 DONE)
    color_rework: int = 0
    # 이미 완료(DONE)한 JOB 과 같은 요청(CYCLE_ID·JOB_CODE 같고, 그 사이에 CHECK 요청 없음)이 다시 오면 (2026-12-16 MAIN 지시 'JOB 1회 처리'):
    #   done  = 로봇은 다시 안 움직이고 앞 완료를 DONE 으로 다시 알림 (MAIN 이 DONE 을 놓쳐 다시 요청한 경우)
    #   error = 로봇 안 움직이고 오류 3011 DUPLICATE_REQUEST
    #   run   = 예전처럼 다시 실행 (막지 않음)
    # CYCLE_ID 0(래더가 번호를 안 준 요청, JOB 200 사전조립 등)은 가를 수 없어 늘 실행
    dup_job_mode: str = "done"
    slide_ignore_wait_s: float = 1.5
    job_pause: str = ""          # bit, 선택: ON 동안 JOB 일시정지(로봇 감속 정지), OFF 되면 같은 명령부터 이어감 (ST2: HMI 정지 M3003)
    # JOB_CODE → programs/ 안의 프로그램 파일
    job_programs: Dict[str, str] = field(default_factory=dict)
    # JOB_CODE → 제한시간(ms). 0 = 미측정(Contract TBD_MEASURE_DURING_SPIKE) → 앱 제한시간 없음
    job_timeouts_ms: Dict[str, int] = field(default_factory=dict)
    home_tol_deg: float = 2.0    # robot_clear 판정용 HOME 관절 허용오차
    # PLC 가 REQ 를 내린 뒤(DONE 소비) Echo 를 0 으로 지움 (ST2 래더 규칙 §3-5). False = Echo 유지 (Contract 기본)
    echo_clear_on_idle: bool = False
    # ---- CHECK (Camera 1 중간 검사) 채널: PLC 가 검사를 지시하고 이 앱이 결과(PASS/NG/ERROR)를 게시
    check_enabled: bool = False
    # PLC → 앱
    vsn_req: str = ""            # 0/1
    vsn_cycle_id: str = ""
    vsn_recovery_seq: str = ""   # 선택
    vsn_check_id: str = ""
    vsn_attempt: str = ""
    vsn_ack: str = ""            # 0/1, PLC 가 결과 받았음
    # 앱 → PLC (vsn_ready~vsn_result 가 연속 주소면 한 번에 일괄 쓰기)
    vsn_ready: str = ""
    vsn_done: str = ""
    vsn_echo_cycle_id: str = ""
    vsn_echo_check_id: str = ""
    vsn_echo_attempt: str = ""
    vsn_result: str = ""         # 0 NONE, 1 PASS, 2 NG, 3 ERROR
    # 판정 방법: manual = 화면에서 PASS/NG/ERROR 선택, vision = 카메라 판정(판정 불가면 화면 선택 대기),
    #            pass/ng = 시험용 자동 결과
    check_mode: str = "manual"


# ST2 는 ST2 래더 담당이 준 "ST2 로컬 임시 주소"를 쓴다 (ST2_Gateway_규칙_Python.md, 2026-12-04).
# 전부 D 워드, 플래그는 0/1. 이 앱은 D1044~D1048, D1069~D1074 에만 쓴다.
#   JOB   PLC → 앱: D1040 REQ, D1041 CYCLE_ID, D1042 JOB_CODE (201/202)
#         앱 → PLC: D1044 READY, D1045 BUSY, D1046 DONE, D1047 ECHO_CYCLE_ID, D1048 ECHO_JOB_CODE
#   CHECK PLC → 앱: D1060 REQ, D1061 CYCLE_ID, D1062 RECOVERY_SEQ, D1063 CHECK_ID, D1064 ATTEMPT_NO, D1065 ACK
#         앱 → PLC: D1069 READY, D1070 DONE, D1071~D1073 ECHO(CYCLE/CHECK_ID/ATTEMPT), D1074 RESULT
# JOB_ERROR/REASON/RESET, HEARTBEAT, ROBOT_CLEAR 는 래더에 아직 없음 (후보 D1049/D1050/D1043/D1078) → 빈칸 = 안 씀.
# 재시도 없음: NG 면 PLC 가 HOLD. 팀 주소 확정 시 옮긴다.
K2_ST2_ADDR = dict(
    job_req="D1040", cycle_id="D1041", cycle_id_words=1, job_code="D1042", job_reset="",
    job_ready="D1044", job_busy="D1045", job_done="D1046", job_error="D1078",
    job_reason_code="D1050", echo_cycle_id="D1047", echo_job_code="D1048",
    robot_clear="", heartbeat="", echo_clear_on_idle=True, job_pause="M3003",
    check_enabled=True, vsn_req="D1060", vsn_cycle_id="D1061", vsn_recovery_seq="D1062",
    vsn_check_id="D1063", vsn_attempt="D1064", vsn_ack="D1065",
    vsn_ready="D1069", vsn_done="D1070", vsn_echo_cycle_id="D1071", vsn_echo_check_id="D1072",
    vsn_echo_attempt="D1073", vsn_result="D1074", check_mode="manual",
    jig_full_word="D1049", jig_state_word="D1051", jig_clear_bit="M3105,D7000")

# ST2 JOB 제한시간 ms (2026-12-17): 200·202 90 s, 201·203 115 s (201 은 조립+투입 약 97 s). PLC 는 120 s.
ST2_JOB_TIMEOUTS_MS = {"200": 90000, "201": 115000, "202": 90000, "203": 115000}

# (백업) MAIN/ST1 표준 배치 안 (K2-Smart-Factory stations/st1/docs/PLC10_임시매핑표.md). 래더 담당과 협의 후 옮길 때 사용.
#   PLC → 앱 D7080 JOB_REQ, D7081 CYCLE_ID, D7082 JOB_CODE, D7083 JOB_RESET
#   앱 → PLC D7090 READY, D7091 BUSY, D7092 DONE, D7093 ERROR, D7094 REASON, D7095/D7096 ECHO, D7070 ROBOT_CLEAR, D7100 HEARTBEAT
K2_ST2_ADDR_ST1STD = dict(
    job_req="D7080", cycle_id="D7081", cycle_id_words=1, job_code="D7082", job_reset="D7083",
    job_ready="D7090", job_busy="D7091", job_done="D7092", job_error="D7093",
    job_reason_code="D7094", echo_cycle_id="D7095", echo_job_code="D7096",
    robot_clear="D7070", heartbeat="D7100")


def default_k2(rid: str) -> K2JobConfig:
    st = K2_STATIONS.get(rid, "")
    if not st:
        return K2JobConfig()
    jobs = K2_STATION_JOBS[st]
    if st == "ST2":
        return K2JobConfig(enabled=False, station=st, **K2_ST2_ADDR, jig_rev=6,   # 새 설정은 지그 끔 그대로 (시험들이 예전 방식 기준)
                           job_programs={c: "" for c in jobs}, job_timeouts_ms={c: 0 for c in jobs})
    b = int(st[-1]) * 100        # ST1=100, ST3=300  (M/D 구획 시작, 임시 후보)
    return K2JobConfig(
        enabled=False, station=st,
        job_req=f"M{b + 40}", job_reset=f"M{b + 41}",
        cycle_id=f"D{b}", job_code=f"D{b + 2}",
        job_ready=f"M{b + 50}", job_busy=f"M{b + 51}", job_done=f"M{b + 52}", job_error=f"M{b + 53}",
        robot_clear=f"M{b + 54}", heartbeat=f"M{b + 55}",
        job_reason_code=f"D{b + 10}", echo_cycle_id=f"D{b + 11}", echo_job_code=f"D{b + 13}",
        job_programs={c: "" for c in jobs}, job_timeouts_ms={c: 0 for c in jobs})


@dataclass
class RobotConfig:
    rid: str = "R1"
    name: str = "Robot 1"
    # 이 PC에서 제어하는 로봇인지. False 면 연결·이동·IO·K2·신호 매핑 전부 차단
    # (K2: ST1·ST3 로봇은 다른 팀 담당 → 이 앱은 접속도 하지 않음)
    enabled: bool = True
    ip: str = "192.168.3.4"
    index: int = 0              # IndyDCP3 index (듀얼암 컨트롤러=0/1)
    simulation: bool = False    # 실제 로봇 없이 가상 동작 (UI 테스트용)
    auto_connect: bool = False  # 앱을 켜면 자동으로 연결만 한다 (움직이지 않음. '이 PC에서 제어'가 켜진 로봇만)
    model: str = "Indy7"
    home_jpos: List[float] = field(default_factory=lambda: [0.0, 0.0, -90.0, 0.0, -90.0, 0.0])
    home_vel: int = 20
    home_acc: int = 20
    home_retract_mm: float = 0.0   # >0이면 HOME 전에 Base Z+ 로 먼저 후퇴 (검증 통과시에만)
    # HOME 경유점: HOME 으로 갈 때 이 관절값들을 순서대로 거침 (예: Vision 거치대 피하기)
    home_via_enabled: bool = False
    home_via: List[List[float]] = field(default_factory=list)   # [[J1..J6], ...]
    home_via_vel: int = 20
    home_via_acc: int = 20
    home_via_skip_deg: float = 5.0   # 이미 HOME 이 이 각도 안이면 경유 생략. 경유점 근처면 그 다음 점부터
    # TCP(툴 끝점, 예: 흡착 파이프 끝): 플랜지 기준 [X,Y,Z,U,V,W]. 좌표 표시·직선 이동·조그·진입이 이 점 기준
    # (컨트롤러는 플랜지 기준 그대로 - 앱이 변환. Conty 에 툴을 따로 설정했다면 여기는 0 으로)
    tcp: List[float] = field(default_factory=lambda: [0.0] * 6)
    # 이름 붙인 경유점: [{"name": "VISION_UP", "q": [J1..J6]}] - 교시점마다 '경유'로 골라 씀 (기본 = HOME 경유점 목록)
    vias: List[dict] = field(default_factory=list)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    tool: ToolIOConfig = field(default_factory=ToolIOConfig)
    signals: List[SignalRule] = field(default_factory=list)
    feedback: PlcFeedback = field(default_factory=PlcFeedback)
    k2: K2JobConfig = field(default_factory=K2JobConfig)
    # 다른 곳(팀 Gateway·Conty)과 같이 쓰는 로봇 (ST3). True 면
    #   연결 = Studio가 제어권을 가져옴: 로봇이 쉬고 있고(gateway_url 이 있으면 Gateway도 쉬는지) 확인한 뒤에만 연결
    #   연결 중 Gateway·Conty가 로봇을 쓰기 시작하면 Studio 동작을 멈추고 연결을 놓음
    #   해제 = Studio가 시작한 조그·프로그램만 멈추고 연결을 닫음 (로봇·Gateway 설정은 읽기만, 아무것도 쓰지 않음)
    #   자동 연결·K2 JOB·신호 매핑·[전체 HOME]은 이 로봇에 쓰지 않음
    shared: bool = False
    gateway_url: str = ""       # 예 http://192.168.3.181:8080 (GET /api/state 만 읽음)


# 예전 settings.json(이 기능 전)의 로봇 슬롯 정리: R1=ST1(.2), R3=ST3(.4, 팀 Gateway와 같이 씀)
ST3_ROBOT_DEFAULTS = dict(
    name="ST3 로봇 (Indy7)", ip="192.168.3.4", enabled=True, auto_connect=False, simulation=False,
    shared=True, gateway_url="http://192.168.3.181:8080")


def migrate_robot_slots(raw_robots: list) -> list:
    """'shared' 항목이 없는 예전 설정만 한 번 고침 (Studio 자신의 설정 파일만 바꿈)"""
    rs = [dict(r) for r in (raw_robots or []) if isinstance(r, dict)]
    if not rs or any("shared" in r for r in rs):
        return rs
    by = {r.get("rid"): r for r in rs}
    r1, r3 = by.get("R1"), by.get("R3")
    if r1 and r1.get("ip") == "192.168.3.4":
        r1["ip"], r1["enabled"], r1["auto_connect"] = "192.168.3.2", False, False
        if str(r1.get("name", "")).startswith("Robot"):
            r1["name"] = "ST1 로봇"
    if r3 and r3.get("ip") in ("192.168.3.6", "192.168.3.4", "", None):
        r3.update(ST3_ROBOT_DEFAULTS)
        sf = dict(r3.get("safety") or {})
        sf.update(task_motion_enabled=False, vel_max=10, default_vel=10, acc_max=30, default_acc=30)
        r3["safety"] = sf
        k2 = dict(r3.get("k2") or {})
        k2["enabled"] = False
        r3["k2"] = k2
    return rs


@dataclass
class PlcConfig:
    name: str = "ST_PLC"        # PLC 이름. 추가 PLC 는 디바이스 앞에 붙여 씀 (예 MAIN:D100)
    enabled: bool = False
    ip: str = "192.168.3.39"
    port: int = 5000
    plctype: str = "Q"          # GX Works2: Q / L / QnA,  GX Works3: iQ-R / iQ-L
    commtype: str = "binary"    # binary | ascii  (GX Works2 이더넷 설정과 일치)
    poll_ms: int = 50
    allow_write: bool = False   # 추가 PLC 쓰기 허용 (기본 꺼짐 = 읽기만). 기본 PLC 는 항상 허용
    note: str = ""              # 메모 (예: "MAIN 담당이 5011 포트 열어 줌")


# ST2 PROCESS_STEP 번호표 초안 (검토용, 팀 합의 전). 0 = 미작업/초기
ST2_STEP_MAP = [
    {"code": 0, "name": "미작업/초기"},
    {"code": 2000, "name": "인수 대기"},
    {"code": 2010, "name": "팔레트 도착·정위치"},
    {"code": 2020, "name": "엔진 투입 확인"},
    {"code": 2030, "name": "JOB 201 요청"},
    {"code": 2040, "name": "JOB 201 파워팩 조립 (로봇)"},
    {"code": 2050, "name": "JOB 201 완료 확인"},
    {"code": 2060, "name": "Camera 1 위치 이동"},
    {"code": 2070, "name": "CHECK 1 비전 검사"},
    {"code": 2080, "name": "검사 결과 확인"},
    {"code": 2090, "name": "조립 위치 복귀"},
    {"code": 2100, "name": "JOB 202 요청"},
    {"code": 2110, "name": "JOB 202 덮개 조립 (로봇)"},
    {"code": 2120, "name": "JOB 202 완료 확인"},
    {"code": 2130, "name": "공정 완료·송출 대기"},
    {"code": 2140, "name": "제품 송출"},
    {"code": 2900, "name": "NG 보류 (HOLD)"},
]


@dataclass
class ProcessLogConfig:
    """공정 로그 (core/process_log.py). 메인 컨트롤 주소·영역은 MAIN 담당과 합의 전 임시값 → 화면에서 수정"""
    station: str = "ST2"
    plc_diag: bool = True                 # ST PLC 자기진단(SM0/SD0) + 아래 진단 디바이스 감시
    diag_devices: List[dict] = field(default_factory=list)   # [{name, device, level, code, desc, when}]
    hmi_enabled: bool = False             # 메인 컨트롤 PLC 에 상태 블록 쓰기 (다른 팀 PLC → 기본 꺼짐)
    hmi_ip: str = "192.168.3.10"
    hmi_port: int = 1026
    hmi_plctype: str = "Q"
    hmi_commtype: str = "binary"
    hmi_base: str = "D7000"               # 임시. 32워드 (D7000~D7031) - MAIN 과 합의 필요
    hmi_period_ms: int = 1000
    http_enabled: bool = False            # 읽기 전용 HTTP (/status /events /events.csv)
    http_port: int = 8780
    # PROCESS_STEP (김건태 제안 2026-12-03): ST PLC 래더가 게시하는 현재 공정 번호 워드. 주소 합의 전 → 빈칸=끔
    step_device: str = ""
    step_plc: str = ""                    # PROCESS_STEP 을 읽을 PLC (빈칸 = 기본 PLC)
    hmi_plc: str = ""                     # 전달 대상: 빈칸 = 아래 IP/포트로 따로 연결, 이름 = PLC 목록의 그 PLC 연결을 같이 씀
    step_map: List[dict] = field(default_factory=lambda: [dict(x) for x in ST2_STEP_MAP])   # [{code, name}]


@dataclass
class AppSettings:
    robots: List[RobotConfig] = field(default_factory=list)
    plc: PlcConfig = field(default_factory=PlcConfig)
    plcs: List[PlcConfig] = field(default_factory=list)     # 추가 PLC (MAIN, 다른 ST …)
    signal_router_enabled: bool = False
    proclog: ProcessLogConfig = field(default_factory=ProcessLogConfig)


# ------------------------------------------------------------------ 변환
def _robot_from_dict(d: dict) -> RobotConfig:
    d = dict(d)
    safety = SafetyConfig(**_filter(SafetyConfig, d.pop("safety", {})))
    tool = ToolIOConfig(**_filter(ToolIOConfig, d.pop("tool", {})))
    signals = [SignalRule(**_filter(SignalRule, s)) for s in d.pop("signals", [])]
    fb = PlcFeedback(**_filter(PlcFeedback, d.pop("feedback", {})))
    k2raw = d.pop("k2", None)
    rc = RobotConfig(**_filter(RobotConfig, d))
    rc.safety, rc.tool, rc.signals, rc.feedback = safety, tool, signals, fb
    rc.gateway_url = str(rc.gateway_url or "").strip().rstrip("/")
    if rc.shared:
        rc.auto_connect = False              # 같이 쓰는 로봇: 연결(=제어권 가져오기)은 사람이 버튼으로만
    if k2raw is None:            # 예전 settings.json → ST별 임시 기본값
        rc.k2 = default_k2(rc.rid)
    else:
        k2 = K2JobConfig(**_filter(K2JobConfig, k2raw))
        if "job_pause" not in k2raw and k2.station == "ST2":   # 2026-12-10 추가 항목: 예전 settings.json 은 ST2 기본값(M3003)
            k2.job_pause = K2_ST2_ADDR["job_pause"]
        if k2.station == "ST2" and int(k2raw.get("jig_rev", 0) or 0) < 1:
            # 2026-12-17 한 번만: 색별 지그 3개 켬 + 지그 full D1049 · 지그 상태 D1050 (이미 넣은 주소는 그대로).
            # 예전 Studio 가 저장하면서 이 칸을 지워도 다음에 켤 때 다시 채워짐. 이후 화면에서 끄거나 비운 값은 유지(jig_rev=1)
            k2.jig_mode = "on"
            k2.jig_full_word = k2.jig_full_word or K2_ST2_ADDR["jig_full_word"]
            k2.jig_state_word = k2.jig_state_word or K2_ST2_ADDR["jig_state_word"]
            k2.jig_rev = 1
        if k2.station == "ST2" and int(getattr(k2, "jig_rev", 0) or 0) < 2 and k2.job_req == K2_ST2_ADDR["job_req"]:
            # 2026-12-17 17:05 한 번만 (Dan): 래더 ST2_GW 가 D1050 을 오류 상세 코드(알람 10000+D1050)로 읽음
            # → 오류 코드 D1050, 지그 상태 D1051 로 옮기고, 오류 D1078. 이미 다른 주소를 넣었으면 그대로
            if k2.jig_state_word in ("", "D1050"):
                k2.jig_state_word = K2_ST2_ADDR["jig_state_word"]
            k2.job_reason_code = k2.job_reason_code or K2_ST2_ADDR["job_reason_code"]
            k2.job_error = k2.job_error or K2_ST2_ADDR["job_error"]
            k2.jig_rev = 2
        if k2.station == "ST2" and int(getattr(k2, "jig_rev", 0) or 0) < 3 and k2.job_req == K2_ST2_ADDR["job_req"]:
            # 2026-12-17 18:42 한 번만: JOB 제한시간 (PLC D222 120 s 보다 먼저 Studio 가 4001 ROBOT_TIMEOUT 으로 답하게).
            # 비어 있거나 0 인 것만 채움, 이후 화면에서 바꾼 값은 그대로
            t = dict(k2.job_timeouts_ms or {})
            for code, ms in ST2_JOB_TIMEOUTS_MS.items():
                if not int(t.get(code, 0) or 0):
                    t[code] = ms
            k2.job_timeouts_ms = t
            k2.jig_rev = 3
        if k2.station == "ST2" and int(getattr(k2, "jig_rev", 0) or 0) < 5 and k2.job_req == K2_ST2_ADDR["job_req"]:
            # 2026-12-17 19:00 한 번만 (Dan): 라인 초기화(M3105)하면 지그 상태도 처음부터. 비어 있을 때만 채움
            # 19:05 Dan: MAIN 통합 시작(D7000 0→1)에도 → "M3105,D7000"
            if k2.jig_clear_bit in ("", "M3105"):
                k2.jig_clear_bit = K2_ST2_ADDR["jig_clear_bit"]
            k2.jig_rev = 5
        if k2.station == "ST2" and int(getattr(k2, "jig_rev", 0) or 0) < 6 and k2.job_req == K2_ST2_ADDR["job_req"]:
            # 2026-12-21 한 번만 (Dan): DI3(슬라이드 끝)는 공급 확인용 → supply. '멈춤'이던 것만 바꿈, 이후 화면에서 바꾼 값은 그대로
            if k2.slide_end_mode == "stop":
                k2.slide_end_mode = "supply"
            k2.jig_rev = 6
        k2.job_programs = {str(k): str(v or "") for k, v in (k2.job_programs or {}).items()}
        k2.job_timeouts_ms = {str(k): int(v or 0) for k, v in (k2.job_timeouts_ms or {}).items()}
        rc.k2 = k2
    return rc


def proclog_from_dict(d: dict) -> "ProcessLogConfig":
    c = ProcessLogConfig(**_filter(ProcessLogConfig, d or {}))
    devs = []
    for x in c.diag_devices or []:
        dev = str(x.get("device", "")).strip().upper()
        if not dev:
            continue
        devs.append({"name": str(x.get("name") or dev).strip(), "device": dev,
                     "plc": str(x.get("plc") or "").strip().upper(),
                     "level": x.get("level") if x.get("level") in ("INFO", "WARNING", "ALARM", "FAULT") else "WARNING",
                     "code": int(x.get("code") or 0), "desc": str(x.get("desc") or ""),
                     "when": "zero" if x.get("when") == "zero" else "nonzero"})
    c.diag_devices = devs
    c.hmi_base = str(c.hmi_base or "D7000").strip().upper()
    c.step_device = str(c.step_device or "").strip().upper()
    c.step_plc = str(c.step_plc or "").strip().upper()
    c.hmi_plc = str(c.hmi_plc or "").strip().upper()
    sm = {}
    for x in c.step_map or []:
        try:
            code = int(x.get("code"))
        except (TypeError, ValueError):
            continue
        if 0 <= code <= 32767 and (str(x.get("name") or "").strip() or code == 0):
            sm[code] = str(x.get("name") or "").strip()
    c.step_map = [{"code": k, "name": v} for k, v in sorted(sm.items())]
    c.station = c.station if c.station in ("ST1", "ST2", "ST3") else "ST2"
    return c


def norm_plc_name(n) -> str:
    import re
    n = re.sub(r"[^A-Z0-9_]", "_", str(n or "").strip().upper())[:16]
    return ("P" + n) if n and not n[0].isalpha() else n


def plcs_from_list(lst, primary_name="ST_PLC") -> list:
    """추가 PLC 목록 정리: 이름 대문자·중복/기본 PLC 이름 겹침 제거, 기본 '읽기만'"""
    out, seen = [], {norm_plc_name(primary_name) or "ST_PLC"}
    for x in lst or []:
        x = dict(x) if isinstance(x, dict) else dict(vars(x))
        n = norm_plc_name(x.get("name"))
        if not n or n in seen:
            continue
        seen.add(n)
        x["name"] = n
        x.setdefault("allow_write", False)
        c = PlcConfig(**_filter(PlcConfig, x))
        c.port = int(c.port or 0)
        out.append(c)
    return out


def _filter(cls, d: dict) -> dict:
    keys = cls.__dataclass_fields__.keys()
    return {k: v for k, v in (d or {}).items() if k in keys}


def default_settings() -> AppSettings:
    robots = []
    for i, rid in enumerate(ROBOT_IDS):
        rc = RobotConfig(rid=rid, name=f"Robot {i+1}", enabled=(i == 0),
                         ip=f"192.168.3.{4 + i}")
        rc.signals = [
            SignalRule(name="START", source="robot_di", address=str(8), action="run"),
            SignalRule(name="STOP", source="robot_di", address=str(9), action="stop"),
            SignalRule(name="HOME", source="robot_di", address=str(10), action="home"),
        ]
        rc.k2 = default_k2(rid)
        robots.append(rc)
    return AppSettings(robots=robots)


class SettingsStore:
    """thread-safe load/save"""

    def __init__(self, path: str = SETTINGS_PATH):
        self.path = path
        self._lock = threading.RLock()
        # --sim 실행 시 원래 simulation 값 {rid: bool}. 파일에는 이 값을 저장한다
        # (--sim 으로 한 번 켰다고 다음 일반 실행까지 가상 로봇으로 남지 않게)
        self.sim_override = {}
        self.on_write = None                     # settings.json 을 쓸 때마다 호출 (프로젝트 프로필 동기화)
        self.data = self.load()

    def load(self) -> AppSettings:
        if not os.path.exists(self.path):
            s = default_settings()
            self._write(s)
            return s
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            robots = [_robot_from_dict(r) for r in migrate_robot_slots(raw.get("robots", []))]
            # 항상 R1~R3 슬롯 유지
            have = {r.rid for r in robots}
            for i, rid in enumerate(ROBOT_IDS):
                if rid not in have:
                    robots.append(RobotConfig(rid=rid, name=f"Robot {i+1}", enabled=False,
                                              k2=default_k2(rid)))
            robots.sort(key=lambda r: ROBOT_IDS.index(r.rid) if r.rid in ROBOT_IDS else 99)
            robots = robots[:MAX_ROBOTS]
            plc = PlcConfig(**_filter(PlcConfig, raw.get("plc", {})))
            plc.allow_write = True
            return AppSettings(robots=robots, plc=plc, plcs=plcs_from_list(raw.get("plcs", []), plc.name),
                               signal_router_enabled=bool(raw.get("signal_router_enabled", False)),
                               proclog=proclog_from_dict(raw.get("proclog", {})))
        except Exception as e:
            print(f"[settings] 읽기 실패, 기본값 사용: {e}")
            return default_settings()

    def _write(self, s: AppSettings):
        tmp = self.path + ".tmp"
        d = asdict(s)
        for r in d.get("robots", []):
            if r.get("rid") in self.sim_override:
                r["simulation"] = self.sim_override[r["rid"]]
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        safe_replace(tmp, self.path)
        if self.on_write:
            try:
                self.on_write(d)
            except Exception as e:
                print(f"[settings] 프로젝트 프로필 저장 실패: {e}")

    def save(self):
        with self._lock:
            self._write(self.data)

    def robot(self, rid: str) -> Optional[RobotConfig]:
        for r in self.data.robots:
            if r.rid == rid:
                return r
        return None

    def as_dict(self) -> dict:
        with self._lock:
            return asdict(self.data)

    def update_robot(self, rid: str, d: dict):
        with self._lock:
            new = _robot_from_dict({**d, "rid": rid})
            if rid in self.sim_override and not new.simulation:
                self.sim_override.pop(rid)   # 화면에서 시뮬레이션을 직접 끄면 그 값을 저장
            for i, r in enumerate(self.data.robots):
                if r.rid == rid:
                    self.data.robots[i] = new
            self._write(self.data)
            return new

    def replace_all(self, raw: dict):
        """프로젝트 프로필 전환: settings 통째로 교체 (R1~R3 슬롯 유지)"""
        with self._lock:
            robots = {r.get("rid"): _robot_from_dict(r) for r in migrate_robot_slots(raw.get("robots", []))}
            for i, rc in enumerate(self.data.robots):
                if rc.rid in robots:
                    self.data.robots[i] = robots[rc.rid]
            self.data.plc = PlcConfig(**_filter(PlcConfig, raw.get("plc", {})))
            self.data.plc.allow_write = True
            self.data.plcs = plcs_from_list(raw.get("plcs", []), self.data.plc.name)
            self.data.signal_router_enabled = bool(raw.get("signal_router_enabled", False))
            if "proclog" in raw:
                self.data.proclog = proclog_from_dict(raw.get("proclog", {}))
            self._write(self.data)

    def update_proclog(self, d: dict):
        with self._lock:
            self.data.proclog = proclog_from_dict(d)
            self._write(self.data)
            return self.data.proclog

    def update_plcs(self, lst: list):
        with self._lock:
            self.data.plcs = plcs_from_list(lst, self.data.plc.name)
            self._write(self.data)
            return self.data.plcs

    def update_plc(self, d: dict, router_enabled: Optional[bool] = None):
        with self._lock:
            d = {**d, "name": norm_plc_name(d.get("name") or self.data.plc.name) or "ST_PLC"}
            self.data.plc = PlcConfig(**_filter(PlcConfig, d))
            self.data.plc.allow_write = True
            if router_enabled is not None:
                self.data.signal_router_enabled = bool(router_enabled)
            self._write(self.data)
