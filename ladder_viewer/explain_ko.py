"""회로 해설을 사람이 읽는 문장으로.

- 제목: 작업본의 설명문(NOTE) 또는 팀 문서(data/docs/*.md 리스트의 '; ---- 제목 ----', '; 11 : 도착 → OBSERVED')
- 문장: 조건과 동작을 장치 코멘트·스텝 이름·숫자표 이름으로 풀어 쓴다
- 메모: 팀 문서 리스트의 줄 끝 메모(';' 뒤)
"""
from __future__ import annotations

import difflib
import re
from pathlib import Path

from gxw_ladder.ladder import Contact, Parallel, Series

BASE = Path(__file__).resolve().parent
DOCS = BASE / "data" / "docs"

STEPS = {
    "D200": {0: "대기, 인수 요청 기다림", 5: "조립 스토퍼 Up 확인", 10: "인수 GO 기다림", 11: "인수, 정방향",
             12: "인수 COMMIT 기다림", 13: "인수 끝, NONE 기다림", 20: "작업 지시(RUN) 기다림", 21: "JOB201 파워팩 조립 중",
             22: "검사 위치로 역방향", 23: "CHECK 검사 중", 24: "조립 위치로 복귀", 25: "JOB202 덮개 조립 중",
             26: "작업 끝, NONE 기다림", 30: "송출 요청(SEND) 기다림", 31: "송출 GO 기다림", 32: "조립 스토퍼 Down 확인",
             33: "송출, 정방향", 34: "이탈 뒤 ST3 확정 기다림", 35: "송출 COMMIT 기다림", 36: "송출 끝, NONE 기다림",
             90: "검사 보류(HOLD)", 98: "알람 해제, 재시작 기다림", 99: "이상(ERROR)"},
    "D300": {0: "Dummy 대기", 10: "인수 요청", 11: "인수 수락 기다림 → GO", 12: "도착 기다림 → COMMIT", 13: "인수 확정 기다림",
             14: "적재 확인", 20: "작업 지시", 21: "작업 수락 기다림", 22: "작업 끝 기다림", 23: "송출 대기 확인",
             30: "송출 요청", 31: "송출 수락 기다림 → GO", 32: "이탈 기다림 → COMMIT", 33: "송출 확정 기다림",
             34: "빈 상태 확인", 40: "사이클 끝"},
    "D320": {0: "Mock JOB 대기", 1: "Mock JOB 동작 중", 2: "Mock JOB 완료, REQ 해제 기다림"},
    "D330": {0: "Mock CHECK 대기", 1: "Mock 촬영 중", 2: "ACK 기다림", 3: "READY 복귀"},
}
ENUMS = {
    "D7027": ("R_PHASE", {0: "IDLE", 1: "ACCEPTED 수락", 2: "OBSERVED 확인", 3: "COMMITTED 확정", 4: "REFUSED 거절"}),
    "D7021": ("ST_STATE", {0: "EMPTY_READY 빈 대기", 1: "LOADED 적재", 2: "WORKING 작업 중", 3: "COMPLETE_WAIT_TRANSFER 송출 대기",
                           4: "HOLD 보류", 5: "ERROR 이상"}),
    "D7029": ("FAULT_REASON", {0: "없음", 1: "인버터 알람", 2: "검사 NG·오류", 3: "이동·스토퍼 시간초과", 4: "인수 위치 점유"}),
    "D7005": ("OP", {0: "NONE", 1: "RUN 작업", 2: "SEND 송출", 3: "RECEIVE 인수"}),
    "D7006": ("PHASE", {0: "없음", 1: "EXECUTE", 2: "PREPARE 준비", 3: "GO 이송", 4: "COMMIT 확정"}),
    "D7020": ("MODE", {1: "REMOTE 원격", 2: "LOCAL 현장"}),
    "D205": ("검사 결과", {0: "미판정", 1: "PASS", 2: "NG", 3: "ERROR", 4: "조립불량 NG"}),
    "D1074": ("검사 결과", {0: "NONE", 1: "PASS", 2: "NG", 3: "ERROR", 4: "조립불량 NG"}),
    "D311": ("Mock 검사 결과", {1: "PASS", 2: "NG", 3: "ERROR", 4: "관리자 개입"}),
    "D201": ("공정 상태", {0: "대기", 1: "운전", 2: "대기 중", 3: "정지", 4: "오류", 5: "완료"}),
    "D210": ("JOB 코드", {201: "파워팩 조립", 202: "덮개 조립"}),
    "D1042": ("JOB 코드", {201: "파워팩 조립", 202: "덮개 조립"}),
    "D212": ("시간초과 상세", {0: "없음", 1: "스토퍼 Up", 2: "스토퍼 Down", 3: "인수 안 들어옴", 4: "조립 위치 도착",
                            5: "검사 뒤 복귀", 6: "검사 위치 복귀", 7: "송출 이탈"}),
}
SPECIAL = {"SM400": "항상", "SM402": "PLC가 켜진 첫 스캔", "SM410": "0.1초 클럭", "SM412": "1초 깜빡이"}
_CMP = re.compile(r"^(LD|AND|OR)(D|E|ED|\$)?(=|<>|>=|<=|>|<)$")


def _k(t: str):
    m = re.fullmatch(r"K(-?\d+)", t.upper())
    return int(m.group(1)) if m else None


class Namer:
    def __init__(self, comments: dict):
        self.c = comments

    def dev(self, t: str) -> str:
        u = t.upper()
        if u in SPECIAL:
            return SPECIAL[u]
        if u in ENUMS:
            return f"{ENUMS[u][0]}({t})"
        c = self.c.get(u)
        if not c and u.startswith(("TS", "TN")):
            c = self.c.get("T" + u[2:])
        return f"{c}({t})" if c else t

    def val(self, dev: str, t: str) -> str:
        k = _k(t)
        if k is None:
            return self.dev(t)
        u = dev.upper()
        if u in STEPS and k in STEPS[u]:
            return f"{k}({STEPS[u][k]})"
        if u in ENUMS and k in ENUMS[u][1]:
            return f"{ENUMS[u][1][k]}({k})"
        return str(k)


def _step_list(el, instrs):
    """D200=K? 비교만 OR로 묶인 것이면 (장치, [번호])"""
    items = el.items if isinstance(el, Parallel) else [el]
    dev, nums = None, []
    for e in items:
        if not isinstance(e, Contact):
            return None
        ins = instrs[e.idx]
        m = _CMP.match(ins.op)
        ops = [o.text.upper() for o in ins.operands]
        if not m or m.group(3) != "=" or len(ops) < 2 or ops[0] not in STEPS or _k(ops[1]) is None:
            return None
        if dev and dev != ops[0]:
            return None
        dev = ops[0]
        nums.append(_k(ops[1]))
    return (dev, nums) if dev else None


def _steps_text(dev, nums):
    names = STEPS[dev]
    who = "Dummy 스텝" if dev == "D300" else ("Mock 스텝" if dev in ("D320", "D330") else "스텝")
    if len(nums) == 1:
        n = nums[0]
        return f"{who} {n}({names.get(n, '?')})일 때"
    return f"{who} {'·'.join(map(str, nums))}일 때"


def _ro(n: int) -> str:
    """숫자 뒤 '로/으로'"""
    return "으로" if abs(n) % 10 in (0, 3, 6) else "로"


# 자주 나오는 명령은 뜻으로 쓴다 (명령 글 → 문장)
PHRASE = {
    "BMOV D7002 D7024 K3": "받은 거래 키(SESSION·TX_ID·CYCLE_ID)를 Echo로 돌려줌",
    "FMOV K0 D7024 K3": "Echo 3개 비움",
    "FMOV K0 D7000 K7": "MAIN 명령 블록(D7000~D7006) 비움",
    "FMOV K0 D7022 K2": "OCCUPANCY·ACTIVE_CYCLE 비움 (ST2 빈 구간)",
    "MOV D7004 D7023": "지금 제품 번호(CYCLE_ID)를 ACTIVE_CYCLE에 등록",
    "MOV D206 D200": "이상 직전 스텝으로 되돌아감",
    "MOV D200 D206": "지금 스텝을 '이상 직전 스텝'(D206)에 기록",
    "MOV D200 D203": "지금 스텝을 직전 스텝(D203)에 기억",
    "MOV D1074 D205": "검사 결과를 D205에 저장",
}


def cond(el, instrs, nm: Namer) -> str:
    sl = _step_list(el, instrs)
    if sl:
        return _steps_text(*sl)
    if isinstance(el, Contact):
        ins = instrs[el.idx]
        op, ops = ins.op, [o.text for o in ins.operands]
        m = _CMP.match(op)
        if m and len(ops) >= 2:
            a, b = ops[0], ops[1]
            rel = {"=": "이(가) {}", "<>": "이(가) {} 아님", ">=": " {} 이상", "<=": " {} 이하",
                   ">": " {} 초과", "<": " {} 미만"}[m.group(3)]
            return nm.dev(a) + rel.format(nm.val(a, b))
        d = ops[0] if ops else ""
        u = d.upper()
        if u in SPECIAL:
            return SPECIAL[u]
        name = nm.dev(d)
        is_t = re.fullmatch(r"T\d+", u) is not None
        if op in ("LDI", "ANI", "ORI"):
            return f"{name} " + ("시간 안 됨" if is_t else "꺼짐")
        if op in ("LDP", "ANDP", "ORP"):
            return f"{name} 켜지는 순간"
        if op in ("LDF", "ANDF", "ORF"):
            return f"{name} 꺼지는 순간"
        if op in ("MEP", "MEF", "INV"):
            return {"MEP": "(앞 조건이 켜지는 순간)", "MEF": "(앞 조건이 꺼지는 순간)", "INV": "(앞 조건 반대)"}[op]
        return f"{name} " + ("시간 다 됨" if is_t else "켜짐")
    if isinstance(el, Series):
        parts = []
        for e in el.items:
            t = cond(e, instrs, nm)
            if t != "항상":
                parts.append(t)
        return ", ".join(parts) if parts else "항상"
    return "(" + " 또는 ".join(cond(e, instrs, nm) for e in el.items) + ")"


def action(ins, nm: Namer) -> str:
    op, ops = ins.op, [o.text for o in ins.operands]
    if not ops:
        return str(ins)
    key = " ".join([op] + [o.upper() for o in ops])
    if key in PHRASE:
        return PHRASE[key]
    d0 = nm.dev(ops[0])
    if op in ("OUT", "OUTH") and len(ops) >= 2:
        base = 0.01 if op == "OUTH" else 0.1
        k = _k(ops[1])
        if k is not None:
            return f"{d0}로 {k * base:g}초 재기"
        return f"{d0}로 {nm.dev(ops[1])}×{base:g}초 재기"
    if op == "OUT":
        return f"{d0} 켬"
    if op == "SET":
        return f"{d0} 켜 둠"
    if op == "RST":
        return f"{d0} 끔·0"
    if op in ("PLS", "PLF"):
        return f"{d0} 한 스캔만 켬"
    if op in ("MOV", "MOVP") and len(ops) >= 2:
        dst = ops[1].upper()
        if dst in STEPS and _k(ops[0]) is not None:
            who = "Dummy 스텝" if dst == "D300" else ("Mock 스텝" if dst in ("D320", "D330") else "스텝")
            n = _k(ops[0])
            nme = STEPS[dst].get(n)
            return f"{who} {n}{_ro(n)} 넘어감" + (f" ({nme})" if nme else "")
        if dst == "D7027" and _k(ops[0]) is not None:
            return f"MAIN에 R_PHASE = {nm.val(dst, ops[0])} 알림"
        if dst == "D7029" and _k(ops[0]) is not None:
            return "이상 사유 없음(0)" if _k(ops[0]) == 0 else f"이상 사유 = {nm.val(dst, ops[0])}"
        if _k(ops[0]) is not None:
            return f"{nm.dev(ops[1])} = {nm.val(dst, ops[0])}"
        return f"{nm.dev(ops[1])}에 {d0} 값 넣기"
    if op in ("BMOV", "BMOVP") and len(ops) >= 3:
        return f"{d0}부터 {ops[2].lstrip('Kk')}칸을 {nm.dev(ops[1])}부터 복사"
    if op in ("FMOV", "FMOVP") and len(ops) >= 3:
        v = "0으로 비움" if _k(ops[0]) == 0 else f"{d0}로 채움"
        return f"{nm.dev(ops[1])}부터 {ops[2].lstrip('Kk')}칸 {v}"
    if op in ("ZRST", "ZRSTP") and len(ops) >= 2:
        return f"{d0}~{nm.dev(ops[1])} 모두 끔·0"
    if op in ("INC", "INCP"):
        return f"{d0} +1"
    if op in ("DEC", "DECP"):
        return f"{d0} -1"
    return str(ins)


def sentence(rung, instrs, comments) -> str:
    nm = Namer(comments)
    from core import _series
    trunk = cond(_series(rung.trunk), instrs, nm) if rung.trunk else "항상"
    acts = []
    for ser, oi in rung.branches:
        a = action(instrs[oi], nm)
        if ser:
            c = cond(_series(ser), instrs, nm)
            a = f"[{c}이면] {a}"
        acts.append(a)
    head = "항상 (매 스캔)" if trunk == "항상" else trunk
    if head == "PLC가 켜진 첫 스캔":
        head = "PLC가 켜질 때 한 번"
    return f"언제: {head}\n하는 일: " + " · ".join(acts)


# ---------------------------------------------------------------- 팀 문서의 제목·메모
_DOC_CACHE: dict = {}


def _norm(s: str) -> str:
    return " ".join(s.upper().split())


def doc_listings() -> dict:
    """{프로그램: [(명령 글, 제목, 메모)]} — data/docs/*.md의 '### 이름' 또는 '## N. 이름 리스트' 아래 ``` 블록"""
    key = tuple((p.name, p.stat().st_mtime) for p in sorted(DOCS.glob("*.md"))) if DOCS.exists() else ()
    if _DOC_CACHE.get("key") == key:
        return _DOC_CACHE["val"]
    out: dict = {}
    for p in sorted(DOCS.glob("*.md")) if DOCS.exists() else []:
        prog, inblock, title = None, False, ""
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.startswith("#"):
                m = re.search(r"\b([A-Z][A-Z0-9_]{3,})\b", line)
                prog = m.group(1) if m and ("리스트" in line or line.startswith("###")) else None
                continue
            if line.strip().startswith("```"):
                inblock = not inblock
                title = ""
                continue
            if not (inblock and prog):
                continue
            s = line.strip()
            if not s:
                continue
            if s.startswith(";"):
                t = s.strip("; ").strip("-= ").strip()
                if t and not t.startswith("※"):
                    title = t if not title else title + " / " + t
                continue
            code, _, memo = s.partition(";")
            out.setdefault(prog, []).append((_norm(code), title, memo.strip()))
            title = ""
    _DOC_CACHE.update(key=key, val=out)
    return out


def doc_notes(prog: str, instrs) -> dict[int, tuple[str, str]]:
    """명령 번호 → (제목, 메모). 작업본처럼 조금 달라도 같은 줄끼리 맞춘다"""
    lst = doc_listings().get(prog.rstrip("*"))
    if not lst:
        return {}
    a = [x[0] for x in lst]
    idx = [i for i, ins in enumerate(instrs) if ins.op != "NOTE"]
    b = [_norm(str(instrs[i])) for i in idx]
    res = {}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                _, t, m = lst[i1 + k]
                if t or m:
                    res[idx[j1 + k]] = (t, m)
    return res
