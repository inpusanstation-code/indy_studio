"""
K2 JOB 했다치고 넘어가기 시험 (가상 PLC, 로봇 연결 없음, 실기 불필요)
    python tests/test_k2_skip.py
"""
import os, sys, tempfile, time
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="k2skip_")
import core.config as config  # noqa: E402
config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs"); os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402
project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402

PASS, FAIL = [], []
def check(n, c):
    (PASS if c else FAIL).append(n); print(("  OK  " if c else "  NG  ") + n)
def wait(c, t=5.0):
    e = time.time() + t
    while time.time() < e:
        if c(): return True
        time.sleep(0.02)
    return False

m = RobotManager(virtual_plc=True)
rid = "R2"; rc = m.settings.robot(rid)
rc.simulation = False; rc.enabled = True; rc.ip = "192.0.2.1"   # 연결하지 않음 (문서용 주소)
k = rc.k2
for key, v in dict(job_req="D1040", cycle_id="D1041", job_code="D1042", job_ready="D1044", job_busy="D1045",
                   job_done="D1046", echo_cycle_id="D1047", echo_job_code="D1048", job_reset="", job_error="",
                   job_reason_code="", robot_clear="", heartbeat="", job_pause="").items():
    setattr(k, key, v)
k.station, k.enabled, k.check_enabled, k.echo_clear_on_idle = "ST2", True, False, True
k.job_programs = {"201": "", "202": ""}
m.settings.save(); m.k2.refresh()
plc, rd = m.plc, m.plc.read
check("끔 + 로봇 미연결 → READY=0", wait(lambda: rd(k.job_ready) == 0) and not m.robots[rid].connected)
ok, _ = m.k2.set_skip(rid, True)
check("켬 → READY=1", ok and wait(lambda: rd(k.job_ready) == 1))
for code in (201, 202):
    t0 = time.time()
    plc.write(k.cycle_id, 77); plc.write(k.job_code, code); plc.write(k.job_req, 1)
    check(f"{code} BUSY=1", wait(lambda: rd(k.job_busy) == 1))
    check(f"{code} Echo", rd(k.echo_cycle_id) == 77 and rd(k.echo_job_code) == code)
    check(f"{code} DONE=1 BUSY=0 (2초 안)", wait(lambda: rd(k.job_done) == 1 and rd(k.job_busy) == 0, 2.0))
    print(f"      걸린 시간 {time.time() - t0:.2f}s")
    plc.write(k.job_req, 0)
    check(f"{code} REQ OFF → DONE=0 READY=1", wait(lambda: rd(k.job_done) == 0 and rd(k.job_ready) == 1))
plc.write(k.job_code, 301); plc.write(k.job_req, 1)
check("ST2 에 없는 301 은 여전히 오류", wait(lambda: m.k2.ch[rid].state == "ERROR"))
plc.write(k.job_req, 0); wait(lambda: m.k2.ch[rid].state == "IDLE")
m.k2.set_skip(rid, False)
check("끔 → READY=0 (로봇 없음)", wait(lambda: rd(k.job_ready) == 0))
check("status 에 skip 표시", m.k2.status()["channels"][rid]["skip"] is False)
m.k2.stop()
print(f"\n결과: {len(PASS)} OK, {len(FAIL)} NG")
sys.exit(1 if FAIL else 0)
