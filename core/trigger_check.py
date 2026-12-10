"""
'신호가 오면 동작' 기능끼리 겹침 검사
------------------------------------
이 앱에서 로봇을 신호로 움직이는 길은 세 가지다.
  1) IO·신호 탭 '입력 신호 → 동작 매핑'   : DI/PLC 비트 OFF→ON → run/stop/home… (PLC 에 응답 없음)
  2) 프로젝트 탭 '신호 이름' 의 '동작' 칸  : 이름 붙인 신호 OFF→ON → 순서 실행/정지/HOME (1과 같은 방식, 신호 감시가 켜져 있어야 함)
  3) PLC 탭 'K2 JOB 핸드셰이크'            : REQ/READY/BUSY/DONE/Echo 로 주고받으며 JOB_CODE 의 프로그램 실행

겹치면 한 번의 공정에 로봇이 두 번 움직이려 하거나, PLC 가 모르는 사이에 로봇이 움직인다.
막지는 않고 경고 문장 목록만 돌려준다 (저장·감시 시작 때 화면에서 확인받음).
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from .project import seq_filename

K2_INPUTS = ("job_req", "job_reset", "job_pause", "cycle_id", "job_code", "vsn_req", "vsn_cycle_id", "vsn_recovery_seq",
             "vsn_check_id", "vsn_attempt", "vsn_ack")


def _norm_plc(name, primary):
    n = (name or "").strip().upper()
    return primary if not n or n == primary else n


def _addr_key(source, address, plc, primary):
    a = str(address or "").strip().upper()
    if not a:
        return None
    if source == "plc":
        if ":" in a:
            plc, a = a.split(":", 1)
        return f"PLC {_norm_plc(plc, primary)}:{a.strip()}"
    return f"{source} {a}"


def _prog(p):
    return os.path.basename(str(p or "")).strip().lower()


def collect(manager, draft: Optional[dict] = None) -> List[Dict]:
    """동작이 걸린 트리거 목록. draft = 아직 저장 안 한 화면 값으로 바꿔 넣어 검사
    ({"rid", "signals"} / {"rid", "k2"} / {"io_names"} 중 하나)"""
    draft = draft or {}
    st = manager.settings.data
    primary = (st.plc.name or "ST_PLC").upper()
    out = []
    for rc in st.robots:
        if not rc.enabled:                       # 이 PC 에서 제어 안 하는 로봇은 감시도 안 함
            continue
        rid = rc.rid
        sigs = rc.signals
        if draft.get("rid") == rid and "signals" in draft:
            sigs = draft["signals"]
        for s in sigs or []:
            g = (lambda k, d=None: s.get(k, d)) if isinstance(s, dict) else (lambda k, d=None: getattr(s, k, d))
            if not g("enabled", True):
                continue
            out.append({"where": f"IO·신호 탭 신호 매핑 '{g('name', '')}'", "rid": rid, "kind": "signal",
                        "addr": _addr_key(g("source", "robot_di"), g("address"), g("plc", ""), primary),
                        "action": g("action", "") if (g("action") != "run" or g("program")) else "run(프로그램 없음)",
                        "program": _prog(g("program")) if g("action") == "run" else ""})
        k2 = rc.k2
        if draft.get("rid") == rid and "k2" in draft:
            k2 = draft["k2"]
        kg = (lambda k, d=None: k2.get(k, d)) if isinstance(k2, dict) else (lambda k, d=None: getattr(k2, k, d))
        if kg("enabled", False):
            plc = kg("plc", "")
            for key in K2_INPUTS:
                if key.startswith("vsn_") and not kg("check_enabled", False):
                    continue
                a = _addr_key("plc", kg(key, ""), plc, primary)
                if a:
                    out.append({"where": f"PLC 탭 K2 핸드셰이크 {key.upper()}", "rid": rid, "kind": "k2",
                                "addr": a, "action": "k2", "program": ""})
            for code, f in (kg("job_programs", {}) or {}).items():
                if f:
                    out.append({"where": f"PLC 탭 K2 핸드셰이크 JOB {code}", "rid": rid, "kind": "k2_job",
                                "addr": None, "action": "run", "program": _prog(f)})
    # 프로젝트 탭 신호 이름의 '동작'
    P = manager.projects
    io = draft.get("io_names")
    seqs = {}
    if P.active:
        try:
            d = P.load()
            seqs = d.get("sequences", {})
            if io is None:
                io = d.get("io_names", {})
        except Exception:
            io = io or {}
    for name, v in (io or {}).items():
        act = (v or {}).get("action", "")
        if not act:
            continue
        tgt = v.get("target", "")
        rid = (seqs.get(tgt) or {}).get("rid", "") if act == "run" else tgt
        rc = next((r for r in st.robots if r.rid == rid), None)
        if rc is not None and not rc.enabled:
            continue
        out.append({"where": f"프로젝트 탭 신호 이름 '{name}'", "rid": rid, "kind": "io",
                    "addr": _addr_key(v.get("source", "plc"), v.get("address"), "", primary),
                    "action": act, "program": _prog(seq_filename(tgt)) if act == "run" and tgt else ""})
    return out


def find_overlaps(manager, draft: Optional[dict] = None) -> List[str]:
    tr = collect(manager, draft)
    warns = []
    # 1) 같은 프로그램을 두 곳 이상에서 실행
    by_prog = {}
    for t in tr:
        if t["action"] == "run" and t["program"]:
            by_prog.setdefault((t["rid"], t["program"]), []).append(t["where"])
    for (rid, p), ws in by_prog.items():
        if len(ws) > 1:
            warns.append(f"같은 프로그램 {p} ({rid}) 을(를) {len(ws)}곳에서 실행으로 걸었습니다: {', '.join(ws)} "
                         f"→ 한 번의 공정에 두 번 실행되거나 '이미 실행 중' 오류가 납니다")
    # 2) 같은 입력 주소를 두 곳 이상에서 사용
    by_addr = {}
    for t in tr:
        if t["addr"]:
            by_addr.setdefault(t["addr"], []).append(t)
    for a, ts in by_addr.items():
        places = sorted({x["where"] for x in ts})
        if len(places) > 1:
            warns.append(f"같은 입력 {a} 를 {len(places)}곳에서 씁니다: {', '.join(places)} "
                         f"→ 신호 하나에 동작이 여러 개 걸립니다")
    # 3) K2 핸드셰이크 사용 중인 로봇에 다른 run 트리거
    k2_rids = {t["rid"] for t in tr if t["kind"] == "k2_job"}
    for t in tr:
        if t["kind"] in ("signal", "io") and t["action"] == "run" and t["rid"] in k2_rids:
            warns.append(f"{t['rid']} 는 K2 핸드셰이크를 쓰는데 {t['where']} 에도 실행(run)이 걸려 있습니다 "
                         f"→ PLC 가 모르는 사이(READY/BUSY 없이) 로봇이 움직이거나 K2 JOB 이 '다른 동작 중' 오류가 납니다")
    if warns and not manager.settings.data.signal_router_enabled and any(t["kind"] in ("signal", "io") for t in tr):
        warns.append("(참고: 지금 PLC 탭 '신호 감시 사용'이 꺼져 있어 신호 매핑·신호 이름 동작은 실제로는 실행되지 않습니다)")
    return warns
