"""
HOME 경유점 시험 (가상 로봇)
    python tests/test_home_via.py
  - 경유 끔 → HOME 바로 / 켬 → 경유점 순서대로 거친 뒤 HOME
  - HOME 근처면 경유 생략, 경유점 근처면 그 다음 점부터
  - [HOME] 버튼·프로그램 HOME 명령 모두 적용, 사전검증·드라이런에도 반영
  - 경유점 하나라도 범위 밖이면 출발 전에 거부 (아예 안 움직임)
"""
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="homevia_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.LOG_DIR = TMP
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.executor import validate_program  # noqa: E402
from core.dryrun import dry_run  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=20.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


HOME = [0.0, 0.0, -90.0, 0.0, -90.0, 0.0]
V1 = [25.0, 5.0, -105.0, 0.0, -75.0, 0.0]
V2 = [12.0, 2.0, -98.0, 0.0, -82.0, 0.0]
FAR = [40.0, 10.0, -110.0, 0.0, -70.0, 10.0]


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    for r in m.settings.data.robots:
        r.enabled = (r.rid == rid)
    m.settings.robot(rid).simulation = True
    m.settings.save()
    ok, msg = m.connect(rid)
    check("가상 로봇 연결", ok, msg)
    rb = m.robots[rid]
    moves = []
    orig = rb.movej

    def rec(q, vel=None, acc=None, abort=None):
        moves.append((list(map(float, q)), vel))
        return orig(q, vel, acc, abort)
    rb.movej = rec

    def cfg_set(**kw):
        i = [x.rid for x in m.settings.data.robots].index(rid)
        d = json.loads(json.dumps(m.settings.as_dict()["robots"][i]))
        d.update(kw)
        return m.apply_robot_config(rid, d)

    def goto(q):
        assert orig(q, 50, 50)[0]
        moves.clear()

    print("1. 경유 끔")
    goto(FAR)
    ok, msg = api.home(rid)["ok"], ""
    check("HOME 바로 (movej 1번)", ok and len(moves) == 1 and moves[0][0] == HOME, str(moves))

    print("2. 경유 켬")
    ok, msg = cfg_set(home_via_enabled=True, home_via=[V1, V2], home_via_vel=15, home_via_acc=15, home_home_skip=0)
    check("설정 저장", ok, msg)
    goto(FAR)
    r = api.home(rid)
    check("V1 → V2 → HOME 순서", r["ok"] and [x[0] for x in moves] == [V1, V2, HOME], str([x[0] for x in moves]) + r.get("msg", ""))
    check("경유 속도 15%", moves[0][1] == 15 and moves[1][1] == 15 and moves[2][1] == m.settings.robot(rid).home_vel)
    check("결과 메시지에 경유 표시", "경유점 2개" in r.get("msg", ""), r.get("msg"))

    print("3. 생략 판단")
    moves.clear()
    api.home(rid)                                  # 이미 HOME
    check("HOME 근처면 경유 생략", [x[0] for x in moves] == [HOME], str(moves))
    goto([v + 2.0 for v in V1])                    # V1 근처 (±5° 안)
    api.home(rid)
    check("V1 근처면 V2 부터", [x[0] for x in moves] == [V2, HOME], str([x[0] for x in moves]))

    print("4. 프로그램·시퀀스 HOME 명령")
    goto(FAR)
    ok, msg = m.run_program(rid, "끝HOME", [{"type": "home"}])
    check("프로그램 실행", ok, msg)
    check("프로그램 HOME 도 경유", wait(lambda: not m.runners[rid].running) and [x[0] for x in moves] == [V1, V2, HOME],
          str([x[0] for x in moves]) + str(m.runners[rid].state))
    goto(FAR)
    rep = validate_program(rb, [{"type": "home"}])
    check("사전검증 통과", rep["ok"])
    dr = dry_run(rb, [{"type": "home"}])
    qs = [f["q"] for f in dr["frames"]]
    check("드라이런에 경유점 포함", any(q and all(abs(a - b) < 0.05 for a, b in zip(q, V1)) for q in qs)
          and any(q and all(abs(a - b) < 0.05 for a, b in zip(q, V2)) for q in qs), str(len(qs)))

    print("5. 잘못된 경유점 → 출발 전 거부")
    bad = [400.0, 0.0, -90.0, 0.0, -90.0, 0.0]     # 관절 한계 밖
    cfg_set(home_via=[V1, bad])
    goto(FAR)
    r = api.home(rid)
    check("HOME 거부, 하나도 안 움직임", not r["ok"] and moves == [] and "경유" in r["msg"], r.get("msg"))
    check("사전검증도 실패", not validate_program(rb, [{"type": "home"}])["ok"])
    cfg_set(home_via=[V1, V2], home_via_enabled=False)
    moves.clear()
    api.home(rid)
    check("다시 끄면 HOME 바로", [x[0] for x in moves] == [HOME])

    print("6. 저장 유지")
    c = config.SettingsStore().load().robots[[x.rid for x in m.settings.data.robots].index(rid)]
    check("경유점·속도 settings.json 에 저장", c.home_via == [V1, V2] and c.home_via_vel == 15 and not c.home_via_enabled)
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
