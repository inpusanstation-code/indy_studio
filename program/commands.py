"""
명령(Command) 정의
------------------
프로그램 = 명령 dict 리스트. GUI, .py 파일, 실행기, 검증기가 모두 이 형식을 공유.

  movej    jpos[6] (deg)               vel acc label
  movel    tpos[6] (mm,mm,mm,deg×3)    vel acc label
  home                                  (설정의 HOME 관절값으로 movej)
  do       addr state
  gripper  action: open|close
  vacuum   action: on|off|blow
  wait     sec
  wait_di  addr state timeout          (timeout 초과 시 정지)
  plc_write device value               (예: M200 1)
  wait_plc device value timeout
  comment  text
"""
from typing import Any, Dict, List

CMD_TYPES = ["movej", "movel", "home", "via", "do", "gripper", "vacuum", "wait",
             "wait_di", "plc_write", "wait_plc", "comment", "vision_guide"]
MOTION_TYPES = {"movej", "movel", "home", "via"}


def _vec6(v, name):
    if not isinstance(v, (list, tuple)) or len(v) != 6:
        raise ValueError(f"{name}는 숫자 6개여야 합니다: {v}")
    return [round(float(x), 4) for x in v]


def _opt_num(v):
    if v is None or v == "":
        return None
    return float(v)


def normalize(c: Dict[str, Any]) -> Dict[str, Any]:
    t = c.get("type")
    if t not in CMD_TYPES:
        raise ValueError(f"알 수 없는 명령: {t}")
    label = str(c.get("label", "") or "")
    if t == "movej":
        out = {"type": t, "jpos": _vec6(c.get("jpos"), "jpos"), "vel": _opt_num(c.get("vel")),
               "acc": _opt_num(c.get("acc")), "label": label}
        if c.get("ik_tpos") is not None:
            # 작업좌표 목표를 '관절 이동'으로: 실행 직전에 IK 로 jpos 를 계산 (jpos 는 IK 시작값 = 교시 자세)
            out["ik_tpos"] = _vec6(c["ik_tpos"], "ik_tpos")
            for k in ("ik_min_z", "ik_ref_z", "ik_h", "ik_min_h"):   # IK 안 풀리면 이 높이까지 낮춰 봄 / 교시점 Z (표시용)
                if c.get(k) is not None:
                    out[k] = float(c[k])
            if c.get("ik_dir") is not None:          # 툴 방향 진입: 이 방향(단위벡터)을 따라 교시점 쪽으로 낮춤
                d = [float(x) for x in c["ik_dir"]][:3]
                if len(d) != 3:
                    raise ValueError("ik_dir 는 3개 값")
                out["ik_dir"] = d
        return out
    if t == "movel":
        out = {"type": t, "tpos": _vec6(c.get("tpos"), "tpos"), "vel": _opt_num(c.get("vel")),
               "acc": _opt_num(c.get("acc")), "label": label}
        if c.get("guide"):                       # 이 교시점의 '놓는 위치 카메라 보정' 결과를 같이 적용
            out["guide"] = str(c["guide"])
        return out
    if t == "vision_guide":
        # 놓는 위치 카메라 보정: 지금 자세(진입 지점)에서 재고 조금 옮김 → 이후 guide=point 인 직선 이동에 같은 양 적용
        return {"type": t, "point": str(c.get("point") or ""), "label": label}
    if t == "home":
        return {"type": t, "label": label}
    if t == "via":
        # 경유점 거치기 (안전 설정의 HOME 경유점 목록). dir=in: 경유 구역 점으로 들어감(목록 거꾸로), out: 나옴(목록 순서)
        # near: 들어갈 점 좌표 - 이미 그 근처(150 mm)면 생략
        d = "out" if str(c.get("dir", "in")) == "out" else "in"
        out = {"type": t, "dir": d, "set": str(c.get("set") or "@home"), "label": label}
        if c.get("near") is not None:
            out["near"] = [round(float(x), 3) for x in list(c["near"])[:3]]
        return out
    if t == "do":
        return {"type": t, "addr": int(c["addr"]), "state": _bool(c.get("state")), "label": label}
    if t == "gripper":
        a = str(c.get("action", "")).lower()
        if a not in ("open", "close"):
            raise ValueError(f"gripper action은 open/close: {a}")
        return {"type": t, "action": a, "label": label}
    if t == "vacuum":
        a = str(c.get("action", "")).lower()
        if a not in ("on", "off", "blow"):
            raise ValueError(f"vacuum action은 on/off/blow: {a}")
        return {"type": t, "action": a, "label": label}
    if t == "wait":
        s = float(c.get("sec", 0))
        if not (0 <= s <= 3600):
            raise ValueError(f"wait 시간 범위 오류: {s}")
        return {"type": t, "sec": s, "label": label}
    if t == "wait_di":
        return {"type": t, "addr": int(c["addr"]), "state": _bool(c.get("state", True)),
                "timeout": float(c.get("timeout", 10)), "label": label}
    if t == "plc_write":
        return {"type": t, "device": str(c["device"]).upper(), "value": int(c.get("value", 1)), "label": label}
    if t == "wait_plc":
        return {"type": t, "device": str(c["device"]).upper(), "value": int(c.get("value", 1)),
                "timeout": float(c.get("timeout", 10)), "label": label}
    return {"type": "comment", "text": str(c.get("text", "")), "label": label}


def _bool(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "on", "yes")
    return bool(v)


def normalize_all(cmds: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for i, c in enumerate(cmds):
        try:
            out.append(normalize(c))
        except Exception as e:
            raise ValueError(f"{i+1}번 명령: {e}")
    return out


def _v(x):
    return "[" + ", ".join(f"{a:.2f}" for a in x) + "]"


def describe(c: Dict[str, Any]) -> str:
    t = c["type"]
    sp = ""
    if t in ("movej", "movel"):
        sp = f" v{c['vel']:.0f}" if c.get("vel") else ""
        sp += f" a{c['acc']:.0f}" if c.get("acc") else ""
    if t == "movej":
        if c.get("ik_tpos"):
            return f"movej → {_v(c['ik_tpos'])} (관절 이동, 실행 시 IK){sp}"
        return f"movej {_v(c['jpos'])}{sp}"
    if t == "movel":
        return f"movel {_v(c['tpos'])}{sp}"
    if t == "home":
        return "HOME"
    if t == "via":
        s = c.get("set") or "@home"
        return f"경유점 {'HOME 경유점' if s == '@home' else s} 거침 (" + ("들어감" if c.get("dir") != "out" else "나옴") + ")"
    if t == "do":
        return f"DO{c['addr']} = {'ON' if c['state'] else 'OFF'}"
    if t == "gripper":
        return f"그리퍼 {c['action']}"
    if t == "vacuum":
        return f"진공 {c['action']}"
    if t == "wait":
        return f"대기 {c['sec']}s"
    if t == "wait_di":
        return f"DI{c['addr']} == {'ON' if c['state'] else 'OFF'} 대기 (≤{c['timeout']}s)"
    if t == "plc_write":
        return f"PLC {c['device']} ← {c['value']}"
    if t == "vision_guide":
        return f"놓는 위치 카메라 보정 ({c.get('point', '')})"
    if t == "wait_plc":
        return f"PLC {c['device']} == {c['value']} 대기 (≤{c['timeout']}s)"
    return f"# {c.get('text', '')}"
