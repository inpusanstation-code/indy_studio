"""plc_program 시험 — 가짜 MC 서버(파일 명령만)로 PLC 읽기 → 비교 → 본 파일 맞추기 → 작업본 시작.

    .venv\\Scripts\\python test_plc_program.py [본으로 쓸 .gxw]

가짜 PLC의 *.QPG는 본 .gxw의 프로그램 스트림을 그대로 쓴다(실제 PLC 파일 형식 확인은 PLC30 켜진 뒤 따로).
한 프로그램은 명령 하나를 바꿔 '다름'을, PARAM.QPA는 MC 포트 5100→5101로 바꿔 '파라미터 다름'을 만든다.
쓰기 명령(1829 등)이 오면 시험 실패.
"""
from __future__ import annotations

import json
import shutil
import socket
import struct
import sys
import tempfile
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import core  # noqa: E402
import ladder_tools  # noqa: E402
import plc_program  # noqa: E402
from gxw_ladder.ilcsv import parse_il_text  # noqa: E402
from gxw_ladder.gxw import load_gxw  # noqa: E402
from gxwp.gxwwrite import write_gxw  # noqa: E402

BAD = []


class FakePlc:
    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.open: dict[int, str] = {}
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            c, _ = self.srv.accept()
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        try:
            while True:
                h = c.recv(9)
                if len(h) < 9:
                    return
                n = struct.unpack_from("<H", h, 7)[0]
                d = b""
                while len(d) < n:
                    d += c.recv(n - len(d))
                cmd, sub = struct.unpack_from("<HH", d, 2)
                body = d[6:]
                end, data = 0, b""
                if cmd == 0x0101:
                    data = b"Q03UDVCPU       " + b"\x00\x00"
                elif cmd == 0x1810 and self.files is None:      # PLC30 내장 포트처럼 파일 명령을 안 받음
                    end = 0xC059
                elif cmd == 0x1810:
                    drive, head, cnt = struct.unpack_from("<HHH", body, 4)
                    names = sorted(self.files)[head - 1: head - 1 + cnt]
                    data = struct.pack("<H", len(names))
                    for nm in names:
                        stem, ext = nm.split(".")
                        data += stem.ljust(8).encode() + ext.encode() + b"\x01\x00" + b"\x00" * 9 + \
                            struct.pack("<HH", (10 << 11) | (30 << 5), ((2026 - 1980) << 9) | (12 << 5) | 11) + \
                            b"\x00\x00" + struct.pack("<I", len(self.files[nm]))
                elif cmd == 0x1827:
                    k = struct.unpack_from("<H", body, 8)[0]
                    nm = body[10:10 + k].decode()
                    if struct.unpack_from("<H", body, 4)[0] != 0:
                        BAD.append("쓰기 모드로 열기")
                    if nm not in self.files:
                        end = 0x4041
                    else:
                        fp = len(self.open) + 1
                        self.open[fp] = nm
                        data = struct.pack("<H", fp)
                elif cmd == 0x1828:
                    fp, off, cnt = struct.unpack_from("<HIH", body, 0)
                    chunk = self.files[self.open[fp]][off:off + cnt]
                    data = struct.pack("<H", len(chunk)) + chunk
                elif cmd == 0x182A:
                    self.open.pop(struct.unpack_from("<H", body, 0)[0], None)
                else:
                    BAD.append(f"명령 {cmd:04X}")
                    end = 0xC059
                resp = struct.pack("<H", end) + data
                c.sendall(b"\xd0\x00\x00\xff\xff\x03\x00" + struct.pack("<H", len(resp)) + resp)
        finally:
            c.close()


def main():
    tmpl = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\HSJ\Project\ST2_gxw\ST2_20261210f_StopNow.gxw")
    tmp = Path(tempfile.mkdtemp(prefix="plcread_"))
    gdir = tmp / "ST2_gxw"
    gdir.mkdir()
    shutil.copy2(tmpl, gdir / tmpl.name)
    proj = load_gxw(tmpl)
    progs = {p.name: p for p in proj.programs}

    # 'PLC'의 ST2_ALM은 명령 하나 다름 → .gxw로 써서 그 스트림을 QPG로
    alm = [i for i in progs["ST2_ALM"].instructions]
    k = next(n for n, i in enumerate(alm) if i.op == "LD")
    alm[k:k] = parse_il_text("LD SM400\nOUT M3999\n")
    changed = tmp / "changed.gxw"
    write_gxw(tmpl, changed, alm, program="ST2_ALM")
    alm_raw = load_gxw(changed).program("ST2_ALM").raw

    files = {f"{n}.QPG": (alm_raw if n == "ST2_ALM" else p.raw) for n, p in progs.items()}
    wpa = proj.files["Param.wpa"]
    qpa = wpa.replace(struct.pack("<H", 5100), struct.pack("<H", 5101), 1)
    assert qpa != wpa
    files["PARAM.QPA"] = qpa
    plc = FakePlc(files)

    # 설정을 임시 폴더로
    ladder_tools.CFG_FILE = tmp / "ladder_tools.json"
    ladder_tools.CFG_FILE.write_text(json.dumps({"gxw_dir": str(gdir), "template": str(gdir / tmpl.name)}), "utf-8")
    core.CFG_PATH = tmp / "config.json"          # 진짜 뷰어 설정은 건드리지 않음
    core.WORK = tmp / "work"
    core.WORK.mkdir()
    ladder_tools.OWN_WORK = core.WORK
    ladder_tools.BASE = tmp                      # 다른 PLC 작업본 work_<ID>도 임시 폴더에
    (core.WORK / "ST2_HS.txt").write_text("; 예전 작업본\nLD X10\nOUT Y20\n", encoding="utf-8")
    plc_program._cfg = lambda plc_id=None: {"id": "PLC30", "own": True, "host": "127.0.0.1", "port": plc.port,
                                            "gxw_dir": gdir, "inbox": gdir / "plc_read",
                                            "template": str(gdir / tmpl.name), "cpu": "Q03UDV", "prefix": "ST2"}

    r = plc_program.read_plc()
    ps = r.pop("_progs")
    print("읽음:", r["programs"], "문제:", r["problems"])
    assert not r["problems"], r["problems"]
    assert set(ps) == {n.upper() for n in progs}
    cmp = plc_program.compare(ps, gdir / tmpl.name)
    st = {x["name"]: x["state"] for x in cmp["rows"]}
    print("비교:", st)
    assert st["ST2_ALM"] == "diff" and all(v == "same" for n, v in st.items() if n != "ST2_ALM")
    assert plc_program.param_state(qpa, wpa) == "differ"

    b = plc_program.make_base(r["folder"])
    print("본 파일:", b["base"], b["log"], "파라미터:", b["param"])
    out = Path(b["base"])
    assert out.name.startswith("ST2_PLCRead_") and out.exists()
    assert plc_program.compare(ps, out)["same"]
    assert plc_program.gxw_param(out) == qpa
    assert ladder_tools.cfg()["template"] == str(out)
    assert ladder_tools.cfg()["base_verified"]["param"] == "same"
    assert "PLCRead" in (gdir / "변경기록.txt").read_text(encoding="utf-8")

    w = plc_program.start_work(out)
    print("작업본:", w)
    assert "DUMMY_MAIN" in w["work"] and w["old_work_backup"]
    assert "M3999" in (core.WORK / "ST2_ALM.txt").read_text(encoding="utf-8")

    # 기준이 본 파일로 바뀌었는지 (list/diff), 작업본을 고쳐 build_gxw → 파라미터 유지
    lp = ladder_tools.list_programs()
    assert "PLC30" in lp["base"], lp["base"]
    txt = (core.WORK / "ST2_OUT.txt").read_text(encoding="utf-8").replace("\nEND", "\nLD SM400\nOUT M3998\nEND", 1)
    ladder_tools.write_program("ST2_OUT", txt, "시험")
    assert "M3998" in ladder_tools.diff_program("ST2_OUT")["diff"]
    g = ladder_tools.build_gxw("TestOut")
    print("만든 파일:", g["path"], g["log"])
    gp = Path(g["path"])
    assert gp.name.startswith("ST2_TestOut_")
    assert plc_program.gxw_param(gp) == qpa, "만든 .gxw의 파라미터가 PLC 것이 아님"
    back = {p.name: p for p in load_gxw(gp).programs}
    assert "M3998" in core.to_text(back["ST2_OUT"].instructions)
    assert "M3999" in core.to_text(back["ST2_ALM"].instructions)

    # 두 번째 맞추기: 이미 같으면 새 파일 없이 그대로
    b2 = plc_program.make_base(r["folder"])
    assert Path(b2["base"]) == out, b2

    assert not BAD, BAD
    test_import(tmp, tmpl, changed, qpa)
    print("모두 통과", tmp)


def test_import(tmp: Path, tmpl: Path, changed: Path, qpa: bytes):
    """MC 파일 명령이 안 되는 PLC(C059) → GX Works2로 읽어 plc_read\\ 에 저장한 .gxw를 가져와 본 파일로"""
    gdir = tmp / "ST2_gxw2"
    (gdir / "plc_read").mkdir(parents=True)
    shutil.copy2(tmpl, gdir / tmpl.name)
    saved = gdir / "plc_read" / "PLC30_read.gxw"
    plc_program.replace_param(changed, saved, qpa)          # 'GX Works2가 PLC에서 읽은 파일' = ALM 다름 + 파라미터 다름
    plc = FakePlc(None)
    g3 = tmp / "ST3_gxw"
    ladder_tools.CFG_FILE.write_text(json.dumps({"gxw_dir": str(gdir), "template": str(gdir / tmpl.name),
                                                 "targets": {"PLC40": {"gxw_dir": str(g3)}}}), "utf-8")
    plc_program._cfg = lambda plc_id=None: {"id": "PLC30", "own": True, "host": "127.0.0.1", "port": plc.port,
                                            "gxw_dir": gdir, "inbox": gdir / "plc_read",
                                            "template": str(gdir / tmpl.name), "cpu": "Q03UDV", "prefix": "ST2"}
    try:
        plc_program.read_plc()
        raise AssertionError("C059인데 읽혔다")
    except plc_program.McFileUnsupported as e:
        assert "GX Works2" in str(e)
    r = plc_program.read_any()
    print("가져옴:", r["via"], r["copy"], r["programs"])
    assert not r["problems"], r["problems"]
    assert plc_program.newest_inbox_gxw() is None          # 같은 파일을 두 번 가져오지 않음
    b = plc_program.make_base(r["folder"])
    print("본 파일:", b["base"], b["log"], b["param"])
    assert Path(b["base"]) == Path(r["copy"]) and b["param"] == "same"
    assert plc_program.gxw_param(Path(b["base"])) == qpa
    os_err = None
    try:
        plc_program.read_any()
    except plc_program.PlcReadError as e:
        os_err = str(e)
    assert os_err and "plc_read" in os_err, os_err

    # 다른 팀 PLC(PLC40=ST3): 가져오기 → 그 PLC 본 파일 → 작업본 work_PLC40 → AI 도구로 고쳐 ST3_*.gxw (ST2 것은 그대로)
    other = tmp / "PLC_read" / "PLC40"
    other.mkdir(parents=True)
    shutil.copy2(tmpl, other / "ST3read.gxw")
    before = ladder_tools.cfg()["template"]
    st2_work = sorted(p.name for p in core.WORK.glob("*.txt"))
    plc_program._cfg = lambda plc_id=None: ({"id": "PLC40", "own": False, "host": "127.0.0.1", "port": plc.port,
                                             "gxw_dir": g3, "inbox": other, "template": "", "cpu": "Q03UDV",
                                             "prefix": "ST3"}
                                            if plc_id == "PLC40" else {"id": "PLC30", "own": True, "host": "127.0.0.1",
                                            "port": plc.port, "gxw_dir": gdir, "inbox": gdir / "plc_read",
                                            "template": before, "cpu": "Q03UDV", "prefix": "ST2"})
    r4 = plc_program.read_any("PLC40")
    assert Path(r4["copy"]).parent == other and Path(r4["copy"]).name.startswith("PLC40_PLCRead_"), r4["copy"]
    b4 = plc_program.make_base(plc_id="PLC40")
    w4 = plc_program.start_work(b4["base"], plc_id="PLC40")
    print("PLC40 본 파일:", b4["base"], w4["work_dir"], w4["work"])
    assert Path(b4["base"]).parent == g3 and Path(b4["base"]).name.startswith("ST3_PLCRead_"), b4["base"]
    assert ladder_tools.cfg()["template"] == before and ladder_tools.cfg()["targets"]["PLC40"]["template"] == b4["base"]
    assert Path(w4["work_dir"]) == tmp / "work_PLC40" and "ST2_ALM" in w4["work"]
    assert not list(gdir.glob("PLC40*")) and not list(gdir.glob("ST3*"))
    vc = core.load_cfg()
    vc["plc"] = "PLC40"
    core.save_cfg(vc)
    lp = ladder_tools.call("list_programs", {})
    assert lp["target"]["plc"] == "PLC40" and lp["target"]["other_team"], lp["target"]
    txt = ladder_tools.call("read_program", {"name": "ST2_ALM"})["text"].replace("\nEND", "\nLD SM400\nOUT M3997\nEND", 1)
    ladder_tools.call("write_program", {"name": "ST2_ALM", "text": txt, "reason": "시험"})
    assert "M3997" in (tmp / "work_PLC40" / "ST2_ALM.txt").read_text(encoding="utf-8")
    assert sorted(p.name for p in core.WORK.glob("*.txt")) == st2_work or core.WORK == tmp / "work_PLC40"
    g = ladder_tools.call("build_gxw", {"hint": "TestM3997"})
    print("PLC40 새 .gxw:", g["path"], g["log"])
    assert Path(g["path"]).parent == g3 and Path(g["path"]).name.startswith("ST3_TestM3997_"), g["path"]
    assert plc_program.gxw_param(Path(g["path"])) == plc_program.gxw_param(Path(b4["base"]))   # 그 PLC 파라미터 그대로
    assert "ST3_TestM3997_" in (g3 / "변경기록.txt").read_text(encoding="utf-8")
    try:
        ladder_tools.call("run_sim", {})
        raise AssertionError("다른 PLC인데 시뮬레이터가 돌았다")
    except ladder_tools.ToolError:
        pass
    vc["plc"] = "PLC30"
    core.save_cfg(vc)
    assert ladder_tools.call("list_programs", {})["target"]["plc"] == "PLC30"
    assert core.WORK == tmp / "work"


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    main()
