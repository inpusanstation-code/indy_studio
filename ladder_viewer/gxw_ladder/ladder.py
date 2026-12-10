"""Instruction list -> ladder diagram (rungs + grid layout + ASCII rendering)."""
from __future__ import annotations

from dataclasses import dataclass, field

from .decoder import Instruction

import re

CMP = ("=", "<>", ">", "<", ">=", "<=")
CMP_TYPES = ("", "D", "E", "ED", "$")     # 16비트 · 32비트 · 실수 · 배정도 · 문자열 비교
_CMPS = {t + c for t in CMP_TYPES for c in CMP}
LOADS = {"LD", "LDI", "LDP", "LDF", "LDPI", "LDFI"} | {"LD" + c for c in _CMPS}
ANDS = {"AND", "ANI", "ANDP", "ANDF", "ANDPI", "ANDFI"} | {"AND" + c for c in _CMPS}
ORS = {"OR", "ORI", "ORP", "ORF", "ORPI", "ORFI"} | {"OR" + c for c in _CMPS}
STACK_OPS = {"ANB", "ORB", "MPS", "MRD", "MPP"}
INLINE_OPS = {"INV", "MEP", "MEF", "EGP", "EGF"}       # 직렬로 끼는 접점 모양
STANDALONE = {"NEXT", "FEND", "RET", "SRET", "IRET", "MCR"}   # 조건 없이 레일에 바로 붙는 명령 — 한 줄씩 따로 그린다
_LABEL_RE = re.compile(r"^[PI]\d+:?$")                 # 포인터(점프·CALL 목적지) P10 / 인터럽트 I0


def kind(op: str) -> str:
    if op == "NOTE":
        return "note"                     # 회로 설명문 — 그리기만, 실행 안 함
    if _LABEL_RE.match(op):
        return "label"
    if op in LOADS:
        return "load"
    if op in ANDS:
        return "and"
    if op in ORS:
        return "or"
    if op in STACK_OPS:
        return op.lower()
    if op in INLINE_OPS:
        return "inline"
    if op == "END":
        return "end"
    return "output"


# ---------------------------------------------------------------- tree model
@dataclass
class Contact:
    idx: int                       # index in the instruction list
    w: int = 1                     # 칸 수 (비교 접점 [= D4 K4]는 GX Works2처럼 3칸)

@dataclass
class Series:
    items: list = field(default_factory=list)

@dataclass
class Parallel:
    items: list = field(default_factory=list)


def _series(a, b):
    la = a.items if isinstance(a, Series) else [a]
    lb = b.items if isinstance(b, Series) else [b]
    return Series(la + lb)


def _parallel(a, b):
    la = a.items if isinstance(a, Parallel) else [a]
    lb = b.items if isinstance(b, Parallel) else [b]
    return Parallel(la + lb)


@dataclass
class Rung:
    first: int                                  # first instruction index
    trunk: list                                 # series of elements common to all outputs
    branches: list[tuple[list, int]]            # (extra series, output instr index)
    errors: list[str] = field(default_factory=list)


def split_rungs(instrs: list[Instruction]) -> list[tuple[int, int]]:
    spans, start, seen_out = [], 0, False
    for i, ins in enumerate(instrs):
        k = kind(ins.op)
        if k in ("label", "note") or ins.op in STANDALONE:
            if start < i:
                spans.append((start, i))
            spans.append((i, i + 1))
            start, seen_out = i + 1, False
            continue
        if k == "end":
            if start < i:
                spans.append((start, i))
            spans.append((i, i + 1))
            start, seen_out = i + 1, False
        elif k == "load" and seen_out and not _joins_back(instrs, i):
            spans.append((start, i))
            start, seen_out = i, False
        elif k == "output":
            seen_out = True
    if start < len(instrs):
        spans.append((start, len(instrs)))
    return spans


def _joins_back(instrs: list[Instruction], i: int) -> bool:
    """출력 뒤의 LD가 새 회로가 아니라 앞 결과에 ANB/ORB로 붙는 블록인가
    (MPP 뒤 `LD X6 / OR X7 / ANB / OUT Y1`처럼 갈래 안에 병렬이 있는 경우)"""
    depth = 0
    for ins in instrs[i:]:
        k = kind(ins.op)
        if k == "load":
            depth += 1
        elif k in ("anb", "orb"):
            depth -= 1
            if depth == 0:
                return True
        elif k not in ("and", "or", "inline"):
            return False
    return False


def build_rung(instrs: list[Instruction], a: int, b: int) -> Rung:
    stack: list = []          # blocks for ANB/ORB
    mps: list = []
    cur = None
    outs: list[tuple[list, int]] = []
    errors: list[str] = []
    for i in range(a, b):
        k = kind(instrs[i].op)
        try:
            if k == "load":
                if cur is not None:
                    stack.append(cur)
                cur = Contact(i, _cw(instrs[i]))
            elif k in ("and", "inline"):
                cur = _series(cur, Contact(i, _cw(instrs[i]))) if cur is not None else Contact(i, _cw(instrs[i]))
            elif k == "or":
                cur = _parallel(cur, Contact(i, _cw(instrs[i]))) if cur is not None else Contact(i, _cw(instrs[i]))
            elif k == "anb":
                cur = _series(stack.pop(), cur)
            elif k == "orb":
                cur = _parallel(stack.pop(), cur)
            elif k == "mps":
                mps.append(cur)
            elif k == "mrd":
                cur = mps[-1]
            elif k == "mpp":
                cur = mps.pop()
            elif k in ("output", "end"):
                ser = [] if cur is None else (list(cur.items) if isinstance(cur, Series) else [cur])
                outs.append((ser, i))
        except IndexError:
            errors.append(f"stack underflow at {i}: {instrs[i]}")
    # common prefix (by identity) = trunk
    trunk: list = []
    if outs:
        n = min(len(s) for s, _ in outs)
        for j in range(n):
            el = outs[0][0][j]
            if all(s[j] is el for s, _ in outs):
                trunk.append(el)
            else:
                break
    branches = [(s[len(trunk):], o) for s, o in outs]
    return Rung(a, trunk, branches, errors)


def build_ladder(instrs: list[Instruction]) -> list[Rung]:
    return [build_rung(instrs, a, b) for a, b in split_rungs(instrs)]


# ---------------------------------------------------------------- grid layout
def _cw(ins: Instruction) -> int:
    """접점이 차지하는 칸 수: 비교 접점은 3칸(연산자 · 피연산자 둘), 나머지 1칸"""
    return 3 if ins.op[-1:] in ("=", "<", ">") and ins.op[:2] in ("LD", "AN", "OR") else 1


def size(el) -> tuple[int, int]:
    if isinstance(el, Contact):
        return el.w, 1
    if isinstance(el, Series):
        sz = [size(e) for e in el.items] or [(0, 1)]
        return sum(w for w, _ in sz), max(h for _, h in sz)
    sz = [size(e) for e in el.items]
    return max(w for w, _ in sz), sum(h for _, h in sz)


def place(el, x: int, y: int, out: list, width: int | None = None) -> None:
    """Emit drawing items for element at grid (x,y); pad to `width` columns."""
    w, h = size(el)
    width = w if width is None else width
    if isinstance(el, Contact):
        out.append({"t": "contact", "x": x, "y": y, "i": el.idx, "w": el.w})
    elif isinstance(el, Series):
        cx = x
        for e in el.items:
            place(e, cx, y, out)
            cx += size(e)[0]
    else:
        cy, last = y, y
        for e in el.items:
            ew, eh = size(e)
            place(e, x, cy, out, w)
            last = cy
            cy += eh
        out.append({"t": "vline", "x": x, "y1": y, "y2": last})
        out.append({"t": "vline", "x": x + w, "y1": y, "y2": last})
    if width > w:
        out.append({"t": "hline", "x": x + w, "y": y, "w": width - w})


def layout_rung(rung: Rung) -> dict:
    items: list = []
    trunk = Series(rung.trunk)
    tw, th = size(trunk) if rung.trunk else (0, 1)
    if rung.trunk:
        place(trunk, 0, 0, items)
    bsz = [size(Series(s)) if s else (0, 1) for s, _ in rung.branches]
    cols = max([tw + bw for bw, _ in bsz] + [tw, 1])
    y = 0
    rows = 0
    coils = []
    for (ser, oi), (bw, bh) in zip(rung.branches, bsz):
        by = max(y, 0)
        if ser:
            place(Series(ser), tw, by, items)
        if tw + bw < cols:
            items.append({"t": "hline", "x": tw + bw, "y": by, "w": cols - tw - bw})
        coils.append({"t": "coil", "x": cols, "y": by, "i": oi, "bx": tw})
        y = by + max(bh, 1)
    rows = max(y, th, 1)
    if len(rung.branches) > 1:
        last_y = coils[-1]["y"]
        items.append({"t": "vline", "x": tw, "y1": 0, "y2": last_y})
    return {"first": rung.first, "cols": cols, "rows": rows, "items": items + coils,
            "errors": rung.errors}


# ---------------------------------------------------------------- ASCII art
CELL = 11


def _contact_txt(ins: Instruction) -> tuple[str, str]:
    op = ins.op
    sym = {"LDI": "-|/|-", "ANI": "-|/|-", "ORI": "-|/|-",
           "LDP": "-|↑|-", "ANDP": "-|↑|-", "ORP": "-|↑|-",
           "LDF": "-|↓|-", "ANDF": "-|↓|-", "ORF": "-|↓|-",
           "INV": "--/--", "MEP": "--↑--", "MEF": "--↓--"}.get(op, "-| |-")
    label = " ".join(o.text for o in ins.operands)
    for c in sorted(_CMPS, key=len, reverse=True):
        if op.endswith(c) and op[: -len(c)] in ("LD", "AND", "OR"):
            sym, label = f"[{c}]", label
            break
    return label, sym


def render_ascii(instrs: list[Instruction], rungs: list[Rung] | None = None) -> str:
    rungs = rungs or build_ladder(instrs)
    out_lines = []
    for r in rungs:
        lay = layout_rung(r)
        first = instrs[lay["first"]]
        if kind(first.op) == "note":
            out_lines.append("      * " + (first.operands[0].text.strip('"') if first.operands else ""))
            continue
        if kind(first.op) == "label":
            out_lines.append(f"{first.op.rstrip(':'):>5} +")
            continue
        if kind(first.op) == "end":
            out_lines.append(f"{lay['first']:5d} |" + "-" * (CELL * 2) + "[END]")
            continue
        cols, rows = lay["cols"], lay["rows"]
        W = cols * CELL
        grid = [[" "] * (W + 1) for _ in range(rows * 2)]

        def put(r_, c_, s):
            for k, ch in enumerate(s):
                if 0 <= c_ + k <= W:
                    grid[r_][c_ + k] = ch

        coil_txt = {}
        for it in lay["items"]:
            if it["t"] == "contact":
                label, sym = _contact_txt(instrs[it["i"]])
                cx, cw = it["x"] * CELL, it.get("w", 1) * CELL
                put(it["y"] * 2, cx, label.center(cw)[:cw])
                put(it["y"] * 2 + 1, cx, ("-" * 3 + sym).ljust(cw, "-")[:cw])
            elif it["t"] == "hline":
                put(it["y"] * 2 + 1, it["x"] * CELL, "-" * (it["w"] * CELL))
            elif it["t"] == "coil":
                coil_txt[it["y"]] = instrs[it["i"]]
                if it["x"] == 0:
                    put(it["y"] * 2 + 1, 0, "-" * CELL)
        for it in lay["items"]:
            if it["t"] == "vline":
                c_ = it["x"] * CELL
                for rr in range(it["y1"] * 2 + 1, it["y2"] * 2 + 2):
                    grid[rr][c_] = "+" if grid[rr][c_] == "-" or rr in (it["y1"] * 2 + 1, it["y2"] * 2 + 1) else "|"
        for rr in range(rows * 2):
            pre = f"{lay['first']:5d} |" if rr == 1 else "      |"
            line = "".join(grid[rr]).rstrip()
            y = rr // 2
            if rr % 2 == 1 and y in coil_txt:
                ins = coil_txt[y]
                row = grid[rr][:W]
                bx = next(it["bx"] for it in lay["items"] if it["t"] == "coil" and it["y"] == y)
                for c_ in range(bx * CELL + (1 if y else 0), W):
                    if row[c_] == " ":
                        row[c_] = "-"
                line = "".join(row)
                if ins.op == "OUT":
                    line += "-( " + " ".join(o.text for o in ins.operands) + " )"
                else:
                    line += "-[ " + str(ins) + " ]"
            out_lines.append(pre + line)
        for e in r.errors:
            out_lines.append("      ! " + e)
        out_lines.append("      |")
    return "\n".join(out_lines) + "\n"


# ---------------------------------------------------------------- 스텝 번호 (GX Works2 왼쪽 번호)
_TIMER_RE = re.compile(r"^(T|ST|C)\d+$")


def step_size(ins: Instruction, family: str = "*") -> int:
    """명령 하나가 차지하는 스텝 수.
    .gxw 코드의 둘째 바이트가 스텝 수다(decoder.code_steps — Q02 인쇄물 두 장의 회로 번호와 모두 맞음).
    파일에서 읽은 명령은 제 코드로, 화면에서 고친 명령은 그 CPU 계열의 쓰기 코드로 센다. 코드를 모르는 명령만 아래 짐작 규칙:
    접점·코일·SET·RST·스택 1, 비교 접점 3, OUT/RST 타이머·카운터 4, 그 밖 1 + 피연산자 수.
    회로 설명문은 2 + ⌈(CP949 바이트 수 + 1) / 2⌉."""
    from .decoder import FAMILY_FORMS, code_steps, instance_code, note_record
    op, n = ins.op, len(ins.operands)
    k = kind(op)
    if k == "note":                               # [80][스텝 수][글] — 파일에서 읽은 것은 그 값, 새 글은 2 + ⌈바이트 수 / 2⌉
        if len(ins.raw) >= 2:
            return ins.raw[1]
        return note_record(ins)[1]
    if k == "label":
        return 1
    timer = n and op in ("OUT", "RST") and _TIMER_RE.match(ins.operands[0].text)
    if ins.raw:
        return code_steps(ins.raw.hex())
    code = next((c for c in (instance_code(ins, f)[0] for f in (family, "Q02/Q02H") if f in FAMILY_FORMS) if c), None)   # 계열을 모르면 가장 많이 확인된 Q02 표로
    if code:
        return code_steps(code)
    if k in ("load", "and", "or"):
        return 3 if _cw(ins) == 3 else 1
    if k in ("anb", "orb", "mps", "mrd", "mpp", "inline", "end"):
        return 1
    if timer:
        return 4
    if op in ("OUT", "SET", "RST", "MCR"):
        return 1
    if op == "MC":                                # MC N0 M301 = 2, MCR N0 = 1 (3차 학습용 프로그램의 인쇄물, Q03UDV)
        return 2
    return 1 + n


def step_numbers(instrs: list[Instruction], cpu: str = "") -> list[int]:
    """명령마다 시작 스텝. 길이는 명령 수 + 1 — 마지막 값이 프로그램 전체 스텝 수."""
    from .decoder import family_of
    out, s, fam = [], 0, family_of(cpu)
    for ins in instrs:
        out.append(s)
        s += step_size(ins, fam)
    return out + [s]
