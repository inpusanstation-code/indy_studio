"""
K2 JOB 핸드셰이크 (PLC ↔ Gateway ↔ Robot)
=========================================
K2 Interface Contract v1.4 `plc_signals.job_request` 와 프로토콜 v2.9 12절을 로봇별로 구현한다.

    PLC → 이 앱   : JOB_REQ, JOB_RESET, CYCLE_ID, JOB_CODE
    이 앱 → PLC   : JOB_READY, JOB_BUSY, JOB_DONE, JOB_ERROR, JOB_REASON_CODE,
                    ECHO_CYCLE_ID, ECHO_JOB_CODE  (+ 선택: ROBOT_CLEAR, HEARTBEAT)

정상 흐름 (JOB에는 별도 ACK 없음)
    READY=1 → PLC가 CYCLE_ID·JOB_CODE를 쓰고 JOB_REQ=1
    → 이 앱이 Echo 기록, READY=0, BUSY=1, JOB_CODE에 매핑된 프로그램 실행
    → 완료: BUSY=0, DONE=1 (Echo 유지)
    → PLC가 같은 키의 DONE 소비 후 JOB_REQ=0
    → DONE=0, READY=1

오류 (자동 재시도 없음, Contract: Robot ERROR는 Gateway/Robot이 자동 Retry 하지 않는다)
    ERROR=1, REASON=코드 를 유지 → PLC가 JOB_REQ=0 으로 내리고 JOB_RESET 상승 → 해제 후 READY 복귀

주소가 빈칸인 신호는 쓰지도 읽지도 않는다 (ST2 래더: ERROR/REASON/RESET/HEARTBEAT 아직 없음).
JOB_RESET 이 없으면 오류는 PLC 가 JOB_REQ 를 내리는 것(현장 리셋)으로 해제한다.

CHECK 채널 (check_enabled, ST2 Camera 1 중간 검사, ST2_Gateway_규칙_Python.md §4)
    VSN_READY=1 → PLC가 CYCLE_ID·CHECK_ID·ATTEMPT_NO 쓰고 VSN_REQ=1
    → READY=0, 판정 (manual: 화면에서 PASS/NG/ERROR 선택, vision: 카메라, pass/ng: 시험용 자동)
    → Echo 3개 + RESULT + DONE=1 (연속 주소면 한 번에 일괄 쓰기)
    → PLC ACK=1, REQ=0 → DONE=0 → PLC ACK=0 → Echo·RESULT 0, READY=1

JOB_DONE 은 JOB 하나의 완료다. ST 공정 완료(ST_DONE / B안 OBSERVED)는 PLC가 판단한다.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Dict, List, Optional

from core.config import K2_JOB_NAMES, K2_STATION_JOBS
from core.log import LOG
from core.robot import NEED_RECOVER
from program import pyfile

# Contract v1.4 reason_codes 중 JOB 경계에서 쓰는 것
R_NONE = 0
R_PLC_COMM = 3001          # PLC_COMM_ERROR
R_ROBOT_COMM = 3002        # ROBOT_COMM_ERROR
R_GATEWAY = 3004           # GATEWAY_ERROR
R_PATH_SCHEMA = 3005       # PATH_SCHEMA_ERROR
R_PATH_RANGE = 3006        # PATH_OUT_OF_RANGE
R_ROBOT_TIMEOUT = 4001     # ROBOT_TIMEOUT
R_ROBOT_COLLISION = 4002   # ROBOT_COLLISION
R_ROBOT_SAFETY = 4003      # ROBOT_SAFETY_ERROR
R_ROBOT_SDK = 4004         # ROBOT_SDK_ERROR
R_INVALID_SEQ = 5001       # INVALID_SEQUENCE
R_RECIPE = 5002            # RECIPE_NOT_FOUND
R_PATH_NOT_READY = 5003    # PATH_NOT_READY
R_DUPLICATE = 3011         # DUPLICATE_REQUEST: 이미 완료한 JOB 과 같은 요청
R_SLIDE_END = 4101         # SLIDE_END_NOT_DETECTED: 슬라이드 끝 센서 미감지 (재시도 뒤에도)

# 공급 확인(slide_end_mode=supply, 2026-12-21 Dan)
SUPPLY_WAIT_S = 6.0        # 슬라이드 끝 센서 기다림. 실측: 거의 바로, 가장 늦은 것 약 4초
SUPPLY_RETRY_NEED_S = 66   # 다시 집기 → 센서 → 투입 → HOME 에 필요한 시간. JOB 제한시간이 이만큼 안 남았으면 다시 집지 않음
SUPPLY_MAX_PRODUCTS = 2    # 이만큼 연속으로 공급 실패면 슬라이드 막힘으로 보고 오류 4101

REASON_NAMES = {
    0: "NONE", 3001: "PLC_COMM_ERROR", 3002: "ROBOT_COMM_ERROR", 3004: "GATEWAY_ERROR",
    3005: "PATH_SCHEMA_ERROR", 3011: "DUPLICATE_REQUEST", 3006: "PATH_OUT_OF_RANGE", 4001: "ROBOT_TIMEOUT",
    4002: "ROBOT_COLLISION", 4003: "ROBOT_SAFETY_ERROR", 4004: "ROBOT_SDK_ERROR",
    5001: "INVALID_SEQUENCE", 5002: "RECIPE_NOT_FOUND", 5003: "PATH_NOT_READY",
    4101: "SLIDE_END_NOT_DETECTED"}

HEARTBEAT_S = 1.0
_DEV_RE = re.compile(r"^([A-Z]+)([0-9A-F]+)$")
_HEX_DEVICES = ("X", "Y", "B", "W", "SB", "SW", "DX", "DY")
# 공정 로그(logs/events)에 ms 시각으로 남길 출력 신호 (MAIN 과 시각 대조용, 2026-12-16)
TIMELINE_OUT = ("job_ready", "job_busy", "job_done", "job_error", "vsn_ready", "vsn_done", "vsn_result")
BIT_OUT = ("job_ready", "job_busy", "job_done", "job_error", "robot_clear", "heartbeat")
WORD_OUT = ("job_reason_code", "echo_job_code")
REQUIRED = ("job_req", "cycle_id", "job_code", "job_ready", "job_busy",
            "job_done", "echo_cycle_id", "echo_job_code")
OPTIONAL = ("job_reset", "job_error", "job_reason_code", "robot_clear", "heartbeat", "job_pause", "pack_color_word",
            "jig_full_word", "jig_state_word")
PACK_COLORS = {1: ("WHITE", "흰색"), 2: ("BLACK", "검정"), 3: ("BLUE", "파랑")}   # 제품 색 (파워팩·덮개)
# 색마다 순서가 따로인 JOB. K2 표 연결이 비었거나 이 접두의 파일일 때만 색으로 고름 (201 이 JOB201_OLD_FULL 이면 그대로)
COLOR_JOBS = {"200": ("JOB200_PACK_", "파워팩 사전조립"), "201": ("JOB201_TANK_INSERT_", "탱크 투입"),
              "202": ("JOB202_COVER_", "덮개"), "203": ("JOB203_REWORK_", "재작업")}
CHECK_REQUIRED = ("vsn_req", "vsn_cycle_id", "vsn_check_id", "vsn_attempt", "vsn_ack",
                  "vsn_ready", "vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id",
                  "vsn_echo_attempt", "vsn_result")
CHECK_OPTIONAL = ("vsn_recovery_seq",)
CHECK_OUT_BLOCK = ("vsn_ready", "vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id",
                   "vsn_echo_attempt", "vsn_result")
CHECK_MODES = ("manual", "vision", "pass", "ng")
# 도착 검사 CHECK_ID: ST1→ST2 인수 뒤 X100 자리에서 하는 검사 (PLC30 래더 D213=3, 12-15 15:52 FTP 읽음).
# 이때는 ST2 부품을 아직 안 넣었으므로 ST1 조립 네모만 봐서 PASS(1) / 조립불량 NG(4). 그 밖의 CHECK_ID 는 전체 판정
ARRIVAL_CHECK_IDS = (3,)

# 2026-12-17 색별 지그 3개 (래더 담당 요청): 지그마다 상태를 기억해 '지그 full' 을 PLC 에 주고,
# JOB 200 = 빈 지그 하나를 골라 조립, JOB 201·203 = 탱크 색 지그에 팩 있으면 투입, 없으면 그 색 조립 → 투입 (JOB 하나 안에서)
JIG_EMPTY, JIG_FULL, JIG_CHECK, JIG_BUILD, JIG_USE = "empty", "full", "check", "build", "use"
JIG_NAMES = {JIG_EMPTY: "빔", JIG_FULL: "팩 있음", JIG_CHECK: "확인 필요", JIG_BUILD: "조립 중", JIG_USE: "꺼내는 중"}
JIG_ORDER = (1, 2, 3)          # JOB 200 이 빈 지그를 고르는 순서: 흰 → 검정 → 파랑
TANK_COLOR_MAX_AGE_S = 600     # CYCLE_ID 0 일 때 도착 검사 탱크 색을 믿는 시간
RESULT_NAMES = {0: "NONE", 1: "PASS", 2: "NG", 3: "ERROR", 4: "ASM_NG"}   # 4 조립불량 NG (ST1 조립불량, 공정 밖 배출)


def offset_device(dev: str, k: int) -> str:
    """D200 + 1 → D201 / W1F + 1 → W20 (X·Y·B·W 는 16진)"""
    m = _DEV_RE.match(dev.strip().upper())
    if not m:
        raise ValueError(f"디바이스 형식 오류: {dev}")
    pre, num = m.group(1), m.group(2)
    if pre in _HEX_DEVICES:
        return f"{pre}{int(num, 16) + k:X}"
    return f"{pre}{int(num) + k}"


def check_config(k2, rid: str = "") -> List[str]:
    """주소 누락·중복(쓰기 주체 충돌) 검사. 오류 메시지 목록 (빈 목록 = 정상)"""
    errs = []
    for key in REQUIRED:
        if not getattr(k2, key, "").strip():
            errs.append(f"{key} 주소 없음")
    if k2.station not in K2_STATION_JOBS:
        errs.append(f"station '{k2.station}' 은 ST1/ST2/ST3 중 하나여야 함")
    if k2.cycle_id_words not in (1, 2):
        errs.append("cycle_id_words 는 1 또는 2")
    used = {}
    n = max(1, int(k2.cycle_id_words or 1))
    keys = REQUIRED + OPTIONAL
    if getattr(k2, "check_enabled", False):
        for key in CHECK_REQUIRED:
            if not getattr(k2, key, "").strip():
                errs.append(f"{key} 주소 없음 (CHECK 사용 중)")
        if getattr(k2, "check_mode", "manual") not in CHECK_MODES:
            errs.append(f"check_mode 는 {'/'.join(CHECK_MODES)} 중 하나")
        keys = keys + CHECK_REQUIRED + CHECK_OPTIONAL
    for key in keys:
        dev = getattr(k2, key, "").strip().upper()
        if not dev:
            continue
        try:
            devs = [offset_device(dev, i) for i in range(n)] if key in ("cycle_id", "echo_cycle_id") else [dev]
        except ValueError as e:
            errs.append(str(e))
            continue
        for d in devs:
            if d in used:
                errs.append(f"{d} 를 {used[d]} 와 {key} 가 같이 사용")
            used[d] = key
    for code in k2.job_programs:
        if k2.station in K2_STATION_JOBS and code not in K2_STATION_JOBS[k2.station]:
            errs.append(f"JOB {code} 는 {k2.station} 의 JOB 이 아님 (Contract: {K2_STATION_JOBS[k2.station]})")
    return [f"{rid} {e}".strip() for e in errs]


class _Channel:
    """로봇 1대의 JOB 채널 상태"""

    def __init__(self, rid):
        self.rid = rid
        self.state = "OFF"           # OFF | IDLE | BUSY | DONE | ERROR | CONFIG_ERROR
        self.reason = R_NONE
        self.detail = ""
        self.cycle_id = 0
        self.job_code = 0
        self.started = 0.0
        self.prev_req = None         # None = 첫 읽기 전 (시작 시 이미 ON 인 요청은 실행 안 함)
        self.prev_reset = None
        self.out: Dict[str, int] = {}   # 마지막으로 쓴 값 (바뀐 것만 다시 씀)
        self.req = 0
        self.reset = 0
        self.plc_lost_busy = False
        self.pause = 0               # PLC 정지 비트 (job_pause)
        self.pend = False            # 정지 중에 들어온 JOB 요청 → 정지 풀리면 시작
        self.paused_at = 0.0
        self.history: List[dict] = []
        self.chk = _Check()
        self.skip_job = False        # 이번 JOB 을 '했다치고' 처리 중 (로봇 실행 없음)
        self.asm_ng_cycle = None     # 도착 검사에서 조립불량 NG(4)를 보낸 CYCLE_ID → 이 사이클 JOB 막음
        self.skip_at = 0.0
        self.last_done = None        # 마지막으로 실제 완료한 (CYCLE_ID, JOB_CODE). 같은 요청이 또 오면 로봇 다시 안 움직임
        self.jig_job = None          # 지그 방식: 이번 JOB 이 쓰는 지그 {"color": 1~3, "kind": build|insert|build_insert}
        self.chain: List[str] = []   # 이번 JOB 안에서 이어서 돌릴 프로그램 (조립 → 투입)
        self.jig_restored = False    # 켠 뒤 PLC 지그 상태 워드에서 한 번 되살렸는지
        self.park = None             # JOB 200 이 HOME 안 가고 포켓 위에서 끝남 {"color", "t", "q"} (2026-12-18 홈 건너뛰기)
        self.park_home = False       # 포켓 위 대기 → Studio 가 HOME 보내는 중
        self.park_now = False        # 라인 초기화 → 포켓 위 대기 중이면 바로 HOME
        self.drop = ""               # 이번에 시작할 프로그램에서 뺄 HOME: tail(끝 HOME) / head(첫 HOME) / both
        self.sup = None              # 공급 확인: 이번 JOB {"tried", "end", "on_slide"}
        self.sup_miss = None         # 팩을 투입 안 하고 끝낸 제품 {"cycle", "color"} → 비전 PASS 여도 NG, 203 은 새로 안 쌓음
        self.layers = None           # 투입한 파워팩 3단 색 {"cycle", "colors": {engine, trans, cool}} (작업 카메라)
        self.color_bad = None        # 색 조합 NG 를 낸 제품 {"cycle", "why"} → 203 은 로봇 안 움직임 (이미 팩이 들어 있음)
        self.sup_slide = 0           # 슬라이드에 걸려 있을 수 있는 팩 색 (0 = 없음·모름)
        self.sup_count = 0           # 연속 공급 실패 제품 수
        self.chain_drop = ""         # c.chain 다음 프로그램에서 뺄 HOME
        self.pull = None             # 색 혼합 재작업 (2026-12-23 Dan): {"stage": pull|look|drop|back|again|home, "held": (들렸나, 설명)} 섞인 팩 빼기 → 버리기 → 다시 조립·투입

    def snapshot(self):
        return {"state": self.state, "reason": self.reason,
                "reason_name": REASON_NAMES.get(self.reason, str(self.reason)),
                "detail": self.detail, "cycle_id": self.cycle_id, "job_code": self.job_code,
                "job_name": K2_JOB_NAMES.get(str(self.job_code), ""),
                "elapsed_s": round(time.time() - self.started, 1) if self.state == "BUSY" else 0,
                "req": self.req, "reset": self.reset, "pause": self.pause, "out": dict(self.out),
                "history": self.history[-10:], "check": self.chk.snapshot()}


SKIP_BUSY_S = 0.5   # 했다치고 넘어가기: BUSY 를 이만큼 보여 준 뒤 DONE
PARK_WAIT_S = 5.0   # JOB 200 포켓 위 대기: 이 안에 같은 색 201 이 안 오면 Studio 가 HOME 으로
PARK_TOL_DEG = 2.0  # 201 시작 때 로봇이 포켓 위(200 끝 자세)에 있다고 볼 관절 허용 오차


class _Check:
    """CHECK(Camera 1) 채널 상태"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = "OFF"           # OFF | IDLE | JUDGING | POSTED | ACKED | WAIT_REQ_OFF
        self.prev_req = self.prev_ack = None
        self.req = self.ack = 0
        self.cycle_id = self.check_id = self.attempt = self.recovery = 0
        self.result = 0
        self.pending = 0             # 화면에서 고른 결과 (manual)
        self.started = 0.0
        self.detail = ""
        self.vis = None              # 이번 검사의 카메라 판정 표식. 검사마다 새 객체라 늦게 온 옛 결과는 버려짐
        self.rec = None              # 이번 검사 기록 (core.vision.CheckRecords): 검사 ID·사진·시각

    def snapshot(self):
        return {"state": self.state, "req": self.req, "ack": self.ack, "cycle_id": self.cycle_id,
                "check_id": self.check_id, "attempt": self.attempt, "result": self.result,
                "result_name": RESULT_NAMES.get(self.result, str(self.result)), "detail": self.detail,
                "elapsed_s": round(time.time() - self.started, 1) if self.state == "JUDGING" else 0}


class K2JobGateway:
    def __init__(self, manager):
        self.m = manager
        self.ch: Dict[str, _Channel] = {rid: _Channel(rid) for rid in manager.robots}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._hb = 0
        self._hb_t = 0.0
        self._plc_was = False
        self.skip: Dict[str, bool] = {}   # 했다치고 넘어가기 (앱 켜 있는 동안만, 저장 안 함)
        self._jig_lock = threading.Lock()
        self.jig: Dict[str, Dict[int, str]] = self._jig_load()
        self.tank: Dict[str, dict] = {}   # 도착 검사에서 본 탱크 색 {"cycle", "color", "t"}
        for rid, c in self.ch.items():
            c.last_done = self._done_get(rid)
        import queue
        self._evq = queue.Queue()
        self._evt = None

    def set_skip(self, rid, on: bool) -> tuple:
        if rid not in self.ch:
            return False, f"{rid} 없음"
        on = bool(on)
        if self.skip.get(rid, False) != on:
            self.skip[rid] = on
            if on:
                LOG.warn("K2", f"{rid} JOB 했다치고 넘어가기 켬 - JOB 요청이 오면 로봇을 움직이지 않고 바로 DONE 을 보냅니다")
            else:
                LOG.info("K2", f"{rid} JOB 했다치고 넘어가기 끔 - 다시 실제 로봇으로 JOB 실행")
        return True, f"{rid} 했다치고 넘어가기 {'켬' if on else '끔'}"

    # ------------------------------------------------------------ 시작/정지
    def _on(self, rid) -> bool:
        """이 PC에서 제어하는 로봇이고 K2 사용 체크됨"""
        r = self.m.robots[rid]
        return bool(r.cfg.enabled and r.cfg.k2.enabled and not getattr(r.cfg, "shared", False))   # ST3 JOB 은 팀 Gateway 몫

    def any_enabled(self) -> bool:
        return any(self._on(rid) for rid in self.m.robots)

    def refresh(self):
        """설정이 바뀐 뒤 호출. 사용하는 로봇이 하나라도 있으면 감시 시작"""
        if self.any_enabled():
            self.start()
        else:
            self.stop()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        for c in self.ch.values():
            c.prev_req = c.prev_reset = None
            c.out.clear()
            c.chk.reset()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        LOG.info("K2", "JOB 핸드셰이크 감시 시작")
        try:
            from core.trigger_check import find_overlaps
            for w in find_overlaps(self.m):
                LOG.warn("K2", "겹침 경고: " + w)
        except Exception as e:
            LOG.error("K2", f"겹침 검사 오류: {e}")

    def stop(self):
        if self._thread and self._thread.is_alive():
            self._stop.set()
            self._thread.join(timeout=2)
            LOG.info("K2", "JOB 핸드셰이크 감시 정지")
        for c in self.ch.values():
            c.state = "OFF"
            c.chk.reset()

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def status(self) -> dict:
        return {"running": self.running,
                "channels": {rid: {**c.snapshot(), "enabled": self._on(rid),
                                   "controlled": bool(self.m.robots[rid].cfg.enabled),
                                   "station": self.m.robots[rid].cfg.k2.station,
                                   "skip": bool(self.skip.get(rid, False)),
                                   "jig_mode": self._jig_on(self.m.robots[rid].cfg.k2),
                                   "jig": {PACK_COLORS[v][0]: self._jig_of(rid, v) for v in JIG_ORDER},
                                   "jig_full": self._jig_full(rid),
                                   "tank": self.tank.get(rid)}
                             for rid, c in self.ch.items()}}

    # ------------------------------------------------------------ 루프
    def _loop(self):
        while not self._stop.is_set():
            poll = max(20, int(self.m.settings.data.plc.poll_ms)) / 1000.0
            plc = self.m.plc
            try:
                plc.maybe_reconnect()
            except Exception:
                pass
            if time.time() - self._hb_t >= HEARTBEAT_S:
                self._hb_t = time.time()
                self._hb ^= 1
            for rid, c in self.ch.items():
                try:
                    self._step(rid, c)
                except Exception as e:
                    LOG.error("K2", f"{rid} 처리 오류: {e}")
            self._stop.wait(poll)
        # 정지 시 READY 내려서 PLC가 새 요청을 보내지 않게
        for rid, c in self.ch.items():
            k2 = self.m.robots[rid].cfg.k2
            if self._on(rid) and self._plc(k2).connected:
                self._w(c, k2.job_ready, 0, force=True)
                if k2.check_enabled:
                    self._w(c, k2.vsn_ready, 0, force=True)

    def _step(self, rid, c: _Channel):
        k2 = self.m.robots[rid].cfg.k2
        robot = self.m.robots[rid]
        runner = self.m.runners[rid]
        if not self._on(rid):
            if c.state not in ("OFF",):
                if c.state == "BUSY":
                    runner.stop()
                if k2.job_ready in c.out and self._plc(k2).connected:   # 이 앱이 올렸던 READY 만 내림
                    self._w(c, k2.job_ready, 0, force=True)
                if k2.vsn_ready and k2.vsn_ready in c.out and self._plc(k2).connected:
                    self._w(c, k2.vsn_ready, 0, force=True)
                c.state = "OFF"
                c.out.clear()
                c.chk.reset()
            return
        if c.state == "OFF":
            errs = check_config(k2, rid)
            if errs:
                if c.detail != errs[0]:
                    LOG.error("K2", f"{rid} 설정 오류: {'; '.join(errs)}")
                c.state, c.detail = "CONFIG_ERROR", errs[0]
                return
            c.state, c.reason, c.detail = "IDLE", R_NONE, ""
            c.prev_req = c.prev_reset = None
            c.out.clear()
        if c.state == "CONFIG_ERROR":
            if not check_config(k2, rid):
                c.state = "OFF"
            return

        plc = self._plc(k2)
        if plc.connected and not getattr(c, "plc_was", False):   # (재)연결 → 출력 전부 다시 쓰기, 남은 요청은 엣지 대기
            c.out.clear()
            c.prev_req = c.prev_reset = None
            c.chk.reset()
        c.plc_was = plc.connected
        if not plc.connected:
            if c.state == "BUSY":   # Contract gateway_restart: 진행 중 요청 무효, PLC 재동기 필요
                runner.stop()
                self._to_error(c, R_PLC_COMM, "JOB 실행 중 PLC 통신 끊김 → 로봇 정지")
            return

        if not c.jig_restored:                     # 지그 상태 워드를 처음 쓰기 전에 PLC 에 남은 값으로 되살림
            c.jig_restored = True
            self._jig_restore(c, k2, plc)
        c.req = 1 if plc.read(k2.job_req) else 0
        c.reset = (1 if plc.read(k2.job_reset) else 0) if k2.job_reset else 0
        c.pause = (1 if plc.read(k2.job_pause) else 0) if getattr(k2, "job_pause", "") else 0
        first = c.prev_req is None
        req_rise = (c.prev_req == 0 and c.req == 1)
        reset_rise = (c.prev_reset == 0 and c.reset == 1)
        req_fall = (c.prev_req == 1 and c.req == 0)
        c.prev_req, c.prev_reset = c.req, c.reset
        if req_rise:
            self._ev(c, "JOB_REQ_ON", "PLC JOB_REQ=1",
                     {"cycle_id_plc": self._read_cycle(k2), "job_code_plc": plc.read(k2.job_code) & 0xFFFF})
        elif req_fall:
            self._ev(c, "JOB_REQ_OFF", "PLC JOB_REQ=0")

        if first and c.req == 1 and c.state == "IDLE":
            # 앱 시작/재연결 때 이미 켜져 있던 요청: 바로 실행하지 않음.
            # DONE=1 이 남아 있고 Echo 가 지금 요청 키와 같으면 이전 작업 완료로 보고 DONE 유지 (ST2 규칙 §7-3)
            cyc, code = self._read_cycle(k2), plc.read(k2.job_code) & 0xFFFF
            if (plc.read(k2.job_done) == 1 and plc.read(k2.echo_cycle_id) & 0xFFFF == cyc & 0xFFFF
                    and plc.read(k2.echo_job_code) & 0xFFFF == code):
                c.cycle_id, c.job_code, c.state = cyc, code, "DONE"
                self._log(c, "DONE", f"시작 시 JOB {code} 완료(DONE) 유지 - PLC 소비 대기")
            else:
                how = "JOB_RESET" if k2.job_reset else "현장 리셋(REQ OFF)"
                self._to_error(c, R_GATEWAY, f"시작 시 JOB_REQ 가 이미 ON - 실행 안 함, PLC 에서 {how} 후 다시 요청")

        # ---------------- 상태별 처리
        if c.state == "BUSY" and c.skip_job:
            if reset_rise:
                self._log(c, "RESET", "BUSY 중 JOB_RESET (했다치고)")
                c.skip_job = False
                self._clear(c)
            elif c.req == 0:
                c.skip_job = False
                self._to_error(c, R_INVALID_SEQ, "DONE 전에 JOB_REQ 가 내려감 (했다치고)")
            elif time.time() - c.skip_at >= SKIP_BUSY_S:
                c.skip_job = False
                c.state = "DONE"
                self._log(c, "DONE", f"JOB {c.job_code} 했다치고 완료 - 로봇 실행 안 함")
        elif c.state == "BUSY":
            if reset_rise:
                runner.stop()
                self._log(c, "RESET", "BUSY 중 JOB_RESET → 로봇 정지")
                self._jig_abort(c)
                self._clear(c)
            elif c.req == 0:
                runner.stop()
                self._to_error(c, R_INVALID_SEQ, "DONE 전에 JOB_REQ 가 내려감 → 로봇 정지")
            else:
                self._pause_step(c, runner)
                if not runner.paused:
                    self._check_busy(c, k2, robot, runner)
        elif c.state == "DONE":
            if c.req == 0:
                self._log(c, "CONSUMED", "PLC가 DONE 소비 (REQ OFF)")
                c.state = "IDLE"
                if k2.echo_clear_on_idle:
                    self._w(c, k2.job_done, 0)          # DONE 먼저 내리고 Echo 0
                    self._write_cycle(c, k2, 0)
                    self._w(c, k2.echo_job_code, 0)
        elif c.state == "ERROR":
            if c.req == 0 and (reset_rise or not k2.job_reset):
                why = "JOB_RESET" if k2.job_reset else "PLC 가 REQ OFF (JOB_RESET 주소 없음)"
                self._log(c, "RESET", f"오류 해제 - {why} ({c.reason} {REASON_NAMES.get(c.reason, '')})")
                self._clear(c)
                if k2.echo_clear_on_idle:
                    self._write_cycle(c, k2, 0)
                    self._w(c, k2.echo_job_code, 0)
        elif c.state == "IDLE":
            if reset_rise:
                c.reason, c.detail = R_NONE, ""
            if req_rise and c.pause:
                c.pend = True
                self._log(c, "WAIT", "정지 중에 JOB 요청 → 정지가 풀리면 시작")
            elif req_rise and c.park_home and runner.running:
                c.pend = True
                self._log(c, "WAIT", "포켓 위 대기 → HOME 가는 중에 JOB 요청 → HOME 도착하면 시작")
            elif (req_rise or (c.pend and c.req == 1)) and not c.pause and not (c.park_home and runner.running):
                c.pend = False
                self._start_job(c, k2, robot, runner)
            if c.req == 0:
                c.pend = False

        self._write_outputs(c, k2, robot, runner)
        if k2.check_enabled:
            self._check_step(c, k2, plc)

    # ------------------------------------------------------------ CHECK (Camera 1)
    def check_result(self, rid, result) -> tuple:
        """화면에서 고른 검사 결과 (1 PASS, 2 NG, 3 ERROR, 4 조립불량 NG). 판정 대기(JUDGING) 중일 때만 받음"""
        c = self.ch.get(rid)
        if c is None:
            return False, f"{rid} 없음"
        result = int(result)
        if result not in RESULT_NAMES or result == 0:
            return False, "결과는 1 PASS / 2 NG / 3 ERROR / 4 조립불량 NG"
        if c.chk.state != "JUDGING":
            return False, f"검사 요청 대기 중이 아님 (상태 {c.chk.state})"
        c.chk.pending = result
        return True, f"CHECK 결과 {RESULT_NAMES[result]} 게시"

    def _check_step(self, c, k2, plc):
        h = c.chk
        h.req = 1 if plc.read(k2.vsn_req) else 0
        h.ack = 1 if plc.read(k2.vsn_ack) else 0
        first = h.prev_req is None
        rise = h.prev_req == 0 and h.req == 1
        if h.prev_req is not None and h.prev_req != h.req:
            self._ev(c, "VSN_REQ_ON" if h.req else "VSN_REQ_OFF", f"PLC VSN_REQ={h.req}")
        if getattr(h, "prev_ack", None) is not None and h.prev_ack != h.ack:
            self._ev(c, "VSN_ACK_ON" if h.ack else "VSN_ACK_OFF", f"PLC VSN_ACK={h.ack}")
        h.prev_req, h.prev_ack = h.req, h.ack
        if h.state == "OFF":
            h.state = "IDLE"
        if first and h.req == 1:
            # 시작 시 이미 켜진 검사 요청: 실행 안 함. DONE·Echo 가 남아 있으면 이전 결과 게시로 봄
            cyc = plc.read(k2.vsn_cycle_id) & 0xFFFF
            if plc.read(k2.vsn_done) == 1 and plc.read(k2.vsn_echo_cycle_id) & 0xFFFF == cyc:
                h.state, h.cycle_id, h.result = "POSTED", cyc, plc.read(k2.vsn_result) & 0xFFFF
                self._clog(c, "POSTED", f"시작 시 CHECK 결과 {RESULT_NAMES.get(h.result, h.result)} 남아 있음 - ACK 대기")
            else:
                h.state = "WAIT_REQ_OFF"
                self._clog(c, "WAIT", "시작 시 VSN_REQ 가 이미 ON - 실행 안 함, PLC 리셋 후 다시 요청", err=True)
        if h.state == "IDLE":
            if rise:
                h.cycle_id = plc.read(k2.vsn_cycle_id) & 0xFFFF
                h.check_id = plc.read(k2.vsn_check_id) & 0xFFFF
                h.attempt = plc.read(k2.vsn_attempt) & 0xFFFF
                h.recovery = (plc.read(k2.vsn_recovery_seq) & 0xFFFF) if k2.vsn_recovery_seq else 0
                h.state, h.started, h.pending, h.result = "JUDGING", time.time(), 0, 0
                h.vis = None
                h.detail = {"manual": "화면에서 PASS/NG 선택", "vision": "카메라 판정 중"}.get(
                    k2.check_mode, f"시험용 자동 {k2.check_mode.upper()}")
                if c.last_done is not None:          # 검사가 끼면 다음 단계 → 같은 JOB 다시 요청(재작업 등)은 새 작업
                    self._done_set(c, None)
                self._w(c, k2.vsn_ready, 0)               # READY=0 먼저 (기록 파일 쓰는 동안 PLC 가 READY=1 을 보지 않게)
                h.rec = self._check_rec_open(c, k2)
                self._clog(c, "REQ", f"CHECK {h.check_id} / CYCLE_ID {h.cycle_id} / ATTEMPT {h.attempt}"
                                     f"{' / RECOVERY ' + str(h.recovery) if h.recovery else ''}"
                                     f"{' / 검사 ID ' + h.rec['id'] if h.rec else ''}")
            else:
                self._w(c, k2.vsn_ready, 1 if h.req == 0 and h.ack == 0 else 0)
            return
        if h.state == "JUDGING":
            if h.req == 0:
                self._clog(c, "ABORT", "결과 게시 전에 VSN_REQ 가 내려감 (PLC 리셋) → 검사 취소", err=True)
                self._check_rec_mark(h, "aborted")
                return self._check_idle(c, k2)
            if k2.check_mode == "pass":
                h.pending = 1
            elif k2.check_mode == "ng":
                h.pending = 2
            elif k2.check_mode == "vision" and h.vis is None and not h.pending:
                h.vis = object()
                threading.Thread(target=self._vision_judge, args=(c, h.vis), daemon=True).start()
            if h.pending:
                h.result = h.pending
                if h.check_id in ARRIVAL_CHECK_IDS:
                    c.sup_miss = c.layers = c.color_bad = None   # 새 제품
                elif h.result == 1 and self._sup_missed(c, h.cycle_id):
                    h.result = 2
                    h.detail = f"파워팩 투입 안 한 제품 → NG (판정은 PASS 였음: {h.detail})"
                    self._clog(c, "SUPPLY", h.detail, err=True)
                if h.check_id in ARRIVAL_CHECK_IDS:     # 도착 검사 결과로 이 사이클 JOB 막기/풀기
                    c.asm_ng_cycle = h.cycle_id if h.result == 4 else None
                    t = self.tank.get(c.rid)
                    if t and t.get("cycle") == h.cycle_id:
                        t["pass"] = h.result == 1          # 홈 건너뛰기는 도착 검사 PASS 인 탱크만 (2026-12-18 Dan)
                    if h.result == 4:
                        self._clog(c, "BLOCK", f"도착 검사 조립불량 NG → CYCLE_ID {h.cycle_id} 의 JOB 201·202·203 은 로봇 작업 안 함")
                self._post_check(c, k2, plc)
                self._check_rec_mark(h, "posted", result=h.result, result_name=RESULT_NAMES[h.result], detail=h.detail)
                h.state, h.detail = "POSTED", ""
                self._clog(c, "DONE", f"CHECK 결과 {RESULT_NAMES[h.result]} 게시 ({time.time() - h.started:.1f}s)")
            return
        if h.state == "POSTED":
            if h.ack == 1:
                self._w(c, k2.vsn_done, 0)
                self._check_rec_mark(h, "acked")
                h.state = "ACKED"
                self._clog(c, "ACK", "PLC 가 결과 받음 (ACK=1) → DONE=0")
            elif h.req == 0:          # ACK 없이 REQ 만 내려감 = PLC 리셋
                self._clog(c, "ABORT", "ACK 없이 VSN_REQ 가 내려감 (PLC 리셋) → 결과 지움", err=True)
                self._check_idle(c, k2)
            return
        if h.state == "ACKED":
            if h.ack == 0 and h.req == 0:
                self._check_idle(c, k2)
                self._clog(c, "IDLE", "ACK=0 → Echo·RESULT 0, READY=1")
            return
        if h.state == "WAIT_REQ_OFF":
            self._w(c, k2.vsn_ready, 0)
            if h.req == 0 and h.ack == 0:
                self._check_idle(c, k2)

    def _vision_judge(self, c, token):
        """카메라 판정 (별도 스레드). PASS·NG·조립불량 NG, 그리고 제품이 안 멈추면 ERROR 게시. 그 밖의 판정 불가는 사람이 고를 때까지 기다림"""
        h = c.chk
        arrival = h.check_id in ARRIVAL_CHECK_IDS
        k2, cyc, found = self.m.robots[c.rid].cfg.k2, h.cycle_id, {}

        def verdict(r):
            """카메라 판정 직후 (사진·화면·기록에 남기 전): NG 로 바꿀 이유, 없으면 "" """
            bad = self._color_check(c, k2, r)
            if bad and not int(getattr(k2, "color_ng", 1) or 0):   # 12/22 Dan: 섞여도 PASS 로 보내는 설정 - 기록만
                self._clog(c, "COLOR", f"{bad} → 설정이 'PASS로 보냄'이라 NG 안 냄", err=True)
                found["color_pass"] = bad
                bad = ""
            elif bad:
                found["color"] = bad
            elif r["result"] == 1 and self._same_cycle(c.color_bad, cyc):
                bad = c.color_bad["why"] + " (앞 검사)"
            elif r["result"] == 1 and self._sup_missed(c, cyc):
                bad = "파워팩 투입 안 한 제품"
            return bad
        src = f"CHECK {h.check_id}" + (" 도착" if arrival else "")
        try:
            r = self.m.vision.judge(src, asm_only=arrival, record=h.rec, **({} if arrival else {"verdict": verdict}))
        except TypeError:                                  # record·verdict 를 모르는 판정기 (시험용 가짜 등)
            r = self.m.vision.judge(src, asm_only=arrival)
        mode = self.m.robots[c.rid].cfg.k2.check_mode      # 판정 중에 설정이 바뀌었을 수 있음
        if h.vis is not token or h.state != "JUDGING" or h.pending or mode != "vision":
            return                                         # 취소됐거나, 사람이 먼저 골랐거나, 수동으로 바꿈
        if arrival:
            self._remember_tank(c, h.cycle_id, r.get("color_code"))
        if not arrival and not r.get("checked"):           # verdict 를 모르는 판정기
            bad = verdict(r)
            if bad:
                r = {**r, "result": 2, "text": "NG", "msg": bad + (f" · {r['msg']}" if r["result"] == 2 else "")}
        if found.get("color"):
            c.color_bad = {"cycle": h.cycle_id, "why": found["color"]}
        if r["result"] in (1, 2, 4):
            h.detail = r["msg"]
            h.pending = r["result"]
            self._clog(c, "VISION", f"카메라 판정 {r['text']} - {r['msg']}")
        elif r.get("moving"):
            h.detail = r["msg"]
            h.pending = 3
            self._clog(c, "VISION", f"판정 안 함 → ERROR - {r['msg']}", err=True)
        else:
            h.detail = f"카메라 판정 불가: {r['msg']} → 화면에서 PASS/NG 선택"
            self._clog(c, "VISION", h.detail, err=True)

    def _post_check(self, c, k2, plc):
        h = c.chk
        vals = [0, 1, h.cycle_id, h.check_id, h.attempt, h.result]
        devs = [getattr(k2, k) for k in CHECK_OUT_BLOCK]
        try:
            contiguous = all(devs[i] == offset_device(devs[0], i) for i in range(len(devs)))
        except ValueError:
            contiguous = False
        if contiguous and hasattr(plc, "write_block") and plc.write_block(devs[0], vals):
            c.out.update(dict(zip(devs, vals)))
            self._ev(c, "K2_OUT", f"CHECK 결과 일괄 쓰기 DONE=1 RESULT={h.result}",
                     {"signal": "vsn_done+result", "dev": devs[0], "vals": vals})
            return
        for d, v in list(zip(devs, vals))[2:] + [(devs[0], 0), (devs[1], 1)]:   # Echo·RESULT 먼저, DONE 나중
            self._w(c, d, v)

    def _check_idle(self, c, k2):
        h = c.chk
        h.state, h.pending, h.detail, h.vis = "IDLE", 0, "", None   # 먼저 IDLE: READY=1 을 본 뒤엔 화면 결과 버튼이 늘 거부되게
        for key in ("vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id", "vsn_echo_attempt", "vsn_result"):
            self._w(c, getattr(k2, key), 0)
        self._w(c, k2.vsn_ready, 1)

    def _clog(self, c, ev, msg, err=False):
        self._log(c, "CHECK " + ev, "CHECK: " + msg, err=err)

    # ------------------------------------------------------------ JOB 시작/감시
    def _robot_ready(self, robot, runner) -> (bool, int, str):
        if not robot.connected:
            return False, R_ROBOT_COMM, "로봇 미연결"
        if robot.motion_block_reason():          # 컨트롤러 시뮬레이션 모드: 움직인 척 DONE 보내면 안 됨
            return False, R_ROBOT_SAFETY, "컨트롤러가 Indy 시뮬레이션 모드 - 실기 미동작"
        op = robot.op_state()
        if op in NEED_RECOVER or op == -1:
            return False, R_ROBOT_SAFETY, f"로봇 상태 {op} - Recover/HOME 필요"
        if runner.running or robot.owner:
            return False, R_INVALID_SEQ, f"로봇이 다른 동작 중 ({robot.owner or 'program'})"
        return True, R_NONE, ""

    def _read_cycle(self, k2) -> int:
        plc = self._plc(k2)
        lo = plc.read(k2.cycle_id) & 0xFFFF
        if int(k2.cycle_id_words) == 2:
            hi = plc.read(offset_device(k2.cycle_id, 1)) & 0xFFFF
            return (hi << 16) | lo
        return lo

    def _write_cycle(self, c, k2, value: int):
        self._w(c, k2.echo_cycle_id, value & 0xFFFF)
        if int(k2.cycle_id_words) == 2:
            self._w(c, offset_device(k2.echo_cycle_id, 1), (value >> 16) & 0xFFFF)

    def _start_job(self, c, k2, robot, runner):
        c.cycle_id = self._read_cycle(k2)
        c.job_code = self._plc(k2).read(k2.job_code) & 0xFFFF
        code = str(c.job_code)
        c.slide_retried, c.pack_color = False, ""
        # Echo 는 요청을 받은 즉시 기록 (오류 응답도 어느 요청에 대한 것인지 PLC가 확인 가능)
        self._write_cycle(c, k2, c.cycle_id)
        self._w(c, k2.echo_job_code, c.job_code)
        self._log(c, "REQ", f"JOB {code} {K2_JOB_NAMES.get(code, '?')} / CYCLE_ID {c.cycle_id}")
        if code not in K2_STATION_JOBS.get(k2.station, []):
            return self._to_error(c, R_INVALID_SEQ, f"{k2.station} 에 없는 JOB_CODE {code}")
        dup = str(getattr(k2, "dup_job_mode", "done") or "done")
        if dup != "run" and c.cycle_id and c.last_done == (c.cycle_id, c.job_code):
            if dup == "error":
                return self._to_error(c, R_DUPLICATE, f"이미 완료한 JOB {code} / CYCLE_ID {c.cycle_id} 요청이 다시 옴 - 로봇 다시 안 움직임")
            c.state, c.reason, c.detail = "DONE", R_NONE, "이미 완료한 JOB (다시 실행 안 함)"
            self._log(c, "DUP", f"이미 완료한 JOB {code} / CYCLE_ID {c.cycle_id} 요청이 다시 옴 → 로봇 다시 안 움직이고 앞 완료를 DONE 으로 다시 알림")
            return
        if (int(getattr(k2, "asm_ng_block", 1) or 0) and code != "200" and c.asm_ng_cycle is not None
                and (c.asm_ng_cycle == c.cycle_id or 0 in (c.asm_ng_cycle, c.cycle_id))):
            # CYCLE_ID 0(래더가 아직 번호를 안 줌)이면 번호로 못 가르므로, 다음 도착 검사 전까지 막음
            # 했다치고(가짜 완료)도 하지 않음: 오류로 답해 PLC·MAIN 이 알게
            return self._to_error(c, R_INVALID_SEQ, f"조립불량 NG(4) 판정 사이클 {c.cycle_id} - JOB {code} 로봇 작업 안 함 "
                                                    "(도착 검사에서 조립불량. 래더가 이 제품은 건너뛰어야 함)")
        c.pull = None
        if code == "203" and self._same_cycle(c.color_bad, c.cycle_id):
            why = self._pull_ready(c, k2)
            if not why and not self.skip.get(c.rid, False):
                return self._pull_start(c, k2, robot, runner)
            # 색 조합 NG: 탱크에 팩이 이미 들어 있어 다시 넣으면 부딪힘 → 로봇 안 움직이고 DONE, 재검사도 NG → 래더가 NG 보류
            c.state, c.reason, c.detail = "DONE", R_NONE, "색 조합 NG - 재작업 안 함 (팩이 이미 들어 있음)"
            self._log(c, "COLOR", f"JOB 203: {c.color_bad['why']} → 팩이 이미 들어 있어 로봇 안 움직이고 DONE, 재검사에서 다시 NG"
                      + (f" ({why})" if why else ""))
            return
        if self.skip.get(c.rid, False):
            c.state, c.started, c.reason, c.detail = "BUSY", time.time(), R_NONE, "했다치고 넘어가기 (로봇 실행 안 함)"
            c.skip_job, c.skip_at = True, time.time()
            self._log(c, "SKIP", f"JOB {code} 했다치고 넘어가기 - 로봇 실행 없이 {SKIP_BUSY_S}s 뒤 DONE")
            return
        self._start_prog(c, k2, robot, runner, code)

    def _start_prog(self, c, k2, robot, runner, code, keep_start=False):
        """JOB 의 순서 파일을 골라 시작 (색 혼합 재작업은 섞인 팩을 버린 뒤 여기로 이어 옴: keep_start = 제한시간은 처음부터 셈)"""
        t0 = c.started
        c.jig_job, c.chain, c.drop, c.chain_drop = None, [], "", ""
        c.sup = {"tried": False, "end": False, "prog": ""} if self._sup_on(k2) and code in ("201", "203") else None
        prog = self._renamed((k2.job_programs or {}).get(code, "")) or self._default_program(k2, code)
        if self._jig_on(k2) and code in ("200", "201", "203"):
            prog, err = self._jig_program(c, k2)
            if err:
                return self._to_error(c, R_RECIPE, err)
            if not prog:                                   # 빈 지그 없음: 로봇 안 움직이고 DONE
                c.state, c.reason, c.detail = "DONE", R_NONE, "빈 지그 없음 (조립 안 함)"
                self._log(c, "JIG", "JOB 200: 조립할 것 없음 → 로봇 안 움직이고 DONE")
                return
        elif code in COLOR_JOBS and (not prog or prog.startswith("IndyProg_SEQ_" + COLOR_JOBS[code][0])):  # 색에 맞는 순서
            prog, err = self._pack_program(c, k2, prog)
            if err:
                return self._to_error(c, R_RECIPE, err)
        if not prog:
            return self._to_error(c, R_RECIPE, f"JOB {code} 에 연결된 프로그램 없음 (settings.json k2.job_programs)")
        ok, reason, msg = self._robot_ready(robot, runner)
        if not ok:
            c.jig_job, c.chain = None, []
            return self._to_error(c, reason, msg)
        if keep_start:                                      # 색 혼합 재작업: NG_DROP 위에서 HOME 안 거치고 바로 지그로 (약 4초). 안 되면 HOME 거쳐서
            ok, msg = self._run(c, prog, {"": "head", "tail": "both"}.get(c.drop, c.drop))
            if not ok:
                self._log(c, "COLOR", f"NG_DROP 에서 바로 못 감 ({msg}) → HOME 거쳐서", err=True)
                ok, msg = self._run(c, prog, {"head": "", "both": "tail"}.get(c.drop, c.drop))
        else:
            ok, msg = self._run(c, prog, c.drop)
        c.park = None                                       # 포켓 위 대기는 이 JOB 이 이어받음 (또는 HOME 부터 시작)
        if not ok:
            c.jig_job, c.chain = None, []
            return self._to_error(c, _reason_from_start(msg), msg)
        if c.jig_job:                                       # 로봇이 움직이기 시작한 뒤에만 지그 상태를 바꿈
            j = c.jig_job
            self._jig_set(c.rid, j["color"], JIG_USE if j["kind"] in ("insert", "resupply") else JIG_BUILD)
        c.state, c.started, c.reason, c.detail = "BUSY", (t0 if keep_start else time.time()), R_NONE, prog
        tmo = int((k2.job_timeouts_ms or {}).get(code, 0) or 0)
        if tmo <= 0:
            LOG.warn("K2", f"{c.rid} JOB {code} 제한시간 미설정 (Contract TBD) - 실측 후 job_timeouts_ms 에 입력")

    # 2026-12-15 움직임 순서 이름을 동작이 보이게 바꿈 (옛 파일 이름 → 새 파일 이름). 예전 설정이 남아 있어도 새 파일로 돌게
    RENAMED = {"IndyProg_SEQ_ST2_JOB201.py": "IndyProg_SEQ_JOB201_OLD_FULL.py",
               "IndyProg_SEQ_ST2_JOB202.py": "IndyProg_SEQ_JOB202_COVER_WHITE.py",
               "IndyProg_SEQ_JOB202_COVER.py": "IndyProg_SEQ_JOB202_COVER_WHITE.py",
               "IndyProg_SEQ_ST2_JOB200.py": "IndyProg_SEQ_JOB200_PACK_WHITE.py",
               "IndyProg_SEQ_JOB200_PACK_ASSEMBLY.py": "IndyProg_SEQ_JOB200_PACK_WHITE.py",
               "IndyProg_SEQ_ST2_JOB201_INSERT.py": "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py",
               "IndyProg_SEQ_JOB201_TANK_INSERT.py": "IndyProg_SEQ_JOB201_TANK_INSERT_WHITE.py"}
    DEFAULT_PROGRAMS = {"200": "IndyProg_SEQ_JOB200_PACK_WHITE.py"}

    def _slide_retry(self, c, err) -> bool:
        """slide_end_mode=retry: JOB 201·203 이 슬라이드 끝 센서(파워팩 도착)를 못 받으면 한 번만 '사전조립+투입'(JOB203_REWORK_<색>) 다시"""
        k2 = self.m.robots[c.rid].cfg.k2
        if (str(getattr(k2, "slide_end_mode", "stop")) != "retry" or str(c.job_code) not in ("201", "203")
                or "SLIDE_END ON 대기 타임아웃" not in err or getattr(c, "slide_retried", False)):
            return False
        c.slide_retried = True
        en = {v[1]: v[0] for v in PACK_COLORS.values()}.get(getattr(c, "pack_color", ""), "WHITE")
        fn = f"IndyProg_SEQ_JOB203_REWORK_{en}.py"
        if not self._prog_exists(fn):
            fn = self._renamed((k2.job_programs or {}).get("203", ""))
        if not fn:
            return False
        self._slide_log(c, f"슬라이드 끝 센서 미감지 → 1회 다시 사전조립+투입 ({fn}): {err}")
        ok, msg = self.m.run_program_file(c.rid, fn, False, source="k2")
        if not ok:
            self._slide_log(c, f"재시도 시작 실패: {msg}")
            return False
        c.detail = f"{fn} (슬라이드 센서 재시도)"
        return True

    def _slide_log(self, c, msg):
        """화면 기록 + logs/slide_end.log 에 한 줄 (나중에 몇 번 있었는지 보려고)"""
        self._log(c, "SLIDE", msg, err=True)
        try:
            from core import config as _cfg
            d = getattr(_cfg, "LOG_DIR", "logs")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "slide_end.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{c.rid}\tJOB {c.job_code}\tCYCLE {c.cycle_id}\t{msg}\n")
        except OSError:
            pass

    def _pack_program(self, c, k2, prog):
        """JOB 200·202: PLC 색 번호(pack_color_word, 0 이면 Studio 기본 pack_color) → IndyProg_SEQ_<JOB 접두><색>.py"""
        code = str(c.job_code)
        pre, what = COLOR_JOBS[code]
        src, v = "Studio 기본", int(getattr(k2, "pack_color", 1) or 1)
        word = str(getattr(k2, "pack_color_word", "") or "").strip()
        w = 0
        if word:
            w = self._plc(k2).read(word) & 0xFFFF
            if w:
                src, v = f"PLC {word}", w
        if not w and code != "200":
            # PLC 색이 없을 때: 포켓에 쌓아 둔 파워팩은 JOB 200 때 고른 색 → 201·202·203 도 그 색 (도중에 기본 색을 바꿔도 안 섞이게)
            lv = self._latch_get(c.rid)
            if lv:
                src, v = "사전조립 때 색", lv
        if v not in PACK_COLORS:
            return "", f"색 번호 {v} ({src}) 잘못됨 - 1 흰색 / 2 검정 / 3 파랑"
        if code == "200":
            self._latch_set(c.rid, v)
        en, ko = PACK_COLORS[v]
        fn = f"IndyProg_SEQ_{pre}{en}.py"
        c.pack_color = ko
        if self._prog_exists(fn):
            self._log(c, "COLOR", f"{what} {ko} ({src}) → {fn}")
            return fn, ""
        if prog and v == 1:
            return prog, ""
        return "", f"{what} {ko} 순서 파일 없음: {fn}"

    def _latch_path(self):
        from core import config as _cfg
        return os.path.join(getattr(_cfg, "LOG_DIR", "logs"), "pack_color_latch.json")

    def _latch_get(self, rid) -> int:
        """마지막 JOB 200 이 쌓은 색 (Studio 를 다시 켜도 남게 파일에)"""
        try:
            with open(self._latch_path(), encoding="utf-8") as f:
                return int((json.load(f) or {}).get(rid, 0) or 0)
        except (OSError, ValueError, TypeError):
            return 0

    def _latch_set(self, rid, v):
        p = self._latch_path()
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f) or {}
            except (OSError, ValueError):
                d = {}
            d[rid] = int(v)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f)
        except OSError:
            pass

    # ------------------------------------------------------------ 색별 지그 3개 (2026-12-17)
    @staticmethod
    def _jig_on(k2) -> bool:
        return str(getattr(k2, "jig_mode", "off") or "off") == "on"

    def _jig_path(self):
        from core import config as _cfg
        return os.path.join(getattr(_cfg, "LOG_DIR", "logs"), "jig_state.json")

    def _jig_load(self) -> Dict[str, Dict[int, str]]:
        """저장된 지그 상태. 처음이면 전부 '빔' (2026-12-17 Dan: 팩 있음은 PLC 사전조립 JOB 200 DONE 으로만 생김).
        조립 중·꺼내는 중에 Studio 가 꺼졌으면 '빔' (200 DONE 을 못 줬으니 조립된 팩으로 안 봄)"""
        d = {}
        try:
            with open(self._jig_path(), encoding="utf-8") as f:
                d = json.load(f) or {}
        except (OSError, ValueError):
            d = {}
        out = {}
        for rid in self.m.robots:
            r = d.get(rid) or {}
            out[rid] = {}
            for v in JIG_ORDER:
                st = r.get(PACK_COLORS[v][0], JIG_EMPTY)
                out[rid][v] = JIG_FULL if st == JIG_FULL else JIG_EMPTY
        return out

    def _jig_save(self):
        p = self._jig_path()
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            d = {rid: {PACK_COLORS[v][0]: st for v, st in m.items()} for rid, m in self.jig.items()}
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(p + ".tmp", p)
        except OSError as e:
            LOG.warn("K2", f"지그 상태 저장 실패: {e}")

    def _jig_of(self, rid, v) -> str:
        return (self.jig.get(rid) or {}).get(v, JIG_CHECK)

    def _jig_set(self, rid, v, st, who="JOB"):
        with self._jig_lock:
            old = self._jig_of(rid, v)
            self.jig.setdefault(rid, {})[v] = st
            self._jig_save()
        if old != st:
            LOG.info("K2", f"{rid} 지그 {PACK_COLORS[v][1]}: {JIG_NAMES.get(old, old)} → {JIG_NAMES.get(st, st)} ({who})")

    def set_jig(self, rid, color, st) -> tuple:
        """화면에서 지그 상태 고침 (실제 지그를 눈으로 보고). color: 1~3 또는 WHITE/BLACK/BLUE"""
        if rid not in self.ch:
            return False, f"{rid} 없음"
        v = {e: k for k, (e, _) in PACK_COLORS.items()}.get(str(color).upper()) or int(color or 0)
        if v not in PACK_COLORS or st not in (JIG_EMPTY, JIG_FULL, JIG_CHECK):
            return False, "색(흰/검정/파랑)이나 상태(empty/full/check)가 잘못됨"
        c = self.ch[rid]
        if c.state == "BUSY" and c.jig_job and c.jig_job["color"] == v:
            return False, f"지그 {PACK_COLORS[v][1]} 은 지금 JOB 이 쓰는 중 - 끝난 뒤 고치세요"
        self._jig_set(rid, v, st, who="화면")
        return True, f"지그 {PACK_COLORS[v][1]} → {JIG_NAMES[st]}"

    def _jig_full(self, rid) -> bool:
        """'지그 full'(D1049) = 지금 사전조립할 것이 없음 → PLC 가 JOB 200 을 안 보냄.
        2026-12-17 18:54 Dan: 사전조립은 Studio 가 색을 보고 그 색 지그에만. 도착 검사에서 본(아직 투입 전) 탱크 색이 있고
        그 색 지그가 비어 있을 때만 0 → 래더가 200 을 보냄. 색을 모르면 1 (200 을 헛되이 계속 받지 않게)"""
        k2 = self.m.robots[rid].cfg.k2

        class _C:
            pass
        c = _C(); c.rid = rid
        want = self._next_tank_color(c, k2)
        return not (want and self._jig_of(rid, want) in (JIG_EMPTY, JIG_CHECK))

    def _jig_bits(self, rid) -> int:
        """상태 워드: bit0~2 팩 있음(흰·검정·파랑), bit4~6 확인 필요, bit8~10 조립·꺼내는 중"""
        b = 0
        for i, v in enumerate(JIG_ORDER):
            st = self._jig_of(rid, v)
            if st == JIG_FULL:
                b |= 1 << i
            elif st == JIG_CHECK:
                b |= 1 << (4 + i)
            elif st in (JIG_BUILD, JIG_USE):
                b |= 1 << (8 + i)
        return b

    def _jig_abort(self, c):
        """JOB 이 도중에 멈춤 → '빔'. 팩 있음은 JOB 200 DONE(또는 201 안 조립 뒤 DONE 전 투입)으로만 생김.
        혹시 지그에 팩이 남아 있어도 다음 201 이 그 색을 다시 조립하기 전에 슬라이드 센서로 걸러짐"""
        j, c.jig_job, c.chain = c.jig_job, None, []
        if j:
            self._jig_set(c.rid, j["color"], JIG_EMPTY, who=f"JOB {c.job_code} 중단")

    def _jig_restore(self, c, k2, plc):
        """Studio 를 다시 켜서 지그 상태를 모를 때(파일 없음·확인 필요): PLC 지그 상태 워드(D1051)에 남은 마지막 값으로 채움.
        Studio 가 늘 쓰던 값이라 PLC 를 끄지 않았으면 그대로 남아 있음. 0 은 'PLC 를 껐다 켜서 지워짐'일 수 있어 안 믿음.
        그래도 모르는 지그는 JOB 201·203 때 집어 보고 슬라이드 센서로 가림 (_jig_program·_jig_probe_fail)"""
        if not self._jig_on(k2) or not getattr(k2, "jig_state_word", ""):
            return
        if not any(self._jig_of(c.rid, v) == JIG_CHECK for v in JIG_ORDER):
            return
        try:
            w = plc.read(k2.jig_state_word) & 0xFFFF
        except Exception:
            return
        if not w:
            return
        for i, v in enumerate(JIG_ORDER):
            if self._jig_of(c.rid, v) != JIG_CHECK:
                continue
            if w & (1 << i):
                self._jig_set(c.rid, v, JIG_FULL, who=f"PLC {k2.jig_state_word}={w} 에서 되살림")
            elif not (w & ((1 << (4 + i)) | (1 << (8 + i)))):
                self._jig_set(c.rid, v, JIG_EMPTY, who=f"PLC {k2.jig_state_word}={w} 에서 되살림")

    def _jig_probe_fail(self, c, err) -> bool:
        """지그에서 집어 투입했는데 슬라이드 끝 센서가 못 봄 = 지그가 비어 있었음(팩 있음으로 알았거나 모름)
        → 빔으로 고치고 같은 JOB 안에서 그 색 조립 → 투입 (슬라이드 센서 방식 stop 이어도 이걸 먼저 함)"""
        j = c.jig_job
        kinds = ("probe",) if c.sup is not None else ("probe", "insert")     # 공급 확인이면 '팩 있음'은 다시 집기로
        if not j or j.get("kind") not in kinds or "SLIDE_END ON 대기 타임아웃" not in err:
            return False
        v = j["color"]
        b = f"IndyProg_SEQ_JOB200_PACK_{PACK_COLORS[v][0]}.py"
        ins = f"IndyProg_SEQ_JOB201_TANK_INSERT_{PACK_COLORS[v][0]}.py"
        if not (self._prog_exists(b) and self._prog_exists(ins)):
            return False
        self._jig_set(c.rid, v, JIG_EMPTY, who="슬라이드 센서: 지그에 팩 없었음")
        ok, msg = self.m.run_program_file(c.rid, b, False, source="k2")
        if not ok:
            self._log(c, "JIG", f"조립 시작 실패: {msg}", err=True)
            return False
        c.jig_job, c.chain, c.detail = {"color": v, "kind": "build_insert"}, [ins], b
        self._jig_set(c.rid, v, JIG_BUILD)
        self._log(c, "JIG", f"지그 {PACK_COLORS[v][1]} 비어 있었음 → 조립 {b} → 투입 {ins}")
        return True

    def _remember_tank(self, c, cycle, tank):
        """선검사에서 기록한 탱크 색을 그대로 JOB 201·203 지그 선택에 사용."""
        v = {"white": 1, "black": 2, "blue": 3}.get(tank, 0)
        if v:
            self.tank[c.rid] = {"cycle": int(cycle), "color": v, "name": PACK_COLORS[v][1], "t": time.time()}
            self._clog(c, "TANK", f"도착 검사 탱크 색: {PACK_COLORS[v][1]} (CYCLE {cycle})")
        else:
            self._clog(c, "TANK", f"도착 검사 탱크 색을 가르지 못함 ({tank})", err=True)

    def _next_tank_color(self, c, k2) -> int:
        """JOB 200 이 따라갈 색: PLC 색 워드(있으면) → 도착 검사에서 본, 아직 투입 안 한 탱크 색. 모르면 0"""
        word = str(getattr(k2, "pack_color_word", "") or "").strip()
        if word:
            try:
                w = self._plc(k2).read(word) & 0xFFFF
            except Exception:
                w = 0
            if w in PACK_COLORS:
                return w
        t = self.tank.get(c.rid)
        # 2026-12-18 Dan: 도착 검사 결과가 PASS 로 게시된 뒤에만 사전조립 색으로 씀 (NG·판정 전이면 D1049 지그 full=1 유지).
        #   색 자체는 검사 기록(meta.json color_code)과 201 투입 색에 그대로 남음
        if (t and t.get("pass") is True and not t.get("used") and time.time() - t["t"] < TANK_COLOR_MAX_AGE_S
                and t["color"] in PACK_COLORS):
            return t["color"]
        return 0

    def _tank_color(self, c, k2) -> tuple:
        """JOB 201·203 이 쓸 색: PLC 색 워드 → 도착 검사에서 본 탱크 색 → Studio 기본 색"""
        word = str(getattr(k2, "pack_color_word", "") or "").strip()
        if word:
            w = self._plc(k2).read(word) & 0xFFFF
            if w:
                return w, f"PLC {word}"
        t = self.tank.get(c.rid)
        if t and (t["cycle"] == c.cycle_id or (0 in (t["cycle"], c.cycle_id) and time.time() - t["t"] < TANK_COLOR_MAX_AGE_S)):
            return t["color"], "도착 검사 탱크 색"
        v = int(getattr(k2, "pack_color", 1) or 1)
        self._log(c, "COLOR", f"탱크 색 모름 (도착 검사 색 없음) → Studio 기본 색 {PACK_COLORS.get(v, ('', v))[1]}", err=True)
        return v, "Studio 기본 (탱크 색 모름)"

    def _jig_program(self, c, k2) -> tuple:
        """지그 방식 JOB 200·201·203 → (첫 프로그램, 오류). 이어서 돌릴 것은 c.chain. JOB 200 에 빈 지그가 없으면 ("", "")"""
        code = str(c.job_code)

        def fn(pre, v):
            f = f"IndyProg_SEQ_{pre}{PACK_COLORS[v][0]}.py"
            return f if self._prog_exists(f) else ""
        if code == "200":
            # 2026-12-17 Dan: 색을 보고 사전조립. 스테이션에 온 탱크 색(PLC 색 워드 → 도착 검사, 아직 투입 전)의 지그가
            # 비어 있으면 그 색부터. 모르거나 그 지그가 차 있으면 비어 있는 첫 지그(흰 → 검정 → 파랑)
            # 색을 모르거나 그 색 지그가 차 있으면 조립 안 하고 바로 DONE (빈 지그를 순서대로 채우지 않음, 18:54 Dan)
            want, why = self._next_tank_color(c, k2), " (도착한 탱크 색)"
            v = want if want and self._jig_of(c.rid, want) in (JIG_EMPTY, JIG_CHECK) else 0
            if not v:
                self._log(c, "JIG", "탱크 색 모름 또는 그 색 지그에 팩 있음 → 사전조립 안 하고 DONE")
                return "", ""
            f = fn("JOB200_PACK_", v)
            if not f:
                return "", f"파워팩 사전조립 {PACK_COLORS[v][1]} 순서 파일 없음"
            c.jig_job, c.pack_color = {"color": v, "kind": "build"}, PACK_COLORS[v][1]
            if self._fast_ok(c, k2, v):
                c.jig_job["fast"], c.drop = True, "tail"
                why += " · 도착 검사 PASS → 끝나고 HOME 안 감"
            self._log(c, "JIG", f"빈 지그 {PACK_COLORS[v][1]}{why} 에 사전조립 → {f}")
            return f, ""
        v, src = self._tank_color(c, k2)
        t = self.tank.get(c.rid)
        if t:
            t["used"] = True          # 이 탱크 색은 투입에 씀 → 다음 200 은 이 색을 따라가지 않음
        if v not in PACK_COLORS:
            return "", f"색 번호 {v} ({src}) 잘못됨 - 1 흰색 / 2 검정 / 3 파랑"
        ko = PACK_COLORS[v][1]
        c.pack_color = ko
        self._latch_set(c.rid, v)                     # JOB 202 덮개도 이 색
        st = self._jig_of(c.rid, v)
        ins = fn("JOB201_TANK_INSERT_", v)
        if not ins:
            return "", f"탱크 투입 {ko} 순서 파일 없음"
        if code == "203" and self._sup_on(k2) and self._sup_missed(c, c.cycle_id):
            # 앞 201 에서 팩이 안 옴: 슬라이드에 걸려 있을 수 있어 새 팩을 쌓지 않고, 늦게 온 팩을 쓰거나 포켓에서 다시 집기만
            c.jig_job = {"color": v, "kind": "resupply", "was": st}
            self._log(c, "SUPPLY", f"재작업 {ko}: 앞에서 공급 안 된 제품 → 새로 안 쌓고 슬라이드 확인·다시 집기 {ins}")
            return ins, ""
        if st == JIG_FULL:
            c.jig_job = {"color": v, "kind": "insert"}
            parked = self._parked_at(c, v)
            if parked:
                c.drop = "head"
            self._log(c, "JIG", f"탱크 {ko} ({src}) · 지그 {ko} 팩 있음 → 바로 투입 {ins}" + (" (포켓 위에서 HOME 안 거치고)" if parked else ""))
            return ins, ""
        if st == JIG_EMPTY:
            b = fn("JOB200_PACK_", v)
            if not b:
                return "", f"파워팩 사전조립 {ko} 순서 파일 없음"
            c.jig_job, c.chain = {"color": v, "kind": "build_insert"}, [ins]
            fast = self._fast_ok(c, k2, v, used_ok=True)
            if fast:
                c.drop, c.chain_drop = "tail", "head"
            self._log(c, "JIG", f"탱크 {ko} ({src}) · 지그 {ko} 비어 있음 → 먼저 조립 {b} → 투입 {ins}" + (" (사이 HOME 안 거침)" if fast else ""))
            return b, ""
        # 확인 필요 (처음 켰을 때·도중에 멈췄을 때): 사람이 누르지 않아도 되게, 지그에서 집어 슬라이드에 놓아 봄 (2026-12-17 Dan)
        #   슬라이드 끝 센서(SLIDE_END)가 팩을 보면 → 그대로 투입 → 지그 빔
        #   못 보면(지그가 비어 있었음) → 같은 JOB 안에서 그 색 조립 → 투입 (_jig_probe_fail)
        c.jig_job = {"color": v, "kind": "probe"}
        self._log(c, "JIG", f"탱크 {ko} ({src}) · 지그 {ko} 상태 모름 → 집어 보고 슬라이드 센서로 확인 {ins}")
        return ins, ""

    def _fast_ok(self, c, k2, v, used_ok=False) -> bool:
        """홈 건너뛰기 조건 (2026-12-18 Dan): 켬 + 도착 검사가 이 색 탱크를 보고 PASS"""
        if not getattr(k2, "fast_pack_insert", False):
            return False
        t = self.tank.get(c.rid)
        return bool(t and t.get("pass") is True and t.get("color") == v and (used_ok or not t.get("used")))

    def _parked_at(self, c, v) -> bool:
        """JOB 200 이 이 색 포켓 위에서 끝났고, 바로(PARK_WAIT_S 안) 왔고, 로봇이 아직 그 자리 → 201 첫 HOME 건너뜀"""
        p = c.park
        if not p or p["color"] != v or time.time() - p["t"] > PARK_WAIT_S or not p["q"]:
            return False
        q = self.m.robots[c.rid].current_q()
        return bool(q) and all(abs(a - b) <= PARK_TOL_DEG for a, b in zip(q, p["q"]))

    def _run(self, c, prog, drop=""):
        """프로그램 실행. drop: tail = 끝 HOME 빼기, head = 첫 HOME 빼기 (그 앞에 움직임이 없을 때만), both"""
        if c.sup is not None:
            c.sup["prog"] = prog
        if not drop and c.sup is None:
            return self.m.run_program_file(c.rid, prog, False, source="k2")
        path = pyfile.resolve_program(prog)
        if not path:
            return False, f"프로그램 파일 없음: {prog}"
        try:
            p = pyfile.load_py(path, self.m.projects.context(c.rid))
        except Exception as e:
            return False, f"로드 실패: {e}"
        cmds = list(p["commands"])
        if c.sup is not None:                               # 공급 확인: 센서 기다림 짧게 (다시 집을 시간을 남김)
            cmds = [{**x, "timeout": min(float(x.get("timeout") or SUPPLY_WAIT_S), SUPPLY_WAIT_S)}
                    if _is_slide_wait(x, True) else x for x in cmds]
        quiet = ("comment", "speed", "wait")
        if drop in ("head", "both"):
            for i, x in enumerate(cmds):
                if x.get("type") == "home":
                    del cmds[i]
                    break
                if x.get("type") not in quiet:
                    break
        if drop in ("tail", "both"):
            for i in range(len(cmds) - 1, -1, -1):
                if cmds[i].get("type") == "home":
                    del cmds[i]
                    break
                if cmds[i].get("type") not in quiet:
                    break
        if not any(x.get("type") in ("movej", "movel", "home", "via") for x in cmds):
            cmds = list(p["commands"])                      # HOME 뿐인 순서는 그대로
        return self.m.run_program(c.rid, p["name"] + (" (HOME 건너뜀)" if len(cmds) < len(p["commands"]) else ""), cmds)

    # ------------------------------------------------------------ 공급 확인 (slide_end_mode=supply, 2026-12-21 Dan)
    #   슬라이드 끝 센서(DI3)는 팩이 투입 위치에 왔는지만 봄. 안 오면 같은 JOB 안에서 한 번 다시 집고, 그래도 없으면
    #   투입 없이 HOME → DONE. 불량 판정은 비전(D1074)만 함. 래더는 그대로
    @staticmethod
    def _sup_on(k2) -> bool:
        return str(getattr(k2, "slide_end_mode", "stop")) == "supply"

    @staticmethod
    def _same_cycle(m, cycle) -> bool:
        return bool(m) and (m["cycle"] == cycle or 0 in (m["cycle"], cycle))

    def _sup_missed(self, c, cycle) -> bool:
        return self._same_cycle(c.sup_miss, cycle)

    # ------------------------------------------------------------ 색 조합 (2026-12-21 Dan)
    def _remember_layers(self, c):
        """투입한 JOB 이 끝남 → 넣기 직전 작업 카메라가 본 세 부품 색을 이 제품 것으로 기억"""
        c.layers = c.color_bad = None
        if c.sup is not None and c.sup["end"]:
            return
        try:
            v = getattr(self.m, "vision2", None)
            col = v.pack_layers(c.started) if v is not None and hasattr(v, "pack_layers") else {}
        except Exception as e:
            col = {}
            LOG.warn("K2", f"{c.rid} 파워팩 색 못 읽음: {e}")
        if col:
            c.layers = {"cycle": c.cycle_id, "colors": col}
        self._log(c, "COLOR", "투입한 파워팩 색: " + (_color_text(col) if col else "못 봄 (검사 카메라의 냉각팩·탱크 색만 비교)"))

    def _color_check(self, c, k2, r) -> str:
        """조립 후 검사: 엔진·변속기·냉각팩·탱크 색이 다르면 이유, 같으면 "". 못 읽은 색(?)은 비교에서 뺌.
        color_ng 설정(NG로 보낼지)과 상관없이 섞였는지만 봄 - 설정은 부르는 쪽(verdict)이 봄"""
        if r.get("result") not in (1, 2) or self._sup_missed(c, c.chk.cycle_id):
            return ""
        cam = r.get("colors") or {}
        seen = dict(c.layers["colors"]) if self._same_cycle(c.layers, c.chk.cycle_id) else {}
        extra = ""
        if r["result"] == 1:                                # NG 면 팩이 없을 수 있어 검사 카메라의 냉각팩 색은 안 믿음
            top = cam.get("cool", "?")
            if seen.get("cool", "?") == "?":
                seen["cool"] = top
            elif top != "?" and top != seen["cool"]:
                # 12/22 Dan: 두 카메라가 냉각팩 색을 다르게 봄 (19:50 검사 카메라가 틀림, 19:58 작업 카메라가 틀림)
                # → 어느 한쪽이라도 다른 색을 봤으면 섞인 것으로 봄 (정상 팩은 12/21~22 기록에서 두 카메라 모두 한 색)
                extra = f" (검사 카메라 냉각팩 {_color_text({'cool': top}).split(' ', 1)[1]})"
        if not any(v != "?" for v in seen.values()) and not extra:
            return ""
        seen["tank"] = cam.get("tank", "?")
        vals = {v for v in seen.values() if v != "?"}
        if extra:
            vals.add(cam["cool"])
        if len(vals) < 2:
            return ""
        return "색 조합 다름: " + _color_text(seen) + extra

    # ------------------------------------------------------------ 색 혼합 재작업 (2026-12-23 Dan)
    #   색 조합 NG 뒤 JOB 203: 섞인 팩을 TANK_PULL 에서 흡착해 50 mm 들고 → 작업 카메라로 들렸는지 확인 → NG_DROP 에 버림
    #   → 평소 203 처럼 그 색 지그로 다시 조립·투입.  k2.color_rework = 1 일 때만 (기본 끔). 래더는 그대로
    #   들린 것을 확인 못 하면: 그 자리에 도로 내려놓고 HOME, 새 팩 안 넣고 DONE → 재검사 NG → 래더가 NG 보류
    #   다시 조립한 뒤 남은 시간이 PULL_INSERT_NEED_S 보다 적으면: 새 팩은 지그에 두고(다음 제품이 씀) HOME, DONE → 재검사 NG
    PULL_VEL = 20.0            # 탱크 안에서 오르내리는 직선 속도 %
    PULL_NEAR_MM = 30.0        # 여기까지는 보통 속도로 내려감
    PULL_CHECK_MM = 50.0       # 들어 올려 확인하는 높이 (넣기 보정 재는 높이와 같음: 학습 사진과 같은 모습)
    PULL_INSERT_NEED_S = 60.0  # 투입에 남아 있어야 하는 시간 (12/21~23 투입 57번: 가운데 53초, 64초 넘은 것 7번). 12/23 Dan: 65 → 60 (64.9초 남아 투입을 안 한 일)

    def _pull_ready(self, c, k2) -> str:
        """재작업을 할 수 있나: "" = 됨, 아니면 이유 (로봇이 움직이기 전에 봄)"""
        if not int(getattr(k2, "color_rework", 0) or 0):
            return "색 혼합 재작업 꺼짐"
        try:
            pt = self.m.projects.context(c.rid)["PT"]
        except Exception as e:
            return f"교시점 못 읽음: {e}"
        for n in ("TANK_PULL", "NG_DROP"):
            if not (pt.get(n) or {}).get("task") or not (pt.get(n) or {}).get("joint"):
                return f"{n} 교시 안 됨"
        return self._pull_cam()

    def _pull_cam(self) -> str:
        v = getattr(self.m, "vision2", None)
        cam = getattr(v, "cam", None)
        return "" if cam is not None and cam.running else "작업 카메라 꺼짐 - 들렸는지 확인 못 함"

    def _pull_cmds(self, c, stage):
        """pull = 빼서 50 mm 들기 / drop = 버리기 (NG_DROP 위에서 끝) / back = 도로 내려놓고 HOME / home = HOME 만"""
        from program.pyfile import ProgramBuilder
        PT = self.m.projects.context(c.rid)["PT"]
        tp = dict(PT["TANK_PULL"])
        if not tp.get("via"):                               # 탱크 자리로 들어가는 길은 TANK_INSERT 와 같게 (경유점 'tank')
            tp["via"] = (PT.get("TANK_INSERT") or {}).get("via") or ""
        tp["vision_guide"] = False
        slow = {"vel": self.PULL_VEL, "acc": self.PULL_VEL}
        p = ProgramBuilder()
        p.speed(vel=60.0, acc=60.0)
        if stage == "pull":
            p.home()
            p.movel(p.approach(tp, 100.0), label="TANK_PULL 진입100")
            p.movel(p.approach(tp, self.PULL_NEAR_MM), label=f"TANK_PULL 위 {self.PULL_NEAR_MM:g}")
            p.movel(tp, label="TANK_PULL", **slow)
            p.vacuum("on")
            p.wait(0.5)
            p.movel(p.approach(tp, self.PULL_CHECK_MM), label=f"TANK_PULL 위 {self.PULL_CHECK_MM:g} (카메라 확인)", **slow)
            return p.commands
        if stage == "home":
            p.home()
            return p.commands
        p._zone = tp["via"]                                 # 지금 탱크 자리 안에 있음
        if stage == "drop":
            p.movel(p.approach(tp, 100.0), label="TANK_PULL 진입100", **slow)
            p.movej(PT["NG_DROP"], dz=100.0, label="NG_DROP 진입100 (관절)")
            p.movel(PT["NG_DROP"], label="NG_DROP")
            p.vacuum("off")
            p.movel(p.approach(PT["NG_DROP"], 100.0), label="NG_DROP 진입100")
            return p.commands                               # HOME 안 감: 바로 이어서 지그로 (_start_prog keep_start)
        else:
            p.movel(tp, label="TANK_PULL (도로 내려놓기)", **slow)
            p.vacuum("off")
            p.wait(0.3)
            p.movel(p.approach(tp, 100.0), label="TANK_PULL 진입100", **slow)
        p.home()
        return p.commands

    def _pull_run(self, c, stage, name) -> bool:
        try:
            ok, msg = self.m.run_program(c.rid, name, self._pull_cmds(c, stage))
        except Exception as e:
            ok, msg = False, f"순서 만들기 실패: {e}"
        if not ok:
            self._to_error(c, _reason_from_start(msg), f"색 혼합 재작업 '{name}' 시작 실패: {msg}")
            return False
        c.pull["stage"], c.detail = stage, name
        return True

    def _pull_mark(self, c, name):
        """재작업 구간 하나가 끝남: 걸린 시간 기록"""
        p, now = c.pull, time.time()
        if p and "times" in p:
            p["times"].append((name, now - p["t"]))
            p["t"] = now

    def _pull_report(self, c, last, end):
        """재작업이 끝나거나 멈출 때 구간별 시간 한 줄: 로그 + logs/rework_time.log (실물 시험 뒤 제한시간 판단용)"""
        if not c.pull or "times" not in c.pull:
            return
        self._pull_mark(c, last)
        ts, c.pull = c.pull["times"], None
        msg = (f"재작업 시간 (CYCLE_ID {c.cycle_id}, {end}): " + " · ".join(f"{n} {t:.1f}" for n, t in ts)
               + f" = {sum(t for _, t in ts):.1f}초")
        self._log(c, "COLOR", msg)
        try:
            from core import config as _cfg
            d = os.path.join(os.path.dirname(_cfg.SETTINGS_PATH), "logs")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "rework_time.log"), "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    def _pull_start(self, c, k2, robot, runner):
        ok, reason, msg = self._robot_ready(robot, runner)
        if not ok:
            return self._to_error(c, reason, msg)
        c.jig_job, c.chain, c.drop, c.chain_drop, c.sup = None, [], "", "", None
        c.pull = {"stage": "", "held": None, "t": time.time(), "times": []}
        if not self._pull_run(c, "pull", "JOB203 섞인 팩 빼기"):
            return
        c.state, c.started, c.reason = "BUSY", time.time(), R_NONE
        self._log(c, "COLOR", f"JOB 203: {c.color_bad['why']} → 섞인 팩 빼기 (TANK_PULL) → 버리기 (NG_DROP) → 다시 조립·투입")

    def _pull_held(self, c):
        """작업 카메라: 흡착 컵에 팩이 매달려 있나 = 팩 아래 모서리가 보임 → (True/False, 설명). 사진은 vision_work/pull_check
        (12/23 확인: 든 사진 80장 모두 0.72 이상, 탱크에 넣은 사진 8장은 0~0.49)"""
        try:
            import json as _json

            import cv2
            from core import vision_seg
            v = self.m.vision2
            time.sleep(0.4)                                 # 흔들림 가라앉기
            f = v.cam.fresh(2, 3.0)
            if f is None:
                return False, "작업 카메라 사진 없음"
            if getattr(v, "seg", None) is None:
                v.seg = vision_seg.SegModel(v.dir)
            r = v.seg.find(f)
            conf = float((r.get("pack") or {}).get("conf", 0) or 0)
            held = conf >= vision_seg.LAYER_CONF
            try:
                d = os.path.join(v.dir, "pull_check")
                os.makedirs(d, exist_ok=True)
                fn = os.path.join(d, time.strftime("%Y%m%d_%H%M%S"))
                cv2.imencode(".jpg", f)[1].tofile(fn + ".jpg")
                with open(fn + ".json", "w", encoding="utf-8") as fp:
                    _json.dump({"cycle": c.cycle_id, "conf": round(conf, 3), "held": held}, fp)
            except Exception:
                pass
            return held, r.get("why") or f"YOLO 팩 {conf:.2f}, 기준 {vision_seg.LAYER_CONF:g}"
        except Exception as e:
            return False, f"확인 오류: {e}"

    def _pull_next(self, c, k2, robot, runner):
        """빼기 단계가 오류 없이 끝날 때마다"""
        p = c.pull
        if p["stage"] == "pull":                            # 사진 확인은 다른 스레드에서 (PLC 신호 읽기를 막지 않게)
            self._pull_mark(c, "빼기")
            p["stage"] = "look"

            def look():
                p["held"] = self._pull_held(c)
            threading.Thread(target=look, daemon=True, name="pull-check").start()
            return
        if p["stage"] == "look":
            if p["held"] is None:
                return
            held, why = p["held"]
            self._pull_mark(c, "들림 확인")
            if held:
                self._log(c, "COLOR", f"팩 들림 확인 ({why}) → 버리기")
                self._pull_run(c, "drop", "JOB203 섞인 팩 버리기")
            else:
                self._log(c, "COLOR", f"팩이 들린 것을 확인 못 함 ({why}) → 도로 내려놓고 HOME, 새 팩 안 넣음", err=True)
                self._pull_run(c, "back", "JOB203 도로 내려놓기")
            return
        if p["stage"] == "drop":
            self._pull_mark(c, "버리기")
            p["stage"] = "again"
            c.color_bad = c.layers = None                   # 뺐음 → 새로 넣은 팩으로 다시 봄
            self._log(c, "COLOR", f"섞인 팩 버림 ({time.time() - c.started:.1f}s) → 그 색 지그로 다시 조립·투입")
            return self._start_prog(c, k2, robot, runner, "203", keep_start=True)
        # back(못 뺌) / home(시간 모자람)
        why = "섞인 팩을 못 빼 새 팩 안 넣음" if p["stage"] == "back" else "시간이 모자라 새 팩은 지그에 두고 안 넣음"
        self._pull_report(c, "도로 내려놓기" if p["stage"] == "back" else "HOME", why)
        c.pull, c.state = None, "DONE"
        self._done_set(c, (c.cycle_id, c.job_code))
        self._log(c, "DONE", f"JOB 203 완료 ({time.time() - c.started:.1f}s) - {why} (재검사 NG → NG 보류)")

    def _pull_late(self, c, k2) -> bool:
        """다시 조립까지 끝남. 투입할 시간이 모자라면 새 팩을 지그에 두고 HOME → True"""
        left = self._sup_left(c, k2)
        if left >= self.PULL_INSERT_NEED_S:
            return False
        j, c.jig_job, c.chain, c.sup = c.jig_job, None, [], None
        if j:
            self._jig_set(c.rid, j["color"], JIG_FULL)
        c.sup_miss = {"cycle": c.cycle_id, "color": (j or {}).get("color", 0)}      # 탱크가 비어 있음 → 비전이 PASS 여도 NG
        self._log(c, "COLOR", f"다시 조립은 끝났지만 제한시간이 {left:.0f}초 남음 (투입에 {self.PULL_INSERT_NEED_S:.0f}초 필요) "
                              "→ 새 팩은 지그에 두고 HOME", err=True)
        self._pull_run(c, "home", "JOB203 시간 모자람 → HOME")
        return True

    def _sup_fail(self, c, k2, robot, err) -> bool:
        """팩이 슬라이드 끝에 안 옴 / 시작할 때 이미 팩이 있음 → 이어 갈 동작을 시작했으면 True"""
        s = c.sup
        if s is None or s["end"]:
            return False
        late = "SLIDE_END OFF 대기 타임아웃" in err           # 시작할 때 이미 슬라이드 끝에 팩이 있음
        if not late and "SLIDE_END ON 대기 타임아웃" not in err:
            return False
        color = (c.jig_job or {}).get("color", 0)
        if late:
            if c.jig_job:                                   # 포켓은 안 건드렸음
                c.jig_job["pocket"] = {"insert": JIG_FULL, "build_insert": JIG_FULL, "resupply": c.jig_job.get("was")}.get(
                    c.jig_job["kind"], JIG_CHECK)
            if color and c.sup_slide == color:
                return self._sup_go(c, robot, "end", "늦게 내려온 같은 색 팩이 슬라이드 끝에 있음 → 그 팩으로 투입")
            return self._sup_finish(c, "슬라이드 끝에 색을 모르는 팩이 남아 있음")
        c.sup_slide = color
        if s["tried"]:
            return self._sup_finish(c, "다시 집어도 팩이 안 옴")
        left = self._sup_left(c, k2)
        if left < SUPPLY_RETRY_NEED_S:
            return self._sup_finish(c, f"팩이 안 옴, 제한시간이 {left:.0f}초 남아 다시 집지 않음")
        s["tried"] = True
        return self._sup_go(c, robot, "pick", "팩이 안 옴 → 포켓에서 한 번 다시 집기")

    @staticmethod
    def _sup_left(c, k2) -> float:
        tmo = int((k2.job_timeouts_ms or {}).get(str(c.job_code), 0) or 0)
        return tmo / 1000.0 - (time.time() - c.started) if tmo > 0 else 1e9

    def _sup_go(self, c, robot, where, why) -> bool:
        """투입 순서의 뒷부분만 실행: pick = 포켓 집기부터, end = 슬라이드 끝 집기부터"""
        path = pyfile.resolve_program(c.sup["prog"])
        try:
            cmds = list(pyfile.load_py(path, self.m.projects.context(c.rid))["commands"])
            tail = _supply_tail(cmds, where, robot)
        except Exception as e:
            return self._sup_finish(c, f"{why} 준비 실패: {e}")
        if not tail:
            return self._sup_finish(c, f"{why} 할 순서를 못 찾음")
        ok, msg = self.m.run_program(c.rid, f"공급 확인 {c.pack_color} ({'다시 집기' if where == 'pick' else '늦게 온 팩'})", tail)
        if not ok:
            return self._sup_finish(c, f"{why} 시작 실패: {msg}")
        self._slide_log(c, why)
        return True

    def _sup_finish(self, c, why) -> bool:
        """투입 없이 HOME. HOME 이 끝나면 _check_busy 가 DONE"""
        c.sup["end"], c.chain = True, []
        self._slide_log(c, f"{why} → 투입 없이 HOME, JOB 완료 (판정은 비전)")
        c.detail = "공급 안 됨 → 투입 없이 HOME"
        ok, msg = self.m.run_program(c.rid, "공급 안 됨 → HOME", [{"type": "home", "label": "공급 안 됨 → HOME"}])
        if not ok:
            self._to_error(c, _reason_from_start(msg), f"공급 안 됨 → HOME 실패: {msg}")
        return True

    def _sup_done(self, c) -> bool:
        """JOB 이 오류 없이 끝남. 투입 안 한 제품 기록. 연속이면 오류로 끝내고 True"""
        if c.sup is None:
            return False
        if not c.sup["end"]:                                # 투입함
            c.sup_miss, c.sup_slide, c.sup_count = None, 0, 0
            return False
        again = self._sup_missed(c, c.cycle_id) and str(c.job_code) == "203"      # 같은 제품의 재작업은 새로 세지 않음
        c.sup_miss = {"cycle": c.cycle_id, "color": (c.jig_job or {}).get("color", 0)}
        c.sup_count += 0 if again else 1
        if c.sup_count >= SUPPLY_MAX_PRODUCTS:
            n, c.sup_count = c.sup_count, 0
            self._slide_log(c, f"{n}개 제품 연속 공급 안 됨 → 슬라이드 막힘으로 보고 멈춤")
            self._to_error(c, R_SLIDE_END, f"파워팩이 {n}개 제품 연속 슬라이드 끝에 안 옴 - 슬라이드 확인")
            return True
        return False

    def _park_watch(self, c, k2, robot, runner):
        """포켓 위 대기: 201 이 PARK_WAIT_S 안에 안 오거나 라인 초기화 → HOME (JOB 사이 IDLE 에서만)"""
        if c.park_home and not runner.running:
            c.park_home = False
            st = runner.state
            self._log(c, "JIG", "포켓 위 대기 → HOME 도착" if not st.get("error") else f"포켓 위 대기 → HOME 실패: {st.get('error')}",
                      err=bool(st.get("error")))
        if not c.park:
            c.park_now = False
            return
        if c.state != "IDLE" or c.req != 0 or runner.running or robot.owner:
            return
        late = time.time() - c.park["t"] > PARK_WAIT_S
        if not (late or c.park_now):
            return
        why = "라인 초기화" if c.park_now else f"{PARK_WAIT_S:.0f}초 안에 투입 JOB 안 옴"
        c.park, c.park_now = None, False
        ok, msg = self.m.run_program(c.rid, "K2 포켓 위 대기 → HOME", [{"type": "home", "label": "포켓 위 대기 → HOME"}])
        c.park_home = bool(ok)
        self._log(c, "JIG", f"{why} → 포켓 위에서 HOME 으로" + ("" if ok else f" 실패: {msg}"), err=not ok)

    def _prog_exists(self, fn) -> bool:
        try:
            d = self.m.projects.program_dir()
        except Exception:
            return False
        return bool(d) and os.path.exists(os.path.join(d, fn))

    def _renamed(self, prog) -> str:
        new = self.RENAMED.get(prog, "")
        return new if new and self._prog_exists(new) else prog

    def _default_program(self, k2, code) -> str:
        """K2 표에 없는 JOB 200(사전조립)은 시퀀스 JOB200_PACK_ASSEMBLY 파일이 있으면 그것 (설정 저장으로 표가 덮여도 돌게)"""
        fn = self.DEFAULT_PROGRAMS.get(code, "")
        return fn if fn and self._prog_exists(fn) else ""

    def _pause_step(self, c, runner):
        """PLC 정지 비트: 켜지면 로봇 감속 정지(일시정지), 꺼지면 이어서 실행. 멈춘 시간은 JOB 제한시간에서 뺌"""
        if c.pause and runner.running and not runner.paused:
            runner.pause()
            c.paused_at = time.time()
            self._log(c, "PAUSE", f"PLC 정지 → JOB {c.job_code} 일시정지 (로봇 감속 정지)")
        elif not c.pause and runner.paused:
            runner.resume()
            if c.paused_at:
                c.started += time.time() - c.paused_at
                c.paused_at = 0.0
            self._log(c, "RESUME", f"정지 풀림 → JOB {c.job_code} 이어서 실행")

    def _check_busy(self, c, k2, robot, runner):
        tmo = int((k2.job_timeouts_ms or {}).get(str(c.job_code), 0) or 0)
        if tmo > 0 and (time.time() - c.started) * 1000 > tmo:
            runner.stop()
            if robot.connected:
                robot.stop()
            return self._to_error(c, R_ROBOT_TIMEOUT, f"JOB {c.job_code} {tmo}ms 초과 → 정지 (자동 재시도 없음)")
        if runner.running:
            return
        st = runner.state
        err = st.get("error", "")
        if not err and st.get("msg") == "완료" and c.pull:
            if c.pull["stage"] != "again":
                return self._pull_next(c, k2, robot, runner)
            if c.chain:
                self._pull_mark(c, "조립")
                if self._pull_late(c, k2):
                    return
        if not err and st.get("msg") == "완료" and c.chain:
            nxt = c.chain.pop(0)                               # 조립 끝 → 같은 JOB 안에서 투입
            if c.jig_job:
                self._jig_set(c.rid, c.jig_job["color"], JIG_USE)
            ok, msg = self._run(c, nxt, c.chain_drop)
            c.chain_drop = ""
            if not ok:
                return self._to_error(c, _reason_from_start(msg), f"조립 뒤 투입 시작 실패: {msg}")
            c.detail = nxt
            self._log(c, "JIG", f"조립 끝 → 이어서 투입 {nxt}")
            return
        if not err and st.get("msg") == "완료":
            if self._sup_done(c):
                return
            if c.jig_job:
                j, c.jig_job = c.jig_job, None
                self._jig_set(c.rid, j["color"], j.get("pocket") or (JIG_FULL if j["kind"] == "build" else JIG_EMPTY))
                if j["kind"] == "build" and j.get("fast"):
                    c.park = {"color": j["color"], "t": time.time(), "q": list(robot.current_q() or [])}
                    self._log(c, "JIG", f"사전조립 {PACK_COLORS[j['color']][1]} 끝 → HOME 안 가고 포켓 위에서 투입 기다림")
            if str(c.job_code) in ("201", "203"):
                self._remember_layers(c)
            self._pull_report(c, "투입", "끝까지 함")
            c.state = "DONE"
            self._done_set(c, (c.cycle_id, c.job_code))
            self._log(c, "DONE", f"JOB {c.job_code} 완료 ({time.time() - c.started:.1f}s)"
                      + (" - 파워팩 투입 안 함" if c.sup and c.sup["end"] else ""))
        elif not err:
            self._to_error(c, R_ROBOT_SAFETY, "프로그램이 외부에서 중단됨 (STOP/E-STOP/HOME)")
        elif self._jig_probe_fail(c, err):
            return
        elif self._sup_fail(c, k2, robot, err):
            return
        elif self._slide_retry(c, err):
            return
        else:
            if getattr(c, "slide_retried", False) and "SLIDE_END ON 대기 타임아웃" in err:
                self._slide_log(c, f"재시도 뒤에도 슬라이드 끝 센서 미감지 → 멈춤 (MAIN 알림: REQ 켜진 채 READY·BUSY·DONE 0): {err}")
                return self._to_error(c, R_SLIDE_END, f"슬라이드 끝 센서 2번 미감지 - {err}")
            if "SLIDE_END ON 대기 타임아웃" in err:
                self._slide_log(c, f"슬라이드 끝 센서 미감지 → 멈춤: {err}")
            self._to_error(c, _reason_from_run(err), err)

    # ------------------------------------------------------------ 상태 전환/출력
    def _to_error(self, c, reason, detail):
        self._pull_report(c, "멈춘 구간", f"오류: {detail}"[:120])
        self._jig_abort(c)
        c.state, c.reason, c.detail = "ERROR", reason, detail
        self._log(c, "ERROR", f"{reason} {REASON_NAMES.get(reason, '')}: {detail}", err=True)

    def _clear(self, c):
        c.state, c.reason, c.detail = "IDLE", R_NONE, ""

    def _log(self, c, ev, msg, err=False):
        c.history.append({"t": time.strftime("%H:%M:%S"), "ev": ev, "msg": msg})
        del c.history[:-50]
        (LOG.error if err else LOG.info)("K2", f"{c.rid} {msg}")

    def _jig_clear_watch(self, c, k2):
        """라인 초기화(ST2 M3105) 0→1 → 지그 전부 빔, 기억한 탱크 색 지움 (2026-12-17 Dan: 시험 때 이전 데이터 안 남게)"""
        # 여러 개면 쉼표로: ST2 "M3105,D7000" = 초기화 또는 시작(MAIN 통합 시작·단독 시작 모두 D7000 0→1)
        bits = [b.strip() for b in str(getattr(k2, "jig_clear_bit", "") or "").split(",") if b.strip()]
        if not bits or not self._jig_on(k2):
            return
        prevs = getattr(c, "jig_clear_prev", None)
        if not isinstance(prevs, dict):
            prevs = c.jig_clear_prev = {}
        bit = ""
        for b in bits:
            try:
                v = 1 if (self._plc(k2).read(b) & 0xFFFF) == 1 else 0
            except Exception:
                continue
            if prevs.get(b) == 0 and v == 1:
                bit = b
            prevs[b] = v
        if bit:
            for x in JIG_ORDER:
                if self._jig_of(c.rid, x) != JIG_EMPTY:
                    self._jig_set(c.rid, x, JIG_EMPTY, who=f"라인 초기화 {bit}")
            self.tank.pop(c.rid, None)
            c.sup_miss, c.sup_slide, c.sup_count = None, 0, 0
            c.layers = c.color_bad = None
            if c.park:
                c.park_now = True
            self._log(c, "JIG", f"라인 초기화({bit}) → 지그 세 개 빔, 탱크 색 잊음")

    def _write_outputs(self, c, k2, robot, runner):
        self._jig_clear_watch(c, k2)
        self._park_watch(c, k2, robot, runner)
        ready = 0
        if c.state == "IDLE" and c.req == 0:
            ready = 1 if (self.skip.get(c.rid, False) or self._robot_ready(robot, runner)[0]) else 0
        if not ready:
            self._w(c, k2.job_ready, 0)            # 요청 받음: READY=0 → BUSY=1 순서
        self._w(c, k2.job_busy, 1 if c.state == "BUSY" else 0)
        self._w(c, k2.job_done, 1 if c.state == "DONE" else 0)
        self._w(c, k2.job_error, 1 if c.state == "ERROR" else 0)
        self._w(c, k2.job_reason_code, c.reason if c.state == "ERROR" else 0)
        if ready:
            self._w(c, k2.job_ready, 1)            # DONE=0·Echo 0 뒤에 READY=1
        if k2.robot_clear:
            self._w(c, k2.robot_clear, 1 if self._robot_clear(k2, robot, runner) else 0)
        if k2.heartbeat:
            self._w(c, k2.heartbeat, self._hb)
        if self._jig_on(k2):
            if getattr(k2, "jig_full_word", ""):
                self._w(c, k2.jig_full_word, 1 if self._jig_full(c.rid) else 0)
            if getattr(k2, "jig_state_word", ""):
                self._w(c, k2.jig_state_word, self._jig_bits(c.rid))

    def _robot_clear(self, k2, robot, runner) -> bool:
        """로봇이 프로그램 없이 HOME 자세에 정지 = 팔레트·이송 구간에서 벗어난 상태로 간주"""
        if not robot.connected or runner.running or robot.owner:
            return False
        q = robot.current_q()
        if not q:
            return False
        return all(abs(a - b) <= float(k2.home_tol_deg) for a, b in zip(q, robot.cfg.home_jpos))

    def _w(self, c, dev, val, force=False):
        if not dev:
            return
        val = int(val)
        if not force and c.out.get(dev) == val:
            return
        k2 = self.m.robots[c.rid].cfg.k2
        if self._plc(k2).write(dev, val):
            c.out[dev] = val
            sig = next((s for s in TIMELINE_OUT if getattr(k2, s, "") == dev), "")
            if sig:
                self._ev(c, "K2_OUT", f"{sig.upper()}={val}", {"signal": sig, "dev": dev, "val": val})

    # ------------------------------------------------------------ ms 시각 기록·완료 기억·검사 기록
    def _ev(self, c, name, msg, detail=None):
        """공정 로그(logs/events/YYYYMMDD.jsonl)에 ms 시각으로 한 줄. MAIN 기록과 시각 대조용.
        시각은 지금 찍고, 파일 쓰기는 따로 도는 스레드가 함 (핸드셰이크 루프를 늦추지 않게)"""
        if getattr(self.m, "plog", None) is None:
            return
        from core.process_log import _now_iso
        self._evq.put((_now_iso(), c.rid, name, f"{c.rid} {msg}", detail, (c.cycle_id, c.job_code)))
        if self._evt is None or not self._evt.is_alive():
            self._evt = threading.Thread(target=self._ev_loop, daemon=True, name="k2-timeline")
            self._evt.start()

    def _ev_loop(self):
        while True:
            ts, rid, name, msg, detail, cj = self._evq.get()
            try:
                self.m.plog.emit("INFO", "k2", "robot", 0, name, msg, rid=rid, detail=detail, ts=ts, cycle_job=cj)
            except Exception:
                pass

    def _done_path(self):
        from core import config as _cfg
        return os.path.join(getattr(_cfg, "LOG_DIR", "logs"), "k2_last_done.json")

    def _done_get(self, rid):
        try:
            with open(self._done_path(), encoding="utf-8") as f:
                v = (json.load(f) or {}).get(rid)
            return (int(v[0]), int(v[1])) if v else None
        except (OSError, ValueError, TypeError, IndexError):
            return None

    def _done_set(self, c, key):
        """마지막 실제 완료 (CYCLE_ID, JOB_CODE). Studio 를 다시 켜도 같은 요청을 새 작업으로 안 보게 파일에도"""
        c.last_done = key
        p = self._done_path()
        try:
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f) or {}
            except (OSError, ValueError):
                d = {}
            d[c.rid] = list(key) if key else None
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(d, f)
        except OSError:
            pass

    def _check_rec_open(self, c, k2):
        h = c.chk
        recs = getattr(getattr(self.m, "vision", None), "checks", None)
        if recs is None:
            return None
        try:
            return recs.open(station=k2.station, rid=c.rid, cycle_id=h.cycle_id, check_id=h.check_id,
                             attempt=h.attempt, recovery=h.recovery, mode=k2.check_mode)
        except Exception as e:
            LOG.warn("K2", f"{c.rid} 검사 기록 만들기 실패: {e}")
            return None

    def _check_rec_mark(self, h, what, **kw):
        recs = getattr(getattr(self.m, "vision", None), "checks", None)
        if recs is None or not h.rec:
            return
        try:
            recs.mark(h.rec, what, **kw)
        except Exception as e:
            LOG.warn("K2", f"검사 기록 쓰기 실패: {e}")

    def _plc(self, k2):
        """이 채널이 핸드셰이크하는 PLC (빈칸 = 기본 PLC)"""
        return self.m.plc.view(getattr(k2, "plc", ""))


def _is_slide_wait(x, state) -> bool:
    return x.get("type") == "wait_di" and x.get("label") == "SLIDE_END" and bool(x.get("state")) == state


def _supply_tail(cmds, where, robot):
    """투입 순서 → 뒷부분. 슬라이드 끝 센서 ON 대기를 기준으로 end = 그 다음부터, pick = 포켓 집기 이동부터.
    pick 은 시작할 때 센서가 이미 켜졌으면(그 사이 내려옴) end 로"""
    i = next((k for k in range(len(cmds) - 1, -1, -1) if _is_slide_wait(cmds[k], True)), None)
    if i is None:
        return []
    speed = [x for x in cmds[:i] if x.get("type") == "speed"][-1:]
    if where == "end" or robot.di(cmds[i]["addr"]):
        return speed + cmds[i + 1:]
    on = next((k for k in range(i - 1, -1, -1) if cmds[k].get("type") == "vacuum" and _vac_on(cmds[k])), None)
    j = None if on is None else next((k for k in range(on - 1, -1, -1) if cmds[k].get("type") == "movej"), None)
    if j is None:
        return []
    return speed + cmds[j:i] + [{**cmds[i], "timeout": SUPPLY_WAIT_S}] + cmds[i + 1:]


def _color_text(col) -> str:
    ko = {"white": "흰", "black": "검정", "blue": "파랑", "?": "모름"}
    names = (("engine", "엔진"), ("trans", "변속기"), ("cool", "냉각팩"), ("tank", "탱크"))
    return " · ".join(f"{n} {ko.get(col[k], col[k])}" for k, n in names if k in col)


def _vac_on(x) -> bool:
    v = x.get("action", x.get("mode", x.get("state")))
    return v is True or str(v).lower() == "on"


def _reason_from_start(msg: str) -> int:
    if "프로그램 파일 없음" in msg:
        return R_RECIPE
    if "로드 실패" in msg:
        return R_PATH_SCHEMA
    if "사전검증 실패" in msg:
        return R_PATH_RANGE
    if "명령이 없습니다" in msg:
        return R_PATH_NOT_READY
    if "미연결" in msg:
        return R_ROBOT_COMM
    if "로봇 상태" in msg:
        return R_ROBOT_SAFETY
    if "실행 중" in msg or "동작 중" in msg:
        return R_INVALID_SEQ
    return R_GATEWAY


def _reason_from_run(err: str) -> int:
    e = err.upper()
    if "COLLISION" in e or "충돌" in err:
        return R_ROBOT_COLLISION
    if "거부" in err:                   # 실행 중 재검증에서 가동범위 위반
        return R_PATH_RANGE
    if "VIOLATE" in e or "이상 상태" in err or "STOP_AND_OFF" in e:
        return R_ROBOT_SAFETY
    if "타임아웃" in err or "TIMEOUT" in e:
        return R_ROBOT_TIMEOUT
    if "미연결" in err or "통신" in err:
        return R_ROBOT_COMM
    return R_ROBOT_SDK
