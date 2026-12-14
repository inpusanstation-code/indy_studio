"""
로봇 1대 제어 (IndyDCP3 래퍼)
-----------------------------
- 연결/해제, 상태 캐시(백그라운드 폴링), 검증된 movej/movel, DO/DI, 복구, 긴급 HOME
- 모든 이동은 SafetyValidator를 먼저 통과해야 컨트롤러로 전송됨
- 프로그램 실행 중에는 자동 Recover 하지 않음 (충돌 후 자동 재가동 방지)
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable, List, Optional, Tuple

from .config import RobotConfig
from .log import LOG
from .safety import Check, Kinematics, SafetyValidator, fmt_q
from .tcp import flange_to_tcp, norm_tcp, tcp_to_flange
from .sim_indy import SimIndy

try:
    from neuromeka import IndyDCP3, JointBaseType, TaskBaseType, StopCategory
    HAVE_NEUROMEKA = True
except Exception:  # 라이브러리 없으면 시뮬레이션만 가능
    IndyDCP3 = None
    HAVE_NEUROMEKA = False

    class JointBaseType:
        ABSOLUTE, RELATIVE = 0, 1

    class TaskBaseType:
        ABSOLUTE, RELATIVE, TCP = 0, 1, 2

    class StopCategory:
        CAT0, CAT1, CAT2 = 0, 1, 2

OP_NAMES = {0: "SYSTEM_OFF", 1: "SYSTEM_ON", 2: "VIOLATE", 3: "RECOVER_HARD", 4: "RECOVER_SOFT",
            5: "IDLE", 6: "MOVING", 7: "TEACHING", 8: "COLLISION", 9: "STOP_AND_OFF",
            10: "COMPLIANCE", 11: "BRAKE_CONTROL", 12: "SYSTEM_RESET", 13: "SYSTEM_SWITCH",
            15: "VIOLATE_HARD", 16: "MANUAL_RECOVER", 17: "TELE_OP", 18: "TRAJ_MOVING"}
FAULT_STATES = {2, 8, 9, 15}
NEED_RECOVER = {0, 2, 3, 4, 8, 9, 15, 16}

JOINT_TOL = 0.5     # deg
POS_TOL = 1.0       # mm
ORI_TOL = 0.5       # deg


class Aborted(Exception):
    pass


CTRL_SIM_MSG = ("컨트롤러가 Indy 시뮬레이션 모드(파란불)입니다 - 실제 로봇이 움직이지 않으므로 실행을 막습니다. "
                "Conty/티치펜던트에서 끄거나 연결 탭의 '컨트롤러 시뮬레이션 해제'를 누르세요")


EMG_STATES = {2, 3, 15}   # VIOLATE / RECOVER_HARD / VIOLATE_HARD: 이때 sim_mode 값은 믿지 않음


def violation_msg(v: str) -> str:
    if "EMG" in (v or "").upper():
        return ("컨트롤러가 비상정지 회로 열림(EMG Button Activated)으로 보고합니다 - 버튼이 멀쩡하면 "
                "판넬 안전 릴레이 리셋·컨트롤 박스 Safety I/O 비상정지 입력·티치펜던트 커넥터를 확인한 뒤 Recover")
    return f"컨트롤러 안전 위반: {v} - 원인 해결 후 Recover"


def _blocked_set_simulation_mode(*a, **k):
    """이 앱은 실제 컨트롤러를 Indy 시뮬레이션 모드로 바꾸지 않는다 (켜면 실기가 안 움직임)"""
    raise PermissionError("Indy Studio는 컨트롤러 시뮬레이션 모드를 켜지 않습니다")


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0


class RobotController:
    def __init__(self, cfg: RobotConfig):
        self.cfg = cfg
        self.rid = cfg.rid
        self.indy = None
        self.connected = False
        self.validator = SafetyValidator(cfg.safety, None)
        self._status = {}
        self._io = {"di": {}, "do": {}}
        self._poll_thread = None
        self._poll_stop = threading.Event()
        self.motion_lock = threading.RLock()     # 이동 명령 직렬화
        self.owner = None                        # None | "program" | "jog" | "home"
        self._abort_hooks: List[Callable] = []   # 긴급정지 시 호출 (executor, jog)
        self.last_error = ""
        self.ctrl_sim = False                    # 실제 컨트롤러가 Indy 시뮬레이션 모드(sim_mode)인지
        self.hw_connected = None                 # 컨트롤러가 보고하는 로봇 본체 연결 여부
        self.violation = ""                      # 컨트롤러 위반 문자열 (VIOLATE 계열일 때만)
        self._viol_t = 0.0

    # ============================================================ 연결
    def connect(self) -> Tuple[bool, str]:
        self.disconnect()
        if not self.cfg.enabled:                 # 다른 팀 로봇: 컨트롤러에 접속 자체를 하지 않음
            return False, "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        try:
            if self.cfg.simulation:
                self.indy = SimIndy(self.cfg.ip, self.cfg.index)
            else:
                if not HAVE_NEUROMEKA:
                    return False, "neuromeka 패키지가 없습니다: pip install neuromeka"
                self.indy = IndyDCP3(self.cfg.ip, index=self.cfg.index)
                # 실수로라도 컨트롤러 시뮬레이션 모드를 켜지 못하게 막음 (끄기는 disable_controller_sim 으로만)
                self._real_set_sim = self.indy.set_simulation_mode
                self.indy.set_simulation_mode = _blocked_set_simulation_mode
            rd = self.indy.get_robot_data()       # 통신 확인
            if "q" not in rd:
                raise RuntimeError(f"응답 이상: {rd}")
        except Exception as e:
            self.indy = None
            return False, f"연결 실패 ({self.cfg.ip}): {e}"

        self.connected = True
        self._update_ctrl_flags(rd, log=True)
        self._read_limits()
        self.validator = SafetyValidator(self.cfg.safety, Kinematics(self._ik_tcp, self._fk_tcp))
        self._poll_stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        mode = "앱 내부 가상 로봇 - 컨트롤러 미접속" if self.cfg.simulation else self.cfg.ip
        LOG.info(self.rid, f"연결됨 ({mode}) op={OP_NAMES.get(rd.get('op_state'), rd.get('op_state'))}")
        return True, "연결됨"

    # ------------------------------------------------------------ TCP (앱 좌표 = TCP, 컨트롤러 = 플랜지)
    @property
    def tcp(self) -> List[float]:
        return norm_tcp(getattr(self.cfg, "tcp", None))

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

    def flange_p(self) -> Optional[List[float]]:
        try:
            return [float(x) for x in self.indy.get_robot_data()["p"][:6]]
        except Exception:
            return self._status.get("pf")

    def disconnect(self):
        self._poll_stop.set()
        if self._poll_thread:
            self._poll_thread.join(timeout=1.0)
        self._poll_thread = None
        if self.connected:
            LOG.info(self.rid, "연결 해제")
        self.connected = False
        self.indy = None
        self._status = {}

    def _read_limits(self):
        s = self.cfg.safety
        if not s.read_limits_from_controller:
            return
        lo = hi = None
        try:
            r = self.indy.get_joint_limit_config()
            lim = r.get("joint_pos_limits", {})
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
            LOG.info(self.rid, f"컨트롤러 관절한계 적용: 하한 {fmt_q(s.joint_lower)} 상한 {fmt_q(s.joint_upper)}")
        else:
            LOG.warn(self.rid, "컨트롤러 관절한계 읽기 실패 → 설정값 사용")

    # ============================================================ 상태
    def _poll_loop(self):
        k = 0
        while not self._poll_stop.is_set():
            try:
                rd = self.indy.get_robot_data()
                self._status = {
                    "q": [round(float(x), 2) for x in rd.get("q", [])[:6]],
                    "p": [round(float(x), 2) for x in self.to_tcp([float(v) for v in rd.get("p", [])[:6]])] if len(rd.get("p", [])) >= 6 else [],
                    "pf": [round(float(x), 2) for x in rd.get("p", [])[:6]],
                    "op_state": rd.get("op_state", -1),
                    "t": time.time(),
                }
                self._update_ctrl_flags(rd)
                if k % 2 == 0:
                    self._io["di"] = self._sig_dict(self.indy.get_di())
                    self._io["do"] = self._sig_dict(self.indy.get_do())
            except Exception as e:
                self._status = {**self._status, "comm_error": str(e)}
            k += 1
            self._poll_stop.wait(0.1)

    def _update_ctrl_flags(self, rd: dict, log: bool = False):
        """실제 컨트롤러의 sim_mode / is_robot_connected 감시 (앱 내부 가상 로봇은 해당 없음)"""
        if self.cfg.simulation:
            self.ctrl_sim, self.hw_connected = False, None
            return
        was = self.ctrl_sim
        op = rd.get("op_state", -1)
        if op in EMG_STATES:
            # 비상정지 등 위반 중 Recover 하면 컨트롤러가 몇 초간 sim_mode=True 를 돌려줌 (2026-12-14 R2 실측)
            # → 이때는 시뮬레이션으로 보지 않고 위반 내용을 보여 준다
            now = time.time()
            if log or now - self._viol_t > 1.0:
                self._viol_t = now
                try:
                    v = (self.indy.get_violation_data() or {}).get("violation_str", "") or ""
                except Exception:
                    v = ""
                if v and v != self.violation:
                    LOG.error(self.rid, violation_msg(v))
                self.violation = v
            self.ctrl_sim = False
        else:
            self.violation = ""
            self.ctrl_sim = bool(rd.get("sim_mode", False))
        hw = rd.get("is_robot_connected")
        self.hw_connected = None if hw is None else bool(hw)
        if self.ctrl_sim and (log or not was):
            LOG.error(self.rid, CTRL_SIM_MSG)
        elif was and not self.ctrl_sim:
            LOG.info(self.rid, "컨트롤러 시뮬레이션 모드 해제 확인 - 실기 동작 가능")
        if log and self.hw_connected is False:
            LOG.warn(self.rid, "컨트롤러가 로봇 본체 미연결(is_robot_connected=False)로 보고합니다")

    def motion_block_reason(self) -> str:
        """실제 로봇을 움직일 수 없는 이유 (빈 문자열 = 가능)"""
        if self.violation:
            return violation_msg(self.violation)
        if self.ctrl_sim:
            return CTRL_SIM_MSG
        return ""

    def disable_controller_sim(self) -> Tuple[bool, str]:
        """사람이 버튼으로 요청할 때만: 컨트롤러 시뮬레이션 모드 끄기 (켜는 기능은 없음)"""
        if not self.connected or self.cfg.simulation:
            return False, "실제 로봇에 연결된 상태에서만 사용"
        if self.owner:
            return False, f"{self.owner} 동작 중"
        try:
            self._real_set_sim(False)
            time.sleep(0.3)
            self._update_ctrl_flags(self.indy.get_robot_data())
        except Exception as e:
            return False, f"해제 실패: {e}"
        return (not self.ctrl_sim), ("시뮬레이션 모드 해제됨" if not self.ctrl_sim else "아직 시뮬레이션 모드 - 컨트롤러에서 직접 해제하세요")

    @staticmethod
    def _sig_dict(r) -> dict:
        out = {}
        for s in (r or {}).get("signals", []):
            st = s.get("state", 0)
            # DigitalState: OFF=0, ON=1, UNUSED=2 (proto enum)
            out[int(s.get("address", 0))] = (st == 1 or st is True or st == "ON_STATE")
        return out

    def status(self) -> dict:
        st = dict(self._status)
        op = st.get("op_state", -1)
        st.update({
            "rid": self.rid, "name": self.cfg.name, "ip": self.cfg.ip,
            "connected": self.connected, "simulation": self.cfg.simulation,
            "op_name": OP_NAMES.get(op, str(op)) if self.connected else "-",
            "fault": op in FAULT_STATES, "owner": self.owner or "",
            "last_error": self.last_error,
            "ctrl_sim": self.ctrl_sim, "hw_connected": self.hw_connected,
            "violation": self.violation,
        })
        return st

    def io_state(self) -> dict:
        return {"di": {str(k): v for k, v in self._io["di"].items()},
                "do": {str(k): v for k, v in self._io["do"].items()}}

    def di(self, addr: int) -> bool:
        return bool(self._io["di"].get(int(addr), False))

    def current_q(self) -> Optional[List[float]]:
        try:
            return [float(x) for x in self.indy.get_robot_data()["q"][:6]]
        except Exception:
            return self._status.get("q")

    def current_p(self) -> Optional[List[float]]:
        try:
            return self.to_tcp([float(x) for x in self.indy.get_robot_data()["p"][:6]])
        except Exception:
            return self._status.get("p")

    def op_state(self) -> int:
        try:
            return int(self.indy.get_robot_data().get("op_state", -1))
        except Exception:
            return -1

    def _require(self):
        if not self.cfg.enabled:
            raise ConnectionError("이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)")
        if not self.connected or self.indy is None:
            raise RuntimeError("로봇 미연결")

    # ============================================================ 긴급정지 훅
    def add_abort_hook(self, fn):
        if fn not in self._abort_hooks:
            self._abort_hooks.append(fn)

    def remove_abort_hook(self, fn):
        if fn in self._abort_hooks:
            self._abort_hooks.remove(fn)

    def _fire_abort_hooks(self):
        for fn in list(self._abort_hooks):
            try:
                fn()
            except Exception:
                pass

    # ============================================================ 이동 (검증 포함)
    def validate_movej(self, q, vel=None, acc=None) -> Check:
        return self.validator.check_movej(self.current_q() if self.connected else None, q, vel, acc)

    def validate_movel(self, p, vel=None, acc=None) -> Check:
        return self.validator.check_movel(self.current_q() if self.connected else None, p, vel, acc)

    def movej(self, q, vel=None, acc=None, abort: Optional[threading.Event] = None) -> Tuple[bool, str]:
        self._require()
        blk = self.motion_block_reason()
        if blk:
            return False, blk
        chk = self.validate_movej(q, vel, acc)
        if not chk.ok:
            return False, "movej 거부 - " + chk.summary()
        for w in chk.warnings:
            LOG.warn(self.rid, f"movej {w}")
        with self.motion_lock:
            r = self.indy.movej(list(q), base_type=JointBaseType.ABSOLUTE,
                                vel_ratio=chk.vel, acc_ratio=chk.acc)
            self._check_resp(r, "movej")
            return self.wait_done("joint", q, abort)

    # ------------------------------------------------------------ HOME (경유점 포함)
    def home_via_plan(self, q=None) -> list:
        """HOME 으로 가기 전에 거칠 경유점 목록.
        - 경유 끔/경유점 없음 → []
        - 지금 HOME 근처 (모든 관절 home_via_skip_deg 이내) → [] (경유 생략)
        - 어떤 경유점 근처에 있으면 그 다음 경유점부터 (거꾸로 되돌아가지 않음)"""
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

    def via_list(self, vset: str = "@home"):
        """경유점 목록: @home = HOME 경유점 목록, 그 밖 = 이름 붙인 경유점 하나. 없으면 None"""
        c = self.cfg
        if not vset or vset == "@home":
            v = [list(map(float, x)) for x in (c.home_via or []) if len(x) == 6]
            return v or None
        for x in (getattr(c, "vias", None) or []):
            if x.get("name") == vset and len(x.get("q") or []) == 6:
                return [list(map(float, x["q"]))]
        return None

    def via_speed(self, vset: str = "@home"):
        """경유 이동 속도·가속 %: 이름 붙인 경유점에 따로 적었으면 그 값, 비었으면 HOME 경유점의 공통 경유 속도·가속.
        (최대 속도 제한은 check_movej/movej 의 clamp_speed 가 그대로 적용)"""
        c = self.cfg
        vel, acc = c.home_via_vel, c.home_via_acc
        if vset and vset != "@home":
            for x in (getattr(c, "vias", None) or []):
                if x.get("name") == vset:
                    try:
                        if x.get("vel") not in (None, "", 0):
                            vel = int(x["vel"])
                        if x.get("acc") not in (None, "", 0):
                            acc = int(x["acc"])
                    except (TypeError, ValueError):
                        pass
                    break
        return vel, acc

    def via_plan(self, direction: str = "in", q=None, near=None, vset: str = "@home") -> list:
        """교시점 '경유' 이동: 안전 설정의 경유점 목록을 거침.
        in(경유 구역 점으로 들어감) = 목록 거꾸로 (HOME 쪽 → 작업 쪽), out = 목록 순서.
        이미 어떤 경유점 근처면 그 다음부터, in 이고 이미 목표점 근처(150 mm)면 생략"""
        c = self.cfg
        vias = self.via_list(vset) or []
        if direction != "out":
            vias = vias[::-1]
        if not vias:
            return []
        q = q if q is not None else (self.current_q() if self.connected else None)
        if q is None:
            return vias
        if near is not None and direction != "out":
            kin = getattr(self.validator, "kin", None)
            p = kin.fk(q) if kin is not None else None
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

    def via_move(self, direction: str = "in", near=None, abort: Optional[threading.Event] = None,
                 vset: str = "@home") -> Tuple[bool, str]:
        c = self.cfg
        if self.via_list(vset) is None:
            return False, ("HOME 경유점이 없습니다 → 안전 설정 탭 'HOME 경유점'에서 교시하세요" if vset in ("", "@home") else
                           f"경유점 '{vset}' 이(가) 없습니다 → 안전 설정 탭 '이름 붙인 경유점'에서 확인하세요")
        vias = self.via_plan(direction, None, near, vset)
        if not vias:
            return True, "경유 생략 (이미 근처)"
        q = self.current_q()
        vel, acc = self.via_speed(vset)
        for k, v in enumerate(vias):                 # 출발 전에 전 구간 검증
            chk = self.validator.check_movej(q, v, vel, acc)
            if not chk.ok:
                return False, f"경유점 경로 거부 ({k + 1}번째) - {chk.summary()}"
            q = chk.end_q if chk.end_q is not None else v
        for k, v in enumerate(vias):
            ok, msg = self.movej(v, vel, acc, abort)
            if not ok:
                return False, f"경유점 이동 실패: {msg}"
        LOG.info(self.rid, f"경유점 {len(vias)}개 통과 ({'들어감' if direction != 'out' else '나옴'})")
        return True, f"경유점 {len(vias)}개 통과"

    def go_home(self, abort: Optional[threading.Event] = None) -> Tuple[bool, str]:
        """HOME 이동. 경유점이 있으면 순서대로 거친 뒤 HOME (경유 이동 전에 전체 경로를 먼저 검사)"""
        c = self.cfg
        vias = self.home_via_plan()
        if vias:
            q = self.current_q()
            segs = vias + [list(c.home_jpos)]
            for k, tgt in enumerate(segs):          # 출발 전에 전 구간 검증 → 중간에 거부돼 어정쩡하게 서지 않게
                last = k == len(segs) - 1
                chk = self.validator.check_movej(q, tgt, c.home_vel if last else c.home_via_vel,
                                                 c.home_acc if last else c.home_via_acc)
                if not chk.ok:
                    return False, f"HOME 경유 경로 거부 ({'HOME' if last else f'경유점 {len(c.home_via) - len(vias) + k + 1}'}) - {chk.summary()}"
                q = chk.end_q if chk.end_q is not None else tgt
            for k, v in enumerate(vias):
                n = len(c.home_via) - len(vias) + k + 1
                ok, msg = self.movej(v, c.home_via_vel, c.home_via_acc, abort)
                if not ok:
                    return False, f"HOME 경유점 {n} 이동 실패: {msg}"
                LOG.info(self.rid, f"HOME 경유점 {n}/{len(c.home_via)} 통과")
        ok, msg = self.movej(c.home_jpos, c.home_vel, c.home_acc, abort)
        if ok and vias:
            msg = f"{msg} (경유점 {len(vias)}개 거침)"
        return ok, msg

    def movel(self, p, vel=None, acc=None, abort: Optional[threading.Event] = None) -> Tuple[bool, str]:
        self._require()
        blk = self.motion_block_reason()
        if blk:
            return False, blk
        chk = self.validate_movel(p, vel, acc)
        if not chk.ok:
            return False, "movel 거부 - " + chk.summary()
        for w in chk.warnings:
            LOG.warn(self.rid, f"movel {w}")
        with self.motion_lock:
            r = self.indy.movel(self.to_flange(list(p)), base_type=TaskBaseType.ABSOLUTE,
                                vel_ratio=chk.vel, acc_ratio=chk.acc)
            self._check_resp(r, "movel")
            return self.wait_done("task", p, abort)

    def _check_resp(self, r, what):
        if isinstance(r, dict) and r.get("error"):
            raise RuntimeError(f"{what} 실패: {r.get('error')}")
        code = r.get("code") if isinstance(r, dict) else None
        if code not in (None, 0, "0"):
            LOG.warn(self.rid, f"{what} 응답 code={code} msg={r.get('msg')}")

    def _at_target(self, kind, target) -> bool:
        if kind == "joint":
            q = self.current_q()
            return q is not None and all(abs(q[i] - target[i]) <= JOINT_TOL for i in range(6))
        p = self.current_p()
        if p is None:
            return False
        if math.dist(p[:3], target[:3]) > POS_TOL:
            return False
        return all(abs(_ang(p[3 + i] - target[3 + i])) <= ORI_TOL for i in range(3))

    def wait_done(self, kind, target, abort: Optional[threading.Event] = None) -> Tuple[bool, str]:
        """동작 완료 대기. (성공여부, 메시지)
        - 중단 이벤트 → stop_motion
        - 로봇 이상상태(VIOLATE/COLLISION 등) → 즉시 실패
        - 동작이 시작되지 않음(컨트롤러 거부) / 목표 미도달 / 타임아웃 → 실패
        """
        t0 = time.time()
        started = False
        idle_since = None
        timeout = self.cfg.safety.move_timeout_s
        while True:
            if abort is not None and abort.is_set():
                self.stop()
                return False, "중단됨"
            op = self.op_state()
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

    def stop(self, cat: int = None):
        try:
            self.indy.stop_motion(StopCategory.CAT2 if cat is None else cat)
        except Exception:
            pass

    # ============================================================ IO
    def set_do(self, addr: int, state: bool) -> bool:
        self._require()
        try:
            r = self.indy.set_do([(int(addr), bool(state))])
            self._check_resp(r, f"set_do {addr}")
            self._io["do"][int(addr)] = bool(state)
            return True
        except Exception as e:
            LOG.error(self.rid, f"DO{addr} 설정 실패: {e}")
            return False

    def all_do_off(self) -> List[int]:
        """공압 차단: 지정 DO 목록(없으면 컨트롤러 보고 DO 전부) OFF"""
        self._require()
        addrs = list(self.cfg.tool.home_off_do)
        if not addrs:
            try:
                addrs = list(self._sig_dict(self.indy.get_do()).keys())
            except Exception:
                addrs = []
            if not addrs:
                addrs = list(range(16))
        try:
            self.indy.set_do([(a, False) for a in addrs])
        except Exception as e:
            LOG.error(self.rid, f"DO 일괄 OFF 실패, 개별 시도: {e}")
            for a in addrs:
                try:
                    self.indy.set_do([(a, False)])
                except Exception:
                    pass
        for a in addrs:
            self._io["do"][a] = False
        return addrs

    # ============================================================ 복구/HOME
    def recover(self) -> Tuple[bool, str]:
        self._require()
        try:
            self.indy.recover()
            time.sleep(0.3)
            self.indy.set_servo_all(True)
            time.sleep(0.5)
            op = self.op_state()
            LOG.info(self.rid, f"Recover 후 상태: {OP_NAMES.get(op, op)}")
            if op in NEED_RECOVER and self.violation:
                return False, f"{OP_NAMES.get(op, op)} - {violation_msg(self.violation)}"
            return op not in NEED_RECOVER, OP_NAMES.get(op, str(op))
        except Exception as e:
            return False, f"Recover 실패: {e}"

    def emergency_home(self) -> Tuple[bool, str]:
        """긴급 HOME
        1) 실행 중 프로그램/조그 중단 + 감속정지
        2) DO 전부 OFF (공압 차단)
        3) 이상 상태면 Recover + Servo ON
        4) (옵션) Z+ 후퇴 → 5) HOME 관절값 검증 후 movej
        """
        self._require()
        LOG.warn(self.rid, "긴급 HOME 시작")
        self._fire_abort_hooks()
        self.stop(StopCategory.CAT2)
        try:
            self.indy.stop_teleop()
        except Exception:
            pass
        time.sleep(0.4)
        self.owner = "home"
        try:
            offs = self.all_do_off()
            LOG.info(self.rid, f"DO OFF (공압 차단): {offs}")

            if self.op_state() in NEED_RECOVER:
                ok, msg = self.recover()
                if not ok:
                    return False, f"Recover 실패({msg}) - 티치펜던트에서 확인 필요"

            if self.cfg.home_retract_mm > 0:
                p = self.current_p()
                if p:
                    up = list(p)
                    up[2] += self.cfg.home_retract_mm
                    chk = self.validate_movel(up, self.cfg.home_vel, self.cfg.home_acc)
                    if chk.ok:
                        ok, msg = self.movel(up, self.cfg.home_vel, self.cfg.home_acc)
                        LOG.info(self.rid, f"Z+{self.cfg.home_retract_mm:.0f}mm 후퇴: {msg}")
                    else:
                        LOG.warn(self.rid, f"후퇴 생략 - {chk.summary()}")

            ok, msg = self.go_home()
            (LOG.info if ok else LOG.error)(self.rid, f"HOME 이동: {msg}")
            return ok, msg
        except Exception as e:
            LOG.error(self.rid, f"긴급 HOME 오류: {e}")
            return False, str(e)
        finally:
            self.owner = None
