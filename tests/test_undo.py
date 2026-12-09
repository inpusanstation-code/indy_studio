"""
교시 되돌리기 시험 (가상 로봇)
    python tests/test_undo.py
"""
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
TMP = tempfile.mkdtemp(prefix="undo_")
import core.config as config  # noqa: E402

config.SETTINGS_PATH = os.path.join(TMP, "settings.json")
config.LOG_DIR = TMP
config.SettingsStore.__init__.__defaults__ = (config.SETTINGS_PATH,)
config.PROGRAM_DIR = os.path.join(TMP, "programs")
os.makedirs(config.PROGRAM_DIR, exist_ok=True)
import core.project as project  # noqa: E402

project.PROJECT_ROOT = os.path.join(TMP, "projects")
from core.manager import RobotManager  # noqa: E402
from core.tcp import flange_to_tcp  # noqa: E402
from gui.api import Api  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + (f"  ({info})" if info and not cond else ""))


def main():
    m = RobotManager(virtual_plc=True)
    api = Api(m)
    rid = "R2"
    m.settings.robot(rid).simulation = True
    m.settings.robot(rid).enabled = True
    m.settings.save()
    api.project_create("K2 ST2", "시험", "current", True)
    m.connect(rid)
    rb = m.robots[rid]

    def pt(r):
        return [x for x in r["points"][rid] if x["name"] == "P"][0]

    rb.movej([10, 0, -100, 0, -80, 0], 50, 50)
    r1 = api.point_teach(rid, "P")
    a = pt(r1)
    check("첫 교시 = 기록 없음", not a.get("history"))
    rb.movej([30, 5, -105, 0, -75, 5], 50, 50)
    r2 = api.point_teach(rid, "P")
    b = pt(r2)
    check("다시 교시 → 이전 좌표 기록 1개", len(b["history"]) == 1 and b["history"][0]["joint"] == a["joint"])
    r3 = api.point_undo(rid, "P")
    c = pt(r3)
    check("되돌리기 → 이전 관절값·좌표", r3["ok"] and c["joint"] == a["joint"] and c["task"] == a["task"] and not c.get("history"), r3.get("msg"))
    check("다시 실행 가능", c.get("redo", {}).get("joint") == b["joint"])
    r4 = api.point_undo(rid, "P", True)
    d = pt(r4)
    check("다시 실행 → 나중 좌표", d["joint"] == b["joint"] and len(d["history"]) == 1)
    check("기록 없으면 거부", not api.point_undo(rid, "P", True)["ok"])
    for k in range(12):
        api.point_save(rid, {"name": "P", "task": [300 + k, 0, 300, 180, 0, 0]})
    check("기록은 최근 10개만", len(pt(api.project_get())["history"]) == 10)
    api.point_undo(rid, "P")
    check("직접 입력도 되돌리기", pt(api.project_get())["task"][0] == 310)
    # TCP 바꾸면 기록도 같이 환산
    before = pt(api.project_get())["history"][-1]["task"]
    api.tcp_save(rid, [0, 0, 100, 0, 0, 0])
    after = pt(api.project_get())["history"][-1]["task"]
    exp = flange_to_tcp(before, [0, 0, 100, 0, 0, 0])
    check("TCP 바뀌면 기록 좌표도 환산", max(abs(after[i] - exp[i]) for i in range(3)) < 0.01)
    # 순서 바꾸기 (드래그)
    api.point_save(rid, {"name": "Q"}); api.point_save(rid, {"name": "R"})
    r = api.point_reorder(rid, ["R", "P"])
    check("순서 바꾸기 (빠진 Q 는 뒤로)", r["ok"] and [x["name"] for x in r["points"][rid]] == ["R", "P", "Q"], str(r.get("msg")))
    check("순서 바꿔도 좌표 그대로", pt(r)["task"] == pt(api.project_get())["task"] and len(pt(r)["history"]) >= 1)
    m.shutdown()
    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
