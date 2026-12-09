"""
TCP (흡착 파이프 끝) 시험 (가상 로봇)
    python tests/test_tcp.py
  - TCP 변환 / 4점(피벗) 측정 계산
  - TCP 저장 → 교시점 좌표 자동 환산, 관절값·실제 위치 그대로 (기존 순서 그대로 동작)
  - 현재 좌표·직선 이동·조그(툴 회전은 파이프 끝 중심)가 파이프 끝 기준
"""
import math
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="tcptest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.tcp import convert, flange_to_tcp, pivot_solve, tcp_to_flange  # noqa: E402
from core.sim_indy import uvw_to_rot  # noqa: E402
from gui.api import Api  # noqa: E402
from program.palletizing import tool_z_vector  # noqa: E402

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


def dpos(a, b):
    return max(abs(a[i] - b[i]) for i in range(3))


def dq(a, b):
    return max(abs(a[i] - b[i]) for i in range(6))


def jog(m, rid, mode, ax, d, frame, sec):
    m.jogs[rid].start(mode, ax, d, False, frame)
    end = time.time() + sec
    while time.time() < end:
        m.jogs[rid].keepalive()
        time.sleep(0.05)
    m.jogs[rid].stop()
    time.sleep(0.3)


def main():
    TC = [0.0, 0.0, 150.0, 0.0, 0.0, 0.0]
    print("1. 변환·피벗 계산")
    pf = [300.0, 50.0, 400.0, 170.0, 10.0, 30.0]
    pt = flange_to_tcp(pf, TC)
    z = tool_z_vector(pf)
    check("TCP = 플랜지 + 툴 Z 150", all(abs(pt[i] - (pf[i] + 150 * z[i])) < 1e-6 for i in range(3)))
    back = tcp_to_flange(pt, TC)
    check("역변환", dpos(back, pf) < 1e-6 and all(abs(((back[3 + i] - pf[3 + i]) + 180) % 360 - 180) < 1e-6 for i in range(3)))
    t2 = [5.0, -3.0, 120.0, 0.0, 90.0, 0.0]
    check("방향 있는 TCP 왕복", dpos(tcp_to_flange(flange_to_tcp(pf, t2), t2), pf) < 1e-6)
    P = [400.0, 0.0, 200.0]
    poses = []
    for uvw in ([180, 0, 0], [160, 15, 20], [200, -10, -30], [170, 25, 60], [190, -20, 120]):
        R = uvw_to_rot(*uvw)
        poses.append([P[i] - sum(R[i][k] * [3.0, -2.0, 150.0][k] for k in range(3)) for i in range(3)] + list(map(float, uvw)))
    t, Pp, rms = pivot_solve(poses)
    check("피벗 계산 = TCP (3, -2, 150)", t and abs(t[0] - 3) < 0.05 and abs(t[1] + 2) < 0.05 and abs(t[2] - 150) < 0.05 and rms < 0.05, str((t, rms)))
    t, _, _ = pivot_solve([poses[0], [p + 0.01 for p in poses[0]], poses[0], poses[0]])
    check("자세 차이 작으면 거부", t is None)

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
    home = list(m.settings.robot(rid).home_jpos)

    def run(cmds):
        ok, msg = m.run_program(rid, "t", cmds)
        wait(lambda: not m.runners[rid].running, 30)
        return ok, m.runners[rid].state

    print("2. 기존 교시점 (TCP 0)")
    ph = kin.fk(home)
    tgt = [ph[0] * 0.75, ph[1] * 0.75 + 60, ph[2] - 300, ph[3] - 20, ph[4] + 15, ph[5]]
    qA = kin.ik(tgt, home)
    run([{"type": "movej", "jpos": qA}])
    api.point_teach(rid, "PICK")
    tgt2 = [tgt[0] + 60, tgt[1] - 40, tgt[2] + 20, tgt[3] + 10, tgt[4], tgt[5]]
    qB = kin.ik(tgt2, qA)
    run([{"type": "movej", "jpos": qB}])
    api.point_teach(rid, "PLACE")
    pts0 = {x["name"]: x for x in api.project_get()["points"][rid]}
    api.seq_save("JOBX", {"rid": rid, "steps": [{"type": "movej", "point": "PICK"}, {"type": "movel", "point": "PLACE", "dz": 0},
                                                {"type": "movel", "point": "PICK", "dz": 0}]})

    print("3. TCP 저장 → 교시점 환산")
    r = api.tcp_save(rid, TC)
    check("저장", r["ok"], r.get("msg"))
    pts = {x["name"]: x for x in r["points"][rid]}
    check("관절값 그대로", pts["PICK"]["joint"] == pts0["PICK"]["joint"] and pts["PLACE"]["joint"] == pts0["PLACE"]["joint"])
    exp = flange_to_tcp(pts0["PICK"]["task"], TC)
    check("좌표 = 파이프 끝 기준으로 환산", dpos(pts["PICK"]["task"], exp) < 0.01, f'{pts["PICK"]["task"]} {exp}')
    check("FK(관절값) = 새 좌표", dpos(kin.fk(pts["PICK"]["joint"]), pts["PICK"]["task"]) < 0.05)
    check("현재 좌표 = 파이프 끝", dpos(rb.current_p(), flange_to_tcp(rb.flange_p(), TC)) < 0.01)
    check("다시 불러도 두 번 환산 안 함", dpos({x["name"]: x for x in api.project_get()["points"][rid]}["PICK"]["task"], exp) < 0.01)

    print("4. 기존 순서 그대로 동작")
    run([{"type": "home"}])
    ok, msg = m.run_sequence(rid, "JOBX")
    check("JOBX 실행", ok, msg)
    seen = []
    wait(lambda: (seen.append(rb.current_q()) or True) and not m.runners[rid].running, 40)
    check("끝 = PICK 관절값", dq(rb.current_q(), pts0["PICK"]["joint"]) < 0.2, str(m.runners[rid].state)[:200])
    check("PLACE 도 같은 관절값으로 거침", any(dq(q, pts0["PLACE"]["joint"]) < 0.3 for q in seen if q))

    print("5. 조그: 파이프 끝 기준")
    p0 = rb.current_p()
    jog(m, rid, "task", 5, 1, "tool", 0.8)              # 툴 W (파이프 축) 회전
    p1 = rb.current_p()
    check("툴 W 회전: 파이프 끝 위치 고정", dpos(p0, p1) < 1.0 and abs(((p1[5] - p0[5]) + 180) % 360 - 180) + abs(((p1[3] - p0[3]) + 180) % 360 - 180) > 2,
          f"{p0} {p1}")
    p0 = rb.current_p()
    jog(m, rid, "task", 3, 1, "tool", 0.8)              # 툴 U 회전 (파이프 기울이기)
    p1 = rb.current_p()
    check("툴 U 회전: 파이프 끝 중심으로 기울어짐", dpos(p0, p1) < 1.0 and dpos(rb.flange_p(), tcp_to_flange(p0, TC)) > 2, f"{p0} {p1}")
    p0 = rb.current_p()
    zt = tool_z_vector(p0)
    jog(m, rid, "task", 2, 1, "tool", 0.5)
    p1 = rb.current_p()
    mv = [p1[i] - p0[i] for i in range(3)]
    L = math.sqrt(sum(v * v for v in mv))
    check("툴 Z+: 파이프 방향으로", L > 5 and sum(mv[i] * zt[i] for i in range(3)) / L > 0.99, f"L={L:.1f}")
    p0 = rb.current_p()
    jog(m, rid, "task", 4, 1, "base", 0.6)              # 베이스 V 회전도 파이프 끝 중심
    check("베이스 회전도 파이프 끝 중심", dpos(p0, rb.current_p()) < 1.0)

    print("6. 직선 이동·교시")
    run([{"type": "movel", "tpos": pts["PLACE"]["task"]}])
    check("movel 파이프 끝 좌표 → 그 자세", dq(rb.current_q(), pts0["PLACE"]["joint"]) < 0.3 and dpos(rb.current_p(), pts["PLACE"]["task"]) < 0.5)
    r = api.point_teach(rid, "NEWP")
    np_ = [x for x in r["points"][rid] if x["name"] == "NEWP"][0]
    check("교시 = 파이프 끝 좌표", dpos(np_["task"], rb.current_p()) < 0.05)

    print("6b. TCP 확인 동작")
    p0 = rb.current_p()
    pf0 = rb.flange_p()
    rr = api.tcp_test(rid, 10, 20)
    check("확인 동작 시작", rr["ok"], rr.get("msg"))
    tips, fls = [], []
    wait(lambda: (tips.append(rb.current_p()) or fls.append(rb.flange_p()) or True) and not m.runners[rid].running, 60)
    st = m.runners[rid].state
    check("끝까지 실행", not st.get("error"), str(st)[:200])
    check("끝점이 한 점에 머묾 (1 mm 안)", max(dpos(t, p0) for t in tips if t) < 1.0, str(max(dpos(t, p0) for t in tips if t)))
    check("손목(플랜지)은 크게 움직임", max(dpos(f, pf0) for f in fls if f) > 20, str(max(dpos(f, pf0) for f in fls if f)))
    check("원위치", dpos(rb.current_p(), p0) < 0.5)

    print("7. 4점 측정 (화면 기능)")
    TRUE = [2.0, 1.0, 150.0]
    P = rb.current_p()[:3]
    api.tcp_pivot(rid, "clear")
    n_ok = 0
    for duvw in ([0, 0, 0], [15, 0, 0], [0, 15, 0], [-12, -10, 40], [10, -12, -50]):
        base = flange_to_tcp(rb.flange_p(), [0, 0, 0, 0, 0, 0])
        uvw = [pts0["PLACE"]["task"][3 + i] + duvw[i] for i in range(3)]
        R = uvw_to_rot(*uvw)
        pf = [P[i] - sum(R[i][k] * TRUE[k] for k in range(3)) for i in range(3)] + uvw
        q = rb.indy.inverse_kin(pf, rb.current_q())
        q = q.get("jpos") if isinstance(q, dict) else q
        if q:
            run([{"type": "movej", "jpos": q}])
            rr = api.tcp_pivot(rid, "add")
            n_ok += rr["ok"]
    rr = api.tcp_pivot(rid, "calc")
    t = rr.get("tcp_xyz")
    check("측정 4개 이상", n_ok >= 4, str(n_ok))
    check("계산 = 실제 파이프 끝 (2, 1, 150)", rr["ok"] and t and dpos(t, TRUE) < 0.2, rr.get("msg"))

    print("8. 0 으로 되돌리기")
    r = api.tcp_save(rid, [0, 0, 0, 0, 0, 0])
    pts2 = {x["name"]: x for x in r["points"][rid]}
    check("원래 좌표로 복원", dpos(pts2["PICK"]["task"], pts0["PICK"]["task"]) < 0.02)
    check("settings 에 저장", config.SettingsStore().load().robots[[x.rid for x in m.settings.data.robots].index(rid)].tcp == [0.0] * 6)
    check("범위 검사", not api.tcp_save(rid, [0, 0, 900, 0, 0, 0])["ok"])
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
