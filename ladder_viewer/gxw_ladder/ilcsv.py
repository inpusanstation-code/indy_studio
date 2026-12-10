"""Instruction-list text/CSV import & export.

Accepts:
  * GX Works2 "Write to CSV file" output (tab or comma separated, UTF-16 or UTF-8):
        "Step No."  "Line Statement"  "Instruction"  "I/O(Device)" ...
    operands of multi-operand instructions continue on following rows with an
    empty Instruction column.
  * plain text, one instruction per line:  ``LD X0`` / ``MOV K1 D100``  (``;`` comments)
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path

from .decoder import Instruction, Operand


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp932", "cp949", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


_TOKEN = re.compile(r'"[^"]*"|;.*|//.*|[^\s,]+')


def _dev(s: str) -> str:
    """장치·상수는 대문자로, "문자열" 상수는 그대로"""
    s = s.strip()
    return s if s.startswith('"') else s.upper()


def parse_il_text(text: str) -> list[Instruction]:
    lines = text.splitlines()
    header_idx = next((i for i, l in enumerate(lines)
                       if ("Instruction" in l and "Device" in l) or ('"명령"' in l and "디바이스" in l)), None)
    if header_idx is None:
        out = []
        for line in lines:
            parts = _TOKEN.findall(line)
            parts = parts[: next((k for k, s in enumerate(parts) if s.startswith((";", "//"))), len(parts))]
            if not parts:
                continue
            if parts[0].isdigit():          # optional step number
                parts = parts[1:]
            if parts:
                op = parts[0].upper()
                out.append(Instruction(op, [Operand(_dev(p)) for p in parts[1:]], known=not op.startswith("?")))
        return out

    body = "\n".join(lines[header_idx:])
    delim = "\t" if "\t" in lines[header_idx] else ","
    rows = list(csv.reader(io.StringIO(body), delimiter=delim))
    head = [h.strip() for h in rows[0]]
    ci = next(i for i, h in enumerate(head) if h.startswith("Instruction") or h == "명령")
    di = next(i for i, h in enumerate(head) if "Device" in h or "디바이스" in h)
    si = next((i for i, h in enumerate(head) if h in ("Line Statement", "행 간 스테이트먼트")), None)
    out: list[Instruction] = []
    for row in rows[1:]:
        if len(row) <= max(ci, di):
            continue
        if si is not None and len(row) > si and row[si].strip():
            out.append(Instruction("NOTE", [Operand('"' + row[si].strip() + '"')]))
        ins, dev = row[ci].strip(), row[di].strip()
        if ins:
            out.append(Instruction(ins.upper(), [Operand(_dev(dev))] if dev else [], known=not ins.startswith("?")))
        elif dev and out:
            out[-1].operands.append(Operand(_dev(dev)))
    return out


def load_il(path: str | Path) -> list[Instruction]:
    return parse_il_text(_decode(Path(path).read_bytes()))


def to_il_text(instrs: list[Instruction]) -> str:
    return "\n".join(f"{i:4d}  {ins}" for i, ins in enumerate(instrs)) + "\n"


def plc_information(cpu: str) -> str:
    """'PLC Information:' 칸에 들어갈 CPU 표기 (예: FX 예시 'FXCPU FX3U/FX3UC').
    Q·L 표기는 실제 GX Works2 파일로 확인하지 못했다 — 다르면 GX Works2가 CPU가 다르다고 묻는 정도일 것"""
    c = (cpu or "").strip().upper()
    if not c:
        return "QCPU (Q mode) Q03UDV"
    if c.startswith("FX"):
        return f"FXCPU {c}"
    if c.startswith("L"):
        return f"LCPU {c}"
    return f"QCPU (Q mode) {c}"


def to_gxw2_csv(instrs: list[Instruction], program: str = "MAIN", cpu: str = "") -> str:
    """GX Works2 '명령 목록 CSV' 모양 (GX Works2가 내보낸 실제 파일과 같은 틀).

        "(MAIN)"
        "PLC Information:"<TAB>"QCPU (Q mode) Q03UDV"
        "Step No."<TAB>"Line Statement"<TAB>"Instruction"<TAB>"I/O(Device)"<TAB>"Blank"<TAB>"PI Statement"<TAB>"Note"
        "0"<TAB>""<TAB>"LD"<TAB>"X0"<TAB>""<TAB>""<TAB>""
        ""<TAB>""<TAB>""<TAB>"K10"<TAB>""<TAB>""<TAB>""      ← 피연산자가 여러 개면 다음 줄에 이어서
    모든 칸 큰따옴표, 탭 구분, 줄 끝 CRLF. 파일로 쓸 때는 gxw2_csv_bytes()로 UTF-16(BOM)."""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow([f"({program})"])
    w.writerow(["PLC Information:", plc_information(cpu)])
    w.writerow(["Step No.", "Line Statement", "Instruction", "I/O(Device)", "Blank", "PI Statement", "Note"])
    for n, ins in enumerate(instrs):
        ops = ins.operands or [None]
        w.writerow([str(n), "", ins.op, ops[0].text if ops[0] else "", "", "", ""])
        for o in ops[1:]:
            w.writerow(["", "", "", o.text, "", "", ""])
    return buf.getvalue()


def to_gxw2_csv_ko(instrs: list[Instruction], program: str, cpu: str = "") -> str:
    """한국어 GX Works2가 내보내는 모양 그대로 (팀 저장소 stations/st2/plc/v2/csv/*.csv와 같은 틀):
        "ST2_SEQ"
        "PLC 정보:"<TAB>"QCPU (Q mode) Q03UDV"
        "스텝 번호"<TAB>"행 간 스테이트먼트"<TAB>"명령"<TAB>"I/O(디바이스)"<TAB>"공백란"<TAB>"PI 스테이트먼트"<TAB>"노트"
    스텝 번호는 실제 스텝(명령마다 차지하는 스텝 수를 더한 값). 회로 설명문(NOTE)은 '행 간 스테이트먼트' 칸으로."""
    # Q03UDV 스텝 수: 팀 CSV 6개(ST2 v2 + DUMMY_MAIN)의 실제 스텝 번호로 확인 — 명령마다 max(1, 피연산자 수)
    #   (LD=·MOV 2, FMOV·BMOV 3, OUT T K 2, INC 1, ANB·ORB 1). 회로 설명문은 스텝을 차지하지 않는다.
    steps, s = [], 0
    for ins in instrs:
        steps.append(s)
        if ins.op != "NOTE":
            s += max(1, len(ins.operands))
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    w.writerow([program])
    w.writerow(["PLC 정보:", plc_information(cpu)])
    w.writerow(["스텝 번호", "행 간 스테이트먼트", "명령", "I/O(디바이스)", "공백란", "PI 스테이트먼트", "노트"])
    pending_note = ""
    for n, ins in enumerate(instrs):
        if ins.op == "NOTE":
            t = ins.operands[0].text.strip('"') if ins.operands else ""
            pending_note = (pending_note + " " + t).strip()
            continue
        ops = ins.operands or [None]
        w.writerow([str(steps[n]), pending_note, ins.op, ops[0].text if ops[0] else "", "", "", ""])
        pending_note = ""
        for o in ops[1:]:
            w.writerow(["", "", "", o.text, "", "", ""])
    return buf.getvalue()


def gxw2_csv_bytes_ko(instrs: list[Instruction], program: str, cpu: str = "") -> bytes:
    return b"\xff\xfe" + to_gxw2_csv_ko(instrs, program, cpu).encode("utf-16-le")


def gxw2_csv_bytes(instrs: list[Instruction], program: str = "MAIN", cpu: str = "") -> bytes:
    """파일에 그대로 쓸 바이트: UTF-16 LE + BOM (GX Works2 CSV 인코딩)"""
    return b"\xff\xfe" + to_gxw2_csv(instrs, program, cpu).encode("utf-16-le")
