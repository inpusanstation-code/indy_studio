"""
공정 로그 (Process Event Log)
-----------------------------
문제가 생겼을 때 "어느 장비에서, 언제, 무슨 코드로" 멈췄는지 나중에 바로 찾을 수 있게
로봇·PLC·K2 JOB·프로그램 상태 변화를 이벤트로 남기고, 메인 컨트롤(마스터 PLC/HMI)로 전달한다.

코드 체계는 K2 Interface Contract v1.4 를 따른다
  - level      : INFO / WARNING / ALARM / FAULT   (alarm_levels 0~3)
  - alarm_code : 10xxx VISION, 11xxx ROBOT, 12xxx PLC_SEQUENCE, 13xxx COMM, 14xxx SAFETY ...
  - reason_code: 1xxx NG, 2xxx 검사오류, 3xxx~6xxx 시스템/로봇/시퀀스/안전
  - event_type : line / conveyor / robot / vision / result / alarm / link / recovery
  - 같은 (alarm_code, 장비) 알람이 반복되면 repeat_count 만 올린다 (alarm_policy.duplicate_key)

남기는 곳
  1) logs/events/YYYYMMDD.jsonl   : 이 PC 상세 로그 (한 줄 = 이벤트 1개, ALARM/FAULT 는 당시 상태 스냅샷 포함)
  2) 메인 컨트롤 PLC 의 D 영역     : 현재 상태·활성 알람·최근 이벤트 32워드 (HMI 가 표시) - 기본 꺼짐
  3) 읽기 전용 HTTP (선택)         : 메인 PC 가 /status /events 로 가져감 - 기본 꺼짐

수집 방식: 1개 감시 스레드가 0.25초마다 상태를 보고 '바뀐 것'만 이벤트로 만든다 (기존 제어 코드에 끼어들지 않음).
"""
from __future__ import annotations

import csv
import json
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from typing import Optional

from .log import LOG

LEVELS = {"INFO": 0, "WARNING": 1, "ALARM": 2, "FAULT": 3}
SOURCES = {"app": 0, "robot": 1, "plc": 2, "k2": 3, "program": 4, "link": 5, "diag": 6, "operator": 7}
STATION_IDS = {"BUFFER": 0, "ST1": 1, "ST2": 2, "ST3": 3}

# Contract reason_codes → (alarm_code, alarm 이름, level)
REASON_ALARM = {
    2001: (10001, "CAMERA_ERROR", "WARNING"), 2004: (10004, "VISION_TIMEOUT", "WARNING"),
    3001: (13001, "PLC_LINK_DOWN", "FAULT"), 3002: (13002, "ROBOT_LINK_DOWN", "FAULT"),
    3004: (13003, "GATEWAY_INTERNAL_ERROR", "FAULT"), 3007: (13010, "PROTOCOL_VERSION_MISMATCH", "ALARM"),
    3011: (13016, "DUPLICATE_REQUEST", "ALARM"), 3012: (13017, "MESSAGE_SCHEMA_ERROR", "ALARM"),
    4001: (11001, "ROBOT_TIMEOUT", "FAULT"), 4002: (11002, "ROBOT_COLLISION", "FAULT"),
    4003: (11003, "ROBOT_SAFETY_ERROR", "FAULT"), 4004: (11004, "ROBOT_SDK_ERROR", "ALARM"),
    5001: (12001, "INVALID_SEQUENCE", "ALARM"), 5002: (12002, "RECIPE_NOT_FOUND", "ALARM"),
    6001: (14001, "E_STOP", "FAULT"), 6002: (14002, "INTERLOCK_ERROR", "FAULT"),
}
# Indy op_state → (reason, alarm_code, 이름)
OP_FAULT = {8: (4002, 11002, "ROBOT_COLLISION"), 2: (4003, 11003, "ROBOT_SAFETY_ERROR"),
            15: (4003, 11003, "ROBOT_SAFETY_ERROR"), 9: (6001, 14001, "E_STOP")}

HMI_WORDS = 32
HMI_LAYOUT = [   # (오프셋, 이름, 설명) - 화면·문서에 그대로 보여 줌
    (0, "HEARTBEAT", "1초마다 +1 (0~32767). 멈추면 Studio 꺼짐/통신 끊김"),
    (1, "STATION", "1=ST1 2=ST2 3=ST3"),
    (2, "STATE", "0 꺼짐 1 대기 2 동작중 3 경고 4 알람 5 고장"),
    (3, "ALARM_CODE", "가장 높은 활성 알람 코드 (Contract 1xxxx), 없으면 0"),
    (4, "ALARM_LEVEL", "0 INFO 1 WARNING 2 ALARM 3 FAULT"),
    (5, "REASON_CODE", "그 알람의 사유 코드 (Contract 1000~6999)"),
    (6, "ALARM_COUNT", "활성 알람 개수"),
    (7, "EVENT_SEQ", "이벤트가 날 때마다 +1 (HMI 가 새 이벤트 감지)"),
    (8, "EV_CODE", "최근 이벤트 코드"),
    (9, "EV_LEVEL", "최근 이벤트 레벨 0~3"),
    (10, "EV_SOURCE", "1 로봇 2 PLC 3 K2 JOB 4 프로그램 5 통신 6 PLC진단 7 작업자"),
    (11, "EV_YEAR", "최근 이벤트 시각 (년)"), (12, "EV_MONTH", "월"), (13, "EV_DAY", "일"),
    (14, "EV_HOUR", "시"), (15, "EV_MIN", "분"), (16, "EV_SEC", "초"),
    (17, "CYCLE_ID", "마지막 K2 CYCLE_ID"),
    (18, "JOB_CODE", "진행 중/마지막 JOB 코드 (201, 202 …)"),
    (19, "ROBOT_OP", "Indy op_state (5 IDLE, 6 MOVING, 8 COLLISION …), 미연결 -1"),
    (20, "LINKS", "bit0 로봇 연결, bit1 ST PLC 연결, bit2 프로그램 실행 중"),
    (21, "PLC_ERR", "ST PLC 자기진단 코드 SD0 (0=정상)"),
    (22, "PROCESS_STEP", "ST PLC 가 게시한 현재 공정 번호 (2000~2999). 못 읽으면 -1"),
    (23, "EV_NAME", "최근 이벤트 이름 ASCII 18자 (23~31, 워드당 2자, 하위 바이트 먼저)"),
]


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def ascii_words(text: str, n: int) -> list:
    b = (text or "").encode("ascii", "replace")[: n * 2].ljust(n * 2, b"\0")
    return [b[i] | (b[i + 1] << 8) for i in range(0, n * 2, 2)]


def word_device_ok(dev: str) -> bool:
    from plc.mc_link import device_kind
    try:
        return device_kind(dev) == "word"
    except ValueError:
        return False


def offset_device(dev: str, off: int) -> str:
    """D7000 + 5 → D7005 (W/B 는 16진)"""
    import re
    m = re.match(r"^([A-Z]+)([0-9A-F]+)$", dev.strip().upper())
    pre, num = m.group(1), m.group(2)
    if pre in ("W", "B", "SW", "SB", "X", "Y"):
        return f"{pre}{int(num, 16) + off:X}"
    return f"{pre}{int(num) + off}"


class ProcessLog:
    def __init__(self, manager, root: str):
        self.m = manager
        self.dir = os.path.join(root, "events")
        os.makedirs(self.dir, exist_ok=True)
        self._lock = threading.RLock()
        self._buf = deque(maxlen=3000)
        self.seq = 0
        self.active = {}                 # (alarm_code, device) → event dict (+repeat_count, first_ts, last_seen_ts)
        self.last = None
        self._prev = {}                  # 변화 감지용 이전 값
        self._diag_vals = {}
        self._diag_t = 0.0
        self._stop = threading.Event()
        self._hmi = None                 # 메인 컨트롤 PLC 링크 (따로 연결)
        self._hmi_hb = 0
        self.hmi_state = {"connected": False, "error": "", "last_write": 0.0, "writes": 0}
        self._http = None
        self._manual_off = {}            # Studio [해제] 버튼으로 끊은 로봇 → 고장으로 남기지 않음
        self.step = None                 # PROCESS_STEP 현재값 (None = 꺼짐/미확인. 0 과 구분)
        self.step_since = 0.0
        self.step_valid = "off"          # off / ok / lost
        self._step_dev = ""
        self._seq_from_files()
        self.emit("INFO", "app", "line", 0, "STUDIO_START", "Studio 시작")
        threading.Thread(target=self._monitor, daemon=True, name="proclog").start()
        threading.Thread(target=self._hmi_loop, daemon=True, name="proclog-hmi").start()
        self.apply_http()

    # ------------------------------------------------------------ 설정
    @property
    def cfg(self):
        return self.m.settings.data.proclog

    def _seq_from_files(self):
        """재시작해도 EVENT_SEQ 가 거꾸로 가지 않게 오늘 파일의 마지막 seq 이어서"""
        fn = self._file()
        if os.path.exists(fn):
            try:
                with open(fn, "rb") as f:
                    f.seek(max(0, os.path.getsize(fn) - 4096))
                    tail = f.read().decode("utf-8", "ignore").strip().splitlines()
                self.seq = int(json.loads(tail[-1])["seq"]) if tail else 0
            except Exception:
                self.seq = 0

    def _file(self, day: str = None):
        return os.path.join(self.dir, (day or datetime.now().strftime("%Y%m%d")) + ".jsonl")

    # ------------------------------------------------------------ 이벤트
    def emit(self, level, source, event_type, code, name, msg, rid=None, reason=0, detail=None,
             device="", clear=False, snapshot=None, ts=None, cycle_job=None) -> dict:
        level = level if level in LEVELS else "INFO"
        with self._lock:
            self.seq += 1
            ev = {"seq": self.seq, "event_id": str(uuid.uuid4()), "ts": ts or _now_iso(),
                  "station": self.cfg.station, "source": source, "event_type": event_type,
                  "level": level, "code": int(code or 0), "reason": int(reason or 0), "name": name,
                  "msg": str(msg), "rid": rid or "", "device": device or rid or source}
            ch = self.m.k2.ch.get(rid) if rid and hasattr(self.m, "k2") else None
            if cycle_job is not None:          # 부른 쪽이 그때 값을 넘김 (나중에 쓰는 기록이라 지금 값과 다를 수 있음)
                ev["cycle_id"], ev["job_code"] = cycle_job
            elif ch is not None:
                ev["cycle_id"], ev["job_code"] = ch.cycle_id, ch.job_code
            if self.step is not None:
                ev["step"] = self.step
                ev["step_name"] = self.step_name(self.step)
            if detail:
                ev["detail"] = detail
            if snapshot is None and LEVELS[level] >= 2:
                snapshot = self.snapshot(rid)
            if snapshot:
                ev["snapshot"] = snapshot
            key = (ev["code"], ev["device"])
            if clear:
                ev["clear"] = True
                self.active.pop(key, None)
            elif LEVELS[level] >= 1 and (ev["code"] or source == "diag"):
                old = self.active.get(key)
                if old:   # 같은 알람 반복 → repeat_count
                    old["repeat_count"] += 1
                    old["last_seen_ts"] = ev["ts"]
                    ev["repeat_count"] = old["repeat_count"]
                else:
                    self.active[key] = {**{k: ev[k] for k in ("code", "reason", "name", "level", "device", "msg", "rid")},
                                        "first_ts": ev["ts"], "last_seen_ts": ev["ts"], "repeat_count": 1, "seq": ev["seq"]}
            self._buf.append(ev)
            self.last = ev
        try:
            with open(self._file(), "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception as e:
            print(f"[proclog] 파일 쓰기 실패: {e}")
        if LEVELS[level] >= 2 and not clear:
            LOG.error("EVENT", f"{name} ({ev['code']}) {msg}")
        return ev

    def manual_disconnect(self, rid):
        self._manual_off[rid] = time.time()

    def operator(self, name, msg, level="INFO", code=0):
        return self.emit(level, "operator", "line", code, name, msg)

    def snapshot(self, rid=None) -> dict:
        """알람 순간의 상태: 로봇·프로그램·K2 채널·ST PLC 진단값"""
        snap = {}
        try:
            rids = [rid] if rid else [r for r, x in self.m.robots.items() if x.cfg.enabled]
            for r in rids:
                rb = self.m.robots.get(r)
                if rb is None:
                    continue
                st = rb.status()
                snap[r] = {"connected": st.get("connected"), "op": st.get("op_name"), "p": st.get("p"),
                           "q": st.get("q"), "last_error": st.get("last_error"),
                           "program": dict(self.m.runners[r].state),
                           "k2": {k: v for k, v in self.m.k2.ch[r].snapshot().items() if k != "history"}}
            snap["plc"] = {"connected": self.m.plc.connected, "error": self.m.plc.last_error,
                           "diag": dict(self._diag_vals)}
            if getattr(self.m.plc, "extra", None):
                snap["plcs"] = {n: {"connected": l.connected, "error": l.last_error} for n, l in self.m.plc.extra.items()}
            if self.cfg.step_device:
                snap["process_step"] = self.step_info()
        except Exception as e:
            snap["error"] = str(e)
        return snap

    def events(self, since=0, limit=300, min_level="INFO"):
        lv = LEVELS.get(min_level, 0)
        with self._lock:
            out = [e for e in self._buf if e["seq"] > since and LEVELS[e["level"]] >= lv]
        return out[-limit:]

    def overall(self):
        """(STATE, 최고 활성 알람)"""
        with self._lock:
            act = sorted(self.active.values(), key=lambda a: (-LEVELS[a["level"]], a["seq"]))
        top = act[0] if act else None
        enabled = [r for r, x in self.m.robots.items() if x.cfg.enabled]
        running = any(self.m.runners[r].state.get("running") for r in enabled)
        connected = any(self.m.robots[r].connected for r in enabled)
        if top:
            state = {1: 3, 2: 4, 3: 5}.get(LEVELS[top["level"]], 1)
        else:
            state = 2 if running else (1 if connected else 0)
        return state, top, act

    def status(self) -> dict:
        state, top, act = self.overall()
        return {"station": self.cfg.station, "state": state, "top": top, "active": act[:20],
                "step": self.step_info(),
                "seq": self.seq, "last": self.last, "hmi": dict(self.hmi_state, enabled=self.cfg.hmi_enabled),
                "http": {"enabled": self.cfg.http_enabled, "port": self.cfg.http_port, "running": self._http is not None},
                "file": self._file()}

    def clear_alarm(self, code, device):
        """작업자가 화면에서 확인 → 해제 (조건이 남아 있으면 감시가 다시 올림)"""
        with self._lock:
            a = self.active.get((int(code), device))
        if not a:
            return False
        self.emit("INFO", "operator", "recovery", a["code"], a["name"], "작업자 확인·해제", rid=a.get("rid"),
                  device=device, clear=True)
        return True

    # ------------------------------------------------------------ 감시
    def _changed(self, key, val):
        old = self._prev.get(key, "__none__")
        self._prev[key] = val
        return old != "__none__" and old != val, (None if old == "__none__" else old)

    def _monitor(self):
        while not self._stop.wait(0.25):
            try:
                self._check()
            except Exception as e:
                print(f"[proclog] 감시 오류: {e}")

    def _check(self):
        m = self.m
        # --- 로봇
        for rid, rb in m.robots.items():
            if not rb.cfg.enabled:
                continue
            st = rb.status()
            ch, _ = self._changed((rid, "conn"), bool(st["connected"]))
            if ch:
                if st["connected"]:
                    self.emit("INFO", "link", "link", 13002, "ROBOT_LINK_DOWN", f"{rid} 로봇 연결됨 ({rb.cfg.ip})",
                              rid=rid, clear=True)
                elif time.time() - self._manual_off.get(rid, 0) < 5:
                    self.emit("INFO", "operator", "link", 0, "ROBOT_DISCONNECT", f"{rid} 로봇 연결 해제 (Studio 에서 직접)", rid=rid)
                else:
                    self.emit("FAULT", "link", "link", 13002, "ROBOT_LINK_DOWN",
                              f"{rid} 로봇 연결 끊김 ({rb.cfg.ip}) {st.get('last_error') or ''}".strip(),
                              rid=rid, reason=3002)
            op = st.get("op_state", -1) if st["connected"] else -1
            ch, old = self._changed((rid, "op"), op)
            if ch:
                if op in OP_FAULT:
                    reason, code, name = OP_FAULT[op]
                    self.emit("FAULT", "robot", "robot", code, name, f"{rid} {st['op_name']}", rid=rid, reason=reason)
                elif old in OP_FAULT and op != -1:
                    reason, code, name = OP_FAULT[old]
                    self.emit("INFO", "robot", "recovery", code, name, f"{rid} 복구 → {st['op_name']}", rid=rid, clear=True)
            ch, _ = self._changed((rid, "err"), st.get("last_error") or "")
            if ch and st.get("last_error"):
                self.emit("WARNING", "robot", "robot", 0, "ROBOT_MESSAGE", f"{rid} {st['last_error']}", rid=rid)
            # --- 프로그램
            run = m.runners[rid].state
            new_run, _ = self._changed((rid, "runobj"), id(run))       # 실행할 때마다 state dict 가 새로 만들어짐
            ch, _ = self._changed((rid, "run"), bool(run.get("running")))
            if new_run:
                self.emit("INFO", "program", "robot", 0, "PROGRAM_START", f"{rid} 실행: {run.get('name')}", rid=rid)
            sch, _ = self._changed((rid, "section"), (id(run), run.get("section") or ""))
            if (sch or new_run) and run.get("running") and run.get("section"):     # 시퀀스 구간 (로봇 세부 단계)
                self.emit("INFO", "program", "robot", 0, "ROBOT_SECTION", f"{rid} {run.get('name')}: {run['section']}",
                          rid=rid, detail={"section": run["section"], "index": run.get("index")})
            if (new_run and not run.get("running")) or (ch and not run.get("running")):
                if True:
                    err = run.get("error") or ""
                    where = f"{run.get('name')} {run.get('index', -1) + 1}/{run.get('total')}번"
                    if run.get("section"):
                        where += f" ({run['section']})"
                    dev = f"{rid}:prog"
                    if not err and run.get("msg") == "중단됨":
                        self.emit("WARNING", "program", "robot", 0, "PROGRAM_STOPPED", f"{rid} 중단: {where}", rid=rid, device=dev)
                    elif not err:
                        self.emit("INFO", "program", "robot", 0, "PROGRAM_DONE", f"{rid} 완료: {run.get('name')}", rid=rid, device=dev)
                        for key in [k for k in self.active if k[1] == dev]:      # 다음 정상 완료 → 프로그램 알람 해제
                            a = self.active[key]
                            self.emit("INFO", "program", "recovery", a["code"], a["name"], f"{rid} 프로그램 정상 완료로 해제",
                                      rid=rid, device=dev, clear=True)
                    else:
                        low = err.lower()
                        wait_to = ("wait" in str(run.get("msg", "")).lower() or "대기" in err or "기다" in err) and ("타임아웃" in err or "timeout" in low or "초과" in err)
                        if wait_to:          # 센서/PLC 신호를 기다리다 시간 초과 → 시퀀스 문제
                            code, reason, name, lvl = 12001, 5001, "SEQUENCE_WAIT_TIMEOUT", "ALARM"
                        elif "타임아웃" in err or "timeout" in low:
                            code, reason, name, lvl = 11001, 4001, "ROBOT_TIMEOUT", "FAULT"
                        elif "충돌" in err or "collision" in low:
                            code, reason, name, lvl = 11002, 4002, "ROBOT_COLLISION", "FAULT"
                        else:
                            code, reason, name, lvl = 11004, 4004, "ROBOT_SDK_ERROR", "ALARM"
                        self.emit(lvl, "program", "robot", code, name, f"{rid} 실패: {where} [{run.get('msg')}] {err}",
                                  rid=rid, reason=reason, device=dev)
            # --- K2 JOB
            c = m.k2.ch.get(rid)
            if c is not None:
                ch, old = self._changed((rid, "k2"), c.state)
                if ch:
                    jn = f"JOB {c.job_code}" + (f" CYCLE {c.cycle_id}" if c.cycle_id else "")
                    if c.state == "BUSY":
                        self.emit("INFO", "k2", "robot", 0, "JOB_START", f"{rid} {jn} 시작", rid=rid)
                    elif c.state == "DONE":
                        self.emit("INFO", "k2", "result", 0, "JOB_DONE", f"{rid} {jn} 완료", rid=rid)
                        for key in [k for k in self.active if k[1] == f"{rid}:k2"]:
                            a = self.active[key]
                            self.emit("INFO", "k2", "recovery", a["code"], a["name"], f"{rid} JOB 정상 완료로 해제",
                                      rid=rid, device=f"{rid}:k2", clear=True)
                    elif c.state in ("ERROR", "CONFIG_ERROR"):
                        code, name, lvl = REASON_ALARM.get(int(c.reason or 0), (12001, "INVALID_SEQUENCE", "ALARM"))
                        self.emit(lvl, "k2", "alarm", code, name, f"{rid} {jn} 오류 {c.reason} - {c.detail}",
                                  rid=rid, reason=c.reason, device=f"{rid}:k2")
        # --- ST PLC 연결
        ch, _ = self._changed("plc_conn", bool(m.plc.connected))
        if ch:
            ip = f"{getattr(m.plc.cfg, 'ip', '')}:{getattr(m.plc.cfg, 'port', '')}"
            if m.plc.connected:
                self.emit("INFO", "link", "link", 13001, "PLC_LINK_DOWN", f"ST PLC 연결됨 {ip}", device="plc", clear=True)
            elif getattr(m.plc.primary, "manual_off", False):
                self.emit("INFO", "operator", "link", 0, "PLC_DISCONNECT", f"ST PLC 연결 해제 (Studio 에서 직접) {ip}", device="plc")
            else:
                self.emit("FAULT", "link", "link", 13001, "PLC_LINK_DOWN", f"ST PLC 연결 끊김 {ip} {m.plc.last_error}",
                          device="plc", reason=3001)
        for n, l in list(getattr(m.plc, "extra", {}).items()):
            c = m.plc.extra_cfg.get(n)
            if not getattr(c, "enabled", False):
                self._prev.pop(("plc_conn", n), None)
                continue
            ch, _ = self._changed(("plc_conn", n), bool(l.connected))
            if ch:
                ip = f"{c.ip}:{c.port}"
                if l.connected:
                    self.emit("INFO", "link", "link", 13001, "PLC_LINK_DOWN", f"{n} PLC 연결됨 {ip}", device=f"plc:{n}", clear=True)
                elif getattr(l, "manual_off", False):
                    self.emit("INFO", "operator", "link", 0, "PLC_DISCONNECT", f"{n} PLC 연결 해제 (Studio 에서 직접) {ip}", device=f"plc:{n}")
                else:
                    self.emit("ALARM", "link", "link", 13001, "PLC_LINK_DOWN", f"{n} PLC 연결 끊김 {ip} {l.last_error}",
                              device=f"plc:{n}", reason=3001)
        # --- PROCESS_STEP (0.25초마다, 바뀔 때만 기록)
        self._check_step()
        # --- ST PLC 진단 (1초마다)
        if self.cfg.plc_diag and m.plc.any_connected() and time.time() - self._diag_t >= 1.0:
            self._diag_t = time.time()
            self._check_diag()

    # ------------------------------------------------------------ PROCESS_STEP
    def step_name(self, code) -> str:
        for x in self.cfg.step_map or []:
            if x.get("code") == code:
                return x.get("name", "")
        return "번호표에 없음"

    def step_info(self) -> dict:
        return {"device": self._step_dev, "value": self.step,
                "name": self.step_name(self.step) if self.step is not None else "",
                "valid": self.step_valid, "since": self.step_since,
                "duration_s": round(time.time() - self.step_since, 1) if self.step is not None and self.step_since else 0}

    def _check_step(self):
        """ST PLC 가 게시한 PROCESS_STEP 을 읽어 바뀔 때만 기록. 못 읽으면 '단절'로 남기고 값을 지어내지 않음"""
        from plc.hub import join_dev
        dev = join_dev(self.cfg.step_plc, self.cfg.step_device) if self.cfg.step_device else ""
        plc = self.m.plc
        if dev != self._step_dev:          # 주소 바뀜/꺼짐 → 처음부터
            self._step_dev, self.step, self.step_valid, self.step_since = dev, None, ("off" if not dev else "lost"), 0.0
            if not dev:
                return
        if not dev:
            return
        try:
            v = int(plc.read(dev))
            v = v - 0x10000 if v >= 0x8000 else v
        except Exception as e:
            if self.step_valid == "ok":
                self.emit("WARNING", "plc", "step", 0, "STEP_UNKNOWN",
                          f"공정 번호 못 읽음 ({dev}) - 마지막 {self.step} {self.step_name(self.step)}: {e}",
                          device="plc:step", detail={"device": dev, "last": self.step, "validity": "lost"})
            self.step_valid = "lost"
            return
        now = time.time()
        if self.step_valid != "ok":          # 처음/재연결 → 현재 상태 스냅샷
            prev, self.step, self.step_since, self.step_valid = self.step, v, now, "ok"
            self.emit("INFO", "plc", "step", 0, "STEP_SNAPSHOT",
                      f"공정 {v} {self.step_name(v)} (처음 읽음/재연결)", device="plc:step",
                      detail={"device": dev, "prev": None, "cur": v, "validity": "ok"})
            return
        if v == self.step:
            return
        prev, dur = self.step, now - self.step_since
        self.step, self.step_since = v, now
        self.emit("INFO", "plc", "step", 0, f"STEP_{v}",
                  f"공정 {prev} → {v} {self.step_name(v)} (이전 단계 {dur:.1f}초)", device="plc:step",
                  detail={"device": dev, "prev": prev, "prev_name": self.step_name(prev), "cur": v,
                          "cur_name": self.step_name(v), "duration_s": round(dur, 2), "validity": "ok"})

    def _check_diag(self):
        plc = self.m.plc
        from plc.hub import join_dev
        if getattr(plc, "is_virtual", False) or not plc.connected:
            items = []
        else:
            items = [{"name": "PLC_CPU_ERROR", "device": "SM0", "level": "ALARM", "code": 0, "desc": "CPU 자기진단 오류 (SD0 = 오류 코드)"}]
        items += list(self.cfg.diag_devices or [])
        for it in items:
            dev = str(it.get("device", "")).strip().upper()
            if not dev:
                continue
            dev = join_dev(it.get("plc", ""), dev)          # 다른 PLC 는 'MAIN:M100'
            if not plc.ok(dev):
                continue          # 그 PLC 미연결 → PLC_LINK_DOWN 으로 이미 남음
            try:
                v = plc.read(dev)
            except Exception:
                continue
            self._diag_vals[dev] = v
            bad = bool(v) if it.get("when", "nonzero") == "nonzero" else (v == 0)
            ch, _ = self._changed(("diag", dev), bad)
            first = ("diag", dev, "seen") not in self._prev
            self._prev[("diag", dev, "seen")] = True
            if not (ch or (first and bad)):
                continue
            name = str(it.get("name") or dev)
            code = int(it.get("code") or 0)
            detail = {"device": dev, "value": v, "desc": it.get("desc", "")}
            if dev == "SM0":
                try:
                    detail["SD0"] = self._diag_vals["SD0"] = plc.read("SD0")
                except Exception:
                    pass
            if bad:
                self.emit(it.get("level", "WARNING"), "diag", "alarm", code, name,
                          f"ST PLC {dev}={v} {it.get('desc', '')}".strip() + (f" (SD0={detail.get('SD0')})" if "SD0" in detail else ""),
                          device=f"plc:{dev}", detail=detail)
            else:
                self.emit("INFO", "diag", "recovery", code, name, f"ST PLC {dev} 정상 복귀", device=f"plc:{dev}",
                          detail=detail, clear=True)

    # ------------------------------------------------------------ 메인 컨트롤(마스터 PLC) 로 전달
    def hmi_block(self) -> list:
        state, top, _ = self.overall()
        ev = self.last or {}
        t = datetime.fromisoformat(ev["ts"]) if ev.get("ts") else datetime.now()
        enabled = [r for r, x in self.m.robots.items() if x.cfg.enabled]
        rid = enabled[0] if enabled else None
        rb = self.m.robots.get(rid) if rid else None
        ch = self.m.k2.ch.get(rid) if rid else None
        links = ((1 if rb is not None and rb.connected else 0) | (2 if self.m.plc.connected else 0)
                 | (4 if rid and self.m.runners[rid].state.get("running") else 0))
        w = [0] * HMI_WORDS
        w[0] = self._hmi_hb
        w[1] = STATION_IDS.get(self.cfg.station, 0)
        w[2] = state
        w[3] = top["code"] if top else 0
        w[4] = LEVELS[top["level"]] if top else 0
        w[5] = top["reason"] if top else 0
        w[6] = len(self.active)
        w[7] = self.seq & 0x7FFF
        w[8] = ev.get("code", 0)
        w[9] = LEVELS.get(ev.get("level", "INFO"), 0)
        w[10] = SOURCES.get(ev.get("source", "app"), 0)
        w[11:17] = [t.year, t.month, t.day, t.hour, t.minute, t.second]
        w[17] = int(getattr(ch, "cycle_id", 0) or 0)
        w[18] = int(getattr(ch, "job_code", 0) or 0)
        op = rb.status().get("op_state", -1) if rb is not None and rb.connected else -1
        w[19] = op & 0xFFFF
        w[20] = links
        w[21] = int(self._diag_vals.get("SD0", 0) or 0)
        w[22] = self.step if self.step is not None else -1
        w[23:32] = ascii_words(ev.get("name", ""), 9)
        return [int(x) & 0xFFFF for x in w]

    def _hmi_link(self):
        from types import SimpleNamespace
        from plc.mc_link import PlcLink
        c = self.cfg
        want = (c.hmi_ip, int(c.hmi_port), c.hmi_plctype, c.hmi_commtype)
        if self._hmi is None or getattr(self._hmi, "_want", None) != want:
            if self._hmi is not None:
                self._hmi.close()
            self._hmi = PlcLink()
            self._hmi._want = want
        if not self._hmi.connected:
            if time.time() - self.hmi_state.get("_try", 0) < 3:
                return None
            self.hmi_state["_try"] = time.time()
            ok, msg = self._hmi.connect(SimpleNamespace(ip=c.hmi_ip, port=int(c.hmi_port), plctype=c.hmi_plctype,
                                                        commtype=c.hmi_commtype, enabled=True))
            self.hmi_state.update(connected=ok, error="" if ok else msg)
            if ok:
                self.emit("INFO", "link", "link", 13004, "MAIN_LINK", f"메인 컨트롤 연결 {c.hmi_ip}:{c.hmi_port}",
                          device="main", clear=True)
            elif not self.hmi_state.get("_warned"):
                self.hmi_state["_warned"] = True
                self.emit("WARNING", "link", "link", 13004, "MAIN_LINK", f"메인 컨트롤 연결 실패 {c.hmi_ip}:{c.hmi_port} - {msg}",
                          device="main")
            if not ok:
                return None
        return self._hmi

    def _hmi_loop(self):
        while not self._stop.wait(0.1):
            try:
                self._hmi_once()
            except Exception as e:          # 전달 스레드는 절대 죽지 않게
                self.hmi_state.update(error=f"전달 오류: {e}")

    def _hmi_once(self):
        if True:
            c = self.cfg
            if not c.hmi_enabled:
                if self._hmi is not None:
                    self._hmi.close()
                    self._hmi = None
                self.hmi_state.update(connected=False)
                return
            period = max(200, int(c.hmi_period_ms or 1000)) / 1000.0
            if time.time() - self.hmi_state["last_write"] < period:
                return
            self.hmi_state["last_write"] = time.time()
            if not word_device_ok(c.hmi_base):
                self.hmi_state.update(error=f"시작 주소 {c.hmi_base} 는 워드 디바이스(D/W/R/ZR)여야 합니다")
                return
            if c.hmi_plc:                 # PLC 목록에 등록한 PLC 의 연결을 같이 씀 (쓰기 허용 필요)
                if self._hmi is not None:
                    self._hmi.close()
                    self._hmi = None
                try:
                    link = self.m.plc.link(c.hmi_plc)
                except KeyError as e:
                    self.hmi_state.update(connected=False, error=str(e))
                    return
                if not link.connected:
                    self.hmi_state.update(connected=False, error=f"{c.hmi_plc} PLC 미연결")
                    return
                if not getattr(self.m.plc.extra_cfg.get(c.hmi_plc), "allow_write", link is self.m.plc.primary):
                    self.hmi_state.update(connected=True, error=f"{c.hmi_plc} 는 읽기 전용 PLC - PLC 목록에서 '쓰기 허용'을 켜야 전달됨")
                    return
                self._hmi_hb = (self._hmi_hb + 1) % 32768
                ok = self.m.plc.write_block(f"{c.hmi_plc}:{c.hmi_base}", self.hmi_block())
            else:
                link = self._hmi_link()
                if link is None:
                    return
                self._hmi_hb = (self._hmi_hb + 1) % 32768
                ok = link.write_block(c.hmi_base, self.hmi_block())
            self.hmi_state.update(connected=link.connected, error="" if ok else (link.last_error or "쓰기 실패"))
            if ok:
                self.hmi_state["writes"] += 1
                self.hmi_state["_warned"] = False
            else:
                self.emit("WARNING", "link", "link", 13004, "MAIN_LINK", f"메인 컨트롤 쓰기 실패 - {link.last_error}",
                          device="main")

    def hmi_test(self, c) -> tuple:
        """연결 + 시작 주소 1워드 읽기만 (쓰지 않음)"""
        from types import SimpleNamespace
        from plc.mc_link import PlcLink
        if not word_device_ok(c["hmi_base"]):
            return False, f"시작 주소 {c['hmi_base']} 는 워드 디바이스(D/W/R/ZR)여야 합니다"
        hp = str(c.get("hmi_plc") or "").strip().upper()
        if hp:
            try:
                v = self.m.plc.read(f"{hp}:{c['hmi_base']}")
            except Exception as e:
                return False, f"{hp} PLC 에서 {c['hmi_base']} 읽기 실패: {e}"
            w = "쓰기 허용됨" if getattr(self.m.plc.extra_cfg.get(hp), "allow_write", False) else "읽기 전용 PLC (쓰기 허용 꺼짐)"
            return True, f"{hp} 연결 사용 · {c['hmi_base']}={v} ({w}, 쓰지는 않았음)"
        link = PlcLink()
        ok, msg = link.connect(SimpleNamespace(ip=c["hmi_ip"], port=int(c["hmi_port"]), plctype=c["hmi_plctype"],
                                               commtype=c["hmi_commtype"], enabled=True))
        if not ok:
            return False, msg
        try:
            v = link.read(c["hmi_base"])
            end = offset_device(c["hmi_base"], HMI_WORDS - 1)
            return True, f"연결 OK {c['hmi_ip']}:{c['hmi_port']} {link.cpu} · {c['hmi_base']}={v} (쓸 범위 {c['hmi_base']}~{end}, 쓰지는 않았음)"
        except Exception as e:
            return False, f"연결은 됐지만 {c['hmi_base']} 읽기 실패: {e}"
        finally:
            link.close()

    # ------------------------------------------------------------ 읽기 전용 HTTP
    def apply_http(self):
        c = self.cfg
        want = (bool(c.http_enabled), int(c.http_port))
        if getattr(self, "_http_want", None) == want:
            return
        if self._http is not None:
            try:
                self._http.shutdown()
                self._http.server_close()
            except Exception:
                pass
            self._http = None
        self._http_want = want
        if not c.http_enabled:
            return
        try:
            self._http = _serve_http(self, int(c.http_port))
            LOG.info("EVENT", f"공정 로그 HTTP 공유 시작 :{c.http_port} (/status, /events, /events.csv)")
        except OSError as e:
            LOG.error("EVENT", f"HTTP 공유 시작 실패 :{c.http_port} - {e}")

    # ------------------------------------------------------------ 파일
    def days(self):
        return sorted((f[:8] for f in os.listdir(self.dir) if f.endswith(".jsonl")), reverse=True)

    def read_day(self, day: str) -> list:
        fn = self._file(day)
        out = []
        if os.path.exists(fn):
            with open(fn, encoding="utf-8") as f:
                for ln in f:
                    try:
                        out.append(json.loads(ln))
                    except Exception:
                        pass
        return out

    def export_csv(self, day: str = None) -> str:
        day = day or datetime.now().strftime("%Y%m%d")
        rows = self.read_day(day)
        fn = os.path.join(self.dir, f"{day}.csv")
        cols = ["seq", "ts", "station", "level", "source", "event_type", "code", "reason", "name", "msg",
                "rid", "device", "cycle_id", "job_code", "step", "step_name", "repeat_count", "clear"]
        with open(fn, "w", encoding="utf-8-sig", newline="") as f:     # 엑셀에서 한글 깨지지 않게 BOM
            w = csv.writer(f)
            w.writerow(cols + ["detail", "snapshot"])
            for r in rows:
                w.writerow([r.get(k, "") for k in cols] +
                           [json.dumps(r.get("detail", ""), ensure_ascii=False) if r.get("detail") else "",
                            json.dumps(r.get("snapshot", ""), ensure_ascii=False) if r.get("snapshot") else ""])
        return fn

    def stop(self):
        self._stop.set()
        if self._hmi is not None:
            self._hmi.close()
        if self._http is not None:
            try:
                self._http.shutdown()
            except Exception:
                pass


def _serve_http(plog: ProcessLog, port: int):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlparse

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                if u.path in ("/", "/status"):
                    st = plog.status()
                    st.pop("file", None)
                    return self._send(200, json.dumps(st, ensure_ascii=False).encode())
                if u.path == "/events":
                    if q.get("date"):
                        evs = [e for e in plog.read_day(q["date"]) if e["seq"] > int(q.get("since", 0))]
                    else:
                        evs = plog.events(int(q.get("since", 0)), int(q.get("limit", 500)), q.get("level", "INFO"))
                    return self._send(200, json.dumps(evs, ensure_ascii=False).encode())
                if u.path == "/events.csv":
                    fn = plog.export_csv(q.get("date"))
                    with open(fn, "rb") as f:
                        return self._send(200, f.read(), "text/csv; charset=utf-8")
                return self._send(404, b'{"error":"not found"}')
            except Exception as e:
                return self._send(500, json.dumps({"error": str(e)}).encode())

        def do_POST(self):          # 읽기 전용
            self._send(405, b'{"error":"read only"}')

    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True, name="proclog-http").start()
    return srv
