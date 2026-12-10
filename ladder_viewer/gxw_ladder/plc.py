"""소프트 PLC: MELSEC Q/L(GX Works2) 명령어 목록을 스캔 단위로 실행한다.

장치 주소
  비트   X Y(16진) M L F V B(16진) S SM SB(16진) · T/ST/C 접점(TS SS CS)
  워드   D W(16진) R ZR SD SW(16진) Z · T/ST/C 현재값(TN SN CN)
  상수   K123  H1F  E1.5  "문자열"
  자리 지정  K4M0 (비트 16개 = 1워드, K8 = 32비트)    비트 지정  D0.F    인덱스  D0Z1
값 형식(명령 접두어)  없음 16비트 · D 32비트(연속 2워드) · E 실수 32비트 · ED 실수 64비트 · $ 문자열 · B BCD
명령 뒤 P = 상승 펄스 실행(MOVP, INCP ...)

특수 모듈·통신·파일처럼 PC 안에서 흉내 낼 수 없는 명령(FROM/TO, SEND ...)은 아무것도 하지 않고 알림만 남긴다.
"""
from __future__ import annotations

import math
import random
import re
import struct
import threading
import time
from datetime import datetime, timedelta
from functools import lru_cache

from .decoder import Instruction
from .ladder import CMP, CMP_TYPES, _joins_back, kind

BIT_DEVS = {"X", "Y", "M", "L", "F", "V", "B", "S", "SM", "SB", "TS", "TC", "CS", "CC", "SS", "SC"}
WORD_DEVS = {"D", "W", "R", "ZR", "SD", "SW", "Z", "TN", "CN", "SN"}
HEX_DEVS = {"X", "Y", "B", "W", "SB", "SW"}
_DEVS = "SM|SD|SB|SW|ZR|TS|TC|TN|CS|CC|CN|SS|SC|SN|ST|X|Y|M|L|F|V|B|S|D|W|R|Z|T|C"
_DEV_RE = re.compile(rf"^({_DEVS}|K|H)([0-9A-F]+)$")
_IDX_RE = re.compile(r"^(.+?)Z(\d+)$")
_DIGIT_RE = re.compile(rf"^K(\d)({_DEVS})([0-9A-F]+)$")
_BITW_RE = re.compile(r"^(D|W|R|ZR|SD|SW)([0-9A-F]+)\.([0-9A-F])$")
_E_RE = re.compile(r"^E([-+]?\d+(\.\d*)?([E][-+]?\d+)?)$")
_K_RE = re.compile(r"^K(-?\d+)$")
_H_RE = re.compile(r"^H([0-9A-F]+)$")


def parse_dev(text: str) -> tuple[str, int]:
    """'X1F' → ('X', 31), 'D100' → ('D', 100), 'K5'/'H1F' → ('K', 값)"""
    t = text.upper()
    m = _K_RE.match(t)
    if m:
        return "K", int(m.group(1))
    m = _DEV_RE.match(t)
    if not m:
        raise ValueError(f"bad device: {text}")
    d, n = m.group(1), m.group(2)
    if d == "H":
        return "K", int(n, 16)
    base = 16 if d in HEX_DEVS else 10
    return d, int(n, base)


def dev_name(d: str, n: int) -> str:
    return f"{d}{n:X}" if d in HEX_DEVS else f"{d}{n}"


def _s16(v: int) -> int:
    v = int(v) & 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def _s32(v: int) -> int:
    v = int(v) & 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def _bcd2bin(v: int) -> int:
    v &= 0xFFFFFFFF
    out, mul = 0, 1
    while v:
        d = v & 0xF
        if d > 9:
            raise ValueError("BCD가 아닌 값")
        out += d * mul
        mul *= 10
        v >>= 4
    return out


def _bin2bcd(v: int) -> int:
    if v < 0:
        raise ValueError("음수는 BCD로 바꿀 수 없음")
    out, sh = 0, 0
    for ch in reversed(str(v)):
        out |= int(ch) << sh
        sh += 4
    return out


# ---------------------------------------------------------------- 피연산자 해석
@lru_cache(maxsize=4096)
def parse_operand(text: str) -> tuple:
    """('k', 값) ('e', 실수) ('s', 문자열) ('bit'|'word', 장치, 번호, 인덱스Z) ('digit', 자리수, 장치, 번호, Z)
    ('bitw', 장치, 번호, 비트, Z) ('ptr', 'P10') — 잘못된 것은 ValueError"""
    t = text.strip()
    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        return ("s", t[1:-1])
    u = t.upper()
    if re.match(r"^[PIN]\d+$", u):
        return ("ptr", u)
    m = _K_RE.match(u)
    if m:
        return ("k", int(m.group(1)))
    m = _H_RE.match(u)
    if m:
        return ("k", int(m.group(1), 16))
    m = _E_RE.match(u)
    if m:
        return ("e", float(m.group(1)))
    z = None
    m = _IDX_RE.match(u)
    if m and m.group(1) not in ("", "S", "T", "C"):
        try:
            parse_operand(m.group(1))
            u, z = m.group(1), int(m.group(2))
        except ValueError:
            pass
    m = _DIGIT_RE.match(u)
    if m:
        d = m.group(2)
        n = int(m.group(3), 16 if d in HEX_DEVS else 10)
        if not 1 <= int(m.group(1)) <= 8:
            raise ValueError(f"자리 지정은 K1~K8: {text}")
        return ("digit", int(m.group(1)), d, n, z)
    m = _BITW_RE.match(u)
    if m:
        d = m.group(1)
        return ("bitw", d, int(m.group(2), 16 if d in HEX_DEVS else 10), int(m.group(3), 16), z)
    m = _DEV_RE.match(u)
    if not m or m.group(1) in ("K", "H"):
        raise ValueError(f"읽을 수 없는 장치: {text}")
    d = m.group(1)
    n = int(m.group(2), 16 if d in HEX_DEVS else 10)
    if d in WORD_DEVS:
        return ("word", d, n, z)
    if d in ("T", "ST", "C"):
        return ("tc", d, n, z)               # 비트 문맥이면 접점, 워드 문맥이면 현재값
    return ("bit", d, n, z)


def valid_operand(text: str) -> bool:
    try:
        parse_operand(text)
        return True
    except ValueError:
        return False


TC_BIT = {"T": "TS", "ST": "SS", "C": "CS"}
TC_WORD = {"T": "TN", "ST": "SN", "C": "CN"}


class PlcError(Exception):
    """연산 오류(0으로 나누기 등) — SM0/SD0에 기록하고 그 명령만 건너뛴다"""


class _Stop(Exception):
    pass


# ================================================================ PLC
class PLC:
    TIMER_BASE_MS = 100            # T / ST: 저속 100 ms (Q 기본)
    HS_TIMER_BASE_MS = 10          # OUTH: 고속 10 ms
    MAX_STEPS = 500_000            # 한 스캔에서 실행할 최대 명령 수(무한 루프 방지)

    def __init__(self, instrs: list[Instruction]):
        self.instrs = instrs
        # 출력 뒤 LD가 새 회로가 아니라 같은 회로의 갈래(MPP 뒤 `LD X4 / OR X5 / ANB / OUT Y20`)인 자리 —
        # 거기서는 스택을 비우지 않고 앞 결과를 쌓는다(회로 나누기 ladder.split_rungs와 같은 판단)
        self.branch_loads = {i for i, ins in enumerate(instrs) if kind(ins.op) == "load" and _joins_back(instrs, i)}
        self.lock = threading.RLock()
        self.bits: dict[str, bool] = {}
        self.words: dict[str, int] = {}
        self.forced: set[str] = set()
        self.prev_edge: dict[int, bool] = {}
        self.timer_acc_ms: dict[str, float] = {}
        self.warnings: set[str] = set()
        self.scan_count = 0
        self.scan_time_ms = 0.0
        self.sim_ms = 0.0
        self.stopped_by_program = False
        self.clock_offset = timedelta(0)
        self._last = time.monotonic()
        self.contact_state: dict[int, bool] = {}
        self.power: dict[int, bool] = {}
        self.labels: dict[str, int] = {}
        for i, ins in enumerate(instrs):
            if kind(ins.op) == "label":
                self.labels[ins.op.rstrip(":")] = i
        for ins in instrs:                 # 쓰는 장치를 미리 만들어 모니터에 보이게
            for o in ins.operands:
                try:
                    self._touch(parse_operand(o.text))
                except ValueError:
                    pass

    def _touch(self, r: tuple) -> None:
        k = r[0]
        if k == "bit":
            self.bits.setdefault(dev_name(r[1], r[2]), False)
        elif k == "word":
            self.words.setdefault(dev_name(r[1], r[2]), 0)
        elif k == "bitw":
            self.words.setdefault(dev_name(r[1], r[2]), 0)
        elif k == "tc":
            self.bits.setdefault(f"{TC_BIT[r[1]]}{r[2]}", False)
            self.words.setdefault(f"{TC_WORD[r[1]]}{r[2]}", 0)
        elif k == "digit":
            for j in range(r[1] * 4):
                self.bits.setdefault(dev_name(r[2], r[3] + j), False)

    # ------------------------------------------------------------ 기본 읽기·쓰기
    def _z(self, z) -> int:
        return 0 if z is None else self.words.get(f"Z{z}", 0)

    def _ref(self, text: str) -> tuple:
        return parse_operand(text)

    def rbit(self, text: str) -> bool:
        r = self._ref(text)
        k = r[0]
        if k == "bit":
            return self.bits.get(dev_name(r[1], r[2] + self._z(r[3])), False)
        if k == "tc":
            return self.bits.get(f"{TC_BIT[r[1]]}{r[2] + self._z(r[3])}", False)
        if k == "bitw":
            return bool((self.words.get(dev_name(r[1], r[2] + self._z(r[4])), 0) >> r[3]) & 1)
        if k == "word":
            return bool(self.words.get(dev_name(r[1], r[2] + self._z(r[3])), 0))
        if k == "k":
            return bool(r[1])
        raise ValueError(f"비트로 읽을 수 없음: {text}")

    def wbit(self, text: str, v: bool) -> None:
        r = self._ref(text)
        k = r[0]
        if k == "bit":
            name = dev_name(r[1], r[2] + self._z(r[3]))
            if name not in self.forced:
                self.bits[name] = bool(v)
        elif k == "tc":
            self.bits[f"{TC_BIT[r[1]]}{r[2] + self._z(r[3])}"] = bool(v)
        elif k == "bitw":
            name = dev_name(r[1], r[2] + self._z(r[4]))
            w = self.words.get(name, 0) & 0xFFFF
            w = (w | (1 << r[3])) if v else (w & ~(1 << r[3]))
            self.words[name] = _s16(w)
        else:
            raise ValueError(f"비트로 쓸 수 없음: {text}")

    def _digit_get(self, r) -> int:
        n, d, start = r[1] * 4, r[2], r[3] + self._z(r[4])
        v = 0
        for j in range(n):
            if self.bits.get(dev_name(d, start + j), False):
                v |= 1 << j
        return v

    def _digit_set(self, r, v: int) -> None:
        d, start = r[2], r[3] + self._z(r[4])
        for j in range(r[1] * 4):
            name = dev_name(d, start + j)
            if name not in self.forced:
                self.bits[name] = bool((v >> j) & 1)

    def _word_name(self, r, k_off: int = 0) -> str:
        if r[0] == "word":
            return dev_name(r[1], r[2] + self._z(r[3]) + k_off)
        if r[0] == "tc":
            return f"{TC_WORD[r[1]]}{r[2] + self._z(r[3]) + k_off}"
        raise ValueError("워드 장치가 아님")

    def rw(self, text: str) -> int:
        """16비트 부호 있는 값"""
        r = self._ref(text)
        k = r[0]
        if k == "k":
            return _s16(r[1])
        if k == "e":
            return _s16(round(r[1]))
        if k in ("word", "tc"):
            return self.words.get(self._word_name(r), 0)
        if k == "digit":
            v = self._digit_get(r)
            return _s16(v) if r[1] >= 4 else v
        if k == "bit":
            return int(self.rbit(text))
        if k == "bitw":
            return int(self.rbit(text))
        raise ValueError(f"값으로 읽을 수 없음: {text}")

    def ww(self, text: str, v: int) -> None:
        r = self._ref(text)
        k = r[0]
        if k in ("word", "tc"):
            name = self._word_name(r)
            if name not in self.forced:
                self.words[name] = _s16(v)
        elif k == "digit":
            self._digit_set(r, int(v) & ((1 << (r[1] * 4)) - 1))
        elif k in ("bit", "bitw"):
            self.wbit(text, bool(int(v) & 1))
        else:
            raise ValueError(f"값을 쓸 수 없음: {text}")

    def rdw(self, text: str) -> int:
        """32비트 부호 있는 값 (워드 장치는 연속 2워드, 아래 워드가 먼저)"""
        r = self._ref(text)
        k = r[0]
        if k == "k":
            return _s32(r[1])
        if k == "e":
            return _s32(round(r[1]))
        if k in ("word", "tc"):
            lo = self.words.get(self._word_name(r), 0) & 0xFFFF
            hi = self.words.get(self._word_name(r, 1), 0) & 0xFFFF
            return _s32(lo | hi << 16)
        if k == "digit":
            v = self._digit_get(r)
            return _s32(v) if r[1] == 8 else v
        return self.rw(text)

    def wdw(self, text: str, v: int) -> None:
        r = self._ref(text)
        v = _s32(v)
        if r[0] in ("word", "tc"):
            self.words[self._word_name(r)] = _s16(v & 0xFFFF)
            self.words[self._word_name(r, 1)] = _s16((v >> 16) & 0xFFFF)
        elif r[0] == "digit":
            self._digit_set(r, v & ((1 << (r[1] * 4)) - 1))
        else:
            self.ww(text, v)

    def _rwords(self, text: str, n: int) -> list[int]:
        return [self.words.get(self._word_name(self._ref(text), j), 0) & 0xFFFF for j in range(n)]

    def _wwords(self, text: str, vals: list[int]) -> None:
        r = self._ref(text)
        for j, v in enumerate(vals):
            self.words[self._word_name(r, j)] = _s16(v)

    def rf(self, text: str) -> float:
        """실수 32비트"""
        r = self._ref(text)
        if r[0] in ("k", "e"):
            return float(r[1])
        if r[0] in ("word", "tc"):
            lo, hi = self._rwords(text, 2)
            return struct.unpack("<f", struct.pack("<HH", lo, hi))[0]
        return float(self.rdw(text))

    def wf(self, text: str, v: float) -> None:
        try:
            lo, hi = struct.unpack("<HH", struct.pack("<f", float(v)))
        except OverflowError:
            raise PlcError("실수 범위 넘침")
        self._wwords(text, [lo, hi])

    def rd64(self, text: str) -> float:
        """실수 64비트 (연속 4워드)"""
        r = self._ref(text)
        if r[0] in ("k", "e"):
            return float(r[1])
        return struct.unpack("<d", struct.pack("<4H", *self._rwords(text, 4)))[0]

    def wd64(self, text: str, v: float) -> None:
        self._wwords(text, list(struct.unpack("<4H", struct.pack("<d", float(v)))))

    def rq(self, text: str) -> int:
        """64비트 정수 (연속 4워드) — D* 결과용"""
        w = self._rwords(text, 4)
        v = w[0] | w[1] << 16 | w[2] << 32 | w[3] << 48
        return v - (1 << 64) if v >> 63 else v

    def wq(self, text: str, v: int) -> None:
        v &= (1 << 64) - 1
        self._wwords(text, [(v >> s) & 0xFFFF for s in (0, 16, 32, 48)])

    def rs(self, text: str) -> str:
        """문자열: 한 워드에 2글자(아래 바이트 먼저), 00으로 끝"""
        r = self._ref(text)
        if r[0] == "s":
            return r[1]
        out = bytearray()
        for j in range(4096):
            w = self.words.get(self._word_name(r, j), 0) & 0xFFFF
            for b in (w & 0xFF, w >> 8):
                if b == 0:
                    return out.decode("ascii", "replace")
                out.append(b)
        return out.decode("ascii", "replace")

    def ws(self, text: str, s: str) -> None:
        b = s.encode("ascii", "replace") + b"\x00"
        if len(b) % 2:
            b += b"\x00"
        self._wwords(text, [b[j] | b[j + 1] << 8 for j in range(0, len(b), 2)])

    def off(self, text: str, k: int) -> str:
        """연속 장치의 k번째 (D10, 2 → D12 · K4M0, 1 → K4M16)"""
        r = self._ref(text)
        zs = lambda z: "" if z is None else f"Z{z}"
        if r[0] == "word":
            return dev_name(r[1], r[2] + k) + zs(r[3])
        if r[0] == "tc":
            return f"{TC_WORD[r[1]]}{r[2] + k}{zs(r[3])}"
        if r[0] == "digit":
            return f"K{r[1]}" + dev_name(r[2], r[3] + k * r[1] * 4) + zs(r[4])
        if r[0] == "bit":
            return dev_name(r[1], r[2] + k) + zs(r[3])
        raise ValueError(f"연속 장치로 쓸 수 없음: {text}")

    # 예전 이름(화면·연결 코드가 씀)
    def get_bit(self, text: str) -> bool:
        return self.rbit(text)

    def get_word(self, text: str) -> int:
        return self.rw(text)

    def set_bit(self, text: str, v: bool, force: bool = False) -> None:
        self.wbit(text, v)

    def set_word(self, text: str, v: int, force: bool = False) -> None:
        self.ww(text, v)

    def write(self, text: str, value) -> None:
        """바깥(화면·Factory IO·OPC)에서 쓰기. 비트는 bool, 워드는 int"""
        with self.lock:
            k = parse_operand(text)[0]
            if k in ("word", "digit") or (k == "tc" and not isinstance(value, bool)):
                self.ww(text, int(value))
            else:
                self.wbit(text, bool(value))

    def _names(self, text: str) -> list[str]:
        """강제에 쓰는 실제 메모리 이름 (T0 → TS0 접점, D0 → D0)"""
        r = parse_operand(text)
        if r[0] in ("bit", "word"):
            return [dev_name(r[1], r[2] + self._z(r[3]))]
        if r[0] == "tc":
            return [f"{TC_BIT[r[1]]}{r[2]}"]
        if r[0] == "digit":
            return [dev_name(r[2], r[3] + self._z(r[4]) + j) for j in range(r[1] * 4)]
        raise ValueError(f"강제할 수 없는 장치: {text}")

    def force(self, text: str, value) -> None:
        """강제: 이 값으로 고정 — 프로그램(OUT·MOV…)·Factory IO·OPC가 써도 바뀌지 않는다(풀 때까지)"""
        with self.lock:
            names = self._names(text)
            for n in names:
                self.forced.discard(n)
            self.write(text, value)
            self.forced.update(names)

    def unforce(self, text: str | None = None) -> None:
        """강제 풀기 (None이면 모두)"""
        with self.lock:
            if text is None:
                self.forced.clear()
            else:
                for n in self._names(text):
                    self.forced.discard(n)

    def read(self, text: str):
        with self.lock:
            r = parse_operand(text)
            return self.rw(text) if r[0] == "word" else self.rbit(text)

    # ------------------------------------------------------------ 보조
    def _edge(self, i: int, v: bool) -> tuple[bool, bool]:
        prev = self.prev_edge.get(i, False)
        self.prev_edge[i] = v
        return v and not prev, prev and not v

    def _warn(self, msg: str) -> None:
        if len(self.warnings) < 200:
            self.warnings.add(msg)

    def _cmp(self, op: str, ops: list[str]) -> bool:
        base = next(b for b in ("LD", "AND", "OR") if op.startswith(b))
        rest = op[len(base):]
        c = next(c for c in sorted(CMP, key=len, reverse=True) if rest.endswith(c))
        typ = rest[: -len(c)]
        rd = {"": self.rw, "D": self.rdw, "E": self.rf, "ED": self.rd64, "$": self.rs}[typ]
        a, b = rd(ops[0]), rd(ops[1])
        return {"=": a == b, "<>": a != b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[c]

    def _contact(self, i: int, ins: Instruction) -> bool:
        op = ins.op
        ops = [o.text for o in ins.operands]
        if op[-1] in "=<>":
            return self._cmp(op, ops)
        v = self.rbit(ops[0])
        if op in ("LDI", "ANI", "ORI"):
            return not v
        suffix = op[2:] if op.startswith(("LD", "OR")) else op[3:]
        if suffix in ("P", "F", "PI", "FI"):
            rise, fall = self._edge(i, v)
            r = rise if suffix[0] == "P" else fall
            return (not r) if suffix.endswith("I") else r
        return v

    def _update_specials(self, dt_ms: float) -> None:
        t = self.sim_ms
        b = self.bits
        b["SM400"], b["SM401"] = True, False
        b["SM402"], b["SM403"] = self.scan_count == 0, self.scan_count != 0
        b["SM409"] = int(t // 5) % 2 == 1            # 0.01 s 클록
        b["SM410"] = int(t // 50) % 2 == 1           # 0.1 s
        b["SM411"] = int(t // 100) % 2 == 1          # 0.2 s
        b["SM412"] = int(t // 500) % 2 == 1          # 1 s
        b["SM413"] = int(t // 1000) % 2 == 1         # 2 s
        now = datetime.now() + self.clock_offset
        w = self.words
        w["SD210"], w["SD211"], w["SD212"] = now.year, now.month, now.day
        w["SD213"], w["SD214"], w["SD215"] = now.hour, now.minute, now.second
        w["SD216"] = (now.weekday() + 1) % 7
        w["SD520"] = _s16(int(self.scan_time_ms * 10))

    # ------------------------------------------------------------ 스캔
    def scan(self, dt_ms: float | None = None) -> None:
        t0 = time.perf_counter()
        now = time.monotonic()
        if dt_ms is None:
            dt_ms = (now - self._last) * 1000.0
        self._last = now
        if self.stopped_by_program:
            return
        with self.lock:
            self.sim_ms += dt_ms
            self._update_specials(dt_ms)
            self._dt = dt_ms
            self._mc: dict[int, bool] = {}
            self._calls: list[int] = []
            self._fors: list[list[int]] = []
            acc, stack, mps, in_out = False, [], [], True
            instrs, n, i, steps = self.instrs, len(self.instrs), 0, 0
            try:
                while i < n:
                    steps += 1
                    if steps > self.MAX_STEPS:
                        self._warn("한 스캔에 명령이 너무 많이 실행됨 — 무한 반복(FOR/CJ)을 확인하세요")
                        break
                    ins = instrs[i]
                    k = kind(ins.op)
                    nxt = i + 1
                    try:
                        if k in ("label", "note"):
                            in_out = True
                        elif k == "load":
                            if in_out and i not in self.branch_loads:
                                stack, mps = [], []      # 새 회로
                            else:
                                stack.append(acc)        # 같은 회로 안의 새 블록(ANB/ORB로 앞 결과와 합친다)
                            in_out = False
                            acc = self._contact(i, ins)
                            self.contact_state[i] = acc
                        elif k == "and":
                            c = self._contact(i, ins)
                            self.contact_state[i] = c
                            acc = acc and c
                        elif k == "or":
                            c = self._contact(i, ins)
                            self.contact_state[i] = c
                            acc = acc or c
                        elif k == "anb":
                            acc = stack.pop() and acc
                        elif k == "orb":
                            acc = stack.pop() or acc
                        elif k == "mps":
                            mps.append(acc)
                        elif k == "mrd":
                            acc = mps[-1]
                        elif k == "mpp":
                            acc = mps.pop()
                        elif k == "inline":
                            acc = self._inline(i, ins, acc)
                            self.contact_state[i] = acc
                        elif k == "end":
                            break
                        else:
                            in_out = True
                            cond = True if ins.op in UNCONDITIONAL else acc
                            self.power[i] = cond
                            r = self._exec(i, ins, cond)
                            if r is not None:
                                nxt = r
                    except PlcError as e:
                        self.bits["SM0"] = True
                        self.words["SD0"] = 4100
                        self._warn(f"스텝 {i} {ins}: {e}")
                    except (IndexError, ValueError, KeyError, TypeError, ZeroDivisionError, OverflowError) as e:
                        self._warn(f"스텝 {i} {ins}: {e}")
                    i = nxt
            except _Stop:
                self.stopped_by_program = True
                self._warn("STOP 명령으로 PLC가 멈췄습니다 — 초기화하면 다시 돕니다")
            self.scan_count += 1
        self.scan_time_ms = (time.perf_counter() - t0) * 1000.0

    def _inline(self, i: int, ins: Instruction, acc: bool) -> bool:
        op = ins.op
        if op == "INV":
            return not acc
        if op in ("MEP", "MEF"):
            rise, fall = self._edge(i, acc)
            return rise if op == "MEP" else fall
        if op in ("EGP", "EGF"):                       # V 장치에 이전 값을 기억
            v = ins.operands[0].text
            prev = self.rbit(v)
            self.wbit(v, acc)
            return (acc and not prev) if op == "EGP" else (prev and not acc)
        return acc

    def _jump(self, label: str) -> int:
        if label not in self.labels:
            raise ValueError(f"포인터 {label}이(가) 없습니다")
        return self.labels[label]

    def _exec(self, i: int, ins: Instruction, cond: bool):
        op, ops = ins.op, [o.text for o in ins.operands]
        mc_ok = all(self._mc.values()) if self._mc else True

        if op in ("MC", "MCR"):
            n = int(ops[0][1:]) if ops[0].upper().startswith("N") else self.rw(ops[0])
            if op == "MC":
                on = cond and mc_ok
                self._mc[n] = on
                if len(ops) > 1:
                    self.wbit(ops[1], on)
            else:
                for lv in [lv for lv in self._mc if lv >= n]:
                    del self._mc[lv]
            return None
        if not mc_ok:                                  # 마스터 컨트롤 OFF 구간
            if op == "OUT":
                r = parse_operand(ops[0])
                if r[0] == "tc":
                    if r[1] == "T":
                        self._timer(f"{r[2]}", "T", False, 0, 0)
                else:
                    self.wbit(ops[0], False)
            return None

        if op in ("OUT", "OUTH"):
            r = parse_operand(ops[0])
            if r[0] == "tc":
                k = self.rw(ops[1]) if len(ops) > 1 else 0
                num = r[2] + self._z(r[3])
                if r[1] == "C":
                    self._counter(i, num, cond, k)
                else:
                    base = self.HS_TIMER_BASE_MS if op == "OUTH" else self.TIMER_BASE_MS
                    self._timer(str(num), r[1], cond, k, base)
            else:
                self.wbit(ops[0], cond)
            return None
        if op in ("PLS", "PLF", "DELTA", "DELTAP"):
            rise, fall = self._edge(i, cond)
            self.wbit(ops[0], fall if op == "PLF" else rise)
            return None
        if op == "FF":
            rise, _ = self._edge(i, cond)
            if rise:
                self.wbit(ops[0], not self.rbit(ops[0]))
            return None

        h = HANDLERS.get(op)
        pulse = False
        if h is None and op.endswith("P") and op[:-1] in HANDLERS:
            h, pulse = HANDLERS[op[:-1]], True
        if h is None:
            if op in NOOP or (op.endswith("P") and op[:-1] in NOOP):
                if cond:
                    self._warn(f"{op}: 특수 모듈·통신 명령은 시뮬레이션에서 건너뜁니다")
                return None
            self._warn(f"시뮬레이터가 모르는 명령 (스텝 {i}): {ins}")
            return None
        if pulse:
            rise, _ = self._edge(i, cond)
            if not rise:
                return None
        elif not cond:
            return None
        return h(self, ops, i)

    def _timer(self, num: str, typ: str, on: bool, k: int, base_ms: float) -> None:
        cs, cn, key = (f"TS{num}", f"TN{num}", f"T{num}") if typ == "T" else (f"SS{num}", f"SN{num}", f"ST{num}")
        if not on:
            if typ == "T":                               # 보통 타이머는 꺼지면 0, 적산(ST)은 값 유지
                self.timer_acc_ms[key] = 0.0
                self.words[cn] = 0
                self.bits[cs] = False
            return
        a = self.timer_acc_ms.get(key, self.words.get(cn, 0) * base_ms) + self._dt
        self.timer_acc_ms[key] = a
        cur = min(int(a // base_ms), max(k, 0))
        self.words[cn] = _s16(cur)
        self.bits[cs] = cur >= k

    def _counter(self, i: int, n: int, acc: bool, k: int) -> None:
        rise, _ = self._edge(i, acc)
        cur = self.words.get(f"CN{n}", 0)
        if rise and cur < k:
            cur += 1
        self.words[f"CN{n}"] = cur
        self.bits[f"CS{n}"] = cur >= k

    def reset(self) -> None:
        with self.lock:
            self.bits = {k: False for k in self.bits}
            self.words = {k: 0 for k in self.words}
            self.timer_acc_ms.clear()
            self.prev_edge.clear()
            self.contact_state.clear()
            self.power.clear()
            self.warnings.clear()
            self.scan_count = 0
            self.sim_ms = 0.0
            self.stopped_by_program = False
            self.forced.clear()

    def snapshot(self) -> dict:
        with self.lock:
            return {"bits": dict(self.bits), "words": dict(self.words),
                    "contacts": {str(k): v for k, v in self.contact_state.items()},
                    "power": {str(k): v for k, v in self.power.items()},
                    "forced": sorted(self.forced), "scan": self.scan_count,
                    "scan_ms": round(self.scan_time_ms, 3), "warnings": sorted(self.warnings),
                    "stopped": self.stopped_by_program}


# ================================================================ 명령어 표
HANDLERS: dict = {}
NOOP = {"FROM", "TO", "DFRO", "DTO", "RFS", "COM", "CCOM", "SEND", "RECV", "READ", "WRITE", "REQ", "ZPUSH", "ZPOP",
        "UNIRD", "TRACE", "TRACER", "SP.FWRITE", "SP.FREAD", "QDRSET", "QCDSET", "PSTOP", "POFF", "PSCAN", "PLOW",
        "WDT", "DI", "EI", "IMASK", "IRET", "SIMASK", "S.DATERD", "RBMOV", "ZRRD", "ZRWR", "ADRSET", "KEY", "PR",
        "PRC", "LED", "LEDC", "LEDR", "CHKST", "CHK", "CHKCIR", "CHKEND", "SLT", "SLTR", "STRA", "STRAR", "PTRA",
        "PTRAR", "PTRAEXE", "PIDINIT", "PIDCONT", "PIDSTOP", "PIDRUN", "PIDPRMW", "SPCLR", "DATEWR", "NOPLF", "PAGE"}
UNCONDITIONAL = {"MCR", "FOR", "NEXT", "RET", "SRET", "FEND", "IRET", "NOP", "NOPLF", "PAGE", "MC_END"}


def reg(*names):
    def deco(fn):
        for n in names:
            HANDLERS[n] = fn
        return fn
    return deco


def _two_or_three(p: PLC, ops, rd, wr, fn):
    if len(ops) == 2:
        wr(ops[1], fn(rd(ops[1]), rd(ops[0])))
    else:
        wr(ops[2], fn(rd(ops[0]), rd(ops[1])))


def _div(a, b):
    if b == 0:
        raise PlcError("0으로 나누기")
    q = abs(a) // abs(b)
    q = q if (a >= 0) == (b >= 0) else -q
    return q, a - q * b


# ---------------- 시퀀스 · 제어
@reg("SET")
def _set(p, o, i):
    r = parse_operand(o[0])
    if r[0] == "tc":
        p.bits[f"{TC_BIT[r[1]]}{r[2]}"] = True
    else:
        p.wbit(o[0], True)


@reg("RST")
def _rst(p, o, i):
    r = parse_operand(o[0])
    if r[0] == "tc":
        n = r[2] + p._z(r[3])
        p.bits[f"{TC_BIT[r[1]]}{n}"] = False
        p.words[f"{TC_WORD[r[1]]}{n}"] = 0
        p.timer_acc_ms.pop(f"{r[1]}{n}", None)
    elif r[0] in ("word", "digit"):
        p.ww(o[0], 0)
    else:
        p.wbit(o[0], False)


@reg("SFT")
def _sft(p, o, i):
    prev = p.off(o[0], -1)
    p.wbit(o[0], p.rbit(prev))
    p.wbit(prev, False)


@reg("NOP", "NOPLF", "PAGE")
def _nop(p, o, i):
    return None


@reg("STOP")
def _stop(p, o, i):
    raise _Stop()


@reg("CJ", "SCJ", "JMP")
def _cj(p, o, i):
    return p._jump(o[0].upper())


@reg("GOEND")
def _goend(p, o, i):
    return len(p.instrs)


@reg("CALL", "FCALL", "ECALL", "XCALL")
def _call(p, o, i):
    if len(p._calls) > 16:
        raise ValueError("CALL이 너무 깊습니다")
    p._calls.append(i + 1)
    return p._jump(o[0].upper())


@reg("RET", "SRET")
def _ret(p, o, i):
    if not p._calls:
        return len(p.instrs)
    return p._calls.pop()


@reg("FEND")
def _fend(p, o, i):
    return len(p.instrs)


@reg("FOR")
def _for(p, o, i):
    p._fors.append([i + 1, max(p.rw(o[0]), 1) - 1])


@reg("NEXT")
def _next(p, o, i):
    if not p._fors:
        raise ValueError("FOR 없는 NEXT")
    top = p._fors[-1]
    if top[1] > 0:
        top[1] -= 1
        return top[0]
    p._fors.pop()


@reg("BREAK")
def _break(p, o, i):
    if not p._fors:
        raise ValueError("FOR 밖의 BREAK")
    top = p._fors.pop()
    p.ww(o[0], top[1])
    return p._jump(o[1].upper())


# ---------------- 전송
@reg("MOV")
def _mov(p, o, i): p.ww(o[1], p.rw(o[0]))
@reg("DMOV")
def _dmov(p, o, i): p.wdw(o[1], p.rdw(o[0]))
@reg("EMOV")
def _emov(p, o, i): p.wf(o[1], p.rf(o[0]))
@reg("EDMOV")
def _edmov(p, o, i): p.wd64(o[1], p.rd64(o[0]))
@reg("$MOV")
def _smov(p, o, i): p.ws(o[1], p.rs(o[0]))
@reg("CML")
def _cml(p, o, i): p.ww(o[1], ~p.rw(o[0]))
@reg("DCML")
def _dcml(p, o, i): p.wdw(o[1], ~p.rdw(o[0]))


@reg("BMOV")
def _bmov(p, o, i):
    n = p.rw(o[2])
    vals = [p.rw(p.off(o[0], k)) for k in range(n)]
    for k, v in enumerate(vals):
        p.ww(p.off(o[1], k), v)


@reg("FMOV")
def _fmov(p, o, i):
    v = p.rw(o[0])
    for k in range(p.rw(o[2])):
        p.ww(p.off(o[1], k), v)


@reg("DFMOV")
def _dfmov(p, o, i):
    v = p.rdw(o[0])
    for k in range(p.rw(o[2])):
        p.wdw(p.off(o[1], 2 * k), v)


@reg("XCH")
def _xch(p, o, i):
    a, b = p.rw(o[0]), p.rw(o[1])
    p.ww(o[0], b)
    p.ww(o[1], a)


@reg("DXCH")
def _dxch(p, o, i):
    a, b = p.rdw(o[0]), p.rdw(o[1])
    p.wdw(o[0], b)
    p.wdw(o[1], a)


@reg("BXCH")
def _bxch(p, o, i):
    for k in range(p.rw(o[2])):
        a, b = p.off(o[0], k), p.off(o[1], k)
        va, vb = p.rw(a), p.rw(b)
        p.ww(a, vb)
        p.ww(b, va)


@reg("SWAP")
def _swap(p, o, i):
    v = p.rw(o[0]) & 0xFFFF
    p.ww(o[0], ((v & 0xFF) << 8) | (v >> 8))


@reg("DSWAP")
def _dswap(p, o, i):
    for k in (0, 1):
        _swap(p, [p.off(o[0], k)], i)


# ---------------- 사칙연산
@reg("+", "ADD")
def _add(p, o, i): _two_or_three(p, o, p.rw, p.ww, lambda a, b: a + b)
@reg("-", "SUB")
def _sub(p, o, i): _two_or_three(p, o, p.rw, p.ww, lambda a, b: a - b)
@reg("D+", "DADD")
def _dadd(p, o, i): _two_or_three(p, o, p.rdw, p.wdw, lambda a, b: a + b)
@reg("D-", "DSUB")
def _dsub(p, o, i): _two_or_three(p, o, p.rdw, p.wdw, lambda a, b: a - b)


@reg("*", "MUL")
def _mul(p, o, i):
    a, b, d = (o[1], o[0], o[1]) if len(o) == 2 else (o[0], o[1], o[2])
    p.wdw(d, p.rw(a) * p.rw(b))


@reg("/", "DIV")
def _divi(p, o, i):
    a, b, d = (o[1], o[0], o[1]) if len(o) == 2 else (o[0], o[1], o[2])
    q, r = _div(p.rw(a), p.rw(b))
    p.ww(d, q)
    p.ww(p.off(d, 1), r)


@reg("D*", "DMUL")
def _dmul(p, o, i):
    a, b, d = (o[1], o[0], o[1]) if len(o) == 2 else (o[0], o[1], o[2])
    p.wq(d, p.rdw(a) * p.rdw(b))


@reg("D/", "DDIV")
def _ddiv(p, o, i):
    a, b, d = (o[1], o[0], o[1]) if len(o) == 2 else (o[0], o[1], o[2])
    q, r = _div(p.rdw(a), p.rdw(b))
    p.wdw(d, q)
    p.wdw(p.off(d, 2), r)


def _bcd_rw(p, t): return _bcd2bin(p.rw(t) & 0xFFFF)
def _bcd_ww(p, t, v): p.ww(t, _bin2bcd(v))
def _bcd_rdw(p, t): return _bcd2bin(p.rdw(t) & 0xFFFFFFFF)
def _bcd_wdw(p, t, v): p.wdw(t, _bin2bcd(v))


@reg("B+")
def _badd(p, o, i): _two_or_three(p, o, lambda t: _bcd_rw(p, t), lambda t, v: _bcd_ww(p, t, v % 10000), lambda a, b: a + b)
@reg("B-")
def _bsub(p, o, i): _two_or_three(p, o, lambda t: _bcd_rw(p, t), lambda t, v: _bcd_ww(p, t, v % 10000), lambda a, b: a - b)
@reg("DB+")
def _dbadd(p, o, i): _two_or_three(p, o, lambda t: _bcd_rdw(p, t), lambda t, v: _bcd_wdw(p, t, v % 10 ** 8), lambda a, b: a + b)
@reg("DB-")
def _dbsub(p, o, i): _two_or_three(p, o, lambda t: _bcd_rdw(p, t), lambda t, v: _bcd_wdw(p, t, v % 10 ** 8), lambda a, b: a - b)


@reg("B*")
def _bmul(p, o, i):
    v = _bcd_rw(p, o[0]) * _bcd_rw(p, o[1])
    p.wdw(o[2], _bin2bcd(v))


@reg("B/")
def _bdiv(p, o, i):
    q, r = _div(_bcd_rw(p, o[0]), _bcd_rw(p, o[1]))
    _bcd_ww(p, o[2], q)
    _bcd_ww(p, p.off(o[2], 1), r)


@reg("E+")
def _eadd(p, o, i): _two_or_three(p, o, p.rf, p.wf, lambda a, b: a + b)
@reg("E-")
def _esub(p, o, i): _two_or_three(p, o, p.rf, p.wf, lambda a, b: a - b)
@reg("E*")
def _emul(p, o, i): _two_or_three(p, o, p.rf, p.wf, lambda a, b: a * b)


@reg("E/")
def _ediv(p, o, i):
    def f(a, b):
        if b == 0:
            raise PlcError("0으로 나누기")
        return a / b
    _two_or_three(p, o, p.rf, p.wf, f)


@reg("ED+")
def _edadd(p, o, i): _two_or_three(p, o, p.rd64, p.wd64, lambda a, b: a + b)
@reg("ED-")
def _edsub(p, o, i): _two_or_three(p, o, p.rd64, p.wd64, lambda a, b: a - b)
@reg("ED*")
def _edmul(p, o, i): _two_or_three(p, o, p.rd64, p.wd64, lambda a, b: a * b)


@reg("ED/")
def _eddiv(p, o, i):
    def f(a, b):
        if b == 0:
            raise PlcError("0으로 나누기")
        return a / b
    _two_or_three(p, o, p.rd64, p.wd64, f)


@reg("BK+")
def _bkadd(p, o, i):
    for k in range(p.rw(o[3])):
        p.ww(p.off(o[2], k), p.rw(p.off(o[0], k)) + p.rw(o[1] if parse_operand(o[1])[0] in ("k", "e") else p.off(o[1], k)))


@reg("BK-")
def _bksub(p, o, i):
    for k in range(p.rw(o[3])):
        p.ww(p.off(o[2], k), p.rw(p.off(o[0], k)) - p.rw(o[1] if parse_operand(o[1])[0] in ("k", "e") else p.off(o[1], k)))


@reg("$+")
def _sadd(p, o, i):
    if len(o) == 2:
        p.ws(o[1], p.rs(o[1]) + p.rs(o[0]))
    else:
        p.ws(o[2], p.rs(o[0]) + p.rs(o[1]))


@reg("INC")
def _inc(p, o, i): p.ww(o[0], p.rw(o[0]) + 1)
@reg("DEC")
def _dec(p, o, i): p.ww(o[0], p.rw(o[0]) - 1)
@reg("DINC")
def _dinc(p, o, i): p.wdw(o[0], p.rdw(o[0]) + 1)
@reg("DDEC")
def _ddec(p, o, i): p.wdw(o[0], p.rdw(o[0]) - 1)


# ---------------- 변환
@reg("BCD")
def _bcd(p, o, i): p.ww(o[1], _bin2bcd(p.rw(o[0])))
@reg("DBCD")
def _dbcd(p, o, i): p.wdw(o[1], _bin2bcd(p.rdw(o[0])))
@reg("BIN")
def _bin(p, o, i): p.ww(o[1], _bcd2bin(p.rw(o[0]) & 0xFFFF))
@reg("DBIN")
def _dbin(p, o, i): p.wdw(o[1], _bcd2bin(p.rdw(o[0]) & 0xFFFFFFFF))
@reg("FLT", "INT2FLT")
def _flt(p, o, i): p.wf(o[1], float(p.rw(o[0])))
@reg("DFLT")
def _dflt(p, o, i): p.wf(o[1], float(p.rdw(o[0])))
@reg("FLTD")
def _fltd(p, o, i): p.wd64(o[1], float(p.rw(o[0])))
@reg("DFLTD")
def _dfltd(p, o, i): p.wd64(o[1], float(p.rdw(o[0])))


def _round(x: float) -> int:
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


@reg("INT")
def _int(p, o, i):
    v = _round(p.rf(o[0]))
    if not -32768 <= v <= 32767:
        raise PlcError("16비트 범위 넘침")
    p.ww(o[1], v)


@reg("DINT")
def _dint(p, o, i): p.wdw(o[1], _round(p.rf(o[0])))
@reg("INTD")
def _intd(p, o, i): p.ww(o[1], _round(p.rd64(o[0])))
@reg("DINTD")
def _dintd(p, o, i): p.wdw(o[1], _round(p.rd64(o[0])))
@reg("ECON")
def _econ(p, o, i): p.wf(o[1], p.rf(o[0]))
@reg("EDCON", "ECONED")
def _edcon(p, o, i): p.wd64(o[1], p.rf(o[0]))
@reg("EDECON")
def _edecon(p, o, i): p.wf(o[1], p.rd64(o[0]))
@reg("DBL")
def _dbl(p, o, i): p.wdw(o[1], p.rw(o[0]))
@reg("WORD")
def _word(p, o, i): p.ww(o[1], p.rdw(o[0]))
@reg("GRY")
def _gry(p, o, i): v = p.rw(o[0]) & 0xFFFF; p.ww(o[1], v ^ (v >> 1))
@reg("DGRY")
def _dgry(p, o, i): v = p.rdw(o[0]) & 0xFFFFFFFF; p.wdw(o[1], v ^ (v >> 1))


def _gbin(v: int) -> int:
    out = 0
    while v:
        out ^= v
        v >>= 1
    return out


@reg("GBIN")
def _gbin16(p, o, i): p.ww(o[1], _gbin(p.rw(o[0]) & 0xFFFF))
@reg("DGBIN")
def _gbin32(p, o, i): p.wdw(o[1], _gbin(p.rdw(o[0]) & 0xFFFFFFFF))
@reg("NEG")
def _neg(p, o, i): p.ww(o[0], -p.rw(o[0]))
@reg("DNEG")
def _dneg(p, o, i): p.wdw(o[0], -p.rdw(o[0]))
@reg("ENEG")
def _eneg(p, o, i): p.wf(o[0], -p.rf(o[0]))
@reg("EDNEG")
def _edneg(p, o, i): p.wd64(o[0], -p.rd64(o[0]))


@reg("BKBCD")
def _bkbcd(p, o, i):
    for k in range(p.rw(o[2])):
        p.ww(p.off(o[1], k), _bin2bcd(p.rw(p.off(o[0], k))))


@reg("BKBIN")
def _bkbin(p, o, i):
    for k in range(p.rw(o[2])):
        p.ww(p.off(o[1], k), _bcd2bin(p.rw(p.off(o[0], k)) & 0xFFFF))


# ---------------- 논리연산
def _logic(name, fn, width):
    rd = (lambda p: p.rw) if width == 16 else (lambda p: p.rdw)
    wr = (lambda p: p.ww) if width == 16 else (lambda p: p.wdw)

    def h(p, o, i):
        _two_or_three(p, o, rd(p), wr(p), fn)
    HANDLERS[name] = h


for _n, _f in (("AND", lambda a, b: a & b), ("OR", lambda a, b: a | b), ("XOR", lambda a, b: a ^ b),
               ("XNR", lambda a, b: ~(a ^ b))):
    _logic("W" + _n, _f, 16)
    _logic("D" + _n, _f, 32)

    def _bk(p, o, i, f=_f):
        for k in range(p.rw(o[3])):
            src2 = o[1] if parse_operand(o[1])[0] in ("k", "e") else p.off(o[1], k)
            p.ww(p.off(o[2], k), f(p.rw(p.off(o[0], k)), p.rw(src2)))
    HANDLERS["BK" + _n] = _bk


# ---------------- 회전 · 시프트
def _rot(p, o, width, left, carry):
    rd, wr = (p.rw, p.ww) if width == 16 else (p.rdw, p.wdw)
    mask = (1 << width) - 1
    v = rd(o[0]) & mask
    n = p.rw(o[1]) % (width + (1 if carry else 0) or 1)
    c = int(p.bits.get("SM700", False))
    for _ in range(n):
        if carry:
            if left:
                nc, v = v >> (width - 1), ((v << 1) | c) & mask
            else:
                nc, v = v & 1, (v >> 1) | (c << (width - 1))
            c = nc
        else:
            if left:
                c, v = v >> (width - 1), ((v << 1) | (v >> (width - 1))) & mask
            else:
                c, v = v & 1, (v >> 1) | ((v & 1) << (width - 1))
    wr(o[0], v)
    p.bits["SM700"] = bool(c)


for _nm, _w, _l, _c in (("ROR", 16, False, False), ("ROL", 16, True, False), ("RCR", 16, False, True), ("RCL", 16, True, True),
                        ("DROR", 32, False, False), ("DROL", 32, True, False), ("DRCR", 32, False, True), ("DRCL", 32, True, True)):
    HANDLERS[_nm] = (lambda w, l, c: lambda p, o, i: _rot(p, o, w, l, c))(_w, _l, _c)


@reg("SFR")
def _sfr(p, o, i): p.ww(o[0], (p.rw(o[0]) & 0xFFFF) >> (p.rw(o[1]) & 15))
@reg("SFL")
def _sfl(p, o, i): p.ww(o[0], (p.rw(o[0]) << (p.rw(o[1]) & 15)) & 0xFFFF)
@reg("DSFR")
def _dsfr(p, o, i):
    n = p.rw(o[1])
    vals = [p.rw(p.off(o[0], k)) for k in range(n)]
    for k in range(n):
        p.ww(p.off(o[0], k), vals[k + 1] if k + 1 < n else 0)


@reg("DSFL")
def _dsfl(p, o, i):
    n = p.rw(o[1])
    vals = [p.rw(p.off(o[0], k)) for k in range(n)]
    for k in range(n):
        p.ww(p.off(o[0], k), vals[k - 1] if k > 0 else 0)


@reg("BSFR")
def _bsfr(p, o, i):
    n = p.rw(o[1])
    vals = [p.rbit(p.off(o[0], k)) for k in range(n)]
    for k in range(n):
        p.wbit(p.off(o[0], k), vals[k + 1] if k + 1 < n else False)


@reg("BSFL")
def _bsfl(p, o, i):
    n = p.rw(o[1])
    vals = [p.rbit(p.off(o[0], k)) for k in range(n)]
    for k in range(n):
        p.wbit(p.off(o[0], k), vals[k - 1] if k > 0 else False)


# ---------------- 비트 처리
@reg("BSET")
def _bset(p, o, i): p.ww(o[0], (p.rw(o[0]) & 0xFFFF) | (1 << (p.rw(o[1]) & 15)))
@reg("BRST")
def _brst(p, o, i): p.ww(o[0], (p.rw(o[0]) & 0xFFFF) & ~(1 << (p.rw(o[1]) & 15)))
@reg("TEST")
def _test(p, o, i): p.wbit(o[2], bool((p.rw(o[0]) >> (p.rw(o[1]) & 15)) & 1))
@reg("DTEST")
def _dtest(p, o, i): p.wbit(o[2], bool((p.rdw(o[0]) >> (p.rw(o[1]) & 31)) & 1))


@reg("BKRST")
def _bkrst(p, o, i):
    for k in range(p.rw(o[1])):
        _rst(p, [p.off(o[0], k)], i)


# ---------------- 데이터 처리
@reg("SER")
def _ser(p, o, i):
    key, n = p.rw(o[0]), p.rw(o[3])
    hits = [k for k in range(n) if p.rw(p.off(o[1], k)) == key]
    p.ww(o[2], hits[0] + 1 if hits else 0)
    p.ww(p.off(o[2], 1), len(hits))


@reg("DSER")
def _dser(p, o, i):
    key, n = p.rdw(o[0]), p.rw(o[3])
    hits = [k for k in range(n) if p.rdw(p.off(o[1], 2 * k)) == key]
    p.ww(o[2], hits[0] + 1 if hits else 0)
    p.ww(p.off(o[2], 1), len(hits))


@reg("SUM")
def _sum(p, o, i): p.ww(o[1], bin(p.rw(o[0]) & 0xFFFF).count("1"))
@reg("DSUM")
def _dsum(p, o, i): p.ww(o[1], bin(p.rdw(o[0]) & 0xFFFFFFFF).count("1"))


@reg("DECO")
def _deco(p, o, i):
    n = p.rw(o[2])
    v = (p.rw(o[0]) & 0xFFFF) & ((1 << n) - 1)
    r = parse_operand(o[1])
    if r[0] == "bit":
        for k in range(1 << n):
            p.wbit(p.off(o[1], k), k == v)
    else:
        for k in range(max(1, (1 << n) // 16)):
            word = 0
            if v // 16 == k:
                word = 1 << (v % 16)
            p.ww(p.off(o[1], k), word)


@reg("ENCO")
def _enco(p, o, i):
    n = p.rw(o[2])
    r = parse_operand(o[0])
    if r[0] == "bit":
        bits = [p.rbit(p.off(o[0], k)) for k in range(1 << n)]
    else:
        bits = []
        for k in range(max(1, (1 << n) // 16)):
            w = p.rw(p.off(o[0], k)) & 0xFFFF
            bits += [bool(w >> b & 1) for b in range(16)]
        bits = bits[: 1 << n]
    on = [k for k, b in enumerate(bits) if b]
    if not on:
        raise PlcError("ENCO: 켜진 비트가 없음")
    p.ww(o[1], on[-1])


_SEG = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x27, 0x7F, 0x6F, 0x77, 0x7C, 0x39, 0x5E, 0x79, 0x71]


@reg("SEG")
def _seg(p, o, i): p.ww(o[1], _SEG[p.rw(o[0]) & 0xF])


@reg("DIS")
def _dis(p, o, i):
    v = p.rw(o[0]) & 0xFFFF
    for k in range(p.rw(o[2])):
        p.ww(p.off(o[1], k), (v >> (4 * k)) & 0xF)


@reg("UNI")
def _uni(p, o, i):
    v = 0
    for k in range(p.rw(o[2])):
        v |= (p.rw(p.off(o[0], k)) & 0xF) << (4 * k)
    p.ww(o[1], v)


@reg("NDIS")
def _ndis(p, o, i):                      # s의 비트를 s2에 적힌 비트 수씩 나눔
    src = p.rw(o[0]) & 0xFFFF
    sh, k = 0, 0
    while True:
        w = p.rw(p.off(o[2], k)) if k < 16 else 0
        if w == 0:
            break
        p.ww(p.off(o[1], k), (src >> sh) & ((1 << w) - 1))
        sh += w
        k += 1


@reg("NUNI")
def _nuni(p, o, i):
    v, sh, k = 0, 0, 0
    while k < 16:
        w = p.rw(p.off(o[2], k))
        if w == 0:
            break
        v |= (p.rw(p.off(o[0], k)) & ((1 << w) - 1)) << sh
        sh += w
        k += 1
    p.ww(o[1], v)


@reg("WTOB")
def _wtob(p, o, i):
    for k in range(p.rw(o[2])):
        w = p.rw(p.off(o[0], k // 2)) & 0xFFFF
        p.ww(p.off(o[1], k), (w >> (8 * (k % 2))) & 0xFF)


@reg("BTOW")
def _btow(p, o, i):
    n = p.rw(o[2])
    for k in range((n + 1) // 2):
        lo = p.rw(p.off(o[0], 2 * k)) & 0xFF
        hi = p.rw(p.off(o[0], 2 * k + 1)) & 0xFF if 2 * k + 1 < n else 0
        p.ww(p.off(o[1], k), lo | hi << 8)


def _maxmin(p, o, width, pick):
    n = p.rw(o[2])
    rd = p.rw if width == 16 else p.rdw
    step = 1 if width == 16 else 2
    vals = [rd(p.off(o[0], k * step)) for k in range(n)]
    best = pick(vals)
    (p.ww if width == 16 else p.wdw)(o[1], best)
    p.ww(p.off(o[1], step), vals.index(best) + 1)
    p.ww(p.off(o[1], step + 1), vals.count(best))


@reg("MAX")
def _max(p, o, i): _maxmin(p, o, 16, max)
@reg("MIN")
def _min(p, o, i): _maxmin(p, o, 16, min)
@reg("DMAX")
def _dmax(p, o, i): _maxmin(p, o, 32, max)
@reg("DMIN")
def _dmin(p, o, i): _maxmin(p, o, 32, min)


@reg("SORT", "DSORT")
def _sort(p, o, i):
    # SORT s1 n s2 d1 d2 — 한 스캔에 다 정렬하고 끝 비트(d1)를 켠다. SM703: 0 오름차순 / 1 내림차순
    n = p.rw(o[1])
    vals = sorted((p.rw(p.off(o[0], k)) for k in range(n)), reverse=p.bits.get("SM703", False))
    for k, v in enumerate(vals):
        p.ww(p.off(o[0], k), v)
    if len(o) > 3:
        p.wbit(o[3], True)


@reg("WSUM")
def _wsum(p, o, i): p.wdw(o[1], sum(p.rw(p.off(o[0], k)) for k in range(p.rw(o[2]))))
@reg("DWSUM")
def _dwsum(p, o, i): p.wq(o[1], sum(p.rdw(p.off(o[0], 2 * k)) for k in range(p.rw(o[2]))))


@reg("MEAN")
def _mean(p, o, i):
    n = p.rw(o[2])
    if n <= 0:
        raise PlcError("MEAN 개수 0")
    p.ww(o[1], int(sum(p.rw(p.off(o[0], k)) for k in range(n)) / n))


@reg("DMEAN")
def _dmean(p, o, i):
    n = p.rw(o[2])
    if n <= 0:
        raise PlcError("DMEAN 개수 0")
    p.wdw(o[1], int(sum(p.rdw(p.off(o[0], 2 * k)) for k in range(n)) / n))


# ---------------- 테이블 (FIFO)
@reg("FIFW")
def _fifw(p, o, i):                       # FIFW s d : d=개수, d+1.. 데이터
    cnt = p.rw(o[1])
    p.ww(p.off(o[1], cnt + 1), p.rw(o[0]))
    p.ww(o[1], cnt + 1)


@reg("FIFR")
def _fifr(p, o, i):                       # FIFR d s : 가장 오래된 것을 꺼냄
    cnt = p.rw(o[1])
    if cnt <= 0:
        raise PlcError("FIFR: 테이블이 비었음")
    p.ww(o[0], p.rw(p.off(o[1], 1)))
    for k in range(1, cnt):
        p.ww(p.off(o[1], k), p.rw(p.off(o[1], k + 1)))
    p.ww(p.off(o[1], cnt), 0)
    p.ww(o[1], cnt - 1)


@reg("FPOP")
def _fpop(p, o, i):                       # FPOP d s : 가장 새것을 꺼냄
    cnt = p.rw(o[1])
    if cnt <= 0:
        raise PlcError("FPOP: 테이블이 비었음")
    p.ww(o[0], p.rw(p.off(o[1], cnt)))
    p.ww(p.off(o[1], cnt), 0)
    p.ww(o[1], cnt - 1)


@reg("FINS")
def _fins(p, o, i):                       # FINS s d n : n번째(1~) 자리에 끼워 넣기
    cnt, pos = p.rw(o[1]), p.rw(o[2])
    pos = max(1, min(pos, cnt + 1))
    for k in range(cnt, pos - 1, -1):
        p.ww(p.off(o[1], k + 1), p.rw(p.off(o[1], k)))
    p.ww(p.off(o[1], pos), p.rw(o[0]))
    p.ww(o[1], cnt + 1)


@reg("FDEL")
def _fdel(p, o, i):                       # FDEL d s n : n번째를 꺼내 지움
    cnt, pos = p.rw(o[1]), p.rw(o[2])
    if not 1 <= pos <= cnt:
        raise PlcError("FDEL: 자리 번호가 범위를 벗어남")
    p.ww(o[0], p.rw(p.off(o[1], pos)))
    for k in range(pos, cnt):
        p.ww(p.off(o[1], k), p.rw(p.off(o[1], k + 1)))
    p.ww(p.off(o[1], cnt), 0)
    p.ww(o[1], cnt - 1)


# ---------------- 특수 함수 (실수)
def _ef(fn, double=False):
    def h(p, o, i):
        rd, wr = (p.rd64, p.wd64) if double else (p.rf, p.wf)
        try:
            wr(o[1], fn(rd(o[0])))
        except (ValueError, OverflowError):
            raise PlcError("함수 계산 범위 오류")
    return h


for _nm, _fn in (("SIN", math.sin), ("COS", math.cos), ("TAN", math.tan), ("ASIN", math.asin), ("ACOS", math.acos),
                 ("ATAN", math.atan), ("RAD", math.radians), ("DEG", math.degrees), ("SQR", math.sqrt),
                 ("EXP", math.exp), ("LOG", math.log), ("LOG10", math.log10)):
    HANDLERS[_nm] = _ef(_fn)
    HANDLERS[_nm + "D"] = _ef(_fn, True)
HANDLERS["ESQRT"] = HANDLERS["SQR"]
HANDLERS["EDSQRT"] = HANDLERS["SQRD"]


@reg("POW")
def _pow(p, o, i):
    try:
        p.wf(o[2], math.pow(p.rf(o[0]), p.rf(o[1])))
    except (ValueError, OverflowError):
        raise PlcError("POW 범위 오류")


@reg("POWD")
def _powd(p, o, i):
    try:
        p.wd64(o[2], math.pow(p.rd64(o[0]), p.rd64(o[1])))
    except (ValueError, OverflowError):
        raise PlcError("POWD 범위 오류")


@reg("SQRT")
def _isqrt(p, o, i):
    v = p.rw(o[0])
    if v < 0:
        raise PlcError("음수의 제곱근")
    p.ww(o[1], int(math.isqrt(v)))


@reg("RND")
def _rnd(p, o, i): p.ww(o[0], random.randint(0, 32767))


@reg("SRND")
def _srnd(p, o, i): random.seed(p.rw(o[0]))


def _limit(rd, wr):
    def h(p, o, i):
        lo, hi, v = rd(p)(o[0]), rd(p)(o[1]), rd(p)(o[2])
        wr(p)(o[3], lo if v < lo else hi if v > hi else v)
    return h


def _band(rd, wr):
    def h(p, o, i):
        lo, hi, v = rd(p)(o[0]), rd(p)(o[1]), rd(p)(o[2])
        wr(p)(o[3], 0 if lo <= v <= hi else (v - lo if v < lo else v - hi))
    return h


def _zone(rd, wr):
    def h(p, o, i):
        neg, pos, v = rd(p)(o[0]), rd(p)(o[1]), rd(p)(o[2])
        wr(p)(o[3], 0 if v == 0 else (v + pos if v > 0 else v + neg))
    return h


_R16, _W16 = (lambda p: p.rw), (lambda p: p.ww)
_R32, _W32 = (lambda p: p.rdw), (lambda p: p.wdw)
HANDLERS.update({"LIMIT": _limit(_R16, _W16), "DLIMIT": _limit(_R32, _W32), "BAND": _band(_R16, _W16),
                 "DBAND": _band(_R32, _W32), "ZONE": _zone(_R16, _W16), "DZONE": _zone(_R32, _W32)})


@reg("SCL")
def _scl(p, o, i):
    # SCL s1 s2 d : s2 = 점 개수 n, 이어서 (x1,y1),(x2,y2)… — 선형 보간
    x = p.rw(o[0])
    n = p.rw(o[1])
    pts = [(p.rw(p.off(o[1], 1 + 2 * k)), p.rw(p.off(o[1], 2 + 2 * k))) for k in range(n)]
    if n < 2:
        raise PlcError("SCL: 점이 2개 이상 필요")
    pts.sort()
    x = min(max(x, pts[0][0]), pts[-1][0])
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        if x1 <= x <= x2:
            p.ww(o[2], y1 if x2 == x1 else round(y1 + (y2 - y1) * (x - x1) / (x2 - x1)))
            return


# ---------------- 문자열
@reg("LEN")
def _len(p, o, i): p.ww(o[1], len(p.rs(o[0])))
@reg("BINDA")
def _binda(p, o, i): p.ws(o[1], f"{p.rw(o[0]):+06d}".replace("+", " "))
@reg("DBINDA")
def _dbinda(p, o, i): p.ws(o[1], f"{p.rdw(o[0]):+011d}".replace("+", " "))
@reg("BINHA")
def _binha(p, o, i): p.ws(o[1], f"{p.rw(o[0]) & 0xFFFF:04X}")
@reg("DBINHA")
def _dbinha(p, o, i): p.ws(o[1], f"{p.rdw(o[0]) & 0xFFFFFFFF:08X}")
@reg("BCDDA")
def _bcdda(p, o, i): p.ws(o[1], f"{p.rw(o[0]) & 0xFFFF:04X}")


@reg("DABIN")
def _dabin(p, o, i):
    try:
        p.ww(o[1], int(p.rs(o[0]).strip() or "0"))
    except ValueError:
        raise PlcError("DABIN: 숫자 문자열이 아님")


@reg("DDABIN")
def _ddabin(p, o, i):
    try:
        p.wdw(o[1], int(p.rs(o[0]).strip() or "0"))
    except ValueError:
        raise PlcError("DDABIN: 숫자 문자열이 아님")


@reg("HABIN")
def _habin(p, o, i):
    try:
        p.ww(o[1], int(p.rs(o[0]).strip() or "0", 16))
    except ValueError:
        raise PlcError("HABIN: 16진 문자열이 아님")


@reg("STR")
def _str(p, o, i):                         # STR s1 s2 d : s1 = (전체 자리, 소수 자리), s2 = 값
    total, dec = p.rw(o[0]), p.rw(p.off(o[0], 1))
    v = p.rw(o[1]) / (10 ** dec)
    p.ws(o[2], f"{v:{total}.{dec}f}")


@reg("VAL")
def _val(p, o, i):
    s = p.rs(o[0]).strip()
    try:
        x = float(s)
    except ValueError:
        raise PlcError("VAL: 숫자 문자열이 아님")
    dec = len(s.split(".")[1]) if "." in s else 0
    p.ww(o[1], len(s))
    p.ww(p.off(o[1], 1), dec)
    p.ww(o[2], round(x * 10 ** dec))


@reg("ESTR")
def _estr(p, o, i): p.ws(o[-1], f"{p.rf(o[0]):g}")


@reg("EVAL")
def _eval(p, o, i):
    try:
        p.wf(o[1], float(p.rs(o[0]).strip()))
    except ValueError:
        raise PlcError("EVAL: 숫자 문자열이 아님")


@reg("ASC")
def _asc(p, o, i): p.ws(o[1], p.rs(o[0]))


@reg("LEFT")
def _left(p, o, i): p.ws(o[1], p.rs(o[0])[: p.rw(o[2])])


@reg("RIGHT")
def _right(p, o, i):
    n = p.rw(o[2])
    p.ws(o[1], p.rs(o[0])[-n:] if n else "")


@reg("MIDR")
def _midr(p, o, i):                        # MIDR s1 d s2 : s2 = 시작(1~), s2+1 = 글자 수
    start, n = p.rw(o[2]), p.rw(p.off(o[2], 1))
    p.ws(o[1], p.rs(o[0])[start - 1: start - 1 + n] if n >= 0 else p.rs(o[0])[start - 1:])


@reg("MIDW")
def _midw(p, o, i):
    start, n = p.rw(o[2]), p.rw(p.off(o[2], 1))
    dst, src = list(p.rs(o[1])), p.rs(o[0])[:n]
    while len(dst) < start - 1 + len(src):
        dst.append(" ")
    dst[start - 1: start - 1 + len(src)] = list(src)
    p.ws(o[1], "".join(dst))


@reg("INSTR")
def _instr(p, o, i):                       # INSTR s1 s2 d n : s2에서 n번째 글자부터 s1 찾기
    start = p.rw(o[3]) if len(o) > 3 else 1
    pos = p.rs(o[1]).find(p.rs(o[0]), max(start - 1, 0))
    p.ww(o[2], pos + 1 if pos >= 0 else 0)


@reg("STRINS")
def _strins(p, o, i):
    s, d, pos = p.rs(o[0]), p.rs(o[1]), p.rw(o[2])
    p.ws(o[1], d[: pos - 1] + s + d[pos - 1:])


@reg("STRDEL")
def _strdel(p, o, i):
    d, pos, n = p.rs(o[0]), p.rw(o[1]), p.rw(o[2])
    p.ws(o[0], d[: pos - 1] + d[pos - 1 + n:])


# ---------------- 시계
@reg("DATERD")
def _daterd(p, o, i):
    now = datetime.now() + p.clock_offset
    for k, v in enumerate((now.year, now.month, now.day, now.hour, now.minute, now.second, (now.weekday() + 1) % 7)):
        p.ww(p.off(o[0], k), v)


@reg("DATEWR")
def _datewr(p, o, i):
    v = [p.rw(p.off(o[0], k)) for k in range(6)]
    try:
        p.clock_offset = datetime(*v) - datetime.now()
    except ValueError:
        raise PlcError("DATEWR: 잘못된 날짜")


@reg("SECOND")
def _second(p, o, i): p.wdw(o[1], p.rw(o[0]) * 3600 + p.rw(p.off(o[0], 1)) * 60 + p.rw(p.off(o[0], 2)))


@reg("HOUR")
def _hour(p, o, i):
    s = p.rdw(o[0])
    p.ww(o[1], s // 3600)
    p.ww(p.off(o[1], 1), s % 3600 // 60)
    p.ww(p.off(o[1], 2), s % 60)


@reg("DATE+", "DATE-")
def _datepm(p, o, i):
    h1 = p.rw(o[0]) * 3600 + p.rw(p.off(o[0], 1)) * 60 + p.rw(p.off(o[0], 2))
    h2 = p.rw(o[1]) * 3600 + p.rw(p.off(o[1], 1)) * 60 + p.rw(p.off(o[1], 2))
    s = (h1 + h2) % 86400 if p.instrs[i].op.startswith("DATE+") else (h1 - h2) % 86400
    p.ww(o[2], s // 3600)
    p.ww(p.off(o[2], 1), s % 3600 // 60)
    p.ww(p.off(o[2], 2), s % 60)


# ---------------- 인덱스 레지스터 보관 · 기타
@reg("ALT")
def _alt(p, o, i): p.wbit(o[0], not p.rbit(o[0]))


SPECIAL_OUTPUTS = {"OUT", "OUTH", "PLS", "PLF", "FF", "DELTA", "DELTAP", "MC", "MCR"}


def is_supported(op: str) -> bool:
    if op in HANDLERS or op in SPECIAL_OUTPUTS or op in NOOP:
        return True
    return op.endswith("P") and (op[:-1] in HANDLERS or op[:-1] in NOOP)


def supported_list() -> list[str]:
    return sorted(set(HANDLERS) | SPECIAL_OUTPUTS)


def unsupported(instrs: list[Instruction]) -> list[tuple[int, str]]:
    """시뮬레이터가 모르는 명령 (스텝, 명령)"""
    out = []
    for i, ins in enumerate(instrs):
        k = kind(ins.op)
        if k == "output" and not is_supported(ins.op):
            out.append((i, ins.op))
        elif k in ("load", "and", "or") and not ins.operands:
            out.append((i, ins.op + " (장치 없음)"))
    return out
