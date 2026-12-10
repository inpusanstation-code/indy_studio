"""명령줄 도구 (창 없이 쓰기·시험용).

    python -m gxw_ladder info    project.gxw
    python -m gxw_ladder il      project.gxw            # 명령어 목록
    python -m gxw_ladder ladder  project.gxw            # 글자 래더
    python -m gxw_ladder csv     project.gxw out.csv    # GX Works2 '파일에서 읽기'용 CSV
    python -m gxw_ladder map     project.gxw map.json   # 자동 I/O 매핑 만들기
    python -m gxw_ladder run     project.gxw --host 127.0.0.1 --port 502 [--map map.json]
    python -m gxw_ladder run     project.gxw --no-modbus --opc 4840          # OPC UA 서버로만
    python -m gxw_ladder fake-fio --port 5020           # Factory IO 대신 시험용 Modbus 서버
    python -m gxw_ladder gxw     program.csv --template same_cpu.gxw out.gxw   # CSV → .gxw (실험)
"""
from __future__ import annotations

import argparse
import json
import sys
import time

from . import load_any
from .ilcsv import gxw2_csv_bytes, to_il_text
from .ladder import render_ascii
from .modbus import ModbusDataStore, ModbusServer
from .runtime import Runtime, auto_mapping, load_mapping


def _utf8():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def cmd_info(a):
    L = load_any(a.file, a.program)
    print(f"프로젝트 : {L.title}")
    print(f"CPU      : {L.cpu or '-'}")
    print(f"프로그램 : {', '.join(L.programs)}")
    print(f"스텝 수  : {len(L.instructions)}")
    if L.unknown:
        print(f"해석 못 한 명령: {', '.join(L.unknown)}")


def cmd_il(a):
    sys.stdout.write(to_il_text(load_any(a.file, a.program).instructions))


def cmd_ladder(a):
    sys.stdout.write(render_ascii(load_any(a.file, a.program).instructions))


def cmd_csv(a):
    L = load_any(a.file, a.program)
    with open(a.out, "wb") as f:
        f.write(gxw2_csv_bytes(L.instructions, L.programs[0] if L.programs else "MAIN", L.cpu))
    print(f"저장: {a.out}")


def cmd_map(a):
    m = auto_mapping(load_any(a.file, a.program).instructions)
    text = json.dumps(m, ensure_ascii=False, indent=2)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
        print(f"저장: {a.out}")
    else:
        print(text)


def cmd_run(a):
    L = load_any(a.file, a.program)
    m = load_mapping(a.map) if a.map else auto_mapping(L.instructions)
    m["factoryio"] = {"host": a.host, "port": a.port, "unit": a.unit}
    m["scan_ms"] = a.scan
    rt = Runtime(L.instructions, m, link=not a.no_modbus)
    rt.start()
    opc = None
    if a.opc:
        from .opcua_server import OpcUaBridge
        opc = OpcUaBridge(lambda: rt.plc, a.opc_host, a.opc)
        if not opc.start():
            print("OPC UA 서버 실패:", opc.error)
        else:
            print("OPC UA 서버:", opc.endpoint, "(태그 ns=2;s=X0 …)")
    print(f"실행 중: {L.title}" + ("" if a.no_modbus else f" → Factory IO {a.host}:{a.port}") + " (Ctrl+C로 끝)")
    last = None
    try:
        while True:
            time.sleep(0.5)
            st = rt.status()
            watch = {d: (st["bits"].get(d) if d in st["bits"] else st["words"].get(d))
                     for sect in ("inputs", "outputs", "input_registers", "holding_registers") for d in m[sect]}
            tag = "" if not st["link"] else ("[연결됨] " if st["link"]["connected"] else f"[연결 안 됨 {st['link']['error']}] ")
            line = f"{tag}scan={st['scan']} " + \
                   " ".join(f"{k}={int(v) if isinstance(v, bool) else v}" for k, v in watch.items())
            if line != last:
                print(line)
                last = line
    except KeyboardInterrupt:
        pass
    finally:
        if opc:
            opc.stop()
        rt.stop()


def cmd_fake_fio(a):
    store = ModbusDataStore()
    srv = ModbusServer(a.bind, a.port, store)
    srv.start()
    print(f"가짜 Factory IO(Modbus TCP 서버) {a.bind}:{a.port}")
    print("명령: on N / off N (센서 Input N) · reg N 값 (Input Register) · show · quit")
    last = None
    try:
        while True:
            if not sys.stdin.isatty():
                time.sleep(0.5)
                with store.lock:
                    now = (tuple(store.coils[:16]), tuple(store.holding[:8]))
                if now != last:
                    print("Coils:", "".join("1" if c else "0" for c in now[0]), "Holding:", list(now[1]))
                    last = now
                continue
            cmd = input("> ").split()
            if not cmd:
                continue
            with store.lock:
                if cmd[0] in ("on", "off") and len(cmd) == 2:
                    store.discrete[int(cmd[1])] = cmd[0] == "on"
                elif cmd[0] == "reg" and len(cmd) == 3:
                    store.input[int(cmd[1])] = int(cmd[2])
                elif cmd[0] == "show":
                    pass
                elif cmd[0] in ("quit", "exit", "q"):
                    break
                print("Inputs :", "".join("1" if c else "0" for c in store.discrete[:16]))
                print("Coils  :", "".join("1" if c else "0" for c in store.coils[:16]))
                print("Holding:", store.holding[:8], " InputReg:", store.input[:8])
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        srv.shutdown()


def cmd_gxw(a):
    from .gxwwrite import GxwWriteError, plan, write_gxw
    L = load_any(a.file, a.program)
    from .gxwwrite import template_cpu
    pl = plan(L.instructions, template_cpu(a.template), a.template)
    for n in pl["notes"]:
        print("확인 안 됨:", n)
    try:
        r = write_gxw(a.template, a.out, L.instructions, a.target)
    except GxwWriteError as e:
        print("쓸 수 없음:", e)
        sys.exit(1)
    print(f"저장: {r['path']} ({r['steps']}스텝, 다시 읽어 확인함) — GX Works2에서 변환(F4)을 한 번 하세요")


def main(argv=None):
    _utf8()
    ap = argparse.ArgumentParser(prog="gxw_ladder", description="GX Works2 → 래더 → 소프트 PLC → Factory IO")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, out=False, out_opt=False):
        p = sub.add_parser(name)
        p.add_argument("file")
        p.add_argument("--program", default=None, help="프로그램 이름 (기본: 첫 번째)")
        if out:
            p.add_argument("out")
        if out_opt:
            p.add_argument("out", nargs="?")
        p.set_defaults(fn=fn)
        return p

    add("info", cmd_info)
    add("il", cmd_il)
    add("ladder", cmd_ladder)
    add("csv", cmd_csv, out=True)
    add("map", cmd_map, out_opt=True)
    r = add("run", cmd_run)
    r.add_argument("--host", default="127.0.0.1")
    r.add_argument("--port", type=int, default=502)
    r.add_argument("--unit", type=int, default=1)
    r.add_argument("--scan", type=int, default=20, help="스캔 주기 ms")
    r.add_argument("--map", default=None, help="I/O 매핑 JSON")
    r.add_argument("--no-modbus", action="store_true", help="Modbus(Factory IO) 연결 안 함")
    r.add_argument("--opc", type=int, default=0, metavar="PORT", help="OPC UA 서버 켜기 (예: 4840)")
    r.add_argument("--opc-host", default="127.0.0.1")
    g = add("gxw", cmd_gxw, out=True)
    g.add_argument("--template", required=True, help="본으로 쓸 같은 CPU의 .gxw")
    g.add_argument("--target", default="MAIN", help="본 파일 안의 프로그램 이름")
    f = sub.add_parser("fake-fio")
    f.add_argument("--bind", default="127.0.0.1")
    f.add_argument("--port", type=int, default=5020)
    f.set_defaults(fn=cmd_fake_fio)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
