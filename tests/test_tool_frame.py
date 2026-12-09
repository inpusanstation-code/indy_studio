"""
툴 방향 기준 이동 시험 (가상 로봇)
    python tests/test_tool_frame.py
  - 조그 [툴] 기준: 툴 Z+ 를 누르면 그리퍼가 향한 방향으로 움직임
  - 교시점 진입 방향 '툴 Z': 위 N · 관절 위 N · 안전 이동 · 순서(.py) 의 진입 단계가 툴 방향
  - 툴 방향 진입 지점이 도달 불가면 툴 방향으로 10 mm 씩 당겨서 (최소 20 mm) 감, 사전검증·드라이런 동일
"""
import math
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="tooltest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.jog import tool_to_base_rel  # noqa: E402
from core.sim_indy import uvw_to_rot, _mm  # noqa: E402
from core.executor import resolve_ik, validate_program  # noqa: E402
from core.dryrun import dry_run  # noqa: E402
from gui.api import Api  # noqa: E402
from program import pyfile  # noqa: E402
from program.commands import normalize_all  # noqa: E402
from program.palletizing import approach_of, tool_z_vector  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=20.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.03)
    return False


def near(a, b, tol=1.0):
    return a is not None and max(abs(a[i] - b[i]) for i in range(3)) < tol


def main():
    print("1. 툴 → 베이스 변환")
    p0 = [300, 0, 300, 0, 180, 0]                       # 툴이 아래를 봄
    d = tool_to_base_rel(p0, [0, 0, 10, 0, 0, 0])
    check("툴 Z+10 = 베이스 Z-10 (아래 보는 툴)", abs(d[2] + 10) < 1e-6 and abs(d[0]) < 1e-6, str(d))
    p1 = [300, 0, 300, 30, 150, 20]
    d = tool_to_base_rel(p1, [0, 0, 10, 0, 0, 0])
    z = tool_z_vector(p1)
    check("기울어진 툴: 툴 Z 방향으로 이동", all(abs(d[i] - 10 * z[i]) < 1e-6 for i in range(3)), str(d))
    d = tool_to_base_rel(p1, [0, 0, 0, 0, 0, 5])
    R = _mm(uvw_to_rot(*p1[3:]), uvw_to_rot(0, 0, 5))
    R2 = uvw_to_rot(*[p1[3 + i] + d[3 + i] for i in range(3)])
    check("툴 W 회전 = 툴 Z축 중심 회전", max(abs(R[i][j] - R2[i][j]) for i in range(3) for j in range(3)) < 1e-6)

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
    kin = rb.validator.kin

    def run(cmds):
        ok, msg = m.run_program(rid, "t", cmds)
        wait(lambda: not m.runners[rid].running, 30)
        return ok, msg

    # 기울어진 자세의 교시점 (관절값으로 만들어서 IK 가능한 자세)
    ph = kin.fk(list(m.settings.robot(rid).home_jpos))
    tgt = [ph[0] * 0.75, ph[1] * 0.75 + 60, ph[2] - 250, ph[3] - 25, ph[4] + 20, ph[5]]
    qT = kin.ik(tgt, list(m.settings.robot(rid).home_jpos))
    check("기울어진 시험 자세 IK", qT is not None, str(tgt))
    ok, msg = run([{"type": "movej", "jpos": qT}])
    check("시험 자세로 이동", ok and m.runners[rid].state.get("error") in (None, ""), str(m.runners[rid].state)[:200])
    api.point_teach(rid, "TILT")
    pt = [x for x in api.project_get()["points"][rid] if x["name"] == "TILT"][0]
    T = pt["task"]
    zt = tool_z_vector(T)
    check("교시점 툴이 기울어짐", abs(zt[2]) < 0.97, str([round(v, 2) for v in zt]))

    print("2. 조그 [툴] 기준")
    p_start = rb.current_p()
    msg = m.jogs[rid].start("task", 2, 1, False, "tool")
    check("툴 Z+ 조그 시작", msg == "", msg)
    end = time.time() + 0.6
    while time.time() < end:
        m.jogs[rid].keepalive()
        time.sleep(0.05)
    m.jogs[rid].stop()
    time.sleep(0.3)
    p_end = rb.current_p()
    mv = [p_end[i] - p_start[i] for i in range(3)]
    L = math.sqrt(sum(v * v for v in mv))
    cosang = sum(mv[i] * zt[i] for i in range(3)) / L if L > 1e-6 else 0
    check("툴 Z 방향으로 움직임", L > 5 and cosang > 0.99, f"L={L:.1f} cos={cosang:.3f}")
    check("자세(UVW)는 그대로", max(abs(((p_end[3 + i] - p_start[3 + i]) + 180) % 360 - 180) for i in range(3)) < 0.5)
    p_start = rb.current_p()
    m.jogs[rid].start("task", 2, 1, False, "base")
    end = time.time() + 0.4
    while time.time() < end:
        m.jogs[rid].keepalive()
        time.sleep(0.05)
    m.jogs[rid].stop()
    time.sleep(0.3)
    p_end = rb.current_p()
    check("[베이스] 는 그대로 수직", p_end[2] - p_start[2] > 5 and abs(p_end[0] - p_start[0]) < 0.5)

    print("3. 진입 방향 '툴 Z'")
    r = api.point_save(rid, {"name": "TILT", "approach_dir": "tool_z", "approach": 50})
    check("저장", r["ok"] and [x for x in r["points"][rid] if x["name"] == "TILT"][0]["approach_dir"] == "tool_z")
    A = approach_of(T, 50, "tool_z")
    run([{"type": "home"}])
    rr = api.point_move_up_joint(rid, "TILT")
    wait(lambda: not m.runners[rid].running, 30)
    check("[관절 툴 위] → 툴 방향 50 뒤", rr["ok"] and near(rb.current_p(), A), f"{rr.get('msg')} {rb.current_p()} {A}")
    run([{"type": "movel", "tpos": T}])
    rr = api.point_move_up(rid, "TILT")
    wait(lambda: not m.runners[rid].running, 30)
    check("[툴 위 N] 직선 → 툴 방향 50 뒤", rr["ok"] and near(rb.current_p(), A), f"{rr.get('msg')} {rb.current_p()}")
    run([{"type": "home"}])
    rr = api.point_move_safe(rid, "TILT")
    check("[안전 이동] 실행", rr["ok"], rr.get("msg"))
    seen = []
    wait(lambda: (seen.append(rb.current_p()) or True) and not m.runners[rid].running, 30)
    check("[안전 이동] 교시점 도착", near(rb.current_p(), T))
    check("[안전 이동] 진입 지점 거침", any(near(p, A, 3.0) for p in seen))

    print("4. 순서(.py) 진입 단계")
    api.seq_save("TOOLSEQ", {"rid": rid, "steps": [{"type": "movej", "point": "TILT", "dz": 40},
                                                   {"type": "movel", "point": "TILT", "dz": 40},
                                                   {"type": "movel", "point": "TILT", "dz": 0}]})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_TOOLSEQ.py"), m.projects.context(rid))
    c = prog["commands"]
    A40 = approach_of(T, 40, "tool_z")
    check("관절 진입 = 툴 방향 (ik_dir)", c[0].get("ik_dir") and near(c[0]["ik_tpos"], A40), str(c[0]))
    check("직선 진입 = 툴 방향", near(c[1]["tpos"], A40), str(c[1]["tpos"]))
    rep = validate_program(rb, resolve_ik(rb, c))
    check("사전검증 통과", rep["ok"], str(rep)[:200])
    dr = dry_run(rb, c)
    check("드라이런", dr.get("ok", True) and dr["frames"], str(dr)[:200])
    api.point_save(rid, {"name": "TILT", "approach_dir": "base_z"})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_TOOLSEQ.py"), m.projects.context(rid))
    c2 = prog["commands"]
    check("수직으로 바꾸면 .py 도 수직", "ik_dir" not in c2[0] and abs(c2[1]["tpos"][2] - (T[2] + 40)) < 1e-6 and
          abs(c2[1]["tpos"][0] - T[0]) < 1e-6)
    api.point_save(rid, {"name": "TILT", "approach_dir": "tool_z"})

    print("5. 툴 방향 진입 도달 불가 → 당겨서")
    ik0 = kin.ik
    lim = {"d": 35.0}

    def fake(t, s, *a, **k):          # 교시점에서 툴 방향 lim mm 넘게 떨어지면 도달 불가
        dd = math.dist(t[:3], T[:3])
        return None if dd > lim["d"] + 1e-6 and dd < 400 else ik0(t, s, *a, **k)
    kin.ik = fake
    try:
        res = resolve_ik(rb, normalize_all(c))
        check("40→30mm 로 낮춤 표시", "40→30mm" in res[0]["label"], res[0]["label"])
        p = kin.fk(res[0]["jpos"])
        check("실제 30mm 지점", near(p, approach_of(T, 30, "tool_z")), str(p))
        lim["d"] = 10
        try:
            resolve_ik(rb, normalize_all(c))
            check("하한(20) 밑이면 거부", False)
        except ValueError as e:
            check("하한(20) 밑이면 거부", "툴 방향" in str(e), str(e))
        run([{"type": "home"}])
        rr = api.point_move_safe(rid, "TILT")
        check("[안전 이동] 도 거부", not rr["ok"], rr.get("msg"))
        lim["d"] = 35
        rr = api.point_move_safe(rid, "TILT")
        check("[안전 이동] 50→30 낮춰 실행 + 안내", rr["ok"] and "50→30mm" in rr["msg"], rr.get("msg"))
        wait(lambda: not m.runners[rid].running, 30)
    finally:
        kin.ik = ik0
    check("교시점 도착", near(rb.current_p(), T))

    print("6. 툴 Z 점에서 다른 점으로 [안전 이동] → 먼저 툴 방향으로 빠짐 (수직 상승 아님)")
    # 수직 진입 점 FLAT: TILT 옆, 툴은 아래를 봄
    flat = [T[0] - 80, T[1], T[2] + 20, ph[3], ph[4], ph[5]]
    qF = kin.ik(flat, list(m.settings.robot(rid).home_jpos))
    check("FLAT 자세 IK", qF is not None, str(flat))
    run([{"type": "movej", "jpos": qF}])
    api.point_teach(rid, "FLAT")
    run([{"type": "movel", "tpos": approach_of(T, 50, "tool_z")}, {"type": "movel", "tpos": T}])
    check("TILT 에 있음", near(rb.current_p(), T))
    A50 = approach_of(T, 50, "tool_z")
    rr = api.point_move_safe(rid, "FLAT")
    check("[안전 이동 FLAT] 실행 + 이탈 안내", rr["ok"] and "툴 방향 50mm 이탈" in rr["msg"], rr.get("msg"))
    seen = []
    wait(lambda: (seen.append(rb.current_p()) or True) and not m.runners[rid].running, 30)
    check("TILT 의 툴 방향 50 지점을 거침", any(near(p, A50, 3.0) for p in seen))
    # 이탈 구간(교시점 → 50 mm)에서 툴 축 위에 있었는지: 중간 지점들의 축 이탈 거리
    zt2 = tool_z_vector(T)
    dev = []
    for p in seen:
        v = [p[i] - T[i] for i in range(3)]
        s = -sum(v[i] * zt2[i] for i in range(3))
        if 3 < s < 47:
            perp = [v[i] + s * zt2[i] for i in range(3)]
            dev.append(math.sqrt(sum(x * x for x in perp)))
    check("이탈은 툴 축을 따라 (수직 아님)", dev and max(dev) < 2.0, f"max {max(dev) if dev else None}")
    check("FLAT 도착", near(rb.current_p(), flat, 1.5), str(rb.current_p()))
    rr = api.point_move_safe(rid, "TILT")
    wait(lambda: not m.runners[rid].running, 30)
    check("수직 점(FLAT)에서 나갈 때는 이탈 단계 없음", rr["ok"] and "이탈" not in rr["msg"], rr.get("msg"))
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
