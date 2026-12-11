"""가상 ST2 라인 — v2 래더(원본 또는 작업본)를 소프트 PLC로 돌리고 컨베이어·팔레트·센서를 흉내 낸다.

PC 안에서만 돈다. 실제 PLC에는 아무것도 쓰지 않는다.

    python sim.py                 모든 시나리오를 원본·작업본으로 돌려 비교
    python sim.py 정상_단독       한 시나리오만 (자세한 기록)

라인 모형 (mm, ST1 쪽 끝 0 → ST3 쪽 +):
    팔레트 길이 150, 컨베이어 150 mm/s. 팔레트 앞끝 p, 차지하는 구간 [p-150, p]
    X100 검사 위치 300, X101 조립 위치 700, X10 조립 스토퍼 감지 757, X102 이탈 1100, ST2 끝 1300
    조립 스토퍼 Y20 Up이면 앞끝이 760에서 막힘 (Up/Down 0.5 s 뒤 X11/X12)
    검사 스토퍼 Y124 Up이면 역방향에서 앞끝이 400(뒤끝 250)에서 막힘
    ST3 도착 센서 1450 (연계 시나리오에서 ST3 인수 준비 D1011을 0으로)
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

from gxw_ladder.decoder import Instruction
import re

from gxw_ladder.plc import HANDLERS, PLC

if "ZRST" not in HANDLERS:                     # 구간 리셋 (시뮬레이터에 없어서 여기서 보탬)
    def _zrst(p, o, i):
        a, b = (re.match(r"([A-Z]+)(\d+)$", x.upper()) for x in o[:2])
        for n in range(int(a.group(2)), int(b.group(2)) + 1):
            name = f"{a.group(1)}{n}"
            if a.group(1) in ("D", "W", "R", "ZR"):
                p.words[name] = 0
            else:
                p.bits[name] = False
    HANDLERS["ZRST"] = _zrst

import core

ORDER = ["ST2_ALM", "ST2_HS", "ST2_SEQ", "ST2_GW", "ST2_OUT", "DUMMY_MAIN", "MOCK_GW"]
L, V = 150.0, 150.0
S_X100, S_X101, S_X10, S_X102, ST2_END, ST3_ARRIVE = 300, 700, 757, 1100, 1300, 1450
STOP_ASM, STOP_INSP = 760.0, 400.0


BASE_PROGS: dict | None = None     # 기준 프로그램(본 .gxw, PLC와 같은 것) — 있으면 data 폴더 대신
SCAN: list[str] | None = None      # 본 파일 파라미터에서 실행하는 프로그램(있으면 거기 없는 ST2_SOLO=DUMMY_MAIN은 돌리지 않음)


def solo_scanned() -> bool:
    return not SCAN or "ST2_SOLO" in SCAN or "DUMMY" in SCAN


def build(kind: str) -> tuple[list[Instruction], list[str]]:
    """kind 'orig' = 기준(BASE_PROGS, 없으면 data 폴더 원본), 'work' = 작업본이 있으면 작업본"""
    progs = dict(core.load_source(str(core.BASE / "data"))["programs"])
    if BASE_PROGS:
        progs.update({k: v for k, v in BASE_PROGS.items() if k in progs})
    out, used = [], []
    for name in ORDER:
        if name == "DUMMY_MAIN" and not solo_scanned():
            continue                    # 12/11 담당자 래더: 단독 상위(ST2_SOLO)를 실행하지 않고 ST2_HS가 M3000일 때 스스로 명령
        ins = progs[name]
        if kind == "work":
            w = core.load_work(name)
            if w is not None:
                ins, name = w, name + "*"
        out += [i for i in ins if i.op not in ("END", "FEND")]
        used.append(name)
    out.append(Instruction("END", []))
    return out, used


@dataclass
class Scenario:
    name: str
    desc: str
    start: str = "M3004"            # M3004 단독 시험, M3001 연계 운전
    pallet: float | None = 100.0    # 처음 팔레트 앞끝 위치 (None = 팔레트 없음)
    jam_at: float | None = None     # 이 위치에서 팔레트가 걸려 안 움직임
    x12_stuck: bool = False         # 스토퍼 Down 센서 고장
    st1_ready_at: float | None = None   # 연계: ST1 송출 준비(D1010=1) 시각
    st3_ready_at: float | None = None   # 연계: ST3 인수 준비(D1011=1) 시각
    check_result: int = 1
    until: float = 70.0


class Line:
    def __init__(self, sc: Scenario, plc: PLC):
        self.sc, self.plc = sc, plc
        self.p = sc.pallet
        self.t = 0.0
        self.y20_t = 0.0      # Y20 같은 상태가 이어진 시간
        self.y20_prev = False
        self.y124_t = 0.0
        self.st3_got = False

    def sensors(self):
        p = self.plc
        cov = (lambda s: self.p is not None and self.p - L <= s <= self.p)
        y20 = p.get_bit("Y20")
        p.set_bit("X100", cov(S_X100))
        p.set_bit("X101", cov(S_X101))
        p.set_bit("X10", cov(S_X10))
        p.set_bit("X102", cov(S_X102))
        p.set_bit("X11", y20 and self.y20_t >= 0.5)
        p.set_bit("X12", (not y20) and self.y20_t >= 0.5 and not self.sc.x12_stuck)
        p.set_bit("X103", False)

    def move(self, dt: float):
        p = self.plc
        y20 = p.get_bit("Y20")
        self.y20_t = self.y20_t + dt if y20 == self.y20_prev else 0.0
        self.y20_prev = y20
        self.y124_t = self.y124_t + dt if p.get_bit("Y124") else 0.0
        if self.p is None:
            return
        stopped = p.get_bit("Y122") or p.get_bit("X103")
        fwd = p.get_bit("Y120") and not stopped
        rev = p.get_bit("Y121") and not stopped
        if self.sc.jam_at is not None and abs(self.p - self.sc.jam_at) < 3:
            return
        if self.p > ST2_END:
            self.p += V * dt                      # 앞끝이 ST3 컨베이어에 걸리면 ST3가 받아 감 (흉내)
        elif fwd:
            np_ = self.p + V * dt
            if y20 and self.y20_t >= 0.5 and self.p <= STOP_ASM:
                np_ = min(np_, STOP_ASM)
            self.p = np_
        elif rev:
            np_ = self.p - V * dt
            if self.y124_t >= 0.3:
                np_ = max(np_, STOP_INSP)
            self.p = max(np_, L)
        if self.p - L > 1700:
            self.p = None                         # ST3로 넘어감


WATCH = ["D200", "D300", "D1027", "D1029", "D212", "D1006", "D1005", "Y20", "Y120", "Y121", "Y124", "M3160", "M3150"]


def run(sc: Scenario, kind: str, dt_ms: float = 20.0, verbose: bool = False) -> dict:
    instrs, used = build(kind)
    start = sc.start if (kind == "work" or BASE_PROGS) else "M3001"      # data 원본에는 시작이 M3001 하나뿐
    if start == "M3004" and not solo_scanned():
        start = "M3001"                 # ST2_SOLO가 없으면 [시작] 하나(M3000 켜고 M3001)
    plc = PLC(instrs)
    line = Line(sc, plc)
    plc.set_word("D311", sc.check_result)
    events, last = [], {}
    t, n = 0.0, int(sc.until * 1000 / dt_ms)
    first_err = None
    cycles_done = 0
    for k in range(n):
        t = k * dt_ms / 1000.0
        line.t = t
        # 사람 조작 (HMI)
        plc.set_bit("M3000", t >= 0.1)
        plc.set_bit(start, 0.3 <= t < 0.6)
        if k == 1:
            plc.set_word("D311", sc.check_result)
        if sc.st1_ready_at is not None:
            v = 1 if t >= sc.st1_ready_at and plc.get_word("D300") <= 12 and plc.get_word("D301") == 0 else 0   # 팔레트는 한 개뿐
            plc.set_word("D1010", v)
            plc.set_word("D7010", v)                     # 12/10부터 인계 블록 D7000번대
        if sc.st3_ready_at is not None:
            arrived = line.p is not None and line.p >= ST3_ARRIVE or (line.p is None and plc.get_word("D300") >= 32)
            v = 1 if t >= sc.st3_ready_at and not arrived else 0
            plc.set_word("D1011", v)
            plc.set_word("D7011", v)
        line.sensors()
        plc.scan(dt_ms)
        line.move(dt_ms / 1000.0)
        cur = {d: (int(plc.get_bit(d)) if d[0] in "XYM" else plc.get_word(d)) for d in WATCH}
        cur["pos"] = None if line.p is None else round(line.p)
        for d in ("D200", "D300", "D1029", "D212"):
            if cur[d] != last.get(d):
                events.append((round(t, 2), d, cur[d], cur["pos"]))
        if cur["D200"] == 99 and first_err is None:
            first_err = (round(t, 2), plc.get_word("D206"), plc.get_word("D1029"), plc.get_word("D212"))
        if last.get("D300") == 40 and cur["D300"] != 40:
            cycles_done += 1
        last = cur
        if cur["D300"] == 0 and cur["D200"] == 0 and t > 5 and plc.get_word("D301") >= 1 and start == "M3004":
            break
    return {"used": used, "events": events, "end_t": round(t, 2), "D200": plc.get_word("D200"),
            "D300": plc.get_word("D300"), "cycles": plc.get_word("D301"), "err": first_err,
            "warn": sorted(plc.warnings), "pos": None if line.p is None else round(line.p)}


SCENARIOS = [
    Scenario("정상_단독", "단독 시험 시작(M3004), 팔레트를 ST1 쪽 끝에 두고 한 사이클"),
    Scenario("정상_연계", "연계 운전(M3001). ST1 송출 준비 5 s 뒤, ST3 인수 준비 35 s 뒤에 들어옴",
             start="M3001", st1_ready_at=5.0, st3_ready_at=35.0, until=60.0),
    Scenario("팔레트_없음", "GO 뒤 팔레트가 들어오지 않음 (ST1에서 안 넘어옴)", pallet=None, until=30.0),
    Scenario("도중_걸림", "팔레트가 X100을 지나 600 mm에서 걸림", jam_at=600.0, until=30.0),
    Scenario("X12_고장", "송출 때 조립 스토퍼 Down 센서(X12)가 안 들어옴", x12_stuck=True, until=60.0),
    Scenario("검사_NG", "CHECK 결과 NG(2) → HOLD 90", check_result=2, until=40.0),
]


def summary(r: dict) -> str:
    steps = []
    for t, d, v, pos in r["events"]:
        if d == "D200":
            steps.append(f"{v}@{t}")
    s = " → ".join(steps)
    tail = f"끝 {r['end_t']} s, D200={r['D200']}, Dummy D300={r['D300']}, 사이클 {r['cycles']}"
    if r["err"]:
        t, prev, fr, det = r["err"]
        tail += f" | 99 at {t} s (직전 스텝 {prev}, FAULT {fr}, 상세 D212 {det})"
    return f"  스텝: {s}\n  {tail}"


def main(argv):
    core._utf8() if hasattr(core, "_utf8") else None
    pick = [s for s in SCENARIOS if not argv or s.name in argv]
    for sc in pick:
        print(f"\n■ {sc.name} — {sc.desc}")
        for kind in ("orig", "work"):
            r = run(sc, kind)
            print(f" [{'원본' if kind == 'orig' else '작업본'}] {', '.join(r['used'])}")
            print(summary(r))
            if r["warn"]:
                print("  경고:", r["warn"][:3])
            if argv:
                for e in r["events"]:
                    print("   ", e)


if __name__ == "__main__":
    main(sys.argv[1:])
