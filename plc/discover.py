"""
네트워크에서 PLC 찾기
---------------------
PLC IP를 모를 때, 이 PC가 붙어 있는 네트워크(같은 /24 대역)를 훑어서 미쓰비시 PLC를 찾는다.

1) 대역의 각 IP에 몇 개 포트로 짧게 TCP 접속 시도 (병렬)
     - 5007 (MELSOFT 접속 = GX Works2 가 붙는 포트) 열림 → 미쓰비시 Q/L/iQ 내장 이더넷 CPU 로 추정
     - 그 밖의 후보 포트(설정 포트, 5000~5002, 5010, 1025~1027) 열림 → MC 프로토콜 포트 후보
     - '거부'라도 응답이 오면 그 IP에 장비는 살아 있음
2) 열린 후보 포트에 MC 3E 로 SM400 읽기 + CPU 형명 읽기 → 실제 MC 포트·통신코드·CPU 형명 확인
   (로봇 IP, 이 PC, 지금 연결 중인 PLC 포트에는 MC 시험을 보내지 않음)

결과를 PLC 탭에서 골라 [사용 + 연결] 하면 IP·포트·PLC 종류·통신코드가 설정에 들어간다.
UDP 브로드캐스트 방식(GX Works2 'CPU 검색')은 쓰지 않음: 같은 대역 TCP 확인만으로 충분하고 방화벽 영향이 적음.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor

try:
    import pymcprotocol
except Exception:
    pymcprotocol = None

MELSOFT_PORT = 5007
BASE_CANDIDATES = [5000, 5001, 5002, 5010, 1025, 1026, 1027]
MAX_HOSTS = 1024


def local_ipv4() -> list:
    """이 PC의 IPv4 주소들 (루프백·링크로컬 제외)"""
    ips = set()
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    for probe in ("192.168.0.1", "10.0.0.1", "8.8.8.8"):     # 기본 경로 NIC (패킷은 보내지 않음)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 9))
            ips.add(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    out = []
    for ip in sorted(ips):
        a = ipaddress.ip_address(ip)
        if a.is_loopback or a.is_link_local or a.is_unspecified:
            continue
        out.append(ip)
    return out


def default_ranges() -> list:
    """이 PC 주소마다 같은 /24 대역 (예: 192.168.3.0/24)"""
    nets = []
    for ip in local_ipv4():
        n = str(ipaddress.ip_network(f"{ip}/24", strict=False))
        if n not in nets:
            nets.append(n)
    return nets


def parse_hosts(text: str) -> list:
    """'192.168.3.0/24', '192.168.3.10-50', '192.168.3.39' 를 쉼표로 여러 개"""
    hosts = []
    for part in re.split(r"[,\s]+", (text or "").strip()):
        if not part:
            continue
        if "/" in part:
            net = ipaddress.ip_network(part, strict=False)
            if net.num_addresses > MAX_HOSTS + 2:
                raise ValueError(f"{part}: 너무 넓습니다 (/22 보다 좁게)")
            hosts += [str(h) for h in (net.hosts() if net.num_addresses > 2 else net)]
        elif "-" in part:
            a, b = part.split("-", 1)
            start = ipaddress.ip_address(a)
            end = ipaddress.ip_address(b) if "." in b else ipaddress.ip_address(a.rsplit(".", 1)[0] + "." + b)
            if int(end) < int(start):
                start, end = end, start
            if int(end) - int(start) >= MAX_HOSTS:
                raise ValueError(f"{part}: IP가 너무 많습니다 ({MAX_HOSTS}개 이하)")
            hosts += [str(ipaddress.ip_address(i)) for i in range(int(start), int(end) + 1)]
        else:
            hosts.append(str(ipaddress.ip_address(part)))
    hosts = list(dict.fromkeys(hosts))
    if not hosts:
        raise ValueError("찾을 범위를 입력하세요 (예: 192.168.3.0/24)")
    if len(hosts) > MAX_HOSTS:
        raise ValueError(f"IP가 너무 많습니다 ({len(hosts)}개, {MAX_HOSTS}개 이하)")
    return hosts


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


def mc_identify(ip, port, plctypes=("Q", "iQ-R"), timeout=1.0):
    """MC 3E 로 SM400 읽기 → 성공하면 CPU 형명까지. 실패하면 None"""
    if pymcprotocol is None:
        return None
    for plctype in plctypes:
        for comm in ("binary", "ascii"):
            mc = None
            try:
                mc = pymcprotocol.Type3E(plctype=plctype)
                if comm == "ascii":
                    mc.setaccessopt(commtype="ascii")
                mc.soc_timeout = timeout
                mc.connect(ip, port)
                v = int(mc.batchread_bitunits("SM400", 1)[0])
                cpu = ""
                try:
                    cpu = mc.read_cputype()[0]
                except Exception:
                    pass
                return {"plctype": plctype, "commtype": comm, "sm400": v, "cpu": cpu}
            except Exception:
                pass
            finally:
                try:
                    if mc is not None:
                        mc.close()
                except Exception:
                    pass
    return None


def guess_plctype(cpu: str, fallback: str) -> str:
    c = (cpu or "").upper()
    if c.startswith("R") and "CPU" in c:
        return "iQ-R"
    if c.startswith("L0") or c.startswith("L2") or c.startswith("L6"):
        return "L"
    if c.startswith("Q"):
        return "Q"
    return fallback


def discover(ranges: str = "", cfg_port: int = 5000, plctype: str = "Q", skip=None, known=None,
             timeout: float = 0.4, extra_ports=None) -> dict:
    """skip: 건드리지 않을 (ip, port) - 지금 연결 중인 PLC.  known: {ip: '로봇 R2'} - MC 시험 안 보냄"""
    known = dict(known or {})
    me = set(local_ipv4())
    for ip in me:
        known.setdefault(ip, "이 PC")
    text = ranges or ",".join(default_ranges())
    hosts = parse_hosts(text)
    ports = sorted({MELSOFT_PORT, int(cfg_port or 5000), *BASE_CANDIDATES, *(extra_ports or [])})
    pairs = [(h, p) for h in hosts for p in ports if (h, p) != tuple(skip or ())]
    with ThreadPoolExecutor(max_workers=128) as ex:
        states = list(ex.map(lambda hp: _tcp(hp[0], hp[1], timeout), pairs))
    per = {}
    for (h, p), st in zip(pairs, states):
        if st in ("open", "closed"):
            d = per.setdefault(h, {"open": [], "alive": True})
            if st == "open":
                d["open"].append(p)
    if skip and skip[0] in hosts:
        per.setdefault(skip[0], {"open": [], "alive": True})["connected_port"] = int(skip[1])
    plctypes = [plctype] + [t for t in ("Q", "iQ-R") if t != plctype]
    found = []
    for ip in sorted(per, key=lambda x: tuple(int(o) for o in x.split("."))):
        d = per[ip]
        row = {"ip": ip, "open": sorted(d["open"]), "label": known.get(ip, ""),
               "melsoft": MELSOFT_PORT in d["open"], "mc": [], "connected_port": d.get("connected_port")}
        if ip not in known:
            for p in row["open"]:
                if p == MELSOFT_PORT or p == 5006:
                    continue
                r = mc_identify(ip, p, plctypes)
                if r:
                    r["port"] = p
                    r["plctype"] = guess_plctype(r.get("cpu"), r["plctype"])
                    row["mc"].append(r)
        row["is_plc"] = bool(row["mc"]) or row["melsoft"] or bool(row["connected_port"])
        found.append(row)
    found.sort(key=lambda r: (not r["is_plc"], tuple(int(o) for o in r["ip"].split("."))))
    return {"ranges": text, "hosts": len(hosts), "ports": ports, "local": sorted(me), "found": found,
            "plcs": sum(1 for r in found if r["is_plc"])}
