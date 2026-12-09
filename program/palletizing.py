"""
팔레타이징 / 디팔레타이징 명령 생성
-----------------------------------
P1(원점 박스), P2(열 방향 끝 박스), P3(행 방향 끝 박스) 3점 티칭 → rows×cols×layers 격자.
결과는 일반 명령 리스트(movel + vacuum/gripper)라서 그대로 검증/실행/.py Export 가능.

기존 코드 대비 수정:
  - 디팔레타이징은 '맨 위층부터' 꺼냄 (기존: 1층부터 → 위 박스와 충돌)
  - 시퀀스에 joint=None 저장 → 로드 시 [0,0,0,0,0,0] 로 movej 되던 위험 제거
  - 진입(Down) 구간은 속도 절반
"""
import math
from typing import List


def generate_grid(p1, p2, p3, rows, cols, layers=1, dz_layer=0.0) -> List[dict]:
    rows, cols, layers = int(rows), int(cols), int(layers)
    if rows < 1 or cols < 1 or layers < 1:
        raise ValueError("행/열/층은 1 이상")
    vx = [(p2[i] - p1[i]) / (cols - 1) if cols > 1 else 0.0 for i in range(3)]
    vy = [(p3[i] - p1[i]) / (rows - 1) if rows > 1 else 0.0 for i in range(3)]
    out = []
    for l in range(layers):
        for r in range(rows):
            for c in range(cols):
                xyz = [p1[i] + r * vy[i] + c * vx[i] for i in range(3)]
                xyz[2] += l * float(dz_layer)
                out.append({"layer": l + 1, "row": r + 1, "col": c + 1,
                            "task": [round(v, 3) for v in xyz] + list(p1[3:6])})
    return out


def tool_z_vector(task):
    """UVW → 툴 Z축(Base 기준). R = Rz(W)·Ry(V)·Rx(U) 가정"""
    u, v, w = (math.radians(a) for a in task[3:6])
    # R의 3번째 열
    return [math.cos(w) * math.sin(v) * math.cos(u) + math.sin(w) * math.sin(u),
            math.sin(w) * math.sin(v) * math.cos(u) - math.cos(w) * math.sin(u),
            math.cos(v) * math.cos(u)]


def approach_dir(task, mode="base_z"):
    """진입 방향 단위벡터 (교시점 → 진입 지점). base_z = 수직 위, tool_z = 툴 Z 반대쪽 (툴이 뒤로 빠지는 방향)"""
    if mode == "tool_z":
        return [-x for x in tool_z_vector(task)]
    return [0.0, 0.0, 1.0]


def approach_of(task, h, mode="base_z"):
    if mode == "tool_z":
        z = tool_z_vector(task)
        return [task[0] - h * z[0], task[1] - h * z[1], task[2] - h * z[2]] + list(task[3:6])
    t = list(task)
    t[2] += h
    return t


def build_sequence(pick_task, positions, approach=100.0, vel=30, acc=30, tool="vacuum",
                   depalletize=False, approach_mode="base_z") -> List[dict]:
    down_v = max(5, int(vel) // 2)
    grab = {"vacuum": {"type": "vacuum", "action": "on"},
            "gripper": {"type": "gripper", "action": "close"}}.get(tool)
    release = {"vacuum": {"type": "vacuum", "action": "off"},
               "gripper": {"type": "gripper", "action": "open"}}.get(tool)

    def visit(task, act, tag):
        a = approach_of(task, approach, approach_mode)
        seq = [{"type": "movel", "tpos": a, "vel": vel, "acc": acc, "label": f"{tag}_up"},
               {"type": "movel", "tpos": list(task), "vel": down_v, "acc": acc, "label": f"{tag}"}]
        if act is not None:
            seq.append(dict(act, label=f"{tag}_{act.get('action')}"))
        seq.append({"type": "movel", "tpos": a, "vel": vel, "acc": acc, "label": f"{tag}_ret"})
        return seq

    order = positions
    if depalletize:  # 위층부터
        order = sorted(positions, key=lambda p: (-p["layer"], p["row"], p["col"]))

    cmds = [{"type": "comment", "text": f"{'디팔레타이징' if depalletize else '팔레타이징'} "
                                        f"{len(positions)}개, approach {approach}mm ({approach_mode}), tool={tool}"}]
    for p in order:
        tag = f"L{p['layer']}R{p['row']}C{p['col']}"
        if depalletize:
            cmds += visit(p["task"], grab, f"pal_{tag}")
            cmds += visit(pick_task, release, f"out_{tag}")
        else:
            cmds += visit(pick_task, grab, f"pick_{tag}")
            cmds += visit(p["task"], release, f"pal_{tag}")
    return cmds


def unify_axes(p1, p2, p3, axes: str):
    """P2, P3의 지정 축을 P1 값으로 통일 (예: 'z')"""
    idx = {"x": 0, "y": 1, "z": 2, "u": 3, "v": 4, "w": 5}
    p2, p3 = list(p2), list(p3)
    for ch in (axes or "").lower():
        if ch in idx:
            p2[idx[ch]] = p1[idx[ch]]
            p3[idx[ch]] = p1[idx[ch]]
    return p2, p3
