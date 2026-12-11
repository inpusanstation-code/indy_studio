# -*- coding: utf-8 -*-
"""ST1 패널 버튼용 PLC10 연결 (MC 프로토콜 3E 바이너리, TCP, 표준 라이브러리만).

- 읽기: D7200~D7239, M664, M720 (패널에 보이는 값 중 ST1 모니터가 안 주는 것 포함)
- 쓰기: st1_screen.json 에 있는 ST1 현장 패널(GP-Pro)의 스위치 주소·값만. 그 밖의 주소는 거절.
  비트 스위치(순간 ON) = 1 쓰고 잠깐 뒤 0, 워드 스위치(상수 쓰기 N) = N 한 번.
"""
import json
import os
import re
import socket
import struct
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEV = {"D": 0xA8, "M": 0x90, "X": 0x9C, "Y": 0x9D, "B": 0xA0}
HEX_DEV = {"X", "Y", "B"}


def _split(addr):
    m = re.match(r"^([A-Z]+)([0-9A-F]+)$", addr)
    dev, num = m.group(1), m.group(2)
    return dev, int(num, 16 if dev in HEX_DEV else 10)


class MC3E:
    def __init__(self, host, port, timeout=2.0):
        self.host, self.port, self.timeout = host, port, timeout
        self.sock = None

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _req(self, cmd, sub, body):
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.port), self.timeout)
            self.sock.settimeout(self.timeout)
        data = struct.pack("<HHH", 0x0010, cmd, sub) + body          # 감시 타이머 4초
        frame = struct.pack("<HBBHBH", 0x0050, 0x00, 0xFF, 0x03FF, 0x00, len(data)) + data
        try:
            self.sock.sendall(frame)
            head = self._recv(9)
            n = struct.unpack("<H", head[7:9])[0]
            rest = self._recv(n)
        except Exception:
            self.close()
            raise
        end = struct.unpack("<H", rest[:2])[0]
        if end != 0:
            raise IOError("PLC 응답 오류 0x%04X" % end)
        return rest[2:]

    def _recv(self, n):
        b = b""
        while len(b) < n:
            c = self.sock.recv(n - len(b))
            if not c:
                raise IOError("PLC 연결 끊김")
            b += c
        return b

    @staticmethod
    def _dev(addr, count):
        dev, num = _split(addr)
        return struct.pack("<I", num)[:3] + bytes([DEV[dev]]) + struct.pack("<H", count)

    def read_words(self, addr, count):
        r = self._req(0x0401, 0x0000, self._dev(addr, count))
        return list(struct.unpack("<%dH" % count, r[:count * 2]))

    def read_bits(self, addr, count):
        r = self._req(0x0401, 0x0001, self._dev(addr, count))
        out = []
        for b in r:
            out += [(b >> 4) & 1, b & 1]
        return out[:count]

    def write_word(self, addr, value):
        self._req(0x1401, 0x0000, self._dev(addr, 1) + struct.pack("<H", value & 0xFFFF))

    def write_bit(self, addr, on):
        self._req(0x1401, 0x0001, self._dev(addr, 1) + bytes([0x10 if on else 0x00]))


def load_switches():
    """ST1 현장 패널의 스위치 목록 (st1_screen.json) → 허용할 쓰기"""
    j = json.load(open(os.path.join(HERE, "static", "st1", "st1_screen.json"), encoding="utf-8"))
    out = []
    for i, p in enumerate(j["parts"]):
        if "스위치" not in p["kind"]:
            continue
        if p["kind"] == "비트 스위치":
            hold = 1.2 if "1초" in p["note"] else 0.3
            out.append({"i": i, "addr": p["addr"], "type": "bit", "hold": hold, "note": p["note"]})
        else:
            m = re.search(r"상수 쓰기 (\d+)", p["note"])
            if m:
                out.append({"i": i, "addr": p["addr"], "type": "word", "value": int(m.group(1)), "note": p["note"]})
    return {s["i"]: s for s in out}


class St1Plc:
    def __init__(self, cfg):
        self.cfg = cfg or {}
        self.enabled = bool(self.cfg.get("enabled")) and bool(self.cfg.get("port"))
        self.mc = MC3E(self.cfg.get("host", "192.168.3.10"), int(self.cfg.get("port") or 0))
        self.lock = threading.Lock()
        self.vals, self.ok, self.err, self.t = {}, False, "꺼짐 (line_hmi.json st1_plc)", 0.0
        self.switches = load_switches()
        self.log = os.path.join(HERE, "st1_press.log")
        if self.enabled:
            self.err = "연결 중"
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                with self.lock:
                    w = self.mc.read_words("D7200", 40)
                    m664 = self.mc.read_bits("M664", 1)[0]
                    m720 = self.mc.read_bits("M720", 1)[0]
                v = {"D%d" % (7200 + i): x for i, x in enumerate(w)}
                v.update(M664=m664, M720=m720)
                self.vals, self.ok, self.err, self.t = v, True, "", time.time()
            except Exception as e:  # noqa: BLE001
                self.ok, self.err = False, str(e)[:100]
                time.sleep(2)
            time.sleep(0.5)

    def status(self):
        return {"enabled": self.enabled, "ok": self.ok and time.time() - self.t < 5, "err": self.err,
                "plc": "%s:%s" % (self.mc.host, self.mc.port), "values": self.vals}

    def press(self, i, who=""):
        s = self.switches.get(int(i))
        if s is None:
            return {"ok": False, "msg": "패널에 없는 버튼"}
        if not self.enabled:
            return {"ok": False, "msg": "PLC10 쓰기 연결이 꺼져 있습니다 (line_hmi.json st1_plc)"}
        try:
            with self.lock:
                if s["type"] == "bit":
                    self.mc.write_bit(s["addr"], 1)
                    time.sleep(s["hold"])
                    self.mc.write_bit(s["addr"], 0)
                    what = "%s 1 → %.1f초 뒤 0" % (s["addr"], s["hold"])
                else:
                    self.mc.write_word(s["addr"], s["value"])
                    what = "%s = %d" % (s["addr"], s["value"])
            ok, msg = True, what
        except Exception as e:  # noqa: BLE001
            ok, msg = False, "쓰기 실패: %s" % e
        try:
            with open(self.log, "a", encoding="utf-8") as f:
                f.write("%s %s %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), who, "OK" if ok else "NG", msg))
        except OSError:
            pass
        return {"ok": ok, "msg": msg}
