"""
가동범위 / 명령 사전 검증 (Safety Validator)
--------------------------------------------
로봇에 명령을 보내기 '전에' 다음을 판단해서 무리한 동작을 거부한다.

  1) 관절 한계(컨트롤러 값 - 여유각) 안인지
  2) 작업공간 박스, 최대/최소 반경 안인지 (Base 좌표)
  3) movej : 관절 보간 경로 중간 자세들도 작업공간 안인지 (테이블 파고들기 방지)
             한 번에 크게 도는 관절 → 경고/거부
  4) movel : 직선 경로를 N등분해 IK를 연속 계산 → 도달 불가/관절한계/특이점(J5, J3≈0)
             /자세 반전(샘플 간 관절 점프) 검출
  5) 속도/가속 비율 상한 → 초과 시 상한으로 낮추고 경고

kin 객체(Kinematics)가 없으면(오프라인 편집) IK/FK 검사는 건너뛰고 경고만 남긴다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .config import SafetyConfig


TASK_MOTION_OFF_MSG = "이 로봇은 직선(작업좌표) 이동을 쓰지 않습니다 - 관절 이동만 (안전 설정 '직선 이동 허용' 꺼짐)"


@dataclass
class Check:
    ok: bool = True
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    end_q: Optional[List[float]] = None       # 동작 후 예상 관절값 (다음 명령 검증용)
    vel: Optional[int] = None                 # 보정된 속도
    acc: Optional[int] = None

    def err(self, m):
        self.ok = False
        self.errors.append(m)

    def warn(self, m):
        self.warnings.append(m)

    def merge(self, other: "Check"):
        if not other.ok:
            self.ok = False
        self.errors += other.errors
        self.warnings += other.warnings

    def summary(self) -> str:
        s = []
        if self.errors:
            s.append("오류: " + " / ".join(self.errors))
        if self.warnings:
            s.append("경고: " + " / ".join(self.warnings))
        return " | ".join(s) if s else "OK"


class Kinematics:
    """로봇(또는 시뮬레이터)의 IK/FK 래퍼. 실패하면 None 반환."""

    def __init__(self, ik_fn: Callable, fk_fn: Callable):
        self._ik = ik_fn
        self._fk = fk_fn

    def ik(self, tpos, seed) -> Optional[List[float]]:
        try:
            r = self._ik(list(tpos), list(seed))
            q = r.get("jpos") if isinstance(r, dict) else r
            if not q or len(q) < 6:
                return None
            return [float(x) for x in q[:6]]
        except Exception:
            return None

    def fk(self, q) -> Optional[List[float]]:
        try:
            r = self._fk(list(q))
            p = r.get("tpos") if isinstance(r, dict) else r
            if not p or len(p) < 6:
                return None
            return [float(x) for x in p[:6]]
        except Exception:
            return None


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0


def fmt_q(q):
    return "[" + ", ".join(f"{x:.1f}" for x in q) + "]"


class SafetyValidator:
    def __init__(self, cfg: SafetyConfig, kin: Optional[Kinematics] = None):
        self.cfg = cfg
        self.kin = kin

    # -------------------------------------------------------- 기본 검사
    def clamp_speed(self, vel, acc, chk: Check):
        c = self.cfg
        v = c.default_vel if vel is None else vel
        a = c.default_acc if acc is None else acc
        try:
            v, a = float(v), float(a)
        except (TypeError, ValueError):
            chk.err(f"속도/가속 값이 숫자가 아님: {vel}, {acc}")
            return
        if v <= 0 or a <= 0:
            chk.err(f"속도/가속은 0보다 커야 함 (vel={v}, acc={a})")
            return
        if v > c.vel_max:
            chk.warn(f"속도 {v:.0f}% → 상한 {c.vel_max}%로 제한")
            v = c.vel_max
        if a > c.acc_max:
            chk.warn(f"가속 {a:.0f}% → 상한 {c.acc_max}%로 제한")
            a = c.acc_max
        chk.vel, chk.acc = int(v), int(a)

    def joint_ok(self, q, chk: Check, tag=""):
        c = self.cfg
        if q is None or len(q) != 6 or any(not isinstance(x, (int, float)) or math.isnan(x) for x in q):
            chk.err(f"{tag}관절값 형식 오류: {q}")
            return False
        ok = True
        for i, x in enumerate(q):
            lo = c.joint_lower[i] + c.joint_margin_deg
            hi = c.joint_upper[i] - c.joint_margin_deg
            if not (lo <= x <= hi):
                chk.err(f"{tag}J{i+1}={x:.1f}° 허용범위({lo:.0f}~{hi:.0f}°) 초과")
                ok = False
        return ok

    def workspace_ok(self, p, chk: Check, tag=""):
        c = self.cfg
        if p is None or len(p) < 3:
            chk.err(f"{tag}좌표 형식 오류: {p}")
            return False
        x, y, z = p[0], p[1], p[2]
        ok = True
        if not (c.x_min <= x <= c.x_max):
            chk.err(f"{tag}X={x:.1f} 작업공간({c.x_min:.0f}~{c.x_max:.0f}) 밖")
            ok = False
        if not (c.y_min <= y <= c.y_max):
            chk.err(f"{tag}Y={y:.1f} 작업공간({c.y_min:.0f}~{c.y_max:.0f}) 밖")
            ok = False
        if not (c.z_min <= z <= c.z_max):
            chk.err(f"{tag}Z={z:.1f} 작업공간({c.z_min:.0f}~{c.z_max:.0f}) 밖")
            ok = False
        r = math.sqrt(x * x + y * y + z * z)
        if r > c.reach_max_mm:
            chk.err(f"{tag}거리 {r:.0f}mm > 최대 도달반경 {c.reach_max_mm:.0f}mm")
            ok = False
        rxy = math.hypot(x, y)
        if rxy < c.reach_min_mm:
            chk.err(f"{tag}베이스 기둥 근접 (XY반경 {rxy:.0f} < {c.reach_min_mm:.0f}mm)")
            ok = False
        return ok

    # -------------------------------------------------------- movej
    def check_movej(self, q_from, q_to, vel=None, acc=None) -> Check:
        chk = Check()
        self.clamp_speed(vel, acc, chk)
        if not self.joint_ok(q_to, chk, "목표 "):
            return chk
        if q_from is not None:
            steps = [abs(q_to[i] - q_from[i]) for i in range(6)]
            m = max(steps)
            j = steps.index(m) + 1
            if m > self.cfg.max_joint_step_deg:
                chk.err(f"J{j} 한 번에 {m:.0f}° 회전 (> {self.cfg.max_joint_step_deg:.0f}°) - 경유점 추가 필요")
            elif m > self.cfg.warn_joint_step_deg:
                chk.warn(f"J{j} 큰 회전 {m:.0f}°")
        if self.kin is not None:
            n = max(2, self.cfg.path_samples)
            base = q_from if q_from is not None else q_to
            for k in range(1, n + 1):
                s = k / n
                q = [base[i] + (q_to[i] - base[i]) * s for i in range(6)]
                p = self.kin.fk(q)
                if p is None:
                    chk.warn("FK 계산 실패 - 작업공간 검사 생략")
                    break
                tag = "목표 " if k == n else f"경로 {int(s*100)}% "
                if not self.workspace_ok(p, chk, tag):
                    break
        else:
            chk.warn("로봇 미연결 - 작업공간(FK) 검사 생략")
        chk.end_q = list(q_to) if chk.ok else None
        return chk

    # -------------------------------------------------------- movel
    def check_movel(self, q_from, p_to, vel=None, acc=None) -> Check:
        chk = Check()
        self.clamp_speed(vel, acc, chk)
        if not getattr(self.cfg, "task_motion_enabled", True):
            chk.err(TASK_MOTION_OFF_MSG)
            return chk
        if p_to is None or len(p_to) != 6:
            chk.err(f"목표 좌표 형식 오류: {p_to}")
            return chk
        if not self.workspace_ok(p_to, chk, "목표 "):
            return chk
        if self.kin is None:
            chk.warn("로봇 미연결 - IK/경로 검사 생략 (실행 직전 재검사함)")
            return chk
        if q_from is None:
            chk.warn("앞 명령 오류로 시작 자세 불명 - IK/경로 검사 생략 (앞 오류 수정 후 재검증)")
            return chk

        p_from = self.kin.fk(q_from)
        if p_from is None:
            chk.err("현재 자세 FK 실패")
            return chk

        n = max(2, self.cfg.path_samples)
        seed = list(q_from)
        for k in range(1, n + 1):
            s = k / n
            p = [p_from[i] + (p_to[i] - p_from[i]) * s for i in range(3)] + \
                [p_from[3 + i] + _ang(p_to[3 + i] - p_from[3 + i]) * s for i in range(3)]
            tag = "목표 " if k == n else f"경로 {int(s*100)}% "
            if not self.workspace_ok(p, chk, tag):
                return chk
            q = self.kin.ik(p, seed)
            if q is None:
                chk.err(f"{tag}도달 불가 (IK 해 없음)")
                return chk
            if not self.joint_ok(q, chk, tag):
                return chk
            jump = max(abs(q[i] - seed[i]) for i in range(6))
            if jump > self.cfg.ik_jump_deg:
                chk.err(f"{tag}자세 반전/특이점 의심 (관절 점프 {jump:.0f}°) - movej 사용 권장")
                return chk
            if abs(q[4]) < self.cfg.singular_j5_deg:
                chk.err(f"{tag}손목 특이점 (J5={q[4]:.1f}°)")
                return chk
            if abs(q[2]) < self.cfg.singular_j3_deg:
                chk.err(f"{tag}팔 완전 펴짐 특이점 (J3={q[2]:.1f}°)")
                return chk
            seed = q
        chk.end_q = seed
        return chk

    # -------------------------------------------------------- 범위 이탈 정도 (조그 탈출 판단용)
    def joint_excess(self, q) -> float:
        c = self.cfg
        s = 0.0
        for i, x in enumerate(q):
            lo = c.joint_lower[i] + c.joint_margin_deg
            hi = c.joint_upper[i] - c.joint_margin_deg
            s += max(0.0, lo - x) + max(0.0, x - hi)
        return s

    def workspace_excess(self, p) -> float:
        c = self.cfg
        x, y, z = p[0], p[1], p[2]
        s = max(0.0, c.x_min - x) + max(0.0, x - c.x_max)
        s += max(0.0, c.y_min - y) + max(0.0, y - c.y_max)
        s += max(0.0, c.z_min - z) + max(0.0, z - c.z_max)
        s += max(0.0, math.sqrt(x * x + y * y + z * z) - c.reach_max_mm)
        s += max(0.0, c.reach_min_mm - math.hypot(x, y))
        return s

    # -------------------------------------------------------- 텔레옵(조그) 한 스텝
    def check_jog_task(self, q_now, p_next) -> Optional[str]:
        if not getattr(self.cfg, "task_motion_enabled", True):
            return TASK_MOTION_OFF_MSG
        c = Check()
        if not self.workspace_ok(p_next, c):
            return c.errors[0]
        if self.kin is not None and q_now is not None:
            q = self.kin.ik(p_next, q_now)
            if q is None:
                return "도달 불가 (IK)"
            if not self.joint_ok(q, c):
                return c.errors[0]
            if max(abs(q[i] - q_now[i]) for i in range(6)) > self.cfg.ik_jump_deg:
                return "특이점 근접 - 관절 조그로 빠져나오세요"
            if abs(q[4]) < self.cfg.singular_j5_deg:
                return f"손목 특이점 근접 (J5={q[4]:.1f}°)"
        return None

    def check_jog_joint(self, q_next) -> Optional[str]:
        c = Check()
        if not self.joint_ok(q_next, c):
            return c.errors[0]
        if self.kin is not None:
            p = self.kin.fk(q_next)
            if p is not None and not self.workspace_ok(p, c):
                return c.errors[0]
        return None
