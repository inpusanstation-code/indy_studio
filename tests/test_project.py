"""
프로젝트 프로필 시험 (가상 로봇 + 가상 PLC, 실기 불필요)
    python tests/test_project.py
  - 프로필 만들기·전환 시 설정(K2·신호)과 프로그램 폴더가 바뀜
  - 교시점(PT)·신호 이름(IO)·움직임 순서 → .py 자동 생성
  - 교시점을 다시 찍으면 파일 수정 없이 다음 실행에 반영
  - 순서 파일을 K2 JOB 에 연결해 PLC 요청으로 실행, 센서 대기(wait_plc) 동작
"""
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="projtest_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP                       # 공정 로그(logs/events)도 임시 폴더로
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")

from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402
from program import pyfile  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def wait(cond, t=15.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    m.settings.robot(rid).simulation = True
    m.settings.robot(rid).enabled = True
    m.settings.save()

    print("1. 프로필 만들기")
    r = api.project_create("K2 ST2", "시험", "current", True)
    check("만들고 활성화", r["ok"] and r["active"] == "K2_ST2", r.get("msg"))
    check("프로그램 폴더 = 프로필 폴더", config.program_dir().endswith(os.path.join("K2_ST2", "programs")))
    r = api.project_create("다른 라인", "", "blank", False)
    check("두 번째 프로필(비활성)", r["ok"] and r["active"] == "K2_ST2" and len(r["list"]) == 2)

    print("2. 교시점")
    ok, _ = m.connect(rid)
    check("가상 로봇 연결", ok)
    home = list(m.settings.robot(rid).home_jpos)
    r = api.point_teach(rid, "PICK")
    check("현재 위치 교시", r["ok"] and r["points"][rid][0]["joint"] is not None, r.get("msg"))
    p0 = list(r["points"][rid][0]["task"])
    p0[0] *= 0.7; p0[1] *= 0.7; p0[2] -= 150                 # HOME 은 도달 한계 근처 → 안쪽 아래로
    api.point_save(rid, {"name": "PICK", "task": p0})
    place = list(p0); place[1] += 40
    r = api.point_save(rid, {"name": "PLACE", "desc": "놓기", "task": place, "joint": None})
    check("좌표 직접 입력", r["ok"])
    r = api.point_save(rid, {"name": "NOTYET", "desc": "아직 교시 안 함"})
    check("빈 교시점 추가", r["ok"])
    check("이름 규칙 검사", not api.point_save(rid, {"name": "1잘못"})["ok"])

    print("3. 신호 이름 + 순서")
    r = api.io_names_save({"PART_OK": {"source": "plc", "address": "m260", "desc": "센서"},
                           "EMPTY": {"source": "plc", "address": ""}})
    check("신호 저장 (주소 대문자)", r["ok"] and r["io_names"]["PART_OK"]["address"] == "M260")
    steps = [{"type": "home"}, {"type": "speed", "vel": 50, "acc": 50},
             {"type": "movel", "point": "PICK", "dz": 20}, {"type": "movel", "point": "PICK"},
             {"type": "vacuum", "action": "on"}, {"type": "movel", "point": "PICK", "dz": 20},
             {"type": "wait_sig", "signal": "PART_OK", "value": 1, "timeout": 5},
             {"type": "movel", "point": "PLACE", "dz": 20}, {"type": "movel", "point": "PLACE"},
             {"type": "vacuum", "action": "off"}, {"type": "set_sig", "signal": "PART_OK", "value": 0},
             {"type": "home"}]
    r = api.seq_save("JOB_TEST", {"rid": rid, "desc": "시험", "steps": steps})
    check("순서 저장 → 파일", r["ok"] and os.path.exists(os.path.join(config.program_dir(), "IndyProg_SEQ_JOB_TEST.py")), r.get("msg"))
    check("없는 교시점 거부", not api.seq_save("BAD", {"rid": rid, "steps": [{"type": "movel", "point": "NOPE"}]})["ok"])
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_JOB_TEST.py"), m.projects.context(rid))
    mv = [c for c in prog["commands"] if c["type"] == "movel"]
    check("PT 값으로 변환 (+Z20)", abs(mv[0]["tpos"][2] - (p0[2] + 20)) < 1e-6 and mv[3]["tpos"][1] == place[1])
    check("IO 주소 변환", any(c["type"] == "wait_plc" and c["device"] == "M260" for c in prog["commands"]))
    api.seq_save("USE_NOTYET", {"rid": rid, "steps": [{"type": "movej", "point": "NOTYET"}]})
    r = api.import_program("IndyProg_SEQ_USE_NOTYET.py", rid)
    check("교시 안 된 점 → 이름 있는 오류", (not r["ok"]) and "NOTYET" in r["msg"], r.get("msg"))
    api.seq_save("USE_EMPTY", {"rid": rid, "steps": [{"type": "set_sig", "signal": "EMPTY", "value": 1}]})
    r = api.import_program("IndyProg_SEQ_USE_EMPTY.py", rid)
    check("주소 빈 신호 → 오류", (not r["ok"]) and "EMPTY" in r["msg"], r.get("msg"))

    print("4. 순서를 K2 JOB 으로 실행 (센서 대기 포함)")
    rc = m.settings.robot(rid)
    k = rc.k2
    d = api.get_settings()["settings"]["robots"][1]
    d["k2"]["enabled"] = True
    d["k2"]["job_programs"] = {"201": "IndyProg_SEQ_JOB_TEST.py", "202": ""}
    check("K2 설정 저장", api.save_robot(rid, d)["ok"])
    plc = m.plc
    check("READY", wait(lambda: plc.read(k.job_ready) == 1))
    plc.write(k.cycle_id, 11); plc.write(k.job_code, 201); plc.write(k.job_req, 1)
    check("BUSY", wait(lambda: plc.read(k.job_busy) == 1))
    time.sleep(1.0)
    check("센서 대기 중 (DONE 아직)", plc.read(k.job_done) == 0 and m.runners[rid].running)
    plc.write("M260", 1)
    check("센서 ON → DONE", wait(lambda: plc.read(k.job_done) == 1, 30))
    check("set_sig 로 M260=0", plc.read("M260") == 0)
    plc.write(k.job_req, 0)
    wait(lambda: plc.read(k.job_done) == 0)

    print("5. 교시점 다시 찍기 → 파일 수정 없이 반영")
    newp = list(place); newp[0] += 15
    api.point_save(rid, {"name": "PLACE", "task": newp})
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_JOB_TEST.py"), m.projects.context(rid))
    mv = [c for c in prog["commands"] if c["type"] == "movel"]
    check("새 좌표 사용", abs(mv[3]["tpos"][0] - newp[0]) < 1e-6)
    r = api.point_save(rid, {"orig": "PLACE", "name": "PLACE_A"})
    check("이름 바꾸면 순서도 따라감", r["ok"] and r["sequences"]["JOB_TEST"]["steps"][7]["point"] == "PLACE_A", r.get("msg"))
    check("순서에서 쓰는 점은 삭제 거부", not api.point_delete(rid, "PICK")["ok"])

    print("5b. 백업 저장·불러오기, 파일 내보내기·가져오기")
    r = api.project_snapshot_save("교시 완료")
    check("백업 저장", r["ok"] and len(r["snapshots"]) == 1 and r["snapshots"][0]["memo"] == "교시 완료", r.get("msg"))
    before = [x["task"] for x in r["points"][rid] if x["name"] == "PICK"][0]
    api.point_save(rid, {"name": "PICK", "task": [0, 0, 0, 0, 0, 0]})
    r = api.project_snapshot_restore(r["snapshots"][0]["file"])
    after = [x["task"] for x in r["points"][rid] if x["name"] == "PICK"][0]
    check("불러오기로 좌표 복원", r["ok"] and after == before, r.get("msg"))
    check("불러오기 전 자동 백업", len(r["snapshots"]) == 2)
    auto_fn = [x["file"] for x in r["snapshots"] if "자동" in x["file"]][0]
    r = api.project_snapshot_delete(auto_fn)
    check("백업 삭제", r["ok"] and len(r["snapshots"]) == 1 and r["snapshots"][0]["memo"] == "교시 완료", r.get("msg"))
    check("폴더 밖 파일 삭제 거부", not api.project_snapshot_delete("../project.json")["ok"])
    exp = os.path.join(TMP, "exp.json")
    r = api.project_export(exp)
    check("파일로 내보내기", r["ok"] and os.path.exists(exp))
    r = api.project_import(exp)
    newid = [p["id"] for p in r["list"] if p["id"] not in ("K2_ST2", "다른_라인")]
    check("가져오기 → 새 프로필", r["ok"] and len(newid) == 1 and r["active"] == "K2_ST2", r.get("msg"))
    imp = m.projects.load(newid[0])
    check("가져온 프로필에 교시점·순서·파일", len(imp["points"][rid]) == 3 and "JOB_TEST" in imp["sequences"] and
          os.path.exists(os.path.join(m.projects.program_dir(newid[0]), "IndyProg_SEQ_JOB_TEST.py")))
    api.project_archive(newid[0])

    print("5c. 진입 높이 일괄 설정")
    r = api.project_approach(60, True)
    check("일괄 적용", r["ok"] and r["approach_mm"] == 60 and
          r["sequences"]["JOB_TEST"]["steps"][2]["dz"] is None and r["sequences"]["JOB_TEST"]["steps"][3]["dz"] == 0, r.get("msg"))
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_JOB_TEST.py"), m.projects.context(rid))
    mv = [c for c in prog["commands"] if c["type"] == "movel"]
    check("진입 +60, 교시점 0 유지", abs(mv[0]["tpos"][2] - (mv[1]["tpos"][2] + 60)) < 1e-6)
    st = r["sequences"]["JOB_TEST"]["steps"]
    st[2]["dz"] = 15
    r = api.seq_save("JOB_TEST", {"rid": rid, "steps": st}, "JOB_TEST")
    prog = pyfile.load_py(os.path.join(config.program_dir(), "IndyProg_SEQ_JOB_TEST.py"), m.projects.context(rid))
    mv = [c for c in prog["commands"] if c["type"] == "movel"]
    check("줄별 직접 값 우선", abs(mv[0]["tpos"][2] - (mv[1]["tpos"][2] + 15)) < 1e-6 and abs(mv[2]["tpos"][2] - (mv[1]["tpos"][2] + 60)) < 1e-6)
    check("범위 검사", not api.project_approach(0)["ok"])
    print("5d. 관절 이동 + 위로 (HOME 에서 첫 진입)")
    m.run_program(rid, "go", [{"type": "movel", "tpos": p0}]); wait(lambda: not m.runners[rid].running, 20)
    api.point_teach(rid, "JQ")                                  # 관절값 있는 점 (안쪽 아래)
    m.run_program(rid, "home", [{"type": "home"}]); wait(lambda: not m.runners[rid].running, 20)
    jq = [x for x in api.project_get()["points"][rid] if x["name"] == "JQ"][0]
    r = api.seq_save("JMOVE", {"rid": rid, "steps": [{"type": "movej", "point": "JQ", "dz": None}]})
    check("저장", r["ok"], r.get("msg"))
    r = api.import_program("IndyProg_SEQ_JMOVE.py", rid)
    jcmds = r["commands"]
    c = r["commands"][0]
    check("ik_tpos = 교시점 + 진입 높이", r["ok"] and abs(c["ik_tpos"][2] - (jq["task"][2] + 60)) < 1e-6, str(c))
    from core.executor import resolve_ik
    res = resolve_ik(m.robots[rid], r["commands"])
    p = m.robots[rid].validator.kin.fk(res[0]["jpos"])
    check("IK 결과 관절값의 FK = 목표", "ik_tpos" not in res[0] and p and abs(p[2] - (jq["task"][2] + 60)) < 0.5, str(p))
    ok, msg = m.run_sequence(rid, "JMOVE")
    check("실행", ok, msg)
    wait(lambda: not m.runners[rid].running, 20)
    check("도착 Z", abs(m.robots[rid].current_p()[2] - (jq["task"][2] + 60)) < 1.0, str(m.robots[rid].current_p()))

    print("5e. 안전 이동 (수직 상승 → 관절 이동 → 수직 하강)")
    from core.project import safe_move_cmds
    sc = safe_move_cmds("JQ", jq, [0, 0, jq["task"][2] - 50, 0, 180, 0], 60)
    check("3단계, 높이 = 높은 쪽 + 60", [c["type"] for c in sc] == ["movel", "movej", "movel"] and
          abs(sc[1]["ik_tpos"][2] - (jq["task"][2] + 60)) < 1e-6 and abs(sc[0]["tpos"][2] - sc[1]["ik_tpos"][2]) < 1e-6)
    m.run_program(rid, "home", [{"type": "home"}]); wait(lambda: not m.runners[rid].running, 20)
    r = api.point_move_safe(rid, "JQ")
    check("안전 이동 실행", r["ok"], r.get("msg"))
    wait(lambda: not m.runners[rid].running, 30)
    cp = m.robots[rid].current_p()
    check("교시점 도착", max(abs(cp[i] - jq["task"][i]) for i in range(3)) < 1.0, str(cp))

    print("5f. 진입 높이 도달 불가 → 자동으로 낮춤 / 시작값 바꿔 IK")
    kin = m.robots[rid].validator.kin
    ik0 = kin.ik
    tz = jq["task"][2]
    cap = {"z": tz + 30}
    kin.ik = lambda t, s, *a, **k: None if t[2] > cap["z"] + 1e-6 else ik0(t, s, *a, **k)   # 교시점 +30 위로는 도달 불가 흉내
    try:
        from core.executor import ik_search
        q, z = ik_search(kin, [*jq["task"][:2], tz + 60, *jq["task"][3:]], [jq["joint"]], tz + 20)
        check("ik_search: +60 안 됨 → +30 에서 풀림", q is not None and abs(z - (tz + 30)) < 1e-6, str(z))
        c = jcmds[0]
        check("시퀀스 관절+위로 단계에 낮추기 하한(+20)", abs(c.get("ik_min_z", 0) - (tz + 20)) < 1e-6 and abs(c.get("ik_ref_z", 0) - tz) < 1e-6, str(c))
        res = resolve_ik(m.robots[rid], jcmds)
        check("실행 전 IK: 높이 낮춤 표시", "60→30mm" in res[0]["label"], res[0]["label"])
        m.run_program(rid, "home", [{"type": "home"}]); wait(lambda: not m.runners[rid].running, 20)
        rr = api.point_move_up_joint(rid, "JQ")
        check("[관절 위] 실행", rr["ok"], rr.get("msg"))
        wait(lambda: not m.runners[rid].running, 30)
        check("[관절 위] 도달 가능한 +30 에 도착", abs(m.robots[rid].current_p()[2] - (tz + 30)) < 1.0, str(m.robots[rid].current_p()))
        m.run_program(rid, "home", [{"type": "home"}]); wait(lambda: not m.runners[rid].running, 20)
        rr = api.point_move_safe(rid, "JQ")
        check("[안전 이동] 높이 낮춰서 실행 + 안내", rr["ok"] and "낮춤" in rr["msg"], rr.get("msg"))
        wait(lambda: not m.runners[rid].running, 30)
        cp = m.robots[rid].current_p()
        check("[안전 이동] 교시점 도착", max(abs(cp[i] - jq["task"][i]) for i in range(3)) < 1.0, str(cp))
        cap["z"] = tz + 10                                       # 하한(+20)보다도 낮아야 풀림 → 거부
        rr = api.point_move_safe(rid, "JQ")
        check("하한 밑이면 [안전 이동] 거부", not rr["ok"] and "낮춰도" in rr["msg"], rr.get("msg"))
        rr = api.point_move_up_joint(rid, "JQ")
        check("하한 밑이면 [관절 위] 거부", not rr["ok"], rr.get("msg"))
        cap["z"] = 1e9
        bad = [round(x, 4) for x in jq["joint"]]
        kin.ik = lambda t, s, *a, **k: None if s and [round(x, 4) for x in s] == bad else ik0(t, s, *a, **k)
        q, z = ik_search(kin, jq["task"], [jq["joint"], m.robots[rid].current_q()])
        check("교시 관절값 시작으로 안 풀리면 다른 시작값으로", q is not None)
    finally:
        kin.ik = ik0
    r2 = api.point_save(rid, {"name": "JQ", "approach": 40})
    check("점별 진입 높이 저장", [x for x in r2["points"][rid] if x["name"] == "JQ"][0].get("approach") == 40)
    m.run_program(rid, "go", [{"type": "movel", "tpos": jq["task"]}]); wait(lambda: not m.runners[rid].running, 20)
    rr = api.point_move_up(rid, "JQ")
    wait(lambda: not m.runners[rid].running, 20)
    check("[위 N] 이 점별 값(40) 사용", rr["ok"] and abs(m.robots[rid].current_p()[2] - (tz + 40)) < 1.0, str(m.robots[rid].current_p()))
    api.point_save(rid, {"name": "JQ", "approach": None})

    print("6. 프로필 전환")
    m.disconnect(rid)
    r = api.project_activate("다른_라인")
    check("전환", r["ok"], r.get("msg"))
    check("K2 설정이 그 프로필 것 (사용 안 함)", m.settings.robot(rid).k2.enabled is False)
    check("프로그램 폴더 바뀜", config.program_dir().endswith(os.path.join("다른_라인", "programs")))
    check("교시점 비어 있음", r["points"] == {})
    r = api.project_activate("K2_ST2")
    check("되돌아오면 K2 설정·교시점 그대로", r["ok"] and m.settings.robot(rid).k2.enabled and len(r["points"][rid]) >= 3)
    r = api.project_activate("")
    check("기본으로", r["ok"] and config.program_dir() == config.PROGRAM_DIR)
    ra = api.project_archive("다른_라인")
    check("사용 중이 아니면 보관 가능", ra["ok"], ra.get("msg"))
    check("사용 중 프로필 보관 거부", (api.project_activate("K2_ST2")["ok"] and not api.project_archive("K2_ST2")["ok"]))
    r = api.project_create("지울_라인", "")
    api.project_activate("K2_ST2")
    del_id = [p["id"] for p in api.project_get()["list"] if p.get("name") == "지울_라인"]
    r = api.project_delete(del_id[0]) if del_id else {"ok": False, "msg": "생성 실패"}
    check("프로필 삭제", r["ok"] and not any(p.get("name") == "지울_라인" for p in r["list"]), r.get("msg"))
    check("사용 중 프로필 삭제 거부", not api.project_delete("K2_ST2")["ok"])
    check("이상한 id 삭제 거부", not api.project_delete("../K2_ST2")["ok"] and not api.project_delete("_archive")["ok"] and not api.project_delete("")["ok"])

    print("7. 재시작해도 활성 프로필 유지")
    m.shutdown()
    m2 = RobotManager(virtual_plc=True)
    check("활성 프로필 복원", m2.projects.active == "K2_ST2" and m2.settings.robot(rid).k2.enabled)
    m2.shutdown()

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    config.set_program_dir(None)
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
