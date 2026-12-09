"""
'이 PC에서 제어' 꺼진 로봇(다른 팀 담당)에 대한 간섭 차단 시험 - 실기 불필요
    python tests/test_ownership.py
가짜 IndyDCP3 로 '접속 시도 횟수'를 세어, 꺼진 로봇에는 어떤 경로로도 접속·명령이 가지 않는지 확인한다.
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="owntest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP                       # 공정 로그(logs/events)도 임시 폴더로
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
import core.robot as robot_mod  # noqa: E402
from core.sim_indy import SimIndy  # noqa: E402

MADE = []


class FakeCtrl(SimIndy):
    def get_robot_data(self):
        d = super().get_robot_data()
        d["sim_mode"] = False
        return d

    def set_simulation_mode(self, enable=True):
        return {}


robot_mod.IndyDCP3 = lambda ip, index=0: MADE.append(ip) or FakeCtrl(ip, index)
robot_mod.HAVE_NEUROMEKA = True

from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402
from program import pyfile  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    for rid, own in (("R1", False), ("R2", True), ("R3", False)):
        d = api.get_settings()["settings"]["robots"][int(rid[1]) - 1]
        d["enabled"] = own
        d["simulation"] = False
        d["k2"]["enabled"] = True            # K2 를 켜 놔도 제어 안 하는 로봇은 무시돼야 함
        d["k2"]["job_programs"] = {c: "x.py" for c in d["k2"]["job_programs"]}
        api.save_robot(rid, d)
    ip1, ip3 = m.settings.robot("R1").ip, m.settings.robot("R3").ip

    print("1. 연결")
    check("R1 연결 거부", not api.connect("R1")["ok"])
    check("R3 연결 거부", not api.connect("R3")["ok"])
    r2 = api.connect("R2"); check("R2 연결", r2["ok"], r2.get("msg"))
    check("R1·R3 컨트롤러 접속 0회", ip1 not in MADE and ip3 not in MADE, str(MADE))

    print("2. 명령")
    check("HOME 거부", not api.home("R1")["ok"])
    check("Recover 거부", not api.recover("R3")["ok"])
    check("프로그램 실행 거부", not api.run("R1", "t", [{"type": "home"}], False)["ok"])
    check("조그 거부", not api.jog_start("R3", "task", 0, 1, False)["ok"])
    check("DO 거부", not api.set_do("R1", 0, True)["ok"])
    check("툴 거부", not api.tool("R3", "vacuum", "on")["ok"])
    api.estop_all()
    api.home_all()
    check("전체 정지·전체 HOME 뒤에도 접속 0회", ip1 not in MADE and ip3 not in MADE)

    print("3. K2 / 신호 매핑")
    time.sleep(0.4)
    k1 = m.settings.robot("R1").k2
    k3 = m.settings.robot("R3").k2
    st = api.status()["k2"]["channels"]
    check("K2 채널 R1·R3 OFF", st["R1"]["state"] == "OFF" and st["R3"]["state"] == "OFF" and not st["R1"]["enabled"])
    dump = m.plc.dump() if hasattr(m.plc, "dump") else {}
    mine = {k1.job_ready, k1.job_busy, k1.job_done, k1.job_error, k1.job_reason_code, k1.robot_clear, k1.heartbeat,
            k3.job_ready, k3.job_busy, k3.job_done, k3.job_error, k3.job_reason_code, k3.robot_clear, k3.heartbeat}
    written = {k for k, v in dump.items() if v} if isinstance(dump, dict) else set()
    check("R1·R3 K2 출력 비트 안 씀", not (mine & written), str(mine & written))
    m.plc.write(k1.job_code, 101); m.plc.write(k1.job_req, 1)
    time.sleep(0.5)
    check("R1 JOB_REQ 무시", not m.runners["R1"].running and m.plc.read(k1.job_busy) == 0)
    m.settings.data.signal_router_enabled = True
    rule = m.settings.robot("R3").signals[0]
    rule.source, rule.address, rule.action, rule.program = "plc", "M999", "run", "x.py"
    m.router.start()
    m.plc.write("M999", 0); time.sleep(0.3); m.plc.write("M999", 1); time.sleep(0.5)
    check("R3 신호 매핑 무시", "R3:0" not in m.router.values() or m.router.values().get("R3:0") is None)
    m.router.stop()

    print("4. 켜져 있던 로봇을 끄면 즉시 해제")
    d = api.get_settings()["settings"]["robots"][1]
    d["enabled"] = False
    check("저장", api.save_robot("R2", d)["ok"])
    check("R2 연결 해제됨", not m.robots["R2"].connected)
    check("R2 재연결 거부", not api.connect("R2")["ok"])
    m.shutdown()

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    config.set_program_dir(None)
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
