"""
가상 PLC (메모리 디바이스) - PlcLink 와 같은 인터페이스
------------------------------------------------------
실제 PLC 없이 K2 JOB 핸드셰이크를 시험할 때 사용한다.
    python main.py --sim --vplc
PLC 탭의 '디바이스 테스트'에서 D7080=1 처럼 쓰면 PLC가 신호를 준 것과 같다.
값은 프로그램을 끄면 사라진다. 실물 출력·생산 집계와 섞이지 않는다 (Contract DATA_CLASS=TEST 용도).
"""
from __future__ import annotations

import threading

from core.log import LOG

from .mc_link import device_kind

HAVE_VIRTUAL = True


class VirtualPlcLink:
    is_virtual = True

    def __init__(self):
        self.connected = False
        self.cfg = None
        self.last_error = ""
        self._mem = {}
        self._lock = threading.Lock()
        self.manual_off = False

    def connect(self, cfg=None) -> tuple:
        self.cfg = cfg
        self.manual_off = False
        self.connected = True
        self.last_error = ""
        LOG.info("PLC", "가상 PLC 연결됨 (메모리 디바이스, 시험용)")
        return True, "가상 PLC 연결됨"

    def close(self, manual: bool = False):
        if manual:
            self.manual_off = True
        self.connected = False

    def maybe_reconnect(self):
        return

    def heartbeat(self, period: float = 1.0):
        return

    def state(self) -> dict:
        return {"connected": self.connected, "error": self.last_error, "manual_off": self.manual_off, "ip": "가상", "port": 0,
                "plctype": "", "commtype": "", "cpu": "가상 PLC (메모리)", "rtt_ms": 0 if self.connected else None,
                "ok_age": 0 if self.connected else None, "up_s": None}

    def read(self, device: str) -> int:
        dev = device.strip().upper()
        kind = device_kind(dev)
        if not self.connected:
            raise ConnectionError("PLC 미연결")
        with self._lock:
            v = int(self._mem.get(dev, 0))
        return (1 if v else 0) if kind == "bit" else v

    def write(self, device: str, value: int) -> bool:
        dev = device.strip().upper()
        kind = device_kind(dev)
        if not self.connected:
            return False
        with self._lock:
            self._mem[dev] = (1 if value else 0) if kind == "bit" else (int(value) & 0xFFFF)
        return True

    def write_block(self, device: str, values) -> bool:
        from .mc_link import offset_device_simple
        if not self.connected:
            return False
        with self._lock:
            for i, v in enumerate(values):
                self._mem[offset_device_simple(device, i)] = int(v) & 0xFFFF
        return True

    def dump(self) -> dict:
        with self._lock:
            return dict(sorted(self._mem.items()))
