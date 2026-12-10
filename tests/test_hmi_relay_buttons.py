"""ST2 HMI 버튼 → Studio 중계 → 가짜 PLC 쓰기 시험 (실제 PLC 접속 없음)"""
import os, sys, tempfile, time, subprocess
T = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [os.path.join(T, ".."), T]
from types import SimpleNamespace as NS
src = open(os.path.join(T, "test_hmi_relay.py"), encoding="utf-8").read().split("def check(")[0]
exec(src)
def check(n, c):
    print(("OK   " if c else "FAIL ") + n); check.bad += 0 if c else 1
check.bad = 0
srv = Srv().start(); hub = PlcHub()
hub.connect(NS(ip="127.0.0.1", port=srv.port, plctype="Q", commtype="binary", enabled=True, name="ST_PLC"))
d = tempfile.mkdtemp(); p = os.path.join(d, "plc30.dat"); cp = os.path.join(d, "hmi_cmd.dat")
def cmd(i, seq, dev, val):
    open(cp, "w", encoding="utf-8").write(f"ST2CMD1\nid {i}\nseq {seq}\ndev {dev}\nval {val}\nEND\n")
open(cp, "w").write("ST2CMD1\nid 1\nseq 999.1\ndev M3001\nval pulse\nEND\n")   # Studio 켜기 전 옛 명령
r = HmiRelay(hub, {"plc_ip": "127.0.0.1", "path": p, "period_ms": 300, "write_bits": {"M3000": "switch", "M3001": "pulse", "M3004": "pulse", "M3003": "switch", "M3104": "pulse", "M3105": "pulse", "M3106": "pulse"}}).start()
time.sleep(1.5)
check("옛 명령 무시", srv.writes == [])
def cur(): return open(p, encoding="utf-8").read().split("\n")[1][4:]
def note():
    for l in open(p, encoding="utf-8").read().split("\n"):
        if l.startswith("cmd "): return l[4:]
    return ""
cmd(2, cur(), "M3001", "pulse"); time.sleep(2)
check("시작 펄스 ON→OFF", srv.writes == [("M3001", 1), ("M3001", 0)]); check("결과 완료", note() == "2 완료")
cmd(3, cur(), "M3003", "1"); time.sleep(1.5); check("정지 ON", srv.writes[-1] == ("M3003", 1) and srv.get("M3003") == 1)
cmd(4, cur(), "M3003", "0"); time.sleep(1.5); check("정지 OFF", srv.writes[-1] == ("M3003", 0))
n = len(srv.writes)
cmd(5, cur(), "D1000", "1"); time.sleep(1.5); check("허용 안 된 주소 거부", len(srv.writes) == n and "허용 안 된" in note())
cmd(6, cur(), "M3001", "1"); time.sleep(1.5); check("펄스 주소에 ON 거부", len(srv.writes) == n and "잘못된" in note())
cmd(7, "999.5", "M3105", "pulse"); time.sleep(1.5); check("오래된 seq 거부", len(srv.writes) == n and "오래된" in note())
cmd(7, cur(), "M3105", "pulse"); time.sleep(1.5); check("같은 id 다시 안 함", len(srv.writes) == n)
for i, dv in ((8, "M3106"), (9, "M3105"), (10, "M3104")):
    cmd(i, cur(), dv, "pulse"); time.sleep(1.8)
n2 = len(srv.writes); cmd(11, cur(), "M3004", "pulse"); time.sleep(1.8)
check("단독 시작 M3004 펄스", srv.writes[n2:] == [("M3004", 1), ("M3004", 0)])
srv.writes[n2:] = []
cmd(12, cur(), "M3004", "manpulse"); time.sleep(1.8)
check("단독 시작 = M3000 켠 뒤 M3004 펄스", srv.writes[n2:] == [("M3000", 1), ("M3004", 1), ("M3004", 0)])
cmd(13, cur(), "M3105", "manpulse"); time.sleep(1.5)
check("다른 주소 manpulse 거부", len(srv.writes) == n2 + 3)
cmd(14, cur(), "M3106", "resume"); time.sleep(3)
check("멈춘 곳부터 계속 = M3104 펄스 뒤 M3106 펄스", srv.writes[n2 + 3:] == [("M3104", 1), ("M3104", 0), ("M3106", 1), ("M3106", 0)])
srv.writes[n2:] = []
check("재시작·초기화·알람리셋 펄스", srv.writes[n:] == [("M3106", 1), ("M3106", 0), ("M3105", 1), ("M3105", 0), ("M3104", 1), ("M3104", 0)])
r.stop(); hub.close(); srv.stop(); sys.exit(check.bad)
