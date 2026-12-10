"""래더 격자 ↔ 명령 목록 (화면의 래더 편집용 — GX Works2의 [변환(F4)]에 해당).

격자(한 회로 블록):
    {"cols": N,                                  # 접점 칸 수 (출력 칸은 그 오른쪽)
     "rows": [{"cells": [칸, ...], "out": None | {"op", "args"}}, ...],
     "v":    [[x, y], ...]}                      # 세로선: x칸 왼쪽 경계에서 y줄 ↔ y+1줄
    칸 = None | {"t": "h"}(가로선) | {"t": "c", "op", "args", "w"}(접점 — op는 LD 꼴) | {"t": "x"}(넓은 접점의 나머지 칸)

`grid_from_layout`: ladder.layout_rung 결과 → 격자.   `compile_grid`: 격자 → 명령 목록(회로 여러 개일 수 있음).
변환은 선으로 이어진 점을 한 마디(node)로 묶고, 접점을 마디 사이 간선으로 본 뒤 직렬·병렬로 줄여 나간다.
출력이 여럿이면 지배 마디(모든 길이 지나는 곳)에서 갈라 MPS/MRD/MPP를 쓴다.
"""
from __future__ import annotations

from .decoder import Instruction, Operand
from .ladder import ANDS, INLINE_OPS, LOADS, ORS, STACK_OPS, _cw


class ConvertError(ValueError):
    pass


# ---------------------------------------------------------------- 접점 이름 바꾸기 (LD ↔ AND ↔ OR)
def base_op(op: str) -> str:
    """AND X0 / OR X0 → LD 꼴 (격자에는 LD 꼴로 둔다)"""
    if op in LOADS or op in INLINE_OPS:
        return op
    if op in ANDS:
        return {"AND": "LD", "ANI": "LDI"}.get(op) or "LD" + op[3:]
    if op in ORS:
        return {"OR": "LD", "ORI": "LDI"}.get(op) or "LD" + op[2:]
    return op


def _as(op: str, how: str) -> str:
    if op in INLINE_OPS:
        return op
    tail = op[2:]                                   # "", I, P, F, PI, FI, =, D=, …
    if how == "and":
        return {"": "AND", "I": "ANI"}.get(tail) or "AND" + tail
    if how == "or":
        return {"": "OR", "I": "ORI"}.get(tail) or "OR" + tail
    return op


# ---------------------------------------------------------------- 배치 결과 → 격자
def grid_from_layout(lay: dict, instrs: list[Instruction], cols: int) -> dict:
    cols = max(cols, lay["cols"])
    rows = [{"cells": [None] * cols, "out": None} for _ in range(lay["rows"])]
    v = set()
    for it in lay["items"]:
        t = it["t"]
        if t == "contact":
            ins = instrs[it["i"]]
            w = it.get("w", 1)
            rows[it["y"]]["cells"][it["x"]] = {"t": "c", "op": base_op(ins.op), "args": [o.text for o in ins.operands],
                                               "w": w, "i": it["i"]}
            for k in range(1, w):
                rows[it["y"]]["cells"][it["x"] + k] = {"t": "x"}
        elif t == "hline":
            for k in range(it["w"]):
                rows[it["y"]]["cells"][it["x"] + k] = {"t": "h"}
        elif t == "vline":
            for y in range(it["y1"], it["y2"]):
                v.add((it["x"], y))
        elif t == "coil":
            ins = instrs[it["i"]]
            rows[it["y"]]["out"] = {"op": ins.op, "args": [o.text for o in ins.operands], "i": it["i"]}
            for x in range(min(it["x"], lay["cols"]), cols):
                if rows[it["y"]]["cells"][x] is None:
                    rows[it["y"]]["cells"][x] = {"t": "h"}
    return {"cols": cols, "rows": rows, "v": sorted([x, y] for x, y in v)}


# ---------------------------------------------------------------- 식(직렬·병렬) → 명령
class _C:                                            # 접점
    def __init__(self, op, args, y):
        self.op, self.args, self.y = op, args, y


class _S:                                            # 직렬
    def __init__(self, items):
        self.items = items
        self.y = min(i.y for i in items)


class _P:                                            # 병렬
    def __init__(self, items):
        self.items = sorted(items, key=lambda i: i.y)
        self.y = self.items[0].y


def _ins(op, args):
    return Instruction(op, [Operand(a) for a in args])


def _emit_first(e, out):
    if isinstance(e, _C):
        out.append(_ins(e.op, e.args))
    elif isinstance(e, _S):
        _emit_first(e.items[0], out)
        for it in e.items[1:]:
            _emit_and(it, out)
    else:
        _emit_first(e.items[0], out)
        for it in e.items[1:]:
            _emit_or(it, out)


def _emit_and(e, out):
    if isinstance(e, _C):
        out.append(_ins(_as(e.op, "and"), e.args))
    elif isinstance(e, _S):
        for it in e.items:
            _emit_and(it, out)
    else:
        _emit_first(e, out)
        out.append(_ins("ANB", []))


def _emit_or(e, out):
    if isinstance(e, _C):
        if e.op in INLINE_OPS:
            raise ConvertError(f"{e.op}는 병렬 줄에 혼자 둘 수 없습니다")
        out.append(_ins(_as(e.op, "or"), e.args))
    else:
        _emit_first(e, out)
        out.append(_ins("ORB", []))


def _first_contact(e):
    while not isinstance(e, _C):
        e = e.items[0]
    return e


# ---------------------------------------------------------------- 격자 → 명령 목록
def compile_grid(grid: dict) -> list[Instruction]:
    """격자 하나를 명령 목록으로. 선으로 이어지지 않은 덩어리는 따로따로의 회로가 된다. 못 바꾸면 ConvertError."""
    cols, rows = int(grid["cols"]), grid["rows"]
    nrows = len(rows)
    parent: dict = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    SRC = ("S",)
    pt = lambda x, y: SRC if x == 0 else (x, y)      # 왼쪽 모선은 모든 줄이 한 점
    for x, y in grid.get("v", []):
        if 0 <= y < nrows - 1 and 0 < x <= cols:
            union(pt(x, y), pt(x, y + 1))
    raw_edges = []
    for y, row in enumerate(rows):
        cells = list(row["cells"]) + [None] * (cols - len(row["cells"]))
        for x in range(cols):
            c = cells[x]
            if not c:
                continue
            if c["t"] == "h":
                union(pt(x, y), pt(x + 1, y))
            elif c["t"] == "c":
                op = str(c["op"])
                if op in STACK_OPS:
                    raise ConvertError(f"{y + 1}줄: {op}는 래더에서 선으로 그립니다")
                args = [str(a) for a in c.get("args", [])]
                w = int(c.get("w") or _cw(Instruction(op)))
                raw_edges.append((pt(x, y), pt(x + w, y), _C(base_op(op), args, y), x))
    S = find(SRC)
    edges = []
    for a, b, c, x in raw_edges:
        u, v = find(a), find(b)
        if u == v:
            raise ConvertError(f"{c.y + 1}줄 {x + 1}칸: 접점 {' '.join([c.op] + c.args)} 양쪽이 선으로 이어져 있습니다(단락)")
        edges.append((u, v, c))
    outs: dict = {}                                   # 마디 → [(줄, 명령)]
    for y, row in enumerate(rows):
        o = row.get("out")
        if o:
            outs.setdefault(find(pt(cols, y)), []).append((y, _ins(str(o["op"]), [str(a) for a in o.get("args", [])])))
    if not edges and not outs:
        return []

    succ: dict = {}
    pred: dict = {}
    for u, v, c in edges:
        succ.setdefault(u, []).append(v)
        pred.setdefault(v, []).append(u)

    def closure(starts, nxt):
        seen, todo = set(starts), list(starts)
        while todo:
            for m in nxt.get(todo.pop(), []):
                if m not in seen:
                    seen.add(m)
                    todo.append(m)
        return seen

    from_s = closure([S], succ)
    to_out = closure(list(outs), pred)
    for n, lst in outs.items():
        if n not in from_s:
            y, ins = lst[0]
            raise ConvertError(f"{y + 1}줄: 출력 {ins} 이(가) 왼쪽 모선과 이어져 있지 않습니다 — 선(F9)을 이으세요")
    for u, v, c in edges:
        if u not in from_s or v not in to_out:
            why = "왼쪽과 이어져 있지 않습니다" if u not in from_s else "출력(코일)까지 이어져 있지 않습니다"
            raise ConvertError(f"{c.y + 1}줄: 접점 {' '.join([c.op] + c.args)} 이(가) {why}")
    nodes = from_s & to_out | {S}

    # 위상 순서 (돌아오는 길이 있으면 못 바꿈)
    indeg = {n: 0 for n in nodes}
    for u, v, c in edges:
        indeg[v] += 1
    order, todo = [], [n for n in nodes if indeg[n] == 0]
    while todo:
        n = todo.pop()
        order.append(n)
        for u, v, c in edges:
            if u == n:
                indeg[v] -= 1
                if indeg[v] == 0:
                    todo.append(v)
    if len(order) != len(nodes):
        raise ConvertError("선이 되돌아가는 회로는 변환할 수 없습니다 — 세로선을 확인하세요")
    # 지배 마디
    dom = {S: {S}}
    for n in order:
        if n == S:
            continue
        ps = [dom[p] for p in set(pred.get(n, []))]
        dom[n] = set.intersection(*ps) | {n} if ps else {n}
    idom = {n: max(dom[n] - {n}, key=lambda d: len(dom[d])) for n in nodes if n != S}
    kids: dict = {}
    for n, d in idom.items():
        kids.setdefault(d, []).append(n)

    top_cache: dict = {}

    def top(n):                                       # 그 마디 아래 출력 중 가장 윗줄
        if n not in top_cache:
            ys = [y for y, _ in outs.get(n, [])] + [top(k) for k in kids.get(n, [])]
            top_cache[n] = min(ys) if ys else 10 ** 9
        return top_cache[n]

    def expr(d, c):
        """d에서 c까지의 길을 직렬·병렬 식으로"""
        fwd = closure([d], succ)
        back = closure([c], pred)
        es = [[u, v, e] for u, v, e in edges if u in fwd and v in back and u in back and v in fwd]
        while True:
            changed = False
            seen: dict = {}
            for e in es:                              # 병렬
                k = (e[0], e[1])
                if k in seen:
                    a = seen[k]
                    items = (a[2].items if isinstance(a[2], _P) else [a[2]]) + (e[2].items if isinstance(e[2], _P) else [e[2]])
                    a[2] = _P(items)
                    es.remove(e)
                    changed = True
                    break
                seen[k] = e
            if changed:
                continue
            for n in {e[1] for e in es} - {c, d}:     # 직렬
                ins_ = [e for e in es if e[1] == n]
                outs_ = [e for e in es if e[0] == n]
                if len(ins_) == 1 and len(outs_) == 1:
                    a, b = ins_[0], outs_[0]
                    items = (a[2].items if isinstance(a[2], _S) else [a[2]]) + (b[2].items if isinstance(b[2], _S) else [b[2]])
                    a[1], a[2] = b[1], _S(items)
                    es.remove(b)
                    changed = True
                    break
            if not changed:
                break
        if len(es) != 1 or es[0][0] != d or es[0][1] != c:
            y = min(e[2].y for e in es) if es else 0
            raise ConvertError(f"{y + 1}줄 근처: 직렬·병렬로 풀 수 없는 회로입니다 — 선을 확인하세요")
        return es[0][2]

    result: list[Instruction] = []

    def node(d, at_source):
        items = [(y, "out", ins) for y, ins in outs.get(d, [])] + [(top(k), "grp", k) for k in kids.get(d, []) if top(k) < 10 ** 9]
        items.sort(key=lambda t: (t[0], t[1] == "grp"))
        pushed = dirty = False
        for n, (y, what, val) in enumerate(items):
            later = n + 1 < len(items)
            again = any(w == "grp" and m + 1 < len(items) for m, (_, w, _) in enumerate(items) if m >= n)
            if not at_source:
                if dirty:
                    result.append(_ins("MRD" if again else "MPP", []))
                    pushed, dirty = again, False
                if what == "grp" and later and not pushed:
                    result.append(_ins("MPS", []))
                    pushed = True
            if what == "out":
                result.append(val)
                continue
            e = expr(d, val)
            if at_source:
                if _first_contact(e).op in INLINE_OPS:
                    raise ConvertError(f"{e.y + 1}줄: {_first_contact(e).op}는 회로 맨 앞에 둘 수 없습니다")
                _emit_first(e, result)
            else:
                _emit_and(e, result)
            node(val, False)
            dirty = True

    node(S, True)
    return result


def compile_segments(segments: list, instrs: list[Instruction]) -> tuple[list[Instruction], list[int]]:
    """화면이 보낸 문서(블록 목록)를 명령 목록으로.
    블록 = {"keep": [a, b]}(안 고친 회로 — 지금 명령 그대로) | {"il": "글"}(명령 줄 그대로) | {"grid": 격자}.
    돌려주는 것: (명령 목록, 블록마다 첫 명령 위치). 못 바꾸면 ConvertError(.seg = 블록 번호)."""
    from .ilcsv import parse_il_text
    out: list[Instruction] = []
    firsts: list[int] = []
    for n, seg in enumerate(segments):
        firsts.append(len(out))
        try:
            if "keep" in seg:
                a, b = seg["keep"]
                if not (0 <= a <= b <= len(instrs)):
                    raise ConvertError("프로그램이 바뀌었습니다 — 화면을 다시 읽으세요")
                out += instrs[a:b]
            elif "il" in seg:
                out += parse_il_text(str(seg["il"]))
            else:
                out += compile_grid(seg["grid"])
        except ConvertError as e:
            e.seg = n
            raise
    return out, firsts
