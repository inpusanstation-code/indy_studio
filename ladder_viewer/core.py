"""ST2 래더 뷰어 핵심: 래더 읽기 · 회로 해설 · 작업본 비교 · GX Works2 CSV 쓰기 · PLC 값 읽기(읽기 전용).

래더 읽기는 inpusanstation-code/gxw-projector의 gxw_ladder에서 가져왔다(gxw.py·decoder.py·ladder.py·ilcsv.py·plc.py).
PLC에는 아무것도 쓰지 않는다: 값은 Studio 중계 파일(plc30.dat)이나 MC 프로토콜 '일괄 읽기(0401)'로만 읽는다.

명령줄(Claude가 래더를 볼 때):
    python core.py dump [프로그램]        회로마다 명령·해설·코멘트
    python core.py work  프로그램         작업본(work/프로그램.txt) 만들기
    python core.py diff [프로그램]        작업본과 원본의 다른 회로
    python core.py export [프로그램]      out/프로그램.csv (GX Works2 CSV 파일 읽기용)
    python core.py values X10 D200 ...    지금 PLC 값
"""
from __future__ import annotations

import csv
import difflib
import io
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from pathlib import Path

from gxw_ladder.decoder import Instruction, Operand
from gxw_ladder.ilcsv import gxw2_csv_bytes_ko, load_il, parse_il_text
from gxw_ladder.ladder import build_ladder, kind, layout_rung

BASE = Path(__file__).resolve().parent
CFG_PATH = BASE / "config.json"
WORK = BASE / "work"
OUT = BASE / "out"
DEFAULT_CFG = {
    "source": str(BASE / "data"),          # .gxw 파일 또는 GX Works2 CSV가 든 폴더
    "comments": str(BASE / "data" / "ST2_디바이스코멘트.csv"),
    "cpu": "Q03UDV",
    "values": "relay",                      # relay | mc | off
    "relay_path": r"\\192.168.3.36\ST2_HMI\plc30.dat",
    "mc_host": "192.168.3.30",
    "mc_port": 5012,
    "port": 8780,
}


def load_cfg() -> dict:
    cfg = dict(DEFAULT_CFG)
    if CFG_PATH.exists():
        try:
            cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    for k in ("source", "comments"):          # 폴더를 옮겨 옛 경로가 없으면 이 폴더 data\ 로
        if cfg.get(k) and not Path(cfg[k]).exists():          # 빈칸은 그대로(다른 PLC를 볼 때 코멘트 없음)
            cfg[k] = DEFAULT_CFG[k]
    return cfg


def save_cfg(cfg: dict) -> None:
    CFG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- 원본 읽기
def source_mtime(src: str) -> float:
    p = Path(src)
    if p.is_dir():
        return max([f.stat().st_mtime for f in p.glob("*.csv")] + [0.0])
    return p.stat().st_mtime if p.exists() else 0.0


def is_program_csv(p: Path) -> bool:
    try:
        head = p.read_bytes()[:600]
        text = head.decode("utf-16") if head[:2] in (b"\xff\xfe", b"\xfe\xff") else head.decode("utf-8", "ignore")
    except (OSError, UnicodeDecodeError):
        return False
    return ("명령" in text and "디바이스" in text) or ("Instruction" in text and "Device" in text)


def load_source(src: str) -> dict:
    """{name, cpu, programs: {이름: [Instruction]}, unknown: [...]}"""
    p = Path(src)
    if p.is_dir():
        progs = {}
        for f in sorted(p.glob("*.csv")):
            if is_program_csv(f):
                progs[f.stem] = load_il(f)
        return {"name": p.name, "cpu": "Q03UDV", "programs": progs, "unknown": [], "kind": "csv 폴더"}
    if p.suffix.lower() == ".gxw":
        from gxw_ladder.gxw import load_gxw
        proj = load_gxw(p)
        alias = {"ST2_SOLO": "DUMMY_MAIN", "DUMMY": "DUMMY_MAIN"}    # 작업본·시뮬레이터 이름에 맞춤
        progs = {alias.get(pr.name.upper(), pr.name): pr.instructions for pr in proj.programs}
        unk = sorted({i.op for ins in progs.values() for i in ins if not i.known})
        return {"name": proj.name or p.stem, "cpu": proj.cpu, "programs": progs, "unknown": unk, "kind": "gxw"}
    if p.suffix.lower() in (".csv", ".txt", ".il"):
        return {"name": p.stem, "cpu": "Q03UDV", "programs": {p.stem: load_il(p)}, "unknown": [], "kind": "csv"}
    raise ValueError(f"읽을 수 없는 파일: {src}")


def load_comments(path: str) -> dict[str, str]:
    """GX Works2 디바이스 코멘트 CSV ("디바이스명" "코멘트")"""
    out: dict[str, str] = {}
    p = Path(path) if path else None
    if not p or not p.exists():
        return out
    raw = p.read_bytes()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig", "replace")
    delim = "\t" if "\t" in text else ","
    for row in csv.reader(io.StringIO(text), delimiter=delim):
        if len(row) >= 2 and row[0].strip() and row[0].strip() not in ("COMMENT", "디바이스명", "Device Name"):
            out[row[0].strip().upper()] = row[1].strip()
    return out


# ---------------------------------------------------------------- 작업본 (Claude가 고치는 글)
def to_text(instrs: list[Instruction]) -> str:
    return "".join(str(i) + "\n" for i in instrs)


def work_path(prog: str) -> Path:
    return WORK / f"{prog}.txt"


def load_work(prog: str) -> list[Instruction] | None:
    p = work_path(prog)
    return parse_il_text(p.read_text(encoding="utf-8")) if p.exists() else None


def make_work(prog: str, instrs: list[Instruction], force: bool = False) -> Path:
    WORK.mkdir(exist_ok=True)
    p = work_path(prog)
    if p.exists() and not force:
        return p
    head = (f"; {prog} 작업본 — 한 줄에 명령 하나 (LD X10 / MOV K1 D200 / NOTE \"설명\")\n"
            "; ';' 뒤는 메모. 고친 뒤 뷰어의 [CSV 만들기]로 GX Works2용 CSV를 만든다\n")
    p.write_text(head + to_text(instrs), encoding="utf-8")
    return p


# ---------------------------------------------------------------- 회로 해설 (규칙으로 만드는 한 줄)
_CMP_RE = re.compile(r"^(LD|AND|OR)(D|E|ED|\$)?(=|<>|>=|<=|>|<)$")
_CMP_KO = {"=": "=", "<>": "≠", ">=": "≥", "<=": "≤", ">": ">", "<": "<"}


def _dev(t: str, comments: dict) -> str:
    c = comments.get(t.upper())
    return f"{t}({c})" if c else t


def contact_text(ins: Instruction, comments: dict) -> str:
    op = ins.op
    ops = [o.text for o in ins.operands]
    m = _CMP_RE.match(op)
    if m and len(ops) >= 2:
        return f"{_dev(ops[0], comments)} {_CMP_KO[m.group(3)]} {_dev(ops[1], comments)}"
    d = _dev(ops[0], comments) if ops else ""
    if op in ("LDI", "ANI", "ORI"):
        return f"{d} 꺼짐"
    if op in ("LDP", "ANDP", "ORP"):
        return f"{d} 켜지는 순간"
    if op in ("LDF", "ANDF", "ORF"):
        return f"{d} 꺼지는 순간"
    if op in ("LDPI", "ANDPI", "ORPI", "LDFI", "ANDFI", "ORFI"):
        return f"{d} ({op})"
    if op == "INV":
        return "(앞 조건 반전)"
    if op in ("MEP", "MEF", "EGP", "EGF"):
        return "(앞 조건이 " + ("켜지는" if op in ("MEP", "EGP") else "꺼지는") + " 순간)"
    return f"{d} 켜짐"


def cond_text(el, instrs, comments, top=True) -> str:
    from gxw_ladder.ladder import Contact, Parallel, Series
    if isinstance(el, Contact):
        return contact_text(instrs[el.idx], comments)
    if isinstance(el, Series):
        return " 그리고 ".join(cond_text(e, instrs, comments, False) for e in el.items)
    s = " 또는 ".join(cond_text(e, instrs, comments, False) for e in el.items)
    return s if top else f"({s})"


def action_text(ins: Instruction, comments: dict) -> str:
    op, ops = ins.op, [o.text for o in ins.operands]
    D = lambda i: _dev(ops[i], comments) if i < len(ops) else "?"   # noqa: E731
    if op == "OUT":
        if len(ops) >= 2:
            return f"타이머/카운터 {D(0)} 동작 (설정 {ops[1]})"
        return f"{D(0)} 켬 (조건이 꺼지면 꺼짐)"
    if op == "SET":
        return f"{D(0)} 켜 둠 (SET)"
    if op == "RST":
        return f"{D(0)} 끔/0 (RST)"
    if op in ("PLS", "PLF"):
        return f"{D(0)} 한 스캔만 켬 ({op})"
    if op in ("MOV", "MOVP", "DMOV", "DMOVP"):
        return f"{D(1)} ← {D(0)}"
    if op in ("BMOV", "BMOVP"):
        return f"{D(1)}부터 {ops[2] if len(ops) > 2 else '?'}개 ← {D(0)}부터 복사"
    if op in ("FMOV", "FMOVP"):
        return f"{D(1)}부터 {ops[2] if len(ops) > 2 else '?'}개를 {D(0)}로 채움"
    if op in ("INC", "INCP"):
        return f"{D(0)} 1 증가"
    if op in ("DEC", "DECP"):
        return f"{D(0)} 1 감소"
    if op in ("ZRST", "ZRSTP"):
        return f"{D(0)} ~ {D(1)} 모두 끔/0"
    if op in ("+", "+P", "-", "-P", "*", "*P", "/", "/P") and len(ops) == 3:
        return f"{D(2)} ← {D(0)} {op[0]} {D(1)}"
    if op in ("+", "+P", "-", "-P") and len(ops) == 2:
        return f"{D(1)} ← {D(1)} {op[0]} {D(0)}"
    if op == "END":
        return "프로그램 끝"
    return str(ins)


def explain(rung, instrs, comments) -> str:
    first = instrs[rung.first]
    k = kind(first.op)
    if k == "note":
        return "설명문: " + (first.operands[0].text.strip('"') if first.operands else "")
    if k == "label":
        return f"점프 목적지 {first.op}"
    if k == "end":
        return "프로그램 끝"
    trunk = cond_text(_series(rung.trunk), instrs, comments) if rung.trunk else ""
    lines = [f"조건: {trunk}" if trunk else "조건: 항상"]
    for ser, oi in rung.branches:
        c = cond_text(_series(ser), instrs, comments) if ser else ""
        lines.append(f"  → {'(그리고 ' + c + ') ' if c else ''}{action_text(instrs[oi], comments)}")
    return "\n".join(lines)


def _series(items):
    from gxw_ladder.ladder import Series
    return items[0] if len(items) == 1 else Series(list(items))


# ---------------------------------------------------------------- 화면용 회로 목록
def rung_sig(instrs, a, b) -> str:
    return "\n".join(str(i) for i in instrs[a:b])


def program_view(instrs: list[Instruction], comments: dict, base: list[Instruction] | None = None,
                 prog: str = "") -> list[dict]:
    """회로마다 {first, steps, cols, rows, items, ins, text, changed}. base가 있으면 base에 없는 회로를 changed로"""
    rungs = build_ladder(instrs)
    cmp = compare(instrs, base) if base is not None else {"orig": {}, "new": set()}
    steps, s = [], 0
    for ins in instrs:
        steps.append(s)
        if ins.op != "NOTE":
            s += max(1, len(ins.operands))
    import explain_ko
    docn = explain_ko.doc_notes(prog, instrs) if prog else {}
    out, pending = [], ""
    for r in rungs:
        k0 = kind(instrs[r.first].op)
        if k0 == "note":
            t = " ".join(o.text.strip('"') for o in instrs[r.first].operands)
            pending = (pending + " / " + t) if pending else t
        lay = layout_rung(r)
        end = _rung_end(instrs, r)
        sig = rung_sig(instrs, r.first, end)
        out.append({
            "first": r.first, "step": steps[r.first] if r.first < len(steps) else s,
            "kind": kind(instrs[r.first].op), "cols": lay["cols"], "rows": lay["rows"],
            "items": lay["items"], "errors": lay["errors"],
            "ins": {i: {"op": instrs[i].op, "ops": [o.text for o in instrs[i].operands]} for i in range(r.first, end)},
            "text": explain(r, instrs, comments),
            **_human(r, instrs, comments, docn, pending if k0 not in ("note",) else "", explain_ko),
            "changed": r.first in cmp["orig"] or r.first in cmp["new"],
            "orig": cmp["orig"].get(r.first, ""),
        })
        if k0 != "note":
            pending = ""
    return out


def _human(r, instrs, comments, docn, note, ek) -> dict:
    """사람이 읽는 해설: title(설명문·팀 문서 제목), say(문장), memo(팀 문서 줄 메모)"""
    if kind(instrs[r.first].op) in ("note", "label", "end"):
        return {"title": "", "say": "", "memo": []}
    end = _rung_end(instrs, r)
    title, memo = note, []
    for i in range(r.first, end):
        t, m = docn.get(i, ("", ""))
        if t and not title:
            title = t
        if m:
            memo.append(f"{instrs[i]} — {m}")
    try:
        say = ek.sentence(r, instrs, comments)
    except Exception as e:                       # 해설이 래더 보기를 막지 않게
        say = f"(해설을 만들지 못함: {e})"
    return {"title": title, "say": say, "memo": memo}


def _sigs(instrs):
    rs = build_ladder(instrs)
    return rs, [rung_sig(instrs, r.first, _rung_end(instrs, r)) for r in rs]


def compare(instrs, base) -> dict:
    """회로 단위 비교: {orig: {작업본 회로 첫 명령: 원래 회로 글}, new: {새로 생긴 회로}, removed: [없어진 회로 글]}"""
    wr, ws = _sigs(instrs)
    _, bs = _sigs(base)
    res = {"orig": {}, "new": set(), "removed": []}
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, bs, ws, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        pairs = min(i2 - i1, j2 - j1) if tag == "replace" else 0
        for k in range(pairs):
            res["orig"][wr[j1 + k].first] = bs[i1 + k]
        for k in range(j1 + pairs, j2):
            res["new"].add(wr[k].first)
        res["removed"] += bs[i1 + pairs:i2]
    return res


def _rung_end(instrs, r) -> int:
    idx = [r.first] + [oi for _, oi in r.branches]
    return max(idx) + 1


def removed_rungs(instrs, base) -> list[str]:
    """원본에는 있는데 작업본에서 사라진 회로(명령 글)"""
    return compare(instrs, base)["removed"]


def export_csv(prog: str, instrs: list[Instruction], cpu: str) -> Path:
    OUT.mkdir(exist_ok=True)
    p = OUT / f"{prog}.csv"
    p.write_bytes(gxw2_csv_bytes_ko(instrs, prog, cpu))
    return p


# ---------------------------------------------------------------- AI에 보낼 상황 글
def ai_context(prog: str, instrs: list[Instruction], comments: dict, values: dict, rung_first: int | None,
               view: str) -> str:
    rungs = program_view(instrs, comments)
    devs = sorted({o for r in rungs for v in r["ins"].values() for o in v["ops"] if parse_dev(o)})
    lines = [f"프로그램: {prog} ({'Claude가 고친 작업본' if view == 'work' else 'PLC30에서 읽은 원본'}, CPU Q03UDV)"]
    lines.append("디바이스 코멘트: " + "; ".join(f"{d}={comments[d]}" for d in devs if d in comments))
    if values:
        lines.append("지금 PLC 값: " + ", ".join(f"{k}={v}" for k, v in sorted(values.items())))
    else:
        lines.append("지금 PLC 값: 없음")
    lines.append("\n회로 목록 ([스텝] 명령들 / 규칙 해설):")
    for r in rungs:
        mark = " ← 이 회로" if r["first"] == rung_first else ""
        ins = " / ".join(" ".join([v["op"]] + v["ops"]) for v in r["ins"].values())
        lines.append(f"[{r['step']}] {ins}{mark}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 디바이스 이름 풀기
_DEV_RE = re.compile(r"^(SM|SD|SB|SW|ZR|X|Y|M|L|B|F|V|D|W|R|T|C|ST)([0-9A-F]+)$")
HEX_DEV = {"X", "Y", "B", "W", "SB", "SW"}
BIT_DEV = {"X", "Y", "M", "L", "B", "F", "V", "SM", "SB"}


def parse_dev(t: str):
    """'X1A' → ('X', 26). 인덱스(Z)·자리 지정(K4M0)·비트 지정(D0.1)은 None"""
    m = _DEV_RE.match(t.upper())
    if not m:
        return None
    pre, num = m.groups()
    try:
        n = int(num, 16) if pre in HEX_DEV else int(num, 10)
    except ValueError:
        return None
    return pre, n


# ---------------------------------------------------------------- PLC 값 (읽기 전용)
class RelaySource:
    """Studio가 0.5초마다 .36에 쓰는 plc30.dat을 읽는다. PLC에는 새로 붙지 않는다.
    들어 있는 것: D200~206, D1000~1074, D7000~7029, X10~1F, X100~10F, Y20~2F, Y120~12F, M2992~3135"""

    def __init__(self, path: str):
        self.path = path

    def read(self, devs: list[str]) -> dict:
        with open(self.path, encoding="utf-8") as f:
            lines = f.read().replace("\r", "").split("\n")
        if not lines or lines[0] != "ST2HMI1":
            raise ValueError("plc30.dat 모양이 다름")
        words: dict[tuple[str, int], int] = {}
        meta = {}
        for ln in lines[1:]:
            parts = ln.split(" ")
            if parts[0] in ("seq", "err", "cmd"):
                meta[parts[0]] = " ".join(parts[1:])
            elif len(parts) >= 3 and parts[0] in ("D", "X", "Y", "M"):
                head = int(parts[1])
                for k, v in enumerate(parts[2:]):
                    words[(parts[0], head + (k if parts[0] == "D" else k * 16))] = int(v)
        if meta.get("err"):
            raise ConnectionError("Studio 중계: " + meta["err"])
        out = {}
        for d in devs:
            pd = parse_dev(d)
            if not pd:
                continue
            pre, n = pd
            if pre == "D" and (pre, n) in words:
                out[d] = words[(pre, n)]
            elif pre in ("X", "Y", "M"):
                # 블록 머리부터 16점씩 한 워드 (M 2992는 16의 배수가 아니어서 머리 기준으로 센다)
                for (p2, h), v in words.items():
                    if p2 == pre and h <= n < h + 16:
                        out[d] = int((v & 0xFFFF) >> (n - h) & 1)
                        break
        return out


MC_CODES = {"X": 0x9C, "Y": 0x9D, "M": 0x90, "L": 0x92, "F": 0x93, "V": 0x94, "B": 0xA0, "SM": 0x91,
            "SB": 0xA1, "D": 0xA8, "SD": 0xA9, "W": 0xB4, "SW": 0xB5, "R": 0xAF, "ZR": 0xB0,
            "TS": 0xC1, "TN": 0xC2, "CS": 0xC4, "CN": 0xC5, "STS": 0xC7, "STN": 0xC8}


class McSource:
    """MC 프로토콜 3E 바이너리 '일괄 읽기(명령 0401)'만 보낸다. 쓰기 명령은 만들 수조차 없게 했다.
    주의: PLC30의 MC 포트 5010(Studio)·5011(MAIN)은 이미 쓰이고 있다 — 빈 포트(예: 5012)를 열어야 쓸 수 있다."""

    READ_ONLY_COMMAND = b"\x01\x04"     # 0401 일괄 읽기

    def __init__(self, host: str, port: int):
        self.host, self.port = host, port
        self.sock = None
        self.lock = threading.Lock()

    def _conn(self):
        if self.sock is None:
            s = socket.create_connection((self.host, self.port), timeout=2.0)
            s.settimeout(2.0)
            self.sock = s
        return self.sock

    def _read_words(self, code: str, head: int, n: int) -> list[int]:
        body = (b"\x10\x00" + self.READ_ONLY_COMMAND + b"\x00\x00"
                + head.to_bytes(3, "little") + bytes([MC_CODES[code]]) + n.to_bytes(2, "little"))
        assert body[2:4] == b"\x01\x04"
        frame = b"\x50\x00\x00\xFF\xFF\x03\x00" + len(body).to_bytes(2, "little") + body
        s = self._conn()
        s.sendall(frame)
        hdr = self._recv(9)
        ln = int.from_bytes(hdr[7:9], "little")
        rest = self._recv(ln)
        end = int.from_bytes(rest[:2], "little")
        if end:
            raise ValueError(f"PLC 거절 0x{end:04X} ({code}{head})")
        return list(struct.unpack("<%dH" % n, rest[2:2 + 2 * n]))

    def close(self):
        """연결을 놓는다(같은 포트로 PLC 파일 읽기를 하려면 먼저 놓아야 함 — 포트 하나에 연결 하나). 다음 읽기 때 다시 연결"""
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            c = self.sock.recv(n - len(buf))
            if not c:
                raise ConnectionError("PLC가 연결을 끊음")
            buf += c
        return buf

    def read(self, devs: list[str]) -> dict:
        want: dict[str, list[tuple[str, int, str]]] = {}
        for d in devs:
            pd = parse_dev(d)
            if not pd:
                continue
            pre, n = pd
            if pre in ("T", "C", "ST"):
                want.setdefault(pre + "S", []).append((d, n, "bit"))
                want.setdefault(pre + "N", []).append((d + ".v", n, "word"))
            elif pre in MC_CODES:
                want.setdefault(pre, []).append((d, n, "bit" if pre in BIT_DEV else "word"))
        out = {}
        with self.lock:
            try:
                for code, items in want.items():
                    bitdev = code in BIT_DEV or code in ("TS", "CS", "STS")
                    keys = sorted({(n // 16) * 16 if bitdev else n for _, n, _ in items})
                    blocks, cur = [], None
                    for k in keys:
                        if cur and k - cur[0] < (64 * 16 if bitdev else 64) and (k - cur[0]) // (16 if bitdev else 1) < 900:
                            cur[1] = k
                        else:
                            cur = [k, k]
                            blocks.append(cur)
                    for a, b in blocks:
                        n_words = (b - a) // 16 + 1 if bitdev else b - a + 1
                        ws = self._read_words(code, a, n_words)
                        for name, n, typ in items:
                            if bitdev and a <= n < a + n_words * 16:
                                out[name] = ws[(n - a) // 16] >> ((n - a) % 16) & 1
                            elif not bitdev and a <= n <= b:
                                v = ws[n - a]
                                out[name] = v - 65536 if v >= 32768 else v
            except Exception:
                if self.sock:
                    try:
                        self.sock.close()
                    except OSError:
                        pass
                self.sock = None
                raise
        return out


def make_value_source(cfg: dict):
    if cfg.get("values") == "relay":
        return RelaySource(cfg["relay_path"])
    if cfg.get("values") == "mc":
        return McSource(cfg["mc_host"], int(cfg["mc_port"]))
    return None


# ---------------------------------------------------------------- 명령줄
def _utf8():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def main(argv):
    _utf8()
    cfg = load_cfg()
    src = load_source(cfg["source"])
    com = load_comments(cfg.get("comments", ""))
    cmd = argv[0] if argv else "dump"
    names = list(src["programs"])
    pick = lambda: [argv[1]] if len(argv) > 1 else names   # noqa: E731
    if cmd == "dump":
        print(f"원본: {cfg['source']} ({src['kind']}, CPU {src['cpu']}) 프로그램 {names}")
        if src["unknown"]:
            print("해석 못 한 명령:", src["unknown"])
        for pn in pick():
            print(f"\n===== {pn} =====")
            for r in program_view(src["programs"][pn], com):
                ins = " / ".join(" ".join([v["op"]] + v["ops"]) for v in r["ins"].values())
                print(f"[{r['step']:>4}] {ins}\n       {r['text'].replace(chr(10), chr(10) + '       ')}")
    elif cmd == "work":
        for pn in pick():
            print("작업본:", make_work(pn, src["programs"][pn], force="--force" in argv))
    elif cmd == "diff":
        for pn in pick():
            w = load_work(pn)
            if w is None:
                continue
            a = to_text(src["programs"][pn]).splitlines()
            b = to_text(w).splitlines()
            d = list(difflib.unified_diff(a, b, "원본", "작업본", lineterm="", n=2))
            print(f"===== {pn}: {'같음' if not d else ''}")
            print("\n".join(d))
    elif cmd == "export":
        for pn in pick():
            ins = load_work(pn) or src["programs"][pn]
            print("저장:", export_csv(pn, ins, src["cpu"] or cfg["cpu"]))
    elif cmd == "values":
        vs = make_value_source(cfg)
        print(vs.read(argv[1:]) if vs else "값 읽기 꺼짐")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
