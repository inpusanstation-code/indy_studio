"""
창 크기·위치 기억 시험 (pywebview 없이 가짜 창으로)
    python tests/test_window_state.py
"""
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
from gui.window_state import WindowState  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  [OK] " if cond else "  [FAIL] ") + name + ("" if cond else f"  {info}"))


class Ev:
    def __init__(self):
        self.h = []

    def __iadd__(self, fn):
        self.h.append(fn)
        return self

    def fire(self, *a):
        for f in self.h:
            f(*a)


class Events:
    def __init__(self):
        for n in ("shown", "resized", "moved", "maximized", "minimized", "restored", "closing"):
            setattr(self, n, Ev())


class FakeWin:
    """ratio: 보고값 ÷ 논리값 (옛 pywebview 가 물리 픽셀로 보고하는 경우 흉내)"""
    def __init__(self, kw, ratio=1.0):
        self.events = Events()
        self.ratio = ratio
        self.width = int(kw["width"] * ratio)
        self.height = int(kw["height"] * ratio)
        self.maximize_called = False

    def maximize(self):
        self.maximize_called = True
        self.events.maximized.fire()


class Scr:
    def __init__(self, x, y, w, h):
        self.x, self.y, self.width, self.height = x, y, w, h


def launch(path, ratio=1.0, screens=None):
    ws = WindowState(path)
    kw = ws.window_kwargs(screens)
    win = FakeWin(kw, ratio)
    ws.attach(win)
    win.events.shown.fire()
    return ws, kw, win


def main():
    tmp = tempfile.mkdtemp(prefix="winstate_")
    path = os.path.join(tmp, "window_state.json")
    print("1. 처음 실행: 기본 크기")
    ws, kw, win = launch(path)
    check("기본 1440x900", (kw["width"], kw["height"]) == (1440, 900), str(kw))
    check("위치 없음 → 가운데", "x" not in kw)
    win.events.resized.fire(1600, 1000)
    win.events.moved.fire(120, 80)
    time.sleep(1.8)
    check("1초 뒤 자동 저장", os.path.exists(path))
    win.events.closing.fire()
    d = json.load(open(path, encoding="utf-8"))
    check("저장 값", (d["width"], d["height"], d["x"], d["y"], d["maximized"]) == (1600, 1000, 120, 80, False), str(d))

    print("2. 다시 실행: 그대로 복원")
    ws, kw, win = launch(path)
    check("크기·위치 복원", (kw["width"], kw["height"], kw.get("x"), kw.get("y")) == (1600, 1000, 120, 80), str(kw))

    print("3. 최대화 → 닫기: 보통 크기는 유지, 최대화만 기억")
    win.events.maximized.fire()
    win.events.resized.fire(2560, 1400)
    win.events.moved.fire(-8, -8)
    time.sleep(0.6)
    win.events.closing.fire()
    d = json.load(open(path, encoding="utf-8"))
    check("최대화 크기는 저장 안 함", (d["width"], d["height"], d["x"], d["y"]) == (1600, 1000, 120, 80), str(d))
    check("최대화 기억", d["maximized"] is True)
    ws, kw, win = launch(path)
    check("다시 켜면 최대화", win.maximize_called and (kw["width"], kw["height"]) == (1600, 1000))
    win.events.restored.fire()
    win.events.closing.fire()
    check("복원하면 최대화 해제", json.load(open(path, encoding="utf-8"))["maximized"] is False)

    print("4. 최소화 중 값(-32000)은 무시")
    ws, kw, win = launch(path)
    win.events.minimized.fire()
    win.events.moved.fire(-32000, -32000)
    win.events.resized.fire(160, 28)
    win.events.restored.fire()
    time.sleep(0.6)
    win.events.closing.fire()
    d = json.load(open(path, encoding="utf-8"))
    check("최소화 값 무시", (d["width"], d["height"], d["x"], d["y"]) == (1600, 1000, 120, 80), str(d))

    print("5. 배율 125% PC에서 물리 픽셀로 보고되는 경우: 켤 때마다 커지지 않음")
    for i in range(3):
        ws, kw, win = launch(path, ratio=1.25)
        win.events.resized.fire(win.width, win.height)       # 손대지 않았는데 같은 크기 이벤트
        time.sleep(0.6)
        win.events.closing.fire()
    d = json.load(open(path, encoding="utf-8"))
    check("3번 켜도 1600x1000 그대로", (d["width"], d["height"]) == (1600, 1000), str(d))
    ws, kw, win = launch(path, ratio=1.25)
    win.events.resized.fire(int(1700 * 1.25), int(1050 * 1.25))
    time.sleep(0.6)
    win.events.closing.fire()
    d = json.load(open(path, encoding="utf-8"))
    check("배율 PC에서 바꾼 크기 저장", (d["width"], d["height"]) == (1700, 1050), str(d))

    print("6. 화면 밖 위치(모니터 뺌) → 위치 버리고 가운데")
    json.dump({"width": 1500, "height": 900, "x": 3000, "y": 100, "maximized": False},
              open(path, "w", encoding="utf-8"))
    ws, kw, win = launch(path, screens=[Scr(0, 0, 1920, 1080)])
    check("화면 밖 → x/y 없음, 크기는 유지", "x" not in kw and kw["width"] == 1500, str(kw))
    ws, kw, win = launch(path, screens=[Scr(0, 0, 1920, 1080), Scr(1920, 0, 1920, 1080)])
    check("두 번째 모니터 있으면 위치 사용", kw.get("x") == 3000, str(kw))

    print("7. 깨진 파일·너무 작은 값")
    open(path, "w", encoding="utf-8").write("{깨짐")
    ws, kw, win = launch(path)
    check("깨진 파일 → 기본값", (kw["width"], kw["height"]) == (1440, 900))
    json.dump({"width": 300, "height": 200}, open(path, "w", encoding="utf-8"))
    ws, kw, win = launch(path)
    check("최소 크기보다 작으면 기본값", (kw["width"], kw["height"]) == (1440, 900))

    print(f"\n결과: {len(PASS)} 통과 / {len(FAIL)} 실패")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
