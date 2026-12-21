"""넣기 보정 학습 표: 모델 버전·새 모델 이후 개수 (임시 폴더, 카메라·로봇 안 씀)"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core import vision_seg as S
bad = 0
def ok(n, c):
    global bad; bad += not c; print("  OK " if c else "  실패", n)
d = tempfile.mkdtemp(); seg = os.path.join(d, "seg"); ic = os.path.join(d, "insert_check"); os.makedirs(seg); os.makedirs(ic)
def info(**k): json.dump(k, open(os.path.join(seg, "insert_seg.json"), "w", encoding="utf-8"))
def rec(i, t, lab, **k): json.dump(dict(time=t, label=lab, combo="white/blue", **k), open(os.path.join(ic, f"{i}.json"), "w", encoding="utf-8"))
rec(1, "2026-12-21T14:00:00", "ok"); rec(2, "2026-12-21T15:00:00", "ok"); rec(3, "2026-12-21T15:01:00", "ng"); rec(4, "2026-12-21T15:02:00", "ok", mixed="x"); rec(5, "2026-12-21T15:00:02", "ok", same_run_as="2")
t = S.SegTrainer(d)
info(); s = t.state(); ok("처음 모델은 v1, 새 개수 없음", s["model_ver"] == 1 and s["applied_at"] == "" and s["counts"]["white/blue"]["new_ok"] == 0)
info(model_from="a", model_ver=3, applied_at="2026-12-21T14:42:00"); s = t.state(); c = s["counts"]["white/blue"]
ok("새 모델 뒤 것만 새 개수, 전체는 그대로", (c["ok"], c["ng"], c["new_ok"], c["new_ng"]) == (2, 1, 1, 1) and s["model_ver"] == 3)
os.makedirs(os.path.join(seg, "이전_a")); info(model_from="a"); s = t.state(); ok("시각 기록 없으면 보관 폴더 시각, v2", s["model_ver"] == 2 and s["applied_at"][:2] == "20")
print("실패", bad); sys.exit(bool(bad))
