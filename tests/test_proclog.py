"""
공정 로그 시험 (가상 로봇 + 가상 PLC + 가짜 메인 컨트롤 PLC)
    python tests/test_proclog.py
  - 로봇 연결 끊김/복구, 프로그램 완료/중단/실패, ST PLC 진단 디바이스 → 이벤트·활성 알람
  - 같은 알람 반복 → repeat_count, 알람 순간 상태 스냅샷
  - 메인 컨트롤 PLC 에 32워드 상태 블록 쓰기 (기본 꺼짐 → 켜면 주기적으로)
  - CSV 내보내기, 읽기 전용 HTTP
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="plogtest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.LOG_DIR = TMP
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.process_log import ascii_words  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=10.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class FakeMain:
    """3E 바이너리: 워드 일괄 쓰기(1401)·읽기(0401)·CPU 형명(0101) 만 처리하는 가짜 마스터 PLC"""

    def __init__(self, host, port):
        self.mem = {}
        self.writes = 0
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(4)
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        try:
            while True:
                req = c.recv(4096)
                if not req or req[:2] != b"\x50\x00":
                    return
                cmd = int.from_bytes(req[11:13], "little")
                sub = int.from_bytes(req[13:15], "little")
                data = b""
                if cmd == 0x0101:
                    data = b"Q03UDVCPU".ljust(16, b" ") + b"\x66\x43"
                elif cmd in (0x0401, 0x1401):
                    dev = int.from_bytes(req[15:18], "little")
                    n = int.from_bytes(req[19:21], "little")
                    if cmd == 0x0401 and sub == 0x0001:          # 비트 읽기 (SM400)
                        data = b"\x10"
                    elif cmd == 0x0401:
                        data = b"".join(int(self.mem.get(dev + i, 0)).to_bytes(2, "little") for i in range(n))
                    else:
                        vals = req[21:21 + 2 * n]
                        for i in range(n):
                            self.mem[dev + i] = int.from_bytes(vals[2 * i:2 * i + 2], "little")
                        self.writes += 1
                else:
                    return
                body = b"\x00\x00" + data
                c.sendall(b"\xd0\x00\x00\xff\xff\x03\x00" + len(body).to_bytes(2, "little") + body)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.srv.close()


def events(m, name=None, level=None):
    return [e for e in m.plog.events(0, 3000) if (name is None or e["name"] == name) and (level is None or e["level"] == level)]


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    for r in m.settings.data.robots:
        r.enabled = (r.rid == rid)
    m.settings.robot(rid).simulation = True
    m.settings.save()
    P = m.plog

    print("1. 시작·파일")
    check("STUDIO_START 기록", events(m, "STUDIO_START") and os.path.exists(P._file()))

    print("2. 로봇 연결 끊김 → FAULT, 다시 연결 → 해제")
    ok, msg = m.connect(rid)
    check("가상 로봇 연결", ok, msg)
    time.sleep(0.6)
    m.robots[rid].disconnect()
    check("ROBOT_LINK_DOWN FAULT", wait(lambda: events(m, "ROBOT_LINK_DOWN", "FAULT")))
    check("활성 알람 1개 (13002)", (13002, rid) in P.active)
    st = events(m, "ROBOT_LINK_DOWN", "FAULT")[-1]
    check("알람 순간 스냅샷 포함", "snapshot" in st and rid in st["snapshot"], str(st.get("snapshot"))[:200])
    check("상태 = 고장(5)", P.overall()[0] == 5)
    m.connect(rid)
    check("다시 연결 → 해제", wait(lambda: (13002, rid) not in P.active))
    time.sleep(0.4)
    api.disconnect(rid)
    check("Studio [해제] 버튼 → INFO (고장 아님)", wait(lambda: events(m, "ROBOT_DISCONNECT")) and (13002, rid) not in P.active)
    m.connect(rid)

    print("3. 프로그램 완료 / 중단")
    time.sleep(0.4)
    m.run_program(rid, "짧은", [{"type": "wait", "sec": 0.2}])
    check("PROGRAM_START → DONE", wait(lambda: events(m, "PROGRAM_DONE")))
    m.run_program(rid, "긴", [{"type": "wait", "sec": 5}])
    time.sleep(0.5)
    m.stop_program(rid)
    check("중단 → PROGRAM_STOPPED (WARNING)", wait(lambda: events(m, "PROGRAM_STOPPED")))
    m.run_program(rid, "센서대기", [{"type": "wait_plc", "device": "M999", "value": 1, "timeout": 0.3}])
    check("센서 대기 시간 초과 → SEQUENCE_WAIT_TIMEOUT (ALARM 12001)", wait(lambda: (12001, f"{rid}:prog") in P.active),
          str([(e["name"], e["msg"]) for e in events(m)[-3:]]))
    time.sleep(0.3)
    m.run_program(rid, "다시", [{"type": "wait", "sec": 0.1}])
    check("다음 정상 완료 → 프로그램 알람 자동 해제", wait(lambda: (12001, f"{rid}:prog") not in P.active))

    print("4. ST PLC 진단 디바이스")
    c = api.proclog_get()["cfg"]
    c["diag_devices"] = [{"name": "CV2_JAM", "device": "m700", "level": "ALARM", "code": 12001, "desc": "컨베이어2 걸림"}]
    r = api.proclog_save(c)
    check("설정 저장 (디바이스 대문자 정리)", r["ok"] and m.settings.data.proclog.diag_devices[0]["device"] == "M700", r.get("msg"))
    m.plc.write("M700", 1)
    check("M700=1 → ALARM 12001", wait(lambda: (12001, "plc:M700") in P.active, 4))
    ev = events(m, "CV2_JAM", "ALARM")[-1] if events(m, "CV2_JAM", "ALARM") else {}
    check("진단값 스냅샷", ev.get("snapshot", {}).get("plc", {}).get("diag", {}).get("M700") == 1, str(ev)[:200])
    blk = P.hmi_block()
    check("상태 블록: STATE 4, ALARM_CODE 12001, STATION 2", blk[2] == 4 and blk[3] == 12001 and blk[1] == 2, str(blk[:8]))
    m.plc.write("M700", 0)
    check("M700=0 → 해제", wait(lambda: (12001, "plc:M700") not in P.active, 4))
    c2 = dict(c, diag_devices=[{"name": "DOOR_OPEN", "device": "M701", "level": "WARNING"}])
    api.proclog_save(c2)
    m.plc.write("M701", 1)
    check("코드 없는 진단 디바이스도 활성 알람", wait(lambda: (0, "plc:M701") in P.active, 4))
    m.plc.write("M701", 0)
    wait(lambda: (0, "plc:M701") not in P.active, 4)
    check("ASCII 이름 인코딩", ascii_words("AB", 2) == [0x4241, 0])

    print("4-1. PROCESS_STEP (ST PLC 공정 번호)")
    check("기본 꺼짐 + ST2 번호표 초안", P.step is None and any(x["code"] == 2070 for x in c["step_map"]))
    m.plc.write("D2100", 2000)
    api.proclog_save({**c, "diag_devices": [], "step_device": "d2100"})
    check("주소 저장 (대문자)", m.settings.data.proclog.step_device == "D2100")
    check("처음 읽음 → STEP_SNAPSHOT 2000", wait(lambda: events(m, "STEP_SNAPSHOT") and P.step == 2000, 3))
    time.sleep(0.3)
    m.plc.write("D2100", 2040)
    check("2000 → 2040 변경 기록 (이전/현재/체류시간)", wait(lambda: events(m, "STEP_2040"), 3))
    d = events(m, "STEP_2040")[-1]["detail"]
    check("detail prev/cur/name", d["prev"] == 2000 and d["cur"] == 2040 and "JOB 201" in d["cur_name"] and d["duration_s"] > 0.2, str(d))
    time.sleep(0.6)
    n = len(events(m, None))
    check("같은 값이면 기록 안 함", len([e for e in events(m) if e["name"].startswith("STEP_")]) == 2)
    P.emit("ALARM", "diag", "alarm", 10002, "VISION_TIMEOUT", "Camera1 응답 없음", device="cam1")
    ev = events(m, "VISION_TIMEOUT")[-1]
    check("알람에 현재 공정 번호 같이 기록", ev.get("step") == 2040 and ev["snapshot"]["process_step"]["value"] == 2040, str(ev.get("step")))
    P.clear_alarm(10002, "cam1")
    check("상태 블록 PROCESS_STEP (오프셋 22)", P.hmi_block()[22] == 2040)
    m.plc.write("D2100", 2055)
    check("번호표에 없는 번호도 기록", wait(lambda: events(m, "STEP_2055"), 3) and P.step_name(2055) == "번호표에 없음")
    check("상태에 step 정보", api.proclog_get()["status"]["step"]["value"] == 2055 and n > 0)
    api.proclog_save({**c, "diag_devices": [], "step_device": ""})
    check("빈칸 → 끔 (None, 0 과 구분)", wait(lambda: P.step is None, 2) and P.hmi_block()[22] == 0xFFFF)

    print("4-2. 시퀀스 구간 (로봇 세부 단계)")
    time.sleep(0.3)
    m.run_program(rid, "구간", [{"type": "comment", "text": "1) 변속기 → 엔진 위"}, {"type": "wait", "sec": 0.6},
                                {"type": "comment", "text": "4) 끝 센서 도착 확인"},
                                {"type": "wait_plc", "device": "M998", "value": 1, "timeout": 0.6}])
    check("ROBOT_SECTION 기록", wait(lambda: len(events(m, "ROBOT_SECTION")) >= 2, 4),
          str([e["msg"] for e in events(m, "ROBOT_SECTION")]))
    check("실패 메시지에 구간 포함", wait(lambda: any("끝 센서 도착 확인" in e["msg"] for e in events(m, "SEQUENCE_WAIT_TIMEOUT")), 4))
    m.run_program(rid, "다시2", [{"type": "wait", "sec": 0.1}])
    wait(lambda: (12001, f"{rid}:prog") not in P.active)

    print("5. 반복 알람 → repeat_count")
    for _ in range(3):
        P.emit("WARNING", "diag", "alarm", 10001, "CAMERA_ERROR", "카메라", device="cam1")
    check("같은 알람 3번 → repeat 3, 활성 1개", P.active[(10001, "cam1")]["repeat_count"] == 3)
    check("작업자 확인 → 해제", api.proclog_clear(10001, "cam1")["ok"] and (10001, "cam1") not in P.active)

    print("6. 메인 컨트롤로 전달")
    check("잘못된 시작 주소 거부", not api.proclog_save({**c, "hmi_enabled": True, "hmi_base": "M100"})["ok"])
    fake = FakeMain("127.0.0.21", 5021)
    try:
        r = api.proclog_hmi_test({**c, "hmi_ip": "127.0.0.21", "hmi_port": 5021, "hmi_base": "D7000"})
        check("연결 시험 (읽기만)", r["ok"] and fake.writes == 0, r.get("msg"))
        r = api.proclog_save({**c, "hmi_enabled": True, "hmi_ip": "127.0.0.21", "hmi_port": 5021,
                              "hmi_base": "D7000", "hmi_period_ms": 200})
        check("전달 켜기", r["ok"], r.get("msg"))
        check("D7000~ 에 주기적으로 쓰기", wait(lambda: fake.writes >= 3, 6), f"writes={fake.writes} {P.hmi_state}")
        hb1 = fake.mem.get(7000, 0)
        time.sleep(0.6)
        check("HEARTBEAT 증가", fake.mem.get(7000, 0) > hb1, f"{hb1} → {fake.mem.get(7000)}")
        check("STATION=2, EVENT_SEQ 반영", fake.mem.get(7001) == 2 and fake.mem.get(7007) == (P.seq & 0x7FFF),
              f"{fake.mem.get(7001)} {fake.mem.get(7007)} {P.seq}")
        check("32워드 범위만 씀", max(fake.mem) == 7031 and min(fake.mem) == 7000)
        api.proclog_save({**c, "hmi_enabled": False})
        n = fake.writes
        time.sleep(0.8)
        check("끄면 쓰기 멈춤", fake.writes == n)
    finally:
        fake.close()

    print("7. CSV · HTTP")
    r = api.proclog_export()
    check("CSV 저장", r["ok"] and os.path.getsize(r["file"]) > 100, r.get("msg"))
    api.proclog_save({**c, "http_enabled": True, "http_port": 18781})
    try:
        st = json.loads(urllib.request.urlopen("http://127.0.0.1:18781/status", timeout=3).read())
        evs = json.loads(urllib.request.urlopen("http://127.0.0.1:18781/events?level=WARNING", timeout=3).read())
        check("GET /status, /events", st["station"] == "ST2" and evs and all(e["level"] != "INFO" for e in evs))
        try:
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:18781/status", data=b"x"), timeout=3)
            check("POST 거부 (읽기 전용)", False)
        except urllib.error.HTTPError as e:
            check("POST 거부 (읽기 전용)", e.code == 405)
    finally:
        api.proclog_save({**c, "http_enabled": False})
    check("작업자 메모", api.proclog_note("센서 케이블 다시 꽂음")["ok"] and events(m, "OPERATOR_NOTE"))

    print("8. 재시작해도 seq 이어짐")
    last = P.seq
    m.shutdown()
    m2 = RobotManager(virtual_plc=True)
    check("seq 계속 증가", m2.plog.seq > last, f"{last} → {m2.plog.seq}")
    m2.shutdown()

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
