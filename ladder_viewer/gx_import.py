"""GX Works2(한글판)에 out\\ 폴더의 CSV를 프로그램마다 읽어 넣고 변환(F4)까지 한다. PLC에는 쓰지 않는다.

안전:
  - '변환+RUN 중 쓰기', 'PLC 쓰기' 메뉴는 누르지 않는다 (변환은 '변환(B)'만, 'RUN'이 든 메뉴는 거름).
  - 모니터 중이면 시작하지 않는다 (모니터 쓰기 모드에서는 F4가 RUN 중 쓰기가 된다).
  - 'PLC·RUN 중·온라인' 말이 든 창은 취소하고 멈춘다. 처음 보는 창은 내용을 보여 주고 y/n을 묻는다.

순서:
  1. 창 확인 → [프로젝트]→[저장] → .gxw를 backup\\<시각>\\에 복사
  2. 복사한 .gxw를 화면 없이 바로 읽어 프로그램마다 저장소 원본(data\\)과 비교 (작업본은 그 원본을 고친 것)
  3. 프로그램마다: 내비게이션에서 열기 → [편집]→[CSV 파일에서 읽기] out\\<프로그램>.csv → [변환/컴파일]→[변환(B)]
  4. [프로젝트]→[저장], 결과 요약

    python gx_import.py              바뀐 프로그램만 (작업본이 원본과 다른 것)
    python gx_import.py ST2_SEQ ...  고른 프로그램만
    python gx_import.py --check      확인만 (아무것도 누르지 않음): 창 상태, 프로그램 이름, 원본 비교
    python gx_import.py --force      PLC 쪽(.gxw) 래더가 저장소 원본과 달라도 넣기
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore")

BASE = Path(__file__).resolve().parent
OUT = BASE / "out"
DATA = BASE / "data"
NAMES = {"DUMMY_MAIN": ["ST2_SOLO", "DUMMY_MAIN", "DUMMY"], "MOCK_GW": ["MOCK_GW", "GW"]}   # PLC30에는 DUMMY·GW로 들어 있음
DANGER = ("PLC 쓰기", "PLC에 쓰", "RUN 중", "RUN중", "온라인 프로그램 변경", "원격 조작", "리모트", "PLC 메모리", "포맷")
SAFE = ("CSV 파일에 씁니다", "CSV 파일을 읽", "CSV 파일에서 읽", "읽기를 완료", "변환을 완료", "저장하시겠습니까")
YES = ("예(Y)", "예", "확인", "OK", "열기(O)", "저장(S)", "열기", "저장")
NO = ("아니요(N)", "아니오(N)", "아니요", "아니오", "취소", "Cancel")
BM_CLICK = 0x00F5


class Stop(Exception):
    pass


class Log:
    def __init__(self, folder: Path):
        self.f = folder / "기록.txt"

    def __call__(self, msg: str):
        line = f"{datetime.now():%H:%M:%S} {msg}"
        print(line, flush=True)
        with self.f.open("a", encoding="utf-8") as fp:
            fp.write(line + "\n")


def _ins(seq):
    return [str(i) for i in seq if i.op != "NOTE"]


def changed_programs() -> list[str]:
    import core
    src = core.load_source(str(DATA))["programs"]
    res = []
    for p in src:
        w = core.load_work(p)
        if w is not None and _ins(w) != _ins(src[p]) and (OUT / f"{p}.csv").exists():
            res.append(p)
    return res


def compare_gxw(gxw: Path, progs: list[str], names: dict) -> dict:
    """{프로그램: (같음?, 한 줄 설명)} — .gxw를 직접 읽어 저장소 원본과 비교"""
    import core
    g = core.load_source(str(gxw))["programs"]
    d = core.load_source(str(DATA))["programs"]
    res = {}
    for p in progs:
        gn = names.get(p)
        if gn not in g:
            res[p] = (False, "GX 프로젝트에 이 프로그램이 없음")
            continue
        a, b = _ins(d[p]), _ins(g[gn])
        if a == b:
            res[p] = (True, "GX 래더 = 저장소 원본")
            continue
        add = sum(1 for x in difflib.ndiff(b, a) if x.startswith("+ "))
        rem = sum(1 for x in difflib.ndiff(b, a) if x.startswith("- "))
        res[p] = (False, f"GX 래더가 저장소 원본과 다름 (저장소 쪽이 {add}줄 더 있고 {rem}줄 없음) — "
                         f"넣으면 저장소에 먼저 들어간 변경도 같이 들어감")
    return res


class GX:
    def __init__(self, log: Log, ask: bool = True):
        from pywinauto import Desktop
        self.uia = Desktop(backend="uia")
        self.w32 = Desktop(backend="win32")
        self.log, self.ask = log, ask
        wins = list(self.uia.windows(class_name="GXW2FrameWnd"))
        if not wins:
            raise Stop("GX Works2 창이 없습니다. GX Works2를 켜고 프로젝트를 여세요.")
        self.w = wins[0]
        self.pid = self.w.process_id()

    # ---------------- 상태
    def title(self) -> str:
        return self.w.window_text()

    def check_state(self):
        t = self.title()
        bad = []
        if "프로젝트 미설정" in t:
            bad.append("① 프로젝트가 아직 .gxw로 저장되지 않았습니다 → [프로젝트]→[다른 이름으로 저장]")
        if "모니터" in t:
            bad.append("② 모니터 중입니다 → [온라인]→[모니터]→[모니터 정지](Alt+F3), 쓰기 모드도 끄기")
        if self.dialogs():
            bad.append("③ GX Works2에 열린 대화 상자가 있습니다 → 닫기")
        if bad:
            raise Stop(" / ".join(bad) + " — 하고 나서 다시 확인하세요.")

    def project_path(self) -> Path | None:
        m = re.search(r"([A-Za-z]:\\[^\[\]]*?\.gxw)", self.title(), re.I)
        return Path(m.group(1)) if m and Path(m.group(1)).exists() else None

    def tree_items(self) -> dict:
        res = {}
        for t in self.w.descendants(control_type="Tree"):
            stack = list(t.children())
            while stack:
                c = stack.pop()
                if c.element_info.control_type == "TreeItem":
                    res.setdefault(c.window_text(), c)
                    stack += list(c.children())
        return res

    # ---------------- 메뉴 (마우스로 누름: invoke는 대화 상자가 닫힐 때까지 안 돌아옴)
    def menu(self, top: str, item_prefix: str, forbid: tuple = ()):
        from pywinauto.keyboard import send_keys
        bars = [c for c in self.w.descendants(control_type="MenuBar")
                if any(i.window_text() == top for i in c.children())]
        if not bars:
            raise Stop("GX Works2 메뉴바를 못 찾았습니다.")
        tops = [i for i in bars[0].children() if i.window_text() == top]
        if not tops:
            raise Stop(f"메뉴 '{top}'를 못 찾았습니다.")
        cand = []
        for _ in range(3):
            self.w.set_focus()
            tops[0].expand()
            for _ in range(10):
                time.sleep(0.3)
                items = [x for q in self.uia.windows(process=self.pid) for x in q.descendants(control_type="MenuItem")]
                cand = [x for x in items if x.window_text().startswith(item_prefix)
                        and not any(f in x.window_text() for f in forbid)]
                if cand:
                    break
            if cand:
                break
            send_keys("{ESC}{ESC}")
            time.sleep(0.5)
        if not cand:
            send_keys("{ESC}{ESC}")
            raise Stop(f"메뉴 '{top} → {item_prefix}'를 못 찾았습니다.")
        it = cand[0]
        label = it.window_text().split("\t")[0]
        if any(k in label for k in ("RUN", "PLC 쓰기")):
            send_keys("{ESC}{ESC}")
            raise Stop(f"위험한 메뉴라 누르지 않았습니다: {label}")
        if not it.is_enabled():
            send_keys("{ESC}{ESC}")
            raise Stop(f"메뉴 '{top} → {label}'가 꺼져 있습니다 (읽기 전용이거나 편집 창이 아님).")
        it.click_input()

    # ---------------- 대화 상자 (win32로 봐야 보인다)
    def dialogs(self):
        res = []
        for w in self.w32.windows(process=self.pid, class_name="#32770"):
            try:
                if w.is_visible():
                    res.append(w)
            except Exception:
                pass
        return res

    @staticmethod
    def _btn_name(b) -> str:
        return b.window_text().replace("&", "")

    def dialog_text(self, dlg) -> str:
        parts = [dlg.window_text()]
        for c in dlg.descendants():
            try:
                if c.class_name() == "Static" and c.window_text().strip():
                    parts.append(c.window_text().strip().replace("\n", " "))
            except Exception:
                pass
        return " | ".join(parts)

    def press(self, dlg, names) -> str:
        for b in dlg.descendants():
            try:
                if b.class_name() == "Button" and self._btn_name(b) in names and b.is_enabled():
                    b.post_message(BM_CLICK)
                    return self._btn_name(b)
            except Exception:
                pass
        return ""

    def is_file_dialog(self, dlg) -> bool:
        cls = {c.class_name() for c in dlg.descendants()}
        return "ComboBoxEx32" in cls or "DUIViewWndClassName" in cls or "DirectUIHWND" in cls

    def fill_file(self, dlg, path: Path):
        edit = None
        for c in dlg.descendants():
            try:
                if c.class_name() == "Edit" and c.control_id() in (1148, 1152):
                    edit = c
                    break
            except Exception:
                pass
        if edit is None:
            edits = [c for c in dlg.descendants() if c.class_name() == "Edit"]
            edit = edits[0] if edits else None
        if edit is None:
            raise Stop("파일 창에서 파일 이름 칸을 못 찾았습니다.")
        edit.set_edit_text(str(path))
        time.sleep(0.3)
        for c in dlg.children():
            if c.class_name() == "Button" and c.control_id() == 1:
                c.post_message(BM_CLICK)
                return
        if not self.press(dlg, YES):
            raise Stop("파일 창에서 [열기/저장]을 못 찾았습니다.")

    def settle(self, file: Path | None, wait: float, need_file: bool = False):
        """뜨는 창을 처리하고, 창이 1.5초 동안 안 뜨면 끝"""
        end = time.time() + wait
        quiet_since = time.time()
        file_done = not need_file
        while time.time() < end:
            ds = self.dialogs()
            if not ds:
                if file_done and time.time() - quiet_since > 1.5:
                    return
                time.sleep(0.25)
                continue
            dlg = ds[0]
            text = self.dialog_text(dlg)
            if self.is_file_dialog(dlg):
                if file is None or file_done:
                    self.press(dlg, NO)
                    raise Stop(f"생각하지 못한 파일 창이 떠서 취소했습니다: {text}")
                self.fill_file(dlg, file)
                file_done = True
            elif "모니터 중" in text:
                self.press(dlg, YES)
                raise Stop("GX Works2가 아직 모니터 중이라 CSV를 못 읽습니다 → Alt+F3(모니터 정지)")
            elif any(k in text for k in DANGER):
                self.press(dlg, NO)
                raise Stop(f"PLC 쓰기와 관련된 창이 떠서 취소하고 멈췄습니다: {text}")
            elif any(k in text for k in SAFE):
                b = self.press(dlg, YES)
                self.log(f"    GX 창: {text} → [{b or '?'}]")
            else:
                self.log(f"    GX 창: {text}")
                if self.ask:
                    a = input("    이 창에서 [예/확인]을 누를까요? (y = 누름, n = 취소하고 멈춤) ").strip().lower()
                    if a != "y":
                        self.press(dlg, NO)
                        raise Stop(f"사람이 멈췄습니다: {text}")
                b = self.press(dlg, YES)
                if not b:
                    raise Stop(f"누를 단추를 못 찾았습니다: {text}")
                self.log(f"    → [{b}]")
            time.sleep(0.8)
            quiet_since = time.time()
            end = time.time() + wait
        if not file_done:
            raise Stop("파일 고르는 창이 뜨지 않았습니다.")
        raise Stop(f"{wait:.0f}초 동안 GX Works2 창이 계속 떠 있어 멈췄습니다.")

    def open_program(self, name: str):
        pat = re.compile(rf"^\[PRG\]\S*\s{re.escape(name)}\s\d+스텝")
        for c in self.w.descendants(control_type="Window"):
            if pat.match(c.window_text()):
                try:
                    c.set_focus()
                except Exception:
                    pass
                for _ in range(10):
                    time.sleep(0.3)
                    if re.search(rf"\]\S*\s{re.escape(name)}\s", self.title()):
                        return
        items = self.tree_items()
        if name not in items:
            raise Stop(f"내비게이션에 프로그램 '{name}'이(가) 없습니다.")
        items[name].double_click_input()
        for _ in range(20):
            time.sleep(0.3)
            if re.search(rf"\]?\S*\s{re.escape(name)}\s", self.title() + " "):
                return
        raise Stop(f"'{name}' 편집 창이 앞에 오지 않았습니다 (제목: {self.title()}).")


def main(argv):
    check = "--check" in argv
    force = "--force" in argv
    ask = "--yes" not in argv
    progs = [a for a in argv if not a.startswith("--")] or changed_programs()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = BASE / "backup" / ("_확인" if check else stamp)
    if check and folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    log = Log(folder)
    log(f"대상: {', '.join(progs) if progs else '(없음)'}{'  [확인만]' if check else ''}")
    if not progs:
        log("바뀐 프로그램이 없습니다.")
        return 0
    result: dict[str, str] = {}
    try:
        gx = GX(log, ask=ask)
        log(f"GX Works2: {gx.title()}")
        try:
            gx.check_state()
        except Stop as e:
            if check:
                pp = gx.project_path()
                if pp:
                    rev = {c: p for p in progs for c in NAMES.get(p, [p])}
                    import core
                    have = core.load_source(str(pp))["programs"]
                    nm = {p: next((c for c in NAMES.get(p, [p]) if c in have), None) for p in progs}
                    for p, (ok, why) in compare_gxw(pp, progs, nm).items():
                        log(f"  {'✔' if ok else '✖'} {p}: {why}")
                log("지금은 시작 못 함: " + str(e))
                return 0
            raise
        items = gx.tree_items()
        names = {p: next((c for c in NAMES.get(p, [p]) if c in items), None) for p in progs}
        miss = [p for p, n in names.items() if not n]
        if miss:
            raise Stop("GX 프로젝트에 없는 프로그램: " + ", ".join(miss))
        if check:
            pp = gx.project_path()
            if pp:
                for p, (ok, why) in compare_gxw(pp, progs, names).items():
                    log(f"  {'✔' if ok else '✖'} {p} (GX {names[p]}): {why}")
            log("시작할 수 있는 상태입니다.")
            return 0
        if ask:
            input("GX Works2 화면을 건드리지 마세요. 시작하려면 Enter… ")
        # 1. 저장·백업
        gx.menu("프로젝트(P)", "저장(S)")
        gx.settle(None, wait=10)
        pp = gx.project_path()
        if not pp:
            raise Stop("저장된 .gxw 경로를 창 제목에서 못 찾았습니다.")
        bk = folder / pp.name
        shutil.copy2(pp, bk)
        log(f"백업: {bk}")
        # 2. 비교 (화면 없이)
        cmp = compare_gxw(bk, progs, names)
        # 3. 넣기
        for p in progs:
            ok, why = cmp[p]
            if not ok and not force:
                result[p] = "건너뜀: " + why
                log(f"✖ {p} 건너뜀 — {why}")
                continue
            log(f"▶ {p} 넣는 중 (GX {names[p]})" + ("" if ok else " — " + why))
            t0 = time.time()
            gx.open_program(names[p])
            gx.menu("편집(E)", "CSV 파일에서 읽기")
            gx.settle(OUT / f"{p}.csv", wait=20, need_file=True)
            gx.menu("변환/컴파일(C)", "변환(B)", forbid=("RUN", "모든"))
            gx.settle(None, wait=20)
            result[p] = "완료"
            log(f"✔ {p} 완료 ({time.time() - t0:.0f}초)")
        gx.menu("프로젝트(P)", "저장(S)")
        gx.settle(None, wait=10)
        return 0
    except Stop as e:
        log(f"멈춤: {e}")
        log(f"되돌리기: backup\\{folder.name}\\ 의 .gxw를 GX Works2에서 열면 넣기 전으로 돌아갑니다.")
        return 2
    except KeyboardInterrupt:
        log("사람이 멈춤 (Ctrl+C)")
        return 3
    finally:
        if not check and progs:
            done = [p for p, r in result.items() if r == "완료"]
            log("──── 결과 ────")
            for p in progs:
                log(f"  {p}: {result.get(p, '못 함 (위 멈춤 참고)')}")
            log(f"넣은 것 {len(done)}개 / {len(progs)}개. PLC 쓰기는 하지 않았습니다."
                + (" GX Works2에서 확인한 뒤 직접 [온라인]→[PLC 쓰기]." if done else ""))


if __name__ == "__main__":
    os.chdir(BASE)
    sys.path.insert(0, str(BASE))
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    code = main(sys.argv[1:])
    if "--check" not in sys.argv and "--yes" not in sys.argv:
        try:
            input("끝났습니다. Enter를 누르면 이 창이 닫힙니다… ")
        except EOFError:
            pass
    sys.exit(code)
