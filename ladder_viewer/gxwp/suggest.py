"""확인되지 않은 명령 코드의 '추정' — 사용자가 보고 고르면 그때 배운다(코드표에 몰래 넣지 않는다).

근거는 그 코드가 놓인 자리(접점 자리인지, 피연산자가 무엇인지, 같은 파일의 다른 회로)와
이미 확인된 같은 계열 코드(첫 바이트가 같은 명령 묶음)다. 확신 high = 구조상 다른 답이 거의 없음.
"""
from __future__ import annotations

from .decoder import FAMILY_OPCODES, Instruction, family_of, norm_code

# (계열, 코드) → (명령, 확신, 근거)
SUGGESTIONS: dict[tuple[str, str], tuple[str, str, str]] = {
    # 06(OR) · 24-04(RST 타이머) · 4c-04-07(FMOV) · 52-03-04(BKRST) · 49-04-01(+)은 사용자의 GX Works2 화면으로 확인돼 decoder.OPCODES로 옮겼다
}


def suggest(instrs: list[Instruction], cpu: str) -> list[dict]:
    """프로그램 안의 모르는 코드마다 추정 하나(없으면 빈칸)"""
    family = family_of(cpu)
    seen: dict[str, dict] = {}
    for n, ins in enumerate(instrs):
        if ins.known or not ins.op.startswith("?"):
            continue
        code = norm_code(ins.op)
        if code in seen:
            seen[code]["count"] += 1
            continue
        op, conf, why = SUGGESTIONS.get((family, code), ("", "none", "추정할 근거가 없습니다 — GX Works2에서 그 스텝을 보고 넣어 주세요"))
        if not op:                                   # 다른 CPU 계열에서 확인된 같은 코드 — 대개 같지만 확인은 사용자가
            for fam, table in FAMILY_OPCODES.items():
                if fam != family and code in table:
                    op, conf, why = table[code], "medium", f"{fam}에서 확인된 코드 — 이 CPU에서도 같을 가능성이 높지만 GX Works2 화면과 맞춰 보세요"
                    break
        seen[code] = {"code": code, "op": op, "confidence": conf, "reason": why, "step": n, "count": 1,
                      "example": " ".join(o.text for o in ins.operands), "n_operands": len(ins.operands)}
    order = {"high": 0, "medium": 1, "low": 2, "none": 3}
    return sorted(seen.values(), key=lambda s: (order[s["confidence"]], s["step"]))
