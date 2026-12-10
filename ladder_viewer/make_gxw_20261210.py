import sys, shutil
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))   # 같은 폴더의 gxwp
from gxwp.ilcsv import parse_il_text
from gxwp.gxwwrite import write_gxw
from gxwp.gxw import load_gxw
W = Path(r"D:\HSJ\Project\ST2_래더뷰어\work")
tmpl = Path(r"D:\HSJ\Project\ST2_래더뷰어\backup\20261210_164857\gen.gxw")
out = Path(r"D:\HSJ\Project\ST2_gxw\ST2_20261210c.gxw")
progs = {"DUMMY_MAIN": "DUMMY", "ST2_ALM": "ST2_ALM", "ST2_HS": "ST2_HS", "ST2_OUT": "ST2_OUT", "ST2_SEQ": "ST2_SEQ"}
cur = tmpl
for i, (w, g) in enumerate(progs.items()):
    txt = (W / f"{w}.txt").read_text(encoding="utf-8")
    import re
    def zr(m):
        a, b = int(m.group(2)), int(m.group(4))
        return "LDP M3105\n" + "\n".join(f"RST {m.group(1)}{k}" for k in range(a, b + 1)) + "\nLDP M3105"   # 회로가 너무 커지지 않게 나눔(같은 조건)
    txt = re.sub(r"^ZRST\s+([MLB])(\d+)\s+(\1)(\d+)\s*$", zr, txt, flags=re.M)   # ZRST 코드를 몰라 같은 뜻의 RST로
    txt = re.sub(r'^NOTE "\[12/10\][^\n]*\n', "", txt, flags=re.M)   # 새 설명문은 GX가 명령 코드 이상(C9319)으로 봄 → 뺌
    ins = parse_il_text(txt)
    print("  NOTE", sum(1 for x in ins if x.op == "NOTE"))
    dst = out.with_name(f"_step{i}.gxw")
    r = write_gxw(cur, dst, ins, program=g)
    print(g, r["steps"], "steps", r["count"], "ins", r["notes"][:3])
    cur = dst
shutil.copy2(cur, out)
for f in out.parent.glob("_step*.gxw"): f.unlink()
# 최종 확인: 다른 프로그램(파라미터 포함)은 그대로인지
a = {p.name: [str(x) for x in p.instructions] for p in load_gxw(tmpl).programs}
b = {p.name: [str(x) for x in p.instructions] for p in load_gxw(out).programs}
for n in a: print(n, "바뀜" if a[n] != b.get(n) else "그대로")



