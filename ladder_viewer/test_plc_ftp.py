"""FTP로 PLC 프로그램 읽기 시험 — 가짜 PLC FTP 서버(드라이브 0에 .QPG·PARAM.QPA)를 띄워
읽기 → 해독 → 본 파일과 비교 → 본 파일 맞추기, 그리고 읽기 전용(STOR·DELE·quote 막힘)을 확인한다.

    python test_plc_ftp.py
"""
from __future__ import annotations

import json
import shutil
import socket
import sys
import tempfile
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import core  # noqa: E402
import ladder_tools  # noqa: E402
import plc_program  # noqa: E402
from gxw_ladder.gxw import load_gxw  # noqa: E402


class FakeFtpPlc:
    """Q03UDV 내장 이더넷 FTP 흉내: USER/PASS/TYPE/PORT/NLST/RETR/QUIT만, 받은 명령은 모두 기록"""

    def __init__(self, files: dict[str, bytes], user="MELSEC", pw="MELSEC"):
        self.files, self.user, self.pw, self.cmds = files, user, pw, []
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(c,), daemon=True).start()

    def _session(self, c: socket.socket):
        f = c.makefile("rb")
        say = lambda s: c.sendall((s + "\r\n").encode("latin-1"))  # noqa: E731
        say("220 QnUDVCPU FTP server ready")
        data_srv, user = None, ""
        for raw in f:
            line = raw.decode("latin-1").strip()
            verb, _, arg = line.partition(" ")
            verb = verb.upper()
            self.cmds.append(verb)
            if verb == "USER":
                user = arg
                say("331 Password required")
            elif verb == "PASS":
                say("230 User logged in" if (user, arg) == (self.user, self.pw) else "530 Login incorrect")
            elif verb == "TYPE":
                say("200 Type set")
            elif verb == "PORT":                       # 진짜 PLC처럼 액티브만 (PASV는 502)
                h = arg.split(",")
                data_srv = (".".join(h[:4]), int(h[4]) * 256 + int(h[5]))
                say("200 PORT command successful")
            elif verb in ("NLST", "RETR"):
                if verb == "RETR" and arg.split("\\")[-1].upper() not in self.files:
                    say("550 File not found")
                    continue
                say("150 Opening data connection")
                d = socket.create_connection(data_srv)
                if verb == "NLST":
                    d.sendall("".join("0:\\" + n + "\r\n" for n in self.files).encode("latin-1"))
                else:
                    d.sendall(self.files[arg.split("\\")[-1].upper()])
                d.close()
                say("226 Transfer complete")
            elif verb == "QUIT":
                say("221 Bye")
                break
            else:
                say("502 Command not implemented")
        c.close()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="plcftp_"))
    tmpl = Path(ladder_tools.cfg()["template"])
    if not tmpl.exists():
        cands = sorted(Path(ladder_tools.DEFAULT_CFG["gxw_dir"]).glob("ST2_*.gxw"))
        tmpl = cands[-1]
    gdir = tmp / "ST2_gxw"
    gdir.mkdir()
    shutil.copy2(tmpl, gdir / tmpl.name)
    proj = load_gxw(tmpl)
    files = {f"{p.name.upper()}.QPG": p.raw for p in proj.programs}
    files["PARAM.QPA"] = proj.files["Param.wpa"]
    plc = FakeFtpPlc(files)

    ladder_tools.CFG_FILE = tmp / "ladder_tools.json"
    ladder_tools.CFG_FILE.write_text(json.dumps({"gxw_dir": str(gdir), "template": str(gdir / tmpl.name)}), "utf-8")
    core.CFG_PATH = tmp / "config.json"
    core.WORK = ladder_tools.OWN_WORK = tmp / "work"
    ladder_tools.BASE = tmp
    plc_program._cfg = lambda plc_id=None: {"id": "PLC30", "own": True, "host": "127.0.0.1", "port": 0,
                                            "gxw_dir": gdir, "inbox": gdir / "plc_read", "prefix": "ST2",
                                            "template": str(gdir / tmpl.name), "cpu": "Q03UDV"}

    # 읽기 전용: 쓰기·지우기·RUN/STOP 명령은 보내지도 않는다
    with plc_program.FtpReader("127.0.0.1", port=plc.port) as f:
        for bad in ("STOR 0:\\X.QPG", "DELE 0:\\MAIN.QPG", "SITE stop", "STOP", "RNFR 0:\\MAIN.QPG"):
            try:
                f.ftp.sendcmd(bad)
                raise AssertionError(f"{bad}가 나갔다")
            except plc_program.PlcReadError:
                pass
    try:
        plc_program.FtpReader("127.0.0.1", "MELSEC", "WRONG", port=plc.port)
        raise AssertionError("틀린 비밀번호로 로그인됐다")
    except plc_program.PlcReadError as e:
        assert "로그인" in str(e)

    r = plc_program.read_plc_ftp(out_root=gdir / "plc_read", host="127.0.0.1", port=plc.port)
    print("FTP로 읽음:", r["via"], r["programs"], "문제:", r["problems"])
    assert not r["problems"], r["problems"]
    assert set(r["programs"]) == {p.name.upper() for p in proj.programs}
    cmp = plc_program.compare(r["_progs"], gdir / tmpl.name)
    assert cmp["same"], [x for x in cmp["rows"] if x["state"] != "same"]
    b = plc_program.make_base(r["folder"])
    print("본 파일:", b["base"], b["log"], b["param"])
    assert b["param"] == "same" and Path(b["base"]).name == tmpl.name
    sent = set(plc.cmds)
    assert sent <= plc_program.FtpReader.ALLOWED, sent
    print("PLC가 받은 FTP 명령:", sorted(sent))
    print("모두 통과", tmp)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    main()
