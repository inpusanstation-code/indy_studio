"""
TCP (툴 끝점, 예: 흡착 파이프 끝) 좌표 변환
-------------------------------------------
- 컨트롤러는 플랜지(손목 끝) 기준 좌표로 움직이고, 앱은 TCP 기준 좌표를 보여주고 받는다.
- tcp = [X, Y, Z, U, V, W]: 플랜지 좌표계에서 본 TCP 위치(mm)·자세(deg). 파이프가 플랜지 정면으로 L mm 면 [0,0,L,0,0,0]
- UVW 규칙은 컨트롤러와 같음: R = Rz(W)·Ry(V)·Rx(U)
- 피벗(4점) 측정: 파이프 끝을 한 점에 대고 자세만 바꿔 여러 번 기록 → TCP 위치 계산
"""
import math
from typing import List, Optional, Tuple

from .sim_indy import _mm, _solve, rot_to_uvw, uvw_to_rot

ZERO = [0.0] * 6


def norm_tcp(t) -> List[float]:
    try:
        v = [float(x) for x in (t or [])][:6]
    except (TypeError, ValueError):
        return list(ZERO)
    return (v + [0.0] * 6)[:6]


def is_zero(t) -> bool:
    return all(abs(x) < 1e-9 for x in norm_tcp(t))


def same(a, b, tol=1e-6) -> bool:
    a, b = norm_tcp(a), norm_tcp(b)
    return all(abs(a[i] - b[i]) < tol for i in range(6))


def _T(R):
    return [[R[j][i] for j in range(3)] for i in range(3)]


def _mv(R, v):
    return [sum(R[i][k] * v[k] for k in range(3)) for i in range(3)]


def flange_to_tcp(pf, tcp) -> List[float]:
    tcp = norm_tcp(tcp)
    if is_zero(tcp):
        return [float(x) for x in pf[:6]]
    Rf = uvw_to_rot(*pf[3:6])
    d = _mv(Rf, tcp[:3])
    R = _mm(Rf, uvw_to_rot(*tcp[3:6]))
    return [pf[i] + d[i] for i in range(3)] + rot_to_uvw(R)


def tcp_to_flange(pt, tcp) -> List[float]:
    tcp = norm_tcp(tcp)
    if is_zero(tcp):
        return [float(x) for x in pt[:6]]
    Rf = _mm(uvw_to_rot(*pt[3:6]), _T(uvw_to_rot(*tcp[3:6])))
    d = _mv(Rf, tcp[:3])
    return [pt[i] - d[i] for i in range(3)] + rot_to_uvw(Rf)


def convert(p, old_tcp, new_tcp) -> List[float]:
    """같은 로봇 자세에서 TCP 설정만 바뀔 때 좌표 다시 계산"""
    return flange_to_tcp(tcp_to_flange(p, old_tcp), new_tcp)


def tilt_poses(p0, deg=10.0, wdeg=20.0) -> List[tuple]:
    """TCP 확인 동작: 끝점 위치는 그대로 두고 자세만 바꾼 목표들 (툴 X·Y 로 ±deg 기울이기, 툴 Z 로 ±wdeg 돌리기, 매번 원위치).
    TCP 가 맞으면 끝점이 한 점에 머문 채 손목만 움직임. → [(이름, 목표), ...]"""
    R0 = uvw_to_rot(*p0[3:6])
    out = []
    for name, ax, a in (("툴 X +", 0, deg), ("툴 X -", 0, -deg), ("툴 Y +", 1, deg), ("툴 Y -", 1, -deg),
                        ("툴 Z 회전 +", 2, wdeg), ("툴 Z 회전 -", 2, -wdeg)):
        r = [0.0, 0.0, 0.0]
        r[ax] = a
        R = _mm(R0, uvw_to_rot(*r))
        out.append((name, list(p0[:3]) + rot_to_uvw(R)))
        out.append(("원위치", list(p0[:6])))
    return out


def pivot_solve(flange_poses) -> Tuple[Optional[List[float]], Optional[List[float]], float]:
    """피벗 측정: 각 자세 i 에서 Rf_i·t + p_i = P (같은 점). 최소제곱으로 t(TCP 위치, 플랜지 기준)·P(그 점, 베이스 기준).
    → (t, P, 오차 RMS mm) / 자세가 부족하거나 너무 비슷하면 (None, None, 0)"""
    if len(flange_poses) < 3:
        return None, None, 0.0
    A, b = [], []
    for pf in flange_poses:
        R = uvw_to_rot(*pf[3:6])
        for i in range(3):
            A.append([R[i][0], R[i][1], R[i][2]] + [-1.0 if k == i else 0.0 for k in range(3)])
            b.append(-pf[i])
    AtA = [[sum(A[r][i] * A[r][j] for r in range(len(A))) for j in range(6)] for i in range(6)]
    Atb = [sum(A[r][i] * b[r] for r in range(len(A))) for i in range(6)]
    # 자세 변화가 작으면 거의 특이 → 거부
    x = _solve(AtA, Atb)
    if x is None:
        return None, None, 0.0
    t, P = x[:3], x[3:]
    err = 0.0
    for pf in flange_poses:
        R = uvw_to_rot(*pf[3:6])
        q = _mv(R, t)
        err += sum((q[i] + pf[i] - P[i]) ** 2 for i in range(3))
    rms = math.sqrt(err / len(flange_poses))
    # 회전 다양성 확인: 자세 간 최대 각도 차가 너무 작으면 신뢰 불가
    spread = 0.0
    R0 = uvw_to_rot(*flange_poses[0][3:6])
    for pf in flange_poses[1:]:
        Ri = uvw_to_rot(*pf[3:6])
        Rd = _mm(_T(R0), Ri)
        c = max(-1.0, min(1.0, (Rd[0][0] + Rd[1][1] + Rd[2][2] - 1) / 2))
        spread = max(spread, math.degrees(math.acos(c)))
    if spread < 10.0:
        return None, None, rms
    return [round(v, 2) for v in t], [round(v, 2) for v in P], round(rms, 2)
