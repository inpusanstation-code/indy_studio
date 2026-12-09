"""
PLC 열린 포트 탐색
------------------
1) 지정 포트들에 TCP 접속을 병렬로 시도 → open / closed(거부) / 응답없음 분류
2) 열린 포트에 MC 프로토콜 3E 로 SM400(항상 ON) 읽기 시도
   → binary / ascii, 설정된 PLC 종류(+ iQ-R) 조합으로 실제 MC 포트인지와 통신코드를 판별
각 시도는 즉시 소켓을 닫으므로 PLC 연결 슬롯을 오래 점유하지 않음.

주의: 이미 다른 프로그램이 접속 중인 MC 포트는 PLC에 따라 '응답없음'으로 보일 수 있음.
"""
from __future__ import annotations

import re
import socket
from concurrent.futures import ThreadPoolExecutor

try:
    import pymcprotocol
except Exception:
    pymcprotocol = None

DEFAULT_SPEC = "1025-1040, 2000-2010, 3000-3010, 4990-5020, 5550-5560, 8000-8010, 10000-10010"
MAX_PORTS = 3000


def parse_ports(spec: str):
    ports = set()
    for part in re.split(r"[,\s]+", (spec or "").strip()):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = int(a), int(b)
            if a > b:
                a, b = b, a
            ports.update(range(a, b + 1))
        else:
            ports.add(int(part))
    ports = sorted(p for p in ports if 1 <= p <= 65535)
    if len(ports) > MAX_PORTS:
        raise ValueError(f"포트가 너무 많습니다 ({len(ports)}개). {MAX_PORTS}개 이하로 지정하세요.")
    if not ports:
        raise ValueError("포트를 입력하세요 (예: 5000-5010, 6000)")
    return ports


def _tcp(ip, port, timeout):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        return "open"
    except ConnectionRefusedError:
        return "closed"
    except socket.timeout:
        return "timeout"
    except OSError:
        return "error"
    finally:
        try:
            s.close()
        except Exception:
            pass


def _mc_probe(ip, port, plctypes):
    if pymcprotocol is None:
        return None
    for plctype in plctypes:
        for comm in ("binary", "ascii"):
            mc = None
            try:
                mc = pymcprotocol.Type3E(plctype=plctype)
                if comm == "ascii":
                    mc.setaccessopt(commtype="ascii")
                mc.soc_timeout = 1.0
                mc.connect(ip, port)
                v = mc.batchread_bitunits("SM400", 1)[0]
                return {"plctype": plctype, "commtype": comm, "sm400": int(v)}
            except Exception:
                pass
            finally:
                try:
                    if mc is not None:
                        mc.close()
                except Exception:
                    pass
    return None


def scan(ip: str, spec: str = DEFAULT_SPEC, plctype: str = "Q", skip_port: int = None,
         timeout: float = 0.6) -> dict:
    ip = (ip or "").strip()
    socket.inet_aton(ip)  # 형식 확인
    ports = parse_ports(spec)
    if skip_port in ports:
        ports.remove(skip_port)
    with ThreadPoolExecutor(max_workers=64) as ex:
        states = dict(zip(ports, ex.map(lambda p: _tcp(ip, p, timeout), ports)))
    open_ports = [p for p, s in states.items() if s == "open"]
    plctypes = [plctype] + [t for t in ("iQ-R",) if t != plctype]
    results = []
    for p in open_ports:  # MC 시험은 순차 (PLC 부하/슬롯 점유 최소화)
        mc = _mc_probe(ip, p, plctypes)
        results.append({"port": p, "mc": mc})
    n_timeout = sum(1 for s in states.values() if s == "timeout")
    n_closed = sum(1 for s in states.values() if s == "closed")
    return {"ip": ip, "scanned": len(ports) + (1 if skip_port else 0), "open": results,
            "closed": n_closed, "timeout": n_timeout, "skipped": skip_port,
            "reachable": n_closed > 0 or bool(open_ports)}
