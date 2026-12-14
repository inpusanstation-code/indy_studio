"""
.py 형식 프로그램 Import / Export
---------------------------------
JSON은 좌표만 담기 좋고 동작 흐름(반복, 조건, IO 순서)을 담기 어려워서
'파이썬 문법으로 쓴 명령 스크립트'로 저장/불러오기 한다.

파일 구조 (Export가 자동 생성, 직접 편집 가능):

    # INDY_STUDIO_FILE kind=program
    PROGRAM = {"name": "...", "kind": "program", ...}
    P = { "P1": [...], ... }                       # 위치 테이블
    def build(p):                                  # p = ProgramBuilder
        p.movej(P["P1"], vel=30, acc=30)
        for i in range(3):
            p.movel(p.offset(P["P2"], dz=50*i))
        p.vacuum("on"); p.wait(0.5)

Import 시:
  - ast 검사로 import(math 제외), 밑줄 속성 접근, open/exec 등 위험 구문 차단
  - build(p)를 실행해 '명령 리스트'를 만든 뒤 → 전체 사전검증 → 실행
    (즉 파일 코드가 로봇을 직접 움직이지 않음. 실행 전에 모든 동작이 검증됨)

파일명 자동 규칙:
  IndyProg_<이름>_<YYYYMMDD_HHMMSS>.py  : 동작 명령 포함 프로그램
  IndyPos_<이름>_<YYYYMMDD_HHMMSS>.py   : 위치(좌표) 테이블 전용
"""
from __future__ import annotations

import ast
import math
import os
import pprint
import re
import threading
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from core import config as _config
from .commands import normalize, normalize_all

MARKER = "# INDY_STUDIO_FILE"
PREFIX = {"program": "IndyProg", "positions": "IndyPos"}
MAX_COMMANDS = 20000
BUILD_TIMEOUT_S = 5.0


# =================================================================== Builder

MIN_APPROACH_MM = 20.0      # 진입 높이 자동 낮추기 하한 (교시점 위 20 mm 밑으로는 안 낮춤)

class ProgramBuilder:
    """.py 파일의 build(p)에서 쓰는 API. 호출 = 명령 1개 추가 (로봇 직접 제어 X)"""

    def __init__(self):
        self.commands: List[dict] = []
        self._vel = None
        self._acc = None

    def _add(self, c):
        if len(self.commands) >= MAX_COMMANDS:
            raise RuntimeError(f"명령 수가 {MAX_COMMANDS}개를 넘었습니다 (무한 반복?)")
        self.commands.append(normalize(c))

    # --- 이동
    def speed(self, vel=None, acc=None):
        """이후 movej/movel 기본 속도"""
        self._vel, self._acc = vel, acc

    def movej(self, jpos, vel=None, acc=None, label="", dz=0):
        """dz != 0 : 교시점 진입 지점(dz mm)으로 '관절 이동' (직선 경로가 특이점을 지날 때).
        교시점의 진입 방향이 '툴 Z' 면 툴 방향으로 dz 만큼 뒤로 뺀 지점"""
        self._via_zone(jpos)
        if dz and _dir_of(jpos) == "tool_z":
            from .palletizing import approach_dir, approach_of
            t = _pos(jpos, "task")
            self._add({"type": "movej", "jpos": _pos(jpos, "joint"), "ik_tpos": approach_of(t, float(dz), "tool_z"),
                       "ik_dir": approach_dir(t, "tool_z"), "ik_h": float(dz),
                       "ik_min_h": min(float(dz), MIN_APPROACH_MM) if dz > 0 else float(dz),
                       "vel": vel or self._vel, "acc": acc or self._acc, "label": label})
            return
        if dz:
            tgt = self.offset(jpos, dz=dz)
            ref = tgt[2] - float(dz)
            self._add({"type": "movej", "jpos": _pos(jpos, "joint"), "ik_tpos": tgt,
                       "ik_min_z": ref + min(float(dz), MIN_APPROACH_MM) if dz > 0 else None, "ik_ref_z": ref,
                       "vel": vel or self._vel, "acc": acc or self._acc, "label": label})
            return
        self._add({"type": "movej", "jpos": _pos(jpos, "joint"), "vel": vel or self._vel,
                   "acc": acc or self._acc, "label": label})

    def movel(self, tpos, vel=None, acc=None, label=""):
        self._via_zone(tpos)
        pt = tpos if isinstance(tpos, dict) else getattr(tpos, "pt", None)
        c = {"type": "movel", "tpos": _pos(tpos, "task"), "vel": vel or self._vel, "acc": acc or self._acc, "label": label}
        if isinstance(pt, dict) and pt.get("vision_guide") and pt.get("name"):
            # 교시점 '카메라 보정' 켜짐: 그 점으로 내려가기 직전(진입 지점)에서 재고 옮김, 이 점 직선 이동에 같이 적용
            if tpos is pt and not any(x.get("type") == "vision_guide" and x.get("point") == pt["name"] for x in self.commands[-2:]):
                self._add({"type": "vision_guide", "point": pt["name"], "label": f"{pt['name']} 카메라 보정"})
            c["guide"] = pt["name"]
        self._add(c)

    def vision_guide(self, pt, label=""):
        """놓는 위치 카메라 보정을 직접 넣을 때 (지금 자세에서). 이후 이 점으로 가는 직선 이동에 적용"""
        name = pt.get("name") if isinstance(pt, dict) else str(pt)
        self._add({"type": "vision_guide", "point": name, "label": label})

    def home(self, label=""):
        self._zone = ""                         # HOME 은 경유 구역 밖 (HOME 경유점은 HOME 명령이 따로 처리)
        self._add({"type": "home", "label": label})

    def _via_zone(self, target):
        """교시점 '경유' 켬 = 그 점(진입 지점 포함)은 경유 구역 안. 구역 밖 ↔ 안을 오갈 때 경유점 명령을 끼워 넣음"""
        pt = target if isinstance(target, dict) else getattr(target, "pt", None)
        if not isinstance(pt, dict) or "via" not in pt:
            return
        v = via_set(pt.get("via"))                  # "" = 경유 없음, "@home" = HOME 경유점, 그 밖 = 이름 붙인 경유점
        z = getattr(self, "_zone", None) or ""
        if v != z:
            if z:                                   # 앞 구역에서 나옴
                self._add({"type": "via", "dir": "out", "set": z, "label": f"경유점({_vname(z)}) 거쳐 나옴 → {pt.get('name', '')}"})
            if v:                                   # 새 구역으로 들어감
                near = (pt.get("task") or [None])[:3]
                self._add({"type": "via", "dir": "in", "set": v, "near": near if near and None not in near else None,
                           "label": f"경유점({_vname(v)}) 거쳐 {pt.get('name', '')} 쪽으로"})
        self._zone = v

    # --- IO
    def do(self, addr, state, label=""):
        self._add({"type": "do", "addr": addr, "state": state, "label": label})

    def gripper(self, action, label=""):
        self._add({"type": "gripper", "action": action, "label": label})

    def vacuum(self, action, label=""):
        self._add({"type": "vacuum", "action": action, "label": label})

    def wait(self, sec, label=""):
        self._add({"type": "wait", "sec": sec, "label": label})

    def wait_di(self, addr, state=True, timeout=10, label=""):
        self._add({"type": "wait_di", "addr": addr, "state": state, "timeout": timeout, "label": label})

    def plc_write(self, device, value=1, label=""):
        self._add({"type": "plc_write", "device": device, "value": value, "label": label})

    def wait_plc(self, device, value=1, timeout=10, label=""):
        self._add({"type": "wait_plc", "device": device, "value": value, "timeout": timeout, "label": label})

    def comment(self, text):
        self._add({"type": "comment", "text": text})

    # --- 좌표 계산 도우미
    @staticmethod
    def approach(pt, h):
        """교시점의 진입 지점: 진입 방향(점별 설정: 수직 위 / 툴 Z 뒤쪽)으로 h mm"""
        from .palletizing import approach_of
        out = _PtPos(approach_of(_pos(pt, "task"), float(h), _dir_of(pt)))
        out.pt = pt if isinstance(pt, dict) else None
        return out

    @staticmethod
    def offset(tpos, dx=0, dy=0, dz=0, du=0, dv=0, dw=0):
        t = _pos(tpos, "task")
        return [t[0] + dx, t[1] + dy, t[2] + dz, t[3] + du, t[4] + dv, t[5] + dw]


def via_set(v) -> str:
    """교시점 via 값 정리: True(예전) → @home, False/None → '', 문자열 = 경유점 이름"""
    if v is True:
        return "@home"
    if not v:
        return ""
    return str(v)


def _vname(v):
    return "HOME 경유점" if v == "@home" else v


class _PtPos(list):
    """p.approach() 결과: 좌표 + 어느 교시점의 진입 지점인지 (경유 구역 판단용)"""
    pt = None


def _dir_of(v):
    return "tool_z" if isinstance(v, dict) and v.get("approach_dir") == "tool_z" else "base_z"


def _pos(v, key):
    """P 테이블 항목이 {"joint":..,"task":..} dict여도 받아줌"""
    if isinstance(v, dict):
        name = v.get("name")
        v = v.get(key)
        if v is None and name:
            raise ValueError(f"교시점 '{name}' 의 {key} 좌표가 없습니다 (아직 교시 안 됨)")
    if v is None:
        raise ValueError(f"{key} 좌표가 없습니다")
    return list(v)


# =================================================================== 안전 로딩
_ALLOWED_BUILTINS = {
    "range": range, "len": len, "enumerate": enumerate, "list": list, "dict": dict,
    "tuple": tuple, "float": float, "int": int, "abs": abs, "min": min, "max": max,
    "round": round, "zip": zip, "sum": sum, "bool": bool, "str": str, "print": print,
    "True": True, "False": False, "None": None, "reversed": reversed, "sorted": sorted,
}
_FORBIDDEN_NAMES = {"open", "exec", "eval", "compile", "getattr", "setattr", "delattr",
                    "globals", "locals", "vars", "__import__", "input", "breakpoint", "exit", "quit"}


def _safe_import(name, *a, **k):
    if name == "math":
        return math
    raise ImportError(f"import '{name}' 는 허용되지 않습니다 (math만 가능)")


def check_source(src: str):
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                if n.name != "math":
                    raise ValueError(f"{node.lineno}행: import {n.name} 금지 (math만 허용)")
        elif isinstance(node, ast.ImportFrom):
            raise ValueError(f"{node.lineno}행: from-import 금지")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ValueError(f"{node.lineno}행: 밑줄 속성 접근 금지 ({node.attr})")
        elif isinstance(node, ast.Name) and (node.id in _FORBIDDEN_NAMES or node.id.startswith("__")):
            raise ValueError(f"{node.lineno}행: '{node.id}' 사용 금지")
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await)):
            raise ValueError(f"{getattr(node, 'lineno', '?')}행: 허용되지 않는 구문")
    return tree


def load_py(path: str, ctx: Optional[dict] = None) -> Dict:
    """→ {"name", "kind", "commands", "positions", "meta", "path"}
    ctx: 파일 안에서 쓸 이름 (프로젝트 프로필의 PT 교시점 / IO 신호 주소)"""
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()
    if MARKER not in src[:500]:
        raise ValueError("Indy Studio 프로그램 파일이 아닙니다 (첫 줄 '# INDY_STUDIO_FILE' 없음)")
    check_source(src)
    ns = {"__builtins__": {**_ALLOWED_BUILTINS, "__import__": _safe_import}, "math": math}
    if ctx is None:
        from core.project import PointTable, IoTable
        ctx = {"PT": PointTable(), "IO": IoTable()}
    ns.update(ctx)
    builder = ProgramBuilder()
    err = []

    def run():
        try:
            exec(compile(src, os.path.basename(path), "exec"), ns)
            if callable(ns.get("build")):
                ns["build"](builder)
        except Exception as e:
            err.append(e)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(BUILD_TIMEOUT_S)
    if th.is_alive():
        raise TimeoutError(f"build() 가 {BUILD_TIMEOUT_S}s 안에 끝나지 않음 (무한루프?)")
    if err:
        raise ValueError(f"파일 실행 오류: {err[0]}")

    meta = ns.get("PROGRAM", {}) if isinstance(ns.get("PROGRAM"), dict) else {}
    positions = ns.get("POSITIONS") or {}
    cmds = builder.commands
    if not cmds and positions:
        # 좌표 전용 파일 → joint 있으면 movej, 없으면 movel 로 순서대로
        for name, v in positions.items():
            if isinstance(v, dict) and v.get("joint"):
                cmds.append(normalize({"type": "movej", "jpos": v["joint"], "label": name}))
            elif isinstance(v, dict) and v.get("task"):
                cmds.append(normalize({"type": "movel", "tpos": v["task"], "label": name}))
    return {"name": meta.get("name") or _name_from_file(path), "kind": meta.get("kind", "program"),
            "commands": cmds, "positions": positions, "meta": meta, "path": path}


def _name_from_file(path):
    b = os.path.splitext(os.path.basename(path))[0]
    m = re.match(r"Indy(Prog|Pos)_(.+)_\d{8}_\d{6}$", b)
    return m.group(2) if m else b


# =================================================================== Export
def safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", (name or "").strip())
    return name[:60] or "untitled"


def auto_filename(name: str, kind: str = "program") -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{PREFIX.get(kind, 'IndyProg')}_{safe_name(name)}_{ts}.py"


def _ident(label: str, used: set, n: int) -> str:
    s = re.sub(r"\W", "_", label or "")
    if not s or not re.match(r"[A-Za-z_]", s) or s in used:
        s = f"P{n}"
        while s in used:
            n += 1
            s = f"P{n}"
    used.add(s)
    return s


def _r(v):
    return [round(float(x), 4) for x in v]


def render_program(name: str, commands: List[dict], robot_model: str = "", description: str = "") -> str:
    cmds = normalize_all(commands)
    used, ptable, body = set(), {}, []
    n = 1
    for c in cmds:
        t = c["type"]
        lbl = f', label={c["label"]!r}' if c.get("label") else ""
        sp = (f', vel={c["vel"]:g}' if c.get("vel") else "") + (f', acc={c["acc"]:g}' if c.get("acc") else "")
        if t in ("movej", "movel"):
            key = _ident(c.get("label"), used, n)
            n += 1
            ptable[key] = _r(c["jpos"] if t == "movej" else c["tpos"])
            body.append(f'    p.{t}(P["{key}"]{sp}{lbl})')
        elif t == "home":
            body.append(f"    p.home({lbl.lstrip(', ')})")
        elif t == "do":
            body.append(f'    p.do({c["addr"]}, {c["state"]}{lbl})')
        elif t in ("gripper", "vacuum"):
            body.append(f'    p.{t}("{c["action"]}"{lbl})')
        elif t == "wait":
            body.append(f'    p.wait({c["sec"]:g}{lbl})')
        elif t == "wait_di":
            body.append(f'    p.wait_di({c["addr"]}, {c["state"]}, timeout={c["timeout"]:g}{lbl})')
        elif t == "plc_write":
            body.append(f'    p.plc_write("{c["device"]}", {c["value"]}{lbl})')
        elif t == "wait_plc":
            body.append(f'    p.wait_plc("{c["device"]}", {c["value"]}, timeout={c["timeout"]:g}{lbl})')
        else:
            body.append(f'    p.comment({c.get("text", "")!r})')
    if not body:
        body = ["    pass"]
    meta = {"name": name, "kind": "program", "created": datetime.now().isoformat(timespec="seconds"),
            "robot_model": robot_model, "description": description, "commands": len(cmds)}
    ptxt = "P = {\n" + "".join(f'    "{k}": {v},\n' for k, v in ptable.items()) + "}\n"
    return (f"{MARKER} kind=program\n"
            "# -*- coding: utf-8 -*-\n"
            "# Indy Studio 동작 프로그램 (Import 가능). build(p) 안의 명령이 순서대로 실행됩니다.\n"
            "# movej 위치 = 관절각[deg] J1~J6 / movel 위치 = [X,Y,Z mm, U,V,W deg] (Base 기준)\n"
            "# 사용 가능: p.movej p.movel p.home p.do p.gripper p.vacuum p.wait p.wait_di\n"
            "#            p.plc_write p.wait_plc p.comment p.speed p.offset p.approach, for/if/range, math\n\n"
            f"PROGRAM = {pprint.pformat(meta, width=100, sort_dicts=False)}\n\n"
            f"{ptxt}\n\n"
            "def build(p):\n" + "\n".join(body) + "\n")


def render_positions(name: str, positions: Dict[str, dict], robot_model: str = "") -> str:
    meta = {"name": name, "kind": "positions", "created": datetime.now().isoformat(timespec="seconds"),
            "robot_model": robot_model, "count": len(positions)}
    lines = []
    for k, v in positions.items():
        ent = {}
        if v.get("joint"):
            ent["joint"] = _r(v["joint"])
        if v.get("task"):
            ent["task"] = _r(v["task"])
        lines.append(f'    "{k}": {ent},')
    return (f"{MARKER} kind=positions\n"
            "# -*- coding: utf-8 -*-\n"
            "# Indy Studio 좌표 테이블 (Import 시 joint 있으면 movej, 없으면 movel 로 순서대로 변환)\n"
            "# joint = [J1..J6 deg], task = [X,Y,Z mm, U,V,W deg]\n\n"
            f"PROGRAM = {pprint.pformat(meta, width=100, sort_dicts=False)}\n\n"
            "POSITIONS = {\n" + "\n".join(lines) + "\n}\n")


def export_program(name, commands, robot_model="", description="", folder=None) -> str:
    folder = folder or _config.program_dir()
    path = os.path.join(folder, auto_filename(name, "program"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_program(name, commands, robot_model, description))
    load_py(path)  # 재로딩 확인 (내보낸 파일이 실제로 import 되는지)
    return path


def export_positions(name, positions, robot_model="", folder=None) -> str:
    folder = folder or _config.program_dir()
    path = os.path.join(folder, auto_filename(name, "positions"))
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_positions(name, positions, robot_model))
    load_py(path)
    return path


def list_program_files(folder=None) -> List[dict]:
    folder = folder or _config.program_dir()
    out = []
    for fn in os.listdir(folder):
        if fn.endswith(".py"):
            p = os.path.join(folder, fn)
            kind = "program" if fn.startswith("IndyProg_") else "positions" if fn.startswith("IndyPos_") else "?"
            out.append({"file": fn, "kind": kind, "mtime": os.path.getmtime(p)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return out


def resolve_program(name: str, folder=None) -> Optional[str]:
    folder = folder or _config.program_dir()
    if not name:
        return None
    if os.path.isabs(name) and os.path.exists(name):
        return name
    p = os.path.join(folder, name)
    if os.path.exists(p):
        return p
    if not name.endswith(".py") and os.path.exists(p + ".py"):
        return p + ".py"
    return None
