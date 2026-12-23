"""
색 조합 NG(color_ng) 시험 (2026-12-21) (가상 로봇 + 가상 PLC, 실기·카메라 불필요)
    python tests/test_k2_color.py
엔진·변속기·냉각팩(넣기 직전 작업 카메라)과 탱크(검사 카메라) 색이 다르면 비전 PASS 여도 D1074 = 2, 그 제품의 203 은 로봇 안 움직임.
"""
import shutil
import sys
import time

from test_k2_supply import FAIL, PASS, TMP, check, config, job, last, mk, setup, wait

from core import vision_seg


class Judge:                                   # 검사 카메라 흉내
    def __init__(self):
        self.result, self.colors, self.n = 1, {}, 0

    def stop(self):
        pass

    def judge(self, source="", asm_only=False, record=None):
        self.n += 1
        return {"result": self.result, "text": "PASS" if self.result == 1 else "NG", "msg": "시험", "parts": [], "colors": dict(self.colors),
                "color_code": 0}


class Work:                                    # 작업 카메라 흉내
    def __init__(self):
        self.col = {}

    def stop(self):
        pass

    def pack_layers(self, since=0.0):
        return dict(self.col)


def main():
    import core.vision as V
    print("0. 여러 장 투표 / 이번 JOB 사진만")
    w, b, u = "white", "black", "blue"
    L = lambda e, t, c: {"engine": e, "trans": t, "cool": c}
    check("과반", vision_seg.vote_layers([L(w, w, w), L(w, b, w), L(w, w, w)]) == L(w, w, w))
    check("과반 아니면 ?", vision_seg.vote_layers([L(w, w, w), L(w, b, w)]) == L(w, "?", w))
    v = V.Vision.__new__(V.Vision)
    v._layer_rows = [(10.0, L(b, b, b)), (20.0, L(w, w, w)), (21.0, {})]
    check("앞 JOB 사진 안 씀", v.pack_layers(15.0) == L(w, w, w) and v.pack_layers(30.0) == {})

    m, rid, k, files = setup()
    p, rd = m.plc, m.plc.read
    m.projects.program_dir = lambda pid=None: config.PROGRAM_DIR
    for key in ("vsn_req", "vsn_cycle_id", "vsn_recovery_seq", "vsn_check_id", "vsn_attempt", "vsn_ack", "vsn_ready", "vsn_done",
                "vsn_echo_cycle_id", "vsn_echo_check_id", "vsn_echo_attempt", "vsn_result"):
        setattr(k, key, config.K2_ST2_ADDR[key])
    k.check_enabled, k.check_mode = True, "vision"
    m.vision, m.vision2 = J, W = Judge(), Work()
    home = list(m.settings.robot(rid).home_jpos); q = list(home); q[0] += 3
    mk("t201", [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}])
    k.job_programs = {"201": "IndyProg_t201.py", "202": "", "203": "IndyProg_t201.py"}
    m.k2.refresh()
    c = m.k2.ch[rid]
    runs, why = [], [""]
    org = m.run_program
    m.run_program = lambda *a, **kw: (runs.append(a[1]), org(*a, **kw))[1]
    check("READY", wait(lambda: rd(k.job_ready) == 1))

    def chk(cyc, cid=1):
        wait(lambda: rd(k.vsn_ready) == 1)
        p.write(k.vsn_cycle_id, cyc); p.write(k.vsn_check_id, cid); p.write(k.vsn_attempt, 1); p.write(k.vsn_req, 1)
        wait(lambda: rd(k.vsn_done) == 1)
        r = rd(k.vsn_result)
        why[0] = next((x["msg"] for x in reversed(c.history) if "카메라 판정" in x["msg"]), "")
        p.write(k.vsn_ack, 1); wait(lambda: rd(k.vsn_done) == 0)
        p.write(k.vsn_req, 0); p.write(k.vsn_ack, 0); wait(lambda: rd(k.vsn_ready) == 1)
        return r

    def one(cyc, layers, cool, tank, vis=1, arrive=True):
        """도착 검사 → JOB 201 → 조립 후 검사. 반환 D1074"""
        if arrive:
            J.result, J.colors = 1, {}
            chk(cyc, 3)
        W.col = layers
        check(f"{cyc} JOB 201 DONE", job(m, k, rid, 201, cyc) == "DONE", last(m, rid))
        J.result, J.colors = vis, {"cool": cool, "tank": tank}
        return chk(cyc)

    print("1. 정상 / 섞임 / 탱크 다름")
    for i, col in enumerate((w, b, u)):
        check(f"모두 {col} → PASS", one(20 + i, L(col, col, col), col, col) == 1, why[0])
    check("냉각팩만 다름 → NG", one(30, L(w, w, b), b, w) == 2)
    check("이유에 색", "냉각팩 검정" in why[0], why[0])
    check("변속기만 다름 → NG", one(31, L(w, b, w), w, w) == 2 and "변속기 검정" in why[0], why[0])
    check("엔진만 다름 → NG", one(32, L(u, w, w), w, w) == 2)
    # 12/22 19:50: 작업 카메라 파랑·파랑·검정, 검사 카메라는 냉각팩 자리를 '파랑'으로 잘못 읽음 → 그래도 NG
    check("검사 카메라가 냉각팩을 탱크 색으로 잘못 읽어도 NG", one(34, L(u, u, b), u, u) == 2 and "냉각팩 검정" in why[0], why[0])
    # 12/22 19:58: 작업 카메라가 검정 냉각팩을 파랑으로 잘못 읽고, 검사 카메라는 검정 → NG
    check("작업 카메라가 잘못 읽어도 검사 카메라가 다른 색이면 NG", one(35, L(u, u, u), b, u) == 2 and "검사 카메라 냉각팩 검정" in why[0], why[0])
    check("파랗게 비친 검정은 검정", vision_seg.paint([31, 18, 3], blue_min=vision_seg.LAYER_BLUE_MIN) == "black"
          and vision_seg.paint([45, 28, 13], blue_min=vision_seg.LAYER_BLUE_MIN) == "black"
          and vision_seg.paint([64, 35, 16], blue_min=vision_seg.LAYER_BLUE_MIN) == "blue")
    check("팩은 같고 탱크만 다름 → NG", one(33, L(w, w, w), w, u) == 2 and "탱크 파랑" in why[0], why[0])

    print("2. 색 NG 제품의 203: 로봇 안 움직이고 DONE, 재검사도 NG")
    check("NG", one(40, L(w, b, w), w, w) == 2)
    n = len(runs)
    check("203 DONE", job(m, k, rid, 203, 40) == "DONE", last(m, rid))
    check("로봇 안 움직임", len(runs) == n, runs[n:])
    check("오류 비트 0", rd(k.job_error) == 0)
    check("재검사 NG", chk(40) == 2)
    J.colors = {"cool": "?", "tank": "?"}
    check("재검사에서 색을 못 읽어도 NG", chk(40) == 2)

    print("3. 다음 제품은 영향 없음")
    check("PASS", one(41, L(w, w, w), w, w) == 1, why[0])
    check("기록 지움", c.color_bad is None)

    print("4. 못 읽은 색은 NG 로 만들지 않음")
    check("모두 ?", one(50, L("?", "?", "?"), "?", "?") == 1)
    check("변속기 ? 나머지 같음", one(51, L(w, "?", w), w, w) == 1)
    check("작업 카메라 못 봄, 냉각팩·탱크 같음", one(52, {}, b, b) == 1)
    check("작업 카메라 못 봄, 냉각팩·탱크 다름 → NG", one(53, {}, b, w) == 2)

    print("5. 비전이 이미 NG (팩 없음 등): 검사 카메라의 냉각팩 색은 안 씀 → 203 은 평소대로")
    check("NG", one(60, L(w, w, w), b, w, vis=2) == 2 and c.color_bad is None, why[0])
    n = len(runs)
    job(m, k, rid, 203, 60)
    check("203 로봇 움직임", len(runs) == n + 1)

    print("6. 다른 결과·끔")
    check("조립불량 4 는 그대로", one(70, L(w, b, w), w, w, vis=4) == 4)
    k.color_ng = 0
    check("끄면 비전 결과 그대로 (PASS로 보냄)", one(71, L(w, b, w), w, w) == 1)
    check("끄면 섞였다는 기록은 남김", any("PASS로 보냄" in x["msg"] for x in c.history), [x["msg"] for x in c.history][-3:])
    k.color_ng = 1
    check("도착 검사는 색 안 봄", one(72, L(w, b, w), w, w) == 2 and (setattr(J, "result", 1), chk(73, 3))[1] == 1)

    print("8. 색 혼합 재작업 켬 (2026-12-23), 실제 교시점·경유점·안전 한계로")
    import json as _j
    import os as _o
    from core import executor as X
    from core.project import IoTable, PointTable
    root = _o.path.dirname(_o.path.dirname(_o.path.abspath(__file__)))
    prj = _j.load(open(_o.path.join(root, "projects", "K2_ST2", "project.json"), encoding="utf-8"))
    real = next(r for r in _j.load(open(_o.path.join(root, "settings.json"), encoding="utf-8"))["robots"] if r["rid"] == rid)
    rc = m.settings.robot(rid)
    old_via = (rc.home_via_enabled, rc.home_via, rc.vias)
    import r2_kin
    m.disconnect(rid)
    r2_kin.use()                                        # 가상 로봇 팔 치수를 실제 R2 로
    rc.tcp = list(real["tcp"])                          # 공구 길이가 없으면 자세·도달거리 계산이 실제와 다름
    for a_, v_ in real["safety"].items():
        setattr(rc.safety, a_, v_)
    ok_, msg_ = m.connect(rid)
    check("실제 공구·안전 한계로 다시 연결", ok_, msg_)
    rc.home_via_enabled, rc.home_via, rc.vias = real["home_via_enabled"], real["home_via"], real["vias"]
    PTx = PointTable({x["name"]: {"name": x["name"], "joint": x["joint"], "task": x["task"], "approach": x.get("approach"),
                                  "approach_dir": x.get("approach_dir") or "base_z", "via": x.get("via") or "", "vision_guide": bool(x.get("vision_guide"))}
                      for x in prj["points"]["R2"]})
    ctx0, gw = m.projects.context, m.k2
    held, cam, org_held, org_cam = [(True, "시험")], [""], gw._pull_held, gw._pull_cam
    gw._pull_held, gw._pull_cam = (lambda c: held[0]), (lambda: cam[0])
    m.projects.context = lambda r=None: {"PT": PTx, "IO": IoTable()}
    old_k = (k.jig_mode, k.slide_end_mode, dict(k.job_timeouts_ms))
    P, D, B, I, H = "JOB203 섞인 팩 빼기", "JOB203 섞인 팩 버리기", "JOB203 도로 내려놓기", "넣기", "JOB203 시간 모자람 → HOME"
    try:
        # 모든 단계의 이동 자세: 사전검증 통과 + 교시 자세와 같은 팔 모양 (J2 뒤집힘 없음)
        rob = m.robots[rid]
        full = gw._pull_cmds(c, "pull") + gw._pull_cmds(c, "drop")
        rs = X.unwrap_joints(rob, X.resolve_ik(rob, full))
        rep = X.validate_program(rob, rs)
        check("빼기+버리기 사전검증", rep["ok"], str(rep)[:600])
        check("뒤집힌 자세 없음", all(abs(x["jpos"][1]) < 90 and abs(x["jpos"][3]) < 60 for x in rs if x["type"] == "movej"), [x["jpos"] for x in rs if x["type"] == "movej"])
        check("도로 내려놓기 사전검증", X.validate_program(rob, X.unwrap_joints(rob, X.resolve_ik(rob, gw._pull_cmds(c, "pull") + gw._pull_cmds(c, "back"))))["ok"])
        typ = [(x["type"], x.get("action") or x.get("set") or x.get("label")) for x in gw._pull_cmds(c, "pull")]
        check("경유점 tank 로 들어감", ("via", "tank") in typ, typ)
        bk = gw._pull_cmds(c, "back")
        n_off = next(i for i, x in enumerate(bk) if x["type"] == "vacuum")
        check("도로 내려놓기: TANK_PULL 까지 내려간 뒤 흡착 끔", bk[n_off - 1]["type"] == "movel" and bk[n_off - 1]["tpos"][2] == PTx["TANK_PULL"]["task"][2], bk)
        check("NG_DROP 은 버릴 때만", not any("NG_DROP" in str(x) for x in bk))

        for nm in ("JOB200_PACK_WHITE", "JOB201_TANK_INSERT_WHITE"):
            mk("SEQ_" + nm, [{"type": "home"}, {"type": "movej", "jpos": q, "vel": 60}, {"type": "home"}])
        k.jig_mode, k.slide_end_mode = "on", "stop"
        k.job_timeouts_ms = {**old_k[2], "203": 115000}
        J.result = 1

        def mixed(cyc):
            c.jig_job = None
            gw._jig_set(rid, 1, "full")
            r = one(cyc, L(w, b, w), w, w)
            runs.clear()
            W.col = L(w, w, w)
            return r
        k.color_rework = 0
        check("끔: NG", mixed(89) == 2)
        check("끔: 로봇 안 움직임", job(m, k, rid, 203, 89) == "DONE" and not runs, runs)

        k.color_rework = 1
        check("켬: NG", mixed(90) == 2, why[0])
        check("203 DONE", job(m, k, rid, 203, 90, 120) == "DONE", last(m, rid))
        check("빼기 → 버리기 → 조립 → 투입", len(runs) in (2, 3, 4) and runs[:2] == [P, D] and B not in runs, runs)
        hs = [x["msg"] for x in c.history]
        check("조립 뒤 투입", any("먼저 조립" in x for x in hs) and any("이어서 투입" in x for x in hs), hs[-12:])
        check("버린 뒤 HOME 안 거치고 바로 조립", gw._pull_cmds(c, "drop")[-1]["type"] == "movel" and not any("HOME 거쳐서" in x for x in hs)
              and "HOME 건너뜀" in runs[2], runs)
        t_ = next((x for x in hs if "재작업 시간" in x), "")
        check("구간별 시간 기록", all(n in t_ for n in ("빼기", "들림 확인", "버리기", "조립", "투입", "끝까지 함")), t_)
        J.colors = {"cool": w, "tank": w}
        check("재검사 PASS", chk(90) == 1, why[0])

        check("NG", mixed(91) == 2)
        held[0] = (False, "안 보임")
        check("못 뺌 → DONE", job(m, k, rid, 203, 91, 120) == "DONE", last(m, rid))
        check("도로 내려놓고 새 팩 안 넣음", runs == [P, B], runs)
        check("도로 내려놓기 시간 기록", any("재작업 시간" in x["msg"] and "도로 내려놓기" in x["msg"] for x in c.history))
        J.colors = {"cool": w, "tank": w}
        check("재검사 NG", chk(91) == 2)
        held[0] = (True, "시험")

        check("NG", mixed(92) == 2)
        gw.PULL_INSERT_NEED_S = 9999
        check("시간 모자람 → DONE", job(m, k, rid, 203, 92, 120) == "DONE", last(m, rid))
        check("투입 안 하고 HOME", runs[-1] == H and runs[:2] == [P, D], runs)
        check("새 팩은 지그에 남음", gw._jig_of(rid, 1) == "full", gw._jig_of(rid, 1))
        J.colors = {"cool": w, "tank": w}
        check("재검사: 카메라 PASS 여도 NG", chk(92) == 2)
        del gw.PULL_INSERT_NEED_S

        check("NG", mixed(93) == 2)
        k.job_timeouts_ms = {**k.job_timeouts_ms, "203": 1500}
        check("제한시간 넘김 → 멈추고 오류", job(m, k, rid, 203, 93, 60) == "ERROR", last(m, rid))
        check("멈춘 구간 시간 기록", any("재작업 시간" in x["msg"] and "멈춘 구간" in x["msg"] for x in c.history), [x["msg"] for x in c.history][-6:])
        k.job_timeouts_ms = {**k.job_timeouts_ms, "203": 115000}
        wait(lambda: rd(k.job_ready) == 1)
        check("NG", mixed(95) == 2)
        cam[0] = "작업 카메라 꺼짐"
        check("카메라 꺼짐 → 로봇 안 움직임", job(m, k, rid, 203, 95) == "DONE" and not runs, runs)
        cam[0] = ""
        nd = PTx.pop("NG_DROP")
        check("NG", mixed(94) == 2)
        check("NG_DROP 없음 → 로봇 안 움직임", job(m, k, rid, 203, 94) == "DONE" and not runs, runs)
        PTx["NG_DROP"] = nd
    finally:
        m.projects.context, gw._pull_held, gw._pull_cam = ctx0, org_held, org_cam
        k.color_rework, (k.jig_mode, k.slide_end_mode, k.job_timeouts_ms) = 0, old_k
        rc.home_via_enabled, rc.home_via, rc.vias = old_via

    print("7. 실제 판정기: 화면(last)·사진 이름·검사 기록이 모두 NG (12/21 13:16 검정 탱크 + 파란 냉각팩)")
    import os
    import numpy as np
    vis = V.Vision(os.path.join(TMP, "비전"), lambda *a, **k: (None, "없음"))

    class Cam:
        running, error = True, ""

        def fresh(self, *a):
            return np.zeros((720, 1280, 3), np.uint8)

        def stop(self):
            pass
    vis.cam = Cam()
    vis.icfg.update(settle_s=0, still_timeout_s=0)
    ok = {"result": 1, "msg": "정상", "parts": [{"name": "부품1", "ok": True}]}
    jm, V.judge_multi, vis._top_colors = V.judge_multi, (lambda *a: dict(ok)), (lambda f, r=None: {"cool": u, "tank": b})
    vis.ref = np.zeros((720, 1280, 3), np.uint8)
    m.vision = vis
    c.layers = {"cycle": 80, "colors": L(b, b, u)}
    try:
        check("D1074 = 2", chk(80) == 2, why[0])
        check("화면 표시 NG + 이유", vis.last["text"] == "NG" and "냉각팩 파랑" in vis.last["msg"], vis.last)
        res = os.listdir(os.path.join(TMP, "비전", "results"))
        check("판정 사진 이름 NG", len(res) == 1 and res[0].endswith("_NG.jpg"), res)
        q0 = vis.checks.list()[-1]["requests"][-1]
        check("검사 기록 판정 NG", q0["vision_result"] == 2 and q0["result"] == 2 and "냉각팩 파랑" in q0["vision_msg"], q0)
        c.layers, c.color_bad = {"cycle": 81, "colors": L(b, b, b)}, None
        vis._top_colors = lambda f, r=None: {"cool": b, "tank": b}
        check("같은 색은 PASS 그대로", chk(81) == 1 and vis.last["text"] == "PASS", vis.last)
        c.sup_miss = {"cycle": 82, "color": 1}
        check("투입 안 한 제품도 화면 NG", chk(82) == 2 and vis.last["text"] == "NG", vis.last)
    finally:
        V.judge_multi = jm

    m.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패 {FAIL}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
