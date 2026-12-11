r"""PLC 프로그램 메모리 안의 .QPG(QnUDV, FTP로 받은 그대로) → IL 명령.

GX Works2 .gxw 안의 프로그램(.pou 중간 코드)과 형식이 다르다. PLC가 실행하려고 변환해 둔 4바이트 단위 명령 줄이다.
12/11 PLC30에서 받은 10개 프로그램을 같은 내용의 .gxw와 맞춰 보며 알아낸 것만 푼다(알려진 장치·명령 범위).
모르는 4바이트가 하나라도 있으면 "?? ..." 명령(known=False)을 남겨, 본 파일 만들기 같은 일이 멈추게 한다.

4바이트 한 칸: [주소 lo][주소 hi][종류(아래 4비트)·자리(위 4비트)][op(아래 7비트)·표시(위 1비트)]
- 헤더 0x88: 칸 수(4바이트 LE), 0x8C부터 칸들
- 비트 장치 주소: SM 0x0180~, X 0x0A00~, Y 0x0C00~, M 0x0E00~ (16비트씩, 자리=비트), T 접점 0x17C0~(8개씩, 자리/2)
- 워드 장치 주소: D 0x2540+n, T 현재값 0x1940+n
- op 00 LD, 01 LDI, 08 AND, 09 ANI, 10 OR, 11 ORI, 20 OUT, 23 SET, 24 RST, 1C 펄스(다음 칸 kind F: 04 LD/0C AND/14 OR, +2면 F)
- 55·54 워드 읽기, 5D 상수(K), 56 워드 쓰기 → MOV; 55+40(자리 9 INC, A DEC)
- 비교: a, b, 68 0411(종류 0 =, 1 >, 2 <) / 68 8411(0 <>, 1 >=, 2 <=), 68의 자리 6 LD, 8 AND, A OR
- 타이머: 설정값, 2F, 5A(T, 자리 1이면 OUTH), 2E
- 5E: 종류 0 ORB, 1 ANB / 5F 0081 BMOV, 0084 FMOV, 5F 0260 BKRST(+38 비트, 5D 개수), 5F 807A END
- 회로 설명문: 5D 0005(자리 4), 길이(종류 A), 글자 2바이트씩(종류 B, cp949)
"""
from __future__ import annotations

import struct

from .ilcsv import parse_il_text

MAGIC = b"\x40\x00\x22\x01"


def is_plc_qpg(data: bytes) -> bool:
    return data[:4] == MAGIC and len(data) > 0x90


class _W:
    __slots__ = ("b", "addr", "kind", "slot", "op")

    def __init__(self, b: bytes):
        self.b = b
        self.addr = b[0] | b[1] << 8
        self.kind = b[2] & 15
        self.slot = b[2] >> 4
        self.op = b[3] & 0x7F


def _words(data: bytes) -> list[_W]:
    n = struct.unpack_from("<I", data, 0x88)[0]
    if 0x8C + 4 * n > len(data):
        raise ValueError("QPG 칸 수가 파일보다 큽니다")
    return [_W(data[0x8C + 4 * k:0x90 + 4 * k]) for k in range(n)]


_BIT = [(0x0180, 0x01A0, "SM"), (0x0A00, 0x0C00, "X"), (0x0C00, 0x0E00, "Y"), (0x0E00, 0x1000, "M")]
_D0, _T_CONTACT, _T_CUR = 0x2540, 0x17C0, 0x1940
_CONTACT = {0x00: "LD", 0x01: "LDI", 0x08: "AND", 0x09: "ANI", 0x10: "OR", 0x11: "ORI"}
_COIL = {0x20: "OUT", 0x23: "SET", 0x24: "RST"}
_POS = {6: "LD", 8: "AND", 0xA: "OR"}
_CMP4 = {0: "=", 1: ">", 2: "<"}
_CMP8 = {0: "<>", 1: ">=", 2: "<="}
_FUNC = {0x81: "BMOV", 0x84: "FMOV"}


class _Unknown(Exception):
    pass


def _bit(w: _W) -> str:
    for lo, hi, n in _BIT:
        if lo <= w.addr < hi:
            v = (w.addr - lo) * 16 + w.slot
            return f"{n}{v:X}" if n in ("X", "Y") else f"{n}{v}"
    if _T_CONTACT <= w.addr < _T_CONTACT + 0x100:
        return f"T{(w.addr - _T_CONTACT) * 8 + w.slot // 2}"
    raise _Unknown


def _word(w: _W) -> str:
    if _D0 <= w.addr < _D0 + 0x3000 and w.op != 0x5D:
        return f"D{w.addr - _D0}"
    if _T_CUR <= w.addr < _T_CUR + 0x800:
        return f"T{w.addr - _T_CUR}"
    raise _Unknown


def _k(w: _W) -> str:
    v = w.addr - 0x10000 if w.addr >= 0x8000 else w.addr
    return f"K{v}"


def _opnd(w: _W) -> str:
    return _k(w) if w.op == 0x5D else _word(w)


def _step(ws: list[_W], i: int) -> tuple[list[str], int]:
    """ws[i]부터 명령 하나(또는 둘)를 풀어 (IL 줄들, 다음 위치). 모르면 _Unknown"""
    w = ws[i]
    nx = ws[i + 1] if i + 1 < len(ws) else None

    def at(k):
        return ws[i + k] if i + k < len(ws) else None

    if w.op == 0x5F and w.addr == 0x807A:
        return ["END"], len(ws)
    if w.op == 0x5D and w.kind == 0 and w.slot == 4 and w.addr == 5 and nx and nx.kind == 0xA:      # 회로 설명문
        j, raw = i + 2, b""
        while j < len(ws) and ws[j].kind == 0xB and ws[j].slot == 4:
            raw += ws[j].b[:2]
            j += 1
        text = raw[:nx.addr].decode("cp949", "replace").strip().replace('"', "'")
        return [f'NOTE "{text}"'], j
    if w.kind == 3 and w.op in _CONTACT:
        return [f"{_CONTACT[w.op]} {_bit(w)}"], i + 1
    if w.kind == 3 and w.op in (0x1C,) and nx and nx.kind == 0xF:
        pos = {0x04: "LD", 0x0C: "AND", 0x14: "OR"}.get(nx.op & ~2)
        if not pos:
            raise _Unknown
        return [f"{pos}{'F' if nx.op & 2 else 'P'} {_bit(w)}"], i + 2
    if w.kind == 3 and w.op in _COIL:
        return [f"{_COIL[w.op]} {_bit(w)}"], i + 1
    if w.op == 0x5E and w.addr == 0 and w.kind in (0, 1):
        return ["ORB" if w.kind == 0 else "ANB"], i + 1
    if nx and w.op in (0x55, 0x5D) and nx.op == 0x68 and nx.kind == 4 and 0x8420 <= nx.addr < 0x8430:    # → Z
        return [f"MOV {_opnd(w)} Z{nx.addr - 0x8420}"], i + 2
    if nx and w.op == 0x5D and nx.op == 0x68 and nx.addr == 0x8A50 and nx.slot in _POS and nx.kind in _CMP8:  # Z9 비교
        return [f"{_POS[nx.slot]}{_CMP8[nx.kind]} Z9 {_k(w)}"], i + 2
    if w.op == 0x68 and w.addr == 0x4000 and at(1) and at(1).op == 0x25 and at(3) and at(3).op == 0x56:     # RST T
        return [f"RST {_word(at(3))}"], i + 4
    if (w.op == 0x55 and at(1) and at(1).op == 0x70 and at(2) and at(2).op == 0x6E and at(3) and at(3).op == 0x60):
        return [f"MOV {_word(w)} D{at(1).addr - _D0}Z9", "INC Z9"], i + 4                             # 합쳐진 형태
    c = at(2)
    if c and c.op == 0x68 and w.op in (0x54, 0x55, 0x5D) and nx.op in (0x54, 0x55, 0x5D) and c.slot in _POS:  # 비교
        tbl = _CMP4 if c.addr == 0x0411 else _CMP8 if c.addr == 0x8411 else None
        if tbl is None or c.kind not in tbl:
            raise _Unknown
        return [f"{_POS[c.slot]}{tbl[c.kind]} {_opnd(w)} {_opnd(nx)}"], i + 3
    if (w.op in (0x55, 0x5D) and nx and nx.op == 0x2F and at(2) and at(2).op == 0x5A and at(3) and at(3).op == 0x2E):
        return [f"OUT{'H' if at(2).slot == 1 else ''} {_word(at(2))} {_opnd(w)}"], i + 4               # 타이머
    if nx and w.op == 0x55 and nx.op == 0x40 and nx.addr == w.addr and nx.slot in (9, 0xA):
        return [f"{'INC' if nx.slot == 9 else 'DEC'} {_word(w)}"], i + 2
    if nx and w.op in (0x55, 0x5D) and nx.op == 0x56:
        return [f"MOV {_opnd(w)} {_word(nx)}"], i + 2
    if (w.op == 0x5F and w.addr == 0x0260 and at(1) and at(1).op == 0x38 and at(1).kind == 3
            and at(2) and at(2).op == 0x5D):                                                         # BKRST 비트 K개
        return [f"BKRST {_bit(at(1))} {_k(at(2))}"], i + 3
    if w.op == 0x5F and w.addr in _FUNC:
        ops, j = [], i + 1
        while j < len(ws) and ws[j].op in (0x5D, 0x5B) and len(ops) < 3:
            ops.append(_k(ws[j]) if ws[j].op == 0x5D else f"D{ws[j].addr - _D0}")
            j += 1
        if len(ops) != 3:
            raise _Unknown
        return [f"{_FUNC[w.addr]} {' '.join(ops)}"], j
    raise _Unknown


def qpg_to_il(data: bytes) -> list[str]:
    ws = _words(data)
    out, i = [], 0
    while i < len(ws):
        try:
            lines, i = _step(ws, i)
            out += lines
        except _Unknown:
            out.append(f"??{ws[i].b.hex().upper()}")
            i += 1
    if "END" not in out:
        raise ValueError("END를 찾지 못했습니다")
    return out


def decode_plc_qpg(data: bytes):
    """→ Instruction 목록. 모르는 칸은 '??xxxxxxxx' 명령(known=False)"""
    return parse_il_text("\n".join(qpg_to_il(data)))
