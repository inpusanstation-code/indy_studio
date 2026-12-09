"""
경유점 [▶ 안전 이동] 시험 (가상 로봇)
    python tests/test_via_move.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="viatest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=30.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.03)
    return False


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    rc = m.settings.robot(rid)
    rc.simulation = True
    rc.enabled = True
    rc.home_via_vel = 15
    m.settings.save()
    ok, msg = m.connect(rid)
    check("가상 로봇 연결", ok, msg)
    rb = m.robots[rid]
    kin = rb.validator.kin
    home = list(rc.home_jpos)

    print("1. 경유점 자세로 안전 이동 (경유 속도)")
    ph = kin.fk(home)
    vt = [ph[0] * 0.7, ph[1] * 0.7 + 80, ph[2] - 100, ph[3], ph[4], ph[5]]   # 도달 반경 안쪽의 경유 자세
    via = kin.ik(vt, home)
    check("경유 자세 IK", via is not None, str(vt))
    r = api.via_move_safe(rid, via, "VISION_UP")
    check("실행", r["ok"], r.get("msg"))
    wait(lambda: not m.runners[rid].running)
    q = rb.current_q()
    check("경유점 관절값 도착", q and max(abs(q[i] - via[i]) for i in range(6)) < 0.5, str(q))

    print("2. 경유점보다 낮은 곳에서 → 먼저 수직 상승")
    p0 = kin.fk(via)
    low = list(p0)
    low[2] -= 120
    low[0] += 40
    ql = kin.ik(low, via)
    check("낮은 자세 IK", ql is not None)
    m.run_program(rid, "t", [{"type": "movej", "jpos": ql}])
    wait(lambda: not m.runners[rid].running)
    seen = []
    r = api.via_move_safe(rid, via, "VISION_UP")
    check("실행 + 수직 상승 안내", r["ok"] and "수직 상승" in r["msg"], r.get("msg"))
    wait(lambda: (seen.append(rb.current_p()) or True) and not m.runners[rid].running)
    lifted = [p for p in seen if p and abs(p[0] - low[0]) < 0.5 and abs(p[1] - low[1]) < 0.5 and p[2] > low[2] + 50]
    check("XY 그대로 위로 올라간 구간 있음", bool(lifted))
    q = rb.current_q()
    check("경유점 도착", max(abs(q[i] - via[i]) for i in range(6)) < 0.5, str(q))

    print("3. 잘못된 값 / 미연결")
    check("관절값 5개 거부", not api.via_move_safe(rid, via[:5], "X")["ok"])
    m.disconnect(rid)
    check("미연결 거부", not api.via_move_safe(rid, via, "X")["ok"])
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
