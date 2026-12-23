"""
실제 R2(Indy7) 기구학 (시험용). core/sim_indy.py 의 DH 는 근사라 교시점과 수백 mm 어긋남 →
K2_ST2 교시점 32개(관절값 ↔ 좌표)로 맞춘 모델 (2026-12-23, 위치 오차 최대 0.01 mm, 각도 0.0°).
    import r2_kin; r2_kin.use()      # 가상 로봇이 실제 팔 치수로 계산
"""
import numpy as np

from core import sim_indy
from core.sim_indy import rot_to_uvw, uvw_to_rot

OFF = np.array([[-0.0004, -0.0011, 149.9633], [-0.003, 177.6393, 149.9633], [0.0029, -180.4765, 450.0035], [-0.0661, -0.6558, -188.933], [0.0642, -619.043, 538.9397], [0.0038, 436.035, -256.9138], [0.0016, 0.0007, 484.8404]])      # 관절 사이 거리 mm (플랜지까지)
AX = "z", "-y", "-y", "z", "-y", "z"


def _rot(ax, deg):
    a = np.radians(deg) * (-1 if ax[0] == "-" else 1)
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]) if ax[-1] == "z" else np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])


def _fk(q):
    p, r = OFF[0].copy(), np.eye(3)
    for i in range(6):
        r = r @ _rot(AX[i], q[i])
        p = p + r @ OFF[i + 1]
    return p, r


def fk(q):
    p, r = _fk(q)
    return [float(x) for x in p] + [float(x) for x in rot_to_uvw(r.tolist())]


def ik(tpos, seed, iters=200):
    pt, rt = np.array(tpos[:3], float), np.array(uvw_to_rot(*tpos[3:6]))
    q = np.array(seed, float)

    def err(q):
        p, r = _fk(q)
        e = rt @ r.T
        c = np.clip((np.trace(e) - 1) / 2, -1, 1)
        w = np.array([e[2, 1] - e[1, 2], e[0, 2] - e[2, 0], e[1, 0] - e[0, 1]]) / 2
        n = np.linalg.norm(w)
        return np.r_[pt - p, (w / n * np.arctan2(n, c) if n > 1e-12 else w) * 300.0]
    for _ in range(iters):
        e = err(q)
        if np.linalg.norm(e[:3]) < 0.01 and np.linalg.norm(e[3:]) < 0.01:
            return [float(x) for x in q]
        J = np.column_stack([(err(q + d) - e) / -0.01 for d in np.eye(6) * 0.01])
        s = J.T @ np.linalg.solve(J @ J.T + 1.0 * np.eye(6), e)
        m = np.abs(s).max()
        q = q + (s * 8 / m if m > 8 else s)
    return None


def use():
    sim_indy.fk, sim_indy.ik = fk, ik
