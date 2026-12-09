"""
조그 '해제 먼저 도착' 경쟁 시험 (가상 로봇): 해제를 놓쳐 서버에 남은 축은 keepalive 축 목록으로 정리돼야 함
    python tests/test_jog_race.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="jogtest_")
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


def hold(api, rid, axes, sec):
    end = time.time() + sec
    while time.time() < end:
        api.jog_keepalive(rid, axes)
        time.sleep(0.05)


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    rc = m.settings.robot(rid)
    rc.simulation = True
    rc.enabled = True
    ok, msg = m.connect(rid)
    check("가상 로봇 연결", ok, msg)
    rb = m.robots[rid]

    print("1. 해제가 시작보다 먼저 도착 (Y 키 톡) → 그 뒤 X 만 누름")
    api.jog_release(rid, 1)                       # 늦게 보낸 '시작'보다 먼저 처리된 해제
    api.jog_start(rid, "task", 1, 1, False, "base")   # Y+ 가 서버에 눌린 채로 남음
    p0 = rb.current_p()
    api.jog_start(rid, "task", 0, 1, False, "base")   # X+ 누름
    hold(api, rid, [0], 0.8)                      # 화면은 X 만 누르고 있음
    api.jog_release(rid, 0)
    time.sleep(0.5)
    p1 = rb.current_p()
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    check("X 로 움직임", dx > 10, f"dx={dx:.1f}")
    check("Y 는 거의 안 움직임 (대각선 아님)", abs(dy) < 2.0, f"dy={dy:.1f}")
    check("서버에 남은 축 없음", not m.jogs[rid]._active, str(m.jogs[rid]._active))

    print("2. 예전 방식 keepalive (축 목록 없음) 도 동작")
    p0 = rb.current_p()
    api.jog_start(rid, "task", 1, 1, False, "base")
    end = time.time() + 0.6
    while time.time() < end:
        api.jog_keepalive(rid)
        time.sleep(0.05)
    api.jog_release(rid, 1)
    time.sleep(0.5)
    p1 = rb.current_p()
    check("Y 로 움직임", p1[1] - p0[1] > 10 and abs(p1[0] - p0[0]) < 2.0, f"{p1[0] - p0[0]:.1f}, {p1[1] - p0[1]:.1f}")
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
