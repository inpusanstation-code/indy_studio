""".gxw 안 프로그램 이름 바꾸기 (예: DUMMY → ST2_SOLO). 새 파일로만 쓴다.

GX Works2 단순 프로젝트에서 이름이 들어 있는 곳(2026-12-10 PLC30 프로젝트로 확인):
  바깥 projectdatalist.xml·history.xml(<이름>.Program.pou/.res/.tsk/.Label.lh)
  _hdb 안 .res·.tsk·.Label.lh (글자 수+UTF-16), Param.wpa 프로그램 설정(8바이트 공백 채움),
  BlockPassword.bpw (바이트 수 2n+1 + UTF-16 + 0), Gppw2.gpj(창 배치, UTF-16 글)
바꾼 스트림의 크기·MD5는 history.xml에 다시 적는다.

    python rename_gxw_program.py 원본.gxw 새.gxw DUMMY ST2_SOLO
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gxwp.cfb import read_cfb, write_cfb  # noqa: E402
from gxwp.gxw import load_gxw  # noqa: E402
from gxwp.gxwwrite import _fix_history, _stream_ids  # noqa: E402


class RenameError(Exception):
    pass


def rename_program(src, dst, old: str, new: str) -> dict:
    src, dst = Path(src), Path(dst)
    if not re.fullmatch(r"[A-Za-z0-9_]{1,8}", new):
        raise RenameError("새 이름은 영문·숫자·_ 8자까지 (GX Works2 프로그램 이름 제한)")
    if len(old) > 8:
        raise RenameError("옛 이름이 8자를 넘습니다")
    before = {p.name: [str(i) for i in p.instructions] for p in load_gxw(src).programs}
    if old not in before:
        raise RenameError(f"프로그램 '{old}'이(가) 없습니다")
    if new in before:
        raise RenameError(f"'{new}' 프로그램이 이미 있습니다")
    o = read_cfb(src.read_bytes())
    inner = read_cfb(o.get("_hdb"))
    ids = _stream_ids(o)
    u = lambda s: s.encode("utf-16le")  # noqa: E731
    changed = {}

    def sub(sid, a: bytes, b: bytes, expect: int | None = 1):
        d = inner.get(sid)
        c = d.count(a)
        if expect is not None and c != expect:
            raise RenameError(f"데이터 {sid}에서 이름을 {c}번 찾았습니다(예상 {expect}) — 바꾸지 않음")
        if c:
            inner.set(sid, d.replace(a, b))
            changed[sid] = inner.get(sid)

    cnt = lambda s: (len(s) + 1).to_bytes(4, "little")  # noqa: E731
    for suffix in (".res", ".tsk", ".Label.lh"):
        sid = ids.get(old + suffix)
        if sid is None:
            raise RenameError(f"{old}{suffix}가 없습니다")
        sub(sid, cnt(old) + u(old) + b"\0\0", cnt(new) + u(new) + b"\0\0")
    sub(ids["Param.wpa"], old.encode().ljust(8, b" "), new.encode().ljust(8, b" "))
    if "BlockPassword.bpw" in ids:
        sub(ids["BlockPassword.bpw"], (2 * len(old) + 1).to_bytes(4, "little") + u(old) + b"\0",
            (2 * len(new) + 1).to_bytes(4, "little") + u(new) + b"\0")
    if "Gppw2.gpj" in ids:
        sub(ids["Gppw2.gpj"], u(old), u(new), expect=None)
    o.set("_hdb", write_cfb(inner))
    pl, k1 = re.subn(rf"<szName>{re.escape(old)}\.", f"<szName>{new}.", o.get("projectdatalist.xml").decode("utf-8"))
    hx, k2 = re.subn(rf"<szProjectdataName>{re.escape(old)}\.", f"<szProjectdataName>{new}.",
                     o.get("history.xml").decode("utf-8"))
    if k1 < 4:
        raise RenameError("projectdatalist.xml에서 이름을 다 못 찾았습니다")
    o.set("projectdatalist.xml", pl.encode("utf-8"))
    o.set("history.xml", _fix_history(hx.encode("utf-8"), changed))
    data = write_cfb(o)
    tmp = dst.with_suffix(".tmp")
    tmp.write_bytes(data)
    after = {p.name: [str(i) for i in p.instructions] for p in load_gxw(tmp).programs}
    want = {(new if n == old else n): v for n, v in before.items()}
    if after != want:
        tmp.unlink()
        raise RenameError("다시 읽은 결과가 다릅니다 — 저장하지 않음")
    tmp.replace(dst)
    return {"path": str(dst), "programs": sorted(after)}


if __name__ == "__main__":
    print(rename_program(*sys.argv[1:5]))
