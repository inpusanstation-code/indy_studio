# -*- coding: utf-8 -*-
"""
K2 로봇 단독 실행 스크립트 (Indy Studio '단독 실행 스크립트 Export' 로 만든 폴더)
=============================================================================
Studio 없이 이 폴더만으로 PLC JOB 요청을 받아 로봇을 움직인다.
교시점·움직임 순서·HOME 경유점·툴 Z 진입/이탈·진공 설정은 job_data.json 에 Export 시점 값으로 들어 있다.

    python k2_standalone.py                  PLC 감시 + JOB 실행 (실제 운전)
    python k2_standalone.py --check pass     CHECK(Camera1) 결과를 자동 PASS 로 (시험용)
    python k2_standalone.py --job 201        PLC 없이 JOB 201 을 한 번만 실행 (로봇 단독 확인)
    python k2_standalone.py --sim-robot      로봇 대신 가상 로봇 (PLC 는 실제 연결)
    python k2_standalone.py --show           내보낸 JOB 명령 목록만 출력

핸드셰이크 (Studio K2 게이트웨이와 같은 규칙, 주소는 job_data.json "k2")
  JOB   : READY=1 → PLC 가 CYCLE_ID·JOB_CODE 쓰고 REQ=1 (상승 엣지 1회만 실행)
          → Echo 먼저 기록 → READY=0 → BUSY=1 → 실행 → BUSY=0, DONE=1
          → PLC 가 REQ=0 → DONE=0, Echo 0 → READY=1
          시작할 때 REQ 가 이미 1 이면 실행하지 않음 (PLC 에서 REQ 를 내렸다 다시 올려야 함)
          오류: READY·BUSY·DONE 0 유지, 자동 재시도 없음 → PLC 가 REQ=0 으로 내리면 해제
  CHECK : VSN_READY=1 → PLC 가 CYCLE_ID·CHECK_ID·ATTEMPT 쓰고 VSN_REQ=1 → READY=0
          → 판정(콘솔 p/n/e 입력 또는 --check pass/ng) → Echo 3개+RESULT+DONE=1 (연속 주소면 한 번에)
          → PLC ACK=1 → DONE=0 → PLC ACK=0·REQ=0 → Echo·RESULT 0, READY=1

주의: MC 프로토콜 포트는 보통 동시 접속 1개. Studio 와 같은 포트로 동시에 돌리지 마세요.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import signal
import sys
import threading
import time
from typing import List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from lib.safety import Check, Kinematics, SafetyValidator, fmt_q  # noqa: E402
from lib.safety_cfg import SafetyConfig  # noqa: E402
from lib.sim_indy import SimIndy  # noqa: E402
from lib.tcp import flange_to_tcp, norm_tcp, tcp_to_flange  # noqa: E402

try:
    from neuromeka import IndyDCP3, JointBaseType, StopCategory, TaskBaseType
    HAVE_NEUROMEKA = True
except Exception:
    IndyDCP3 = None
    HAVE_NEUROMEKA = False

    class JointBaseType:
        ABSOLUTE, RELATIVE = 0, 1

    class TaskBaseType:
        ABSOLUTE, RELATIVE, TCP = 0, 1, 2

    class StopCategory:
        CAT0, CAT1, CAT2 = 0, 1, 2

try:
    import pymcprotocol
    HAVE_MC = True
except Exception:
    pymcprotocol = None
    HAVE_MC = False

VERSION = "1.0"
LOG = logging.getLogger("k2")

OP_NAMES = {0: "SYSTEM_OFF", 1: "SYSTEM_ON", 2: "VIOLATE", 3: "RECOVER_HARD", 4: "RECOVER_SOFT",
            5: "IDLE", 6: "MOVING", 7: "TEACHING", 8: "COLLISION", 9: "STOP_AND_OFF", 10: "COMPLIANCE",
            11: "BRAKE_CONTROL", 12: "SYSTEM_RESET", 13: "SYSTEM_SWITCH", 15: "VIOLATE_HARD",
            16: "MANUAL_RECOVER", 17: "TELE_OP"}
FAULT_STATES = {2, 8, 9, 15}
NEED_RECOVER = {0, 2, 3, 4, 8, 9, 15, 16}
JOINT_TOL, POS_TOL, ORI_TOL = 0.5, 1.0, 0.5
RESULT_NAMES = {0: "NONE", 1: "PASS", 2: "NG", 3: "ERROR"}
CHECK_OUT_BLOCK = ("vsn_ready", "vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id",
                   "vsn_echo_attempt", "vsn_result")


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0


class _Obj:
    """dict → 속성 접근 (cfg.tool.vacuum_do 처럼)"""

    def __init__(self, d):
        for k, v in (d or {}).items():
            setattr(self, k, _Obj(v) if isinstance(v, dict) and k not in ("job_timeouts_ms",) else v)

    def get(self, k, default=None):
        return getattr(self, k, default)


# ===================================================================== 로봇
class Robot:
    def __init__(self, cfg: dict, sim: bool = False):
        self.cfg = _Obj({k: v for k, v in cfg.items() if k != "safety"})
        self.safety = SafetyConfig(**{k: v for k, v in cfg.get("safety", {}).items()
                                      if k in SafetyConfig.__dataclass_fields__})
        self.sim = sim
        self.indy = None
        self.validator = SafetyValidator(self.safety, None)
        self.connected = False
        self.ctrl_sim = False
        self._st = {}
        self._di = {}
        self._poll_stop = threading.Event()
        self._lock = threading.RLock()
        self.tcp = norm_tcp(cfg.get("tcp"))

    # ------------------------------------------------ 연결
    def connect(self) -> Tuple[bool, str]:
        try:
            if self.sim:
                self.indy = SimIndy("sim", 0)
            else:
                if not HAVE_NEUROMEKA:
                    return False, "neuromeka 패키지가 없습니다: pip install neuromeka"
                self.indy = IndyDCP3(self.cfg.ip, index=int(self.cfg.get("index", 0) or 0))
            rd = self.indy.get_robot_data()
            if "q" not in rd:
                raise RuntimeError(f"응답 이상: {rd}")
        except Exception as e:
            self.indy = None
            return False, f"로봇 연결 실패 ({'가상' if self.sim else self.cfg.ip}): {e}"
        self.connected = True
        self._update(rd)
        self._read_limits()
        self.validator = SafetyValidator(self.safety, Kinematics(self._ik_tcp, self._fk_tcp))
        self._poll_stop.clear()
        threading.Thread(target=self._poll, daemon=True).start()
        if self.ctrl_sim:
            LOG.error("컨트롤러가 Indy 시뮬레이션 모드입니다 - 실제 로봇이 움직이지 않으므로 JOB 을 받지 않습니다 "
                      "(Conty/컨트롤러에서 해제 후 다시 실행)")
        return True, f"로봇 연결됨 ({'가상 로봇' if self.sim else self.cfg.ip}) op={OP_NAMES.get(self.op_state(), self.op_state())}"

    def close(self):
        self._poll_stop.set()
        self.connected = False

    def _read_limits(self):
        s = self.safety
        if not s.read_limits_from_controller:
            return
        lo = hi = None
        try:
            lim = self.indy.get_joint_limit_config().get("joint_pos_limits", {})
            lo, hi = lim.get("lower"), lim.get("upper")
        except Exception:
            pass
        if not lo or not hi:
            try:
                r = self.indy.get_safety_limits()
                lo, hi = r.get("joint_lower_limits"), r.get("joint_upper_limits")
            except Exception:
                pass
        if lo and hi and len(lo) >= 6 and len(hi) >= 6:
            s.joint_lower = [float(x) for x in lo[:6]]
            s.joint_upper = [float(x) for x in hi[:6]]
            LOG.info(f"컨트롤러 관절한계 적용: 하한 {fmt_q(s.joint_lower)} 상한 {fmt_q(s.joint_upper)}")
        else:
            LOG.warning("컨트롤러 관절한계 읽기 실패 → 내보낸 설정값 사용")

    def _update(self, rd):
        p = rd.get("p", [])
        self._st = {"q": [float(x) for x in rd.get("q", [])[:6]],
                    "p": self.to_tcp([float(v) for v in p[:6]]) if len(p) >= 6 else None,
                    "op": rd.get("op_state", -1), "t": time.time()}
        self.ctrl_sim = False if self.sim else bool(rd.get("sim_mode", False))

    @staticmethod
    def _sig_dict(r) -> dict:
        out = {}
        for s in (r or {}).get("signals", []):
            st = s.get("state", 0)
            out[int(s.get("address", 0))] = (st == 1 or st is True or st == "ON_STATE")
        return out

    def _poll(self):
        k = 0
        while not self._poll_stop.is_set():
            try:
                self._update(self.indy.get_robot_data())
                if k % 2 == 0:
                    self._di = self._sig_dict(self.indy.get_di())
            except Exception as e:
                if self._st.get("err") != str(e):
                    LOG.error(f"로봇 상태 읽기 오류: {e}")
                self._st = {**self._st, "err": str(e)}
            k += 1
            self._poll_stop.wait(0.1)

    # ------------------------------------------------ 상태
    def fresh(self) -> bool:
        return self.connected and time.time() - self._st.get("t", 0) < 1.5

    def op_state(self) -> int:
        return self._st.get("op", -1) if self.fresh() else -1

    def current_q(self):
        try:
            return [float(x) for x in self.indy.get_robot_data()["q"][:6]]
        except Exception:
            return self._st.get("q")

    def current_p(self):
        try:
            return self.to_tcp([float(x) for x in self.indy.get_robot_data()["p"][:6]])
        except Exception:
            return self._st.get("p")

    def di(self, addr) -> bool:
        return bool(self._di.get(int(addr), False))

    def ready_reason(self) -> str:
        """JOB 을 받을 수 없는 이유 ('' = 가능)"""
        if not self.connected:
            return "로봇 미연결"
        if self.ctrl_sim:
            return "컨트롤러가 Indy 시뮬레이션 모드 - 실기 미동작"
        op = self.op_state()
        if op == -1:
            return "로봇 상태 응답 없음"
        if op in NEED_RECOVER:
            return f"로봇 상태 {OP_NAMES.get(op, op)} - Recover/HOME 필요 (비상정지 해제 확인)"
        return ""

    # ------------------------------------------------ TCP
    def to_tcp(self, pf):
        return flange_to_tcp(pf, self.tcp)

    def to_flange(self, p):
        return tcp_to_flange(p, self.tcp)

    def _ik_tcp(self, tpos, seed):
        return self.indy.inverse_kin(self.to_flange(tpos), seed)

    def _fk_tcp(self, q):
        r = self.indy.forward_kin(q)
        p = r.get("tpos") if isinstance(r, dict) else r
        return self.to_tcp([float(x) for x in p[:6]]) if p and len(p) >= 6 else None

    # ------------------------------------------------ 이동
    def movej(self, q, vel=None, acc=None, abort=None) -> Tuple[bool, str]:
        chk = self.validator.check_movej(self.current_q(), q, vel, acc)
        if not chk.ok:
            return False, "movej 거부 - " + chk.summary()
        with self._lock:
            r = self.indy.movej(list(q), base_type=JointBaseType.ABSOLUTE, vel_ratio=chk.vel, acc_ratio=chk.acc)
            self._check_resp(r, "movej")
            return self.wait_done("joint", q, abort)

    def movel(self, p, vel=None, acc=None, abort=None) -> Tuple[bool, str]:
        chk = self.validator.check_movel(self.current_q(), p, vel, acc)
        if not chk.ok:
            return False, "movel 거부 - " + chk.summary()
        with self._lock:
            r = self.indy.movel(self.to_flange(list(p)), base_type=TaskBaseType.ABSOLUTE,
                                vel_ratio=chk.vel, acc_ratio=chk.acc)
            self._check_resp(r, "movel")
            return self.wait_done("task", p, abort)

    @staticmethod
    def _check_resp(r, what):
        if isinstance(r, dict) and r.get("error"):
            raise RuntimeError(f"{what} 실패: {r.get('error')}")
        code = r.get("code") if isinstance(r, dict) else None
        if code not in (None, 0, "0"):
            LOG.warning(f"{what} 응답 code={code} msg={r.get('msg')}")

    def _at_target(self, kind, target) -> bool:
        if kind == "joint":
            q = self.current_q()
            return q is not None and all(abs(q[i] - target[i]) <= JOINT_TOL for i in range(6))
        p = self.current_p()
        if p is None or math.dist(p[:3], target[:3]) > POS_TOL:
            return False
        return all(abs(_ang(p[3 + i] - target[3 + i])) <= ORI_TOL for i in range(3))

    def _op_now(self):
        try:
            return self.indy.get_robot_data().get("op_state", -1)
        except Exception:
            return -1

    def wait_done(self, kind, target, abort=None) -> Tuple[bool, str]:
        t0, started, idle_since = time.time(), False, None
        timeout = self.safety.move_timeout_s
        while True:
            if abort is not None and abort.is_set():
                self.stop()
                return False, "중단됨"
            op = self._op_now()
            if op in FAULT_STATES:
                return False, f"로봇 이상 상태: {OP_NAMES.get(op, op)}"
            try:
                md = self.indy.get_motion_data()
            except Exception as e:
                return False, f"상태 조회 오류: {e}"
            moving = bool(md.get("is_in_motion")) or op == 6
            elapsed = time.time() - t0
            if moving:
                started, idle_since = True, None
            else:
                idle_since = idle_since or time.time()
                if self._at_target(kind, target) and (started or elapsed > 0.3):
                    return True, "완료"
                if not started and elapsed > 2.0:
                    return False, "동작이 시작되지 않음 (컨트롤러가 명령 거부)"
                if started and time.time() - idle_since > 0.8:
                    return False, "목표 위치 미도달 상태로 정지"
            if elapsed > timeout:
                self.stop()
                return False, f"타임아웃 {timeout:.0f}s"
            time.sleep(0.05)

    def stop(self):
        try:
            self.indy.stop_motion(StopCategory.CAT2)
        except Exception:
            pass

    # ------------------------------------------------ HOME / 경유점 (Studio 와 같은 규칙)
    def home_via_plan(self, q=None) -> list:
        c = self.cfg
        vias = [list(map(float, v)) for v in (c.home_via or []) if len(v) == 6]
        if not c.home_via_enabled or not vias:
            return []
        q = q if q is not None else self.current_q()
        if q is None:
            return vias
        tol = float(c.home_via_skip_deg or 0)

        def near(a, b):
            return all(abs(x - y) <= tol for x, y in zip(a, b))
        if near(q, c.home_jpos):
            return []
        start = 0
        for i, v in enumerate(vias):
            if near(q, v):
                start = i + 1
        return vias[start:]

    VIA_NEAR_MM = 150.0

    def via_list(self, vset="@home"):
        c = self.cfg
        if not vset or vset == "@home":
            v = [list(map(float, x)) for x in (c.home_via or []) if len(x) == 6]
            return v or None
        for x in (c.vias or []):
            x = x if isinstance(x, dict) else vars(x)
            if x.get("name") == vset and len(x.get("q") or []) == 6:
                return [list(map(float, x["q"]))]
        return None

    def via_plan(self, direction="in", q=None, near=None, vset="@home") -> list:
        c = self.cfg
        vias = self.via_list(vset) or []
        if direction != "out":
            vias = vias[::-1]
        if not vias:
            return []
        q = q if q is not None else self.current_q()
        if q is None:
            return vias
        if near is not None and direction != "out":
            p = self.validator.kin.fk(q) if self.validator.kin is not None else None
            if p is not None and math.dist(p[:3], list(near)[:3]) < self.VIA_NEAR_MM:
                return []
        tol = float(c.home_via_skip_deg or 0)

        def close(a, b):
            return all(abs(x - y) <= tol for x, y in zip(a, b))
        start = 0
        for i, v in enumerate(vias):
            if close(q, v):
                start = i + 1
        return vias[start:]

    def via_move(self, direction="in", near=None, abort=None, vset="@home") -> Tuple[bool, str]:
        c = self.cfg
        if self.via_list(vset) is None:
            return False, f"경유점 '{vset}' 이(가) 없습니다"
        vias = self.via_plan(direction, None, near, vset)
        if not vias:
            return True, "경유 생략 (이미 근처)"
        q = self.current_q()
        for k, v in enumerate(vias):
            chk = self.validator.check_movej(q, v, c.home_via_vel, c.home_via_acc)
            if not chk.ok:
                return False, f"경유점 경로 거부 ({k + 1}번째) - {chk.summary()}"
            q = chk.end_q if chk.end_q is not None else v
        for v in vias:
            ok, msg = self.movej(v, c.home_via_vel, c.home_via_acc, abort)
            if not ok:
                return False, f"경유점 이동 실패: {msg}"
        LOG.info(f"경유점 {len(vias)}개 통과 ({'들어감' if direction != 'out' else '나옴'})")
        return True, f"경유점 {len(vias)}개 통과"

    def go_home(self, abort=None) -> Tuple[bool, str]:
        c = self.cfg
        vias = self.home_via_plan()
        if vias:
            q = self.current_q()
            segs = vias + [list(c.home_jpos)]
            for k, tgt in enumerate(segs):
                last = k == len(segs) - 1
                chk = self.validator.check_movej(q, tgt, c.home_vel if last else c.home_via_vel,
                                                 c.home_acc if last else c.home_via_acc)
                if not chk.ok:
                    return False, f"HOME 경유 경로 거부 ({'HOME' if last else '경유점'}) - {chk.summary()}"
                q = chk.end_q if chk.end_q is not None else tgt
            for k, v in enumerate(vias):
                n = len(c.home_via) - len(vias) + k + 1
                ok, msg = self.movej(v, c.home_via_vel, c.home_via_acc, abort)
                if not ok:
                    return False, f"HOME 경유점 {n} 이동 실패: {msg}"
                LOG.info(f"HOME 경유점 {n}/{len(c.home_via)} 통과")
        return self.movej(c.home_jpos, c.home_vel, c.home_acc, abort)

    # ------------------------------------------------ IO
    def set_do(self, addr, state) -> bool:
        try:
            r = self.indy.set_do([(int(addr), bool(state))])
            self._check_resp(r, "set_do")
            return True
        except Exception as e:
            LOG.error(f"DO{addr} 쓰기 실패: {e}")
            return False

    def vacuum(self, action):
        t = self.cfg.tool
        if action == "on":
            if t.use_blow:
                self.set_do(t.blow_do, False)
                time.sleep(0.05)
            self.set_do(t.vacuum_do, True)
            time.sleep(t.vacuum_delay)
        elif action == "off":
            self.set_do(t.vacuum_do, False)
            if t.use_blow:
                self.set_do(t.blow_do, False)
            time.sleep(t.vacuum_delay)
        elif action == "blow":
            self.set_do(t.vacuum_do, False)
            if t.use_blow:
                time.sleep(0.05)
                self.set_do(t.blow_do, True)
                time.sleep(t.blow_time)
                self.set_do(t.blow_do, False)
        else:
            raise ValueError(f"vacuum action: {action}")
        LOG.info(f"진공 {action}")

    def gripper(self, action):
        t = self.cfg.tool
        if action == "close":
            if t.double_solenoid:
                self.set_do(t.gripper_open_do, False)
                time.sleep(0.05)
            self.set_do(t.gripper_close_do, True)
            time.sleep(t.gripper_close_delay)
        elif action == "open":
            self.set_do(t.gripper_close_do, False)
            if t.double_solenoid:
                time.sleep(0.05)
                self.set_do(t.gripper_open_do, True)
            time.sleep(t.gripper_open_delay)
        else:
            raise ValueError(f"gripper action: {action}")
        LOG.info(f"그리퍼 {action}")


# ===================================================================== IK·사전검증·실행 (Studio executor 와 같은 규칙)
def ik_search(kin, tpos, seeds, min_z=None, step=10.0):
    z0 = float(tpos[2])
    zs = [z0]
    if min_z is not None and min_z < z0:
        z = z0 - step
        while z > min_z + 1e-6:
            zs.append(z)
            z -= step
        zs.append(float(min_z))
    for z in zs:
        t = list(tpos)
        t[2] = z
        for s in seeds:
            if s:
                q = kin.ik(t, s)
                if q is not None:
                    return q, z
    return None, None


def ik_search_dir(kin, tpos, seeds, d, back, step=10.0):
    ss, s = [0.0], step
    while s < back - 1e-6:
        ss.append(s)
        s += step
    if back > 1e-6:
        ss.append(float(back))
    for s in ss:
        t = [tpos[k] - s * d[k] for k in range(3)] + list(tpos[3:6])
        for sd in seeds:
            if sd:
                q = kin.ik(t, sd)
                if q is not None:
                    return q, s
    return None, None


def describe(c) -> str:
    t = c.get("type")
    lab = c.get("label") or ""
    if t == "comment":
        return f"# {c.get('text', '')}"
    if t == "movej":
        return f"관절 이동 {lab}".strip()
    if t == "movel":
        return f"직선 이동 {lab}".strip()
    if t == "home":
        return "HOME"
    if t == "via":
        return lab or f"경유점 {c.get('dir')}"
    if t in ("vacuum", "gripper"):
        return f"{'진공' if t == 'vacuum' else '그리퍼'} {c.get('action')} {lab}".strip()
    if t == "wait_di":
        return f"DI{c.get('addr')}={'ON' if c.get('state') else 'OFF'} 대기 {lab}".strip()
    if t == "wait":
        return f"{c.get('sec')}초 대기"
    if t == "do":
        return f"DO{c.get('addr')}={'ON' if c.get('state') else 'OFF'}"
    return f"{t} {lab}".strip()


def resolve_ik(robot: Robot, cmds: List[dict]) -> List[dict]:
    """movej 의 ik_tpos(진입 지점 작업좌표) → 실제 로봇 IK 로 관절값. 해가 없으면 ValueError"""
    kin = robot.validator.kin
    if kin is None:
        raise ValueError("로봇 미연결 - IK 계산 불가")
    out, cur = [], robot.current_q()
    for i, c in enumerate(cmds):
        c = dict(c)
        if c.get("type") == "movej" and c.get("ik_tpos"):
            seeds = [c["jpos"], cur, list(robot.cfg.home_jpos)]
            if c.get("ik_dir"):
                h, hmin = c.get("ik_h", 0.0), c.get("ik_min_h", c.get("ik_h", 0.0))
                q, s = ik_search_dir(kin, c["ik_tpos"], seeds, c["ik_dir"], max(0.0, h - hmin))
                if q is None:
                    raise ValueError(f"{i + 1}번 {c.get('label') or ''}: 툴 방향 진입 {h:g}~{hmin:g}mm IK 해 없음 (도달 불가)")
                if s > 0.05:
                    c["label"] = f"{c.get('label') or ''} [툴 방향 진입 {h:.0f}→{h - s:.0f}mm 로 낮춤]"
                    LOG.warning(f"{i + 1}번 {c['label']}")
            else:
                q, z = ik_search(kin, c["ik_tpos"], seeds, c.get("ik_min_z"))
                if q is None:
                    raise ValueError(f"{i + 1}번 {c.get('label') or ''}: 관절 이동 목표 "
                                     f"{[round(x, 1) for x in c['ik_tpos'][:3]]} IK 해 없음 (도달 불가)")
                if abs(z - c["ik_tpos"][2]) > 0.05:
                    c["label"] = f"{c.get('label') or ''} [진입 높이 Z{c['ik_tpos'][2]:.0f}→{z:.0f} 로 낮춤]"
                    LOG.warning(f"{i + 1}번 {c['label']}")
            c = {k: v for k, v in c.items() if not k.startswith("ik_")}
            c["jpos"] = [round(x, 4) for x in q]
            cur = c["jpos"]
        elif c.get("type") == "movej":
            cur = c["jpos"]
        elif c.get("type") == "home":
            cur = list(robot.cfg.home_jpos)
        elif c.get("type") == "via":
            vp = robot.via_plan(c.get("dir", "in"), cur, c.get("near"), c.get("set", "@home"))
            if vp:
                cur = vp[-1]
        out.append(c)
    return out


def validate_program(robot: Robot, cmds: List[dict]) -> Tuple[bool, str, int]:
    """출발 전에 전체 경로 사전검증 (관절 한계·작업공간·IK·특이점). → (ok, 첫 오류, 경고 수)"""
    v, c_ = robot.validator, robot.cfg
    q = robot.current_q()
    n_warn = 0
    for i, c in enumerate(cmds):
        t, chk = c["type"], None
        if t == "movej":
            chk = v.check_movej(q, c["jpos"], c.get("vel"), c.get("acc"))
        elif t == "home":
            for via in robot.home_via_plan(q):
                chk = v.check_movej(q, via, c_.home_via_vel, c_.home_via_acc)
                if not chk.ok:
                    break
                q = chk.end_q if chk.end_q is not None else via
            else:
                chk = v.check_movej(q, c_.home_jpos, c_.home_vel, c_.home_acc)
        elif t == "via":
            if robot.via_list(c.get("set", "@home")) is None:
                chk = Check()
                chk.err(f"경유점 '{c.get('set')}' 없음")
            else:
                chk = Check()
                for via in robot.via_plan(c.get("dir", "in"), q, c.get("near"), c.get("set", "@home")):
                    chk = v.check_movej(q, via, c_.home_via_vel, c_.home_via_acc)
                    if not chk.ok:
                        break
                    q = chk.end_q if chk.end_q is not None else via
        elif t == "movel":
            chk = v.check_movel(q, c["tpos"], c.get("vel"), c.get("acc"))
        if chk is None:
            continue
        if not chk.ok:
            return False, f"{i + 1}번 [{describe(c)}] {' / '.join(chk.errors)}", n_warn
        n_warn += len(chk.warnings)
        q = chk.end_q if chk.end_q is not None else q
    return True, "", n_warn


class _Stop(Exception):
    pass


class Runner:
    def __init__(self, robot: Robot):
        self.robot = robot
        self._abort = threading.Event()
        self._thread = None
        self.state = {"running": False, "name": "", "msg": "", "error": "", "done": False}

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, name, commands) -> Tuple[bool, str]:
        r = self.robot
        if self.running:
            return False, "이미 실행 중"
        why = r.ready_reason()
        if why:
            return False, why
        try:
            cmds = resolve_ik(r, commands)
        except ValueError as e:
            return False, str(e)
        ok, err, nw = validate_program(r, cmds)
        if not ok:
            return False, "사전검증 실패 - " + err
        self._abort.clear()
        self.state = {"running": True, "name": name, "msg": "시작", "error": "", "done": False}
        self._thread = threading.Thread(target=self._run, args=(name, cmds), daemon=True)
        self._thread.start()
        return True, f"실행 시작 ({len(cmds)}개 명령, 경고 {nw}건)"

    def stop(self):
        self._abort.set()

    def join(self, t=None):
        if self._thread:
            self._thread.join(t)

    def _run(self, name, cmds):
        r = self.robot
        LOG.info(f"'{name}' 시작")
        err = ""
        try:
            for i, c in enumerate(cmds):
                if self._abort.is_set():
                    raise _Stop()
                self.state["msg"] = describe(c)
                if c["type"] == "comment":
                    LOG.info(f"  {describe(c)}")
                    continue
                LOG.info(f"  {i + 1}/{len(cmds)} {describe(c)}")
                ok, msg = self._exec(c)
                if not ok:
                    if self._abort.is_set():
                        raise _Stop()
                    raise RuntimeError(f"{i + 1}번 [{describe(c)}] {msg}")
        except _Stop:
            err = "중단됨 (정지 요청)"
            r.stop()
        except Exception as e:
            err = str(e)
            r.stop()
        finally:
            self.state.update(running=False, error=err, done=not err, msg="완료" if not err else "오류 정지")
            if err:
                LOG.error(f"'{name}' 정지: {err}")
            else:
                LOG.info(f"'{name}' 완료")

    def _exec(self, c):
        r, t = self.robot, c["type"]
        if t == "movej":
            return r.movej(c["jpos"], c.get("vel"), c.get("acc"), self._abort)
        if t == "movel":
            return r.movel(c["tpos"], c.get("vel"), c.get("acc"), self._abort)
        if t == "home":
            return r.go_home(self._abort)
        if t == "via":
            return r.via_move(c.get("dir", "in"), c.get("near"), self._abort, c.get("set", "@home"))
        if t == "do":
            return r.set_do(c["addr"], c["state"]), "DO 설정"
        if t == "vacuum":
            r.vacuum(c["action"])
            return True, ""
        if t == "gripper":
            r.gripper(c["action"])
            return True, ""
        if t == "wait":
            return self._wait_until(lambda: False, float(c["sec"]), None)
        if t == "wait_di":
            return self._wait_until(lambda: r.di(c["addr"]) == bool(c["state"]), float(c["timeout"]),
                                    f"DI{c['addr']} 대기 타임아웃 {c['timeout']}s")
        if t in ("plc_write", "wait_plc"):
            return False, f"단독 실행에서는 프로그램 안의 {t} 를 지원하지 않습니다"
        return True, ""

    def _wait_until(self, cond, timeout, msg):
        end = time.time() + timeout
        while time.time() < end:
            if self._abort.is_set():
                raise _Stop()
            op = self.robot.op_state()
            if op in FAULT_STATES:
                return False, f"로봇 이상 상태: {OP_NAMES.get(op, op)}"
            if cond():
                return True, ""
            time.sleep(0.03)
        return (True, "") if msg is None else (False, msg)


# ===================================================================== PLC (MC 3E)
BIT_PREFIX = ("SM", "SB", "DX", "DY", "TS", "TC", "CS", "CC", "X", "Y", "M", "L", "F", "V", "B", "S")
WORD_PREFIX = ("ZR", "SD", "SW", "TN", "CN", "D", "W", "R", "Z")
_DEV_RE = re.compile(r"^([A-Z]+)([0-9A-F]+)$")
_HEX_DEVICES = ("X", "Y", "B", "W", "SB", "SW", "DX", "DY")


def device_kind(dev: str) -> str:
    m = _DEV_RE.match(dev.strip().upper())
    if not m:
        raise ValueError(f"디바이스 형식 오류: {dev}")
    if m.group(1) in WORD_PREFIX:
        return "word"
    if m.group(1) in BIT_PREFIX:
        return "bit"
    raise ValueError(f"지원하지 않는 디바이스: {dev}")


def offset_device(dev: str, k: int) -> str:
    m = _DEV_RE.match(dev.strip().upper())
    if not m:
        raise ValueError(dev)
    pre, num = m.group(1), m.group(2)
    if pre in _HEX_DEVICES:
        return f"{pre}{int(num, 16) + k:X}"
    return f"{pre}{int(num) + k}"


class Plc:
    def __init__(self, ip, port, plctype="Q", commtype="binary"):
        self.ip, self.port, self.plctype, self.commtype = ip, int(port), plctype, commtype
        self.mc = None
        self.connected = False
        self.last_error = ""
        self._lock = threading.Lock()

    def connect(self) -> Tuple[bool, str]:
        if not HAVE_MC:
            return False, "pymcprotocol 패키지가 없습니다: pip install pymcprotocol"
        with self._lock:
            self._close()
            try:
                mc = pymcprotocol.Type3E(plctype=self.plctype)
                if self.commtype == "ascii":
                    mc.setaccessopt(commtype="ascii")
                mc.soc_timeout = 3
                mc.connect(self.ip, self.port)
                mc.batchread_wordunits("D0", 1)          # 프로토콜 응답 확인 (읽기만)
            except Exception as e:
                msg = (f"PLC 연결 실패 {self.ip}:{self.port} ({e}) - IP/포트, GX Works2 오픈 설정(TCP·MC·binary), "
                       "Studio 등 다른 프로그램이 같은 포트를 쓰고 있지 않은지 확인")
                return self._fail(msg)
            self.mc, self.connected, self.last_error = mc, True, ""
            return True, f"PLC 연결됨 {self.ip}:{self.port} ({self.plctype}, {self.commtype})"

    def _fail(self, msg):
        if msg != self.last_error:
            LOG.error(msg)
        self.last_error = msg
        return False, msg

    def _close(self):
        if self.mc is not None:
            try:
                self.mc.close()
            except Exception:
                pass
        self.mc, self.connected = None, False

    def close(self):
        with self._lock:
            self._close()

    def _lost(self, e):
        LOG.error(f"PLC 통신 오류: {e} → 연결 끊김, 재연결 시도")
        self._close()

    def read(self, dev: str) -> int:
        dev = dev.strip().upper()
        with self._lock:
            if not self.connected:
                raise ConnectionError("PLC 미연결")
            try:
                if device_kind(dev) == "bit":
                    return int(self.mc.batchread_bitunits(dev, 1)[0])
                return int(self.mc.batchread_wordunits(dev, 1)[0])
            except Exception as e:
                self._lost(e)
                raise ConnectionError(str(e))

    def write(self, dev: str, value: int) -> bool:
        dev = dev.strip().upper()
        with self._lock:
            if not self.connected:
                return False
            try:
                if device_kind(dev) == "bit":
                    self.mc.batchwrite_bitunits(dev, [1 if value else 0])
                else:
                    self.mc.batchwrite_wordunits(dev, [((int(value) & 0xFFFF) ^ 0x8000) - 0x8000])
                return True
            except Exception as e:
                self._lost(e)
                return False

    def write_block(self, dev: str, values) -> bool:
        dev = dev.strip().upper()
        with self._lock:
            if not self.connected:
                return False
            try:
                self.mc.batchwrite_wordunits(dev, [((int(v) & 0xFFFF) ^ 0x8000) - 0x8000 for v in values])
                return True
            except Exception as e:
                self._lost(e)
                return False


# ===================================================================== JOB / CHECK 핸드셰이크
class Gateway:
    def __init__(self, k2: dict, jobs: dict, plc: Plc, robot: Robot, runner: Runner, check_mode="manual",
                 poll_s=0.05):
        self.k = _Obj(k2)
        self.jobs = jobs
        self.plc, self.robot, self.runner = plc, robot, runner
        self.check_mode = check_mode
        self.poll_s = poll_s
        self.out = {}
        self.state, self.detail = "IDLE", ""
        self.prev_req = None
        self.req = 0
        self.cycle_id = self.job_code = 0
        self.started = 0.0
        self.c = {"state": "IDLE", "prev_req": None, "pending": 0, "result": 0}
        self._stop = threading.Event()
        self._last_ready_why = None
        self._plc_was = False
        self._next_conn = 0.0

    # ------------------------------------------------ 출력 (값이 바뀔 때만 씀)
    def _w(self, dev, val, force=False):
        if not dev:
            return
        val = int(val)
        if not force and self.out.get(dev) == val:
            return
        if self.plc.write(dev, val):
            self.out[dev] = val

    def _r(self, dev) -> int:
        return self.plc.read(dev) & 0xFFFF

    def log(self, msg, err=False):
        (LOG.error if err else LOG.info)(msg)

    # ------------------------------------------------ 루프
    def stop(self):
        self._stop.set()

    def loop(self):
        self.log(f"JOB 감시 시작 - REQ {self.k.job_req}, READY {self.k.job_ready}"
                 f"{', CHECK ' + self.k.vsn_req if self.k.check_enabled else ''} (Ctrl+C 로 종료)")
        while not self._stop.is_set():
            try:
                self.step()
            except ConnectionError:
                pass
            except Exception as e:
                LOG.exception(f"처리 오류: {e}")
            self._stop.wait(self.poll_s)

    def step(self):
        k, plc = self.k, self.plc
        if not plc.connected:
            if self._plc_was:
                self._plc_was = False
                if self.state == "BUSY":
                    self.runner.stop()
                    self.robot.stop()
                    self._to_error("JOB 실행 중 PLC 통신 끊김 → 로봇 정지")
            if time.time() >= self._next_conn:
                self._next_conn = time.time() + 2.0
                ok, msg = plc.connect()
                if ok:
                    self.log(msg)
            if not plc.connected:
                return
        if not self._plc_was:                 # (재)연결 → 출력 다시 쓰기, 남은 요청은 엣지 대기
            self._plc_was = True
            self.out.clear()
            self.prev_req = None
            self.c.update(state="IDLE", prev_req=None, pending=0)

        self.req = 1 if self._r(k.job_req) else 0
        first = self.prev_req is None
        rise = self.prev_req == 0 and self.req == 1
        self.prev_req = self.req

        if first and self.req == 1 and self.state == "IDLE":
            cyc, code = self._r(k.cycle_id), self._r(k.job_code)
            if self._r(k.job_done) == 1 and self._r(k.echo_cycle_id) == cyc and self._r(k.echo_job_code) == code:
                self.cycle_id, self.job_code, self.state = cyc, code, "DONE"
                self.log(f"시작 시 JOB {code} 완료(DONE) 남아 있음 - PLC 소비(REQ OFF) 대기")
            else:
                self._to_error("시작 시 JOB_REQ 가 이미 ON - 실행 안 함. PLC 에서 REQ 를 내렸다가 다시 요청하세요")

        if self.state == "BUSY":
            if self.req == 0:
                self.runner.stop()
                self._to_error("DONE 전에 JOB_REQ 가 내려감 → 로봇 정지")
            else:
                self._check_busy()
        elif self.state == "DONE":
            if self.req == 0:
                self.log("PLC 가 DONE 소비 (REQ OFF) → DONE 0, Echo 0, READY 1")
                self.state = "IDLE"
                if k.echo_clear_on_idle:
                    self._w(k.job_done, 0)
                    self._w(k.echo_cycle_id, 0)
                    self._w(k.echo_job_code, 0)
        elif self.state == "ERROR":
            if self.req == 0:
                self.log("오류 해제 - PLC 가 REQ OFF")
                self.state, self.detail = "IDLE", ""
                if k.echo_clear_on_idle:
                    self._w(k.echo_cycle_id, 0)
                    self._w(k.echo_job_code, 0)
        elif self.state == "IDLE" and rise:
            self._start_job()

        self._write_outputs()
        if k.check_enabled:
            self._check_step()

    def _start_job(self):
        k = self.k
        self.cycle_id, self.job_code = self._r(k.cycle_id), self._r(k.job_code)
        self._w(k.echo_cycle_id, self.cycle_id)           # Echo 는 받자마자 (오류 응답도 어느 요청인지 확인 가능)
        self._w(k.echo_job_code, self.job_code)
        code = str(self.job_code)
        job = self.jobs.get(code)
        self.log(f"JOB 요청 {code} {job['name'] if job else '?'} / CYCLE_ID {self.cycle_id}")
        if not job:
            return self._to_error(f"내보낸 JOB 에 없는 JOB_CODE {code} (있는 것: {', '.join(self.jobs)})")
        ok, msg = self.runner.start(f"JOB {code}", job["commands"])
        if not ok:
            return self._to_error(msg)
        self.log(msg)
        self.state, self.started = "BUSY", time.time()

    def _check_busy(self):
        tmo = int((self.k.job_timeouts_ms or {}).get(str(self.job_code), 0) or 0)
        if tmo > 0 and (time.time() - self.started) * 1000 > tmo:
            self.runner.stop()
            self.robot.stop()
            return self._to_error(f"JOB {self.job_code} {tmo}ms 초과 → 정지 (자동 재시도 없음)")
        if self.runner.running:
            return
        st = self.runner.state
        if st.get("done"):
            self.state = "DONE"
            self.log(f"JOB {self.job_code} 완료 ({time.time() - self.started:.1f}s) → BUSY 0, DONE 1")
        else:
            self._to_error(st.get("error") or "실행 중단")

    def _to_error(self, detail):
        self.state, self.detail = "ERROR", detail
        self.log(f"JOB 오류: {detail} (자동 재시도 없음, PLC 가 REQ 를 내리면 해제)", err=True)

    def _write_outputs(self):
        k = self.k
        ready = 0
        if self.state == "IDLE" and self.req == 0 and not self.runner.running:
            why = self.robot.ready_reason()
            ready = 0 if why else 1
            if why != self._last_ready_why:
                self._last_ready_why = why
                if why:
                    self.log(f"READY=0: {why}", err=True)
                else:
                    self.log("READY=1 (JOB 요청 대기)")
        if not ready:
            self._w(k.job_ready, 0)            # READY=0 → BUSY=1 순서
        self._w(k.job_busy, 1 if self.state == "BUSY" else 0)
        self._w(k.job_done, 1 if self.state == "DONE" else 0)
        self._w(getattr(k, "job_error", ""), 1 if self.state == "ERROR" else 0)
        if ready:
            self._w(k.job_ready, 1)            # DONE=0·Echo 0 뒤에 READY=1

    # ------------------------------------------------ CHECK
    def check_result(self, result: int) -> Tuple[bool, str]:
        if self.c["state"] != "JUDGING":
            return False, f"검사 요청 대기 중이 아님 (상태 {self.c['state']})"
        self.c["pending"] = int(result)
        return True, f"CHECK 결과 {RESULT_NAMES[int(result)]} 게시"

    def _check_step(self):
        k, h = self.k, self.c
        req = 1 if self._r(k.vsn_req) else 0
        ack = 1 if self._r(k.vsn_ack) else 0
        first = h["prev_req"] is None
        rise = h["prev_req"] == 0 and req == 1
        h["prev_req"] = req
        if first and req == 1:
            cyc = self._r(k.vsn_cycle_id)
            if self._r(k.vsn_done) == 1 and self._r(k.vsn_echo_cycle_id) == cyc:
                h.update(state="POSTED", cycle_id=cyc, result=self._r(k.vsn_result))
                self.log(f"CHECK: 시작 시 결과 {RESULT_NAMES.get(h['result'], h['result'])} 남아 있음 - ACK 대기")
            else:
                h["state"] = "WAIT_REQ_OFF"
                self.log("CHECK: 시작 시 VSN_REQ 가 이미 ON - 실행 안 함, PLC 리셋 후 다시 요청", err=True)
        s = h["state"]
        if s == "IDLE":
            if rise:
                h.update(cycle_id=self._r(k.vsn_cycle_id), check_id=self._r(k.vsn_check_id),
                         attempt=self._r(k.vsn_attempt), state="JUDGING", pending=0, result=0, t=time.time())
                self._w(k.vsn_ready, 0)
                self.log(f"CHECK 요청: CHECK {h['check_id']} / CYCLE_ID {h['cycle_id']} / ATTEMPT {h['attempt']}")
                if self.check_mode == "manual":
                    print("\n>>> Camera1 CHECK 판정 입력: p = PASS, n = NG, e = ERROR (Enter)\n", flush=True)
            else:
                self._w(k.vsn_ready, 1 if req == 0 and ack == 0 else 0)
            return
        if s == "JUDGING":
            if req == 0:
                self.log("CHECK: 결과 게시 전에 VSN_REQ 가 내려감 (PLC 리셋) → 취소", err=True)
                return self._check_idle()
            if self.check_mode == "pass":
                h["pending"] = 1
            elif self.check_mode == "ng":
                h["pending"] = 2
            if h["pending"]:
                h["result"] = h["pending"]
                self._post_check()
                h["state"] = "POSTED"
                self.log(f"CHECK 결과 {RESULT_NAMES[h['result']]} 게시 ({time.time() - h['t']:.1f}s)")
            return
        if s == "POSTED":
            if ack == 1:
                self._w(k.vsn_done, 0)
                h["state"] = "ACKED"
                self.log("CHECK: PLC ACK=1 → DONE=0")
            elif req == 0:
                self.log("CHECK: ACK 없이 VSN_REQ 가 내려감 (PLC 리셋) → 결과 지움", err=True)
                self._check_idle()
            return
        if s == "ACKED":
            if ack == 0 and req == 0:
                self._check_idle()
                self.log("CHECK: ACK=0 → Echo·RESULT 0, READY=1")
            return
        if s == "WAIT_REQ_OFF":
            self._w(k.vsn_ready, 0)
            if req == 0 and ack == 0:
                self._check_idle()

    def _post_check(self):
        k, h = self.k, self.c
        vals = [0, 1, h["cycle_id"], h["check_id"], h["attempt"], h["result"]]
        devs = [getattr(k, x) for x in CHECK_OUT_BLOCK]
        try:
            contiguous = all(devs[i] == offset_device(devs[0], i) for i in range(len(devs)))
        except ValueError:
            contiguous = False
        if contiguous and self.plc.write_block(devs[0], vals):
            self.out.update(dict(zip(devs, vals)))
            return
        for d, v in list(zip(devs, vals))[2:] + [(devs[0], 0), (devs[1], 1)]:   # Echo·RESULT 먼저, DONE 나중
            self._w(d, v)

    def _check_idle(self):
        k = self.k
        for key in ("vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id", "vsn_echo_attempt", "vsn_result"):
            self._w(getattr(k, key), 0)
        self._w(k.vsn_ready, 1)
        self.c.update(state="IDLE", pending=0)

    # ------------------------------------------------ 종료
    def shutdown(self):
        """READY 를 내려서 PLC 가 새 요청을 보내지 않게"""
        if self.plc.connected:
            self._w(self.k.job_ready, 0, force=True)
            if self.k.check_enabled:
                self._w(self.k.vsn_ready, 0, force=True)


# ===================================================================== 실행
def load_data(path=None) -> dict:
    with open(path or os.path.join(HERE, "job_data.json"), encoding="utf-8") as f:
        return json.load(f)


def setup_log(log_dir=None):
    log_dir = log_dir or os.path.join(HERE, "logs")
    os.makedirs(log_dir, exist_ok=True)
    fn = os.path.join(log_dir, f"standalone_{time.strftime('%Y%m%d')}.log")
    LOG.setLevel(logging.INFO)
    LOG.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(fn, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    LOG.addHandler(fh)
    LOG.addHandler(sh)
    return fn


def show(data):
    print(f"내보낸 시각 {data.get('exported')} / 프로젝트 {data.get('project')} / 로봇 {data['robot']['rid']} "
          f"{data['robot']['ip']} / PLC {data['plc']['ip']}:{data['plc']['port']}")
    for code, j in data["jobs"].items():
        print(f"\n== JOB {code} {j['name']} ({j['file']}, 명령 {len(j['commands'])}개)")
        for i, c in enumerate(j["commands"], 1):
            print(f"  {i:3d}. {describe(c)}")


def _console(gw: Gateway, stop_evt):
    while not stop_evt.is_set():
        try:
            line = input()
        except (EOFError, KeyboardInterrupt):
            return
        cmd = line.strip().lower()
        res = {"p": 1, "pass": 1, "n": 2, "ng": 2, "e": 3, "error": 3}.get(cmd)
        if res:
            ok, msg = gw.check_result(res)
            (LOG.info if ok else LOG.warning)(msg)
        elif cmd in ("s", "status"):
            print(f"JOB {gw.state} {gw.detail} / CHECK {gw.c['state']} / 로봇 op={OP_NAMES.get(gw.robot.op_state())} "
                  f"/ 실행 {gw.runner.state.get('msg')}", flush=True)
        elif cmd:
            print("명령: p/n/e = CHECK 판정, s = 상태, Ctrl+C = 종료", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="K2 로봇 단독 실행 (Indy Studio Export)")
    ap.add_argument("--plc-ip")
    ap.add_argument("--plc-port", type=int)
    ap.add_argument("--robot-ip")
    ap.add_argument("--check", choices=("manual", "pass", "ng"), help="CHECK 판정 방식 (기본: 내보낸 설정)")
    ap.add_argument("--job", help="PLC 없이 이 JOB 을 한 번만 실행 (예: 201)")
    ap.add_argument("--sim-robot", action="store_true", help="가상 로봇 사용 (실기 미동작)")
    ap.add_argument("--show", action="store_true", help="JOB 명령 목록만 출력")
    ap.add_argument("--yes", action="store_true", help="--job 실행 확인 질문 생략")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    data = load_data()
    if a.show:
        show(data)
        return 0
    rc = dict(data["robot"])
    if a.robot_ip:
        rc["ip"] = a.robot_ip
    pc = dict(data["plc"])
    if a.plc_ip:
        pc["ip"] = a.plc_ip
    if a.plc_port:
        pc["port"] = a.plc_port
    fn = setup_log()
    LOG.info(f"=== K2 단독 실행 v{VERSION} (내보낸 시각 {data.get('exported')}, 프로젝트 {data.get('project')}) 로그: {fn}")

    stop_evt = threading.Event()
    robot = Robot(rc, sim=a.sim_robot)
    runner = Runner(robot)
    gw = None

    def on_signal(signum, frame):
        if stop_evt.is_set():
            return
        LOG.warning("종료 요청 (Ctrl+C) → 로봇 정지, READY 0")
        stop_evt.set()
        runner.stop()
        robot.stop()
        if gw is not None:
            gw.stop()
    signal.signal(signal.SIGINT, on_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, on_signal)

    ok, msg = robot.connect()
    (LOG.info if ok else LOG.error)(msg)
    if not ok:
        return 2

    try:
        if a.job:
            job = data["jobs"].get(str(a.job))
            if not job:
                LOG.error(f"JOB {a.job} 없음 (있는 것: {', '.join(data['jobs'])})")
                return 2
            if not a.yes:
                ans = input(f"PLC 없이 JOB {a.job} {job['name']} 을(를) 바로 실행합니다. 주변 확인 후 y 입력: ")
                if ans.strip().lower() != "y":
                    return 0
            ok, msg = runner.start(f"JOB {a.job}", job["commands"])
            (LOG.info if ok else LOG.error)(msg)
            if not ok:
                return 3
            while runner.running and not stop_evt.is_set():
                time.sleep(0.1)
            runner.join(5)
            return 0 if runner.state.get("done") else 3

        plc = Plc(pc["ip"], pc["port"], pc.get("plctype", "Q"), pc.get("commtype", "binary"))
        gw = Gateway(data["k2"], data["jobs"], plc, robot, runner, a.check or data["k2"].get("check_mode", "manual"),
                     poll_s=max(20, int(pc.get("poll_ms", 50))) / 1000.0)
        LOG.warning(f"PLC {pc['ip']}:{pc['port']} 사용 - Studio 를 같은 포트로 동시에 켜 두지 마세요")
        for code, j in data["jobs"].items():
            if not int((data["k2"].get("job_timeouts_ms") or {}).get(code, 0) or 0):
                LOG.warning(f"JOB {code} 제한시간 미설정 (job_data.json k2.job_timeouts_ms)")
        if gw.check_mode == "manual" and data["k2"].get("check_enabled"):
            threading.Thread(target=_console, args=(gw, stop_evt), daemon=True).start()
            LOG.info("CHECK 판정은 이 창에서 p/n/e + Enter (s = 상태)")
        gw.loop()
        return 0
    finally:
        runner.stop()
        runner.join(3)
        robot.stop()
        if gw is not None:
            try:
                gw.shutdown()
            except Exception:
                pass
            gw.plc.close()
        robot.close()
        LOG.info("=== 종료")


if __name__ == "__main__":
    sys.exit(main())
