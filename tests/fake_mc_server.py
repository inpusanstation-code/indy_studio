"""
시험용 가짜 PLC: MC 프로토콜 3E 바이너리 (Q 시리즈) TCP 서버 - 일괄 읽기/쓰기(워드·비트)만
    srv = FakeMcServer(); srv.start(); srv.port → pymcprotocol 로 접속
    srv.mem["D1040"] = 1  /  srv.get("D1044")
"""
import socket
import struct
import threading

CODES = {0xA8: "D", 0x90: "M", 0x91: "SM", 0x9C: "X", 0x9D: "Y", 0xB4: "W", 0xA0: "B", 0x92: "L"}
HEX = ("X", "Y", "W", "B")


def _name(code, num):
    p = CODES.get(code, f"?{code:X}")
    return f"{p}{num:X}" if p in HEX else f"{p}{num}"


class FakeMcServer:
    def __init__(self, host="127.0.0.1", port=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(2)
        self.port = self.sock.getsockname()[1]
        self.mem = {}
        self.writes = []          # (디바이스, 값) 쓰기 기록 (순서 확인용)
        self.lock = threading.Lock()
        self._stop = False
        self.conns = []

    def get(self, dev):
        with self.lock:
            return self.mem.get(dev, 0)

    def set(self, dev, v):
        with self.lock:
            self.mem[dev] = int(v)

    def start(self):
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def stop(self):
        self._stop = True
        for c in self.conns:
            try:
                c.close()
            except Exception:
                pass
        try:
            self.sock.close()
        except Exception:
            pass

    def drop_clients(self):
        for c in self.conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except Exception:
                pass
        self.conns = []

    def _accept(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except Exception:
                return
            self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        buf = b""
        while not self._stop:
            try:
                d = c.recv(4096)
            except Exception:
                return
            if not d:
                return
            buf += d
            while len(buf) >= 9:
                ln = struct.unpack_from("<H", buf, 7)[0]
                if len(buf) < 9 + ln:
                    break
                req, buf = buf[:9 + ln], buf[9 + ln:]
                try:
                    c.sendall(self._handle(req))
                except Exception:
                    return

    def _handle(self, req):
        head = req[2:7]
        cmd, sub = struct.unpack_from("<HH", req, 11)
        body = req[15:]
        num = int.from_bytes(body[0:3], "little")
        code = body[3]
        cnt = struct.unpack_from("<H", body, 4)[0]
        data = b""
        with self.lock:
            names = [_name(code, num + i) for i in range(cnt)]
            if cmd == 0x0401 and sub == 0:
                data = b"".join(struct.pack("<h", ((self.mem.get(n, 0) & 0xFFFF) ^ 0x8000) - 0x8000) for n in names)
            elif cmd == 0x0401 and sub == 1:
                bits = [1 if self.mem.get(n, 0) else 0 for n in names] + [0]
                data = bytes((bits[i] << 4) | bits[i + 1] for i in range(0, cnt, 2))
            elif cmd == 0x1401 and sub == 0:
                for i, n in enumerate(names):
                    v = struct.unpack_from("<h", body, 6 + 2 * i)[0] & 0xFFFF
                    self.mem[n] = v
                    self.writes.append((n, v))
            elif cmd == 0x1401 and sub == 1:
                raw = body[6:]
                for i, n in enumerate(names):
                    b = raw[i // 2]
                    v = (b >> 4) & 1 if i % 2 == 0 else b & 1
                    self.mem[n] = v
                    self.writes.append((n, v))
            else:
                return b"\xd0\x00" + head + struct.pack("<HH", 2, 0xC059)
        return b"\xd0\x00" + head + struct.pack("<HH", 2 + len(data), 0) + data
