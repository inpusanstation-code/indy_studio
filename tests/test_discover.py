"""PLC 찾기 시험: 가짜 MC 3E(바이너리) 서버를 127.0.0.x 에 띄우고 discover() 로 찾는다.
    python tests/test_discover.py
"""
import os
import socket
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plc import discover as D   # noqa: E402

PASS = FAIL = 0


def check(name, cond, info=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK ", name)
    else:
        FAIL += 1
        print("  NG ", name, info)


def fake_mc(host, port, cpu=b"Q03UDVCPU"):
    """SM400 읽기(0401) 와 CPU 형명 읽기(0101) 에만 답하는 3E 바이너리 서버"""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(8)

    def client(c):
        try:
            while True:
                req = c.recv(1024)
                if not req:
                    return
                if req[:2] != b"\x50\x00":          # 바이너리 3E 가 아니면 (ascii 시도) 끊기
                    return
                cmd = int.from_bytes(req[11:13], "little")
                if cmd == 0x0401:
                    data = b"\x10"
                elif cmd == 0x0101:
                    data = cpu.ljust(16, b" ") + (0x4366).to_bytes(2, "little")
                else:
                    return
                body = b"\x00\x00" + data
                c.sendall(b"\xd0\x00\x00\xff\xff\x03\x00" + len(body).to_bytes(2, "little") + body)
        except OSError:
            pass
        finally:
            c.close()

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=client, args=(c,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return srv


def listen_only(host, port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
    s.listen(8)
    return s


def main():
    print("1. 범위 해석")
    check("CIDR /24 = 254개", len(D.parse_hosts("192.168.3.0/24")) == 254)
    check("a-b 축약", D.parse_hosts("192.168.3.10-12") == ["192.168.3.10", "192.168.3.11", "192.168.3.12"])
    check("여러 개·중복 제거", D.parse_hosts("10.0.0.1, 10.0.0.1 10.0.0.2") == ["10.0.0.1", "10.0.0.2"])
    for bad in ("", "10.0.0.0/16", "abc"):
        try:
            D.parse_hosts(bad)
            check(f"잘못된 범위 거부: {bad!r}", False)
        except ValueError:
            check(f"잘못된 범위 거부: {bad!r}", True)
    check("CPU 형명 → 종류", D.guess_plctype("R04CPU", "Q") == "iQ-R" and D.guess_plctype("L02CPU", "Q") == "L"
          and D.guess_plctype("Q03UDVCPU", "iQ-R") == "Q")
    print("   이 PC:", D.local_ipv4(), D.default_ranges())

    print("2. 가짜 PLC 찾기")
    s1 = fake_mc("127.0.0.11", 5001)                 # MC 포트 있는 PLC
    s2 = listen_only("127.0.0.12", 5007)             # GX Works2 포트만 (MC 설정 안 함)
    s3 = fake_mc("127.0.0.13", 5000)                 # 로봇 IP 라고 등록 → MC 시험 안 함
    s4 = fake_mc("127.0.0.14", 5000)                 # 지금 연결 중 → 건너뜀
    try:
        r = D.discover("127.0.0.10-15", 5000, "Q", skip=("127.0.0.14", 5000),
                       known={"127.0.0.13": "로봇 R2"}, timeout=0.3)
        by = {x["ip"]: x for x in r["found"]}
        a = by.get("127.0.0.11", {})
        check("MC PLC 발견", a.get("mc") and a["mc"][0]["port"] == 5001 and a["mc"][0]["commtype"] == "binary", str(a))
        check("CPU 형명 읽음", a.get("mc") and a["mc"][0]["cpu"] == "Q03UDVCPU", str(a))
        b = by.get("127.0.0.12", {})
        check("5007 만 열린 PLC = 추정·MC 없음", b.get("melsoft") and not b.get("mc") and b.get("is_plc"), str(b))
        c = by.get("127.0.0.13", {})
        check("로봇 IP 에는 MC 시험 안 함", c.get("label") == "로봇 R2" and not c.get("mc") and not c.get("is_plc"), str(c))
        d = by.get("127.0.0.14", {})
        check("연결 중 포트 건너뜀", d.get("connected_port") == 5000 and not d.get("mc"), str(d))
        check("PLC 가 위로 정렬", r["found"][0]["is_plc"] and r["plcs"] == 3, str([(x["ip"], x["is_plc"]) for x in r["found"]]))
    finally:
        for s in (s1, s2, s3, s4):
            s.close()
    print("3. 연결 상태 (생존 확인)")
    import time
    from types import SimpleNamespace
    from plc.mc_link import PlcLink
    s5 = fake_mc("127.0.0.15", 5003, cpu=b"Q03UDECPU")
    link = PlcLink()
    cfg = SimpleNamespace(ip="127.0.0.15", port=5003, plctype="Q", commtype="binary", enabled=True)
    ok, msg = link.connect(cfg)
    st = link.state()
    check("연결 + CPU 형명", ok and st["connected"] and st["cpu"] == "Q03UDECPU", f"{msg} {st}")
    link.last_ok -= 2
    link.heartbeat(1.0)
    st = link.state()
    check("생존 확인 성공 → 마지막 응답 갱신", st["ok_age"] is not None and st["ok_age"] < 0.5 and st["rtt_ms"] is not None, str(st))
    s5.close()
    link.mc._sock.close() if hasattr(link.mc, "_sock") else None
    link.last_ok -= 2
    link.heartbeat(1.0)
    st = link.state()
    check("PLC 사라지면 끊김으로", not st["connected"] and st["error"], str(st))
    link.close()
    print(f"\n결과: {PASS} 통과 / {FAIL} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
