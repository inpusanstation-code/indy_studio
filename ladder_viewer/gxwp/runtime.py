"""Scan loop + Factory IO link (Factory IO 'Modbus TCP/IP Server' driver)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .decoder import Instruction
from .ladder import kind
from .modbus import ModbusClient, ModbusDataStore
from .plc import PLC, dev_name, parse_dev

DEFAULT_MAP = {
    "factoryio": {"host": "127.0.0.1", "port": 502, "unit": 1},
    "scan_ms": 20,
    "inputs": {},             # PLC bit  <- Factory IO sensor     (Modbus discrete input address)
    "outputs": {},            # PLC bit  -> Factory IO actuator   (Modbus coil address)
    "input_registers": {},    # PLC word <- Factory IO analog sensor   (input register address)
    "holding_registers": {},  # PLC word -> Factory IO analog actuator (holding register address)
    "names": {},              # optional labels, e.g. {"X0": "Start"}
}


def _sort_key(name: str):
    d, n = parse_dev(name)
    return d, n


def auto_mapping(instrs: list[Instruction]) -> dict:
    read_bits, written_bits, written_words, read_words = set(), set(), set(), set()
    for ins in instrs:
        k = kind(ins.op)
        for j, o in enumerate(ins.operands):
            try:
                d, n = parse_dev(o.text)
            except ValueError:
                continue
            if d == "K":
                continue
            name = dev_name(d, n)
            if k in ("load", "and", "or"):
                (read_words if d in ("D", "W", "R") else read_bits).add(name)
            elif k == "output":
                is_word = d in ("D", "W", "R")
                if ins.op in ("OUT", "SET", "RST", "PLS", "PLF"):
                    if j == 0 and d not in ("T", "C"):
                        (written_words if is_word else written_bits).add(name)
                elif is_word:
                    # last operand of MOV/+/INC... is the destination
                    (written_words if j == len(ins.operands) - 1 else read_words).add(name)
    m = json.loads(json.dumps(DEFAULT_MAP))
    xs = sorted((b for b in read_bits if b.startswith("X")), key=_sort_key)
    ys = sorted((b for b in written_bits if b.startswith("Y")), key=_sort_key)
    if not ys:
        ys = sorted((b for b in written_bits if b.startswith("M")), key=_sort_key)
    m["inputs"] = {x: i for i, x in enumerate(xs)}
    m["outputs"] = {y: i for i, y in enumerate(ys)}
    m["holding_registers"] = {w: i for i, w in enumerate(sorted(written_words, key=_sort_key))}
    ext_in = sorted((w for w in read_words - written_words if w.startswith("D")), key=_sort_key)
    m["input_registers"] = {w: i for i, w in enumerate(ext_in)}
    return m


def load_mapping(path: str | Path) -> dict:
    m = json.loads(json.dumps(DEFAULT_MAP))
    user = json.loads(Path(path).read_text(encoding="utf-8"))
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(m.get(k), dict):
            m[k].update(v)
        else:
            m[k] = v
    return m


def _span(mapping: dict) -> tuple[int, int]:
    if not mapping:
        return 0, 0
    lo, hi = min(mapping.values()), max(mapping.values())
    return lo, hi - lo + 1


class FactoryIOLink:
    """마스터 쪽(Modbus TCP 클라이언트 / RTU 마스터): 상대(Factory IO·슬레이브 장치)의 값을 읽어 PLC로, PLC 값을 상대에 쓴다.
    client를 주면 그것으로(RTU 마스터는 ModbusRtuClient), 안 주면 매핑의 factoryio 주소로 TCP."""

    def __init__(self, mapping: dict, client: ModbusClient | None = None, role: str = "tcp_client"):
        self.map = mapping
        cfg = mapping.get("factoryio", {})
        self.client = client or ModbusClient(cfg.get("host", "127.0.0.1"), int(cfg.get("port", 502)),
                                             int(cfg.get("unit", 1)))
        self.role = role
        self.connected = False
        self.error = ""

    def read_inputs(self, plc: PLC) -> None:
        di, ir = self.map["inputs"], self.map["input_registers"]
        if di:
            lo, cnt = _span(di)
            vals = self.client.read_discrete_inputs(lo, cnt)
            for dev, addr in di.items():
                plc.write(dev, vals[addr - lo])
        if ir:
            lo, cnt = _span(ir)
            vals = self.client.read_input_registers(lo, cnt)
            for dev, addr in ir.items():
                plc.write(dev, vals[addr - lo])

    # 매핑에 없는 주소에 앱이 직접 쓴 값(Factory IO의 Run·Pause·Reset 코일, 카메라 번호 — 화면 창의 단추).
    # 코일은 매핑된 주소의 처음~끝을 한 번에 쓰므로, 그 사이에 낀 주소는 여기 값이 없으면 스캔마다 꺼진다.
    extra: dict = {"coils": {}, "registers": {}}

    def write_outputs(self, plc: PLC) -> None:
        co, hr = self.map["outputs"], self.map["holding_registers"]
        if co:
            lo, cnt = _span(co)
            vals = [False] * cnt
            for addr, v in self.extra["coils"].items():
                if lo <= addr < lo + cnt:
                    vals[addr - lo] = bool(v)
            for dev, addr in co.items():
                vals[addr - lo] = bool(plc.read(dev))
            self.client.write_coils(lo, vals)
        if hr:
            lo, cnt = _span(hr)
            vals = [0] * cnt
            for addr, v in self.extra["registers"].items():
                if lo <= addr < lo + cnt:
                    vals[addr - lo] = int(v)
            for dev, addr in hr.items():
                vals[addr - lo] = int(plc.read(dev))
            self.client.write_registers(lo, vals)

    def close(self) -> None:
        self.client.close()
        self.connected = False


def _signed(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


class ServerLink:
    """슬레이브 쪽(Modbus TCP 서버 / RTU 슬레이브): PLC가 서버가 되어 마스터(SCADA·HMI·다른 PLC)가 읽고 쓴다.
    Factory IO가 서버일 때와 거울처럼 같은 표를 쓴다 — 매핑의
      inputs(X…)            = 코일: 마스터가 쓰면 PLC 입력으로 (읽으면 지금 값)
      outputs(Y·M…)         = Discrete Input: 마스터가 읽기만
      input_registers(D…)   = Holding Register: 마스터가 쓰면 PLC 워드로 (읽으면 지금 값)
      holding_registers(D…) = Input Register: 마스터가 읽기만
    마스터가 쓴 주소만 PLC로 넘기므로, 아무도 안 쓰는 동안에는 화면에서 X를 눌러 시험할 수 있다."""

    def __init__(self, mapping: dict, role: str = "tcp_server", info: str = ""):
        self.map, self.role, self.info = mapping, role, info
        self.store = ModbusDataStore(65536)
        self.error = ""
        self.closer = None                         # 서버·슬레이브를 끄는 함수 (app이 넣는다)

    def before_scan(self, plc: PLC) -> None:
        s = self.store
        with s.lock:
            coils, holding = sorted(s.written["coils"]), sorted(s.written["holding"])
            s.written["coils"].clear()
            s.written["holding"].clear()
            cv, hv = {a: s.coils[a] for a in coils}, {a: s.holding[a] for a in holding}
        if cv:
            for dev, addr in self.map["inputs"].items():
                if addr in cv:
                    plc.write(dev, cv[addr])
        if hv:
            for dev, addr in self.map["input_registers"].items():
                if addr in hv:
                    plc.write(dev, _signed(hv[addr]))

    def after_scan(self, plc: PLC) -> None:
        s, m = self.store, self.map
        vals = [(s.coils, a, bool(plc.read(d))) for d, a in m["inputs"].items()]
        vals += [(s.discrete, a, bool(plc.read(d))) for d, a in m["outputs"].items()]
        vals += [(s.holding, a, int(plc.read(d)) & 0xFFFF) for d, a in m["input_registers"].items()]
        vals += [(s.input, a, int(plc.read(d)) & 0xFFFF) for d, a in m["holding_registers"].items()]
        with s.lock:
            for table, addr, v in vals:
                if not (table is s.coils and addr in s.written["coils"]) and not (table is s.holding and addr in s.written["holding"]):
                    table[addr] = v                # 방금 마스터가 쓴 값은 다음 스캔에 PLC로 넘어갈 때까지 덮지 않는다

    def close(self) -> None:
        if self.closer:
            try:
                self.closer()
            finally:
                self.closer = None

    def status(self) -> dict:
        return {"role": self.role, "info": self.info, "requests": self.store.requests, "error": self.error}


class Runtime:
    def __init__(self, instrs: list[Instruction], mapping: dict | None = None, link: bool = False):
        self.plc = PLC(instrs)
        self.mapping = mapping or auto_mapping(instrs)
        self.link = FactoryIOLink(self.mapping) if link else None
        self.server: ServerLink | None = None      # Modbus TCP 서버 / RTU 슬레이브 역할
        self.running = True
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self._next_retry = 0.0

    def step(self) -> None:
        srv = self.server
        if srv:
            srv.before_scan(self.plc)
        self._step_link()
        if srv:
            srv.after_scan(self.plc)

    def _step_link(self) -> None:
        if self.link and time.monotonic() >= self._next_retry:
            try:
                self.link.read_inputs(self.plc)
                if self.running:
                    self.plc.scan()
                self.link.write_outputs(self.plc)
                self.link.connected, self.link.error = True, ""
                return
            except (OSError, ConnectionError, Exception) as e:   # noqa: BLE001 - keep scanning
                self.link.close()
                self.link.error = f"{type(e).__name__}: {e}"
                self._next_retry = time.monotonic() + 2.0
        if self.running:
            self.plc.scan()

    def loop(self) -> None:
        period = max(int(self.mapping.get("scan_ms", 20)), 1) / 1000.0
        while not self._stop.is_set():
            t0 = time.monotonic()
            self.step()
            self._stop.wait(max(0.0, period - (time.monotonic() - t0)))

    def start(self) -> None:
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.link:
            self.link.close()

    def status(self) -> dict:
        s = self.plc.snapshot()
        s["running"] = self.running
        s["link"] = None if not self.link else {
            "host": self.link.client.host, "port": self.link.client.port, "role": self.link.role,
            "connected": self.link.connected, "error": self.link.error}
        s["mbserver"] = self.server.status() if self.server else None
        return s
