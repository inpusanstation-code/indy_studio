"""
가상 로봇 (시뮬레이션)
----------------------
실제 로봇 없이 GUI/프로그램/PLC 연동 흐름을 시험하기 위한 IndyDCP3 대역.
- 기구학은 6축 수직다관절 '근사' 모델 (실제 Indy 치수와 다름) → 좌표값은 참고용
- 응답 dict 형식은 IndyDCP3 (MessageToDict) 형식을 따름
"""
import math
import threading
import time

OP_IDLE, OP_MOVING, OP_VIOLATE, OP_TELE = 5, 6, 2, 17

# 근사 DH (standard DH: a, alpha, d, theta_offset) - 단위 mm
_DH = [
    (0.0, math.pi / 2, 300.0, 0.0),
    (-450.0, 0.0, 0.0, 0.0),
    (-350.0, 0.0, 0.0, 0.0),
    (0.0, math.pi / 2, 110.0, 0.0),
    (0.0, -math.pi / 2, 100.0, 0.0),
    (0.0, 0.0, 90.0, 0.0),
]
HARD_LIMIT = 175.0


# ----------------------------------------------------------- 소형 선형대수
def _mm(A, B):
    return [[sum(A[i][k] * B[k][j] for k in range(len(B))) for j in range(len(B[0]))] for i in range(len(A))]


def _dh(a, alpha, d, th):
    ca, sa, ct, st = math.cos(alpha), math.sin(alpha), math.cos(th), math.sin(th)
    return [[ct, -st * ca, st * sa, a * ct],
            [st, ct * ca, -ct * sa, a * st],
            [0, sa, ca, d],
            [0, 0, 0, 1]]


def rot_to_uvw(R):
    """R = Rz(w) Ry(v) Rx(u) → (u, v, w) deg"""
    v = math.asin(max(-1.0, min(1.0, -R[2][0])))
    if abs(math.cos(v)) > 1e-6:
        u = math.atan2(R[2][1], R[2][2])
        w = math.atan2(R[1][0], R[0][0])
    else:
        u = 0.0
        w = math.atan2(-R[0][1], R[1][1])
    return [math.degrees(u), math.degrees(v), math.degrees(w)]


def uvw_to_rot(u, v, w):
    u, v, w = map(math.radians, (u, v, w))
    Rx = [[1, 0, 0], [0, math.cos(u), -math.sin(u)], [0, math.sin(u), math.cos(u)]]
    Ry = [[math.cos(v), 0, math.sin(v)], [0, 1, 0], [-math.sin(v), 0, math.cos(v)]]
    Rz = [[math.cos(w), -math.sin(w), 0], [math.sin(w), math.cos(w), 0], [0, 0, 1]]
    return _mm(_mm(Rz, Ry), Rx)


def fk(q_deg):
    T = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    for (a, al, d, off), q in zip(_DH, q_deg):
        T = _mm(T, _dh(a, al, d, math.radians(q) + off))
    R = [row[:3] for row in T[:3]]
    return [T[0][3], T[1][3], T[2][3]] + rot_to_uvw(R)


def _pose_err(p_cur, p_tgt):
    e = [p_tgt[i] - p_cur[i] for i in range(3)]
    Rc = uvw_to_rot(*p_cur[3:])
    Rt = uvw_to_rot(*p_tgt[3:])
    # R_err = Rt * Rc^T  → 축각 근사
    RcT = [[Rc[j][i] for j in range(3)] for i in range(3)]
    Re = _mm(Rt, RcT)
    rv = [(Re[2][1] - Re[1][2]) / 2, (Re[0][2] - Re[2][0]) / 2, (Re[1][0] - Re[0][1]) / 2]
    return e + [x * 300.0 for x in rv]  # 회전 오차 스케일


def _solve(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-12:
            return None
        M[c], M[p] = M[p], M[c]
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    return [M[i][n] / M[i][i] for i in range(n)]


def ik(tpos, seed, iters=150):
    q = list(seed)
    lam = 2.0
    for _ in range(iters):
        p = fk(q)
        e = _pose_err(p, tpos)
        if max(abs(x) for x in e[:3]) < 0.05 and max(abs(x) for x in e[3:]) < 0.05:
            return q
        J = []
        for j in range(6):
            dq = list(q)
            dq[j] += 0.01
            pe = _pose_err(p, fk(dq))
            J.append([x / 0.01 for x in pe])
        J = [[J[j][i] for j in range(6)] for i in range(6)]  # 6x6 (row=err, col=joint)
        JT = [[J[j][i] for j in range(6)] for i in range(6)]
        A = _mm(J, JT)
        for i in range(6):
            A[i][i] += lam * lam
        y = _solve(A, e)
        if y is None:
            return None
        step = [sum(JT[i][k] * y[k] for k in range(6)) for i in range(6)]
        m = max(abs(s) for s in step)
        if m > 10:
            step = [s * 10 / m for s in step]
        q = [q[i] + step[i] for i in range(6)]
    return None


# ----------------------------------------------------------- 가상 로봇
class SimIndy:
    def __init__(self, ip="sim", index=0):
        self.ip = ip
        self._lock = threading.RLock()
        self.q = [0.0, 0.0, -90.0, 0.0, -90.0, 0.0]
        self.op_state = OP_IDLE
        self.do = {i: False for i in range(16)}
        self.di = {i: False for i in range(16)}
        self._motion_thread = None
        self._stop = threading.Event()
        self._moving = False
        self._target_reached = True
        self._tele_origin = None

    # ---------- 상태
    def get_robot_data(self):
        with self._lock:
            return {"op_state": self.op_state, "sim_mode": True, "is_robot_connected": True,
                    "q": list(self.q), "p": fk(self.q), "qdot": [0] * 6}

    get_control_data = get_robot_data

    def get_motion_data(self):
        return {"is_in_motion": self._moving, "is_target_reached": self._target_reached,
                "has_motion": self._moving, "is_stopping": False}

    def get_joint_limit_config(self):
        return {"joint_pos_limits": {"upper": [HARD_LIMIT] * 6, "lower": [-HARD_LIMIT] * 6}}

    def get_safety_limits(self):
        return {"joint_upper_limits": [HARD_LIMIT] * 6, "joint_lower_limits": [-HARD_LIMIT] * 6}

    def get_home_pos(self):
        return {"jpos": [0.0, 0.0, -90.0, 0.0, -90.0, 0.0]}

    def get_device_info(self):
        return {"robot_name": "SIM-Indy", "controller_ver": "sim"}

    # ---------- IO
    def get_do(self):
        return {"signals": [{"address": k, "state": 1 if v else 0} for k, v in self.do.items()]}

    def get_di(self):
        return {"signals": [{"address": k, "state": 1 if v else 0} for k, v in self.di.items()]}

    def set_do(self, lst):
        for item in lst:
            a, s = (item if isinstance(item, (list, tuple)) else (item["address"], item["state"]))
            self.do[int(a)] = bool(s)
        return {"code": 0}

    def set_di(self, lst):  # 시뮬레이션 전용: DI 강제 입력
        for a, s in lst:
            self.di[int(a)] = bool(s)
        return {"code": 0}

    # ---------- 기구학
    def forward_kin(self, jpos):
        return {"tpos": fk(jpos)}

    def inverse_kin(self, tpos, init_jpos):
        q = ik(tpos, init_jpos)
        if q is None:
            raise RuntimeError("IK failed (sim)")
        return {"jpos": q}

    # ---------- 복구
    def recover(self):
        with self._lock:
            if self.op_state == OP_VIOLATE:
                self.op_state = OP_IDLE
        return {"code": 0}

    def set_servo_all(self, enable=True):
        return {"code": 0}

    def stop_motion(self, stop_category=2):
        self._stop.set()
        return {"code": 0}

    # ---------- 이동
    def _run_traj(self, qs, dt):
        self._stop.clear()
        self._moving, self._target_reached = True, False
        with self._lock:
            self.op_state = OP_MOVING

        def worker():
            ok = True
            for q in qs:
                if self._stop.is_set():
                    ok = False
                    break
                if any(abs(x) > HARD_LIMIT for x in q):
                    with self._lock:
                        self.op_state = OP_VIOLATE
                    ok = False
                    break
                with self._lock:
                    self.q = list(q)
                time.sleep(dt)
            self._moving = False
            self._target_reached = ok
            with self._lock:
                if self.op_state == OP_MOVING:
                    self.op_state = OP_IDLE

        self._motion_thread = threading.Thread(target=worker, daemon=True)
        self._motion_thread.start()

    def movej(self, jtarget, blending_type=0, base_type=0, blending_radius=0.0,
              vel_ratio=15, acc_ratio=100, **kw):
        q0 = list(self.q)
        tgt = [q0[i] + jtarget[i] for i in range(6)] if base_type == 1 else list(jtarget)
        span = max(abs(tgt[i] - q0[i]) for i in range(6))
        speed = 180.0 * max(1, vel_ratio) / 100.0  # deg/s
        n = max(2, int(span / speed / 0.02))
        qs = [[q0[i] + (tgt[i] - q0[i]) * k / n for i in range(6)] for k in range(1, n + 1)]
        self._run_traj(qs, 0.02)
        return {"code": 0}

    def movel(self, ttarget, blending_type=0, base_type=0, blending_radius=0.0,
              vel_ratio=15, acc_ratio=100, **kw):
        p0 = fk(self.q)
        tgt = list(ttarget)
        dist = math.dist(p0[:3], tgt[:3])
        speed = 1000.0 * max(1, vel_ratio) / 100.0
        n = max(2, int(dist / speed / 0.02))
        qs, seed = [], list(self.q)
        for k in range(1, n + 1):
            s = k / n
            p = [p0[i] + (tgt[i] - p0[i]) * s for i in range(3)] + \
                [p0[3 + i] + _ang(tgt[3 + i] - p0[3 + i]) * s for i in range(3)]
            q = ik(p, seed, iters=40)
            if q is None:
                with self._lock:
                    self.op_state = OP_VIOLATE
                return {"code": 1, "msg": "sim IK fail"}
            qs.append(q)
            seed = q
        self._run_traj(qs, 0.02)
        return {"code": 0}

    # ---------- 텔레옵
    def start_teleop(self, method=1):
        with self._lock:
            self.op_state = OP_TELE
            self._tele_origin = (list(self.q), fk(self.q))
        return {"code": 0}

    def stop_teleop(self):
        with self._lock:
            if self.op_state == OP_TELE:
                self.op_state = OP_IDLE
            self._tele_origin = None
        return {"code": 0}

    def movetelel_rel(self, tpos, vel_ratio=0.8, acc_ratio=7.0):
        if self._tele_origin is None:
            raise RuntimeError("Invalid Mode: 0")
        q0, p0 = self._tele_origin
        tgt = [p0[i] + tpos[i] for i in range(6)]
        q = ik(tgt, self.q, iters=30)
        if q is not None:
            with self._lock:
                self.q = q
        return {"code": 0}

    def movetelej_rel(self, jpos, vel_ratio=0.8, acc_ratio=7.0):
        if self._tele_origin is None:
            raise RuntimeError("Invalid Mode: 0")
        q0, _ = self._tele_origin
        with self._lock:
            self.q = [q0[i] + jpos[i] for i in range(6)]
        return {"code": 0}


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0
