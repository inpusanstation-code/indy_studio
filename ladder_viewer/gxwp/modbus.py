"""Modbus TCP 클라이언트·서버와 Modbus RTU 마스터·슬레이브 (ModbusHD의 네 역할).

TCP는 의존성 없이, RTU는 직렬 포트에만 pyserial을 쓴다(`open_serial`). RTU 틀(주소 + PDU + CRC16)은
read/write만 있는 '줄(stream)' 위에서 돌므로 포트 없이도 시험할 수 있다.
"""
from __future__ import annotations

import socket
import socketserver
import struct
import threading


class ModbusError(Exception):
    pass


class ModbusClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 502, unit: int = 1, timeout: float = 2.0):
        self.host, self.port, self.unit, self.timeout = host, port, unit, timeout
        self.sock: socket.socket | None = None
        self.tid = 0

    def connect(self) -> None:
        self.close()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close(self) -> None:
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def _recv(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("connection closed")
            buf += chunk
        return buf

    def _req(self, pdu: bytes) -> bytes:
        if self.sock is None:
            self.connect()
        self.tid = (self.tid + 1) & 0xFFFF
        self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit) + pdu)
        tid, _, ln, _ = struct.unpack(">HHHB", self._recv(7))
        resp = self._recv(ln - 1)
        if resp[0] & 0x80:
            raise ModbusError(f"exception code {resp[1]} for function {pdu[0]}")
        return resp

    @staticmethod
    def _bits(data: bytes, count: int) -> list[bool]:
        return [bool(data[i // 8] >> (i % 8) & 1) for i in range(count)]

    def read_coils(self, addr: int, count: int) -> list[bool]:
        r = self._req(struct.pack(">BHH", 1, addr, count))
        return self._bits(r[2:], count)

    def read_discrete_inputs(self, addr: int, count: int) -> list[bool]:
        r = self._req(struct.pack(">BHH", 2, addr, count))
        return self._bits(r[2:], count)

    def read_holding_registers(self, addr: int, count: int) -> list[int]:
        r = self._req(struct.pack(">BHH", 3, addr, count))
        return list(struct.unpack(f">{count}h", r[2:2 + 2 * count]))

    def read_input_registers(self, addr: int, count: int) -> list[int]:
        r = self._req(struct.pack(">BHH", 4, addr, count))
        return list(struct.unpack(f">{count}h", r[2:2 + 2 * count]))

    def write_coils(self, addr: int, values: list[bool]) -> None:
        packed = bytearray((len(values) + 7) // 8)
        for i, v in enumerate(values):
            if v:
                packed[i // 8] |= 1 << (i % 8)
        self._req(struct.pack(">BHHB", 15, addr, len(values), len(packed)) + bytes(packed))

    def write_registers(self, addr: int, values: list[int]) -> None:
        vals = [v & 0xFFFF for v in values]
        self._req(struct.pack(f">BHHB{len(vals)}H", 16, addr, len(vals), 2 * len(vals), *vals))


def crc16(data: bytes) -> bytes:
    """Modbus RTU CRC (낮은 바이트 먼저)"""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes([crc & 0xFF, crc >> 8])


def open_serial(port: str, baud: int = 9600, parity: str = "N", stopbits: float = 1, bytesize: int = 8, timeout: float = 1.0):
    """직렬 포트 열기 (pyserial). 포트 이름: COM3 / /dev/ttyUSB0"""
    try:
        import serial
    except ImportError as e:                      # run.bat으로 켜면 uv sync가 깔아 준다
        raise ModbusError("직렬 포트를 쓰려면 pyserial이 필요합니다 — run.bat으로 다시 실행하세요") from e
    return serial.Serial(port=port, baudrate=int(baud), bytesize=int(bytesize), parity=str(parity or "N")[:1].upper(),
                         stopbits=float(stopbits), timeout=timeout)


def list_serial_ports() -> list[dict]:
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return [{"port": p.device, "name": p.description or p.device} for p in sorted(list_ports.comports())]


class ModbusRtuClient(ModbusClient):
    """Modbus RTU 마스터. stream = read(n)·write(b)가 있는 것(보통 pyserial 포트). opener가 있으면 연결이 끊겼을 때 다시 연다."""

    def __init__(self, stream=None, unit: int = 1, opener=None, label: str = "serial"):
        super().__init__(label, 0, unit)
        self.stream, self.opener = stream, opener

    def connect(self) -> None:
        self.close()
        if self.opener:
            self.stream = self.opener()
        if self.stream is None:
            raise ConnectionError("직렬 포트가 열려 있지 않습니다")

    def close(self) -> None:
        if self.stream is not None and self.opener:       # 우리가 연 포트만 닫는다
            try:
                self.stream.close()
            except Exception:  # noqa: BLE001
                pass
            self.stream = None

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.stream.read(n - len(buf))
            if not chunk:
                raise TimeoutError("슬레이브가 응답하지 않습니다 (시간 초과)")
            buf += chunk
        return buf

    def _req(self, pdu: bytes) -> bytes:
        if self.stream is None:
            self.connect()
        if hasattr(self.stream, "reset_input_buffer"):
            self.stream.reset_input_buffer()
        frame = bytes([self.unit]) + pdu
        self.stream.write(frame + crc16(frame))
        head = self._read(2)
        if head[1] & 0x80:
            rest = self._read(3)
        elif head[1] in (1, 2, 3, 4):
            n = self._read(1)
            rest = n + self._read(n[0] + 2)
        else:
            rest = self._read(6)
        body, crc = head + rest[:-2], rest[-2:]
        if crc16(body) != crc:
            raise ModbusError("CRC가 맞지 않습니다 — 통신 속도·패리티를 확인하세요")
        if body[0] != self.unit:
            raise ModbusError(f"다른 슬레이브({body[0]})의 응답입니다")
        resp = body[1:]
        if resp[0] & 0x80:
            raise ModbusError(f"exception code {resp[1]} for function {pdu[0]}")
        return resp


class ModbusDataStore:
    def __init__(self, size: int = 1024):
        self.lock = threading.Lock()
        self.coils = [False] * size
        self.discrete = [False] * size
        self.holding = [0] * size
        self.input = [0] * size
        self.written = {"coils": set(), "holding": set()}     # 마스터가 쓴 주소 (서버 역할에서 PLC로 넘길 것)
        self.requests = 0


def process_pdu(s: ModbusDataStore, pdu: bytes) -> bytes:
    """요청 PDU → 응답 PDU (TCP 서버·RTU 슬레이브 공통)"""
    return _Handler._process(s, pdu)


class ModbusRtuSlave:
    """Modbus RTU 슬레이브: stream에서 요청 틀을 읽어 제 번호(unit)면 답한다. 0번(방송)은 처리만 하고 답하지 않는다."""

    def __init__(self, stream, store: ModbusDataStore | None = None, unit: int = 1):
        self.stream, self.store, self.unit = stream, store or ModbusDataStore(), unit
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.error = ""

    def _frame(self) -> bytes | None:
        """요청 하나. 시간 초과·깨진 틀이면 None"""
        head = self.stream.read(2)
        if len(head) < 2:
            return None
        fc = head[1]
        if fc in (1, 2, 3, 4, 5, 6):
            rest = self.stream.read(6)
            need = 6
        elif fc in (15, 16):
            rest = self.stream.read(5)
            if len(rest) < 5:
                return None
            more = self.stream.read(rest[4] + 2)
            need = 5 + rest[4] + 2
            rest += more
        else:
            return None
        if len(rest) < need or crc16(head + rest[:-2]) != rest[-2:]:
            return None
        return head + rest[:-2]

    def serve_once(self) -> bool:
        f = self._frame()
        if f is None:
            if hasattr(self.stream, "reset_input_buffer") and getattr(self.stream, "in_waiting", 0):
                self.stream.reset_input_buffer()          # 깨진 틀의 나머지를 버린다
            return False
        if f[0] not in (self.unit, 0):
            return False
        resp = process_pdu(self.store, f[1:])
        if f[0]:
            out = bytes([self.unit]) + resp
            self.stream.write(out + crc16(out))
        return True

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.serve_once()
            except Exception as e:  # noqa: BLE001 — 포트가 뽑혀도 스레드는 조용히 끝낸다
                self.error = f"{type(e).__name__}: {e}"
                if self._stop.wait(1.0):
                    break

    def start(self) -> threading.Thread:
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self.thread

    def stop(self) -> None:
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)
        try:
            self.stream.close()
        except Exception:  # noqa: BLE001
            pass


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        store: ModbusDataStore = self.server.store
        sock = self.request
        while True:
            hdr = b""
            while len(hdr) < 7:
                c = sock.recv(7 - len(hdr))
                if not c:
                    return
                hdr += c
            tid, pid, ln, unit = struct.unpack(">HHHB", hdr)
            pdu = b""
            while len(pdu) < ln - 1:
                c = sock.recv(ln - 1 - len(pdu))
                if not c:
                    return
                pdu += c
            resp = self._process(store, pdu)
            sock.sendall(struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp)

    @staticmethod
    def _process(s: ModbusDataStore, pdu: bytes) -> bytes:
        fc = pdu[0]
        try:
            with s.lock:
                s.requests += 1
                if fc in (1, 2):
                    addr, cnt = struct.unpack(">HH", pdu[1:5])
                    src = s.coils if fc == 1 else s.discrete
                    out = bytearray((cnt + 7) // 8)
                    for i in range(cnt):
                        if src[addr + i]:
                            out[i // 8] |= 1 << (i % 8)
                    return bytes([fc, len(out)]) + bytes(out)
                if fc in (3, 4):
                    addr, cnt = struct.unpack(">HH", pdu[1:5])
                    src = s.holding if fc == 3 else s.input
                    return bytes([fc, 2 * cnt]) + struct.pack(f">{cnt}H", *[v & 0xFFFF for v in src[addr:addr + cnt]])
                if fc == 5:
                    addr, val = struct.unpack(">HH", pdu[1:5])
                    s.coils[addr] = val == 0xFF00
                    s.written["coils"].add(addr)
                    return pdu[:5]
                if fc == 6:
                    addr, val = struct.unpack(">HH", pdu[1:5])
                    s.holding[addr] = val
                    s.written["holding"].add(addr)
                    return pdu[:5]
                if fc == 15:
                    addr, cnt, _ = struct.unpack(">HHB", pdu[1:6])
                    data = pdu[6:]
                    for i in range(cnt):
                        s.coils[addr + i] = bool(data[i // 8] >> (i % 8) & 1)
                        s.written["coils"].add(addr + i)
                    return pdu[:5]
                if fc == 16:
                    addr, cnt, _ = struct.unpack(">HHB", pdu[1:6])
                    vals = struct.unpack(f">{cnt}H", pdu[6:6 + 2 * cnt])
                    if addr + cnt > len(s.holding):
                        raise IndexError
                    s.holding[addr:addr + cnt] = list(vals)
                    s.written["holding"].update(range(addr, addr + cnt))
                    return pdu[:5]
        except (IndexError, struct.error):
            return bytes([fc | 0x80, 2])
        return bytes([fc | 0x80, 1])


class ModbusServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str, port: int, store: ModbusDataStore | None = None):
        self.store = store or ModbusDataStore()
        super().__init__((host, port), _Handler)

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.serve_forever, daemon=True)
        t.start()
        return t
