"""Decoder for MELSEC intermediate code stored in GX Works2 *.Program.pou streams.

Every record is framed by its own length byte at both ends::

    [n] payload ... [n]          (n = total record length, payload = n-2 bytes)

A record whose first payload byte is a known device code is an operand
(device codes match the MC-protocol binary codes: 0x9C = X, 0x90 = M, 0xA8 = D ...),
the remaining payload bytes are the device number (little endian).
Any other record is an instruction; operands follow it until the next instruction.

Only opcodes that were verified against real project files are in OPCODES.
Unknown opcodes are kept as ``?xx-yy`` so nothing is silently dropped; you can
teach the decoder new ones with an ``opcodes.json`` file (see load_opcode_file).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# device code -> (name, number base)
DEVICES: dict[int, tuple[str, int]] = {
    0x9C: ("X", 16), 0x9D: ("Y", 16), 0x90: ("M", 10), 0x91: ("SM", 10),
    0x92: ("L", 10), 0x93: ("F", 10), 0x94: ("V", 10), 0xA0: ("B", 16),
    0xA1: ("SB", 16), 0xA8: ("D", 10), 0xA9: ("SD", 10), 0xB4: ("W", 16),
    0xB5: ("SW", 16), 0xAF: ("R", 10), 0xB0: ("ZR", 10), 0xCC: ("Z", 10),
    0xC0: ("TC", 10), 0xC1: ("TS", 10),
    # C2·C5·C8: 중간 코드에서는 타이머·카운터 '그 자체'(접점·코일·RST 모두 이 코드 — factoryIO5.gxw, Q02).
    # MC 프로토콜에서는 현재값(TN·CN·STN)이지만 여기서 TN으로 읽으면 타이머 접점이 세기 시작하자마자 켜진다.
    0xC2: ("T", 10), 0xC3: ("CC", 10), 0xC4: ("CS", 10), 0xC5: ("C", 10),
    0xC6: ("SC", 10), 0xC7: ("SS", 10), 0xC8: ("ST", 10),
    # 포인터·네스팅 (3차 학습용 파일 examples/train_Q03UDV_3.gxw): CJ P1 = 4d-02-00 + d0-01, MC N0 M301 = 2c-02 + d2-00 + M301
    0xD0: ("P", 10), 0xD2: ("N", 10),
}
LABEL = 0x3C            # 포인터 라벨: [3c] 다음 레코드가 포인터(d0-nn) → 명령 "P1" (1스텝)
CONST_K = 0xE8
CONST_K32 = 0xE9        # 32비트 명령의 상수(LDD= D0 K1, DMOV K1 D2 — Q02 학습용 파일로 확인). 글자로는 똑같이 K

STATEMENT = 0x80        # 회로 설명문(GX Works2의 초록 글): [80][스텝 수][CP949 글자…]
#   둘째 바이트는 '종류'가 아니라 그 설명문이 차지하는 스텝 수였다 — factoryIO5.gxw의 설명문 여섯 개가 모두 2 + ⌈글자 바이트 수 / 2⌉
#   (" 스토퍼" 7바이트 → 06, "첫번째 비전" 11 → 08, " 세번째 비전" 12 → 08, " 종료 및 리셋" 13 → 09). 인쇄물의 회로 번호와도 맞는다.


def note_text(ins: "Instruction") -> str:
    """NOTE 명령의 글 (따옴표·앞뒤 공백 없이, CP949로 쓸 수 있는 글자만 — 파일에 쓰이고 다시 읽히는 그대로)"""
    t = ins.operands[0].text if ins.operands else ""
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        t = t[1:-1]
    return t.strip().encode("cp949", "replace").decode("cp949").strip()


def note_record(ins: "Instruction") -> bytes:
    body = note_text(ins).encode("cp949", "replace")
    return bytes([STATEMENT, 2 + (len(body) + 1) // 2]) + body

# payload hex -> mnemonic. 확인된 것만.
#  - Q03UDV(mqttrobotplc.gxw): 00 25-02 40-03-00-11 4c-02-00 34-02
#  - Q02/Q02H(factoryIO5.gxw): 사용자가 보낸 같은 파일의 GX Works2 화면과 한 줄씩 맞춤
#    (50스텝 [= D4 K4]·T3 b접점→SET M3·INCP D11, 65스텝 DECP, 70스텝 OUT T3 K8, 80스텝 MPS/MPP·RST, 코일 OUT)
OPCODES: dict[str, str] = {
    "00": "LD",
    "25-02": "PLS",          # 예전에는 OUT으로 잘못 넣었다 — Q02·Q03UDV 학습용 파일 모두에서 PLS (OUT은 20)
    "40-03-00-11": "AND=",
    "4c-02-00": "MOV",
    "34-02": "END",
    "20": "OUT",
    "21-04": "OUT",
    "0d": "ANI",
    "23": "SET",
    "24": "RST",
    "1a": "MPS",
    "1c": "MPP",
    "40-03-00-10": "LD=",
    "4a-02-00-02": "INCP",
    "4a-02-02-02": "DECP",
    "34": "END",
    # Q02/Q02H(factoryIO5.gxw) — 사용자가 보낸 GX Works2 화면(종료 및 리셋 회로)으로 확인: [+ D1 D2 D3] [RST T1] [BKRST M1 K50] [FMOV K0 D1 K20]
    "49-04-01": "+",
    "24-04": "RST",          # 타이머 리셋 (비트는 24) — OUT 20 / OUT 타이머 21-04와 같은 짝
    "52-03-04": "BKRST",
    "4c-04-07": "FMOV",
    "01": "LDI",             # 사용자가 보낸 다른 파일의 GX Works2 인쇄물: 8스텝 X5 b접점(회로 첫 접점) — LD(00) 바로 다음 코드
    "06": "OR",              # 0스텝: X0과 병렬인 M0 a접점(자기유지) — GX Works2 화면으로 확인
}
FAMILY_OPCODES: dict[str, dict[str, str]] = {}     # CPU 계열 → {코드: 명령} — 전체 표(OPCODES)보다 먼저 본다
FAMILY_SIGS: dict[str, dict[str, str]] = {}        # CPU 계열 → {"명령/피연산자 수": 그 코드를 본 피연산자 모양} (모두 보통이면 없음)
END_CODES = {bytes.fromhex("3402"), bytes.fromhex("34")}


LAST_FORMS: dict[str, str] = {}            # 마지막 learn_from_listing이 본 형태(저장은 호출한 쪽이)

# 쓰기(인코딩)용: CPU 계열 → {(명령/피연산자 수): 코드}. CPU 계열마다 코드가 다르다(OUT: Q03UDV 25-02, Q02 20).
# "*" = 계열을 모르는 것(사용자가 가르친 것 중 계열 정보가 없는 것).
FAMILY_FORMS: dict[str, dict[str, str]] = {
    "Q03UDV": {},                              # 아래 _load_tables()가 채운다
    "Q02/Q02H": {"LD/1": "00", "OUT/1": "20", "OUT/2": "21-04", "ANI/1": "0d", "SET/1": "23", "RST/1": "24",
                 "MPS/0": "1a", "MPP/0": "1c", "LD=/2": "40-03-00-10", "AND=/2": "40-03-00-11",
                 "INCP/1": "4a-02-00-02", "DECP/1": "4a-02-02-02", "END/0": "34",
                 "OR/1": "06", "+/3": "49-04-01", "RST.T/1": "24-04", "BKRST/2": "52-03-04", "FMOV/3": "4c-04-07"},   # RST.T = 타이머를 리셋할 때
    "*": {"LDI/1": "01"},            # 인쇄물로 확인했지만 그 파일의 CPU는 모른다
}
FORMS = FAMILY_FORMS["*"]            # 예전 이름

def _load_tables() -> None:
    """학습용 파일로 만든 표들(tools/make_opcodes.py) — 계열마다 여러 개(1차 기본 · 2차 형식 · 3차 흐름 제어)"""
    from . import opcodes_q02, opcodes_q02_2, opcodes_q02_3, opcodes_q03udv, opcodes_q03udv_2, opcodes_q03udv_3
    for family, mods in (("Q02/Q02H", [opcodes_q02, opcodes_q02_3, opcodes_q02_2]), ("Q03UDV", [opcodes_q03udv, opcodes_q03udv_3, opcodes_q03udv_2])):
        for m in mods:
            FAMILY_OPCODES.setdefault(family, {}).update(m.CODES)
            for key, code in m.FORMS.items():
                if key not in FAMILY_FORMS[family]:               # 먼저 본 표의 것을 둔다 — 코드와 그 모양은 짝이다
                    FAMILY_FORMS[family][key] = code
                    if key in m.SIGS:
                        FAMILY_SIGS.setdefault(family, {})[key] = m.SIGS[key]


def common_key(code: str) -> str:
    """스텝 수 바이트(둘째 바이트)를 뺀 코드: '49-04-01' → '49-01', '02-02' → '02', '20' → '20'.
    Q02/Q02H와 Q03UDV 표는 이 키로 보면 89개 명령이 모두 같다 — 명령을 가르는 것은 나머지 바이트이고 둘째 바이트는 CPU마다 다른 스텝 수."""
    p = code.split("-")
    return p[0] if len(p) < 2 else "-".join([p[0]] + p[2:])


def common_table() -> dict[str, str]:
    """확인된 모든 표(계열 표 + 전체 표)를 공통 키로 모은 것. 표끼리 어긋나는 키는 뺀다."""
    out: dict[str, str] = {}
    clash: set[str] = set()
    for table in [*FAMILY_OPCODES.values(), OPCODES]:
        for code, op in table.items():
            k = common_key(code)
            if out.setdefault(k, op) != op:
                clash.add(k)
    return {k: v for k, v in out.items() if k not in clash}


def code_steps(code: str) -> int:
    """코드가 차지하는 스텝 수: 두 바이트 이상이면 둘째 바이트, 한 바이트면 1 (Q02 인쇄물 두 장의 스텝 번호와 모두 맞음)"""
    b = bytes.fromhex(code.replace("-", ""))
    return b[1] if len(b) >= 2 and b[1] else 1


def norm_code(code: str) -> str:
    """'?40-03-00-11' / '40 03 00 11' / '40030011' → '40-03-00-11'"""
    c = code.strip().lstrip("?").lower().replace(" ", "").replace("-", "")
    if len(c) % 2 or any(ch not in "0123456789abcdef" for ch in c):
        raise ValueError(f"잘못된 코드: {code}")
    return "-".join(c[i:i + 2] for i in range(0, len(c), 2))


def load_opcode_file(path: str | Path) -> dict[str, str]:
    """사용자가 가르친 명령 코드 표 {"hex": "MNEMONIC"}를 합친다(없으면 그냥 넘어감)."""
    p = Path(path)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    forms = data.pop("__forms__", {}) if isinstance(data.get("__forms__"), dict) else {}
    learned = {norm_code(k): str(v).upper() for k, v in data.items()}
    OPCODES.update(learned)
    for k, v in forms.items():
        if isinstance(v, dict):                  # {계열: {형태: 코드}}
            FAMILY_FORMS.setdefault(k, {}).update({kk: norm_code(vv) for kk, vv in v.items()})
        else:                                    # 예전 판: {형태: 코드}
            FAMILY_FORMS["*"][k] = norm_code(v)
    return learned


def save_opcode(path: str | Path, code: str, mnemonic: str, n_operands: int | None = None, family: str = "*") -> None:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    data[norm_code(code)] = mnemonic.strip().upper()
    if n_operands is not None:
        family = family or "*"
        forms = data.setdefault("__forms__", {})
        for k in [k for k, v in forms.items() if not isinstance(v, dict)]:      # 예전 판 → "*"
            forms.setdefault("*", {})[k] = forms.pop(k)
        key = f"{mnemonic.strip().upper()}/{n_operands}"
        forms.setdefault(family, {})[key] = norm_code(code)
        FAMILY_FORMS.setdefault(family, {})[key] = norm_code(code)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    OPCODES[norm_code(code)] = mnemonic.strip().upper()


def learn_from_listing(decoded: list["Instruction"], listing: list["Instruction"]) -> tuple[dict[str, str], list[str]]:
    """같은 프로그램의 .gxw 해석 결과와 GX Works2가 내보낸 CSV를 한 줄씩 맞춰 모르는 명령 코드를 배운다.
    돌려주는 것: ({코드: 명령}, [문제 설명]). 모든 줄의 (명령, 피연산자 수) 형태도 FORMS에 기록한다."""
    learned: dict[str, str] = {}
    for d, c in zip(decoded, listing):
        if [o.text for o in d.operands] == [o.text for o in c.operands] and (not d.known or d.op == c.op):
            LAST_FORMS[f"{c.op}/{len(c.operands)}"] = d.raw.hex("-")
    problems: list[str] = []
    if len(decoded) != len(listing):
        problems.append(f"명령 수가 다릅니다 (.gxw {len(decoded)}개, CSV {len(listing)}개) — 같은 프로그램을 내보낸 CSV인지 확인하세요")
    for n, (d, c) in enumerate(zip(decoded, listing)):
        da, ca = [o.text for o in d.operands], [o.text for o in c.operands]
        if da != ca:
            problems.append(f"스텝 {n}: 장치가 다릅니다 ({d} ↔ {c})")
            if len(problems) > 5:
                break
            continue
        if not d.known:
            code = d.raw.hex("-")
            if learned.get(code, c.op) != c.op:
                problems.append(f"코드 {code}가 {learned[code]}와 {c.op} 두 가지로 나옵니다")
            learned[code] = c.op
        elif d.op != c.op:
            problems.append(f"스텝 {n}: {d.op} ↔ {c.op}")
    return learned, problems


@dataclass
class Operand:
    text: str            # e.g. "X0", "D100", "K5"
    raw: bytes = b""
    pre: tuple = ()      # 앞에 붙는 수식 레코드들(인덱스 f0 · 자리 지정 f1 · 비트 지정 f2) — 쓸 때 raw 앞에 그대로

    def __str__(self) -> str:
        return self.text


@dataclass
class Instruction:
    op: str
    operands: list[Operand] = field(default_factory=list)
    raw: bytes = b""
    known: bool = True
    common: bool = False        # 이 CPU 계열의 표가 아니라 공통 표(스텝 수 바이트를 뺀 코드)로 읽었다

    def __str__(self) -> str:
        return " ".join([self.op] + [o.text for o in self.operands])


# 2차 학습용 파일(examples/train_Q03UDV_2.gxw)로 확인한 피연산자 형식
MOD_INDEX, MOD_DIGIT, MOD_BIT = 0xF0, 0xF1, 0xF2      # 수식 레코드: [f0 Z번호] D0Z1 · [f1 자리수] K4M0 · [f2 비트] D0.A — 다음 장치 레코드에 붙는다
CONST_H, CONST_H32, CONST_E, CONST_STR = 0xEA, 0xEB, 0xEC, 0xEE   # H10 · H12345678(32비트) · E1.5(float32) · "ABC"


def _operand(payload: bytes) -> Operand | None:
    code = payload[0]
    num = int.from_bytes(payload[1:], "little") if len(payload) > 1 else 0
    if code in (CONST_K, CONST_K32):
        # 값은 2의 보수(16비트 / 32비트)를 부호 없는 수로 보고 앞쪽 0 바이트를 뗀 것: K128 = e8-80, K-1 = e8-ff-ff, K-128 = e8-80-ff
        bits = 32 if code == CONST_K32 else 16
        if num >= 1 << (bits - 1):
            num -= 1 << bits
        return Operand(f"K{num}", payload)
    if code in (CONST_H, CONST_H32):
        return Operand(f"H{num:X}", payload)
    if code == CONST_E and len(payload) == 5:
        return Operand("E" + format(__import__("struct").unpack("<f", payload[1:])[0], "g"), payload)
    if code == CONST_STR:
        return Operand('"' + payload[1:].decode("cp949", "replace") + '"', payload)
    if code in DEVICES:
        name, base = DEVICES[code]
        return Operand(f"{name}{num:X}" if base == 16 else f"{name}{num}", payload)
    return None


def _walk(data: bytes, start: int) -> list[bytes] | None:
    recs, i = [], start
    while i < len(data):
        n = data[i]
        if n == 0:
            break
        if n < 3 or i + n > len(data) or data[i + n - 1] != n:
            return None
        recs.append(data[i + 1: i + n - 1])
        i += n
    return recs


def find_code_span(data: bytes) -> tuple[int, int]:
    """코드(레코드 줄)의 시작·끝 위치. END로 끝나는 가장 긴 줄"""
    best = (0, 0, 0)
    for start in range(0x20, min(len(data), 0x400)):
        recs = _walk(data, start)
        if recs and recs[-1] in END_CODES and len(recs) > best[2]:
            end = start + sum(len(r) + 2 for r in recs)
            best = (start, end, len(recs))
    if not best[2]:
        raise ValueError("END로 끝나는 코드를 찾지 못했습니다")
    return best[0], best[1]


# ---------------------------------------------------------------- 인코딩 (.gxw 쓰기용)
DEV_CODES = {name: code for code, (name, _) in DEVICES.items()}
VERIFIED_DEVICES = {"X", "Y", "M", "D", "SM", "T", "C", "L", "B", "F", "SB", "SD", "W", "SW", "Z", "R", "P", "N"}   # 실제 파일에서 확인한 장치 코드 (나머지는 MC 프로토콜 값과 같다고 가정)


def _num_bytes(v: int, signed: bool) -> bytes:
    n = 1
    while True:
        try:
            return v.to_bytes(n, "little", signed=signed)
        except OverflowError:
            n += 1


_PN_RE = __import__("re").compile(r"^([PN])(\d+)$")


def _const_bytes(v: int, bits: int) -> bytes:
    """상수 값 바이트: 2의 보수(16/32비트)를 부호 없는 수로 보고 앞쪽 0 바이트를 뗀 것 (K128 = 80, K-1 = ff-ff, K0 = 00)"""
    if not -(1 << (bits - 1)) <= v < (1 << bits):
        raise ValueError(f"{bits}비트에 들어가지 않는 상수: {v}")
    return _num_bytes(v & ((1 << bits) - 1), False)


def encode_operand_recs(text: str, family: str = "*", k32: bool = False) -> tuple[list[bytes], list[str]]:
    """피연산자 → 레코드들(수식 레코드가 있으면 그것 먼저). (레코드 목록, 확인 안 된 점들). 못 하면 ValueError.
    형식은 Q03UDV 2차·3차 학습용 파일로 확인: 인덱스 [f0 n] · 자리 지정 [f1 n] · 비트 지정 [f2 n] + 장치, H = ea/eb, E = ec(float32), 문자열 = ee."""
    import struct
    from .plc import parse_operand
    t = text.strip()
    m = _PN_RE.match(t.upper())
    if m:                                             # 포인터 P·네스팅 N
        return [bytes([DEV_CODES[m.group(1)]]) + _num_bytes(int(m.group(2)), False)], []
    r = parse_operand(t)
    notes: list[str] = []
    kind = r[0]
    if kind == "k":
        hexa = t.upper().startswith("H")
        code = (CONST_H32 if k32 else CONST_H) if hexa else (CONST_K32 if k32 else CONST_K)
        return [bytes([code]) + _const_bytes(r[1], 32 if k32 else 16)], notes
    if kind == "e":
        return [bytes([CONST_E]) + struct.pack("<f", r[1])], notes
    if kind == "s":
        return [bytes([CONST_STR]) + r[1].encode("cp949")], notes
    if kind == "digit":
        mods, d, num, z = [bytes([MOD_DIGIT, r[1]])], r[2], r[3], r[4]
    elif kind == "bitw":
        mods, d, num, z = [bytes([MOD_BIT, r[3]])], r[1], r[2], r[4]
    elif kind in ("bit", "word", "tc"):
        mods, d, num, z = [], r[1], r[2], (r[3] if len(r) > 3 else None)
    else:
        raise ValueError(f"{text}: 이 형식은 .gxw 코드가 아직 확인 안 됨")
    if z is not None:
        if mods:
            raise ValueError(f"{text}: 인덱스와 자리·비트 지정을 함께 쓴 형식은 아직 확인 안 됨")
        mods = [bytes([MOD_INDEX, z])]
    if d not in DEV_CODES:
        raise ValueError(f"{text}: 장치 코드를 모릅니다")
    if d not in VERIFIED_DEVICES:
        notes.append(f"{text}: {d} 장치 코드(0x{DEV_CODES[d]:02X})는 MC 프로토콜 값으로 가정")
    return mods + [bytes([DEV_CODES[d]]) + _num_bytes(num, False)], notes


def encode_operand(text: str, family: str = "*", k32: bool = False) -> tuple[bytes, list[str]]:
    """수식 없는 피연산자 하나의 레코드 (예전 이름 — 수식이 있을 수 있으면 encode_operand_recs)"""
    recs, notes = encode_operand_recs(text, family, k32)
    return recs[-1], notes


# ---- 스텝 수: 피연산자 모양에 따라 명령 코드의 스텝 수 바이트가 달라진다 (Q03UDV 2차 학습용 파일로 확인)
#   MOV K1 D0 = 4c-02-00 · MOV D0Z0 D1 = 4c-03-00(인덱스 +1) · MOV K2X0 D1 = 4c-03-00(자리 지정 +1, 단 K4 / 32비트 명령의 K8은 +0)
#   DMOV K8M0 D2 = 4c-02-01 · DMOV K1 D2 = 4c-03-01(32비트 상수 +1) · EMOV E1.5 D2 = 4c-03-02(실수 상수 +1) · LD X0Z0 = 00-02 · OUT F1 = 20-02
#   비트 지정(D0.5)은 +0. 문자열은 "ABC"(3글자)에서 +3인 것만 보았다.
_DWORD_BASE = {"MOV", "+", "-", "*", "/", "INC", "DEC", "BCD", "BIN", "FLT", "INT", "NEG", "CML", "XCH", "SUM", "AND", "OR", "XOR", "XNR",
               "ROR", "ROL", "RCR", "RCL", "B+", "B-", "B*", "B/"}
_DCMP_RE = __import__("re").compile(r"^(LD|AND|OR)D(=|<>|>=|<=|>|<)$")
# 계열마다 다르다 — 2차 학습용 파일 둘(Q03UDV · Q02/Q02H)을 make_opcodes가 통째로 검사한 규칙:
#   Q03UDV(유니버설): 인덱스 +1 · 32비트 상수 +1 · 실수 상수 +1 · 자리 지정 +1 · OUT F +1
#   Q02/Q02H(하이 퍼포먼스): 인덱스·32비트 상수·실수 상수는 +0 · 자리 지정 +1 · OUT F +1 · Z 레지스터가 피연산자면 +1(MOV K1 Z0 = 4c-03-00)
_EXTRA = {
    "Q03UDV": {"g": 1, "x": 1, "k32": 1, "e": 1, "f": 1},
    "Q02/Q02H": {"g": 1, "f": 1, "z": 1},
}


def is_dword(op: str) -> bool:
    """32비트(더블 워드) 명령인가: DMOV · D+ · LDD= … (DEC · DECO · DSFR 같은 것은 아니다)"""
    if _DCMP_RE.match(op):
        return True
    b = op[:-1] if op.endswith("P") and op[:-1] and op[1:-1] in _DWORD_BASE else op
    return b[:1] == "D" and b[1:] in _DWORD_BASE


def const32(op: str) -> bool:
    """이 명령의 상수(K·H)가 32비트 상수(e9·eb)로 저장되는가. 32비트 명령이라도 회전 횟수(DROR D0 K1)는 16비트 상수다(2차 학습용 파일)."""
    return is_dword(op) and op.rstrip("P")[1:] not in ("ROR", "ROL", "RCR", "RCL")


def operand_class(op: str, text: str) -> str:
    """스텝 수를 가르는 피연산자 모양: d(보통) · x(인덱스) · g(자리 지정) · G(꽉 찬 자리 지정 K4/K8) · b(비트 지정) · k32 · e · s<바이트 수> · f(OUT F)"""
    from .plc import parse_operand
    try:
        r = parse_operand(text)
    except ValueError:
        return "d"
    k = r[0]
    if k == "s":
        return f"s{len(r[1].encode('cp949'))}"
    if k == "e":
        return "e"
    if k == "k":
        return "k32" if const32(op) else "d"
    if k == "digit":
        cls, z = ("G" if r[1] == (8 if is_dword(op) else 4) else "g"), r[4]
    elif k == "bitw":
        cls, z = "b", r[4]
    elif k in ("bit", "word", "tc"):
        cls, z = ("f" if op == "OUT" and r[1] == "F" else "z" if r[1] == "Z" else "d"), (r[3] if len(r) > 3 else None)
    else:
        return "d"
    return ("x" + (cls if cls != "d" else "")) if z is not None else cls


def signature(op: str, texts: list[str]) -> str:
    return ",".join(operand_class(op, t) for t in texts)


def sig_steps(sig: str | None, family: str = "Q03UDV") -> int:
    """그 모양이 '모두 보통 장치'일 때보다 더 차지하는 스텝 수 (계열별 규칙 — 모르는 계열은 Q03UDV 규칙)"""
    extra = _EXTRA.get(family, _EXTRA["Q03UDV"])
    n = 0
    for c in (sig or "").split(","):
        if c.startswith("s") and c[1:].isdigit():
            n += 1 + (int(c[1:]) + 2) // 2
            continue
        if c.startswith("x"):
            n, c = n + extra.get("x", 0), c[1:] or "d"
        n += extra.get(c, 0)
    return n


def with_steps(code: str, steps: int) -> str:
    """코드의 스텝 수 바이트를 바꾼다. 한 바이트 코드는 1스텝이면 그대로, 늘면 스텝 바이트를 붙인다(LD X0Z0 = 00-02)"""
    parts = code.split("-")
    if len(parts) == 1:
        return parts[0] if steps == 1 else f"{parts[0]}-{steps:02x}"
    parts[1] = f"{steps:02x}"
    return "-".join(parts)


def adjust_code(code: str, example_sig: str | None, sig: str, family: str = "Q03UDV") -> str:
    """표의 코드(example_sig 모양으로 본 것)를 지금 피연산자 모양(sig)에 맞게"""
    delta = sig_steps(sig, family) - sig_steps(example_sig, family)
    return with_steps(code, code_steps(code) + delta) if delta else code


def family_of(cpu: str) -> str:
    return (cpu or "").strip() or "*"


_K32_RE = __import__("re").compile(r"^(DMOVP?|(LD|AND|OR)D(=|<>|>=|<=|>|<))$")     # 상수를 E9(32비트)로 쓰는 명령 — 확인된 것만


def _form3(key: str, family: str) -> tuple[str | None, str, str | None]:
    """(코드, 확인 정도 메모, 그 코드를 본 피연산자 모양). 같은 CPU 계열에서 확인된 형태 → 계열 모르는 것 → 다른 계열 순"""
    op = key.split("/")[0]
    if key in FAMILY_FORMS.get(family, {}):
        return FAMILY_FORMS[family][key], "", FAMILY_SIGS.get(family, {}).get(key)
    if key in FAMILY_FORMS["*"]:
        return FAMILY_FORMS["*"][key], f"{op}: CPU 계열을 모르는 코드(가르친 것)를 씀", None
    for f, forms in FAMILY_FORMS.items():
        if key in forms:
            return forms[key], f"{op}: {f}에서 확인된 코드를 씀 — {family} 계열에서는 다를 수 있음", FAMILY_SIGS.get(f, {}).get(key)
    return None, "", None


def _form(op: str, n: int, family: str) -> tuple[str | None, str]:
    return _form3(f"{op}/{n}", family)[:2]


def instance_code(ins: "Instruction", family: str, book: "RawBook | None" = None) -> tuple[str | None, list[str]]:
    """이 명령(이 피연산자 모양)의 코드. (코드 또는 None, 확인 안 된 점)"""
    key = _form_key(ins)
    notes: list[str] = []
    if book and key in book.forms:
        code, ex = book.forms[key]
    else:
        code, note, ex = _form3(key, family)
        if code is None and key.startswith("RST.T/"):
            code, note, ex = _form3(f"RST/{len(ins.operands)}", family)
            note = f"RST {ins.operands[0].text}: 타이머·카운터 리셋 코드가 확인되지 않아 비트용 코드를 씀"
        if code and "-" in code and "에서 확인된 코드를 씀" in note:
            # 다른 CPU 계열의 표에만 있는 코드: 명령 종류는 같아도 스텝 수 바이트가 계열마다 다르다(+ : Q02 49-04-01, Q03UDV 49-03-01) → 틀린 프로그램을 쓰느니 멈춘다
            return None, [f"{ins.op}: 다른 CPU 계열에서만 확인된 명령입니다 — 이 CPU({family})에서는 스텝 수가 다를 수 있어 쓰지 않습니다. "
                          f"본 파일에 같은 명령이 있으면 그대로 옮기고, 없으면 이 CPU로 만든 학습용 .gxw가 필요합니다"]
        if note:
            notes.append(note)
    if code is None:
        return None, notes
    sig = signature(ins.op, [o.text for o in ins.operands])
    new = adjust_code(code, ex, sig, family)
    if family not in _EXTRA and set(sig.split(",")) - {"d", "b", "G", ""}:
        notes.append(f"{ins.op}: 피연산자 모양에 따른 스텝 수 규칙은 Q03UDV·Q02/Q02H에서만 확인됨 — 이 CPU에서는 다를 수 있음")
    if any(c.startswith("s") and c != "s3" for c in sig.split(",")):
        notes.append(f"{ins.op}: 문자열 상수의 스텝 수는 3글자에서만 확인됨")
    return new, notes


def _form_key(ins: "Instruction") -> str:
    dev = ins.operands[0].text if ins.op == "RST" and len(ins.operands) == 1 else ""
    timer = dev[:1] in ("T", "C") and dev[:2] != "ST" and dev[1:].isdigit()
    return f"{'RST.T' if timer else ins.op}/{len(ins.operands)}"


class RawBook:
    """실제 파일에서 본 바이트 모음 — .gxw를 쓸 때 표보다 먼저 쓴다.
    같은 CPU의 파일(본 파일, 지금 연 파일)에 똑같은 명령·피연산자가 있으면 그 바이트를 그대로 옮기므로,
    표에 없는 명령(AND>= …)이나 확인 안 된 인코딩(D300, K1500 …)도 파일에 있던 것은 틀릴 일이 없다."""

    def __init__(self):
        self.ins: dict[str, tuple[bytes, list[bytes]]] = {}      # "MOV K1 D0" → (명령 바이트, [피연산자 바이트])
        self.forms: dict[str, tuple[str, str]] = {}               # "AND>=/2" → (코드, 그 코드를 본 피연산자 모양)
        self.ops: dict[tuple[str, bool], list[bytes]] = {}        # ("D300", 32비트 상수인가) → 레코드들(수식 + 장치)

    def add(self, instrs: list["Instruction"]) -> "RawBook":
        for i in instrs:
            if i.op == "NOTE" and i.raw:                       # 설명문은 레코드 하나가 통째로
                self.ins.setdefault(str(i), (i.raw, []))
                continue
            if not i.raw or not i.known or i.op.startswith("?") or i.raw == bytes([LABEL]):
                continue
            if all(o.raw for o in i.operands):
                self.ins.setdefault(str(i), (i.raw, [r for o in i.operands for r in (*o.pre, o.raw)]))
            self.forms.setdefault(_form_key(i), (i.raw.hex("-"), signature(i.op, [o.text for o in i.operands])))
            for o in i.operands:
                if o.raw:
                    self.ops.setdefault((o.text, o.raw[0] in (CONST_K32, CONST_H32)), [*o.pre, o.raw])
        return self


def encode_program(instrs: list["Instruction"], cpu: str = "", book: RawBook | None = None) -> tuple[bytes, list[str], list[str]]:
    """명령 목록 → 중간 코드. (코드, 못 하는 것, 확인 안 된 점). cpu = 본 파일의 CPU(계열별 코드표).
    book = 같은 CPU의 실제 파일에서 본 바이트(RawBook) — 있으면 표보다 먼저 쓴다."""
    family = family_of(cpu)
    book = book or RawBook()
    out = bytearray()
    errors: list[str] = []
    notes: list[str] = []

    def rec(payload: bytes):
        out.extend(bytes([len(payload) + 2]) + payload + bytes([len(payload) + 2]))

    for n, ins in enumerate(instrs):
        if ins.op == "NOTE" and not (ins.raw and ins.raw[:1] == bytes([STATEMENT])) and str(ins) in book.ins:
            rec(book.ins[str(ins)][0])                     # 본 파일에 있던 설명문 → 그 레코드 그대로
            continue
        if ins.op == "NOTE":
            if ins.raw and ins.raw[:1] == bytes([STATEMENT]):
                rec(ins.raw)
            else:
                payload = note_record(ins)
                if len(payload) > 250:
                    errors.append(f"스텝 {n}: 설명문이 너무 깁니다 ({len(payload) - 2}바이트) — 248바이트까지")
                    continue
                rec(payload)                              # 새 설명문: 스텝 수 바이트는 위 식으로
            continue
        m = _PN_RE.match(ins.op.rstrip(":")) if not ins.operands else None
        if m and m.group(1) == "P":                       # 라벨 P1: [3c] + 포인터
            rec(bytes([LABEL]))
            rec(encode_operand(ins.op.rstrip(":"), family)[0])
            continue
        seen = book.ins.get(str(ins))
        if seen:                                          # 파일에 똑같은 명령이 있었다 → 그 바이트 그대로
            rec(seen[0])
            for pl in seen[1]:
                rec(pl)
            continue
        code, nts = instance_code(ins, family, book)
        if code is None and ins.op.startswith("?"):
            code, nts = ins.op[1:], []
        if code is None:
            errors.append(f"스텝 {n}: " + (nts[0] if nts else f"{ins.op} (피연산자 {len(ins.operands)}개) — 이 명령의 .gxw 코드를 아직 모릅니다"))
            continue
        notes += nts
        rec(bytes.fromhex(code.replace("-", "")))
        k32 = const32(ins.op)
        for o in ins.operands:
            if (o.text, k32) in book.ops:                 # 파일에 있던 피연산자 → 그 바이트 그대로
                for pl in book.ops[(o.text, k32)]:
                    rec(pl)
                continue
            try:
                if k32 and o.text[:1] in "KH" and not _K32_RE.match(ins.op):
                    notes.append(f"스텝 {n}: {ins.op}의 상수 {o.text} — 32비트 상수 코드는 비교 접점·DMOV에서만 확인됨")
                pls, nt = encode_operand_recs(o.text, family, k32)
                notes += nt
            except ValueError as e:
                errors.append(f"스텝 {n}: {e}")
                continue
            for pl in pls:
                rec(pl)
    if not instrs or instrs[-1].op != "END":
        code, _ = _form("END", 0, family)
        rec(bytes.fromhex((code or "34-02").replace("-", "")))
        notes.append("마지막에 END를 붙였습니다")
    return bytes(out), errors, sorted(set(notes))


def find_code(data: bytes) -> list[bytes]:
    """Locate the record chain: the longest valid chain that ends with END."""
    best: list[bytes] = []
    fallback: list[bytes] = []
    for start in range(0x20, min(len(data), 0x400)):
        recs = _walk(data, start)
        if not recs:
            continue
        if recs[-1] in END_CODES and len(recs) > len(best):
            best = recs
        elif len(recs) > len(fallback):
            fallback = recs
    if best:
        return best
    if len(fallback) >= 3:          # END가 없는 프로그램(서브 프로그램 등)
        return fallback
    raise ValueError("no MELSEC intermediate code found in stream")


def decode_records(recs: list[bytes], family: str = "*") -> list[Instruction]:
    fam = FAMILY_OPCODES.get(family, {})
    fam_keys = {common_key(c): op for c, op in fam.items()}
    common = common_table()                           # 처음 보는 CPU·표에 없는 코드: 스텝 수 바이트를 빼고 찾는다
    out: list[Instruction] = []
    pending: list[bytes] = []
    for payload in recs:
        if payload[0] == STATEMENT and len(payload) >= 2:      # 회로 설명문 → NOTE "글"
            text = payload[2:].decode("cp949", "replace").strip()
            out.append(Instruction("NOTE", [Operand('"' + text.replace('"', "'") + '"', payload)], payload))
            continue
        if payload[0] in (MOD_INDEX, MOD_DIGIT, MOD_BIT) and len(payload) == 2 and out:
            pending.append(payload)                           # 다음 장치에 붙는 수식
            continue
        opnd = _operand(payload) if len(payload) >= 2 else None
        if opnd is not None and pending:
            mods = {m[0]: m[1] for m in pending}
            text = opnd.text
            if MOD_INDEX in mods:
                text += f"Z{mods[MOD_INDEX]}"
            if MOD_DIGIT in mods:
                text = f"K{mods[MOD_DIGIT]}{text}"
            if MOD_BIT in mods:
                text += f".{mods[MOD_BIT]:X}"
            opnd, pending = Operand(text, payload, tuple(pending)), []
        if opnd is not None and out and out[-1].raw == bytes([LABEL]) and not out[-1].known and opnd.text.startswith("P"):
            out[-1] = Instruction(opnd.text, [], bytes([LABEL]))       # 라벨 P1 — 피연산자 없는 명령 하나로
            continue
        if opnd is not None and out:
            out[-1].operands.append(opnd)
            continue
        key = payload.hex("-")
        mnem = fam.get(key) or OPCODES.get(key) or fam_keys.get(common_key(key))
        via = None if mnem else common.get(common_key(key))
        out.append(Instruction(mnem or via or f"?{key}", [], payload, known=bool(mnem or via), common=bool(via)))
    return out


def decode_program(data: bytes, cpu: str = "") -> list[Instruction]:
    return decode_records(find_code(data), family_of(cpu))


_load_tables()
