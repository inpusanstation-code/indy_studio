"""
가상 실행 (Dry Run / 미리보기)
------------------------------
실기 연결을 그대로 유지한 채, 프로그램을 '계산만으로' 재생한다.
- 로봇에는 이동/IO 명령을 절대 보내지 않음
- 연결돼 있으면 컨트롤러의 forward_kin / inverse_kin(순수 계산 API)을 써서 실제 기구학으로 궤적 계산
- 시작 자세: 연결 시 현재 실제 자세, 미연결 시 HOME 관절값
- IO/대기 명령은 이벤트로 기록 (wait_di, wait_plc 는 '즉시 충족'으로 가정)
- 시간은 속도% 기반 추정치 (실제 사이클타임과 다를 수 있음)
"""
from __future__ import annotations

import math
from typing import List

from program.commands import describe, normalize_all
from .executor import validate_program
from .safety import Check

JOINT_SPEED_100 = 180.0   # deg/s @ 100% (추정)
TCP_SPEED_100 = 1000.0    # mm/s  @ 100% (추정)
SETTLE_S = 0.15
MAX_SAMPLES = 40


def _ang(d):
    return (d + 180.0) % 360.0 - 180.0


def dry_run(robot, commands: List[dict]) -> dict:
    from core.executor import resolve_ik, unwrap_joints
    cmds = unwrap_joints(robot, resolve_ik(robot, normalize_all(commands)))
    v = robot.validator
    kin = v.kin if robot.connected else None
    rep = validate_program(robot, cmds, plc_ok=True)
    tool = robot.cfg.tool

    if robot.connected:
        q = robot.current_q()
        start = "현재 실제 자세"
    else:
        q = list(robot.cfg.home_jpos)
        start = "HOME (미연결)"
    p = kin.fk(q) if (kin and q) else None

    t = 0.0
    frames = [{"t": 0.0, "i": -1, "q": _r(q), "p": _r(p), "seg": ""}]
    events, notes = [], []
    if kin is None:
        notes.append("로봇 미연결: 컨트롤러 기구학을 못 써서 movej 경로의 좌표는 표시되지 않습니다.")

    def push(i, qq, pp, seg, bad=False, tt=None):
        frames.append({"t": round(t if tt is None else tt, 4), "i": i, "q": _r(qq), "p": _r(pp), "seg": seg, "bad": bad})

    for i, c in enumerate(cmds):
        typ = c["type"]
        bad = not rep["items"][i]["ok"]
        if typ in ("movej", "home", "via"):
            if typ == "via":
                segs = [(list(x), robot.via_speed(c.get("set", "@home"))[0], "via") for x in robot.via_plan(c.get("dir", "in"), q, c.get("near"), c.get("set", "@home"))]
            elif typ == "home":
                segs = [(list(x), robot.cfg.home_via_vel, "movej") for x in robot.home_via_plan(q)]
                segs.append((list(robot.cfg.home_jpos), robot.cfg.home_vel, "movej"))
            else:
                segs = [(c["jpos"], c.get("vel"), "movej")]
            for tgt, vel, segname in segs:
                q, p, t = _joint_seg(i, q, p, t, tgt, _vel(v, vel, c.get("acc")), segname, bad, kin, push, frames)

        elif typ == "movel":
            tgt = c["tpos"]
            vel = _vel(v, c.get("vel"), c.get("acc"))
            if p is None:
                p = tgt
                q = kin.ik(tgt, q) if (kin and q) else None
                push(i, q, p, "movel", bad)
                continue
            dist = math.dist(p[:3], tgt[:3])
            rot = max(abs(_ang(tgt[3 + k] - p[3 + k])) for k in range(3))
            dur = max(dist / (TCP_SPEED_100 * vel / 100.0), rot / (JOINT_SPEED_100 * vel / 100.0)) + SETTLE_S
            n = max(2, min(MAX_SAMPLES, math.ceil(max(dist / 10.0, rot / 3.0))))
            p0, t0, seed = list(p), t, q
            for k in range(1, n + 1):
                s = k / n
                pk = [p0[j] + (tgt[j] - p0[j]) * s for j in range(3)] + \
                     [p0[3 + j] + _ang(tgt[3 + j] - p0[3 + j]) * s for j in range(3)]
                qk = kin.ik(pk, seed) if (kin and seed) else None
                if kin and seed and qk is None:
                    bad = True
                seed = qk if qk else seed
                t = t0 + dur * s
                push(i, qk, pk, "movel", bad)
            p, q = list(tgt), (seed if kin else None)

        else:
            txt, dt = describe(c), 0.0
            if typ == "wait":
                dt = c["sec"]
            elif typ == "gripper":
                dt = tool.gripper_close_delay if c["action"] == "close" else tool.gripper_open_delay
            elif typ == "vacuum":
                dt = tool.blow_time if c["action"] == "blow" else tool.vacuum_delay
            elif typ in ("wait_di", "wait_plc"):
                txt += "  → (가상: 즉시 충족으로 가정)"
            if typ != "comment":
                events.append({"t": round(t, 3), "i": i, "text": txt})
            t += dt
            push(i, q, p, "hold", False)

    return {"ok": True, "frames": frames, "events": events, "total": round(t, 2),
            "report": rep, "start": start, "notes": notes,
            "text": [describe(c) for c in cmds], "connected": robot.connected,
            "limits": {"lower": v.cfg.joint_lower, "upper": v.cfg.joint_upper, "margin": v.cfg.joint_margin_deg},
            "workspace": {k: getattr(v.cfg, k) for k in
                          ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max", "reach_max_mm", "reach_min_mm")}}


def _vel(v, vel, acc):
    chk = Check()
    v.clamp_speed(vel, acc, chk)
    return chk.vel or v.cfg.default_vel


def _r(x):
    return [round(float(a), 2) for a in x] if x else None


def _joint_seg(i, q, p, t, tgt, vel, seg, bad, kin, push, frames):
    """movej 한 구간 보간 (HOME 경유점도 같은 방식)"""
    if q is None:
        q = list(tgt)
        p = kin.fk(q) if kin else None
        push(i, q, p, seg, bad)
        return q, p, t
    span = max(abs(tgt[k] - q[k]) for k in range(6))
    dur = span / (JOINT_SPEED_100 * vel / 100.0) + SETTLE_S
    n = max(2, min(MAX_SAMPLES, math.ceil(span / 3.0)))
    q0, t0 = list(q), t
    for k in range(1, n + 1):
        s_ = k / n
        qk = [q0[j] + (tgt[j] - q0[j]) * s_ for j in range(6)]
        pk = kin.fk(qk) if kin else None
        t = t0 + dur * s_
        push(i, qk, pk, seg, bad, t)
    return list(tgt), frames[-1]["p"], t
