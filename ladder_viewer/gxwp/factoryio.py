"""이 PC의 Factory IO 찾기: 프로세스가 연 포트, 장면 파일(.factoryio)의 태그 이름 ↔ Modbus 주소.

Modbus로는 태그 이름을 알 수 없지만 장면 파일(XML)에는 다 들어 있다:
  <Drivers CurrentDriver="32" RunInputKey=… RunOutputKey=…>   32 = Modbus TCP/IP Server (탱크 공장 장면들로 확인)
    <ModbusTCPServer>
      <PointIOOffset BitInputOffset="0" …/>
      <BitInput0 PointIOKey="…"/>      센서        → Discrete Input 0
      <BitOutput0 PointIOKey="…"/>     액추에이터  → Coil 0
      <NumericInput0 …/>               아날로그 센서 → Input Register 0
      <NumericOutput0 …/>              아날로그 출력 → Holding Register 0
  <Object><Proxy PrefabName="Pusher"/> … <BinaryInput Name="불량 푸셔 전진 리밋" Key="…"/>
포트 번호는 장면 파일에 없다(Factory IO 기본 502, 이 PC는 504였다) → 프로세스가 듣고 있는 포트를 본다.
어느 장면이 열려 있는지는 Factory IO가 알려 주지 않는다 → 지금 읽히는 값과 맞는 정도로 줄을 세우고 사용자가 고른다.
"""
from __future__ import annotations

import math
import os
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

DRIVERS = {"0": "없음", "32": "ModbusTCPServer"}          # 확인된 번호만 (나머지는 번호 그대로 보여 준다)
SPECIAL = {"RunInputKey": "FACTORY I/O (Running)", "PauseInputKey": "FACTORY I/O (Paused)", "ResetInputKey": "FACTORY I/O (Reset)",
           "TimeScaleInputKey": "FACTORY I/O (Time Scale)", "RunOutputKey": "FACTORY I/O (Run)", "PauseOutputKey": "FACTORY I/O (Pause)",
           "ResetOutputKey": "FACTORY I/O (Reset)", "CameraIndexOutputKey": "FACTORY I/O (Camera Position)"}
# 표 이름(앱의 매핑과 같다) ← 장면 파일의 칸 이름, 자리 옮김(Offset) 이름
TABLES = {"inputs": ("BitInput", "BitInputOffset"), "outputs": ("BitOutput", "BitOutputOffset"),
          "input_registers": ("NumericInput", "NumericInputOffset"), "holding_registers": ("NumericOutput", "NumericOutputOffset")}
TABLE_KO = {"inputs": "센서(Discrete Input)", "outputs": "액추에이터(Coil)", "input_registers": "아날로그 센서(Input Register)",
            "holding_registers": "아날로그 출력(Holding Register)"}
NO_KEY = "00000000-0000-0000-0000-000000000000"
# 가만히 있을 때 켜져 있는 센서(B접점 버튼) / 꺼져 있는 센서 — 어느 장면이 열려 있는지 가릴 때만 쓴다
REST_ON = {"StopPushButton", "EmergencyStopButton"}
REST_OFF = {"StartPushButton", "ResetPushButton"}
REST_ON_SENSOR = {"Elevator", "RetroreflectivePhotoelectricSensor"}   # 엘리베이터의 입구측·출구측 감지도 반사형


def _run(cmd: list[str]) -> str:
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)         # 앱은 창 없이 돈다 — 콘솔이 깜빡이지 않게
        return subprocess.run(cmd, capture_output=True, timeout=8, creationflags=flags).stdout.decode("mbcs" if os.name == "nt" else "utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def find_process() -> dict:
    """Factory IO가 켜져 있는지와 듣고 있는 TCP 포트(Modbus 서버 드라이버를 Connect 하면 생긴다)"""
    if os.name != "nt":
        return {"running": False, "pid": None, "ports": []}
    pid = None
    for line in _run(["tasklist", "/FI", "IMAGENAME eq Factory IO.exe", "/FO", "CSV", "/NH"]).splitlines():
        cells = [c.strip('"') for c in line.split('","')]
        if len(cells) > 1 and cells[0].lower().startswith("factory io") and cells[1].isdigit():
            pid = int(cells[1])
            break
    if pid is None:
        return {"running": False, "pid": None, "ports": []}
    ports = []
    for line in _run(["netstat", "-ano", "-p", "TCP"]).splitlines():
        c = line.split()                                             # TCP  127.0.0.1:504  0.0.0.0:0  LISTENING  20600
        if len(c) >= 5 and c[0] == "TCP" and c[-1] == str(pid) and c[2].endswith(":0"):
            host, _, port = c[1].rpartition(":")
            if port.isdigit():
                ports.append({"host": "127.0.0.1" if host in ("0.0.0.0", "[::]", "[::1]") else host, "port": int(port)})
    return {"running": True, "pid": pid, "ports": sorted(ports, key=lambda p: p["port"])}


def documents_dir() -> Path:
    """'문서' 폴더 (OneDrive로 옮겨져 있을 수 있어 Windows에 묻는다)"""
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(520)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except (OSError, AttributeError):
            pass
    return Path.home() / "Documents"


def scene_dir() -> Path:
    return documents_dir() / "Factory IO" / "My Scenes"


def list_scenes(folder: Path | None = None, limit: int = 40) -> list[Path]:
    """장면 파일들, 최근에 저장한 것부터"""
    folder = folder or scene_dir()
    try:
        files = [p for p in folder.glob("*.factoryio") if p.is_file()]
    except OSError:
        return []
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:limit]


def suggest_device(table: str, addr: int) -> str:
    """새 래더를 만들 때 쓸 장치 이름: 센서 n → X(16진 n), 액추에이터 n → Y(20+n), 아날로그 센서 n → D n, 아날로그 출력 n → D(100+n)"""
    return {"inputs": f"X{addr:X}", "outputs": f"Y{0x20 + addr:X}", "input_registers": f"D{addr}", "holding_registers": f"D{100 + addr}"}[table]


def read_scene(path: str | Path) -> dict:
    """장면 파일 → {name, description, driver, modbus_server(지금 드라이버가 Modbus 서버인가), tags{표: [{addr, name, part, device}]}, counts, notes}"""
    p = Path(path)
    root = ET.parse(p).getroot()
    if root.tag != "FactoryIO":
        raise ValueError("Factory IO 장면 파일이 아닙니다")
    keys: dict[str, tuple[str, str]] = {}
    for obj in root.iter("Object"):
        proxy = obj.find("Proxy")
        part = proxy.get("PrefabName", "") if proxy is not None else ""
        for el in obj.iter():
            if el.get("Key") and el.tag.endswith(("Input", "Output")):
                keys[el.get("Key")] = (el.get("Name", ""), part)
    drivers = root.find("Drivers")
    out = {"path": str(p), "name": p.stem, "mtime": p.stat().st_mtime, "description": (root.find("Description").get("Data", "") if root.find("Description") is not None else ""),
           "driver": "", "modbus_server": False, "tags": {t: [] for t in TABLES}, "counts": {t: 0 for t in TABLES}, "notes": []}
    if drivers is None:
        return out
    for attr, name in SPECIAL.items():
        if drivers.get(attr):
            keys[drivers.get(attr)] = (name, "FactoryIO")
    cur = drivers.get("CurrentDriver", "")
    out["driver"] = DRIVERS.get(cur, f"드라이버 {cur}")
    out["modbus_server"] = DRIVERS.get(cur) == "ModbusTCPServer"
    block = drivers.find("ModbusTCPServer")
    if block is None:
        return out
    offs = block.find("PointIOOffset")
    cnt = block.find("PointIOCount")
    for t, (prefix, off_name) in TABLES.items():
        off = int((offs.get(off_name) if offs is not None else 0) or 0)
        for el in block:
            if not el.tag.startswith(prefix) or not el.tag[len(prefix):].isdigit():
                continue
            key = el.get("PointIOKey", NO_KEY)
            if key == NO_KEY:
                continue
            addr = int(el.tag[len(prefix):]) + off
            name, part = keys.get(key, ("", ""))
            out["tags"][t].append({"addr": addr, "name": name if name and name != "-" else f"({part or '이름 없음'})", "part": part,
                                   "device": suggest_device(t, addr), "key": key})
        out["tags"][t].sort(key=lambda x: x["addr"])
        out["counts"][t] = len(out["tags"][t])
    if cnt is not None and any(int(cnt.get(k) or 0) for k in ("FloatInputCount", "FloatOutputCount", "IntInputCount", "IntOutputCount")):
        out["notes"].append("이 장면은 Float/Int 칸도 쓴다 — 레지스터 순서를 확인하지 못해 표에 넣지 않았다")
    return out


def scene_summary(scene: dict) -> dict:
    return {"path": scene["path"], "name": scene["name"], "driver": scene["driver"], "modbus_server": scene["modbus_server"],
            "counts": scene["counts"], "description": scene["description"][:200]}


def read_live(host: str, port: int, unit: int = 1, bits: int = 256, words: int = 32) -> dict:
    """Factory IO의 Modbus 서버에서 지금 값 읽기 (쓰지 않는다)"""
    from .modbus import ModbusClient
    c = ModbusClient(host, int(port), int(unit), timeout=1.5)
    try:
        return {"inputs": c.read_discrete_inputs(0, bits), "outputs": c.read_coils(0, bits),
                "input_registers": c.read_input_registers(0, words), "holding_registers": c.read_holding_registers(0, words)}
    finally:
        c.close()


def score_scene(scene: dict, live: dict | None) -> dict:
    """지금 읽히는 값이 이 장면과 맞는가: 태그가 없는 주소가 켜져 있으면 다른 장면(fits False),
    정지 버튼(B접점)은 켜져 있고 시작·리셋 버튼은 꺼져 있어야 그럴듯하다(score)."""
    if not live:
        return {"fits": None, "score": 0, "why": []}
    why, score, fits = [], 0, True
    for t in ("inputs", "input_registers"):          # 코일·보유 레지스터는 앞서 붙었던 제어기가 쓴 값이 남아 있을 수 있어 보지 않는다
        have = {x["addr"] for x in scene["tags"][t]}
        stray = [a for a, v in enumerate(live.get(t) or []) if v and a not in have]
        if stray:
            fits = False
            why.append(f"{TABLE_KO[t]} {stray[:6]}번에 값이 있는데 이 장면에는 그 칸이 없다")
    di = live.get("inputs") or []
    for x in scene["tags"]["inputs"]:
        if x["addr"] < len(di) and x["part"] in REST_ON | REST_OFF and x["name"] in ("Stop", "Emergency stop", "Start", "Reset"):
            ok = bool(di[x["addr"]]) == (x["part"] in REST_ON)
            score += 1 if ok else -1
            if not ok:
                why.append(f"{x['name']} 버튼({x['addr']}번)의 값이 평소와 다르다")
        elif x["addr"] < len(di) and x["part"] in REST_ON_SENSOR:      # 반사형 센서는 비어 있으면 켜져 있다 — 같은 크기의 장면을 가릴 때 쓸모 있다
            score += 1 if di[x["addr"]] else -1
    run_in = next((x["addr"] for x in scene["tags"]["inputs"] if x["name"] == SPECIAL["RunInputKey"]), None)
    run_out = next((x["addr"] for x in scene["tags"]["outputs"] if x["name"] == SPECIAL["RunOutputKey"]), None)
    co = live.get("outputs") or []
    if run_in is not None and run_out is not None and run_in < len(di) and run_out < len(co) and co[run_out]:
        score += 2 if di[run_in] else -2                             # Run 코일이 켜져 있으면 Running 센서도 켜져 있어야 한다
        if not di[run_in]:
            why.append("Run 코일은 켜져 있는데 Running 센서가 꺼져 있다")
    return {"fits": fits, "score": score, "why": why}


def rank_scenes(live: dict | None, folder: Path | None = None, limit: int = 40) -> list[dict]:
    """장면 후보: Modbus 서버 드라이버로 저장된 것 중 지금 값과 맞는 것 → 점수 → 최근 저장 순"""
    out = []
    for p in list_scenes(folder, limit):
        try:
            sc = read_scene(p)
        except (OSError, ValueError, ET.ParseError):
            continue
        if not any(sc["counts"].values()):
            continue
        out.append({**scene_summary(sc), "mtime": sc["mtime"], **score_scene(sc, live)})
    out.sort(key=lambda s: (not s["modbus_server"], s["fits"] is False, -s["score"], -s["mtime"]))
    return out


def scene_mapping(scene: dict) -> dict:
    """장면의 태그를 그대로 옮긴 매핑(새 래더용): 장치 이름은 suggest_device, 이름(메모)은 태그 이름"""
    m = {t: {x["device"]: x["addr"] for x in scene["tags"][t]} for t in TABLES}
    m["names"] = {x["device"]: x["name"] for t in TABLES for x in scene["tags"][t]}
    return m


def find_server(settings: dict | None = None) -> tuple[dict, dict | None, dict | None]:
    """응답하는 Factory IO Modbus 서버 찾기 → (프로세스, {host, port} 또는 None, 지금 값 또는 None).
    프로세스가 연 포트부터, 그다음 설정의 주소, 127.0.0.1:502."""
    s = settings or {}
    proc = find_process()
    cands = [(p["host"], p["port"]) for p in proc["ports"]]
    cands += [(s.get("fio_host", "127.0.0.1"), int(s.get("fio_port", 502))), ("127.0.0.1", 502)]
    seen = set()
    for host, port in cands:
        if (host, port) in seen:
            continue
        seen.add((host, port))
        try:
            return proc, {"host": host, "port": port}, read_live(host, port, int(s.get("fio_unit", 1)))
        except Exception:  # noqa: BLE001 — 조사일 뿐: 안 열려 있거나 Modbus가 아니면 다음 후보
            continue
    return proc, None, None


def survey(settings: dict | None = None, scene_path: str | None = None, folder: Path | None = None) -> dict:
    """한 번에: 프로세스·포트 → 응답하는 Modbus 서버 → 지금 값 → 장면 후보 → 고른(또는 가장 그럴듯한) 장면의 태그"""
    s = settings or {}
    proc, server, live = find_server(s)
    scenes = rank_scenes(live, folder)
    chosen, scene = None, None
    if scene_path and Path(str(scene_path)).is_file():       # 장면을 지정했으면 그 파일을 그대로 읽는다 — 장면 폴더의 후보 목록에 없어도, 드라이버가 '없음'으로 저장돼 있어도
        try:
            sc0 = read_scene(scene_path)
            chosen = {**scene_summary(sc0), "mtime": sc0["mtime"], **score_scene(sc0, live)}
        except (OSError, ValueError, ET.ParseError):
            chosen = None
    elif scene_path:
        chosen = next((x for x in scenes if os.path.normcase(x["path"]) == os.path.normcase(str(scene_path))), None)
    if chosen is None:
        chosen = next((x for x in scenes if x["modbus_server"] and x["fits"] is not False), None)
    if chosen:
        scene = read_scene(chosen["path"])
        if live:
            for t in TABLES:
                for x in scene["tags"][t]:
                    x["value"] = live[t][x["addr"]] if x["addr"] < len(live[t]) else None
    return {"process": proc, "server": server, "scenes": scenes[:20], "scene": scene,
            "scene_guess": bool(chosen) and not scene_path,
            "note": "어느 장면이 열려 있는지는 Factory IO가 알려 주지 않는다 — scenes는 지금 값과 맞는 순서의 후보이고, scene은 그중 고른 것이다. 다르면 사용자에게 물을 것."}


# ---------------------------------------------------------------- Factory IO 조작 (화면 창의 단추)
# Factory IO가 드라이버에 내놓는 제어 태그 — 장면에서 주소에 이어져 있어야 쓸 수 있다.
CONTROL_TAGS = {"run": ("outputs", "FACTORY I/O (Run)"), "pause": ("outputs", "FACTORY I/O (Pause)"), "reset": ("outputs", "FACTORY I/O (Reset)"),
                "camera": ("holding_registers", "FACTORY I/O (Camera Position)"),
                "running": ("inputs", "FACTORY I/O (Running)"), "paused": ("inputs", "FACTORY I/O (Paused)"),
                "time_scale": ("input_registers", "FACTORY I/O (Time Scale)")}


def controls(scene: dict | None) -> dict:
    """장면의 제어 태그 → {이름: {table, addr}} (이어져 있는 것만)"""
    out = {}
    for key, (table, name) in CONTROL_TAGS.items():
        for x in ((scene or {}).get("tags") or {}).get(table) or []:
            if x.get("name") == name:
                out[key] = {"table": table, "addr": int(x["addr"])}
                break
    return out


def write_control(host: str, port: int, unit: int, table: str, addr: int, value) -> None:
    """제어 태그 하나 쓰기(코일 또는 Holding Register) — 따로 붙었다 끊는다"""
    from .modbus import ModbusClient
    c = ModbusClient(host, int(port), int(unit), timeout=1.5)
    try:
        if table == "outputs":
            c.write_coils(int(addr), [bool(value)])
        else:
            c.write_registers(int(addr), [int(value)])
    finally:
        c.close()


def read_control_state(host: str, port: int, unit: int, ctl: dict) -> dict:
    """지금 상태: running·paused(센서 쪽), run·pause(코일에 써 있는 값), camera, time_scale — 이어진 것만"""
    from .modbus import ModbusClient
    c = ModbusClient(host, int(port), int(unit), timeout=1.5)
    read = {"inputs": c.read_discrete_inputs, "outputs": c.read_coils, "input_registers": c.read_input_registers, "holding_registers": c.read_holding_registers}
    out = {}
    try:
        for key, x in ctl.items():
            out[key] = read[x["table"]](x["addr"], 1)[0]
    finally:
        c.close()
    return out


# ---------------------------------------------------------------- 장면 배치 (위에서 본 그림용)
# 사용자가 보낸 실제 장면(Base-Lid-Main.factoryio, 설비 212개)에서 확인한 것:
#   <Object><Proxy PrefabName Key><Position X Y Z/><Forward X Y Z/><Right …/>   위치 단위 = 1/8 m (MachiningCenter X=196 → 24.5 m ≈ 저장된 카메라의 Pivot X=24),
#   컨베이어는 Forward 쪽으로 길다(Z가 같은 줄에 X로 늘어선 컨베이어들의 Forward = (1, 0)), 위치는 가운데.
#   <Camera><CameraPosition Name Type><Data><CameraPosition X Y Z/><PivotPosition X Y Z/> = 저장된 카메라(미터). 'Current'는 지금 보던 자리.
# 길이는 이름 끝의 숫자(BeltConveyor4M = 4 m)에서만 안다. 폭과 다른 설비의 크기는 모른다 — 그림에서는 대략의 표시일 뿐이다.
UNIT = 0.125
SCENERY = ("MetalCorner", "PlatformPillar", "PlatformS", "PlatformL", "SafeguardL", "SafeguardS", "Column", "ElectricSwitchboard", "RetroreflectiveMirror")


def read_layout(path: str | Path, scene: dict | None = None) -> dict:
    """장면 파일 → {parts[{i, prefab, kind, x, z, y, fx, fz, len, tags[{name, table, addr, device}], group}], cameras[{name, x, z(보는 점), cx, cz(카메라 자리)}], bounds[x0, z0, x1, z1]} (미터).
    위치가 없는 물체는 뺀다. kind: conveyor(길이를 아는 것) · io(태그가 있는 설비) · scenery(태그 없는 것)."""
    import re
    p = Path(path)
    root = ET.parse(p).getroot()
    if root.tag != "FactoryIO":
        raise ValueError("Factory IO 장면 파일이 아닙니다")
    sc = scene or read_scene(p)
    by_key = {x["key"]: {"name": x["name"], "table": t, "addr": x["addr"], "device": x["device"]} for t in TABLES for x in sc["tags"][t] if x.get("key")}
    parts = []
    for obj in root.iter("Object"):
        proxy = obj.find("Proxy")
        pos = proxy.find("Position") if proxy is not None else None
        if pos is None:
            continue
        try:
            x, y, z = (float(pos.get(k) or 0) * UNIT for k in "XYZ")
            fwd = proxy.find("Forward")
            fx, fz = (float(fwd.get("X") or 1), float(fwd.get("Z") or 0)) if fwd is not None else (1.0, 0.0)
        except ValueError:
            continue
        prefab = proxy.get("PrefabName", "")
        tags, named = [], []
        role_of = {id(c): g.get("Description") or "" for g in obj.iter("GroupIO") for c in g}      # 태그가 든 묶음의 이름 = 그 태그의 원래 뜻(사용자가 태그 이름을 바꿔도 남는다: Left·start·targetPosition)
        om = obj.find(".//OperatingMode")
        mode = re.sub(r"^\$C_|_NAME$", "", (om.get("Description") or "") if om is not None else "")
        for el in obj.iter():
            if el.get("Key") and el.tag.endswith(("Input", "Output")):
                if el.get("Key") in by_key:
                    role = role_of.get(id(el), "")
                    tags.append({**by_key[el.get("Key")], "role": "" if role in ("Default", "") or re.fullmatch(r"GroupIO\d*", role) else role})
                if el.get("Name") and el.get("Name") != "-":
                    named.append(el.get("Name"))
        m = re.search(r"Conveyor(\d+)M$", prefab)
        length = float(m.group(1)) if m else 0.0
        kind = "conveyor" if length or "Conveyor" in prefab else "io" if tags or named else "scenery"
        groups = {n.split("|")[0].strip() for n in named if "|" in n}
        parts.append({"i": len(parts), "prefab": prefab, "kind": kind, "x": round(x, 3), "z": round(z, 3), "y": round(y, 3), "fx": fx, "fz": fz, "len": length,
                      "key": proxy.get("Key", ""), "mode": mode, "tags": tags, "names": named[:6], "group": sorted(groups)[0] if groups else ""})
    cams = []
    cam_root = root.find("Camera")
    for c in (cam_root if cam_root is not None else []):
        piv = c.find("Data/PivotPosition")
        if c.get("Name") and c.get("Name") != "Current" and piv is not None:
            try:
                cams.append({"name": c.get("Name"), "x": float(piv.get("X") or 0), "z": float(piv.get("Z") or 0)})
                pos = c.find("Data/CameraPosition")           # 카메라가 서 있는 자리(배치도에 '어디서 보는지'를 그린다) — 없으면 뺀다
                if pos is not None:
                    cams[-1].update(cx=float(pos.get("X") or 0), cz=float(pos.get("Z") or 0))
                    cams[-1].update(cy=float(pos.get("Y") or 0), py=float(piv.get("Y") or 0))    # 높이 — 화면에서 누른 자리를 바닥의 자리로 바꾸는 데 쓴다
            except ValueError:
                continue
    xs, zs = [q["x"] for q in parts] or [0.0], [q["z"] for q in parts] or [0.0]
    return {"parts": parts, "cameras": cams, "bounds": [min(xs), min(zs), max(xs), max(zs)]}


# ---------------------------------------------------------------- 장면 파일에 제어 태그 이어 주기
# 사용자: DRIVERS 화면에서 FACTORY I/O (Camera Position)·(Run)·(Pause)·(Reset)을 손으로 이어야 했는데 빈 칸이 없었다 → "앱이 대신 하게 단추".
# 사용자가 보낸 실제 장면(Base-Lid-Main.factoryio)의 <ModbusTCPServer> 칸에서 확인한 모양:
#   <PointIOCount BitInputCount="83" BitOutputCount="115" … NumericInputCount="29" NumericOutputCount="13" />
#   <BitOutput114 PointIOKey="…" />  (칸 번호는 0부터, 개수와 맞는다 — 빈 칸은 PointIOKey가 0으로만 된 GUID)
#   제어 태그의 열쇠는 <Drivers RunOutputKey=… PauseOutputKey=… ResetOutputKey=… CameraIndexOutputKey=… RunInputKey=… PauseInputKey=…>.
# 그래서: 빈 칸이 있으면 거기에, 없으면 개수를 늘리고 새 칸을 <Properties 앞에 적는다. **글을 그대로 두고 그 줄들만 고친다**(BOM·줄바꿈·다른 내용 보존).
# 원본은 옆에 백업을 남기고, 고친 뒤 다시 읽어 예전 태그가 하나도 안 바뀌었는지 본다 — 어긋나면 쓰지 않는다.
# **Factory IO가 이렇게 고친 파일을 여는지는 사용자 PC에서 확인이 필요하다**(확인되면 여기 적을 것).
WIRE = {"run": ("RunOutputKey", "BitOutput", "BitOutputCount"), "pause": ("PauseOutputKey", "BitOutput", "BitOutputCount"),
        "reset": ("ResetOutputKey", "BitOutput", "BitOutputCount"), "camera": ("CameraIndexOutputKey", "NumericOutput", "NumericOutputCount"),
        "running": ("RunInputKey", "BitInput", "BitInputCount"), "paused": ("PauseInputKey", "BitInput", "BitInputCount"),
        "time_scale": ("TimeScaleInputKey", "NumericInput", "NumericInputCount")}   # 지금 배속을 읽는다(앱의 배속 조절이 확인에 쓴다)
WIRE_KO = {"run": "FACTORY I/O (Run)", "pause": "FACTORY I/O (Pause)", "reset": "FACTORY I/O (Reset)", "camera": "FACTORY I/O (Camera Position)",
           "running": "FACTORY I/O (Running)", "paused": "FACTORY I/O (Paused)", "time_scale": "FACTORY I/O (Time Scale)"}


def wire_plan(text: str) -> tuple[str, list[dict]]:
    """장면 파일의 글 → (고친 글, 이은 것 [{what, name, slot, table}]). 이미 이어진 것은 건너뛴다. 모양이 예상과 다르면 ValueError."""
    import re
    a, b = text.find("<ModbusTCPServer>"), text.find("</ModbusTCPServer>")
    drv = re.search(r"<Drivers\b[^>]*>", text)
    if a < 0 or b < 0 or not drv:
        raise ValueError("이 장면 파일에는 Modbus TCP/IP Server 드라이버 칸이 없습니다 — Factory IO에서 드라이버를 한 번 고르고 저장한 뒤 다시 하세요")
    block = text[a:b]
    cnt = re.search(r"<PointIOCount\b[^>]*/>", block)
    props = block.find("<Properties")
    if not cnt or props < 0:
        raise ValueError("이 장면 파일의 드라이버 칸이 예상한 모양이 아니라 고치지 않았습니다")
    nl = "\r\n" if "\r\n" in block else "\n"
    indent = re.search(r"([ \t]*)<Properties", block).group(1)
    count_line, added, new_lines = cnt.group(0), [], []
    for what, (attr, prefix, count_attr) in WIRE.items():
        m = re.search(rf'{attr}="([0-9a-fA-F-]{{36}})"', drv.group(0))
        if not m or m.group(1) == NO_KEY:
            continue                                         # 이 장면에는 그 태그가 없다
        key = m.group(1)
        if f'PointIOKey="{key}"' in block:
            continue                                         # 이미 이어져 있다
        free = re.search(rf'<{prefix}(\d+) PointIOKey="{NO_KEY}" />', block)
        if free:                                             # 빈 칸에
            slot = int(free.group(1))
            block = block.replace(free.group(0), f'<{prefix}{slot} PointIOKey="{key}" />', 1)
        else:                                                # 개수를 늘리고 새 칸
            cm = re.search(rf'{count_attr}="(\d+)"', count_line)
            if not cm:
                raise ValueError(f"드라이버 칸에 {count_attr}가 없어 고치지 않았습니다")
            slot = int(cm.group(1))
            if re.search(rf"<{prefix}{slot} ", block):
                raise ValueError(f"{prefix}{slot} 칸이 개수와 맞지 않아 고치지 않았습니다")
            new_count = count_line.replace(cm.group(0), f'{count_attr}="{slot + 1}"', 1)
            block = block.replace(count_line, new_count, 1)
            count_line = new_count
            new_lines.append(f'{indent}<{prefix}{slot} PointIOKey="{key}" />{nl}')
        table = {"BitOutput": "outputs", "NumericOutput": "holding_registers", "BitInput": "inputs", "NumericInput": "input_registers"}[prefix]
        added.append({"what": what, "name": WIRE_KO[what], "slot": slot, "table": table})
    if new_lines:
        at = block.rfind(indent + "<Properties")
        block = block[:at] + "".join(new_lines) + block[at:]
    return text[:a] + block + text[b:], added


def wire_controls(path: str | Path) -> dict:
    """장면 파일에 제어 태그를 이어 저장 → {added, backup, path}. 이을 것이 없으면 added = []이고 파일을 건드리지 않는다.
    원본은 '<이름>.factoryio.bak-날짜시각'으로 남긴다. 고친 뒤 다시 읽어 예전 태그가 그대로인지 확인하고, 어긋나면 ValueError(파일은 그대로)."""
    import time as _t
    p = Path(path)
    raw = p.read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    before = read_scene(p)
    new_text, added = wire_plan(text)
    if not added:
        return {"added": [], "backup": "", "path": str(p)}
    data = (b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8")
    tmp = p.with_name(p.name + ".wiretmp")
    tmp.write_bytes(data)
    try:
        after = read_scene(tmp)
        strip = lambda sc: {t: [(x["addr"], x["key"]) for x in sc["tags"][t]] for t in TABLES}  # noqa: E731
        old, new = strip(before), strip(after)
        for t in TABLES:
            if not set(old[t]) <= set(new[t]):
                raise ValueError("고친 파일에서 예전 태그가 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        ctl = controls(after)
        missing = [x["name"] for x in added if x["what"] not in ctl]
        if missing:
            raise ValueError("고친 파일을 다시 읽었을 때 이어지지 않은 태그가 있어 저장하지 않았습니다: " + ", ".join(missing))
        backup = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
        backup.write_bytes(raw)
        tmp.replace(p)
    finally:
        if tmp.exists():
            tmp.unlink()
    for x in added:
        x["addr"] = ctl[x["what"]]["addr"]
    return {"added": added, "backup": str(backup), "path": str(p)}


# ---------------------------------------------------------------- 구역마다 저장 카메라 만들기
# 사용자: "카메라를 누르면 카메라 구도로 바뀌는데, 배치도 아이템을 누르면 아무 반응이 없다" — 저장된 카메라가 5개뿐이라 대부분의 설비가 같은 카메라에 속했다.
# Factory IO의 카메라를 밖에서 아무 곳으로나 보낼 길은 없고(Camera Position 태그 = 저장된 카메라 번호), 그래서 **가까이 보는 카메라를 구역마다 만들어 장면에 저장**해 둔다.
# 사용자가 보낸 장면에서 본 모양(4칸·6칸 들여쓰기 그대로 따른다):
#   <CameraPosition Name="01 - Machining" Type="OrbitCamera"><Data><CameraPosition X Y Z /><PivotPosition X Y Z /></Data></CameraPosition>   … 맨 끝이 Name="Current"
# 번호는 파일의 순서(Current 빼고 0부터)라서 새 카메라는 **기존 카메라들 뒤, Current 앞**에 넣는다 — 기존 번호가 안 바뀐다.
# **Factory IO가 이렇게 넣은 카메라를 목록에 보여 주고 태그로 전환되는지는 사용자 PC에서 확인이 필요하다.**
CAM_PREFIX = "GXW "
# 보는 점에서 카메라까지(미터) — 기존 카메라들처럼 z가 작은 쪽 위에서 비스듬히 내려다본다. 한때 "구도가 멀다"는 말에 거의 바로 위(0, 12, -2.5)로 바꿨는데,
# 진짜 원인은 번호가 하나 밀려 옆 구역의 카메라를 보고 있던 것이었다(첫 번호는 0) — 사용자 화면에서 이 구도는 설비가 잘 보였다. 그래서 되돌렸다.
CAM_OFFSET = (-2.0, 8.0, -6.0)


def area_clusters(layout: dict, radius: float = 5.0) -> list[dict]:
    """태그가 있는 설비·컨베이어를 가까운 것끼리 묶는다(반지름 radius m) → [{x, z, n, name}] 왼쪽부터"""
    import math
    out: list[dict] = []
    for q in sorted((q for q in layout["parts"] if q["kind"] != "scenery"), key=lambda q: (q["x"], q["z"])):
        for c in out:
            if math.hypot(c["x"] - q["x"], c["z"] - q["z"]) <= radius:
                c["n"] += 1
                c["x"] += (q["x"] - c["x"]) / c["n"]
                c["z"] += (q["z"] - c["z"]) / c["n"]
                c["groups"].append(q["group"] or q["prefab"])
                break
        else:
            out.append({"x": q["x"], "z": q["z"], "n": 1, "groups": [q["group"] or q["prefab"]]})
    for k, c in enumerate(out, 1):
        top = max(dict.fromkeys(c["groups"]), key=c["groups"].count)      # 가장 많은 구역 이름 — 같으면 먼저 나온 것(실행할 때마다 달라지지 않게)
        c["name"] = f"{CAM_PREFIX}{k:02d} - {top}"[:60].replace('"', "'").replace("<", "(").replace(">", ")").replace("&", "+")
        del c["groups"]
    return out


# 사용자: "아직 다른 설비에 가려져서 선택한 설비가 잘 보이지 않는다 — 카메라를 더 만들거나, 구도를 컨트롤할 수 있게" →
#  ① 네 방향(CAM_OFFSET을 90°씩 돌린 것) 가운데 **높은 설비에 덜 가리는 쪽**을 구역의 기본 카메라로 고른다(`best_view`)
#  (그 뒤: views는 방향 수 — 화면은 8을 보낸다(45°씩, b~h). 배치도에서 카메라 점을 끌면 끄는 쪽에 가장 가까운 저장 카메라로 **그 자리에서** 바뀐다 —
#   사용자: "각도를 옮기는 것뿐인데 새로고침까지 해야 하나?" → 열린 장면의 카메라는 밖에서 못 움직이니, 미리 촘촘히 저장해 두고 전환한다.)
#  ② views=True면 나머지 세 방향과 위에서 본 것도 같이 저장한다(이름 'GXW 03b - …' b·c·d = 90°·180°·270° 돈 것, t = 위) → 화면에서 [보는 방향]으로 바로 바꾼다
#     (Factory IO의 카메라를 밖에서 마음대로 움직일 길은 없다 — 저장된 카메라끼리 바꾸는 것뿐이라 미리 여러 개를 넣어 둔다)
#  ③ radius(구역 크기)를 줄이면 카메라가 많아져 설비에 더 가깝고, dist로 거리를 정한다.
# **설비의 높이·크기는 장면 파일에 없다** — 아래 TALL은 이름으로 어림한 값(미터, 가리는 폭)이다. 맞는지는 화면에서 봐야 안다.
TALL = {"Rack": (7.0, 2.5), "StackerCrane": (7.0, 2.5), "MachiningCenter": (3.0, 2.0), "Platform": (3.0, 1.5), "Column": (3.0, 0.8),
        "PickNPlace": (3.0, 1.2), "Palletizer": (4.0, 2.0), "Elevator": (4.0, 1.5), "Safeguard": (2.2, 1.0), "Switchboard": (2.2, 0.8)}
VIEW_KEYS = ("", "b", "c", "d")          # CAM_OFFSET을 0·90·180·270° 돌린 방향
TOP_OFFSET = (0.0, 13.0, -1.0)           # 't' = 거의 바로 위에서


def view_offset(k: int, dist: float = 1.0, n: int = 4) -> tuple[float, float, float]:
    """CAM_OFFSET을 k × (360/n)° 돌린 것 — n = 한 바퀴를 몇 방향으로 나누는가(4 = 90°씩, 8 = 45°씩)"""
    import math
    x, y, z = CAM_OFFSET
    t = 2 * math.pi * (k % n) / n
    c, sn = math.cos(t), math.sin(t)
    return (round((x * c - z * sn) * dist, 4), y * dist, round((x * sn + z * c) * dist, 4))


def _n_views(views) -> int:
    """views 값 → 방향 수: False·0 = 하나만, True = 4, 숫자 = 그 수(4~12)"""
    if views is True:
        return 4
    try:
        n = int(views or 0)
    except (TypeError, ValueError):
        return 0
    return 0 if n < 2 else max(4, min(12, n))


def view_blocked(layout: dict, cx: float, cz: float, off: tuple[float, float, float]) -> float:
    """보는 점(cx, 1, cz)과 카메라 사이를 높은 설비가 얼마나 가리는가(0 = 안 가림) — 시선이 그 설비의 (어림한) 높이보다 낮게 지나가는 것만 센다"""
    import math
    L2 = off[0] ** 2 + off[2] ** 2
    score = 0.0
    for q in layout["parts"]:
        hw = next((v for k, v in TALL.items() if k in q["prefab"]), None)
        if not hw or not L2:
            continue
        t = ((q["x"] - cx) * off[0] + (q["z"] - cz) * off[2]) / L2
        if not 0.1 < t <= 1.0:                                # 보는 점 바로 곁(그 구역의 설비 자신)과 카메라 뒤는 뺀다
            continue
        d = math.hypot(q["x"] - (cx + off[0] * t), q["z"] - (cz + off[2] * t))
        if d < hw[1] and 1 + off[1] * t < hw[0]:
            score += (hw[0] - (1 + off[1] * t)) * (1 - d / hw[1])
    return score


def best_view(layout: dict, cx: float, cz: float, dist: float = 1.0, n: int = 4) -> int:
    """n 방향 가운데 가장 덜 가리는 것(같으면 원래 방향 먼저)"""
    return min(range(n), key=lambda k: (round(view_blocked(layout, cx, cz, view_offset(k, dist, n)), 3), k))


def add_area_cameras(path: str | Path, radius: float = 5.0, dist: float = 1.0, views=False) -> dict:
    """장면 파일에 구역마다 카메라를 넣는다 → {added, areas, backup, path, cameras}. 전에 넣은 것(이름이 'GXW '로 시작)은 지우고 다시 만든다.
    views=True면 구역마다 다섯 개(기본 + 90°씩 돈 셋 + 위). 그 줄들만 고치고 원본은 백업. 고친 뒤 다시 읽어 기존 카메라·태그가 그대로인지 확인하고, 어긋나면 ValueError(파일은 그대로)."""
    radius, dist = max(1.5, min(12.0, float(radius))), max(0.4, min(2.5, float(dist)))
    import re
    import time as _t
    p = Path(path)
    raw = p.read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    a, b = text.find("<Camera>"), text.find("</Camera>")
    if a < 0 or b < 0:
        raise ValueError("이 장면 파일에는 카메라 칸이 없습니다 — Factory IO에서 카메라 위치를 하나 저장한 뒤 다시 하세요")
    before_scene, before_lay = read_scene(p), read_layout(p)
    clusters = area_clusters(before_lay, radius)
    if not clusters:
        raise ValueError("배치를 알 수 있는 설비가 없어 카메라를 만들지 못했습니다")
    block = text[a:b]
    nl = "\r\n" if "\r\n" in block else "\n"
    block = re.sub(rf'[ \t]*<CameraPosition Name="{re.escape(CAM_PREFIX)}[^"]*" Type="[^"]*">.*?</CameraPosition>{nl}', "", block, flags=re.S)   # 전에 넣은 것
    m = re.search(r'([ \t]*)<CameraPosition Name="', block)
    ind = m.group(1) if m else "    "
    fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")  # noqa: E731
    made: list[tuple[str, dict, tuple[float, float, float]]] = []      # (이름, 구역, 보는 점에서 카메라까지)
    for c in clusters:
        nv = _n_views(views) or 4                              # 방향 여럿이면 그 수로 나눈 것 가운데서, 아니면 네 방향 가운데서 덜 가리는 쪽
        k0 = best_view(before_lay, c["x"], c["z"], dist, nv)
        made.append((c["name"], c, view_offset(k0, dist, nv)))
        if _n_views(views):
            head, tail = c["name"].split(" - ", 1)
            made += [(f"{head}{chr(ord('a') + j)} - {tail}", c, view_offset(k0 + j, dist, nv)) for j in range(1, nv)]
            made.append((f"{head}t - {tail}", c, tuple(v * dist for v in TOP_OFFSET)))
    new = "".join(
        f'{ind}<CameraPosition Name="{name}" Type="OrbitCamera">{nl}{ind}  <Data>{nl}'
        f'{ind}    <CameraPosition X="{fmt(c["x"] + o[0])}" Y="{fmt(1 + o[1])}" Z="{fmt(c["z"] + o[2])}" />{nl}'
        f'{ind}    <PivotPosition X="{fmt(c["x"])}" Y="1" Z="{fmt(c["z"])}" />{nl}{ind}  </Data>{nl}{ind}</CameraPosition>{nl}' for name, c, o in made)
    cur = re.search(r'[ \t]*<CameraPosition Name="Current"', block)
    at = cur.start() if cur else len(block.rstrip(" \t"))
    block = block[:at] + new + block[at:]
    data = (b"\xef\xbb\xbf" if bom else b"") + (text[:a] + block + text[b:]).encode("utf-8")
    tmp = p.with_name(p.name + ".camtmp")
    tmp.write_bytes(data)
    try:
        after_scene, after_lay = read_scene(tmp), read_layout(tmp)
        strip = lambda sc: {t: [(x["addr"], x["key"]) for x in sc["tags"][t]] for t in TABLES}  # noqa: E731
        old_cams = [c for c in before_lay["cameras"] if not c["name"].startswith(CAM_PREFIX)]
        if strip(after_scene) != strip(before_scene) or len(after_lay["parts"]) != len(before_lay["parts"]):
            raise ValueError("고친 파일에서 예전 내용이 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        if after_lay["cameras"][:len(old_cams)] != old_cams or len(after_lay["cameras"]) != len(old_cams) + len(made):
            raise ValueError("고친 파일의 카메라 목록이 예상과 달라 저장하지 않았습니다 (원본은 그대로입니다)")
        backup = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
        backup.write_bytes(raw)
        tmp.replace(p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"added": len(made), "areas": len(clusters), "backup": str(backup), "path": str(p), "cameras": [m[0] for m in made]}


# ---------------------------------------------------------------- 내가 고른 자리에 카메라 넣기
# 사용자: "배치도에서 우클릭해서 카메라 추가 생성 하게 못하나?" — 구역으로 묶은 카메라가 마음에 안 드는 자리에 직접 넣는다.
# 이름은 'MY NN - 글'(방향 여럿이면 'MY NNb'·'c'·'d'·'t'도). 'GXW '가 아니라서 [구역마다 카메라 만들기]를 다시 눌러도 지워지지 않는다.
# 넣는 자리는 Current 바로 앞(맨 뒤) — 다른 카메라의 번호는 안 바뀐다. 지우면 그 뒤 카메라의 번호가 당겨진다(어차피 장면을 다시 열어야 한다).
MY_PREFIX = "MY "


def _camera_edit(path: str | Path, change) -> dict:
    """<Camera> 칸만 고친다: change(block, nl, ind) → 새 block. 백업을 남기고, 다시 읽어 태그·설비가 그대로인지 확인(어긋나면 ValueError, 파일은 그대로)."""
    import time as _t
    p = Path(path)
    raw = p.read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    a, b = text.find("<Camera>"), text.find("</Camera>")
    if a < 0 or b < 0:
        raise ValueError("이 장면 파일에는 카메라 칸이 없습니다 — Factory IO에서 카메라 위치를 하나 저장한 뒤 다시 하세요")
    import re
    block = text[a:b]
    nl = "\r\n" if "\r\n" in block else "\n"
    m = re.search(r'([ \t]*)<CameraPosition Name="', block)
    block = change(block, nl, m.group(1) if m else "    ")
    before_scene, before_lay = read_scene(p), read_layout(p)
    tmp = p.with_name(p.name + ".camtmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if bom else b"") + (text[:a] + block + text[b:]).encode("utf-8"))
    try:
        after_scene, after_lay = read_scene(tmp), read_layout(tmp)
        strip = lambda sc: {t: [(x["addr"], x["key"]) for x in sc["tags"][t]] for t in TABLES}  # noqa: E731
        if strip(after_scene) != strip(before_scene) or len(after_lay["parts"]) != len(before_lay["parts"]):
            raise ValueError("고친 파일에서 예전 내용이 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        recent = sorted((b for b in p.parent.glob(p.name + ".bak-*") if _t.time() - b.stat().st_mtime < 600), key=lambda b: b.stat().st_mtime)
        if recent:                                            # 카메라를 여러 번 고칠 때마다 백업이 쌓이지 않게: 10분 안에 만든 백업이 있으면 그것으로 충분하다
            backup = recent[-1]
        else:
            backup = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
            backup.write_bytes(raw)
        tmp.replace(p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"backup": str(backup), "path": str(p), "before": before_lay["cameras"], "after": after_lay["cameras"]}


# ---------------------------------------------------------------- 설비를 장면에 넣기: Emitter (사용자: "pallete emitter가 없어서 진행을 못하면 ai가 직접 적절한 곳에 생성해서")
# 장면 파일의 Emitter 한 대(사용자 장면에서 확인):
#   <Object Locked GroupKey><Proxy PrefabName="Emitter" Key=GUID><Position X Y Z/>(1/8 m)<Rotation/>…</Proxy><ComponentIO Index="116" …/>(파일에서 겹치지 않는 번호)
#   <OperatingMode …><GroupIO …><BinaryOutput Name Address="41"(겹치지 않는 번호) Key=GUID …/></GroupIO></OperatingMode>
#   <Emitter MinTimeToEmit MaxTimeToEmit UpTo RandomPartPosition RandomPartOrientation><Bases None="True"/><Parts RawMaterialMetal="True"/></Emitter></Object>
# 새로 짓지 않고 **있는 Emitter를 복제**해 열쇠·번호·자리·내는 것만 바꾼다. 그리고 그 태그를 Modbus 서버의 빈 코일에 잇는다.
# **확인 전**: 받침의 이름(Pallet · SquarePallet · StackableBox — 부품 이름이 RawMaterialMetal 꼴이라 그렇게 어림) · 부품 없음(Parts None) · Factory IO가 복제한 설비를 받아 주는지.
#   → 먼저 사본 장면(out=)에 넣어 Factory IO에서 열어 보게 한다.
BASES = ("Pallet", "SquarePallet", "StackableBox", "None")


def _wire_key(text: str, prefix: str, count_attr: str, key: str) -> tuple[str, int]:
    """<ModbusTCPServer> 칸에 열쇠 하나를 잇는다(빈 칸 → 없으면 개수를 늘려 새 칸) → (고친 글, 칸 번호)"""
    import re
    a, b = text.find("<ModbusTCPServer>"), text.find("</ModbusTCPServer>")
    if a < 0 or b < 0:
        raise ValueError("이 장면 파일에는 Modbus TCP/IP Server 드라이버 칸이 없습니다 — Factory IO에서 드라이버를 한 번 고르고 저장한 뒤 다시 하세요")
    block = text[a:b]
    nl = "\r\n" if "\r\n" in block else "\n"
    free = re.search(rf'<{prefix}(\d+) PointIOKey="{NO_KEY}" />', block)
    if free:
        slot = int(free.group(1))
        block = block.replace(free.group(0), f'<{prefix}{slot} PointIOKey="{key}" />', 1)
    else:
        cnt = re.search(r"<PointIOCount\b[^>]*/>", block)
        cm = cnt and re.search(rf'{count_attr}="(\d+)"', cnt.group(0))
        ind = re.search(r"([ \t]*)<Properties", block)
        if not cm or not ind:
            raise ValueError("이 장면 파일의 드라이버 칸이 예상한 모양이 아니라 고치지 않았습니다")
        slot = int(cm.group(1))
        if re.search(rf"<{prefix}{slot} ", block):
            raise ValueError(f"{prefix}{slot} 칸이 개수와 맞지 않아 고치지 않았습니다")
        block = block.replace(cnt.group(0), cnt.group(0).replace(cm.group(0), f'{count_attr}="{slot + 1}"', 1), 1)
        at = block.rfind(ind.group(1) + "<Properties")
        block = block[:at] + f'{ind.group(1)}<{prefix}{slot} PointIOKey="{key}" />{nl}' + block[at:]
    return text[:a] + block + text[b:], slot


# ---------------------------------------------------------------- 장면에 있지만 드라이버에 안 이어진 태그 잇기
# 2026-11-24 test 장면: 푸셔 둘의 출력·2m 컨베이어·비전 센서 0이 Modbus 칸에 없어 래더가 쓸 수 없었고, 태그에 고장(OpenCircuit·ShortCircuit)·강제 값이 켜져 있었다.
# 이은 뒤 Factory IO를 다시 열자 푸셔가 신호대로 움직였다(Front/Back Limit로 확인).
_TAG_RE = r'<(Binary|Int|Float)(Input|Output) Name="([^"]*)"[^>]*?Key="([0-9a-fA-F-]{36})"[^>]*/>'
_TAG_PREFIX = {("Binary", "Input"): "BitInput", ("Binary", "Output"): "BitOutput", ("Int", "Input"): "NumericInput", ("Float", "Input"): "NumericInput",
               ("Int", "Output"): "NumericOutput", ("Float", "Output"): "NumericOutput"}
_PREFIX_TABLE = {"BitInput": "inputs", "BitOutput": "outputs", "NumericInput": "input_registers", "NumericOutput": "holding_registers"}
_FAULTS = ("OpenCircuit", "ShortCircuit", "UseForcedValue")


def _scene_text(path: str | Path) -> tuple[bytes, bool, str]:
    raw = Path(path).read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    return raw, bom, (raw[3:].decode("utf-8") if bom else raw.decode("utf-8"))


def unwired_tags(path: str | Path) -> dict:
    """→ {unwired[{name, table}](설비의 태그인데 Modbus 서버 칸에 없는 것), faults[{name, what}](고장·강제 값이 켜진 태그)}"""
    import re
    _raw, _bom, text = _scene_text(path)
    a, b = text.find("<ModbusTCPServer>"), text.find("</ModbusTCPServer>")
    block = text[a:b] if a >= 0 and b >= 0 else ""
    un, faults = [], []
    for m in re.finditer(_TAG_RE, text):
        kind, io, name, key = m.groups()
        if f'PointIOKey="{key}"' not in block:
            un.append({"name": name, "table": _PREFIX_TABLE[_TAG_PREFIX[(kind, io)]]})
        bad = [f for f in _FAULTS if f'{f}="True"' in m.group(0)]
        if bad:
            faults.append({"name": name, "what": bad})
    return {"unwired": un, "faults": faults}


def wire_tags(path: str | Path, names: list | None = None, unfault: bool = True) -> dict:
    """names의 태그(없으면 안 이어진 것 모두)를 Modbus 서버 칸에 잇고, unfault면 모든 태그의 고장·강제 값을 끈다(백업 · 다시 읽어 확인)
    → {added[{name, table, addr, device}], unfaulted, backup}"""
    import re
    import time as _t
    p = Path(path)
    raw, bom, text = _scene_text(p)
    before = read_scene(p)
    want = None if names is None else {str(n) for n in names}
    added = []
    for m in list(re.finditer(_TAG_RE, text)):
        kind, io, name, key = m.groups()
        if (want is not None and name not in want) or f'PointIOKey="{key}"' in text:
            continue
        prefix = _TAG_PREFIX[(kind, io)]
        text, _slot = _wire_key(text, prefix, prefix + "Count", key)
        added.append({"name": name, "key": key, "table": _PREFIX_TABLE[prefix]})
    if want is not None:
        missing = want - {x["name"] for x in added} - {x["name"] for t in TABLES for x in before["tags"][t]}
        if missing:
            raise ValueError("이 장면에 없는 태그: " + ", ".join(sorted(missing)))
    n_fault = 0
    if unfault:
        def fix(m):
            nonlocal n_fault
            s = m.group(0)
            s2 = s
            for f in _FAULTS:
                s2 = s2.replace(f'{f}="True"', f'{f}="False"')
            n_fault += s2 != s
            return s2
        text = re.sub(_TAG_RE, fix, text)
    if not added and not n_fault:
        return {"added": [], "unfaulted": 0, "backup": ""}
    tmp = p.with_name(p.name + ".wiretmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    try:
        after = read_scene(tmp)
        strip = lambda sc: {t: {(x["addr"], x["key"]) for x in sc["tags"][t]} for t in TABLES}  # noqa: E731
        old, new = strip(before), strip(after)
        if any(not old[t] <= new[t] for t in TABLES):
            raise ValueError("고친 파일에서 예전 태그가 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        by_key = {x["key"]: x for t in TABLES for x in after["tags"][t]}
        for x in added:
            if x["key"] not in by_key:
                raise ValueError(f"고친 파일을 다시 읽었을 때 '{x['name']}'가 이어지지 않아 저장하지 않았습니다")
            x["addr"], x["device"] = by_key[x["key"]]["addr"], by_key[x["key"]]["device"]
        backup = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
        backup.write_bytes(raw)
        tmp.replace(p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"added": [{k: x[k] for k in ("name", "table", "addr", "device")} for x in added], "unfaulted": n_fault, "backup": str(backup)}


def pallet_spot(layout: dict) -> dict | None:
    """팔레트 Emitter가 있어야 할 자리를 **구조로 추론**한다 → {x, z, part, name, chain[이름], loader, why} 또는 None(팔레트 줄이 없다).
    (사용자: "상식적으로 pallette roller가 있으면 pallette emitter가 어딘가에 있어야 하고, 그 pallete는 아이템을 적재해야 하고 흐름상 어디에 있어야 하는지 추론할 수 있는 거 아니냐")
    · 롤러 컨베이어 · 엘리베이터 · 로딩 컨베이어 = **팔레트가 타는 줄**(맨 부품은 롤러 사이로 빠진다 — 실제로 확인한 것). 벨트 컨베이어 = 맨 아이템의 줄.
    · 팔레트 줄의 **맨 앞**(자기 뒤쪽 = Forward 반대쪽에 다른 팔레트 설비가 없는 롤러) = 팔레트가 들어오는 곳 → 그 롤러 위(들어오는 끝에서 0.6 m 안쪽)가 Emitter 자리.
    · 그 곁의 집게·팔레타이저 = 아이템을 팔레트에 싣는 곳 — 팔레트는 아이템보다 먼저 거기 와 있어야 한다.
    이름에 '팔레트'가 없어도 된다(있으면 같은 길이의 줄 가운데서 고르는 데만 쓴다)."""
    import math
    import re
    parts = layout.get("parts") or []
    carry = [p for p in parts if re.search(r"Roller|Loading|Elevator", p.get("prefab") or "") and not re.search(r"RollerStop", p.get("prefab") or "")]
    rollers = [p for p in carry if p.get("kind") == "conveyor" and (p.get("len") or 0) > 0]
    if not rollers:
        return None
    named = re.compile(r"pallet|팔레트", re.I)

    def ahead(p, q):                                          # q가 p의 앞쪽(Forward 쪽)에 이어져 있는가
        dx, dz = q["x"] - p["x"], q["z"] - p["z"]
        along = dx * p["fx"] + dz * p["fz"]
        return 0.4 < along <= 3.2 and abs(dx * p["fz"] - dz * p["fx"]) <= 1.0

    def chain(p):                                             # p에서 앞으로 이어지는 팔레트 설비들
        out, cur, seen = [p], p, {p["i"]}
        while True:
            nxt = [q for q in carry if q["i"] not in seen and ahead({**cur, "fx": p["fx"], "fz": p["fz"]} if not cur.get("len") else cur, q)]
            if not nxt:
                return out
            cur = min(nxt, key=lambda q: math.hypot(q["x"] - cur["x"], q["z"] - cur["z"]))
            seen.add(cur["i"])
            out.append(cur)

    heads = [p for p in rollers if not any(q is not p and ahead(q if q.get("len") else {**q, "fx": p["fx"], "fz": p["fz"]}, p) for q in carry)]
    if not heads:
        heads = rollers
    loaders = [p for p in parts if re.search(r"PickNPlace|Palletizer", p.get("prefab") or "")]
    near_loader = lambda p: min((math.hypot(q["x"] - p["x"], q["z"] - p["z"]) for q in loaders), default=99)      # noqa: E731
    head = max(heads, key=lambda p: (len(chain(p)), any(named.search(t.get("name") or "") for t in p["tags"]), -near_loader(p)))
    ch = chain(head)
    back = max(0.0, head["len"] / 2 - 0.6)
    nm = lambda p: (p["tags"][0]["name"] if p["tags"] else p["prefab"])      # noqa: E731
    loader = min(loaders, key=lambda q: math.hypot(q["x"] - head["x"], q["z"] - head["z"])) if loaders and near_loader(head) <= 3.0 else None
    why = (f"롤러 컨베이어·엘리베이터는 팔레트가 타는 줄입니다(맨 부품은 롤러 사이로 빠집니다). 이 줄({' → '.join(nm(p) for p in ch[:6])}{' …' if len(ch) > 6 else ''})의 맨 앞은 "
           f"'{nm(head)}'이고 그 뒤쪽에는 팔레트를 보내 주는 설비가 없으므로, 팔레트는 여기서 나와야 합니다."
           + (f" 곁의 '{nm(loader)}'이 아이템을 팔레트에 싣는 곳이라, 팔레트가 아이템보다 먼저 와 있어야 합니다." if loader else ""))
    return {"x": round(head["x"] - head["fx"] * back, 3), "z": round(head["z"] - head["fz"] * back, 3), "part": head["i"], "name": nm(head),
            "chain": [nm(p) for p in ch], "loader": nm(loader) if loader else "", "why": why}


def add_emitter(path: str | Path, x: float, z: float, name: str = "팔레트 투입 (Emit)", base: str = "Pallet", parts: list | None = None,
                out: str | Path | None = None, every: float = 60.0) -> dict:
    """(x, z)(미터)에 Emitter를 넣는다 — 장면에 있는 Emitter를 복제해 → {name, addr, device, x, z, base, backup, path}.
    out을 주면 원본은 그대로 두고 그 파일에 쓴다(사본으로 먼저 시험). 고친 뒤 다시 읽어 예전 태그·설비가 그대로이고 새 태그가 이어졌는지 확인(어긋나면 ValueError, 파일은 그대로)."""
    if base not in BASES:
        raise ValueError(f"받침은 {', '.join(BASES)} 가운데 하나")
    lay0 = read_layout(path)
    em0 = next((q for q in lay0["parts"] if q["prefab"] == "Emitter"), None)
    if not em0:
        raise ValueError("이 장면에는 본뜰 Emitter가 하나도 없어 만들지 못했습니다 — Factory IO에서 Emitter를 하나 놓고 저장한 뒤 다시 하세요")
    cs0 = [q for q in lay0["parts"] if q["kind"] == "conveyor"]
    g0 = lambda px, pz: min(cs0, key=lambda q: (q["x"] - px) ** 2 + (q["z"] - pz) ** 2)["y"] if cs0 else 0.0      # noqa: E731
    # 팔레트는 그 자리 컨베이어(롤러)의 방향으로 길게 나와야 한다 — 본뜬 Emitter의 방향 그대로 두면 옆으로 나와 롤러의 옆 틀에 걸려 움직이지 않는다
    # (이 PC에서 확인: 롤러를 3초 돌려도 팔레트가 그대로였다). 가장 가까운 컨베이어의 Forward에 맞춰 돌린다.
    c0 = min(cs0, key=lambda q: (q["x"] - float(x)) ** 2 + (q["z"] - float(z)) ** 2) if cs0 else None
    turn = math.degrees(math.atan2(c0["fx"], c0["fz"]) - math.atan2(em0["fx"], em0["fz"])) if c0 else 0.0
    r0 = add_parts(path, [{"prefab": "Emitter", "x": float(x), "z": float(z), "y": em0["y"] + (g0(float(x), float(z)) - g0(em0["x"], em0["z"])), "name": name, "turn": round(turn, 2),
                           "emitter": {"base": base, "parts": parts or ["None"], "every": every}}], out=out)
    t0 = r0["added"][0]["tags"][0]
    return {"name": name, "addr": t0["addr"], "device": t0["device"], "x": float(x), "z": float(z), "base": base, "backup": r0["backup"], "path": r0["path"]}


def _yaw(q, deg):
    """쿼터니언 q(x, y, z, w)를 세로축(Y)으로 deg° 더 돌린 것 — Factory IO(Unity)의 좌표: Forward (0,0,1)을 Y로 θ 돌리면 (sin θ, 0, cos θ)"""
    import math
    h = math.radians(deg) / 2
    ax, ay, az, aw = 0.0, math.sin(h), 0.0, math.cos(h)
    bx, by, bz, bw = q
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def add_parts(path: str | Path, items: list, out: str | Path | None = None) -> dict:
    """설비 여러 대를 한 번에 장면에 넣는다 — 저마다 **장면에 있는 같은 종류(prefab)의 설비를 복제**해 자리·방향·열쇠·번호·이름만 바꾼다 → {added[{prefab, names, tags[{table, addr, device, name}], x, z}], backup, path}.
    items = [{prefab, x, z(미터), y(높이 m — 없으면 본뜬 것 그대로), turn(본뜬 것에서 세로축으로 더 돌릴 각도°), name(첫 태그 이름), like(본뜰 설비의 Proxy Key — 없으면 그 종류의 첫 것),
              emitter{base, parts, every}(Emitter일 때)}].
    2진 태그(BinaryInput·BinaryOutput)는 Modbus 서버의 빈 코일·입력에 잇는다. 다시 읽어 예전 태그가 그대로이고 설비 수가 맞는지 확인(어긋나면 ValueError, 파일은 그대로). out을 주면 원본은 그대로 두고 그 파일에 쓴다."""
    import math
    import re
    import time as _t
    import uuid
    from xml.sax.saxutils import quoteattr
    p = Path(path)
    raw = p.read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    before_scene, before_lay = read_scene(p), read_layout(p)
    blocks = list(re.finditer(r"[ \t]*<Object\b[^>]*>.*?</Object>(\r?\n)?", text, flags=re.S))
    fmt = lambda v: f"{v:.4f}".rstrip("0").rstrip(".")  # noqa: E731
    nxt = {"idx": max([int(v) for v in re.findall(r'<ComponentIO Index="(\d+)"', text)] or [99])}
    for kind in ("BinaryInput", "BinaryOutput", "IntInput", "IntOutput", "FloatInput", "FloatOutput"):
        nxt[kind] = max([int(v) for v in re.findall(rf'<{kind}\b[^>]*\bAddress="(\d+)"', text)] or [-1])
    new_blocks, wires, added = [], [], []
    for it in items:
        prefab = str(it.get("prefab") or "")
        cands = [m for m in blocks if f'PrefabName="{prefab}"' in m.group(0)]
        if it.get("like"):
            cands = [m for m in cands if f'Key="{it["like"]}"' in m.group(0)] or cands
        if not cands:
            raise ValueError(f"이 장면에는 본뜰 {prefab}가 하나도 없어 만들지 못했습니다 — Factory IO에서 하나 놓고 저장한 뒤 다시 하세요")
        new = cands[0].group(0)
        if not new.endswith("\n"):
            new += nl
        pos = re.search(r'<Position X="([^"]+)" Y="([^"]+)" Z="([^"]+)" />', new)
        if not pos:
            raise ValueError(f"이 장면의 {prefab}가 예상한 모양이 아니라 만들지 않았습니다")
        # **자리는 정수여야 한다**(1/8 m 칸): 소수(Z="121.8")가 든 장면은 Factory IO가 못 연다 — Open Failed · NullReferenceException at EditContext.Deserialize
        # (이 PC의 Factory IO 2.5.10에서 확인: 같은 설비를 Z="122"로 두면 열리고 Z="121.8"이면 실패. 드라이버 잇기·ComponentIO 번호·태그 Address·끼워 넣는 자리는 원인이 아니었다.)
        y8 = round(float(it["y"]) * 8) if it.get("y") is not None else round(float(pos.group(2)))
        new = new.replace(pos.group(0), f'<Position X="{round(float(it["x"]) * 8)}" Y="{y8}" Z="{round(float(it["z"]) * 8)}" />', 1)
        new = re.sub(rf'(<Proxy PrefabName="{re.escape(prefab)}" Key=")[^"]+(")', rf"\g<1>{uuid.uuid4()}\g<2>", new, count=1)
        turn = float(it.get("turn") or 0)
        if abs(turn) > 0.01:                                  # 방향: 쿼터니언과 Forward·Right를 같이 돌린다
            rot = re.search(r'<Rotation X="([^"]+)" Y="([^"]+)" Z="([^"]+)" W="([^"]+)" />', new)
            if rot:
                q = _yaw(tuple(float(v) for v in rot.groups()), turn)
                new = new.replace(rot.group(0), '<Rotation X="{}" Y="{}" Z="{}" W="{}" />'.format(*[fmt(round(v, 7)) for v in q]), 1)
            c, sn = math.cos(math.radians(turn)), math.sin(math.radians(turn))
            for tag in ("Forward", "Right", "Up"):
                v = re.search(rf'<{tag} X="([^"]+)" Y="([^"]+)" Z="([^"]+)" />', new)
                if v:
                    vx, vy, vz = (float(g) for g in v.groups())
                    new = new.replace(v.group(0), f'<{tag} X="{fmt(round(vx * c + vz * sn, 6))}" Y="{fmt(vy)}" Z="{fmt(round(-vx * sn + vz * c, 6))}" />', 1)
        if re.search(r'<ComponentIO Index="\d+"', new):
            # ComponentIO Index는 **설비 종류(prefab)마다 따로** 1, 2, 3 … (Twin-Cell 장면: StopBlade 2·4, Emitter 1~9, 태그 없는 Aligner는 -1).
            # 파일 전체의 가장 큰 번호 다음(77)을 준 멈춤 날은 Factory IO에서 출력 신호를 따르지 않았다(늘 올라와 막음) → 같은 종류의 가장 큰 번호 다음.
            key = "idx:" + prefab
            if key not in nxt:
                same = [int(v) for v in re.findall(rf'<Proxy PrefabName="{re.escape(prefab)}".*?</Proxy>\s*<ComponentIO Index="(-?\d+)"', text, flags=re.S)]
                nxt[key] = max([v for v in same if v >= 0] or [0])
            nxt[key] += 1
            new = re.sub(r'(<ComponentIO Index=")\d+(")', rf"\g<1>{nxt[key]}\g<2>", new, count=1)
        tags, n = [], 0

        def retag(m):
            nonlocal n
            kind, attrs = m.group(1), m.group(2)
            key = str(uuid.uuid4())
            nm = re.search(r'Name="([^"]*)"', attrs)
            name = (str(it.get("name")) if n == 0 and it.get("name") else ((it.get("name") + " · " if it.get("name") else "") + (nm.group(1) if nm else kind)))[:60]
            n += 1
            attrs = re.sub(r'Name="[^"]*"', lambda _m: "Name=" + quoteattr(name), attrs, count=1)
            attrs = re.sub(r'Key="[^"]+"', f'Key="{key}"', attrs, count=1)
            if re.search(r'\bAddress="\d+"', attrs):
                nxt[kind] = nxt.get(kind, -1) + 1
                attrs = re.sub(r'\bAddress="\d+"', f'Address="{nxt[kind]}"', attrs, count=1)
            tags.append((kind, key, name))
            return f"<{kind}{attrs}"

        new = re.sub(r"<((?:Binary|Int|Float)(?:Input|Output))(\s[^>]*\bKey=\"[^\"]+\"[^>]*)", retag, new)
        em = it.get("emitter")
        if em and prefab == "Emitter":
            base = str(em.get("base") or "Pallet")
            if base not in BASES:
                raise ValueError(f"받침은 {', '.join(BASES)} 가운데 하나")
            every = fmt(float(em.get("every") or 60))
            new = re.sub(r'(<Emitter) MinTimeToEmit="[^"]*" MaxTimeToEmit="[^"]*" UpTo="[^"]*"', rf'\g<1> MinTimeToEmit="{every}" MaxTimeToEmit="{every}" UpTo="0"', new, count=1)
            new = re.sub(r"<Bases\b[^>]*/>", f'<Bases {base}="True" />', new, count=1)
            new = re.sub(r"<Parts\b[^>]*/>", "<Parts " + " ".join(f'{q}="True"' for q in (em.get("parts") or ["None"])) + " />", new, count=1)
        new_blocks.append((blocks[-1].end(), new))            # 마지막 설비 뒤에 — ComponentIO Index가 파일 순서대로 늘어나야 Factory IO가 읽는다(아래 주석)
        wires.append(tags)
        added.append({"prefab": prefab, "x": float(it["x"]), "z": float(it["z"]), "tags": [], "names": [t[2] for t in tags]})
    # **새 설비는 맨 끝에, 넣는 차례대로**: Factory IO의 장면 파일은 ComponentIO Index가 파일 순서대로 늘어난다(100, 101, 102 …).
    # 처음 판은 본뜬 설비 바로 뒤에 끼워 넣어 Index 170이 116과 117 사이에 왔고, Factory IO가 그 자리에서 읽기를 멈췄다
    # (Open Failed · EditContext.Deserialize의 NullReferenceException — 사용자 장면이 그 설비까지만 열렸다. 백업으로 되돌림).
    at = blocks[-1].end()
    head = text[:at]
    text2 = head + ("" if head.endswith("\n") else nl) + "".join(new for _at, new in new_blocks) + text[at:]
    new_keys = {}
    for k, tags in enumerate(wires):
        for kind, key, name in tags:
            if kind not in ("BinaryInput", "BinaryOutput"):
                continue                                      # 숫자 태그는 잇지 않는다(필요하면 Factory IO에서)
            prefix, table = ("BitInput", "inputs") if kind == "BinaryInput" else ("BitOutput", "outputs")
            text2, slot = _wire_key(text2, prefix, prefix + "Count", key)
            new_keys[key] = (table, slot)
            added[k]["tags"].append({"table": table, "addr": slot, "device": suggest_device(table, slot), "name": name})
    target = Path(out) if out else p
    tmp = target.with_name(target.name + ".addtmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text2.encode("utf-8"))
    backup = ""
    try:
        after_scene, after_lay = read_scene(tmp), read_layout(tmp)
        strip = lambda sc: {t: [(q["addr"], q["key"]) for q in sc["tags"][t] if q["key"] not in new_keys] for t in TABLES}  # noqa: E731
        if strip(after_scene) != strip(before_scene):
            raise ValueError("고친 파일에서 예전 태그가 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        got = {q["key"]: (t, q["addr"]) for t in TABLES for q in after_scene["tags"][t]}
        if any(got.get(k) != v for k, v in new_keys.items()) or len(after_lay["parts"]) != len(before_lay["parts"]) + len(items):
            raise ValueError("고친 파일에서 새 태그·설비가 예상과 달라 저장하지 않았습니다 (원본은 그대로입니다)")
        if not out:
            b = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
            b.write_bytes(raw)
            backup = str(b)
        tmp.replace(target)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"added": added, "backup": backup, "path": str(target)}


TOP_PREFIX = "TOP "                    # 설비 바로 위에서 내려다보는 카메라(설비를 누르면 곧바로 그 구도로) — 목록·배치도에는 안 그린다
# 보는 점에서 카메라까지: 거의 바로 위(살짝 비껴야 위·아래가 정해진다). 처음엔 7 m였다 — 사용자가 원하는 구도의 화면을 보냈다
# ("아이템 누르면 이 정도 높이 각에서 따라가게": 가로로 20 m쯤, 컨베이어 다섯 대와 곁의 설비가 한눈에 들어오는 정면 위) → 10 m.
TOP_VIEW = (0.0, 10.0, -0.4)
FLOW_STEP = 2.0                        # 흐름 카메라의 간격(m)
FLOW_NEAR = 1.6                        # 설비에서 이만큼 안의 격자점에만
TOP_MAX = 110                          # 설비 위 + 흐름 카메라는 이만큼까지(Factory IO가 카메라 수백 대를 받아 주는지 모른다)


def add_top_cameras(path: str | Path, radius: float = 2.0, height: float = 1.0, segments: list | None = None) -> dict:
    """설비(태그가 있는 것·컨베이어)마다 바로 위에서 내려다보는 카메라를 넣는다 → {added, cameras, backup, path}.
    segments = [{name, x, z, span}] — **아이템이 지나는 구간**(지난 센서 → 다음 센서)마다 그 구간 전체가 화면에 들어오는 카메라(`TOP S줄-번호 - …`):
    가운데 = 두 센서의 가운데, 높이 = 구간 길이에 맞춰(짧으면 기본 높이). 아이템을 누르면 그 아이템이 있는 구간의 카메라로 간다 — 아이템이 화면 밖에 있지 않게
    (사용자: "아이템 눌렀을 때 카메라 각도가 아이템을 볼 수가 없잖아").
    radius(m) 안의 설비는 한 카메라로 묶는다(카메라 수를 줄이려고). 전에 넣은 'TOP ' 카메라는 지우고 다시 만든다. Factory IO는 장면을 다시 열어야 본다."""
    import re
    lay = read_layout(path)
    clusters = area_clusters(lay, max(0.5, min(4.0, float(radius))))
    if not clusters:
        raise ValueError("배치를 알 수 있는 설비가 없어 카메라를 만들지 못했습니다")
    fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")  # noqa: E731
    h = max(0.4, min(3.0, float(height)))
    names = [f"{TOP_PREFIX}{k:03d} - {c['name'].split(' - ', 1)[-1]}"[:60] for k, c in enumerate(clusters, 1)]
    clusters = [{**c, "h": h} for c in clusters]
    # 흐름 카메라(TOP F…): 컨베이어를 따라 FLOW_STEP m마다 하나 — 화면을 끌거나 WASD로 옮길 때 한 칸이 화면의 1/10쯤이라 이어서 움직이는 것처럼 보인다
    # (사용자: "카메라 좀 설비랑 흐름 맞춰서 좀 더 많이 깔아라 … 마우스로 더 자연스럽게"). 이미 카메라가 있는 자리(FLOW_STEP의 0.7배 안)는 건너뛰고 TOP_MAX대까지.
    import math
    pts = [(c["x"], c["z"]) for c in clusters]
    k = 0
    eq = [(p["x"], p["z"]) for p in lay.get("parts") or [] if p.get("tags") or p.get("kind") == "conveyor"]
    if eq:                                                    # 설비 둘레 FLOW_NEAR m 안을 FLOW_STEP 격자로 채운다(컨베이어만 따라가면 몇 대 안 늘었다)
        x0, x1 = min(a for a, _ in eq), max(a for a, _ in eq)
        z0, z1 = min(b for _, b in eq), max(b for _, b in eq)
        nx, nz = int((x1 - x0) / FLOW_STEP) + 1, int((z1 - z0) / FLOW_STEP) + 1
        for ix in range(nx + 1):
            for iz in range(nz + 1):
                x, z = x0 + ix * FLOW_STEP, z0 + iz * FLOW_STEP
                if len(clusters) >= TOP_MAX or not any(math.hypot(x - a, z - b) <= FLOW_NEAR for a, b in eq):
                    continue
                if any(math.hypot(x - a, z - b) < FLOW_STEP * 0.6 for a, b in pts):
                    continue
                k += 1
                pts.append((x, z))
                names.append(f"{TOP_PREFIX}F{k:03d}")
                clusters.append({"x": round(x, 2), "z": round(z, 2), "h": h})
    for sg in segments or []:                                 # 구간 카메라: 구간이 길면 그만큼 높이(세로로 9 m쯤 보이는 것이 기본 높이)
        nm = f"{TOP_PREFIX}{sg['name']}"[:60].replace('"', "'").replace("<", "(").replace(">", ")").replace("&", "+")
        if nm in names:
            continue
        names.append(nm)
        clusters.append({"x": float(sg["x"]), "z": float(sg["z"]), "h": max(h, min(4.0, (float(sg.get("span") or 0) + 4.0) / 9.0))})

    def change(block, nl, ind):
        block = re.sub(rf'[ \t]*<CameraPosition Name="{re.escape(TOP_PREFIX)}[^"]*" Type="[^"]*">.*?</CameraPosition>{nl}', "", block, flags=re.S)
        new = "".join(
            f'{ind}<CameraPosition Name="{name}" Type="OrbitCamera">{nl}{ind}  <Data>{nl}'
            f'{ind}    <CameraPosition X="{fmt(c["x"] + TOP_VIEW[0] * c["h"])}" Y="{fmt(1 + TOP_VIEW[1] * c["h"])}" Z="{fmt(c["z"] + TOP_VIEW[2] * c["h"])}" />{nl}'
            f'{ind}    <PivotPosition X="{fmt(c["x"])}" Y="1" Z="{fmt(c["z"])}" />{nl}{ind}  </Data>{nl}{ind}</CameraPosition>{nl}' for name, c in zip(names, clusters))
        cur = re.search(r'[ \t]*<CameraPosition Name="Current"', block)
        at = cur.start() if cur else len(block.rstrip(" \t"))
        return block[:at] + new + block[at:]

    r = _camera_edit(path, change)
    got = [c["name"] for c in r["after"] if c["name"].startswith(TOP_PREFIX)]
    if got != names:
        raise ValueError("고친 파일의 카메라 목록이 예상과 다릅니다 — 백업 파일로 되돌리세요: " + r["backup"])
    return {"added": len(names), "cameras": names, "backup": r["backup"], "path": r["path"]}


def add_camera(path: str | Path, x: float, z: float, label: str = "", dist: float = 1.0, views=False) -> dict:
    """(x, z)(미터)를 보는 카메라를 넣는다 → {added, cameras, backup, path}. 방향은 best_view(덜 가리는 쪽), views면 다섯 개."""
    import re
    x, z, dist = float(x), float(z), max(0.4, min(2.5, float(dist)))
    lay = read_layout(path)
    used = [int(m.group(1)) for c in lay["cameras"] if (m := re.match(rf"{re.escape(MY_PREFIX)}(\d+)", c["name"]))]
    head = f"{MY_PREFIX}{max(used, default=0) + 1:02d}"
    label = re.sub(r"\s+", " ", str(label or "")).strip()[:40].replace('"', "'").replace("<", "(").replace(">", ")").replace("&", "+") or "camera"
    nv = _n_views(views) or 4
    k0 = best_view(lay, x, z, dist, nv)
    made = [(f"{head} - {label}", view_offset(k0, dist, nv))]
    if _n_views(views):
        made += [(f"{head}{chr(ord('a') + j)} - {label}", view_offset(k0 + j, dist, nv)) for j in range(1, nv)]
        made.append((f"{head}t - {label}", tuple(v * dist for v in TOP_OFFSET)))
    fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")  # noqa: E731

    def change(block, nl, ind):
        new = "".join(
            f'{ind}<CameraPosition Name="{name}" Type="OrbitCamera">{nl}{ind}  <Data>{nl}'
            f'{ind}    <CameraPosition X="{fmt(x + o[0])}" Y="{fmt(1 + o[1])}" Z="{fmt(z + o[2])}" />{nl}'
            f'{ind}    <PivotPosition X="{fmt(x)}" Y="1" Z="{fmt(z)}" />{nl}{ind}  </Data>{nl}{ind}</CameraPosition>{nl}' for name, o in made)
        cur = re.search(r'[ \t]*<CameraPosition Name="Current"', block)
        at = cur.start() if cur else len(block.rstrip(" \t"))
        return block[:at] + new + block[at:]

    r = _camera_edit(path, change)
    if [c["name"] for c in r["after"]] != [c["name"] for c in r["before"]] + [m[0] for m in made]:
        raise ValueError("카메라가 예상대로 들어가지 않았습니다 — 백업 파일로 되돌리세요: " + r["backup"])
    return {"added": len(made), "cameras": [m[0] for m in made], "backup": r["backup"], "path": r["path"]}


def remove_camera(path: str | Path, name: str) -> dict:
    """내가 넣은 카메라(MY NN …)를 지운다 — 같은 번호의 방향 카메라도 같이. → {removed[이름], backup, path}"""
    import re
    m = re.match(rf"({re.escape(MY_PREFIX)}\d+)[a-z]? - ", str(name or ""))
    if not m:
        raise ValueError("우클릭으로 넣은 카메라(MY …)만 지울 수 있습니다")
    pat = rf'[ \t]*<CameraPosition Name="{re.escape(m.group(1))}[a-z]? - [^"]*" Type="[^"]*">.*?</CameraPosition>'
    r = _camera_edit(path, lambda block, nl, ind: re.sub(pat + nl, "", block, flags=re.S))
    gone = [c["name"] for c in r["before"] if c not in r["after"]]
    if not gone:
        raise ValueError("그 카메라를 장면 파일에서 찾지 못했습니다")
    return {"removed": gone, "backup": r["backup"], "path": r["path"]}


def move_camera(path: str | Path, name: str, cx: float, cz: float) -> dict:
    """저장된 카메라가 서 있는 자리를 옮긴다(보는 점·높이는 그대로) → {name, cx, cz, backup, path}. 사용자: "카메라가 바라보는 각도(검은 점선과 검은 점)를 직접 잡아서 움직이면".
    그 카메라의 `<CameraPosition X Z>` 두 값만 고친다(백업 · 다시 읽어 확인). **Factory IO에는 장면을 다시 열어야 반영된다** — 열려 있는 장면의 카메라를 밖에서 움직일 길은 없다
    (설명서의 콘솔·Web API에는 저장된 카메라 번호로 전환(camera.position_index)과 태그 읽기·쓰기뿐이다)."""
    import re
    name, cx, cz = str(name or ""), round(float(cx), 2), round(float(cz), 2)
    fmt = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")  # noqa: E731
    pat = re.compile(rf'(<CameraPosition Name="{re.escape(name)}" Type="[^"]*">.*?<CameraPosition )X="[^"]*"( Y="[^"]*" )Z="[^"]*"', re.S)

    def change(block, nl, ind):
        new, n = pat.subn(lambda m: f'{m.group(1)}X="{fmt(cx)}"{m.group(2)}Z="{fmt(cz)}"', block, count=1)
        if n != 1:
            raise ValueError("그 카메라를 장면 파일에서 찾지 못했습니다")
        return new

    if not name or name == "Current":
        raise ValueError("옮길 카메라를 알 수 없습니다")
    r = _camera_edit(path, change)
    got = next((c for c in r["after"] if c["name"] == name), None)
    if [c["name"] for c in r["after"]] != [c["name"] for c in r["before"]] or not got or abs(got.get("cx", 1e9) - cx) > 0.02 or abs(got.get("cz", 1e9) - cz) > 0.02:
        raise ValueError("카메라가 예상대로 고쳐지지 않았습니다 — 백업 파일로 되돌리세요: " + r["backup"])
    return {"name": name, "cx": cx, "cz": cz, "backup": r["backup"], "path": r["path"]}


# ---------------------------------------------------------------- 설비 설정(Emitter·센서 감지 거리) 읽기·고치기
# 사용자: "앱이 설비 위치는 못 움직이니까 위치 이동은 유저가 하고, 설정이나 분류 기준 같은 것들은 유저랑 AI가 QA하면서 자동으로 값들을 설정하고 입력하게"
# 장면 파일에서 확인한 것(Base-Lid-Main): <Object> 안에 <Emitter MinTimeToEmit MaxTimeToEmit UpTo RandomPartPosition RandomPartOrientation><Bases …/><Parts …/></Emitter> · <Sensor Range="…"/>.
# 뜻은 설명서(docs.factoryio.com/manual/parts/emitter): Max/Min Time = 내보내는 간격(둘 다 0이면 자리가 비는 대로), **Up to = 내보낼 총 개수(0이면 장면 한도 500까지)**,
# 받침·부품은 여럿 고르면 무작위. 센서 Range는 설명서의 종류별 한계 안에서(Diffuse 0~1.6 m 등 — 한계는 `RANGE_MAX`, 모르는 종류는 지금 값의 두 배까지).
# 위치·방향·동작 방식(OperatingMode)은 고치지 않는다.
SETTING_FIELDS = {"emitter": {"MinTimeToEmit": ("num", 0, 600), "MaxTimeToEmit": ("num", 0, 600), "UpTo": ("int", 0, 500), "RandomPartPosition": ("bool",), "RandomPartOrientation": ("bool",),
                              "Parts": ("names",), "Bases": ("names",)},
                  "sensor": {"Range": ("num", 0.02, 10)},
                  "remover": {"Parts": ("names",), "Bases": ("names",)}}      # Remover가 지우는 것(<Remover><Bases …/><Parts …/></Remover> — 기본 장면 Sorting by Height에서 확인)
# 부품·받침 이름 전부(기본 장면의 Remover가 모두 켜 둔 목록에서 읽음) — 장면 파일에 아직 안 나온 이름도 고를 수 있게
PARTS_ALL = ["BoxS", "BoxM", "BoxL", "PalletizingBox", "RawMaterialBlue", "RawMaterialGreen", "RawMaterialMetal", "ProductBaseBlue", "ProductBaseGreen", "ProductBaseMetal",
             "ProductLidBlue", "ProductLidGreen", "ProductLidMetal", "StackableBox"]
BASES_ALL = ["Pallet", "SquarePallet", "StackableBox"]
RANGE_MAX = {"DiffusePhotoelectricSensor": 1.6, "CapacitiveSensor": 0.2, "InductiveSensor": 0.1}       # 설명서의 Sensing range


def _objects(text: str):
    import re
    for m in re.finditer(r"<Object\b.*?</Object>", text, re.S):
        pf = re.search(r'<Proxy PrefabName="([^"]+)" Key="([^"]+)"', m.group(0))
        if pf:
            yield m, pf.group(1), pf.group(2)


def read_settings(path: str | Path) -> dict:
    """장면의 고칠 수 있는 설정 → {items[{id(E1·S3), key, kind emitter|sensor, prefab, name, values{…}, parts[], bases[]}], part_names[], base_names[]}"""
    import re
    raw = Path(path).read_bytes()
    text = raw[3:].decode("utf-8") if raw[:3] == b"\xef\xbb\xbf" else raw.decode("utf-8")
    items, ne, ns, nr, pn, bn = [], 0, 0, 0, list(PARTS_ALL), list(BASES_ALL)
    for el, into in (("Parts", pn), ("Bases", bn)):
        for m in re.finditer(rf"<{el}\b([^>]*)/?>", text):
            into += [a for a in re.findall(r'(\w+)="', m.group(1)) if a not in into]
    for m, prefab, key in _objects(text):
        t = m.group(0)
        nm = re.search(r'<(?:Binary|Numeric|Float|Int)\w* Name="([^"]*)"', t)
        name = nm.group(1) if nm else prefab
        em = re.search(r"<Emitter\b([^>]*)>(.*?)</Emitter>", t, re.S)
        if em:
            ne += 1
            at = dict(re.findall(r'(\w+)="([^"]*)"', em.group(1)))
            on = lambda el: [a for a, v in re.findall(r'(\w+)="([^"]*)"', (re.search(rf"<{el}\b([^>]*)/?>", em.group(2)) or [None, ""])[1]) if v == "True"]  # noqa: E731
            items.append({"id": f"E{ne}", "key": key, "kind": "emitter", "prefab": prefab, "name": name, "values": at, "parts": on("Parts"), "bases": on("Bases")})
            continue
        rm = re.search(r"<Remover\b[^>]*>(.*?)</Remover>", t, re.S)
        if rm:
            nr += 1
            on = lambda el: [a for a, v in re.findall(r'(\w+)="([^"]*)"', (re.search(rf"<{el}\b([^>]*)/?>", rm.group(1)) or [None, ""])[1]) if v == "True"]  # noqa: E731
            items.append({"id": f"R{nr}", "key": key, "kind": "remover", "prefab": prefab, "name": name, "values": {}, "parts": on("Parts"), "bases": on("Bases")})
            continue
        se = re.search(r'<Sensor\b[^>]*\bRange="([^"]*)"', t)
        if se:
            ns += 1
            items.append({"id": f"S{ns}", "key": key, "kind": "sensor", "prefab": prefab, "name": name, "values": {"Range": se.group(1)}})
    return {"items": items, "part_names": pn, "base_names": bn}


def settings_text(st: dict) -> str:
    """AI에게 줄 글: 고칠 수 있는 설정과 지금 값"""
    rows = []
    for it in st["items"]:
        v = it["values"]
        if it["kind"] == "emitter":
            rows.append(f"  {it['id']} Emitter '{it['name']}': MinTimeToEmit {v.get('MinTimeToEmit')} · MaxTimeToEmit {v.get('MaxTimeToEmit')} · UpTo {v.get('UpTo')} · "
                        f"Parts {it['parts'] or '없음'} · Bases {it['bases'] or '없음'} · RandomPartPosition {v.get('RandomPartPosition')} · RandomPartOrientation {v.get('RandomPartOrientation')}")
        elif it["kind"] == "remover":
            rows.append(f"  {it['id']} Remover '{it['name']}': 지우는 것 Parts {it['parts'] or '없음'} · Bases {it['bases'] or '없음'}")
        else:
            rows.append(f"  {it['id']} {it['prefab']} '{it['name']}': Range {v.get('Range')}" + (f" (이 종류의 한계 {RANGE_MAX[it['prefab']]} m)" if it["prefab"] in RANGE_MAX else ""))
    if not rows:
        return ""
    return ("[Factory IO 장면의 설정 — 앱이 값을 바꿀 수 있는 것(바꾸면 Factory IO가 장면을 다시 연다)]\n" + "\n".join(rows)
            + f"\n  Parts에 쓸 수 있는 이름: {', '.join(st['part_names']) or '없음'} · Bases: {', '.join(st['base_names']) or '없음'}")


def clean_setting_changes(st: dict, changes) -> list[dict]:
    """AI가 낸 설정 변경을 검사해 정리 → [{id, key, name, kind, field, old, new, why}] (모르는 id·필드·범위 밖 값·지금과 같은 값은 버린다)"""
    by = {it["id"]: it for it in st["items"]}
    out = []
    for c in changes if isinstance(changes, list) else []:
        it = by.get(str((c or {}).get("id") or "").strip().upper()) if isinstance(c, dict) else None
        spec = it and SETTING_FIELDS[it["kind"]].get(str(c.get("field") or ""))
        if not spec:
            continue
        f, v = c["field"], c.get("value")
        try:
            if spec[0] == "bool":
                new = "True" if (v is True or str(v).strip().lower() in ("true", "1", "yes", "on")) else "False"
                old = it["values"].get(f, "")
                if new == old:
                    continue
            elif spec[0] == "names":
                allowed = st["part_names"] if f == "Parts" else st["base_names"]
                names = [n for n in (v if isinstance(v, list) else str(v or "").replace(",", " ").split()) if n in allowed]
                names = list(dict.fromkeys(names))
                new, old = ", ".join(names), ", ".join(it["parts"] if f == "Parts" else it["bases"])
                if sorted(names) == sorted(it["parts"] if f == "Parts" else it["bases"]):
                    continue
            else:
                x = float(v)
                hi = min(spec[2], RANGE_MAX.get(it["prefab"], spec[2])) if f == "Range" else spec[2]
                if f == "Range" and it["prefab"] not in RANGE_MAX:
                    hi = min(hi, max(2 * float(it["values"].get("Range") or 0), 0.2))        # 한계를 모르는 종류: 지금 값의 두 배까지만
                if not spec[1] <= x <= hi:
                    continue
                new = str(int(x)) if spec[0] == "int" else (f"{x:.4f}".rstrip("0").rstrip(".") or "0")
                old = it["values"].get(f, "")
                if old and abs(float(old) - x) < 1e-6:
                    continue
        except (TypeError, ValueError):
            continue
        out.append({"id": it["id"], "key": it["key"], "name": it["name"], "kind": it["kind"], "field": f, "old": old, "new": new, "why": str(c.get("why") or "")[:300]})
    return out[:40]


def write_settings(path: str | Path, changes: list[dict]) -> dict:
    """정리된 설정 변경(clean_setting_changes의 결과)을 장면 파일에 넣는다 — 그 속성 값만 고치고 나머지 글은 그대로. 백업을 남기고, 다시 읽어 태그·설비가 그대로인지 확인.
    Factory IO가 열어 둔 장면에는 바로 안 먹는다 → 다시 열어야 한다(부르는 쪽이 새로 고침)."""
    import re
    import time as _t
    p = Path(path)
    raw = p.read_bytes()
    bom = raw[:3] == b"\xef\xbb\xbf"
    text = raw[3:].decode("utf-8") if bom else raw.decode("utf-8")
    by: dict[str, list[dict]] = {}
    for c in changes:
        by.setdefault(c["key"], []).append(c)
    parts, last, done = [], 0, []
    for m, _prefab, key in _objects(text):
        if key not in by:
            continue
        t = m.group(0)
        for c in by[key]:
            f, new = c["field"], c["new"]
            if f in ("Parts", "Bases"):
                names = [n for n in new.replace(",", " ").split() if n]
                pat = re.compile(rf"<{f}\b[^>]*/>")
                if not pat.search(t):
                    raise ValueError(f"{c['name']}: 장면 파일에서 {f} 칸을 찾지 못했습니다")
                t = pat.sub("<" + f + "".join(f' {n}="True"' for n in names) + " />", t, count=1)
            else:
                el = "Emitter" if c["kind"] == "emitter" else "Sensor"
                pat = re.compile(rf'(<{el}\b[^>]*\b{f}=")[^"]*(")')
                if not pat.search(t):
                    raise ValueError(f"{c['name']}: 장면 파일에서 {f} 값을 찾지 못했습니다")
                t = pat.sub(lambda mm: mm.group(1) + new + mm.group(2), t, count=1)
            done.append(c)
        mn, mx = re.search(r'<Emitter\b[^>]*\bMinTimeToEmit="([^"]*)"', t), re.search(r'<Emitter\b[^>]*\bMaxTimeToEmit="([^"]*)"', t)
        if mn and mx and float(mn.group(1)) > float(mx.group(1)):
            raise ValueError(f"{by[key][0]['name']}: 최소 간격({mn.group(1)}초)이 최대 간격({mx.group(1)}초)보다 깁니다")
        parts.append(text[last:m.start()] + t)
        last = m.end()
    if not done:
        raise ValueError("바꿀 설정을 장면 파일에서 찾지 못했습니다")
    new_text = "".join(parts) + text[last:]
    before_scene, before_lay = read_scene(p), read_layout(p)
    tmp = p.with_name(p.name + ".settmp")
    tmp.write_bytes((b"\xef\xbb\xbf" if bom else b"") + new_text.encode("utf-8"))
    try:
        after_scene, after_lay = read_scene(tmp), read_layout(tmp)
        strip = lambda sc: {t: [(x["addr"], x["key"]) for x in sc["tags"][t]] for t in TABLES}  # noqa: E731
        if strip(after_scene) != strip(before_scene) or len(after_lay["parts"]) != len(before_lay["parts"]):
            raise ValueError("고친 파일에서 예전 내용이 달라져 저장하지 않았습니다 (원본은 그대로입니다)")
        recent = sorted((b for b in p.parent.glob(p.name + ".bak-*") if _t.time() - b.stat().st_mtime < 600), key=lambda b: b.stat().st_mtime)
        backup = recent[-1] if recent else p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
        if not recent:
            backup.write_bytes(raw)
        tmp.replace(p)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"backup": str(backup), "path": str(p), "changed": len(done)}
