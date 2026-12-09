"""
기존 JSON (Indy_move.py v43 이하) → 명령 리스트 변환
- joint 가 없거나 전부 0인 항목은 movej 하지 않고 movel(task)로 변환
  (기존 코드는 [0,0,0,0,0,0] 로 movej 해서 특이자세로 돌진하던 버그가 있었음)
"""
import json
from typing import List

from .commands import normalize


def _valid_joint(j):
    return isinstance(j, list) and len(j) == 6 and any(abs(float(x)) > 1e-6 for x in j)


def load_legacy_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    cmds: List[dict] = []
    name = "legacy"

    if isinstance(data, dict) and "sequence" in data:
        info = data.get("pallet_info", {})
        tool = info.get("tool_type", "vacuum")
        name = f"pallet_{info.get('rows', '')}x{info.get('cols', '')}x{info.get('layers', '')}"
        for s in data["sequence"]:
            act = s.get("action", "move")
            label = s.get("type", "")
            cmds.append(normalize({"type": "movel", "tpos": s["task"], "label": label}))
            if act in ("pick", "place") and tool != "none":
                if tool == "vacuum":
                    cmds.append(normalize({"type": "vacuum", "action": "on" if act == "pick" else "off"}))
                else:
                    cmds.append(normalize({"type": "gripper", "action": "close" if act == "pick" else "open"}))
        return {"name": name, "commands": cmds}

    wps = data.get("waypoints") if isinstance(data, dict) else data
    if not isinstance(wps, list):
        raise ValueError("waypoints/sequence 를 찾을 수 없습니다")
    for i, wp in enumerate(wps):
        lbl = wp.get("name", f"WP{i+1}")
        if _valid_joint(wp.get("joint")):
            cmds.append(normalize({"type": "movej", "jpos": wp["joint"], "label": lbl}))
        elif wp.get("task"):
            cmds.append(normalize({"type": "movel", "tpos": wp["task"], "label": lbl}))
    return {"name": name, "commands": cmds}
