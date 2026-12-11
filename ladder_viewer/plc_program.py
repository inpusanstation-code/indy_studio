r"""PLC30에 지금 들어 있는 래더 프로그램을 읽어 와서, 그것을 기준(본 파일)으로 삼는다. PLC에는 쓰지 않는다.

읽는 방법 세 가지 (모두 PLC에 쓰지 않는다):
  ㄷ) FTP (GX Works2 없이) — Q03UDV 내장 이더넷의 FTP 서버. PLC 파라미터 [내장 이더넷 포트 설정]→[FTP 설정]에서 '사용'으로
     해 두어야 열린다(기본 로그인 MELSEC/MELSEC). 프로그램 메모리(드라이브 0)의 *.QPG·PARAM.QPA를 get으로 받는다.
     FtpReader는 USER/PASS/TYPE/PORT/NLST/LIST/RETR/QUIT만 보낸다(액티브 모드, PLC가 PASV를 안 받음)(put·delete·quote run/stop 등은 코드에서 막음).
  ㄱ) GX Works2 [온라인]→[PLC 읽기](파라미터+프로그램)로 읽어 ST2_gxw\plc_read\ 에 .gxw로 저장한 파일을 가져온다 (import_gxw).
     PLC30(Q03UDV 내장 이더넷)은 MC 파일 명령을 받지 않아(종료 코드 C059, 2026-12-11 확인) 지금은 이 방법을 쓴다.
  ㄴ) MC 프로토콜(3E 바이너리) 파일 명령 — 이더넷 모듈(QJ71E71 등)처럼 파일 명령을 받는 곳에서만 된다. 모두 '읽기'다.
    1810 디렉터리/파일 정보 읽기 → 프로그램 메모리(드라이브 0)의 *.QPG, PARAM.QPA … 목록
    1827 파일 열기(읽기 모드 0000) → 1828 파일 읽기(1920바이트씩) → 182A 파일 닫기
쓰기 명령(1829 쓰기, 1822 만들기, 1824 지우기, 원격 RUN/STOP …)은 이 파일에 일부러 없다.

흐름:
    1) read_plc()       PLC 파일을 읽어 ST2_gxw\\plc_read\\<시각>\\ 에 그대로 저장(+ 해독한 IL 글, info.json)
    2) compare()        읽은 프로그램을 .gxw 안 프로그램과 명령 하나하나 비교 (설명문 NOTE는 빼고)
    3) make_base()      ST2_gxw의 .gxw 중 PLC와 가장 많이 같은 것을 골라, 다른 프로그램만 PLC 것으로 바꿔
                        ST2_PLCRead_MMDD_HHMM.gxw 를 만들고 다시 읽어 PLC와 같은지 검증 → 래더 AI 본 파일로 지정
    4) start_work()     작업본(work\\)을 본 파일 내용으로 다시 시작 (이전 작업본은 work\\_backup\\ 에)

    python plc_program.py import [파일]   # ㄱ) GX Works2로 읽어 저장한 .gxw 가져오기 (파일 생략 = plc_read\ 의 가장 새 .gxw)
    python plc_program.py read            # 1) + 2) (본 파일과 비교)
    python plc_program.py base            # 1) ~ 4)
    python plc_program.py files           # PLC 파일 목록만 (MC)
    python plc_program.py ftp [PLC]       # ㄷ) FTP로 읽기 (PLC FTP 설정 '사용'일 때)
    python plc_program.py decode <폴더>   # 저장해 둔 읽기 결과를 다시 해독
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import struct
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

# PLC 프로그램 이름 → 작업본 이름 (뷰어·시뮬레이터가 예전부터 DUMMY_MAIN으로 부름)
WORK_KEY = {"ST2_SOLO": "DUMMY_MAIN", "DUMMY": "DUMMY_MAIN"}
CHUNK = 1920                        # 1828 한 번에 읽을 수 있는 최대 바이트


class PlcReadError(Exception):
    pass


class McFileUnsupported(PlcReadError):
    pass


GX_STEPS_PREFIX = "이 PLC(내장 이더넷 포트)는 MC 프로토콜로 프로그램 파일을 내주지 않습니다(C059). "


def gx_steps(c: dict) -> str:
    return (f"GX Works2에서 {c['id']}({c['host']})에 연결해 [온라인]→[PLC 읽기]→ 파라미터+프로그램 선택→[실행]으로 읽은 뒤 "
            f"[프로젝트]→[다른 이름으로 저장]으로 {c['inbox']}\\ 에 영문 이름(.gxw)으로 저장하고 "
            "다시 [PLC 기준으로 맞추기]를 누르세요. PLC에 쓰는 단계는 없습니다.")


GX_STEPS = "GX Works2 [PLC 읽기] 후 plc_read 폴더에 .gxw로 저장"


def work_key(plc_name: str) -> str:
    return WORK_KEY.get(plc_name.upper(), plc_name.upper())


# ---------------------------------------------------------------- MC 파일 읽기 (읽기 전용)
class FtpReader:
    """PLC FTP 서버에서 파일을 받기만 한다. 보낼 수 있는 명령을 읽기용으로 막아 둔다(쓰기·지우기·RUN/STOP 불가)"""
    ALLOWED = {"USER", "PASS", "TYPE", "PORT", "NLST", "LIST", "RETR", "QUIT", "PWD", "SYST", "NOOP"}

    def __init__(self, host: str, user: str = "MELSEC", password: str = "MELSEC", port: int = 21, timeout: float = 8.0):
        import ftplib

        allowed = self.ALLOWED

        class _Ftp(ftplib.FTP):
            def putcmd(self, line):
                verb = line.split(" ", 1)[0].upper()
                if verb not in allowed:
                    raise PlcReadError(f"읽기 전용: FTP 명령 {verb}은(는) 보내지 않습니다")
                return super().putcmd(line)

        self.host = host
        self.ftp = _Ftp(timeout=timeout)
        self.ftp.encoding = "latin-1"
        try:
            self.ftp.connect(host, port, timeout=timeout)
        except OSError as e:
            raise PlcReadError(f"{host}:{port} FTP에 연결하지 못했습니다: {e}") from e
        try:
            self.ftp.login(user, password)
        except ftplib.error_perm as e:
            self.close()
            raise PlcReadError(f"{host} FTP 로그인 거절({e}). PLC 파라미터 FTP 설정의 로그인 이름·비밀번호를 "
                               "Studio PLC 설정(ftp_user, ftp_pw)에 넣어 주세요") from e
        self.ftp.voidcmd("TYPE I")
        self.ftp.set_pasv(False)        # QnUDVCPU FTP는 PASV를 안 받음(502, 12/11 PLC30 확인) → 액티브(PORT)

    def list_files(self, drive: int = 0) -> list[str]:
        import ftplib
        try:
            names = self.ftp.nlst(f"{drive}:\\")
        except ftplib.error_perm as e:
            if "550" in str(e) or "no files" in str(e).lower():
                return []
            raise PlcReadError(f"FTP 파일 목록 실패: {e}") from e
        out = []
        for n in names:
            n = n.strip().replace("/", "\\").split("\\")[-1]
            if n and n not in out:
                out.append(n)
        return out

    def read_file(self, name: str, drive: int = 0) -> bytes:
        import ftplib
        buf = bytearray()
        try:
            self.ftp.retrbinary(f"RETR {drive}:\\{name}", buf.extend)
        except ftplib.error_perm as e:
            raise PlcReadError(f"{name} 받기 실패: {e} (블록 암호 '실행 프로그램 보호'가 걸린 파일은 못 받습니다)") from e
        return bytes(buf)

    def close(self) -> None:
        try:
            self.ftp.quit()
        except Exception:  # noqa: BLE001
            try:
                self.ftp.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def ftp_open(host: str, port: int = 21, timeout: float = 1.5) -> bool:
    """PLC FTP 포트가 열려 있나 (접속만 해 보고 바로 닫음)"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def read_plc_ftp(plc_id: str | None = None, out_root: Path | None = None, host: str | None = None,
                 port: int = 21) -> dict:
    """GX Works2 없이: PLC FTP 서버에서 프로그램 메모리(드라이브 0)의 *.QPG·PARAM.QPA(·*.QCD)를 받아 저장·해독"""
    c = _cfg(plc_id)
    p = plc_info(c["id"])
    host = host or c["host"]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = (out_root or c["inbox"]) / stamp
    with FtpReader(host, p.get("ftp_user") or "MELSEC", p.get("ftp_pw") or "MELSEC", port) as f:
        names = f.list_files(0)
        want = [n for n in names if n.upper().endswith((".QPG", ".QPA", ".QCD"))]
        if not [n for n in want if n.upper().endswith(".QPG")]:
            raise PlcReadError("PLC 프로그램 메모리(드라이브 0)에 프로그램(.QPG)이 없습니다. 목록: " + ", ".join(names))
        out.mkdir(parents=True, exist_ok=True)
        files = []
        for n in want:
            data = f.read_file(n, 0)
            (out / n.upper()).write_bytes(data)
            files.append({"name": n.upper(), "size": len(data)})
    info = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "host": f"{host}:{port}", "via": "FTP (GX Works2 없이)",
            "cpu": c.get("cpu") or "Q03UDV", "plc": c["id"], "files": files}
    (out / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    res = decode(out)
    res.update(files=files, via=info["via"], source=f"ftp://{host}/0:")
    return res


class McFileReader:
    """3E 바이너리 프레임. 네트워크 0, PC FF, 요구 모듈 03FF, 국번 0."""
    ALLOWED = {0x0101, 0x1810, 0x1827, 0x1828, 0x182A}      # 형명 읽기, 파일 정보, 열기(읽기), 읽기, 닫기

    def __init__(self, host: str, port: int, timeout: float = 5.0):
        self.host, self.port, self.timeout = host, int(port), timeout
        self.s: socket.socket | None = None

    def __enter__(self):
        try:
            self.s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        except OSError as e:
            raise PlcReadError(f"PLC {self.host}:{self.port}에 연결하지 못했습니다 ({e}). "
                               "PLC 전원·랜선, GX Works2 이더넷 설정의 MC 포트(TCP, 바이너리)를 확인하세요") from e
        return self

    def __exit__(self, *a):
        if self.s:
            try:
                self.s.close()
            except OSError:
                pass
            self.s = None

    def _recv(self, n: int) -> bytes:
        d = b""
        while len(d) < n:
            c = self.s.recv(n - len(d))
            if not c:
                raise PlcReadError("PLC가 연결을 끊었습니다")
            d += c
        return d

    def request(self, cmd: int, sub: int, data: bytes = b"") -> bytes:
        if cmd not in self.ALLOWED:                       # 실수로라도 쓰기 명령이 나가지 않게
            raise PlcReadError(f"읽기 전용: 명령 {cmd:04X}는 보내지 않습니다")
        body = struct.pack("<HHH", 16, cmd, sub) + data   # 감시 타이머 16×250ms
        pkt = struct.pack("<HBBHBH", 0x50, 0, 0xFF, 0x03FF, 0, len(body)) + body
        try:
            self.s.sendall(pkt)
            hdr = self._recv(9)
        except OSError as e:
            raise PlcReadError(f"PLC {self.host}:{self.port} 응답 없음 ({e or type(e).__name__}) — 다른 프로그램이 이 MC 포트를 "
                               "쓰는 중이거나(포트 하나에 연결 하나), 포트가 바이너리 MC가 아닐 수 있습니다") from e
        if hdr[0:2] != b"\xd0\x00":
            raise PlcReadError(f"MC 응답이 이상합니다: {hdr.hex()}")
        n = struct.unpack_from("<H", hdr, 7)[0]
        try:
            d = self._recv(n)
        except OSError as e:
            raise PlcReadError(f"PLC 응답이 끊겼습니다 ({e})") from e
        end = struct.unpack_from("<H", d, 0)[0]
        if end:
            raise PlcReadError(f"PLC가 명령 {cmd:04X}을(를) 거절했습니다 (종료 코드 {end:04X}){_hint(end)}")
        return d[2:]

    def cpu_model(self) -> str:
        try:
            d = self.request(0x0101, 0)
            return d[:16].decode("ascii", "replace").strip()
        except PlcReadError:
            return ""

    def list_files(self, drive: int = 0) -> list[dict]:
        out, head = [], 1
        while head < 512:
            d = self.request(0x1810, 0, b"0000" + struct.pack("<HHHH", drive, head, 36, 0))
            cnt = struct.unpack_from("<H", d, 0)[0]
            if cnt == 0:
                break
            out += _parse_dir(d[2:], cnt)
            if cnt < 36:
                break
            head += cnt
        return out

    def read_file(self, name: str, size: int, drive: int = 0, password: bytes = b"\x20" * 4) -> bytes:
        fn = name.encode("ascii")
        fp = None
        last = None
        for pw in (password, b"0000"):       # 비밀번호가 없을 때 PLC마다 받는 값이 달라 두 가지 시험
            try:
                d = self.request(0x1827, 0, pw + struct.pack("<HHH", 0x0000, drive, len(fn)) + fn)
                fp = struct.unpack_from("<H", d, 0)[0]
                break
            except PlcReadError as e:
                last = e
        if fp is None:
            raise last
        try:
            buf = bytearray()
            while len(buf) < size:
                n = min(CHUNK, size - len(buf))
                if n % 2:                            # 오프셋·길이는 짝수로
                    n += 1
                d = self.request(0x1828, 0, struct.pack("<HIH", fp, len(buf), n))
                got = struct.unpack_from("<H", d, 0)[0]
                if got == 0:
                    break
                buf += d[2:2 + got]
            return bytes(buf[:size])
        finally:
            try:
                self.request(0x182A, 0, struct.pack("<HH", fp, 0))
            except PlcReadError:
                pass


def _hint(end: int) -> str:
    return {0xC059: " — 이 포트에서 쓸 수 없는 명령(파일 명령 미지원일 수 있음)",
            0xC05C: " — 요청 형식 오류", 0xC061: " — 요청 길이 오류",
            0x4031: " — 파일이 다른 곳에서 열려 있음(GX Works2 읽기·쓰기 중이면 끝난 뒤 다시)",
            0x4041: " — 파일이 없음", 0x4080: " — 비밀번호/파일 보호"}.get(end, "")


def _date(v: int) -> str:
    return f"{1980 + (v >> 9)}-{(v >> 5) & 15:02d}-{v & 31:02d}"


def _time(v: int) -> str:
    return f"{v >> 11:02d}:{(v >> 5) & 63:02d}:{(v & 31) * 2:02d}"


def _parse_dir(d: bytes, cnt: int) -> list[dict]:
    """파일 정보 한 개 = 이름 8 + 확장자 3 + 속성 + 예비 9 + 시각 2 + 날짜 2 + 예비 2 + 크기 4.
    속성 칸 크기가 문서마다 1·2바이트로 달라 보여, 이름이 글자로 읽히는 쪽을 고른다."""
    def ok(stride):
        if len(d) < stride * cnt:
            return False
        for i in range(cnt):
            nm = d[i * stride:i * stride + 11]
            if not all(32 <= c < 127 for c in nm) or nm[:1] == b" ":
                return False
        return True
    for stride, attr in ((32, 2), (31, 1)):
        if ok(stride):
            break
    else:
        raise PlcReadError(f"파일 목록 형식을 읽지 못했습니다: {d[:64].hex()}")
    out = []
    for i in range(cnt):
        r = d[i * stride:(i + 1) * stride]
        p = 11 + attr + 9
        t, dt = struct.unpack_from("<HH", r, p)
        size = struct.unpack_from("<I", r, p + 6)[0]
        name, ext = r[:8].decode("ascii").rstrip(), r[8:11].decode("ascii").rstrip()
        out.append({"name": f"{name}.{ext}" if ext else name, "size": size, "date": f"{_date(dt)} {_time(t)}",
                    "attr": r[11]})
    return out


# ---------------------------------------------------------------- PLC 목록 (라인의 PLC — 모두 읽기만)
# port = MC 3E 바이너리 값 읽기 포트(0이면 값 읽기 없음). own = ST2(우리) PLC — 래더 AI 작업본·.gxw 만들기는 이 PLC만.
# inbox = GX Works2로 [PLC 읽기] 한 .gxw를 저장하는 폴더. 바꾸려면 config.json "plcs"에 같은 id로 적는다.
PLCS = [
    {"id": "PLC10", "name": "ST1", "prefix": "ST1", "host": "192.168.3.10", "port": 1028, "inbox": r"D:\HSJ\Project\PLC_read\PLC10",
     "note": "ST1 팀 PLC. MC 1028(1026 ST1 로봇, 1027 MAIN)"},
    {"id": "PLC20", "name": "ST1 스토퍼2", "host": "192.168.3.20", "port": 0, "inbox": r"D:\HSJ\Project\PLC_read\PLC20",
     "note": "MC 포트 없음(GX 5007만) — 값 읽기 없이 PLC 읽기 파일만"},
    {"id": "PLC30", "name": "ST2", "host": "192.168.3.30", "port": 5100, "inbox": "", "own": True,
     "note": "우리 PLC. inbox 빈칸 = ST2_gxw\\plc_read"},
    {"id": "PLC40", "name": "ST3", "prefix": "ST3", "host": "192.168.3.40", "port": 5100, "inbox": r"D:\HSJ\Project\PLC_read\PLC40",
     "note": "ST3 팀 PLC. MC 5100(12/10 읽기용으로 엶)"},
]
OWN = "PLC30"
# FTP 로그인: config.json plcs의 ftp_user / ftp_pw (없으면 Q03UDV 기본 MELSEC / MELSEC)


def plcs() -> list[dict]:
    import core
    over = {x.get("id"): x for x in core.load_cfg().get("plcs", []) if isinstance(x, dict)}
    out = [dict(p, **over.pop(p["id"], {})) for p in PLCS]
    return out + [dict({"port": 0, "inbox": ""}, **x) for x in over.values() if x.get("id") and x.get("host")]


def add_plc(host, port=0, name="", cpu="") -> dict:
    """네트워크에서 찾은 PLC를 목록에 넣는다(config.json plcs). 다른 팀 PLC로 보고 보기만 한다"""
    import ipaddress
    import core
    try:
        host = str(ipaddress.ip_address(str(host or "").strip()))
    except ValueError:
        raise PlcReadError(f"IP가 이상합니다: {host}")
    port = int(port or 0)
    for p in plcs():
        if p["host"] == host:                              # 이미 있으면 MC 포트만 채운다
            if port and not p.get("port") and not p.get("own"):
                _save_plc_over(dict(id=p["id"], port=port))
            return plc_info(p["id"])
    pid = "PLC" + host.rsplit(".", 1)[1]
    if any(p["id"].upper() == pid for p in plcs()):
        pid = "PLC_" + host.replace(".", "_")
    _save_plc_over({"id": pid, "name": (name or cpu or "찾은 PLC")[:30], "host": host, "port": port,
                    "inbox": str(Path(PLCS[0]["inbox"]).parent / pid),
                    "note": f"네트워크에서 찾음{(' · ' + cpu) if cpu else ''}. 보기만"})
    return plc_info(pid)


def _save_plc_over(d: dict) -> None:
    import core
    c = core.load_cfg()
    lst = [x for x in c.get("plcs", []) if isinstance(x, dict)]
    for x in lst:
        if x.get("id") == d["id"]:
            x.update(d)
            break
    else:
        lst.append(d)
    c["plcs"] = lst
    core.save_cfg(c)


def current_id() -> str:
    import core
    return core.load_cfg().get("plc") or OWN


def plc_info(plc_id: str | None = None) -> dict:
    pid = (plc_id or current_id()).upper()
    for p in plcs():
        if p["id"].upper() == pid:
            return p
    raise PlcReadError(f"모르는 PLC: {plc_id}. 있는 것: {', '.join(p['id'] for p in plcs())}")


# ---------------------------------------------------------------- 설정
def _cfg(plc_id: str | None = None) -> dict:
    import core
    import ladder_tools
    vc = core.load_cfg()
    p = plc_info(plc_id)
    tg = ladder_tools.target(p["id"])
    gdir = tg["gxw_dir"]
    return {"id": p["id"], "name": p.get("name", ""), "own": bool(p.get("own")), "host": p["host"],
            "port": int(p.get("port") or 0), "inbox": Path(p["inbox"]) if p.get("inbox") else gdir / "plc_read",
            "gxw_dir": gdir, "template": str(tg["template"] or ""), "prefix": tg["prefix"], "work": tg["work"],
            "cpu": vc.get("cpu", "Q03UDV")}


def _ins(seq) -> list[str]:
    return [str(i) for i in seq if i.op not in ("NOTE", "END", "FEND")]


# ---------------------------------------------------------------- 1) 읽기
def read_plc(host: str | None = None, port: int | None = None, out_root: Path | None = None,
             plc_id: str | None = None) -> dict:
    """PLC 프로그램 메모리의 파일을 읽어 저장하고 해독한다."""
    c = _cfg(plc_id)
    host, port = host or c["host"], int(port or c["port"])
    if not port:
        raise McFileUnsupported(f"{c['id']}는 MC 포트가 없습니다. " + gx_steps(c))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = (out_root or c["inbox"]) / stamp
    with McFileReader(host, port) as m:
        model = m.cpu_model()
        try:
            files = m.list_files(0)
        except PlcReadError as e:
            if "C059" in str(e):
                raise McFileUnsupported(GX_STEPS_PREFIX + gx_steps(c)) from e
            raise
        want = [f for f in files if f["name"].upper().endswith((".QPG", ".QPA", ".QCD"))]
        if not [f for f in want if f["name"].upper().endswith(".QPG")]:
            raise PlcReadError("PLC 프로그램 메모리에 프로그램(.QPG)이 없습니다. 목록: "
                               + ", ".join(f["name"] for f in files))
        out.mkdir(parents=True, exist_ok=True)
        for f in want:
            data = m.read_file(f["name"], f["size"])
            (out / f["name"]).write_bytes(data)
            f["read"] = len(data)
    info = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "host": f"{host}:{port}", "cpu": model,
            "files": files}
    (out / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    res = decode(out)
    res["files"] = files
    return res


def decode(folder: Path | str) -> dict:
    """저장된 *.QPG를 해독해 <이름>.txt(IL 글)로 남긴다."""
    import core
    from gxw_ladder.decoder import decode_program
    from gxw_ladder.qpg import decode_plc_qpg, is_plc_qpg
    folder = Path(folder)
    info = json.loads((folder / "info.json").read_text(encoding="utf-8")) if (folder / "info.json").exists() else {}
    cpu = info.get("cpu") or "Q03UDV"
    progs, bad = {}, {}
    for f in sorted(folder.glob("*.QPG")):
        try:
            data = f.read_bytes()
            ins = decode_plc_qpg(data) if is_plc_qpg(data) else decode_program(data, cpu)   # FTP로 받은 PLC 형식 / .gxw에서 꺼낸 것
            if not _ins(ins):
                raise ValueError("명령이 하나도 없음")
            unk = sorted({i.op for i in ins if not i.known})
            progs[f.stem.upper()] = ins
            (folder / f"{f.stem.upper()}.txt").write_text(
                f"; {f.stem} — PLC에서 읽음 {info.get('at', '')}\n" + core.to_text(ins), encoding="utf-8")
            if unk:
                bad[f.stem.upper()] = "모르는 명령 코드: " + ", ".join(unk[:8])
        except Exception as e:  # noqa: BLE001
            bad[f.stem.upper()] = f"해독 실패: {e}"
    return {"folder": str(folder), "at": info.get("at", ""), "cpu": cpu,
            "programs": {k: len(_ins(v)) for k, v in progs.items()}, "problems": bad, "_progs": progs}


def latest(root: Path | None = None, plc_id: str | None = None) -> Path | None:
    root = root or _cfg(plc_id)["inbox"]
    ds = sorted([d for d in root.glob("2*") if (d / "info.json").exists()]) if root.exists() else []
    return ds[-1] if ds else None


def inbox(plc_id: str | None = None) -> Path:
    return _cfg(plc_id)["inbox"]


def newest_inbox_gxw(plc_id: str | None = None) -> Path | None:
    """plc_read\\ 에 사람이 GX Works2로 저장한 .gxw 중 가장 새것 (이미 가져온 것보다 새것만)"""
    root = inbox(plc_id)
    fs = sorted(root.glob("*.gxw"), key=lambda p: p.stat().st_mtime) if root.exists() else []
    if not fs:
        return None
    f = fs[-1]
    snap = latest(plc_id=plc_id)
    if snap:
        info = json.loads((snap / "info.json").read_text(encoding="utf-8"))
        if info.get("source_file") == str(f) and info.get("source_mtime") == f.stat().st_mtime:
            return None
    return f


def import_gxw(path: Path | str | None = None, plc_id: str | None = None) -> dict:
    """GX Works2 [PLC 읽기]로 읽어 저장한 .gxw를 'PLC에서 읽은 것'으로 가져온다.
    읽기 결과 폴더(plc_read\\<시각>\\)에 프로그램마다 <이름>.QPG(프로그램 데이터), PARAM.QPA(파라미터)를 꺼내 두므로
    뒤의 비교·본 파일 맞추기는 MC로 읽은 것과 똑같이 돈다. 파일 자체는 ST2_gxw\\ST2_PLCRead_날짜_시각.gxw로 복사."""
    import ladder_tools
    from gxw_ladder.gxw import load_gxw
    c = _cfg(plc_id)
    f = Path(path) if path else newest_inbox_gxw(c["id"])
    if not f:
        raise PlcReadError("가져올 .gxw가 없습니다. " + gx_steps(c))
    if not f.exists():
        raise PlcReadError(f"파일이 없습니다: {f}")
    if re.search(r"[^\x00-\x7f]", f.name):
        raise PlcReadError("파일 이름에 한글이 있으면 GX Works2가 다시 열지 못합니다 — 영문 이름으로 저장해 주세요")
    proj = load_gxw(f)
    if not proj.programs:
        raise PlcReadError(f"{f.name}에 프로그램이 없습니다")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = c["inbox"] / stamp
    out.mkdir(parents=True, exist_ok=True)
    for p in proj.programs:
        (out / f"{p.name.upper()}.QPG").write_bytes(p.raw)
    if proj.files.get(PARAM_STREAM):
        (out / "PARAM.QPA").write_bytes(proj.files[PARAM_STREAM])
    if c["own"]:                                   # ST2: ST2_gxw\\ST2_PLCRead_날짜_시각.gxw (본 파일 후보)
        name = ladder_tools.gxw_name(c["gxw_dir"], "PLCRead")
        copy = c["gxw_dir"] / f"{name}.gxw"
    else:                                          # 다른 팀 PLC: 그 PLC 폴더에 <ID>_PLCRead_날짜_시각.gxw (보기용)
        copy = c["inbox"] / f"{c['id']}_PLCRead_{datetime.now():%m%d_%H%M}.gxw"
        k = 2
        while copy.exists():
            copy = c["inbox"] / f"{c['id']}_PLCRead_{datetime.now():%m%d_%H%M}_{k}.gxw"
            k += 1
    shutil.copy2(f, copy)
    st = f.stat()
    info = {"at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"), "via": "GX Works2 PLC 읽기 후 저장",
            "cpu": proj.cpu or "Q03UDV", "plc": c["id"], "source_file": str(f), "source_mtime": st.st_mtime,
            "copy": str(copy),
            "files": [{"name": x.name} for x in out.glob("*.Q*")]}
    (out / "info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        with open((c["gxw_dir"] if c["own"] else c["inbox"]) / "변경기록.txt", "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M}  {copy.name}  {c['id']}에서 GX Works2로 읽은 파일({f.name}) 복사 — 파라미터·프로그램 PLC 그대로\n")
    except OSError:
        pass
    res = decode(out)
    res.update(via=info["via"], source=str(f), copy=str(copy))
    return res


# ---------------------------------------------------------------- 2) 비교
def compare(plc_progs: dict, gxw: Path | str) -> dict:
    """{프로그램: same | diff | plc_only | file_only}, 다른 줄 수"""
    from gxw_ladder.gxw import load_gxw
    import difflib
    g = {p.name.upper(): p.instructions for p in load_gxw(gxw).programs}
    rows = []
    for n in sorted(set(plc_progs) | set(g)):
        if n not in g:
            rows.append({"name": n, "state": "plc_only"})
        elif n not in plc_progs:
            rows.append({"name": n, "state": "file_only"})
        else:
            a, b = _ins(g[n]), _ins(plc_progs[n])
            if a == b:
                rows.append({"name": n, "state": "same", "count": len(a)})
            else:
                d = [ln for ln in difflib.unified_diff(a, b, "파일", "PLC", lineterm="", n=1)]
                rows.append({"name": n, "state": "diff", "changed": sum(1 for ln in d if ln[:1] in "+-") - 2,
                             "diff": "\n".join(d[:80])})
    plc_side = [r for r in rows if r["state"] != "file_only"]
    return {"gxw": str(gxw), "rows": rows, "same": all(r["state"] == "same" for r in plc_side),
            "score": sum(1 for r in rows if r["state"] == "same")}


def best_gxw(plc_progs: dict, gxw_dir: Path, qpa: bytes = b"") -> list[dict]:
    """ST2_gxw 안 .gxw를 PLC와 같은 순으로: 프로그램 모두 같음 → 같은 프로그램 수 → 파라미터 같음 → 새 파일"""
    res = []
    for f in sorted(gxw_dir.glob("*.gxw"), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.name.startswith("_tmp"):
            continue
        try:
            r = compare(plc_progs, f)
        except Exception:  # noqa: BLE001
            continue
        ps = param_state(qpa, gxw_param(f)) if qpa else "none"
        res.append({"file": f.name, "score": r["score"], "same": r["same"], "param": ps, "cmp": r})
    res.sort(key=lambda r: (r["same"], r["score"], r["param"] == "same"), reverse=True)
    return res


# ---------------------------------------------------------------- 파라미터 (PARAM.QPA ↔ .gxw 안 Param.wpa)
PARAM_STREAM = "Param.wpa"


def gxw_param(gxw: Path | str) -> bytes:
    from gxw_ladder.gxw import load_gxw
    return load_gxw(gxw).files.get(PARAM_STREAM, b"")


def qpa_to_wpa(qpa: bytes) -> bytes:
    """FTP로 받은 PARAM.QPA(PLC 형식) → .gxw 안 Param.wpa 형식. 이미 Param.wpa 형식이면 그대로.
    PLC 형식은 0x28~0x40 머리가 다르고(04 07 10 C0 앞에 8바이트 더) 끝에 82바이트쯤 꼬리(44 08 …, 합계)가 붙는다.
    레코드는 0x40부터 [길이 2바이트][…]로 같다(12/11 PLC30 PARAM.QPA ↔ f본 Param.wpa로 확인: 다른 곳은 FTP 사용·스캔 프로그램 목록뿐)."""
    if len(qpa) < 0x48 or qpa[0x2C:0x40] == b"\xff" * 20:
        return qpa
    if qpa[:4] != b"\x40\x00\x22\x01" or qpa[0x30:0x33] != b"\x04\x07\x10":
        return qpa
    i = 0x40
    while i + 2 <= len(qpa):
        n = qpa[i] | qpa[i + 1] << 8
        if n == 0xFFFF:                  # 레코드 끝 표시(Param.wpa에도 있음)
            i += 2
            break
        if n < 4 or i + n > len(qpa):
            break
        i += n
    return qpa[:0x28] + b"\x04\x07\x10\x00" + b"\xff" * 20 + qpa[0x40:i]


def scan_programs(param: bytes) -> list[str]:
    """파라미터의 [프로그램 설정]에 들어 있는(실행하는) 프로그램 이름. 항목은 [0E 00][이름 8바이트, 빈칸 채움][00 01 00 00]"""
    import re
    w = qpa_to_wpa(param)
    return [m.group(1).decode("ascii").strip() for m in re.finditer(rb"\x0e\x00([A-Z0-9_ ]{8})\x00[\x00-\x03]\x00", w)]


def param_state(qpa: bytes, wpa: bytes) -> str:
    """same = 같음, differ = 같은 형식인데 내용이 다름(바꿔 넣을 수 있음), unknown = 형식을 몰라 비교 못 함, none = PLC에서 못 읽음.
    Param.wpa는 GX Developer PARAM.WPA와 같은 형식([40 00 22 01][제목 32][04 02 길이 04 07 …][FF×20] 뒤 레코드, 0x40부터)."""
    if not qpa:
        return "none"
    qpa = qpa_to_wpa(qpa)
    if qpa == wpa or (len(qpa) > 0x40 and qpa[0x40:] == wpa[0x40:]):
        return "same"
    if wpa and qpa[:4] == wpa[:4] and qpa[0x2C:0x40] == b"\xff" * 20:
        return "differ"
    return "unknown"


def replace_param(src: Path, dst: Path, qpa: bytes) -> None:
    """src .gxw의 파라미터 스트림만 PLC에서 읽은 내용으로 바꿔 dst로 (history.xml 크기·MD5도 고침)"""
    from gxwp.cfb import read_cfb, write_cfb
    from gxwp.gxwwrite import _fix_history, _stream_ids
    outer = read_cfb(Path(src).read_bytes())
    inner = read_cfb(outer.get("_hdb"))
    ids = _stream_ids(outer)
    if PARAM_STREAM not in ids:
        raise PlcReadError(f"{Path(src).name}에 {PARAM_STREAM}이(가) 없습니다")
    qpa = qpa_to_wpa(qpa)
    inner.set(ids[PARAM_STREAM], qpa)
    outer.set("history.xml", _fix_history(outer.get("history.xml"), {ids[PARAM_STREAM]: qpa}))
    outer.set("_hdb", write_cfb(inner))
    Path(dst).write_bytes(write_cfb(outer))


# ---------------------------------------------------------------- 3) PLC와 같은 본 .gxw
def view_base(plc_id: str, snapshot: Path | str | None = None) -> dict:
    """다른 팀 PLC: 가져온 .gxw(그 PLC에서 읽은 그대로)를 그 PLC의 본 파일로 정한다"""
    import core
    c = _cfg(plc_id)
    snap = Path(snapshot) if snapshot else latest(plc_id=plc_id)
    if not snap:
        raise PlcReadError(f"{c['id']}에서 읽은 결과가 없습니다. " + gx_steps(c))
    info = json.loads((snap / "info.json").read_text(encoding="utf-8"))
    base = info.get("copy")
    if not base or not Path(base).exists():
        raise PlcReadError(f"{c['id']}: GX Works2로 읽어 저장한 .gxw가 있어야 화면에 띄울 수 있습니다. " + gx_steps(c))
    import ladder_tools
    gdir = Path(c["gxw_dir"])
    gdir.mkdir(parents=True, exist_ok=True)
    dst = gdir / (ladder_tools.gxw_name(gdir, "PLCRead", c["prefix"]) + ".gxw")
    shutil.copy2(base, dst)                         # 본 파일은 .gxw 폴더에 (만든 .gxw와 같은 곳, 읽어 온 원본은 그대로)
    dec = decode(snap)
    ladder_tools.set_target_base(c["id"], str(dst), {"file": dst.name, "snapshot": str(snap), "at": info.get("at", ""),
                                                     "programs": dec["programs"], "param": "same"})
    vc = core.load_cfg()
    st = vc.setdefault("plc_state", {})
    st[c["id"]] = {"base": str(dst), "at": info.get("at", ""), "snapshot": str(snap)}
    core.save_cfg(vc)
    try:
        with open(gdir / "변경기록.txt", "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M}  {dst.name}  {c['id']}에서 GX Works2로 읽은 파일({Path(base).name})을 본 파일로 — 파라미터·프로그램 PLC 그대로\n")
    except OSError:
        pass
    return {"plc": c["id"], "base": str(dst), "verified": True, "param": "same", "at": info.get("at", ""),
            "snapshot": str(snap), "programs": dec["programs"],
            "log": [f"{c['id']} 본 파일 = {dst.name} ({c['id']}에서 읽은 그대로). 고친 .gxw는 {gdir}\\{c['prefix']}_<힌트>_날짜_시각.gxw로 만들고, "
                    "PLC에는 쓰지 않습니다"]}


def make_base(snapshot: Path | str | None = None, template: Path | str | None = None,
              plc_id: str | None = None) -> dict:
    """PLC에서 읽은 프로그램과 똑같은 .gxw를 본 파일로 정한다(필요하면 새로 만든다). 다른 팀 PLC는 읽어 온 파일 그대로"""
    import ladder_tools
    from gxw_ladder.gxw import load_gxw
    from gxwp.gxwwrite import GxwWriteError, write_gxw
    c = _cfg(plc_id or OWN)
    snap = Path(snapshot) if snapshot else latest(plc_id=c["id"])
    if not c["own"] and snap and json.loads((snap / "info.json").read_text(encoding="utf-8")).get("copy"):
        return view_base(c["id"], snap)              # GX Works2로 읽은 .gxw 그대로
    if not snap:
        raise PlcReadError("PLC에서 읽은 결과가 없습니다. 먼저 [PLC에서 읽기]")
    dec = decode(snap)
    plc = dec["_progs"]
    if dec["problems"]:
        raise PlcReadError("PLC 프로그램을 다 해독하지 못해 본 파일을 만들지 않았습니다: "
                           + "; ".join(f"{k} {v}" for k, v in dec["problems"].items()))
    qpa = (snap / "PARAM.QPA").read_bytes() if (snap / "PARAM.QPA").exists() else b""
    cands = best_gxw(plc, c["gxw_dir"], qpa) if not template else []
    tmpl = Path(template) if template else (c["gxw_dir"] / cands[0]["file"] if cands else None)
    if not tmpl or not tmpl.exists():
        raise PlcReadError(f"본으로 쓸 .gxw가 {c['gxw_dir']}에 없습니다. 처음 한 번은 GX Works2로 {c['id']}를 [PLC 읽기] 해서 "
                           f"{c['inbox']}\\ 에 .gxw로 저장해 주세요(그다음부터는 FTP로 읽은 내용으로 맞춥니다)")
    cmp = compare(plc, tmpl)
    pstate = param_state(qpa, gxw_param(tmpl))
    log = []
    if cmp["same"] and pstate in ("same", "unknown", "none"):
        out = tmpl
        log.append(f"{tmpl.name}이(가) PLC와 프로그램이 모두 같아 그대로 본 파일로 씁니다")
    else:
        missing = [r["name"] for r in cmp["rows"] if r["state"] == "plc_only"]
        scan = scan_programs(qpa) if qpa else []
        idle = [n for n in missing if scan and n not in scan]          # PLC 메모리에 남아 있지만 실행하지 않는 프로그램
        if idle:
            log.append(f"PLC에만 있는 {', '.join(idle)}은(는) 파라미터에서 실행하지 않는 프로그램이라 넣지 않음")
            missing = [n for n in missing if n not in idle]
        if missing:
            raise PlcReadError(f"PLC에는 있고 {tmpl.name}에는 없는 프로그램: {', '.join(missing)} — "
                               "GX Works2에서 [PLC 읽기] 후 .gxw로 한 번 저장해 ST2_gxw에 넣어 주세요")
        name = ladder_tools.gxw_name(c["gxw_dir"], "PLCRead", c.get("prefix") or "ST2")
        out = c["gxw_dir"] / f"{name}.gxw"
        cur, tmps = tmpl, []
        try:
            for i, r in enumerate([r for r in cmp["rows"] if r["state"] == "diff"]):
                dst = out.with_name(f"_tmp{i}_{out.name}")
                tmps.append(dst)
                try:
                    w = write_gxw(cur, dst, plc[r["name"]], program=_gxw_prog_name(tmpl, r["name"]))
                except GxwWriteError as e:
                    raise PlcReadError(f"{r['name']}: {e}") from e
                log.append(f"{r['name']}: 파일과 {r['changed']}줄 달라 PLC 것으로 바꿈 ({w['steps']}스텝)")
                cur = dst
            if pstate == "differ":
                dst = out.with_name(f"_tmpP_{out.name}")
                tmps.append(dst)
                replace_param(cur, dst, qpa)
                log.append("파라미터(이더넷 포트 등)가 파일과 달라 PLC에서 읽은 PARAM.QPA로 바꿈")
                cur = dst
            shutil.copy2(cur, out)
        finally:
            for f in tmps:
                if f.exists():
                    f.unlink()
    pfinal = param_state(qpa, gxw_param(out))
    if pfinal == "unknown":
        log.append("주의: PLC 파라미터(PARAM.QPA) 형식을 몰라 .gxw 파라미터와 같은지 확인하지 못했습니다")
    elif pfinal == "none":
        log.append("주의: PLC에서 파라미터 파일을 읽지 못해 .gxw 파라미터와 같은지 확인하지 못했습니다")
    chk = compare(plc, out)
    idle_skip = [r["name"] for r in chk["rows"] if r["state"] == "plc_only" and qpa and r["name"] not in scan_programs(qpa)]
    if not all(r["state"] in ("same", "file_only") or r["name"] in idle_skip for r in chk["rows"]):
        raise PlcReadError(f"{out.name}을(를) 만들었지만 다시 읽어 보니 PLC와 다릅니다 — 본 파일로 쓰지 않습니다")
    if pfinal != "same" and qpa and pfinal != "unknown":
        raise PlcReadError(f"{out.name}의 파라미터가 PLC와 다릅니다 — 본 파일로 쓰지 않습니다")
    ver = {"file": out.name, "snapshot": str(snap), "at": dec["at"], "programs": dec["programs"], "param": pfinal}
    if c["own"]:
        ladder_tools.set_base(out.name)
        ladder_tools.save_cfg_extra({"base_verified": ver})
    else:
        import core
        ladder_tools.set_target_base(c["id"], str(out), ver)
        vc = core.load_cfg()
        vc.setdefault("plc_state", {})[c["id"]] = {"base": str(out), "at": dec["at"], "snapshot": str(snap)}
        core.save_cfg(vc)
    if out != tmpl:
        try:
            with open(c["gxw_dir"] / "변경기록.txt", "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M}  {out.name}  본 파일 {tmpl.name}  {c['id']}에서 읽은 프로그램으로 맞춤"
                        f" ({'; '.join(log)})\n")
        except OSError:
            pass
    skipped = [r["name"] for r in chk["rows"] if r["state"] == "file_only"]
    return {"base": str(out), "template": tmpl.name, "verified": True, "param": pfinal, "snapshot": str(snap), "log": log,
            "programs": dec["programs"], "not_in_plc": skipped,
            "candidates": [{"file": x["file"], "same_programs": x["score"], "all_same": x["same"], "param": x["param"]}
                           for x in cands[:5]]}


def _gxw_prog_name(gxw: Path, upper: str) -> str:
    from gxw_ladder.gxw import load_gxw
    for p in load_gxw(gxw).programs:
        if p.name.upper() == upper:
            return p.name
    return upper


# ---------------------------------------------------------------- 4) 작업본을 본 파일에서 다시 시작
def start_work(base: Path | str | None = None, plc_id: str | None = None) -> dict:
    import core
    import ladder_tools
    from gxw_ladder.gxw import load_gxw
    tg = ladder_tools.target(plc_id or OWN)
    wdir = tg["work"]
    base = Path(base or tg["template"])
    progs = {p.name: p.instructions for p in load_gxw(base).programs}
    bk = wdir / "_backup" / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_PLC기준전")
    moved = []
    if wdir.exists():
        for f in wdir.glob("*.txt"):
            bk.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), bk / f.name)
            moved.append(f.name)
    made = []
    for n, ins in progs.items():
        k = work_key(n) if tg["own"] else n.upper()
        wdir.mkdir(parents=True, exist_ok=True)
        (wdir / f"{k}.txt").write_text(
            f"; {k} 작업본 — {tg['id']}과 같은 본 파일 {base.name}에서 시작 ({datetime.now():%Y-%m-%d %H:%M})\n"
            "; 한 줄에 명령 하나 (LD X10 / MOV K1 D200 / NOTE \"설명\"), ';' 뒤는 메모\n" + core.to_text(ins),
            encoding="utf-8")
        made.append(k)
    return {"base": str(base), "work": made, "work_dir": str(wdir), "old_work_backup": str(bk) if moved else ""}


def read_any(plc_id: str | None = None) -> dict:
    """GX Works2로 새로 저장한 .gxw가 plc_read 폴더에 있으면 그것 → 없으면 FTP(포트 21이 열려 있을 때) →
    MC 파일 읽기 → 다 안 되면 할 일 안내"""
    c = _cfg(plc_id)
    pid = c["id"]
    f = newest_inbox_gxw(pid)
    if f:
        return import_gxw(f, pid)
    if ftp_open(c["host"]):
        return read_plc_ftp(pid)
    try:
        return read_plc(plc_id=pid)
    except McFileUnsupported as e:
        raise McFileUnsupported(f"{e} {ftp_hint(c)}") from e


def ftp_hint(c: dict) -> str:
    return (f"GX Works2 없이 읽으려면 {c['id']} PLC 파라미터 [내장 이더넷 포트 설정]→[FTP 설정]에서 FTP '사용'으로 해 두면 "
            "Studio가 FTP로 직접 읽습니다(파라미터 쓰기·PLC 리셋은 사람이 한 번).")


def read_and_base(plc_id: str | None = None) -> dict:
    """버튼 하나: PLC 읽기(또는 GX Works2로 읽은 파일 가져오기) → 본 파일 맞추기 → (ST2면) 작업본 다시 시작"""
    pid = _cfg(plc_id)["id"]
    r = read_any(pid)
    r.pop("_progs", None)
    b = make_base(r["folder"], plc_id=pid)
    w = start_work(b["base"], plc_id=pid)
    return {"read": r, "base": b, "work": w}


def status(plc_id: str | None = None) -> dict:
    import ladder_tools
    p = _cfg(plc_id)
    tg = ladder_tools.target(p["id"])
    snap = latest(plc_id=p["id"])
    return {"plc": p["id"], "own": p["own"], "plcs": [{k: x.get(k) for k in ("id", "name", "host", "port", "own", "note")}
                                                      for x in plcs()],
            "prefix": tg["prefix"], "gxw_dir": str(tg["gxw_dir"]), "work_dir": str(tg["work"]),
            "template": str(tg["template"] or ""), "base_verified": tg["verified"] or None,
            "latest_read": str(snap) if snap else "", "mc": f"{p['host']}:{p['port'] or '-'}",
            "inbox": str(p["inbox"]), "inbox_new": str(newest_inbox_gxw(p["id"]) or "")}


def _main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    cmd = argv[1] if len(argv) > 1 else "read"
    try:
        if cmd == "files":
            c = _cfg(argv[2] if len(argv) > 2 else None)
            with McFileReader(c["host"], c["port"]) as m:
                res = {"cpu": m.cpu_model(), "files": m.list_files(0)}
        elif cmd == "read":
            r = read_plc()
            progs = r.pop("_progs")
            t = ladder_tools_template()
            res = dict(r, compare=compare(progs, t) if t else None)
        elif cmd == "ftp":
            res = read_plc_ftp(argv[2] if len(argv) > 2 else None)
            res.pop("_progs")
        elif cmd == "import":
            res = import_gxw(argv[2] if len(argv) > 2 else None)
            res.pop("_progs")
        elif cmd == "decode":
            res = decode(argv[2])
            res.pop("_progs")
        elif cmd == "base":
            res = read_and_base()
        elif cmd == "status":
            res = status()
        else:
            print(__doc__)
            return 2
    except PlcReadError as e:
        res = {"error": str(e)}
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return 1 if "error" in res else 0


def ladder_tools_template() -> Path | None:
    import ladder_tools
    t = Path(ladder_tools.cfg()["template"])
    return t if t.exists() else None


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
