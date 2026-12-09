"""
미쓰비시 PLC (GX Works2 / Q·L 시리즈) MC 프로토콜 3E 링크 - pymcprotocol 사용
-----------------------------------------------------------------------------
GX Works2 쪽 설정 (PLC 파라미터 → 내장 이더넷 포트 / 이더넷 유닛):
  - 오픈 설정: 프로토콜 TCP, 오픈방식 'MC 프로토콜', 자국 포트번호 = 여기 port (예 5000)
  - 통신 데이터 코드: 바이너리(binary) ↔ 여기 commtype 과 일치
  - 'RUN 중 쓰기 허가' 체크 (plc_write 사용 시)
"""
from __future__ import annotations

import re
import socket
import threading
import time

try:
    import pymcprotocol
    HAVE_MC = True
except Exception:
    pymcprotocol = None
    HAVE_MC = False

from core.log import LOG

BIT_PREFIX = ("SM", "SB", "DX", "DY", "TS", "TC", "CS", "CC", "X", "Y", "M", "L", "F", "V", "B", "S")
WORD_PREFIX = ("ZR", "SD", "SW", "TN", "CN", "D", "W", "R", "Z")
_DEV_RE = re.compile(r"^([A-Z]+)([0-9A-F]+)$")


def device_kind(dev: str) -> str:
    dev = dev.strip().upper()
    m = _DEV_RE.match(dev)
    if not m:
        raise ValueError(f"디바이스 형식 오류: {dev} (예: M100, X1A, D200)")
    pre = m.group(1)
    if pre in WORD_PREFIX:
        return "word"
    if pre in BIT_PREFIX:
        return "bit"
    raise ValueError(f"지원하지 않는 디바이스: {dev}")


def offset_device_simple(dev: str, off: int) -> str:
    """D100 + 3 → D103 (W/B/X/Y 는 16진)"""
    m = _DEV_RE.match(dev.strip().upper())
    pre, num = m.group(1), m.group(2)
    if pre in ("W", "B", "SW", "SB", "X", "Y"):
        return f"{pre}{int(num, 16) + off:X}"
    return f"{pre}{int(num) + off}"


class PlcLink:
    def __init__(self):
        self.mc = None
        self.connected = False
        self.cfg = None
        self._lock = threading.Lock()
        self.last_error = ""
        self._last_try = 0.0
        self.last_ok = 0.0          # 마지막 통신 성공 시각 (읽기/쓰기/생존 확인)
        self.rtt_ms = None          # 마지막 생존 확인 응답 시간
        self.cpu = ""               # CPU 형명 (연결 때 1회 읽음)
        self.since = 0.0            # 연결된 시각
        self.manual_off = False     # [해제] 버튼으로 끊음 → 자동 재연결 안 함 ([연결] 누를 때까지)

    def connect(self, cfg) -> tuple:
        """연결 + SM400(항상 ON) 시험 읽기로 프로토콜까지 확인.
        이미 같은 대상에 정상 연결돼 있으면 끊지 않고 그대로 사용
        (MC 프로토콜 포트는 보통 동시 접속 1개라, 끊고 바로 다시 붙으면 PLC가 슬롯을 늦게 풀어 타임아웃 날 수 있음)
        """
        same = self.cfg is not None and (self.cfg.ip, int(self.cfg.port), self.cfg.plctype, self.cfg.commtype) == \
            (cfg.ip, int(cfg.port), cfg.plctype, cfg.commtype)
        self.cfg = cfg
        self.manual_off = False
        if not HAVE_MC:
            return False, "pymcprotocol 패키지가 없습니다: pip install pymcprotocol"
        with self._lock:
            if self.connected and same:
                try:
                    self.mc.batchread_bitunits("SM400", 1)
                    return True, "이미 연결됨"
                except Exception:
                    pass
            self._close_nolock()
            try:
                mc = pymcprotocol.Type3E(plctype=cfg.plctype)
                if cfg.commtype == "ascii":
                    mc.setaccessopt(commtype="ascii")
                mc.soc_timeout = 3
                mc.connect(cfg.ip, int(cfg.port))
            except socket.timeout:
                return self._fail_msg(
                    f"TCP 연결 응답 없음 ({cfg.ip}:{cfg.port}). IP/포트 확인. "
                    "또는 이 포트를 다른 프로그램이나 이전 실행이 점유 중 (MC 포트는 보통 1개만 접속 가능) "
                    "→ 다른 실행 창 종료 / GX Works2 오픈설정에서 '생존 확인' 사용 / PLC 리셋")
            except ConnectionRefusedError:
                return self._fail_msg(f"연결 거부 ({cfg.ip}:{cfg.port}). GX Works2 오픈 설정의 포트번호·TCP·MC프로토콜 확인 후 PLC에 쓰기+리셋")
            except OSError as e:
                return self._fail_msg(f"네트워크 오류 ({cfg.ip}:{cfg.port}): {e}. PC와 PLC가 같은 대역인지 확인")
            try:
                mc.batchread_bitunits("SM400", 1)
            except Exception as e:
                try:
                    mc.close()
                except Exception:
                    pass
                return self._fail_msg(
                    f"TCP는 연결됐지만 MC 응답 없음/오류 ({e}). 통신코드(binary/ascii)와 PLC 종류({cfg.plctype})가 "
                    "GX Works2 설정과 같은지 확인")
            self.mc, self.connected, self.last_error = mc, True, ""
            self.last_ok = self.since = time.time()
            try:
                self.cpu = mc.read_cputype()[0]
            except Exception:
                self.cpu = ""
            LOG.info("PLC", f"연결됨 {cfg.ip}:{cfg.port} ({cfg.plctype}, {cfg.commtype}{', ' + self.cpu if self.cpu else ''})")
            return True, "연결됨"

    def _fail_msg(self, msg):
        if msg != self.last_error:   # 자동 재연결 시 같은 오류 반복 로그 방지
            LOG.error("PLC", msg)
        self.last_error = msg
        return False, msg

    def _close_nolock(self):
        if self.mc is not None:
            try:
                self.mc.close()
            except Exception:
                pass
        self.mc, self.connected = None, False

    def close(self, manual: bool = False):
        """manual=True: 사용자가 [해제] → 자동 재연결 멈춤"""
        with self._lock:
            if manual:
                self.manual_off = True
            self._close_nolock()
        if manual:
            LOG.info("PLC", f"연결 해제 (Studio 에서 직접) {getattr(self.cfg, 'ip', '')}:{getattr(self.cfg, 'port', '')} - [연결]을 누를 때까지 다시 붙지 않음")

    def maybe_reconnect(self):
        """끊긴 경우 3초마다 재연결 시도 (라우터 스레드에서 호출). [해제]로 끊은 건 다시 붙지 않음"""
        if self.connected or self.manual_off or self.cfg is None or not self.cfg.enabled:
            return
        if time.time() - self._last_try < 3.0:
            return
        self._last_try = time.time()
        ok, msg = self.connect(self.cfg)
        if not ok:
            self.last_error = msg

    def read(self, device: str) -> int:
        dev = device.strip().upper()
        kind = device_kind(dev)
        with self._lock:
            if not self.connected:
                raise ConnectionError("PLC 미연결")
            try:
                if kind == "bit":
                    v = int(self.mc.batchread_bitunits(dev, 1)[0])
                else:
                    v = int(self.mc.batchread_wordunits(dev, 1)[0])
                self.last_ok = time.time()
                return v
            except Exception as e:
                self._fail(e)
                raise

    def write(self, device: str, value: int) -> bool:
        dev = device.strip().upper()
        kind = device_kind(dev)
        with self._lock:
            if not self.connected:
                return False
            try:
                if kind == "bit":
                    self.mc.batchwrite_bitunits(dev, [1 if value else 0])
                else:
                    self.mc.batchwrite_wordunits(dev, [int(value)])
                self.last_ok = time.time()
                return True
            except Exception as e:
                self._fail(e)
                return False

    def write_block(self, device: str, values) -> bool:
        """워드 디바이스 연속 쓰기 (메인 컨트롤 상태 블록용)"""
        dev = device.strip().upper()
        if device_kind(dev) != "word":
            raise ValueError(f"워드 디바이스만: {dev}")
        with self._lock:
            if not self.connected:
                return False
            try:
                self.mc.batchwrite_wordunits(dev, [((int(v) & 0xFFFF) ^ 0x8000) - 0x8000 for v in values])
                self.last_ok = time.time()
                return True
            except Exception as e:
                self._fail(e)
                return False

    def heartbeat(self, period: float = 1.0):
        """생존 확인: 1초 넘게 통신이 없으면 SM400(항상 ON) 을 읽어 본다. 실패하면 연결 해제 → 화면이 빨강"""
        if not self.connected or time.time() - self.last_ok < period:
            return
        with self._lock:
            if not self.connected:
                return
            t0 = time.time()
            try:
                v = int(self.mc.batchread_bitunits("SM400", 1)[0])
            except Exception as e:
                self._fail(e)
                return
            self.rtt_ms = round((time.time() - t0) * 1000, 1)
            if v != 1:
                LOG.warn("PLC", f"SM400 = {v} (항상 ON 이어야 함)")
            self.last_ok = time.time()

    def state(self) -> dict:
        c = self.cfg
        now = time.time()
        return {"connected": self.connected, "error": self.last_error, "manual_off": self.manual_off,
                "ip": getattr(c, "ip", ""), "port": getattr(c, "port", 0),
                "plctype": getattr(c, "plctype", ""), "commtype": getattr(c, "commtype", ""),
                "cpu": self.cpu if self.connected else "", "rtt_ms": self.rtt_ms if self.connected else None,
                "ok_age": round(now - self.last_ok, 1) if self.connected and self.last_ok else None,
                "up_s": round(now - self.since) if self.connected and self.since else None}

    def _fail(self, e):
        self.last_error = str(e)
        LOG.error("PLC", f"통신 오류 → 연결 해제: {e}")
        self._close_nolock()
