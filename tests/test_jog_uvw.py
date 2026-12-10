"""
조그 UVW 표현 시험: 컨트롤러가 툴 아래 자세를 (0, -180, 0) 쪽으로 알려 줘도
패드 Z 조그가 회전 없이 순수 이동으로 나가야 함 (2026-12-10 안전 이동 뒤 9/3 비틀림 사고)
    python tests/test_jog_uvw.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.jog import tool_to_base_rel, uvw_delta  # noqa: E402
from core.tcp import flange_to_tcp, tcp_to_flange  # noqa: E402

FAIL = []


def check(name, cond, info=""):
    print(("  OK  " if cond else "  NG  ") + name + ("" if cond else f"  ({info})"))
    if not cond:
        FAIL.append(name)


T = [0, 0, 213, 0, 0, 0]
for pf in ([350.543, -186.6, 515.949, -0.206, -179.811, 0.008],    # R2 실측 (안전 이동 뒤)
           [349.994, -186.534, 521.98, 180.0, -0.002, 179.996]):   # R2 실측 (HOME)
    op = flange_to_tcp(pf, T)
    for a in ([0, 0, 10, 0, 0, 0], [0, 0, -10, 0, 0, 0], [10, 0, 0, 0, 0, 0]):
        f = tcp_to_flange([op[i] + a[i] for i in range(6)], T)
        rot = uvw_delta(f[3:6], pf[3:6])
        mv = [f[i] - pf[i] for i in range(3)]
        check(f"V={pf[4]:.0f} 이동 {a[:3]} 회전 없음", max(abs(x) for x in rot) < 0.01, rot)
        check(f"V={pf[4]:.0f} 이동 {a[:3]} 그대로", max(abs(mv[i] - a[i]) for i in range(3)) < 0.01, mv)
    r = tool_to_base_rel(pf, [0, 0, 0, 0, 0, 5])
    check(f"V={pf[4]:.0f} 툴 W+5 는 5° 회전만", abs(sum(abs(x) for x in r[3:]) - 5) < 0.1, r)
print(f"결과: {'실패 ' + str(len(FAIL)) if FAIL else '모두 통과'}")
sys.exit(1 if FAIL else 0)
