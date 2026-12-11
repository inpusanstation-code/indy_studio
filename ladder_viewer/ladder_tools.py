r"""래더 도구 — 대화창의 AI가 부르는 기능 모음 (Studio·뷰어 공용).

할 수 있는 것: 프로그램 보기, 작업본 고치기(고치기 전 자동 백업), 새 .gxw 만들기(새 이름으로만),
시뮬레이터 시험(ST2만), PLC 값 읽기(읽기 전용), PLC에 들어 있는 프로그램·파라미터 읽어 본 파일 맞추기(읽기 전용).
대상 PLC는 뷰어에서 고른 PLC(config.json "plc"). PLC마다 본 파일·작업본·.gxw 폴더·이름·변경기록이 따로다:
  PLC30(ST2): ladder_tools.json template, work\, ST2_gxw\ST2_<힌트>_날짜_시각.gxw
  그 밖(다른 팀): ladder_tools.json targets[<ID>].template, work_<ID>\, <접두>_gxw\<접두>_<힌트>_날짜_시각.gxw (PLC10=ST1, PLC40=ST3)
할 수 없는 것(일부러 없음): PLC에 쓰기, GX Works2 조작, 원본(data\\)·기존 .gxw 덮어쓰기.

    python ladder_tools.py <도구 이름> '<JSON 인자>'     (시험용)
"""
from __future__ import annotations

import difflib
import json
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import core  # noqa: E402
from gxw_ladder.decoder import Instruction  # noqa: E402
from gxw_ladder.ilcsv import parse_il_text  # noqa: E402

CFG_FILE = BASE / "ladder_tools.json"
OWN_WORK = BASE / "work"           # ST2(PLC30) 작업본. 다른 PLC는 work_<ID>
DEFAULT_CFG = {
    "gxw_dir": r"D:\HSJ\Project\ST2_gxw",
    "template": r"D:\HSJ\Project\ST2_gxw\ST2_20261210d.gxw",   # 지금 PLC30에 들어 있는 파일 (c + DUMMY→ST2_SOLO)
    "solo_name": "ST2_SOLO",                                     # DUMMY 프로그램을 이 이름으로 바꿔 저장
    "viewer_url": "http://127.0.0.1:8780",
}
# 작업본 이름 → .gxw 안 프로그램 이름 후보
GXW_NAMES = {"DUMMY_MAIN": ["ST2_SOLO", "DUMMY", "DUMMY_MAIN"], "MOCK_GW": ["GW", "MOCK_GW"]}
SHOW_NAME = {"DUMMY_MAIN": "ST2_SOLO", "MOCK_GW": "GW"}


class ToolError(Exception):
    pass


def target(plc_id: str | None = None) -> dict:
    """대상 PLC의 본 파일·작업본 폴더·.gxw 폴더·이름 접두 (PLC30 = 예전 ST2 설정 그대로)"""
    import plc_program
    try:
        p = plc_program.plc_info(plc_id)
    except plc_program.PlcReadError as e:
        raise ToolError(str(e))
    c = cfg()
    if p.get("own"):
        return {"id": p["id"], "own": True, "name": p.get("name", "ST2"), "prefix": "ST2", "host": p["host"],
                "port": int(p.get("port") or 0), "gxw_dir": Path(c["gxw_dir"]), "template": Path(c["template"]),
                "work": OWN_WORK, "verified": c.get("base_verified") or {}, "solo_name": c.get("solo_name")}
    t = (c.get("targets") or {}).get(p["id"], {})
    prefix = re.sub(r"[^A-Za-z0-9]", "", p.get("prefix") or p["id"]) or p["id"]
    return {"id": p["id"], "own": False, "name": p.get("name", ""), "prefix": prefix, "host": p["host"],
            "port": int(p.get("port") or 0),
            "gxw_dir": Path(t.get("gxw_dir") or Path(DEFAULT_CFG["gxw_dir"]).parent / f"{prefix}_gxw"),
            "template": Path(t["template"]) if t.get("template") else None,
            "work": BASE / f"work_{p['id']}", "verified": t.get("base_verified") or {}, "solo_name": ""}


def use_target(plc_id: str | None = None) -> dict:
    """작업본 폴더(core.WORK)를 대상 PLC 것으로 맞춘다"""
    tg = target(plc_id)
    core.WORK = tg["work"]
    return tg


def set_target_base(plc_id: str, base: str, verified: dict) -> None:
    """다른 팀 PLC의 본 파일(그 PLC에서 GX Works2로 읽어 온 .gxw) 기억"""
    keep = json.loads(CFG_FILE.read_text(encoding="utf-8")) if CFG_FILE.exists() else {}
    keep.setdefault("targets", {}).setdefault(plc_id, {}).update(template=str(base), base_verified=verified)
    CFG_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")


def cfg() -> dict:
    c = dict(DEFAULT_CFG)
    if CFG_FILE.exists():
        try:
            c.update(json.loads(CFG_FILE.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    return c


def save_cfg_extra(extra: dict) -> None:
    keep = json.loads(CFG_FILE.read_text(encoding="utf-8")) if CFG_FILE.exists() else {}
    keep.update(extra)
    CFG_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")


_BASE_CACHE: dict = {}


def _base_progs() -> dict | None:
    """본 .gxw의 프로그램 {작업본 이름: 명령} (ST2는 ST2_SOLO → DUMMY_MAIN). 본 파일이 없으면 None"""
    tg = target()
    t = tg["template"]
    if not t or not t.exists():
        return None
    key = (str(t), t.stat().st_mtime)
    if _BASE_CACHE.get("key") != key:
        from gxw_ladder.gxw import load_gxw
        from plc_program import work_key
        conv = work_key if tg["own"] else (lambda n: n.upper())
        _BASE_CACHE.update(key=key, progs={conv(p.name): p.instructions for p in load_gxw(t).programs})
    return _BASE_CACHE["progs"]


def _src() -> dict:
    """기준 프로그램: 본 .gxw(PLC와 같은 것). ST2는 없으면 data 폴더(GitHub CSV)"""
    b = _base_progs()
    if b:
        return b
    tg = target()
    if not tg["own"]:
        import plc_program
        raise ToolError(f"{tg['id']}의 본 파일이 아직 없습니다. " + plc_program.gx_steps(plc_program._cfg(tg["id"]))
                        + " 그다음 plc_make_base로 그 파일을 본 파일로 정합니다")
    return core.load_source(str(BASE / "data"))["programs"]


def _base_label() -> str:
    tg = target()
    v = tg["verified"]
    t = tg["template"].name if tg["template"] else "(없음)"
    who = f"{tg['id']}({tg['name']}{'' if tg['own'] else ', 다른 팀'})"
    if v.get("file") == t:
        return f"{who} 본 파일 {t} ({tg['id']}에서 {v.get('at', '')}에 읽은 것과 같음)"
    return f"{who} 본 파일 {t} (PLC와 같은지 아직 확인 안 함 — plc_read로 확인)"


def _show(k: str) -> str:
    return SHOW_NAME.get(k, k) if target()["own"] else k


def _cands(k: str) -> list[str]:
    return GXW_NAMES.get(k, [k]) if target()["own"] else [k]


def _ins(seq):
    return [str(i) for i in seq if i.op != "NOTE"]


def _prog(name: str) -> str:
    progs = _src()
    for k in progs:
        if name.upper() == k.upper():
            return k
    for k in progs:
        if name.upper() in (_show(k).upper(), *[n.upper() for n in _cands(k)]):
            return k
    raise ToolError(f"프로그램 '{name}'이(가) 없습니다. 있는 것: {', '.join(progs)}")


# ---------------------------------------------------------------- 보기
def list_programs() -> dict:
    """프로그램 목록과 작업본이 기준(본 파일)과 다른지"""
    out = []
    tg = target()
    for k, ins in _src().items():
        w = core.load_work(k)
        out.append({"name": k, "gxw_name": _show(k), "instructions": len(_ins(w or ins)),
                    "work_copy": w is not None, "changed": w is not None and _ins(w) != _ins(ins)})
    res = {"target": {"plc": tg["id"], "name": tg["name"], "other_team": not tg["own"], "host": tg["host"],
                      "gxw_prefix": tg["prefix"], "gxw_dir": str(tg["gxw_dir"]), "work_dir": str(tg["work"])},
           "base": _base_label(), "programs": out}
    if tg["own"]:
        res["run_order_in_plc"] = ["ST2_SOLO", "ST2_ALM", "ST2_HS", "ST2_SEQ", "ST2_GW", "ST2_OUT"]
    else:
        res["note"] = ("다른 팀 PLC: 시뮬레이터 없음. 실행 순서·디바이스 뜻은 프로그램을 읽어 확인. "
                       "만든 .gxw는 그 팀과 확인 후 사람이 직접 PLC에 씀")
    return res


def read_program(name: str, original: bool = False) -> dict:
    """작업본(없으면 기준)을 한 줄에 명령 하나인 글로. original=true면 기준(본 파일)"""
    k = _prog(name)
    p = core.work_path(k)
    if not original and p.exists():
        return {"name": k, "from": "작업본 " + str(p), "text": p.read_text(encoding="utf-8")}
    return {"name": k, "from": _base_label(), "text": core.to_text(_src()[k])}


def diff_program(name: str) -> dict:
    """기준(본 파일) 대비 작업본에서 바뀐 줄"""
    k = _prog(name)
    w = core.load_work(k)
    if w is None:
        return {"name": k, "diff": "(작업본 없음 — 기준 그대로)"}
    a, b = _ins(_src()[k]), _ins(w)
    d = "\n".join(difflib.unified_diff(a, b, "기준", "작업본", lineterm="", n=2))
    return {"name": k, "diff": d or "(같음)"}


# ---------------------------------------------------------------- 고치기
def write_program(name: str, text: str, reason: str = "") -> dict:
    """작업본을 통째로 바꾼다. 쓰기 전에 지금 작업본을 work\\_backup\\<시각>\\에 복사."""
    k = _prog(name)
    try:
        ins = parse_il_text(text)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"명령을 읽지 못했습니다: {e}")
    if not [i for i in ins if i.op not in ("NOTE",)]:
        raise ToolError("명령이 하나도 없습니다")
    bad = [str(i) for i in ins if re.match(r"^(PLC|WRITE)", i.op)]
    if bad:
        raise ToolError(f"모르는 명령: {bad[:3]}")
    p = core.work_path(k)
    bk = None
    if p.exists():
        bk = core.WORK / "_backup" / datetime.now().strftime("%Y%m%d_%H%M%S")
        bk.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, bk / p.name)
    core.WORK.mkdir(exist_ok=True)
    if not text.lstrip().startswith(";"):
        text = f"; {k} 작업본 — {datetime.now():%Y-%m-%d %H:%M} {reason}\n" + text
    p.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")

    return {"name": k, "saved": str(p), "backup": str(bk) if bk else "(처음 만듦)", "instructions": len(_ins(ins)),
            "diff_vs_base": diff_program(k)["diff"][:6000]}


# ---------------------------------------------------------------- .gxw 만들기
def _safe_name(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-]", "_", s.strip())
    if not s:
        s = "ST2_" + datetime.now().strftime("%Y%m%d_%H%M")
    return s[:60]


NAME_MAX = 30          # .gxw 이름 길이 한도(확장자 빼고). 넘으면 GX Works2가 열지 못함


def gxw_name(out_dir: Path, hint: str, prefix: str = "ST2") -> str:
    """<접두>_<고친 내용 힌트>_MMDD_HHMM (ST2·ST1·ST3…), 확장자 빼고 30자 안 — 힌트가 길면 자름. 같은 이름이 있으면 _2, _3 …"""
    if re.search(r"[^\x00-\x7f]", hint or ""):
        raise ToolError("hint는 영어로만 (GX Works2가 한글 파일 이름을 잘 못 읽음). 예: OutExtend2s")
    h = re.sub(r"[^A-Za-z0-9_-]+", "_", (hint or "").strip()).strip("_")
    if not h:
        raise ToolError("파일 이름에 넣을 고친 내용 힌트(hint)를 영어로 주세요. 예: OutExtend2s")
    stamp = f"{datetime.now():%m%d_%H%M}"
    room = NAME_MAX - len(prefix) - len(stamp) - 2 - 2          # GX Works2는 확장자 빼고 30자를 넘으면 못 엶(12/11), _2 자리 남김
    h = h[:max(room, 4)].strip("_-")
    base = f"{prefix}_{h}_{stamp}"
    name, k = base, 2
    while (out_dir / (name + ".gxw")).exists():
        name, k = f"{base}_{k}", k + 1
    return name


def set_base(file_name: str) -> dict:
    """사용자가 'PLC에 넣었다'고 말한 .gxw를 다음 만들기의 본 파일로 정한다 (대상 PLC 것)"""
    tg = target()
    f = tg["gxw_dir"] / (Path(file_name).stem + ".gxw")
    if not f.exists():
        raise ToolError(f"파일이 없습니다: {f}")
    if not tg["own"]:
        set_target_base(tg["id"], str(f), {})
        return {"base": str(f), "msg": f"{tg['id']}: 다음부터 이 파일에 고친 부분을 더해 만듭니다"}
    keep = json.loads(CFG_FILE.read_text(encoding="utf-8")) if CFG_FILE.exists() else {}
    keep["template"] = str(f)
    CFG_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"base": str(f), "msg": "다음부터 이 파일에 고친 부분을 더해 만듭니다"}


def build_gxw(hint: str) -> dict:
    """작업본으로 새 .gxw를 만든다 (본 파일의 파라미터·코멘트·다른 프로그램은 그대로, 같은 이름 파일은 덮어쓰지 않음).
    본 파일에 없는 새 설명문(NOTE)은 뺀다 — GX Works2가 '명령 코드 이상'으로 보는 일이 있었다."""
    from gxwp.gxw import load_gxw
    from gxwp.gxwwrite import GxwWriteError, write_gxw
    tg = target()
    tmpl = tg["template"]
    if not tmpl or not tmpl.exists():
        raise ToolError(f"{tg['id']} 본 .gxw가 없습니다: {tmpl or '(아직 안 정함)'} — plc_read·plc_make_base 먼저")
    out_dir = tg["gxw_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (gxw_name(out_dir, hint, tg["prefix"]) + ".gxw")
    if out.exists():
        raise ToolError(f"이미 있는 파일입니다 (덮어쓰지 않음): {out.name} — 다른 이름을 주세요")
    t_progs = {p.name: p for p in load_gxw(tmpl).programs}
    src = _src()
    work = {k: core.load_work(k) for k in src}
    todo = [k for k, w in work.items()
            if w is not None and _gname(k, t_progs) and _ins(w) != _ins(t_progs[_gname(k, t_progs)].instructions)]
    log, dropped = [], []
    cur = tmpl
    tmp_files = []
    try:
        for i, k in enumerate(todo):
            g = _gname(k, t_progs)
            if not g:
                log.append(f"{k}: 본 파일에 이 프로그램이 없어 건너뜀")
                continue
            have = {str(x) for x in t_progs[g].instructions if x.op == "NOTE"}
            ins = []
            for x in work[k]:
                if x.op == "NOTE" and str(x) not in have:
                    dropped.append(f"{k}: {str(x)[:50]}")
                    continue
                ins.append(x)
            dst = out.with_name(f"_tmp{i}_{out.name}")
            tmp_files.append(dst)
            try:
                r = write_gxw(cur, dst, ins, program=g)
            except GxwWriteError as e:
                raise ToolError(f"{k}: {e}")
            log.append(f"{k} → {g}: {r['steps']}스텝, 명령 {r['count']}개")
            cur = dst
        if cur == tmpl:
            shutil.copy2(tmpl, out)
            log.append("바뀐 프로그램이 없어 본 파일을 그대로 복사")
        else:
            shutil.copy2(cur, out)
        sn = tg.get("solo_name")
        if sn and "DUMMY" in {p.name for p in load_gxw(out).programs}:
            from rename_gxw_program import rename_program
            rename_program(out, out, "DUMMY", sn)
            log.append(f"DUMMY → {sn} 이름 바꿈")
    finally:
        for f in tmp_files:
            if f.exists():
                f.unlink()
    progs = {p.name: len(p.instructions) for p in load_gxw(out).programs}
    try:
        with open(out_dir / "변경기록.txt", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M}  {out.name}  {tg['id']}  본 파일 {tmpl.name}  파라미터 본 파일 그대로  바뀐 프로그램 "
                    f"{', '.join(_show(k) for k in todo) or '없음'}  — {hint}\n")
    except OSError:
        pass
    v = tg["verified"]
    if v.get("file") != tmpl.name:
        log.append(f"주의: 본 파일 {tmpl.name}이(가) {tg['id']}과(와) 같은지 확인되지 않았습니다 (plc_read로 확인 권장)")
    elif v.get("param") != "same":
        log.append("주의: 파라미터가 PLC와 같은지 확인하지 못했습니다 — GX Works2에서 파라미터(이더넷 포트) 확인")
    return {"path": str(out), "base": _base_label(), "programs": progs, "log": log, "dropped_notes": dropped[:20],
            "next": ("GX Works2에서 열고 [도구]→[프로그램 체크]. 'MAIN·ST2와 2중 코일'과 ST2_SEQ M3150은 원래 있던 경고. "
                     "PLC 쓰기는 사람이 직접(STOP 상태에서 파라미터+프로그램).") if tg["own"] else
                    (f"GX Works2에서 열고 [도구]→[프로그램 체크]. {tg['id']}은(는) 다른 팀 PLC라 그 팀과 내용을 확인한 뒤 "
                     "사람이 직접 PLC에 씀(Studio는 쓰지 않음).")}


def _gname(k: str, t_progs: dict) -> str | None:
    for c in _cands(k):
        if c in t_progs:
            return c
    up = {n.upper(): n for n in t_progs}
    return up.get(k.upper())


# ---------------------------------------------------------------- 시뮬레이터
def run_sim(scenarios: list[str] | None = None, compare_original: bool = False) -> dict:
    """가상 라인(센서·컨베이어 모형)에 작업본 래더를 돌린다. 시나리오: 정상_단독, 정상_연계, 팔레트_없음, 도중_걸림, X12_고장, 검사_NG"""
    import sim
    if not target()["own"]:
        raise ToolError(f"{target()['id']}은(는) 시뮬레이터 모형이 없습니다(ST2만). 바뀐 줄은 diff_program으로 확인")
    sim.BASE_PROGS = _base_progs()
    try:
        import plc_program
        sim.SCAN = plc_program.scan_programs(plc_program.gxw_param(target()["template"])) or None
    except Exception:  # noqa: BLE001
        sim.SCAN = None
    pick = [s for s in sim.SCENARIOS if not scenarios or s.name in scenarios]
    if not pick:
        raise ToolError("시나리오 이름: " + ", ".join(s.name for s in sim.SCENARIOS))
    res = []
    for sc in pick:
        item = {"scenario": sc.name, "desc": sc.desc}
        for kind in (("orig", "work") if compare_original else ("work",)):
            r = sim.run(sc, kind)
            item["기준" if kind == "orig" else "작업본"] = sim.summary(r).strip() + (
                f"\n  경고: {r['warn'][:3]}" if r["warn"] else "")
        res.append(item)
    return {"results": res, "note": "D200 스텝@초. 99=이상 정지, 90=HOLD, 0으로 돌아오면 한 사이클 끝"}


# ---------------------------------------------------------------- PLC 값 (읽기 전용)
def read_plc(devices: list[str]) -> dict:
    """대상 PLC 디바이스 값을 읽기만 한다 (예: D200, D212, X10, Y20, M3000, T213)"""
    devs = [d.strip().upper() for d in devices if str(d).strip()][:120]
    if not devs:
        raise ToolError("읽을 디바이스를 주세요")
    c = cfg()
    tg = target()
    if not tg["port"]:
        raise ToolError(f"{tg['id']}은(는) MC 포트가 없어 값을 읽을 수 없습니다")
    vals, how = None, ""
    try:
        import urllib.request
        with urllib.request.urlopen(c["viewer_url"] + "/api/state", timeout=3) as r:      # 뷰어가 다른 PLC를 보고 있으면 거치지 않음
            if json.loads(r.read().decode("utf-8")).get("cfg", {}).get("mc_host") not in (None, tg["host"]):
                raise RuntimeError("뷰어가 다른 PLC를 보는 중")
        req = urllib.request.Request(c["viewer_url"] + "/api/values", data=json.dumps({"devs": devs}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=4) as r:
            j = json.loads(r.read().decode("utf-8"))
        if not j.get("error"):
            vals, how = j["values"], "래더 뷰어 연결(MC 읽기)"
    except Exception:  # noqa: BLE001
        pass
    if vals is None:
        src = core.McSource(tg["host"], tg["port"])
        try:
            vals, how = src.read(devs), f"MC 직접 읽기 {tg['id']} {tg['host']}:{tg['port']}"
        finally:
            src.close()
    try:
        import explain_ko
        enums = explain_ko.ENUMS if tg["own"] else {}
        steps = explain_ko.STEPS if tg["own"] else {}
    except Exception:  # noqa: BLE001
        enums, steps = {}, {}
    meaning = {}
    for d in devs:
        v = vals.get(d)
        if d in steps and isinstance(v, int):
            meaning[d] = steps[d].get(v, "") if isinstance(steps[d], dict) else ""
        elif d in enums and isinstance(v, int):
            meaning[d] = f"{enums[d][0]}: {enums[d][1].get(v, v)}"
    return {"at": time.strftime("%H:%M:%S"), "via": how, "values": {d: vals.get(d) for d in devs},
            "meaning": meaning}


# ---------------------------------------------------------------- PLC 프로그램 (읽기 전용)
def _via_viewer(path: str, body: dict) -> dict | None:
    """래더 뷰어가 켜져 있으면 뷰어를 거친다 — 뷰어가 값 보기용으로 같은 MC 포트를 쥐고 있어서(포트 하나에 연결 하나)"""
    import urllib.request
    try:
        req = urllib.request.Request(cfg()["viewer_url"] + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=180) as r:
            j = json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not j.pop("ok", False):
        raise ToolError(j.get("error") or "실패")
    return j


def plc_read() -> dict:
    """대상 PLC의 프로그램·파라미터를 읽어 본 파일과 비교한다. PLC에 쓰지 않는다."""
    pid = target()["id"]
    return _via_viewer("/api/plc/read", {"plc": pid}) or plc_read_local(pid)


def plc_make_base(start_work: bool = True) -> dict:
    """가장 최근에 PLC에서 읽은 것과 똑같은 .gxw를 본 파일로 정한다(다르면 ST2_PLCRead_날짜_시각.gxw를 새로 만듦).
    start_work=true면 작업본도 그 본 파일 내용으로 다시 시작(이전 작업본은 work\\_backup)."""
    pid = target()["id"]
    return (_via_viewer("/api/plc/base", {"start_work": start_work, "plc": pid})
            or plc_make_base_local(start_work, pid))


def plc_read_local(plc_id: str | None = None) -> dict:
    import plc_program
    tg = target(plc_id or plc_program.OWN)
    try:
        r = plc_program.read_any(tg["id"])          # MC 파일 읽기, 안 되면 GX Works2로 읽어 저장한 .gxw
    except plc_program.PlcReadError as e:
        raise ToolError(str(e))
    progs = r.pop("_progs")
    t = tg["template"]
    out = dict(r, plc=tg["id"], base=t.name if t else "")
    if t and t.exists():
        cmp = plc_program.compare(progs, t)
        qpa = Path(r["folder"]) / "PARAM.QPA"
        out["compare"] = [{k: v for k, v in x.items() if k != "diff" or len(v) < 3000} for x in cmp["rows"]]
        out["programs_same_as_base"] = cmp["same"]
        out["param_vs_base"] = plc_program.param_state(qpa.read_bytes() if qpa.exists() else b"",
                                                       plc_program.gxw_param(t))
    return out


def plc_make_base_local(start_work: bool = True, plc_id: str | None = None) -> dict:
    import plc_program
    pid = target(plc_id or plc_program.OWN)["id"]
    try:
        b = plc_program.make_base(plc_id=pid)
        if start_work:
            b["work"] = plc_program.start_work(b["base"], plc_id=pid)
    except plc_program.PlcReadError as e:
        raise ToolError(str(e))
    return b


# ---------------------------------------------------------------- 도구 목록 (AI에게 보여 줌)
TOOLS = {
    "list_programs": (list_programs, "지금 대상 PLC(target: 사용자가 [래더] 탭에서 고른 PLC)와 그 래더 프로그램 목록, 기준(본 파일, PLC와 같은지), "
                      "작업본이 기준과 다른지. 일을 시작할 때 먼저 부른다",
                      {}),
    "read_program": (read_program, "프로그램 하나를 IL 글(한 줄에 명령 하나, ';' 뒤는 메모)로 읽는다. 작업본이 없으면 기준. original=true면 기준(본 파일)",
                     {"name": {"type": "string"}, "original": {"type": "boolean"}}),
    "diff_program": (diff_program, "기준(본 파일) 대비 작업본에서 바뀐 줄", {"name": {"type": "string"}}),
    "write_program": (write_program, "프로그램 작업본을 통째로 바꾼다(자동 백업). text는 read_program 형식의 전체 글",
                      {"name": {"type": "string"}, "text": {"type": "string"}, "reason": {"type": "string"}}),
    "run_sim": (run_sim, "가상 라인 시뮬레이터로 작업본 시험(ST2=PLC30만). scenarios 생략하면 전부",
                {"scenarios": {"type": "array", "items": {"type": "string"}}, "compare_original": {"type": "boolean"}}),
    "build_gxw": (build_gxw, "작업본으로 새 .gxw 파일을 만든다. 이름은 <접두>_<hint>_MMDD_HHMM, 확장자 빼고 30자 안(GX Works2 한도) (PLC30=ST2, PLC10=ST1, PLC40=ST3). "
                  "hint는 고친 내용을 12자 안의 짧은 영어로(예: OutExt2s, StopNow, 한글 금지, 길면 잘림). 지금 본 파일(PLC에 들어 있는 것)에 "
                  "바뀐 프로그램만 넣는다(파라미터 그대로). 그 PLC .gxw 폴더의 변경기록.txt에 한 줄 남긴다. PLC에는 쓰지 않는다",
                  {"hint": {"type": "string"}}),
    "set_base": (set_base, "사용자가 어떤 .gxw를 PLC에 썼다고 분명히 말했을 때만, 그 파일을 다음 만들기의 본 파일로 정한다",
                 {"file_name": {"type": "string"}}),
    "read_plc": (read_plc, "대상 PLC 디바이스 값을 읽기만 한다", {"devices": {"type": "array", "items": {"type": "string"}}}),
    "plc_read": (plc_read, "대상 PLC에 지금 들어 있는 프로그램·파라미터를 읽어(읽기 전용) 본 파일과 같은지 비교한다. "
                 "PLC FTP가 켜져 있으면(포트 21) FTP로 직접 읽고(GX Works2 없이), 아니면 사용자가 GX Works2 [PLC 읽기] 후 "
                 "그 PLC의 plc_read 폴더에 저장한 가장 새 .gxw를 가져온다(MC로는 프로그램을 못 내줌). "
                 "그런 파일이 없으면 오류에 사용자가 할 일이 적혀 있으니 그대로 안내한다", {}),
    "plc_make_base": (plc_make_base, "최근 PLC 읽기 결과와 똑같은 .gxw(프로그램+파라미터)를 본 파일로 정하고 작업본을 거기서 다시 시작한다. "
                      "작업본의 고친 내용이 사라지므로(백업은 됨) 사용자가 PLC 기준으로 다시 시작하자고 했을 때만",
                      {"start_work": {"type": "boolean"}}),
}
REQUIRED = {"build_gxw": ["hint"], "set_base": ["file_name"], "read_program": ["name"], "diff_program": ["name"], "write_program": ["name", "text"], "read_plc": ["devices"]}


def schemas() -> list[dict]:
    return [{"name": n, "description": d, "input_schema": {"type": "object", "properties": p,
                                                          "required": REQUIRED.get(n, [])}}
            for n, (_, d, p) in TOOLS.items()]


def call(name: str, args: dict) -> dict:
    if name not in TOOLS:
        raise ToolError(f"모르는 도구: {name}")
    use_target()
    return TOOLS[name][0](**(args or {}))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    n = sys.argv[1] if len(sys.argv) > 1 else "list_programs"
    a = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(n, a), ensure_ascii=False, indent=1))
