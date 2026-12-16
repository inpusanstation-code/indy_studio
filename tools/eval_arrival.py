"""
도착 검사(CHECK_ID 3, ST1 차체 선검사) 판정 정확도를 저장된 사진으로 다시 재 봄 (카메라·로봇·PLC 안 건드림, 읽기만)
    python tools/eval_arrival.py                     # samples/ 의 사람이 고른 사진
    python tools/eval_arrival.py --empty 폴더 [--normal 폴더]   # 빈 팔레트 사진 폴더를 따로 줌
판정은 Studio 와 같은 순서: judge_multi → check_asm_negatives(조립불량 사진, 자기 자신 빼고) → only_asm.
기대: 정상 차체 = PASS, 조립불량 = 조립불량 NG(4), 빈 팔레트 = PASS 가 아니어야 함 (하나라도 PASS 면 실패).
"""
import argparse
import glob
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from core import vision as V  # noqa: E402

NAMES = {1: "PASS", 2: "NG", 3: "판정불가", 4: "조립불량NG"}


def load(folder):
    out = []
    for p in sorted(glob.glob(os.path.join(folder, "*.png")) + glob.glob(os.path.join(folder, "*.jpg"))):
        img = V._read_img(p)
        if img is not None:
            out.append((p, img))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(BASE, "vision_data"))
    ap.add_argument("--empty", action="append", default=[], help="빈 팔레트 사진 폴더 (여러 번 줄 수 있음)")
    ap.add_argument("--normal", action="append", default=[], help="정상 차체 사진 폴더 더하기")
    ap.add_argument("--json", default="", help="결과를 JSON 파일로도")
    a = ap.parse_args()
    d = a.data
    with open(os.path.join(d, "vision.json"), encoding="utf-8") as f:
        cfg = V.norm_cfg(json.load(f))
    ref = V._read_img(os.path.join(d, "reference.png"))
    alts = [V._read_img(p) for p in sorted(glob.glob(os.path.join(d, "ref_extra", "*.png")))]
    alts = [x for x in alts if x is not None]
    negs = load(os.path.join(d, "samples", "asm_ng"))[-getattr(V, "ASM_NEG_MAX", 20):]
    groups = [("정상 차체(samples/normal)", "body", load(os.path.join(d, "samples", "normal"))),
              ("팩 NG지만 차체 정상(samples/ng)", "body", load(os.path.join(d, "samples", "ng"))),
              ("조립불량(samples/asm_ng, 자기 사진 빼고)", "asm", load(os.path.join(d, "samples", "asm_ng")))]
    for f in a.normal:
        groups.append((f"정상 차체({f})", "body", load(f)))
    for f in a.empty:
        groups.append((f"빈 팔레트({f})", "empty", load(f)))
    rows, summary = [], []
    for title, kind, items in groups:
        ok = 0
        for path, img in items:
            r = V.judge_multi(ref, alts, img, cfg)
            if any(x.get("asm") for x in cfg["rois"]):
                use = [n for p, n in negs if os.path.basename(p) != os.path.basename(path)]
                r = V.check_asm_negatives(r, [ref] + alts, use, img, cfg)
            r = V.only_asm(r, cfg)
            res = r["result"]
            good = {"body": res == 1, "asm": res == 4, "empty": res != 1}[kind]
            ok += good
            rows.append({"group": title, "file": os.path.basename(path), "result": NAMES.get(res, res),
                         "ok": good, "msg": r.get("msg", "")})
            print(f"  {'OK' if good else 'XX'}  {NAMES.get(res, res):8s} {os.path.basename(path)}  {r.get('msg', '')[:90]}")
        line = f"{title}: {ok}/{len(items)} 맞음" if items else f"{title}: 사진 없음"
        summary.append(line)
        print("→ " + line + "\n")
    print("\n".join(summary))
    empty_pass = [x for x in rows if x["group"].startswith("빈 팔레트") and x["result"] == "PASS"]
    if a.empty:
        print("빈 팔레트 PASS:", "없음 (통과)" if not empty_pass else f"{len(empty_pass)}건 (실패)")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "rows": rows}, f, ensure_ascii=False, indent=1)
    return 1 if empty_pass else 0


if __name__ == "__main__":
    sys.exit(main())
