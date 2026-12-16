"""
조그 (텔레옵 기반 연속 이동) + 데드맨
-------------------------------------
- GUI 버튼을 누르고 있는 동안 jog_keepalive()가 주기적으로 들어와야 움직임
  → 창이 멈추거나 mouseup을 놓쳐도 0.35초 안에 자동 정지 (폭주 방지)
- 매 주기마다 '조금 앞의 목표'를 SafetyValidator로 미리 검사해서
  한계/특이점에 닿기 전에 멈춤. 이미 범위 밖이면 '범위 안쪽으로 돌아가는 방향'만 허용.
"""
import math
import threading
import time

from .log import LOG
from .sim_indy import rot_to_uvw, uvw_to_rot, _mm

try:
    from neuromeka import TaskTeleopType, JointTeleopType
    TELE_TASK_REL = TaskTeleopType.RELATIVE
    TELE_JOINT_REL = JointTeleopType.RELATIVE
except Exception:
    TELE_TASK_REL, TELE_JOINT_REL = 1, 11

KEEPALIVE_S = 0.35
INTERVAL = 0.03
LOOKAHEAD = 4          # 몇 주기 앞을 미리 검사할지

RATES = {  # (위치 mm/s 또는 관절 deg/s, 회전 deg/s, tele vel_ratio, tele acc_ratio)
    ("task", False): (60.0, 15.0, 0.9, 1.0),
    ("task", True): (8.0, 2.0, 0.3, 1.0),
    ("joint", False): (10.0, 10.0, 0.9, 1.0),
    ("joint", True): (2.0, 2.0, 0.3, 1.0),
}


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0


def uvw_delta(uvw, ref):
    """같은 자세를 나타내는 UVW 는 두 가지다: (u, v, w) 와 (u+180, 180-v, w+180).
    컨트롤러는 경우에 따라 V 가 ±90 을 넘는 쪽(예: 툴 아래 = 0, -180, 0)으로 알려 주고,
    rot_to_uvw 는 항상 |V|≤90 쪽(180, 0, 180)을 돌려준다. 둘을 그냥 빼면 같은 자세인데도 약 180° 씩
    차이가 나서, 텔레옵 RELATIVE 로 보내면 로봇이 온몸을 비틀며 돌아간다 (안전 이동 뒤 패드 9/3 사고, 2026-12-10).
    → 두 표현 중 ref 에 가까운 쪽으로 골라 차이를 구한다"""
    u, v, w = uvw
    best = None
    for c in ((u, v, w), (u + 180.0, 180.0 - v, w + 180.0)):
        d = [_ang(c[i] - ref[i]) for i in range(3)]
        if best is None or sum(abs(x) for x in d) < sum(abs(x) for x in best):
            best = d
    return best


def tool_to_base_rel(p0, a):
    """툴 좌표계 누적 이동 a(dx,dy,dz,du,dv,dw: 시작 자세의 툴 축 기준) → 베이스 기준 상대 이동 (텔레옵 RELATIVE 용).
    위치: R0·[dx,dy,dz], 자세: R0·R(du,dv,dw) 를 UVW 로 바꾼 뒤 시작 UVW 와의 차"""
    R0 = uvw_to_rot(*p0[3:6])
    d = [sum(R0[i][k] * a[k] for k in range(3)) for i in range(3)]
    if any(abs(x) > 1e-9 for x in a[3:6]):
        uvw = rot_to_uvw(_mm(R0, uvw_to_rot(*a[3:6])))
        r = uvw_delta(uvw, p0[3:6])
    else:
        r = [0.0, 0.0, 0.0]
    return d + r


class JogController:
    def __init__(self, robot):
        self.robot = robot
        self._active = {}            # axis(0~5) -> +1/-1
        self._mode = "task"
        self._frame = "base"          # 작업좌표 조그 기준: base(로봇 베이스) / tool(툴 = 그리퍼 방향)
        self._fine = False
        self._last_alive = 0.0
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self.block_msg = ""
        robot.add_abort_hook(self.stop)

    # ------------------------------------------------ GUI 진입점
    def start(self, mode: str, axis: int, direction: int, fine: bool, frame: str = "base") -> str:
        r = self.robot
        if not r.cfg.enabled:
            return "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        if not r.connected:
            return "로봇 미연결"
        if r.owner in ("program", "home"):
            return f"{r.owner} 실행 중 - 조그 불가"
        if r.motion_block_reason():
            return "컨트롤러가 Indy 시뮬레이션 모드(파란불) - 실기 조그 불가"
        if mode == "task" and not getattr(r.cfg.safety, "task_motion_enabled", True):
            return "이 로봇은 작업좌표(직선) 조그를 쓰지 않습니다 - 관절 조그만"
        frame = "tool" if frame == "tool" else "base"
        with self._lock:
            if mode != self._mode or frame != self._frame:
                self._active.clear()
            self._mode = mode
            self._frame = frame
            self._fine = bool(fine)
            self._active[int(axis)] = 1 if direction > 0 else -1
            self._last_alive = time.time()
        return ""

    def release(self, axis: int):
        with self._lock:
            self._active.pop(int(axis), None)

    def keepalive(self, axes=None):
        """axes = 화면에서 지금 누르고 있는 축 목록. 여기 없는 축은 해제 요청을 놓친 것 → 멈춤"""
        self._last_alive = time.time()
        if axes is None:
            return
        try:
            keep = {int(a) for a in axes}
        except (TypeError, ValueError):
            return
        with self._lock:
            for ax in [a for a in self._active if a not in keep]:
                self._active.pop(ax, None)
                LOG.warn(self.robot.rid, f"조그: 놓친 해제 정리 (축 {ax})")

    def stop(self):
        with self._lock:
            self._active.clear()

    def shutdown(self):
        self.stop()
        self._stop_evt.set()

    # ------------------------------------------------ 워커
    def _loop(self):
        tele = False
        origin_q = origin_p = None
        acc = [0.0] * 6
        cur_mode = None
        last = time.time()
        r = self.robot
        while not self._stop_evt.is_set():
            now = time.time()
            dt = min(now - last, 0.1)
            last = now
            with self._lock:
                if self._active and now - self._last_alive > KEEPALIVE_S:
                    self._active.clear()
                    LOG.warn(r.rid, "조그 데드맨: 입력 끊김 → 정지")
                active = dict(self._active)
                mode, fine, frame = self._mode, self._fine, self._frame

            if not active or not r.connected or r.owner in ("program", "home"):
                if tele:
                    self._end_tele()
                    tele = False
                time.sleep(0.02)
                continue

            try:
                if not tele or cur_mode != (mode, frame):
                    if tele:
                        self._end_tele()
                    r.indy.start_teleop(method=TELE_TASK_REL if mode == "task" else TELE_JOINT_REL)
                    r.owner = "jog"
                    origin_q, origin_p = r.current_q(), r.current_p()      # origin_p = TCP 기준
                    origin_pf = r.flange_p()                                 # 컨트롤러(플랜지) 기준
                    acc = [0.0] * 6
                    tele, cur_mode = True, (mode, frame)
                    time.sleep(0.02)
                    dt = INTERVAL

                lin, rot, vr, ar = RATES[(mode, fine)]
                if getattr(r.cfg, "shared", False):   # 같이 쓰는 로봇(ST3): 안전 설정 속도 상한 (10%)
                    vr = min(vr, max(0.01, r.cfg.safety.vel_max / 100.0))
                step = [0.0] * 6
                for ax, d in active.items():
                    rate = (lin if ax < 3 else rot) if mode == "task" else lin
                    step[ax] = d * rate * dt
                nxt = [acc[i] + step[i] for i in range(6)]
                ahead = [acc[i] + step[i] * LOOKAHEAD for i in range(6)]

                tool = mode == "task" and frame == "tool"
                rel = (lambda a: tool_to_base_rel(origin_p, a)) if tool else (lambda a: a)
                msg = self._check(mode, origin_q, origin_p, rel(acc), rel(ahead))

                def frel(a):        # TCP 기준 상대 이동 → 플랜지 기준 상대 이동 (TCP 가 0 이면 그대로)
                    tgt = [origin_p[i] + a[i] for i in range(6)]
                    f = r.to_flange(tgt)
                    return [f[i] - origin_pf[i] for i in range(3)] + uvw_delta(f[3:6], origin_pf[3:6])
                if msg:
                    if msg != self.block_msg:
                        LOG.warn(r.rid, f"조그 제한: {msg}")
                    self.block_msg = msg
                else:
                    self.block_msg = ""
                    acc = nxt
                    if mode == "task":
                        r.indy.movetelel_rel(tpos=frel(rel(acc)), vel_ratio=vr, acc_ratio=ar)
                    else:
                        r.indy.movetelej_rel(jpos=acc, vel_ratio=vr, acc_ratio=ar)
            except Exception as e:
                tele = False
                r.owner = None
                em = str(e)
                if "Invalid Mode" in em or "CANCELLED" in em:
                    # 12/16: 프로그램이 끝난 직후 첫 조그가 컨트롤러에서 거절되는 일이 잦음 (하루 100번+) → 누른 채면 알아서 다시 시작 (3번까지)
                    retry = getattr(self, "_retry", (0, 0.0))
                    n = retry[0] + 1 if now - retry[1] < 3.0 else 1
                    self._retry = (n, now)
                    try:
                        op = r.op_state()
                    except Exception:
                        op = -1
                    if n <= 3:
                        try:
                            r.indy.stop_teleop()
                        except Exception:
                            pass
                        if n == 1:
                            LOG.info(r.rid, f"조그: 컨트롤러가 텔레옵을 거절 (op={op}) → 다시 시작")
                        time.sleep(0.3)
                        continue                              # 누르고 있는 축은 그대로 → 다음 바퀴에서 텔레옵 다시 시작
                    LOG.warn(r.rid, f"텔레옵 해제됨 (3번 다시 시작해도 거절, op={op}: {em[:80]}) - 로봇 상태(정지·충돌·다른 프로그램)를 확인하세요")
                else:
                    LOG.error(r.rid, f"조그 오류: {e}")
                self.stop()
            time.sleep(INTERVAL)

    def _check(self, mode, oq, op, acc_now, acc_ahead):
        v = self.robot.validator
        if mode == "task":
            p_now = [op[i] + acc_now[i] for i in range(6)]
            p_ahead = [op[i] + acc_ahead[i] for i in range(6)]
            q_now = self.robot.current_q()
            msg = v.check_jog_task(q_now, p_ahead)
            if msg and v.workspace_excess(p_now) > 0 and v.workspace_excess(p_ahead) < v.workspace_excess(p_now):
                return None   # 범위 밖 → 안쪽으로 돌아가는 중이면 허용
            return msg
        q_now = [oq[i] + acc_now[i] for i in range(6)]
        q_ahead = [oq[i] + acc_ahead[i] for i in range(6)]
        msg = v.check_jog_joint(q_ahead)
        if msg and v.joint_excess(q_now) > 0 and v.joint_excess(q_ahead) < v.joint_excess(q_now):
            return None
        if msg and v.kin is not None and v.joint_excess(q_ahead) == 0:
            pn, pa = v.kin.fk(q_now), v.kin.fk(q_ahead)
            if pn and pa and v.workspace_excess(pn) > 0 and v.workspace_excess(pa) < v.workspace_excess(pn):
                return None
        return msg

    def _end_tele(self):
        try:
            self.robot.indy.stop_teleop()
        except Exception:
            pass
        if self.robot.owner == "jog":
            self.robot.owner = None
