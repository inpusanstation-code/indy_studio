"""ST2 HMI 중계 시험: 가짜 PLC(127.0.0.1) + 임시 파일. 실제 PLC·로봇에는 접속하지 않는다"""
import os, sys, tempfile, threading, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from types import SimpleNamespace as NS
from fake_mc_server import FakeMcServer
from plc.hub import PlcHub
from plc.hmi_relay import HmiRelay

class Srv(FakeMcServer):
    """가짜 PLC 보충: CPU 형명 읽기는 거절, 비트 디바이스 워드 읽기는 16점씩 묶음"""
    def _handle(self, req):
        import struct
        from fake_mc_server import _name
        cmd, sub = struct.unpack_from("<HH", req, 11)
        if cmd == 0x0101:
            return bytes.fromhex("d000") + req[2:7] + struct.pack("<HH", 2, 0xC059)
        num, code, cnt = int.from_bytes(req[15:18], "little"), req[18], struct.unpack_from("<H", req, 19)[0]
        if cmd == 0x0401 and sub == 0 and code in (0x9C, 0x9D, 0x90):
            v = [sum((1 if self.mem.get(_name(code, num + i * 16 + k), 0) else 0) << k for k in range(16)) for i in range(cnt)]
            return bytes.fromhex("d000") + req[2:7] + struct.pack("<HH", 2 + 2 * cnt, 0) + struct.pack("<%dH" % cnt, *v)
        return super()._handle(req)

def check(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c: check.bad += 1
check.bad = 0
srv = Srv().start()
for k, v in {"SM400": 1, "D200": 26, "D1021": 2, "D212": 3, "D1029": 0, "D1074": 1, "X11": 1, "X100": 1, "Y124": 1, "Y126": 1, "M3110": 1}.items(): srv.set(k, v)
hub = PlcHub()
cfg = NS(ip="127.0.0.1", port=srv.port, plctype="Q", commtype="binary", enabled=True, name="ST_PLC")
print(hub.connect(cfg))
p = os.path.join(tempfile.mkdtemp(), "plc30.dat")
r = HmiRelay(hub, {"plc_ip": "127.0.0.1", "path": p, "period_ms": 300}).start()
lat, t_end = [], time.time() + 3
while time.time() < t_end:            # 핸드셰이크처럼 같은 연결로 계속 읽기
    t = time.time(); hub.read("D1040"); lat.append(time.time() - t); time.sleep(0.02)
time.sleep(0.5)
def load():
    for _ in range(50):
        try: return open(p, encoding="utf-8").read().split("\n")
        except OSError: time.sleep(0.02)
a = load(); print("\n".join(x[:60] for x in a))
d = {tuple(x.split()[:2]): [int(v) for v in x.split()[2:]] for x in a if x[:2] in ("D ", "X ", "Y ", "M ")}
check("D212 읽음", d[("D", "200")][12] == 3)
check("형식·블록 8개", a[0] == "ST2HMI1" and a[2] == "err " and "END" in a and len(d) == 8 and ("D", "7000") in d)
check("워드 값", d[("D", "200")][0] == 26 and d[("D", "1000")][21] == 2 and d[("D", "1000")][74] == 1)
check("비트 값", d[("X", "16")][0] == 2 and d[("X", "256")][0] == 1 and d[("Y", "288")][0] == (1 << 4 | 1 << 6) and (d[("M", "2992")][(3110 - 2992) // 16] >> ((3110 - 2992) % 16)) & 1)
check("PLC 에 쓴 것 없음", srv.writes == [])
check("접속 1개", len(srv.conns) == 1)
check("핸드셰이크 읽기 지연 최대 %.0f ms" % (max(lat) * 1000), max(lat) < 0.2)
hub.close(); time.sleep(1); b = load()
check("끊기면 값 없이 err", "끊김" in b[2] and not any(x.startswith("D ") for x in b))
hub.primary.manual_off = False
hub.connect(cfg); time.sleep(1); check("다시 붙으면 복귀", load()[2] == "err ")
r.path = r"Z:\없는폴더\x.dat"; time.sleep(0.5)
t = time.time(); hub.read("D1040"); check("HMI PC 못 찾아도 PLC 읽기 정상", time.time() - t < 0.3)
r.stop(); hub.close(); srv.stop()
sys.exit(check.bad)
