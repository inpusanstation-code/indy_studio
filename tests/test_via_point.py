"""
교시점별 경유 시험 (가상 로봇)
    python tests/test_via_point.py
  - 교시점 '경유' 켬 → 순서(.py)에서 그 점으로 들어갈 때 경유점(HOME 경유점 목록 거꾸로)을 거침
  - 버튼 이동(안전 이동 등)도 들어갈 때·나올 때 경유, 이미 근처면 생략
  - 사전검증·드라이런 반영, 경유점이 없으면 사전검증에서 막음
"""
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="viapt_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.executor import resolve_ik, validate_program  # noqa: E402
from core.dryrun import dry_run  # noqa: E402
from gui.api import Api  # noqa: E402
from program import pyfile  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=30.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


V1 = [25.0, 5.0, -105.0, 0.0, -75.0, 0.0]
V2 = [12.0, 2.0, -98.0, 0.0, -82.0, 0.0]
QA = [-20.0, 10.0, -110.0, 0.0, -70.0, 0.0]
QB = [40.0, 10.0, -110.0, 0.0, -70.0, 10.0]


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    m.settings.robot(rid).simulation = True
    m.settings.robot(rid).enabled = True
    m.settings.save()
    api.project_create("K2 ST2", "시험", "current", True)
    ok, msg = m.connect(rid)
    check("가상 로봇 연결", ok, msg)
    rb = m.robots[rid]
    moves = []
    orig = rb.movej

    def rec(q, vel=None, acc=None, abort=None):
        moves.append([round(float(x), 2) for x in q])
        return orig(q, vel, acc, abort)
    rb.movej = rec

    def cfg_set(**kw):
        i = [x.rid for x in m.settings.data.robots].index(rid)
        d = json.loads(json.dumps(m.settings.as_dict()["robots"][i]))
        d.update(kw)
        return m.apply_robot_config(rid, d)

    def run(cmds):
        ok, msg = m.run_program(rid, "t", cmds)
        wait(lambda: not m.runners[rid].running)
        return ok, m.runners[rid].state

    def seen(v):
        return any(all(abs(a - b) < 0.05 for a, b in zip(q, v)) for q in moves)

    def idx(v):
        for i, q in enumerate(moves):
            if all(abs(a - b) < 0.05 for a, b in zip(q, v)):
                return i
        return -1

    for name, q in (("PA", QA), ("PB", QB)):
        orig(q, 50, 50)
        api.point_teach(rid, name)
    orig(list(m.settings.robot(rid).home_jpos), 50, 50)

    print("1. 경유점 없는데 경유 켬 → 사전검증에서 막음")
    r = api.point_save(rid, {"name": "PB", "via": True})
    check("경유 저장 (예전 True → HOME 경유점)", [x for x in r["points"][rid] if x["name"] == "PB"][0].get("via") == "@home")
    api.seq_save("VSEQ", {"rid": rid, "steps": [{"type": "home"}, {"type": "movel", "point": "PA", "dz": 50}, {"type": "movel", "point": "PA", "dz": 0},
                                               {"type": "movel", "point": "PA", "dz": 50}, {"type": "movel", "point": "PB", "dz": 50},
                                               {"type": "movel", "point": "PB", "dz": 0}, {"type": "movel", "point": "PB", "dz": 50}, {"type": "home"}]})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_VSEQ.py"), m.projects.context(rid))
    c = prog["commands"]
    types = [x["type"] for x in c]
    check("순서에 경유 명령 1개 (PB 진입 전)", types.count("via") == 1 and types.index("via") == 4 and c[4]["dir"] == "in", str(types))
    rep = validate_program(rb, resolve_ik(rb, c))
    check("경유점 없음 → 사전검증 실패", not rep["ok"] and "경유점이 없습니다" in json.dumps(rep, ensure_ascii=False))

    print("2. 경유점 넣고 순서 실행")
    ok, msg = cfg_set(home_via=[V1, V2], home_via_enabled=False, home_via_vel=20, home_via_acc=20)
    check("경유점 설정 (HOME 경유는 끈 채)", ok, msg)
    check("사전검증 통과", validate_program(rb, resolve_ik(rb, c))["ok"])
    dr = dry_run(rb, c)
    check("드라이런에 경유점", any(f.get("seg") == "via" for f in dr["frames"]))
    moves.clear()
    ok, msg = m.run_sequence(rid, "VSEQ")
    check("실행", ok, msg)
    wait(lambda: not m.runners[rid].running, 60)
    check("완료", not m.runners[rid].state.get("error"), str(m.runners[rid].state)[:200])
    check("PB 로 갈 때 V2 → V1 (HOME 쪽부터)", seen(V1) and seen(V2) and idx(V2) < idx(V1), str(moves))
    check("HOME 경유 끔 → 마지막 HOME 은 바로", moves[-1] == [round(x, 2) for x in m.settings.robot(rid).home_jpos] and idx(V1) < len(moves) - 1)

    print("3. 버튼 이동")
    run([{"type": "movej", "jpos": QA}])
    moves.clear()
    r = api.point_move_safe(rid, "PB")
    check("[안전 이동] PA → PB 실행", r["ok"], r.get("msg"))
    wait(lambda: not m.runners[rid].running, 60)
    check("들어갈 때 경유 V2 → V1", seen(V1) and seen(V2) and idx(V2) < idx(V1), str(moves))
    cp = rb.current_p()
    pb = [x for x in api.project_get()["points"][rid] if x["name"] == "PB"][0]["task"]
    check("PB 도착", max(abs(cp[i] - pb[i]) for i in range(3)) < 1.0)
    moves.clear()
    r = api.point_move_up(rid, "PB")
    wait(lambda: not m.runners[rid].running, 30)
    check("이미 PB 근처 → [위 N] 경유 생략", r["ok"] and not seen(V1) and not seen(V2), str(moves))
    moves.clear()
    r = api.point_move_safe(rid, "PA")
    check("[안전 이동] PB → PA 실행", r["ok"], r.get("msg"))
    wait(lambda: not m.runners[rid].running, 60)
    check("나올 때 경유 V1 → V2", seen(V1) and seen(V2) and idx(V1) < idx(V2), str(moves))
    moves.clear()
    r = api.point_move(rid, "PB", "movej", 0)
    wait(lambda: not m.runners[rid].running, 60)
    check("[관절 이동] 도 경유", r["ok"] and seen(V1) and seen(V2), str(moves))

    print("4. 끄면 경유 없음")
    api.point_save(rid, {"name": "PB", "via": False})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_VSEQ.py"), m.projects.context(rid))
    check("순서에서 경유 사라짐", "via" not in [x["type"] for x in prog["commands"]])

    print("5. 이름 붙인 경유점")
    ok, msg = cfg_set(vias=[{"name": "VUP", "q": V1}])
    check("경유점 VUP 등록", ok and m.settings.robot(rid).vias[0]["name"] == "VUP", msg)
    api.point_save(rid, {"name": "PB", "via": "VUP"})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_VSEQ.py"), m.projects.context(rid))
    vc = [x for x in prog["commands"] if x["type"] == "via"]
    check("순서에 VUP 경유", len(vc) == 1 and vc[0]["set"] == "VUP", str(vc))
    run([{"type": "home"}])
    moves.clear()
    ok, msg = m.run_sequence(rid, "VSEQ")
    wait(lambda: not m.runners[rid].running, 60)
    check("VUP(V1)만 거침", not m.runners[rid].state.get("error") and seen(V1) and not seen(V2), str(moves))
    api.point_save(rid, {"name": "PA", "via": "@home"})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_VSEQ.py"), m.projects.context(rid))
    vc = [(x["dir"], x["set"]) for x in prog["commands"] if x["type"] == "via"]
    check("PA(HOME 경유점) → PB(VUP): 나옴 @home → 들어감 VUP", vc == [("in", "@home"), ("out", "@home"), ("in", "VUP")], str(vc))
    run([{"type": "movej", "jpos": QA}])
    moves.clear()
    r = api.point_move_safe(rid, "PB")
    wait(lambda: not m.runners[rid].running, 60)
    check("버튼: PA 근처 → PB 는 @home 나옴(V1→V2) 뒤 VUP", r["ok"] and idx(V2) >= 0 and moves[-3:] and seen(V1), str(moves))
    api.point_save(rid, {"name": "PB", "via": "NOPE"})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_VSEQ.py"), m.projects.context(rid))
    rep = validate_program(rb, resolve_ik(rb, prog["commands"]))
    check("없는 경유점 이름 → 사전검증 실패", not rep["ok"] and "NOPE" in json.dumps(rep, ensure_ascii=False))
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
