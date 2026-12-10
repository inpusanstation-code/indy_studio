"""래더 → pymodbus 파이썬 코드 (사용자: "레더 보기 옆에 pymodbus에서 작성된 코드도 동시에 볼 수 있도록").

지금 연 래더와 **똑같이 동작하는** 독립 실행 파일을 만든다: Factory IO(Modbus TCP 서버)에 pymodbus로 붙어
센서를 읽고 → scan()(래더 한 회로 = 코드 한 덩어리) → 출력을 쓴다. 앱의 시뮬레이터(plc.py)와 같은 규칙으로 옮긴다:
- 접점은 명령 순서대로 읽는다 — 출력 앞에서 조건을 변수(c1, c2 …)에 담고, 펄스 접점(LDP·MEP …)은 그 자리에서 바로 계산해 담는다
  (파이썬 `and`/`or`의 단락 평가 때문에 펄스의 이전 값이 안 바뀌는 일이 없게).
- 펄스·카운터의 이전 값은 명령 번호로 기억한다(시뮬레이터와 같은 열쇠). 타이머는 100 ms(OUTH 10 ms), 적산 타이머 ST는 꺼져도 값 유지.
- 옮기지 못하는 명령(흐름 제어·특수 모듈·인덱스 Z …)은 주석으로 남기고 목록(`unsupported`)으로 알린다.
tests/test_pycode.py가 예제 파일마다 시뮬레이터와 생성 코드를 같은 입력으로 돌려 결과가 같은지 본다.
"""
from __future__ import annotations

import re

from .ladder import build_ladder, kind, step_numbers
from .plc import HANDLERS, TC_BIT, TC_WORD, dev_name, parse_operand

CMP_RE = re.compile(r"^(LD|AND|OR)(D?)(=|<>|>=|<=|>|<)$")
PY_CMP = {"=": "==", "<>": "!=", ">": ">", "<": "<", ">=": ">=", "<=": "<="}
EDGE_RE = re.compile(r"^(LD|AND|OR)(P|F|PI|FI)$")
SUPPORTED = {"OUT", "OUTH", "SET", "RST", "PLS", "PLF", "FF", "MOV", "INC", "DEC", "+", "-", "ADD", "SUB", "*", "MUL", "/", "DIV",
             "FMOV", "BMOV", "BKRST"}


class Unsupported(Exception):
    pass


# ---------------------------------------------------------------- 피연산자 → 파이썬 식
def _ref(text):
    r = parse_operand(text)
    if r[0] in ("bit", "word", "tc", "digit", "bitw") and r[-1] is not None:
        raise Unsupported(f"인덱스 수식(Z)은 옮기지 않음: {text}")
    return r


def bit_expr(text):
    r = _ref(text)
    if r[0] == "bit":
        return f'b("{dev_name(r[1], r[2])}")'
    if r[0] == "tc":
        return f'b("{TC_BIT[r[1]]}{r[2]}")'
    if r[0] == "bitw":
        return f'bitof(w("{dev_name(r[1], r[2])}"), {r[3]})'
    if r[0] == "word":
        return f'w("{dev_name(r[1], r[2])}") != 0'
    if r[0] == "k":
        return "True" if r[1] else "False"
    raise Unsupported(f"비트로 읽을 수 없음: {text}")


def word_expr(text):
    r = _ref(text)
    if r[0] == "k":
        v = r[1] & 0xFFFF
        return str(v - 0x10000 if v & 0x8000 else v)
    if r[0] == "e":
        return str(round(r[1]))
    if r[0] == "word":
        return f'w("{dev_name(r[1], r[2])}")'
    if r[0] == "tc":
        return f'w("{TC_WORD[r[1]]}{r[2]}")'
    if r[0] == "digit":
        return f'kget("{r[2]}", {r[3]}, {r[1]})'
    if r[0] in ("bit",):
        return f"int({bit_expr(text)})"
    if r[0] == "bitw":
        return f"int({bit_expr(text)})"
    raise Unsupported(f"값으로 읽을 수 없음: {text}")


def dword_expr(text):
    r = _ref(text)
    if r[0] == "k":
        return str(r[1])
    if r[0] == "word":
        return f'dw("{r[1]}", {r[2]})'
    raise Unsupported(f"32비트 값으로 읽지 않음: {text}")


def put_word(text, expr):
    r = _ref(text)
    if r[0] == "word":
        return f'W["{dev_name(r[1], r[2])}"] = s16({expr})'
    if r[0] == "tc":
        return f'W["{TC_WORD[r[1]]}{r[2]}"] = s16({expr})'
    if r[0] == "digit":
        return f'kput("{r[2]}", {r[3]}, {r[1]}, {expr})'
    if r[0] == "bit":
        return f'B["{dev_name(r[1], r[2])}"] = bool(int({expr}) & 1)'
    raise Unsupported(f"값을 쓸 수 없음: {text}")


def nth(text, k):
    """연속 장치의 k번째 이름 (D10, 2 → D12)"""
    r = _ref(text)
    if r[0] in ("word", "bit"):
        return dev_name(r[1], r[2] + k)
    if r[0] == "tc":
        return f"{r[1]}{r[2] + k}"
    raise Unsupported(f"연속 장치로 쓰지 않음: {text}")


def _count(text):
    r = _ref(text)
    if r[0] != "k":
        raise Unsupported(f"개수는 상수만 옮김: {text}")
    return r[1]


# ---------------------------------------------------------------- 명령 → 문장
def contact_term(i, ins, emit):
    """접점 하나 → 식. 펄스 접점은 그 자리에서 계산해 변수에 담는다"""
    op, a = ins.op, [o.text for o in ins.operands]
    m = CMP_RE.match(op)
    if m:
        rd = dword_expr if m.group(2) else word_expr
        return f"{rd(a[0])} {PY_CMP[m.group(3)]} {rd(a[1])}"
    if op in ("LD", "AND", "OR"):
        return bit_expr(a[0])
    if op in ("LDI", "ANI", "ORI"):
        return f"not {bit_expr(a[0])}"
    m = EDGE_RE.match(op)
    if m:
        s = m.group(2)
        fn = "rise" if s[0] == "P" else "fall"
        name = f"e{i}"
        emit(f"{name} = {'not ' if s.endswith('I') else ''}{fn}({i}, {bit_expr(a[0])})", i)
        return name
    raise Unsupported(f"옮기지 않는 접점: {op}")


def _and(x, y):
    w = lambda e: f"({e})" if " or " in e else e
    return f"{w(x)} and {w(y)}"


def _or(x, y):
    return f"{x} or {y}"


def output_lines(i, ins, c):
    """출력 명령 → 문장들 (c = 조건을 담은 변수 이름)"""
    op, a = ins.op, [o.text for o in ins.operands]
    if op in ("OUT", "OUTH"):
        r = _ref(a[0])
        if r[0] == "tc":
            k = word_expr(a[1]) if len(a) > 1 else "0"
            if r[1] == "C":
                return [f'counter({i}, {r[2]}, {c}, {k})']
            return [f'timer("{r[1]}", {r[2]}, {c}, {k}, {10 if op == "OUTH" else 100})']
        if r[0] == "bit":
            return [f'B["{dev_name(r[1], r[2])}"] = {c}']
        if r[0] == "bitw":
            return [f'setbit("{dev_name(r[1], r[2])}", {r[3]}, {c})']
        raise Unsupported(f"OUT으로 쓰지 않음: {a[0]}")
    if op in ("PLS", "PLF"):
        return [f'B["{nth(a[0], 0)}"] = {"rise" if op == "PLS" else "fall"}({i}, {c})']
    if op == "FF":
        n = nth(a[0], 0)
        return [f"if rise({i}, {c}):", f'    B["{n}"] = not b("{n}")']
    base, pulse = op, False
    if base not in SUPPORTED and base.endswith("P") and base[:-1] in SUPPORTED:
        base, pulse = base[:-1], True
    if base not in SUPPORTED or base in ("OUT", "OUTH", "PLS", "PLF", "FF"):
        raise Unsupported(f"옮기지 않는 명령: {op}")
    head = f"if rise({i}, {c}):" if pulse else f"if {c}:"
    body = _body(base, a)
    return [head] + ["    " + s for s in body]


def _body(op, a):
    if op == "SET":
        r = _ref(a[0])
        if r[0] == "tc":
            return [f'B["{TC_BIT[r[1]]}{r[2]}"] = True']
        if r[0] == "bitw":
            return [f'setbit("{dev_name(r[1], r[2])}", {r[3]}, True)']
        return [f'B["{nth(a[0], 0)}"] = True']
    if op == "RST":
        r = _ref(a[0])
        if r[0] == "tc":
            return [f'rst_tc("{r[1]}", {r[2]})']
        if r[0] in ("word", "digit"):
            return [put_word(a[0], "0")]
        if r[0] == "bitw":
            return [f'setbit("{dev_name(r[1], r[2])}", {r[3]}, False)']
        return [f'B["{nth(a[0], 0)}"] = False']
    if op == "MOV":
        return [put_word(a[1], word_expr(a[0]))]
    if op in ("INC", "DEC"):
        return [put_word(a[0], f"{word_expr(a[0])} {'+' if op == 'INC' else '-'} 1")]
    if op in ("+", "-", "ADD", "SUB"):
        sign = "+" if op in ("+", "ADD") else "-"
        x, y, d = (a[1], a[0], a[1]) if len(a) == 2 else (a[0], a[1], a[2])
        return [put_word(d, f"{word_expr(x)} {sign} {word_expr(y)}")]
    if op in ("*", "MUL"):
        x, y, d = (a[1], a[0], a[1]) if len(a) == 2 else (a[0], a[1], a[2])
        r = _ref(d)
        if r[0] != "word":
            raise Unsupported(f"곱의 저장은 워드 장치만 옮김: {d}")
        return [f'put_dw("{r[1]}", {r[2]}, {word_expr(x)} * {word_expr(y)})']
    if op in ("/", "DIV"):
        x, y, d = (a[1], a[0], a[1]) if len(a) == 2 else (a[0], a[1], a[2])
        return [f"q, r = divmod_plc({word_expr(x)}, {word_expr(y)})", put_word(d, "q"), put_word(nth(d, 1), "r")]
    if op == "FMOV":
        n = _count(a[2])
        return [put_word(nth(a[1], k), word_expr(a[0])) for k in range(n)] if n <= 4 else \
               [f"v = {word_expr(a[0])}", f"for k in range({n}):", f'    W[nth("{nth(a[1], 0)}", k)] = s16(v)']
    if op == "BMOV":
        n = _count(a[2])
        return [f"vals = [w(nth(\"{nth(a[0], 0)}\", k)) for k in range({n})]", f"for k, v in enumerate(vals):",
                f'    W[nth("{nth(a[1], 0)}", k)] = s16(v)']
    if op == "BKRST":
        n, r = _count(a[1]), _ref(a[0])
        if r[0] == "tc":
            return [f"for k in range({n}):", f'    rst_tc("{r[1]}", {r[2]} + k)']
        if r[0] == "bit":
            return [f"for k in range({n}):", f'    B[nth("{dev_name(r[1], r[2])}", k)] = False']
        return [f"for k in range({n}):", f'    W[nth("{dev_name(r[1], r[2])}", k)] = 0']
    raise Unsupported(f"옮기지 않는 명령: {op}")


# ---------------------------------------------------------------- 전체 파일
HEADER = '''#!/usr/bin/env python3
"""{title} — GXW Ladder가 래더({program}, {steps}스텝)를 옮긴 pymodbus 코드.

래더 한 회로 = scan() 안의 한 덩어리 (주석의 '스텝 N' = GX Works2 스텝 번호).
앱의 시뮬레이터와 같은 규칙: 접점은 명령 순서대로 읽고, 펄스(LDP·PLS·…P 명령)는 명령마다 이전 값을 기억,
타이머 100 ms 단위(OUTH 10 ms), 적산 타이머 ST는 꺼져도 값 유지.

실행:  pip install pymodbus   →   python {file}
Factory IO: FILE > DRIVERS > Modbus TCP/IP Server → 아래 HOST·PORT와 같게 → CONNECT, 그다음 RUN.
"""
import inspect
import time

HOST, PORT, UNIT = "{host}", {port}, {unit}
SCAN_S = {scan_s}                      # 스캔 주기(초)

# ---------------------------------------------------------------- I/O 매핑 (Factory IO 주소 ↔ PLC 장치)
{io}

# ---------------------------------------------------------------- 장치 메모리
B = {{}}                                 # 비트: X Y M L … · 타이머 접점 TS · 카운터 접점 CS
W = {{}}                                 # 워드: D … · 타이머 현재값 TN · 카운터 현재값 CN
HEX = ("X", "Y", "B", "W", "SB", "SW")  # 번호가 16진인 장치
_prev, _tacc = {{}}, {{}}
DT = 0.0                               # 이번 스캔의 시간(ms)


def b(d):
    return B.get(d, False)


def w(d):
    return W.get(d, 0)


def s16(v):
    v = int(v) & 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _split(d):
    for p in ("SB", "SW", "SM", "SD", "ZR", "TS", "TN", "CS", "CN", "SS", "SN"):
        if d.startswith(p):
            return p, d[len(p):]
    return d[0], d[1:]


def nth(d, k):
    """연속 장치의 k번째 (D10, 2 → D12 · X0, 10 → XA)"""
    p, n = _split(d)
    return f"{{p}}{{int(n, 16) + k:X}}" if p in HEX else f"{{p}}{{int(n) + k}}"


def kget(dev, start, digits):
    """자리 지정(K4M0 = M0~M15를 16비트 값으로)"""
    v = sum(1 << j for j in range(digits * 4) if B.get(nth(f"{{dev}}{{start:X}}" if dev in HEX else f"{{dev}}{{start}}", j), False))
    return s16(v) if digits >= 4 else v


def kput(dev, start, digits, v):
    first = f"{{dev}}{{start:X}}" if dev in HEX else f"{{dev}}{{start}}"
    for j in range(digits * 4):
        B[nth(first, j)] = bool((int(v) >> j) & 1)


def dw(dev, n):
    lo, hi = W.get(f"{{dev}}{{n}}", 0) & 0xFFFF, W.get(f"{{dev}}{{n + 1}}", 0) & 0xFFFF
    v = (hi << 16) | lo
    return v - 0x100000000 if v & 0x80000000 else v


def put_dw(dev, n, v):
    v = int(v) & 0xFFFFFFFF
    W[f"{{dev}}{{n}}"], W[f"{{dev}}{{n + 1}}"] = s16(v & 0xFFFF), s16(v >> 16)


def bitof(v, n):
    return bool((v >> n) & 1)


def setbit(d, n, on):
    v = W.get(d, 0) & 0xFFFF
    W[d] = s16((v | (1 << n)) if on else (v & ~(1 << n)))


def divmod_plc(a, b):
    q = abs(a) // abs(b)
    q = q if (a >= 0) == (b >= 0) else -q
    return q, a - q * b


def rise(key, v):
    """펄스: 이번에 막 켜졌나 (key = 명령 번호)"""
    p = _prev.get(key, False)
    _prev[key] = v
    return v and not p


def fall(key, v):
    p = _prev.get(key, False)
    _prev[key] = v
    return p and not v


def timer(kind, n, on, k, base_ms):
    """T(보통)·ST(적산) 타이머: 켜져 있는 동안 base_ms마다 1씩, k에 닿으면 접점 ON"""
    bit, word = ("TS", "TN") if kind == "T" else ("SS", "SN")
    if not on:
        if kind == "T":
            _tacc[f"T{{n}}"], W[f"TN{{n}}"], B[f"TS{{n}}"] = 0.0, 0, False
        return
    a = _tacc.get(f"{{kind}}{{n}}", W.get(f"{{word}}{{n}}", 0) * base_ms) + DT
    _tacc[f"{{kind}}{{n}}"] = a
    cur = min(int(a // base_ms), max(k, 0))
    W[f"{{word}}{{n}}"], B[f"{{bit}}{{n}}"] = s16(cur), cur >= k


def counter(key, n, on, k):
    cur = W.get(f"CN{{n}}", 0)
    if rise(key, on) and cur < k:
        cur += 1
    W[f"CN{{n}}"], B[f"CS{{n}}"] = cur, cur >= k


def rst_tc(kind, n):
    bit, word = {{"T": ("TS", "TN"), "ST": ("SS", "SN"), "C": ("CS", "CN")}}[kind]
    B[f"{{bit}}{{n}}"], W[f"{{word}}{{n}}"] = False, 0
    _tacc.pop(f"{{kind}}{{n}}", None)


_scans, _sim_ms = 0, 0.0


def specials():
    """특수 릴레이: SM400 항상 ON, SM402 첫 스캔만 ON, SM409~SM413 클록"""
    global _sim_ms
    _sim_ms += DT
    t = _sim_ms
    B["SM400"], B["SM401"] = True, False
    B["SM402"], B["SM403"] = _scans == 0, _scans != 0
    B["SM409"], B["SM410"], B["SM411"] = int(t // 5) % 2 == 1, int(t // 50) % 2 == 1, int(t // 100) % 2 == 1
    B["SM412"], B["SM413"] = int(t // 500) % 2 == 1, int(t // 1000) % 2 == 1


# ================================================================ 래더
def scan(dt_ms):
    """래더를 처음부터 끝까지 한 번 (dt_ms = 지난 스캔부터 흐른 시간)"""
    global DT, _scans
    DT = dt_ms
    specials()
'''

FOOTER = '''
    _scans += 1


# ================================================================ Factory IO와 주고받기 (pymodbus)
def _span(table):
    return max(table.values()) + 1 if table else 0


def main():
    from pymodbus.client import ModbusTcpClient
    client = ModbusTcpClient(HOST, port=PORT, timeout=2)
    if not client.connect():
        raise SystemExit(f"Factory IO({{HOST}}:{{PORT}})에 붙지 못했습니다 — DRIVERS에서 Modbus TCP/IP Server를 고르고 CONNECT 했는지 보세요")
    kw = "device_id" if "device_id" in inspect.signature(client.read_coils).parameters else "slave"   # pymodbus 3.10부터 이름이 바뀜
    unit = {{kw: UNIT}}
    n_di, n_ir, n_co, n_hr = _span(INPUTS), _span(INPUT_REGS), _span(OUTPUTS), _span(HOLDING_REGS)
    print(f"붙음: {{HOST}}:{{PORT}} — 센서 {{len(INPUTS)}} · 액추에이터 {{len(OUTPUTS)}} · 아날로그 {{len(INPUT_REGS)}}/{{len(HOLDING_REGS)}}  (Ctrl+C로 멈춤)")
    last = time.monotonic()
    try:
        while True:
            if n_di:                                             # 1) 센서 → X
                bits = client.read_discrete_inputs(0, count=n_di, **unit).bits
                for dev, addr in INPUTS.items():
                    B[dev] = bool(bits[addr])
            if n_ir:
                regs = client.read_input_registers(0, count=n_ir, **unit).registers
                for dev, addr in INPUT_REGS.items():
                    W[dev] = s16(regs[addr])
            now = time.monotonic()                               # 2) 래더 한 번
            scan((now - last) * 1000.0)
            last = now
            if n_co:                                             # 3) Y → 액추에이터
                out = [False] * n_co
                for dev, addr in OUTPUTS.items():
                    out[addr] = b(dev)
                client.write_coils(0, out, **unit)
            if n_hr:
                regs = [0] * n_hr
                for dev, addr in HOLDING_REGS.items():
                    regs[addr] = w(dev) & 0xFFFF
                client.write_registers(0, regs, **unit)
            time.sleep(SCAN_S)
    except KeyboardInterrupt:
        pass
    finally:
        if n_co:
            client.write_coils(0, [False] * n_co, **unit)        # 끝낼 때 출력을 모두 끈다
        client.close()


if __name__ == "__main__":
    main()
'''


def _io(mapping):
    names = mapping.get("names") or {}
    out = []
    for var, table, what in (("INPUTS", "inputs", "Discrete Input(센서) → 비트"), ("OUTPUTS", "outputs", "비트 → Coil(액추에이터)"),
                             ("INPUT_REGS", "input_registers", "Input Register(아날로그 센서) → 워드"),
                             ("HOLDING_REGS", "holding_registers", "워드 → Holding Register(아날로그 출력)")):
        rows = sorted((mapping.get(table) or {}).items(), key=lambda kv: kv[1])
        if not rows:
            out.append(f"{var} = {{}}                         # {what}")
            continue
        out.append(f"{var} = {{                          # {what}")
        for dev, addr in rows:
            nm = names.get(dev, "")
            out.append(f'    "{dev}": {addr},' + (f"   # {nm}" if nm else ""))
        out.append("}")
    return "\n".join(out)


def generate(ins, cpu="", mapping=None, title="래더", program="MAIN", host="127.0.0.1", port=502, unit=1, scan_ms=20, file="ladder_pymodbus.py"):
    """→ {"code", "rungs": [{first, end, step, line0, line1}], "lines": {줄번호: 명령 번호}, "unsupported": [{step, ins, why}]}
    줄 번호는 1부터. rungs의 first·end = 명령 번호 범위, line0~line1 = 그 회로의 코드 줄."""
    mapping = mapping or {}
    steps = step_numbers(ins, cpu)
    head = HEADER.format(title=title, program=program, steps=steps[-1] if steps else 0, file=file, host=host, port=port, unit=unit,
                         scan_s=round(scan_ms / 1000, 3), io=_io(mapping))
    lines: list[str] = head.rstrip("\n").split("\n")
    line_ins: dict[int, int] = {}
    rungs_out, unsupported = [], []
    names = mapping.get("names") or {}
    rungs = build_ladder(ins)
    spans = [(r.first, rungs[k + 1].first if k + 1 < len(rungs) else len(ins)) for k, r in enumerate(rungs)]
    tmp = [0]

    pending = None                                           # 설명문만 있는 회로 → 다음 회로의 머리말로 (GX Works2처럼 회로 번호 = 설명문의 스텝)
    for a, b_ in spans:
        if all(kind(ins[i].op) == "note" for i in range(a, b_)):
            txt = " ".join((ins[i].operands[0].text if ins[i].operands else "").strip('"') for i in range(a, b_))
            pending = (a, f"{pending[1]} {txt}".strip() if pending else txt)
            continue
        first, title_txt = (pending[0], pending[1]) if pending else (a, "")
        pending = None
        line0 = len(lines) + 1
        body: list[tuple[str, int | None]] = []
        cur, stack, mps = None, [], []

        def emit(text, i=None):
            body.append((text, i))

        def cond_var(i):
            nonlocal cur
            if cur is None:
                cur = "False"
            if not re.fullmatch(r"[a-z]\d+|True|False", cur):
                tmp[0] += 1
                name = f"c{tmp[0]}"
                emit(f"{name} = {cur}", i)
                cur = name
            return cur

        for i in range(a, b_):
            x = ins[i]
            k = kind(x.op)
            try:
                if k == "note":
                    t = (x.operands[0].text if x.operands else "").strip('"')
                    title_txt = f"{title_txt} {t}".strip()
                elif k == "label":
                    raise Unsupported("포인터(라벨)·점프는 옮기지 않음")
                elif k == "end":
                    emit("# END", i)
                elif k == "load":                           # 회로 안의 LD는 늘 앞 값을 쌓는다(MPP 뒤 LD…ANB 갈래도) — 회로 경계는 build_ladder가 정한다
                    if cur is not None:
                        stack.append(cur)
                    cur = contact_term(i, x, emit)
                elif k == "and":
                    cur = _and(cur or "False", contact_term(i, x, emit))
                elif k == "or":
                    cur = _or(cur or "False", contact_term(i, x, emit))
                elif k == "anb":
                    cur = _and(stack.pop(), cur)
                elif k == "orb":
                    cur = _or(stack.pop(), cur)
                elif k == "mps":
                    mps.append(cond_var(i))
                elif k == "mrd":
                    cur = mps[-1]
                elif k == "mpp":
                    cur = mps.pop()
                elif k == "inline":
                    if x.op == "INV":
                        cur = f"not ({cur})"
                    elif x.op in ("MEP", "MEF"):
                        tmp[0] += 1
                        name = f"e{i}"
                        emit(f"{name} = {'rise' if x.op == 'MEP' else 'fall'}({i}, {cur})", i)
                        cur = name
                    else:
                        raise Unsupported(f"옮기지 않는 명령: {x.op}")
                else:
                    if x.op not in HANDLERS and x.op not in ("OUT", "OUTH", "PLS", "PLF", "FF") and not (x.op.endswith("P") and x.op[:-1] in HANDLERS):
                        raise Unsupported(f"옮기지 않는 명령: {x.op}")
                    output_lines(i, x, "C")                  # 먼저 옮길 수 있는지 본다(조건 변수를 만들기 전에)
                    c = cond_var(i)
                    dev_note = ", ".join(f"{o.text}={names[o.text]}" for o in x.operands if o.text in names)
                    for n, s in enumerate(output_lines(i, x, c)):
                        emit(s + (f"   # {x}" + (f" ({dev_note})" if dev_note else "") if n == 0 else ""), i)
            except (Unsupported, IndexError, ValueError) as e:
                why = str(e) if isinstance(e, Unsupported) else f"옮기지 못함({type(e).__name__})"
                unsupported.append({"step": steps[i], "ins": str(x), "why": why})
                emit(f"# ⚠ 옮기지 못함: {x}  — {why}", i)

        il = " · ".join(str(ins[i]) for i in range(a, b_) if kind(ins[i].op) != "note")
        lines.append("")
        lines.append(f"    # ── 스텝 {steps[first]}" + (f" · {title_txt}" if title_txt else "") + " " + "─" * max(4, 60 - len(title_txt)))
        if il:
            lines.append(f"    # {il}")
        for text, i in body:
            lines.append("    " + text)
            if i is not None:
                line_ins[len(lines)] = i
        if not body:
            lines.append("    pass" if il else "    # (설명문)")
        rungs_out.append({"first": first, "end": b_, "step": steps[first], "line0": line0 + 1, "line1": len(lines)})

    lines += FOOTER.format().rstrip("\n").split("\n")
    return {"code": "\n".join(lines) + "\n", "rungs": rungs_out, "lines": line_ins, "unsupported": unsupported}
