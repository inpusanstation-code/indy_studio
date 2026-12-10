"""
단독 실행 스크립트 Export
-------------------------
지금 프로젝트의 K2 JOB 프로그램(움직임 순서 → IndyProg_*.py)을 명령 목록으로 펼쳐서,
Studio 없이 PLC 쪽 PC 에서 돌릴 수 있는 폴더로 내보낸다.

    exports/<프로젝트>_<로봇>_단독실행_<시각>/
        k2_standalone.py   실행 스크립트 (standalone/k2_standalone.py 복사)
        job_data.json      교시 좌표가 들어간 JOB 명령 + 로봇/PLC/핸드셰이크 설정 (Export 시점 값)
        lib/               Studio 안전검사·TCP 변환·가상 로봇 코드 복사 (같은 검사 규칙)
        README.md, requirements.txt, 실행.bat, 판정자동PASS_시험.bat, 명령목록보기.bat
"""
from __future__ import annotations

import dataclasses
import inspect
import json
import os
import shutil
import time

from program import pyfile

from . import config
from .config import K2_JOB_NAMES, SafetyConfig

BASE = config.BASE_DIR
TEMPLATE = os.path.join(BASE, "standalone", "k2_standalone.py")
EXPORT_ROOT = os.path.join(BASE, "exports")
K2_KEYS = ("station", "job_req", "cycle_id", "job_code", "cycle_id_words", "job_ready", "job_busy", "job_done",
           "job_error", "echo_cycle_id", "echo_job_code", "echo_clear_on_idle", "job_timeouts_ms",
           "check_enabled", "check_mode", "vsn_req", "vsn_cycle_id", "vsn_recovery_seq", "vsn_check_id",
           "vsn_attempt", "vsn_ack", "vsn_ready", "vsn_done", "vsn_echo_cycle_id", "vsn_echo_check_id",
           "vsn_echo_attempt", "vsn_result")
ROBOT_KEYS = ("rid", "name", "ip", "index", "model", "home_jpos", "home_vel", "home_acc", "home_via_enabled",
              "home_via", "home_via_vel", "home_via_acc", "home_via_skip_deg", "tcp", "vias")


def _plc_cfg(settings, name: str):
    d = settings.data
    name = (name or "").upper()
    if not name or name == (d.plc.name or "").upper():
        return d.plc
    for p in d.plcs:
        if (p.name or "").upper() == name:
            return p
    raise ValueError(f"PLC '{name}' 설정 없음")


def _asdict(x):
    return dataclasses.asdict(x) if dataclasses.is_dataclass(x) else dict(x)


def build_data(manager, rid: str) -> dict:
    """내보낼 데이터 (JOB 명령은 교시 좌표가 채워진 상태). 문제가 있으면 ValueError"""
    rc = manager.settings.robot(rid)
    k2 = rc.k2
    progs = {c: f for c, f in (k2.job_programs or {}).items() if f}
    if not progs:
        raise ValueError(f"{rid}: JOB 에 연결된 프로그램이 없습니다 (K2 탭 → JOB 별 프로그램)")
    if k2.job_reset or k2.job_reason_code or k2.robot_clear or k2.heartbeat:
        raise ValueError("단독 실행은 지금 ST2 래더 핸드셰이크(RESET·REASON·ROBOT_CLEAR·HEARTBEAT 없음)만 지원합니다")
    if int(k2.cycle_id_words or 1) != 1:
        raise ValueError("단독 실행은 CYCLE_ID 1워드만 지원합니다")
    ctx = manager.projects.context(rid)
    jobs = {}
    for code, f in sorted(progs.items()):
        path = pyfile.resolve_program(f)
        if not path:
            raise ValueError(f"JOB {code} 프로그램 파일 없음: {f}")
        prog = pyfile.load_py(path, ctx)
        cmds = [c for c in prog["commands"]]
        for c in cmds:
            if c.get("type") in ("plc_write", "wait_plc"):
                raise ValueError(f"JOB {code}: 프로그램 안 PLC 읽기/쓰기({c['type']})는 단독 실행에서 지원하지 않습니다")
        jobs[code] = {"name": K2_JOB_NAMES.get(code, prog.get("name", "")), "file": os.path.basename(path),
                      "program": prog.get("name", ""), "commands": cmds}
    robot = {k: getattr(rc, k) for k in ROBOT_KEYS}
    robot["vias"] = [_asdict(v) if not isinstance(v, dict) else v for v in (rc.vias or [])]
    robot["tool"] = _asdict(rc.tool)
    robot["safety"] = _asdict(rc.safety)
    pc = _plc_cfg(manager.settings, getattr(k2, "plc", ""))
    plc = {"name": pc.name, "ip": pc.ip, "port": int(pc.port), "plctype": pc.plctype, "commtype": pc.commtype,
           "poll_ms": int(pc.poll_ms)}
    proj = ""
    try:
        proj = manager.projects.load().get("name", "") if manager.projects.active else ""
    except Exception:
        pass
    return {"format": 1, "exported": time.strftime("%Y-%m-%d %H:%M:%S"), "project": proj,
            "robot": json.loads(json.dumps(robot)), "plc": plc,
            # 단독 실행에는 카메라 판정이 없음 → 사람이 고르는 방식으로
            "k2": {k: ("manual" if k == "check_mode" and k2.check_mode == "vision" else getattr(k2, k)) for k in K2_KEYS},
            "jobs": jobs}


def _write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _bat(path, line):
    with open(path, "w", encoding="utf-8", newline="\r\n") as f:
        f.write("@echo off\nchcp 65001 > nul\ncd /d %~dp0\n" + line + "\npause\n")


def _lib(dst):
    os.makedirs(dst, exist_ok=True)
    _write(os.path.join(dst, "__init__.py"), "")
    for name in ("tcp.py", "sim_indy.py"):
        shutil.copyfile(os.path.join(BASE, "core", name), os.path.join(dst, name))
    src = open(os.path.join(BASE, "core", "safety.py"), encoding="utf-8").read()
    if "from .config import SafetyConfig" not in src:
        raise RuntimeError("safety.py 형식이 바뀜 (Export 생성기 확인 필요)")
    _write(os.path.join(dst, "safety.py"), src.replace("from .config import SafetyConfig",
                                                       "from .safety_cfg import SafetyConfig"))
    _write(os.path.join(dst, "safety_cfg.py"),
           "# Indy Studio core/config.py 의 SafetyConfig 복사 (Export 시 자동 생성)\n"
           "from dataclasses import dataclass, field\nfrom typing import List\n\n\n"
           + inspect.getsource(SafetyConfig))


def readme(data) -> str:
    k, r, p = data["k2"], data["robot"], data["plc"]
    jobs = "\n".join(f"| {c} | {j['name']} | {j['file']} | {len(j['commands'])} |" for c, j in data["jobs"].items())
    chk = (f"- CHECK(Camera1): {k['vsn_req']}~{k['vsn_result']} (REQ {k['vsn_req']}, ACK {k['vsn_ack']}, "
           f"READY {k['vsn_ready']}, DONE {k['vsn_done']}, Echo {k['vsn_echo_cycle_id']}~{k['vsn_echo_attempt']}, "
           f"RESULT {k['vsn_result']}: 1 PASS / 2 NG / 3 ERROR)" if k.get("check_enabled") else "- CHECK: 사용 안 함")
    return f"""# K2 {k.get('station', '')} 로봇 단독 실행

Indy Studio 에서 {data['exported']} 에 내보낸 폴더입니다. Studio 없이 이 폴더만으로 PLC JOB 요청을 받아 로봇을 움직입니다.
교시 좌표·움직임 순서·HOME 경유점·툴 Z 진입/이탈·진공 설정은 내보낸 시점 값이 `job_data.json` 에 들어 있습니다.
교시를 바꿨으면 Studio 에서 다시 Export 하세요.

## 준비 (한 번만)
1. Python 3.9~3.12 설치 (설치할 때 Add to PATH 체크)
2. 이 폴더에서 `pip install -r requirements.txt`
   - neuromeka(로봇), pymcprotocol(PLC MC 프로토콜)

## 실행
| 방법 | 내용 |
|---|---|
| `실행.bat` 더블클릭 (= `python k2_standalone.py`) | PLC 감시 + JOB 실행. CHECK 판정은 창에서 `p`(PASS) `n`(NG) `e`(ERROR) + Enter |
| `판정자동PASS_시험.bat` (= `--check pass`) | CHECK 를 자동 PASS 로 (시험용) |
| `명령목록보기.bat` (= `--show`) | 내보낸 JOB 명령 목록만 출력 (로봇·PLC 접속 안 함) |
| `python k2_standalone.py --job 201` | PLC 없이 JOB 201 한 번 실행 (로봇 단독 확인, 실행 전에 y 확인) |
| `python k2_standalone.py --sim-robot` | 가상 로봇으로 (PLC 는 실제 접속) |
| `--plc-ip`, `--plc-port`, `--robot-ip` | 접속 주소만 바꿔서 실행 |

- 종료: `Ctrl+C` → 로봇 정지(stop_motion), READY 0 쓰고 끝냄
- 비상정지·충돌 등 로봇 이상 상태: 동작 즉시 실패 → JOB 오류 (자동 재시도 없음), READY 0. 복구 후 PLC 가 REQ 를 내리면 다시 READY 1
- 로그: `logs/standalone_YYYYMMDD.log`

## 접속 (내보낸 값)
- 로봇: {r['rid']} {r['ip']} / TCP {r['tcp']} / HOME {r['home_jpos']} / HOME 경유점 {len(r['home_via'] or [])}개
- PLC: {p['ip']}:{p['port']} ({p['plctype']}, {p['commtype']}, MC 3E TCP)

> **주의: MC 프로토콜 포트는 보통 동시 접속 1개입니다. Studio 를 같은 포트({p['port']})로 동시에 켜 두지 마세요.**
> 이 스크립트가 PLC 에 쓰는 주소는 아래 '앱 → PLC' 주소뿐입니다.

## 핸드셰이크 (Studio K2 게이트웨이와 같은 규칙)
- JOB: PLC → 앱 REQ {k['job_req']}, CYCLE_ID {k['cycle_id']}, JOB_CODE {k['job_code']} / 앱 → PLC READY {k['job_ready']}, BUSY {k['job_busy']}, DONE {k['job_done']}, Echo {k['echo_cycle_id']}·{k['echo_job_code']}
  - READY=1 → REQ 상승 엣지에 1회 실행: Echo 먼저 → READY 0 → BUSY 1 → 실행 → BUSY 0, DONE 1
  - PLC 가 REQ=0 → DONE 0, Echo 0 → READY 1
  - 시작할 때 REQ 가 이미 1 이면 실행하지 않음 (REQ 를 내렸다 다시 올려야 함)
  - 오류: READY·BUSY·DONE 0, 자동 재시도 없음. PLC 가 REQ=0 으로 내리면 해제
{chk}

## JOB
| JOB | 이름 | 원본 프로그램 | 명령 수 |
|---|---|---|---|
{jobs}

- 관절 이동 진입 지점(툴 Z 진입 포함)은 실행 직전에 실제 로봇 IK 로 계산하고, 출발 전에 Studio 와 같은 사전검증(관절 한계·작업공간·직선 경로 IK·특이점)을 합니다. 통과 못 하면 움직이지 않고 JOB 오류.
"""


def export(manager, rid: str, out_root: str = None) -> str:
    data = build_data(manager, rid)
    proj = manager.projects.active or "default"
    out = os.path.join(out_root or EXPORT_ROOT, f"{proj}_{rid}_단독실행_{time.strftime('%Y%m%d_%H%M%S')}")
    os.makedirs(out, exist_ok=False)
    shutil.copyfile(TEMPLATE, os.path.join(out, "k2_standalone.py"))
    _lib(os.path.join(out, "lib"))
    _write(os.path.join(out, "job_data.json"), json.dumps(data, ensure_ascii=False, indent=1))
    _write(os.path.join(out, "requirements.txt"), "neuromeka>=3.4\npymcprotocol>=0.3\n")
    _write(os.path.join(out, "README.md"), readme(data))
    _bat(os.path.join(out, "실행.bat"), "python k2_standalone.py %*")
    _bat(os.path.join(out, "판정자동PASS_시험.bat"), "python k2_standalone.py --check pass %*")
    _bat(os.path.join(out, "명령목록보기.bat"), "python k2_standalone.py --show")
    return out
