"""
프로젝트 프로필
---------------
프로젝트(예: K2 ST2, 다른 실습 라인)마다 아래를 한 묶음으로 저장하고 바꿔 쓴다.

  projects/<id>/project.json
      name, description, created, modified
      settings   : settings.json 과 같은 내용 (로봇 연결·툴 IO·신호 매핑·PLC 피드백·K2 JOB·PLC)
      points     : {rid: [{name, desc, joint[6]|None, task[6]|None, taught}]}   ← pick/place 교시점
      io_names   : {이름: {source: plc|robot_di|robot_do, address, desc, action, target}}  ← 센서·PLC 신호 별칭
                   action = "" | run | stop | home (신호 OFF→ON 때 바로 실행, 신호 감시 사용 시), target = 순서 이름(run) / 로봇(stop·home)
      sequences  : {이름: {rid, desc, steps:[...]}}                             ← 움직임 순서
  projects/<id>/programs/
      IndyProg_SEQ_<이름>.py   : sequences 를 저장할 때 자동 생성 (K2 JOB·신호 매핑에서 이 파일을 고름)
      그 밖의 .py              : 직접 만든 프로그램 (Export 하면 활성 프로필 폴더에 저장됨)

- 활성 프로필은 projects/active.txt 에 기록. 비어 있으면 '기본'(기존 settings.json + programs/).
- settings.json 은 항상 '지금 쓰는 설정' 이고, 저장될 때마다 활성 프로필 project.json 에도 같이 저장된다.
- 프로그램 .py 안에서 PT["이름"] 으로 교시점을, IO["이름"] 으로 신호 주소를 쓴다.
  교시점을 다시 찍으면 프로그램 파일을 고치지 않아도 다음 실행부터 새 좌표가 쓰인다.
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from . import config
from .config import safe_replace

PROJECT_ROOT = os.path.join(config.BASE_DIR, "projects")
DEFAULT_ID = ""                       # '기본' (프로필 없음)
DEFAULT_APPROACH_MM = 30.0            # 진입/후퇴 높이 기본값 (프로필마다 바꿈: approach_mm)
SEQ_PREFIX = "IndyProg_SEQ_"
IO_SOURCES = ("plc", "robot_di", "robot_do")
IO_ACTIONS = ("", "run", "stop", "home")
STEP_TYPES = ("home", "movej", "movel", "speed", "vacuum", "gripper", "wait",
              "wait_sig", "set_sig", "comment")
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


def _now():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _safe_id(name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", name.strip()).strip("._")
    return s[:40] or "project"


def check_ident(name: str, what: str) -> str:
    name = str(name or "").strip()
    if not _NAME_RE.match(name):
        raise ValueError(f"{what} 이름은 영문/숫자/_ 만 (영문으로 시작, 40자 이하): '{name}'")
    return name


def _vec(v):
    if v is None or v == "":
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 6:
        raise ValueError(f"좌표는 숫자 6개: {v}")
    return [round(float(x), 3) for x in v]


# =================================================================== 프로그램 안에서 쓰는 테이블
HIST_MAX = 10                         # 교시점마다 되돌리기 기록 수


def _via_set(v) -> str:
    from program.pyfile import via_set
    return via_set(v)


class PointTable(dict):
    """PT["이름"] → {"name", "joint", "task"}. movej 는 joint, movel/offset 은 task 를 쓴다"""

    def __missing__(self, key):
        raise KeyError(f"프로젝트 교시점 '{key}' 이(가) 없습니다 (프로젝트 탭 → 교시점)")


class IoTable(dict):
    """IO["이름"] → 주소 (plc: 'M260', robot_di/do: 정수 포트)"""

    def __missing__(self, key):
        raise KeyError(f"프로젝트 신호 이름 '{key}' 이(가) 없습니다 (프로젝트 탭 → 신호 이름)")

    def __getitem__(self, key):
        v = super().__getitem__(key)
        if v is None or v == "":
            raise ValueError(f"신호 '{key}' 의 주소가 비어 있습니다 (프로젝트 탭 → 신호 이름)")
        return v


# =================================================================== 순서(step) → .py
def _f(v):
    return repr(round(float(v), 3)) if v not in (None, "") else None


def _step_lines(s: dict, io_names: dict, approach: float = DEFAULT_APPROACH_MM) -> List[str]:
    t = s.get("type")
    pt = s.get("point", "")
    vel = s.get("vel")
    va = (f", vel={_f(vel)}" if vel not in (None, "") else "")
    if t == "home":
        return ["p.home()"]
    if t == "movej":
        dz = approach if s.get("dz", 0) is None else float(s.get("dz") or 0)
        if dz:
            return [f'p.movej(PT["{pt}"]{va}, dz={_f(dz)}, label="{pt} 진입{dz:g} (관절)")']
        return [f'p.movej(PT["{pt}"]{va}, label="{pt}")']
    if t == "movel":
        dz = approach if s.get("dz") is None else float(s.get("dz") or 0)   # None = 프로필 진입 높이
        tgt = f'p.approach(PT["{pt}"], {_f(dz)})' if dz else f'PT["{pt}"]'   # 진입 방향은 점별 설정 (수직 위 / 툴 Z)
        lab = f"{pt} 진입{dz:g}" if dz else pt
        return [f'p.movel({tgt}{va}, label="{lab}")']
    if t == "speed":
        return [f"p.speed(vel={_f(s.get('vel') or 30)}, acc={_f(s.get('acc') or 30)})"]
    if t == "vacuum":
        return [f'p.vacuum("{s.get("action", "on")}")']
    if t == "gripper":
        return [f'p.gripper("{s.get("action", "close")}")']
    if t == "wait":
        return [f"p.wait({_f(s.get('sec') or 0)})"]
    if t in ("wait_sig", "set_sig"):
        sig = s.get("signal", "")
        src = (io_names.get(sig) or {}).get("source", "plc")
        val = int(s.get("value", 1) or 0)
        to = _f(s.get("timeout") or 10)
        if t == "wait_sig":
            if src == "robot_di":
                return [f'p.wait_di(IO["{sig}"], {bool(val)}, timeout={to}, label="{sig}")']
            if src == "plc":
                return [f'p.wait_plc(IO["{sig}"], {val}, timeout={to}, label="{sig}")']
            raise ValueError(f"신호 '{sig}' 는 출력({src})이라 기다릴 수 없습니다")
        if src == "robot_do":
            return [f'p.do(IO["{sig}"], {bool(val)}, label="{sig}")']
        if src == "plc":
            return [f'p.plc_write(IO["{sig}"], {val}, label="{sig}")']
        raise ValueError(f"신호 '{sig}' 는 입력({src})이라 쓸 수 없습니다")
    if t == "comment":
        return [f"p.comment({json.dumps(str(s.get('text', '')), ensure_ascii=False)})"]
    raise ValueError(f"알 수 없는 순서 단계: {t}")


def normalize_step(s: dict) -> dict:
    t = s.get("type")
    if t not in STEP_TYPES:
        raise ValueError(f"알 수 없는 단계: {t}")
    out = {"type": t}
    if t in ("movej", "movel"):
        out["point"] = check_ident(s.get("point"), "교시점")
        if t == "movej" and "dz" in s:
            v = s.get("dz")
            out["dz"] = None if v in (None, "", "기본") else float(v)
        if t == "movel":
            v = s.get("dz", 0)                                               # 키 없음 = 교시점 그 자체
            out["dz"] = None if v in (None, "", "기본") else float(v)        # None = 프로필 '진입 높이' 사용
        if s.get("vel") not in (None, ""):
            out["vel"] = float(s["vel"])
    elif t == "speed":
        out["vel"] = float(s.get("vel") or 30)
        out["acc"] = float(s.get("acc") or 30)
    elif t == "vacuum":
        a = str(s.get("action", "on"))
        if a not in ("on", "off", "blow"):
            raise ValueError(f"vacuum: {a}")
        out["action"] = a
    elif t == "gripper":
        a = str(s.get("action", "close"))
        if a not in ("open", "close"):
            raise ValueError(f"gripper: {a}")
        out["action"] = a
    elif t == "wait":
        out["sec"] = float(s.get("sec") or 0)
    elif t in ("wait_sig", "set_sig"):
        out["signal"] = check_ident(s.get("signal"), "신호")
        out["value"] = int(s.get("value", 1) or 0)
        if t == "wait_sig":
            out["timeout"] = float(s.get("timeout") or 10)
    elif t == "comment":
        out["text"] = str(s.get("text", ""))
    return out


def render_sequence(name: str, seq: dict, io_names: dict, project_name: str = "",
                    approach: float = DEFAULT_APPROACH_MM) -> str:
    body = []
    for i, s in enumerate(seq.get("steps", [])):
        try:
            body += ["    " + ln for ln in _step_lines(s, io_names, approach)]
        except Exception as e:
            raise ValueError(f"{name} {i + 1}번 단계: {e}")
    meta = {"name": f"SEQ_{name}", "kind": "program", "created": _now(),
            "project": project_name, "robot": seq.get("rid", ""),
            "description": seq.get("desc", "")}
    return ("# INDY_STUDIO_FILE kind=program\n"
            "# -*- coding: utf-8 -*-\n"
            "# 프로젝트 탭 '움직임 순서'에서 자동 생성한 파일입니다. 직접 고치면 다음 저장 때 덮어씁니다.\n"
            "# PT[\"이름\"] = 프로젝트 교시점, IO[\"이름\"] = 프로젝트 신호 주소 (실행할 때 채워짐)\n\n"
            f"PROGRAM = {json.dumps(meta, ensure_ascii=False)}\n\n\n"
            "def build(p):\n" + ("\n".join(body) if body else "    pass") + "\n")


def seq_filename(name: str) -> str:
    return f"{SEQ_PREFIX}{name}.py"


# =================================================================== 저장소
def point_approach(pt: dict, default: float) -> float:
    a = pt.get("approach")
    return float(default) if a in (None, "") else float(a)


def point_dir(pt: dict) -> str:
    return "tool_z" if pt.get("approach_dir") == "tool_z" else "base_z"


def find_safe_tool(kin, cur_p, cur_q, pt: dict, up: float, min_h: float, step: float = 10.0):
    """툴 방향 진입 점의 안전 이동: 진입 지점(툴 Z 뒤쪽 h mm)과, 필요하면 그 높이로 수직 상승한 지점이
    둘 다 IK 가 풀리는 가장 큰 h. → (h, 진입 지점) / (None, None)"""
    from program.palletizing import approach_of
    tgt = [float(x) for x in pt["task"]]
    h = float(up)
    while h >= min_h - 1e-6:
        a = approach_of(tgt, h, "tool_z")
        qa = kin.ik(a, pt.get("joint")) or kin.ik(a, cur_q)
        if qa is not None:
            if a[2] <= cur_p[2] + 1.0:
                return h, a
            lift = list(cur_p[:6])
            lift[2] = a[2]
            if kin.ik(lift, cur_q) is not None:
                return h, a
        h = (h - step) if h - step >= min_h else (min_h if h > min_h + 1e-6 else min_h - 1)
    return None, None


def safe_move_tool_cmds(name: str, pt: dict, cur_p, h: float) -> List[dict]:
    """툴 방향 진입 점으로 안전 이동: (지금이 진입 지점보다 낮으면) 수직 상승 → 진입 지점까지 관절 이동 → 툴 방향 직선 진입"""
    from program.palletizing import approach_of
    if not pt.get("task") or not pt.get("joint"):
        raise ValueError(f"{name}: 교시 안 됨 (좌표·관절값 필요)")
    if not cur_p or len(cur_p) < 6:
        raise ValueError("현재 로봇 위치를 읽을 수 없습니다 (연결 확인)")
    tgt = [float(x) for x in pt["task"]]
    cur = [float(x) for x in cur_p[:6]]
    a = approach_of(tgt, float(h), "tool_z")
    out = []
    if a[2] - cur[2] > 1.0:
        lift = list(cur)
        lift[2] = a[2]
        out.append({"type": "movel", "tpos": lift, "label": f"안전: 수직 상승 Z{a[2]:.0f}"})
    out.append({"type": "movej", "jpos": list(pt["joint"]), "ik_tpos": a,
                "label": f"안전: {name} 툴 방향 진입 지점 {h:g}mm (관절)"})
    out.append({"type": "movel", "tpos": tgt, "label": f"안전: {name} 툴 방향 진입"})
    return out


AT_POINT_MM = 5.0        # 지금 위치가 교시점 '위'에 있다고 볼 거리
AT_POINT_DEG = 5.0       # 툴 축 각도 차이


def at_tool_point(cur_p, pts, exclude: str = ""):
    """지금 로봇이 '툴 Z' 진입 교시점(예: 슬라이드 끝 집기)에 있으면 그 점, 아니면 None"""
    import math
    from program.palletizing import tool_z_vector
    if not cur_p or len(cur_p) < 6:
        return None
    zc = tool_z_vector(cur_p)
    best = None
    for x in pts.values():
        if point_dir(x) != "tool_z" or not x.get("task") or x.get("name") == exclude:
            continue
        d = math.dist(cur_p[:3], x["task"][:3])
        if d > AT_POINT_MM:
            continue
        zt = tool_z_vector(x["task"])
        dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(zc, zt))))
        if math.degrees(math.acos(dot)) > AT_POINT_DEG:
            continue
        if best is None or d < best[0]:
            best = (d, x)
    return best[1] if best else None


def tool_exit(kin, cur_p, cur_q, src: dict, up: float, min_h: float, step: float = 10.0):
    """툴 Z 교시점에서 빠질 때: 지금 툴 방향 반대로 up mm 직선 이탈 (안 풀리면 min_h 까지 줄임).
    → (명령, 이탈 지점, 이탈 관절값, 실제 거리) / (None, None, None, None)"""
    from .executor import ik_search
    from program.palletizing import approach_of
    cur = [float(v) for v in cur_p[:6]]
    h = float(up)
    while h >= min_h - 1e-6:
        e = approach_of(cur, h, "tool_z")
        q = None
        if kin is not None:
            q, _ = ik_search(kin, e, [cur_q, src.get("joint")])
        if kin is None or q is not None:
            return ({"type": "movel", "tpos": e, "label": f"안전: {src.get('name')} 에서 툴 방향 이탈 {h:g}mm"}, e, q, h)
        h = (h - step) if h - step >= min_h else (min_h if h > min_h + 1e-6 else min_h - 1)
    return None, None, None, None


def find_safe_z(kin, cur_p, cur_q, pt: dict, want_z: float, min_z: float, step: float = 10.0):
    """안전 이동 높이: 원하는 높이에서 '지금 위치 위'와 '목표 위' 둘 다 IK 가 풀리는 가장 높은 Z.
    → (Z, 목표 위 관절값) / (None, None)"""
    from .executor import ik_search
    tgt = [float(x) for x in pt["task"]]
    z = float(want_z)
    while z >= min_z - 1e-6:
        above = list(tgt)
        above[2] = z
        qa, _ = ik_search(kin, above, [pt.get("joint"), cur_q])
        if qa is not None:
            if z <= cur_p[2] + 1.0:
                return z, qa
            lift = list(cur_p[:6])
            lift[2] = z
            ql, _ = ik_search(kin, lift, [cur_q])
            if ql is not None:
                return z, qa
        z = (z - step) if z - step >= min_z else (min_z if z > min_z + 1e-6 else min_z - 1)
    return None, None


def safe_move_cmds(name: str, pt: dict, cur_p, up: float, safe_z: float = None) -> List[dict]:
    """교시점으로 '안전 이동' (부딪힘 방지 3단계):
      1) 지금 위치에서 수직으로 올라감 (높이 = 지금·목표 중 높은 쪽 + up, 이미 목표+up 보다 높으면 생략)
      2) 그 높이 그대로 목표 위까지 관절 이동 (실행 직전 IK, 시작값 = 교시 관절값 → 팔 자세 유지)
      3) 목표점으로 수직 직선 하강"""
    if not pt.get("task") or not pt.get("joint"):
        raise ValueError(f"{name}: 교시 안 됨 (좌표·관절값 필요)")
    if not cur_p or len(cur_p) < 6:
        raise ValueError("현재 로봇 위치를 읽을 수 없습니다 (연결 확인)")
    up = float(up)
    tgt = [float(x) for x in pt["task"]]
    cur = [float(x) for x in cur_p[:6]]
    if safe_z is not None:
        pass                     # 도달 가능한 높이로 미리 낮춘 값
    elif cur[2] >= tgt[2] + up:
        safe_z = cur[2]          # 이미 목표 진입 높이보다 위 (예: HOME) → 더 안 올라감 (도달 반경 한계 방지)
    else:
        safe_z = max(cur[2], tgt[2]) + up
    out = []
    if safe_z - cur[2] > 1.0:
        lift = list(cur)
        lift[2] = safe_z
        out.append({"type": "movel", "tpos": lift, "label": f"안전: 수직 상승 Z{safe_z:.0f}"})
    above = list(tgt)
    above[2] = safe_z
    out.append({"type": "movej", "jpos": list(pt["joint"]), "ik_tpos": above, "ik_ref_z": tgt[2],
                "label": f"안전: {name} 위 Z{safe_z:.0f} (관절)"})
    out.append({"type": "movel", "tpos": tgt, "label": f"안전: {name} 하강"})
    return out

class ProjectStore:
    def __init__(self, root: str = None):
        self.root = root or PROJECT_ROOT
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.RLock()
        self.sync_enabled = True
        self.active = self._read_active()
        if self.active and not os.path.exists(self._file(self.active)):
            self.active = DEFAULT_ID
            self._write_active()
        self._apply_program_dir()

    # ------------------------------------------------------------ 경로
    def _dir(self, pid):
        return os.path.join(self.root, pid)

    def _file(self, pid):
        return os.path.join(self._dir(pid), "project.json")

    def _default_file(self):
        return os.path.join(self.root, "_default_settings.json")

    def program_dir(self, pid=None) -> str:
        pid = self.active if pid is None else pid
        return os.path.join(self._dir(pid), "programs") if pid else config.PROGRAM_DIR

    def _apply_program_dir(self):
        config.set_program_dir(self.program_dir() if self.active else None)

    def _read_active(self) -> str:
        try:
            with open(os.path.join(self.root, "active.txt"), encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return DEFAULT_ID

    def _write_active(self):
        with open(os.path.join(self.root, "active.txt"), "w", encoding="utf-8") as f:
            f.write(self.active)

    # ------------------------------------------------------------ 읽기/쓰기
    def load(self, pid=None) -> dict:
        pid = self.active if pid is None else pid
        if not pid:
            raise ValueError("활성 프로젝트가 없습니다 ('기본' 상태)")
        with open(self._file(pid), encoding="utf-8") as f:
            d = json.load(f)
        d.setdefault("points", {})
        d.setdefault("io_names", {})
        d.setdefault("sequences", {})
        if self._sync_tcp(pid, d):
            self._save(pid, d)
        d["id"] = pid
        return d

    def _sync_tcp(self, pid, d: dict) -> bool:
        """교시점 좌표를 지금 로봇 TCP 기준으로 맞춤. 점마다 저장 당시 TCP(d["tcp"][rid]) 를 기억하고,
        설정이 바뀌었으면 같은 자세(관절값 그대로)의 새 TCP 좌표로 다시 계산 → 실제 위치는 안 바뀜"""
        fn = getattr(self, "tcp_fn", None)
        if fn is None:
            return False
        from .tcp import convert, norm_tcp, same
        rec = d.setdefault("tcp", {})
        changed = False
        for rid, lst in d["points"].items():
            try:
                new = fn(rid)
            except Exception:
                continue
            if new is None:
                continue
            new = norm_tcp(new)
            old = norm_tcp(rec.get(rid))
            if same(old, new):
                if rid not in rec and any(abs(x) > 0 for x in new):
                    rec[rid] = new
                    changed = True
                continue
            n = 0
            for x in lst:
                if x.get("task"):
                    x["task"] = [round(v, 3) for v in convert(x["task"], old, new)]
                    n += 1
                for hh in (x.get("history") or []) + ([x["redo"]] if x.get("redo") else []):   # 되돌리기 기록도 같은 기준으로
                    if hh.get("task"):
                        hh["task"] = [round(v, 3) for v in convert(hh["task"], old, new)]
            rec[rid] = new
            changed = True
            try:
                from .log import LOG
                LOG.info(rid, f"프로필 {pid}: TCP 바뀜 {old} → {new} · 교시점 {n}개 좌표를 새 TCP 기준으로 환산 (관절값·실제 위치 그대로)")
            except Exception:
                pass
        return changed

    def _save(self, pid, d: dict):
        d = dict(d)
        d.pop("id", None)
        d["modified"] = _now()
        os.makedirs(self._dir(pid), exist_ok=True)
        tmp = self._file(pid) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        safe_replace(tmp, self._file(pid))

    def list(self) -> List[dict]:
        out = []
        for pid in sorted(os.listdir(self.root)):
            if pid.startswith("_") or not os.path.isfile(self._file(pid)):
                continue
            try:
                d = self.load(pid)
            except Exception as e:
                out.append({"id": pid, "name": pid, "description": f"읽기 실패: {e}", "broken": True})
                continue
            out.append({"id": pid, "name": d.get("name", pid), "description": d.get("description", ""),
                        "modified": d.get("modified", ""), "points": sum(len(v) for v in d["points"].values()),
                        "sequences": len(d["sequences"]), "active": pid == self.active})
        return out

    def active_name(self) -> str:
        if not self.active:
            return "기본"
        try:
            return self.load().get("name", self.active)
        except Exception:
            return self.active

    # ------------------------------------------------------------ settings.json 동기화
    def on_settings_write(self, settings_dict: dict):
        """SettingsStore 가 settings.json 을 쓸 때마다 호출 → 활성 프로필에도 저장"""
        if not self.sync_enabled:
            return
        with self._lock:
            if self.active:
                d = self.load()
                d["settings"] = copy.deepcopy(settings_dict)
                self._save(self.active, d)
            else:
                with open(self._default_file(), "w", encoding="utf-8") as f:
                    json.dump(settings_dict, f, ensure_ascii=False, indent=2)

    def settings_of(self, pid) -> Optional[dict]:
        if pid:
            return self.load(pid).get("settings")
        try:
            with open(self._default_file(), encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            return None

    # ------------------------------------------------------------ 만들기/전환/보관
    def create(self, name: str, description: str, settings_dict: dict, copy_from: Optional[str] = None,
               blank_links: bool = False) -> str:
        """copy_from: None=현재 설정만, pid=그 프로필(교시점·신호·순서·프로그램 포함) 복제"""
        name = str(name or "").strip()
        if not name:
            raise ValueError("프로젝트 이름을 입력하세요")
        with self._lock:
            pid = base = _safe_id(name)
            n = 2
            while os.path.exists(self._dir(pid)) or pid.lower() in ("active.txt",):
                pid = f"{base}_{n}"
                n += 1
            d = {"name": name, "description": description or "", "created": _now(),
                 "settings": copy.deepcopy(settings_dict), "points": {}, "io_names": {}, "sequences": {}}
            if copy_from is not None:
                src = self.load(copy_from) if copy_from else None
                if src:
                    for k in ("settings", "points", "io_names", "sequences"):
                        d[k] = copy.deepcopy(src.get(k, d[k]))
            if blank_links:                          # 연결·안전 값만 남기고 PLC 연계 비움
                for r in d["settings"].get("robots", []):
                    r["signals"] = []
                    r["feedback"] = {}
                    r.pop("k2", None)               # 로딩 때 ST별 임시 기본값(사용 안 함)으로
                d["settings"]["signal_router_enabled"] = False
            os.makedirs(os.path.join(self._dir(pid), "programs"), exist_ok=True)
            if copy_from:
                srcp = self.program_dir(copy_from)
                for fn in os.listdir(srcp):
                    if fn.endswith(".py"):
                        shutil.copy2(os.path.join(srcp, fn), os.path.join(self._dir(pid), "programs", fn))
            self._save(pid, d)
            if copy_from is None:
                self.regenerate(pid)
            return pid

    def set_active(self, pid: str):
        if pid and not os.path.isfile(self._file(pid)):
            raise ValueError(f"프로젝트 없음: {pid}")
        with self._lock:
            self.active = pid
            self._write_active()
            self._apply_program_dir()

    def archive(self, pid: str) -> str:
        """삭제 대신 projects/_archive/ 로 옮김 (되살릴 수 있게)"""
        if not pid:
            raise ValueError("'기본'은 보관할 수 없습니다")
        if pid == self.active:
            raise ValueError("사용 중인 프로젝트는 보관할 수 없습니다. 다른 프로필로 바꾼 뒤 보관하세요")
        dst_root = os.path.join(self.root, "_archive")
        os.makedirs(dst_root, exist_ok=True)
        dst = os.path.join(dst_root, f"{pid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        shutil.move(self._dir(pid), dst)
        return dst

    def delete(self, pid: str) -> str:
        """프로필 폴더 통째로 삭제 (project.json·programs·백업 전부). 되돌릴 수 없음"""
        pid = str(pid or "")
        if not pid:
            raise ValueError("'기본'은 삭제할 수 없습니다")
        if pid == self.active:
            raise ValueError("사용 중인 프로젝트는 삭제할 수 없습니다. 다른 프로필로 바꾼 뒤 삭제하세요")
        if pid != os.path.basename(pid) or pid.startswith((".", "_")) or not os.path.isfile(self._file(pid)):
            raise ValueError(f"프로필 없음: {pid}")
        with self._lock:
            shutil.rmtree(self._dir(pid))
        return pid

    def update_meta(self, name: str, description: str):
        with self._lock:
            d = self.load()
            d["name"] = str(name or d.get("name") or self.active).strip()
            d["description"] = str(description or "")
            self._save(self.active, d)

    # ------------------------------------------------------------ 교시점
    def points(self, rid: str) -> List[dict]:
        return self.load()["points"].get(rid, [])

    def point_upsert(self, rid: str, p: dict, keep_coords=True) -> dict:
        name = check_ident(p.get("name"), "교시점")
        with self._lock:
            d = self.load()
            lst = d["points"].setdefault(rid, [])
            old = next((x for x in lst if x["name"] == name), None)
            orig = check_ident(p.get("orig") or name, "교시점")
            if orig != name:                             # 이름 바꾸기
                if old:
                    raise ValueError(f"이미 있는 이름: {name}")
                old = next((x for x in lst if x["name"] == orig), None)
            item = old if old is not None else {"name": name, "desc": "", "joint": None, "task": None, "taught": ""}
            if old is None:
                lst.append(item)
            item["name"] = name
            if "desc" in p:
                item["desc"] = str(p.get("desc") or "")
            if "group" in p:
                item["group"] = str(p.get("group") or "")
            if "via" in p:                               # 점별 경유: "" 없음 / "@home" HOME 경유점 / 이름 붙인 경유점
                from program.pyfile import via_set
                item["via"] = via_set(p.get("via"))
            if "vision_guide" in p:                      # 놓는 위치 카메라 보정 (작업 자리 카메라). 기본 꺼짐
                item["vision_guide"] = bool(p.get("vision_guide"))
            if "approach_dir" in p:                      # 점별 진입 방향: base_z(수직 위) / tool_z(툴 Z 뒤쪽)
                item["approach_dir"] = "tool_z" if p.get("approach_dir") == "tool_z" else "base_z"
            if "approach" in p:                          # 점별 진입 높이 (빈칸 = 프로필 기본)
                a = p.get("approach")
                item["approach"] = None if a in (None, "") else max(0.0, float(a))
            if (not keep_coords or "joint" in p or "task" in p) and (item.get("joint") or item.get("task")):
                # 좌표가 바뀌기 전 값을 기록 → [되돌리기] (최근 HIST_MAX 개)
                h = item.setdefault("history", [])
                h.append({"joint": item.get("joint"), "task": item.get("task"), "taught": item.get("taught", ""), "at": _now()})
                del h[:-HIST_MAX]
                item.pop("redo", None)
            if not keep_coords or "joint" in p or "task" in p:
                # 한쪽만 직접 고치면 다른 쪽은 더 이상 같은 자세가 아니므로 비움 (movej 가 옛 자세로 가지 않게)
                item["joint"] = _vec(p.get("joint")) if "joint" in p else None
                item["task"] = _vec(p.get("task")) if "task" in p else None
                item["taught"] = _now() if (item["joint"] or item["task"]) else ""
            if orig != name:
                for seq in d["sequences"].values():      # 순서 안의 이름도 같이 변경
                    if seq.get("rid") == rid:
                        for s in seq.get("steps", []):
                            if s.get("point") == orig:
                                s["point"] = name
            self._save(self.active, d)
            if orig != name:
                self.regenerate()
            return item

    def point_teach(self, rid: str, name: str, q, p) -> dict:
        return self.point_upsert(rid, {"name": name, "joint": q, "task": p})

    def point_undo(self, rid: str, name: str, redo: bool = False) -> dict:
        """교시 되돌리기: 바로 전 좌표로 복원 (지금 좌표는 '다시 실행'용으로 보관). redo=True 면 되돌린 것을 다시"""
        with self._lock:
            d = self.load()
            item = next((x for x in d["points"].get(rid, []) if x["name"] == name), None)
            if item is None:
                raise ValueError(f"교시점 없음: {name}")
            cur = {"joint": item.get("joint"), "task": item.get("task"), "taught": item.get("taught", ""), "at": _now()}
            if redo:
                r = item.get("redo")
                if not r:
                    raise ValueError(f"{name}: 다시 실행할 것이 없습니다")
                item.setdefault("history", []).append(cur)
                del item["history"][:-HIST_MAX]
                item.pop("redo", None)
                prev = r
            else:
                h = item.get("history") or []
                if not h:
                    raise ValueError(f"{name}: 되돌릴 이전 좌표가 없습니다")
                prev = h.pop()
                item["redo"] = cur
            item["joint"], item["task"], item["taught"] = prev.get("joint"), prev.get("task"), prev.get("taught", "")
            self._save(self.active, d)
            return item

    def point_reorder(self, rid: str, names) -> list:
        """교시점 표 순서 바꾸기 (드래그). names = 새 순서의 이름 목록 (빠진 이름은 뒤에 그대로)"""
        with self._lock:
            d = self.load()
            lst = d["points"].get(rid, [])
            by = {x["name"]: x for x in lst}
            out = [by.pop(n) for n in (names or []) if n in by]
            out += [x for x in lst if x["name"] in by]
            d["points"][rid] = out
            self._save(self.active, d)
            return [x["name"] for x in out]

    def point_delete(self, rid: str, name: str):
        with self._lock:
            d = self.load()
            used = [n for n, s in d["sequences"].items() if s.get("rid") == rid and
                    any(x.get("point") == name for x in s.get("steps", []))]
            if used:
                raise ValueError(f"순서에서 쓰는 교시점입니다: {', '.join(used)}")
            d["points"][rid] = [x for x in d["points"].get(rid, []) if x["name"] != name]
            self._save(self.active, d)

    # ------------------------------------------------------------ 신호 이름
    def io_save(self, io_names: dict):
        clean = {}
        for k, v in (io_names or {}).items():
            k = check_ident(k, "신호")
            src = str(v.get("source", "plc"))
            if src not in IO_SOURCES:
                raise ValueError(f"{k}: source 는 {IO_SOURCES}")
            addr = str(v.get("address", "") or "").strip().upper()
            if addr and src != "plc":
                if not addr.isdigit():
                    raise ValueError(f"{k}: 로봇 DI/DO 주소는 포트 번호(정수)")
            clean[k] = {"source": src, "address": addr, "desc": str(v.get("desc", "") or "")}
            act = str(v.get("action", "") or "")
            if act not in IO_ACTIONS:
                raise ValueError(f"{k}: 동작은 없음/run/stop/home")
            if act:
                tgt = str(v.get("target", "") or "")
                if src == "robot_do":
                    raise ValueError(f"{k}: robot_do(출력)에는 동작을 걸 수 없습니다")
                if not addr:
                    raise ValueError(f"{k}: 동작을 걸려면 주소가 필요합니다")
                if not tgt:
                    raise ValueError(f"{k}: 동작 대상(순서 / 로봇)을 고르세요")
                clean[k].update(action=act, target=tgt)
        with self._lock:
            d = self.load()
            for k, v in clean.items():
                if v.get("action") == "run" and v["target"] not in d["sequences"]:
                    raise ValueError(f"{k}: 움직임 순서 '{v['target']}' 이(가) 없습니다")
            d["io_names"] = clean
            self._save(self.active, d)
        self.regenerate()

    # ------------------------------------------------------------ 움직임 순서
    def seq_save(self, name: str, seq: dict, orig: str = "") -> str:
        name = check_ident(name, "순서")
        rid = str(seq.get("rid") or "")
        if rid not in config.ROBOT_IDS:
            raise ValueError(f"로봇을 고르세요: {rid}")
        steps = [normalize_step(s) for s in seq.get("steps", [])]
        with self._lock:
            d = self.load()
            names = {x["name"] for x in d["points"].get(rid, [])}
            missing = sorted({s["point"] for s in steps if s.get("point") and s["point"] not in names})
            if missing:
                raise ValueError(f"{rid} 에 없는 교시점: {', '.join(missing)}")
            sigs = sorted({s["signal"] for s in steps if s.get("signal") and s["signal"] not in d["io_names"]})
            if sigs:
                raise ValueError(f"없는 신호 이름: {', '.join(sigs)}")
            new = {"rid": rid, "desc": str(seq.get("desc", "") or ""), "steps": steps}
            render_sequence(name, new, d["io_names"], d.get("name", ""), self.approach(d))   # 미리 변환 확인
            if orig and orig != name:
                if name in d["sequences"]:
                    raise ValueError(f"이미 있는 순서 이름: {name}")
                d["sequences"].pop(orig, None)
                self._remove_seq_file(orig)
            d["sequences"][name] = new
            self._save(self.active, d)
        self.regenerate()
        return seq_filename(name)

    def seq_delete(self, name: str):
        with self._lock:
            d = self.load()
            d["sequences"].pop(name, None)
            self._save(self.active, d)
            self._remove_seq_file(name)

    def _remove_seq_file(self, name):
        p = os.path.join(self.program_dir(), seq_filename(name))
        if os.path.exists(p):
            dst = os.path.join(self._dir(self.active), "_old")
            os.makedirs(dst, exist_ok=True)
            shutil.move(p, os.path.join(dst, f"{int(time.time())}_{seq_filename(name)}"))

    def regenerate(self, pid=None) -> List[str]:
        """sequences → programs/IndyProg_SEQ_<이름>.py (신호 종류가 바뀌어도 맞게 다시 생성)"""
        pid = self.active if pid is None else pid
        if not pid:
            return []
        d = self.load(pid)
        out, errs = [], []
        pdir = self.program_dir(pid)
        os.makedirs(pdir, exist_ok=True)
        for name, seq in d["sequences"].items():
            try:
                src = render_sequence(name, seq, d["io_names"], d.get("name", ""), self.approach(d))
            except Exception as e:
                errs.append(str(e))
                continue
            path = os.path.join(pdir, seq_filename(name))
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            out.append(path)
        if errs:
            raise ValueError("; ".join(errs))
        return out

    # ------------------------------------------------------------ 프로그램 실행용 테이블
    def io_triggers(self) -> List[dict]:
        """신호 이름 중 '동작'이 걸린 것 → 신호 감시가 읽는 규칙 목록 (활성 프로필만)"""
        if not self.active:
            return []
        d = self.load()
        out = []
        for k, v in d["io_names"].items():
            act, tgt = v.get("action", ""), v.get("target", "")
            if not act or not v.get("address") or v.get("source") == "robot_do":
                continue
            if act == "run":
                seq = d["sequences"].get(tgt)
                if not seq:
                    continue
                rid, prog = seq.get("rid", ""), seq_filename(tgt)
            else:
                rid, prog = tgt, ""
            out.append({"name": k, "source": v.get("source", "plc"), "address": v["address"], "action": act,
                        "rid": rid, "program": prog})
        return out

    def context(self, rid: Optional[str]) -> dict:
        """load_py 에 넣을 PT / IO (활성 프로필이 없으면 빈 테이블)"""
        pt, io = PointTable(), IoTable()
        if not self.active:
            return {"PT": pt, "IO": io}
        d = self.load()
        for x in d["points"].get(rid or "", []):
            pt[x["name"]] = {"name": x["name"], "joint": x.get("joint"), "task": x.get("task"), "approach": x.get("approach"),
                             "approach_dir": x.get("approach_dir") or "base_z", "via": _via_set(x.get("via")),
                             "vision_guide": bool(x.get("vision_guide"))}
        for k, v in d["io_names"].items():
            a = v.get("address", "")
            if a and v.get("source") != "plc":
                a = int(a)
            dict.__setitem__(io, k, a)
        return {"PT": pt, "IO": io}

    # ------------------------------------------------------------ 백업(스냅샷) · 내보내기 · 가져오기
    def _snap_dir(self, pid=None):
        return os.path.join(self._dir(self.active if pid is None else pid), "_snapshots")

    def bundle(self, pid=None, memo: str = "") -> dict:
        """프로필 전체(설정·교시점·신호·순서 + programs 폴더의 .py)를 한 덩어리 dict 로"""
        pid = self.active if pid is None else pid
        d = self.load(pid)
        files = {}
        pdir = self.program_dir(pid)
        if os.path.isdir(pdir):
            for fn in sorted(os.listdir(pdir)):
                if fn.endswith(".py"):
                    with open(os.path.join(pdir, fn), encoding="utf-8") as f:
                        files[fn] = f.read()
        d.pop("id", None)
        return {"indy_studio_project": 1, "saved": _now(), "memo": memo, "source_id": pid,
                "project": d, "program_files": files}

    def snapshot_save(self, memo: str = "") -> str:
        if not self.active:
            raise ValueError("활성 프로젝트가 없습니다")
        sd = self._snap_dir()
        os.makedirs(sd, exist_ok=True)
        tag = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", memo.strip())[:30]
        fn = datetime.now().strftime("%Y%m%d_%H%M%S") + (f"_{tag}" if tag else "") + ".json"
        with open(os.path.join(sd, fn), "w", encoding="utf-8") as f:
            json.dump(self.bundle(memo=memo), f, ensure_ascii=False, indent=2)
        return fn

    def snapshots(self) -> List[dict]:
        if not self.active or not os.path.isdir(self._snap_dir()):
            return []
        out = []
        for fn in sorted(os.listdir(self._snap_dir()), reverse=True):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(self._snap_dir(), fn), encoding="utf-8") as f:
                    b = json.load(f)
                pts = b["project"].get("points", {})
                out.append({"file": fn, "saved": b.get("saved", ""), "memo": b.get("memo", ""),
                            "points": sum(len(v) for v in pts.values()),
                            "taught": sum(1 for v in pts.values() for x in v if x.get("taught")),
                            "sequences": len(b["project"].get("sequences", {}))})
            except Exception as e:
                out.append({"file": fn, "memo": f"읽기 실패: {e}", "broken": True})
        return out

    @staticmethod
    def _read_bundle(path: str) -> dict:
        with open(path, encoding="utf-8") as f:
            b = json.load(f)
        if "indy_studio_project" in b:              # 내보낸 파일 / 백업
            return b
        if "settings" in b and "points" in b:       # project.json 을 그대로 가져온 경우
            return {"project": b, "program_files": {}}
        raise ValueError("Indy Studio 프로젝트 파일이 아닙니다")

    def _write_bundle(self, pid: str, b: dict, keep_meta: bool):
        cur = self.load(pid) if os.path.isfile(self._file(pid)) else {}
        d = copy.deepcopy(b["project"])
        for k in ("points", "io_names", "sequences"):
            d.setdefault(k, {})
        if keep_meta:
            for k in ("name", "description", "created"):
                if k in cur:
                    d[k] = cur[k]
        self._save(pid, d)
        pdir = self.program_dir(pid)
        os.makedirs(pdir, exist_ok=True)
        for fn, src in (b.get("program_files") or {}).items():
            fn = os.path.basename(fn)
            if fn.endswith(".py"):
                with open(os.path.join(pdir, fn), "w", encoding="utf-8") as f:
                    f.write(src)
        self.regenerate(pid)

    def snapshot_restore(self, fn: str) -> str:
        """백업으로 되돌림. 되돌리기 전 지금 상태를 자동으로 한 번 더 백업"""
        path = os.path.join(self._snap_dir(), os.path.basename(fn))
        b = self._read_bundle(path)
        auto = self.snapshot_save("불러오기전_자동")
        with self._lock:
            self._write_bundle(self.active, b, keep_meta=True)
        return auto

    def snapshot_delete(self, fn: str) -> str:
        """백업 파일 하나 삭제 (_snapshots 폴더 안의 .json 만)"""
        if not self.active:
            raise ValueError("활성 프로젝트가 없습니다")
        name = os.path.basename(fn or "")
        path = os.path.join(self._snap_dir(), name)
        if not name.endswith(".json") or not os.path.isfile(path):
            raise ValueError(f"백업 없음: {name}")
        os.remove(path)
        return name

    def export_to(self, path: str, memo: str = "") -> str:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.bundle(memo=memo), f, ensure_ascii=False, indent=2)
        return path

    def import_from(self, path: str, name: str = "") -> str:
        """내보낸 파일(또는 project.json)로 새 프로필을 만든다 (기존 프로필은 건드리지 않음)"""
        b = self._read_bundle(path)
        name = (name or b["project"].get("name") or "가져온 프로젝트").strip()
        with self._lock:
            pid = base = _safe_id(name)
            n = 2
            while os.path.exists(self._dir(pid)):
                pid = f"{base}_{n}"
                n += 1
            b = copy.deepcopy(b)
            b["project"]["name"] = name
            b["project"]["created"] = _now()
            os.makedirs(self._dir(pid), exist_ok=True)
            self._write_bundle(pid, b, keep_meta=False)
        return pid

    # ------------------------------------------------------------ 진입/후퇴 높이 (일괄)
    @staticmethod
    def approach(d: dict) -> float:
        try:
            return float(d.get("approach_mm", DEFAULT_APPROACH_MM))
        except (TypeError, ValueError):
            return DEFAULT_APPROACH_MM

    def set_approach(self, mm, apply_all: bool = True) -> int:
        """프로필 진입 높이 설정. apply_all=True 면 모든 순서의 '위로(dz)' 값(0 제외)을 '기본'으로 바꿔
        앞으로 이 값 하나로 일괄 관리. 바꾼 단계 수를 돌려줌"""
        mm = float(mm)
        if not 0 < mm <= 300:
            raise ValueError("진입 높이는 0보다 크고 300 mm 이하")
        n = 0
        with self._lock:
            d = self.load()
            d["approach_mm"] = mm
            if apply_all:
                for seq in d["sequences"].values():
                    for st in seq.get("steps", []):
                        if st.get("type") in ("movel", "movej") and "dz" in st and st.get("dz") not in (None, 0, 0.0):
                            st["dz"] = None
                            n += 1
            self._save(self.active, d)
        self.regenerate()
        return n
