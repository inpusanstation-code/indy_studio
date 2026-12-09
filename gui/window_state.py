"""
창 크기·위치 기억 (pywebview)
============================
마지막으로 사용자가 맞춰 둔 창 크기·위치·최대화 상태를 window_state.json 에 저장하고,
다음 실행 때 그대로 복원한다.

- 크기/위치는 pywebview 논리 픽셀 기준. pywebview 버전에 따라 이벤트가 물리 픽셀(배율 적용)로
  들어오는 경우가 있어, 시작할 때 '요청한 크기 ÷ 실제 보고된 크기' 비율을 재서 보정한다
  (그래야 125%·150% 배율 PC에서 켤 때마다 창이 커지지 않는다).
- 최소화·최대화 중의 크기는 '보통 크기'로 저장하지 않는다 (최대화 여부만 따로 저장).
- 모니터를 뺀 경우처럼 저장된 위치가 화면 밖이면 위치는 버리고 가운데에 띄운다.
- 저장은 바뀐 뒤 1초 뒤 + 창 닫을 때. 콘솔 X 로 꺼져도 마지막 상태가 남는다.
"""
import json
import os
import threading
import time

DEFAULT_W, DEFAULT_H = 1440, 900
MIN_W, MIN_H = 1100, 700


def _later(sec, fn, arg):
    t = threading.Timer(sec, fn, args=(arg,))
    t.daemon = True
    t.start()


class WindowState:
    def __init__(self, path, default=(DEFAULT_W, DEFAULT_H), min_size=(MIN_W, MIN_H)):
        self.path = path
        self.min_w, self.min_h = min_size
        self.width, self.height = default
        self.x = self.y = None
        self.maximized = False
        self._minimized = False
        self._ratio = 1.0            # 보고값 ÷ 논리값 (보통 1.0)
        self._req = (self.width, self.height)
        self._ready = False          # shown 이후부터 기록 (시작 중 이벤트 무시)
        self._lock = threading.Lock()
        self._save_timer = None
        self._pending = None         # (w, h, t) 최대화 직전의 크기 이벤트 걸러내기용
        self.load()

    # ---------- 파일 ----------
    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        try:
            w, h = int(d.get("width", 0)), int(d.get("height", 0))
            if w >= self.min_w and h >= self.min_h and w < 20000 and h < 20000:
                self.width, self.height = w, h
            x, y = d.get("x"), d.get("y")
            if isinstance(x, int) and isinstance(y, int) and x > -20000 and y > -20000:
                self.x, self.y = x, y
            self.maximized = bool(d.get("maximized", False))
        except (TypeError, ValueError):
            pass

    def save(self):
        with self._lock:
            d = {"width": self.width, "height": self.height,
                 "x": self.x, "y": self.y, "maximized": self.maximized}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=2)
            for i in range(5):                    # 백신·탐색기가 잡고 있을 때(WinError 5) 재시도
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:
                    time.sleep(0.1 * (i + 1))
        except OSError:
            pass

    def _schedule_save(self):
        with self._lock:
            if self._save_timer:
                self._save_timer.cancel()
            self._save_timer = threading.Timer(1.0, self.save)
            self._save_timer.daemon = True
            self._save_timer.start()

    # ---------- 창 만들기 ----------
    def window_kwargs(self, screens=None):
        """webview.create_window 에 넘길 width/height/x/y"""
        kw = {"width": self.width, "height": self.height, "min_size": (self.min_w, self.min_h)}
        self._req = (self.width, self.height)
        if self.x is not None and self._on_screen(self.x, self.y, screens):
            kw["x"], kw["y"] = self.x, self.y
        return kw

    def _on_screen(self, x, y, screens):
        """창 왼쪽 위 근처(제목줄)가 어느 화면 안에 있는지. 화면 정보를 못 얻으면 믿고 사용."""
        if not screens:
            return True
        px, py = x + 100, y + 15
        for s in screens:
            try:
                sx, sy = getattr(s, "x", 0) or 0, getattr(s, "y", 0) or 0
                sw, sh = s.width, s.height
            except AttributeError:
                continue
            for k in (1.0, self._guess_scale()):          # 화면 정보가 물리 픽셀인 버전 대비
                if sx / k <= px < (sx + sw) / k and sy / k <= py < (sy + sh) / k:
                    return True
        return False

    @staticmethod
    def _guess_scale():
        if os.name != "nt":
            return 1.0
        try:
            import ctypes
            return (ctypes.windll.shcore.GetScaleFactorForDevice(0) or 100) / 100.0
        except Exception:
            return 1.0

    # ---------- pywebview 이벤트 ----------
    def attach(self, win):
        ev = getattr(win, "events", None)
        if ev is None:
            return
        self._win = win
        for name, fn in (("shown", self._on_shown), ("resized", self._on_resized),
                         ("moved", self._on_moved), ("maximized", self._on_maximized),
                         ("minimized", self._on_minimized), ("restored", self._on_restored),
                         ("closing", self._on_closing)):
            e = getattr(ev, name, None)
            if e is not None:
                e += fn

    def _on_shown(self, *a):
        # 요청한 크기와 실제 보고되는 크기를 비교해서 배율 보정값을 정한다
        try:
            rw = int(self._win.width)
            if rw > 0 and self._req[0] > 0:
                r = rw / float(self._req[0])
                if 0.9 < r < 1.1:
                    r = 1.0
                if 0.5 <= r <= 4.0:
                    self._ratio = r
        except Exception:
            pass
        self._ready = True
        if self.maximized:
            try:
                self._win.maximize()
            except Exception:
                pass

    def _on_resized(self, width, height, *a):
        if not self._ready or self._minimized or self.maximized:
            return
        w, h = int(round(width / self._ratio)), int(round(height / self._ratio))
        if w < self.min_w * 0.9 or h < self.min_h * 0.9:      # 최소화 등 비정상 값
            return
        self._pending = (w, h)
        # 최대화 이벤트가 크기 이벤트보다 늦게 오는 경우가 있어 잠깐 기다렸다 확정
        _later(0.4, self._commit_size, (w, h))

    def _commit_size(self, wh):
        if self._pending != wh or self.maximized or self._minimized:
            return
        with self._lock:
            self.width, self.height = wh
        self._schedule_save()

    def _on_moved(self, x, y, *a):
        if not self._ready or self._minimized or self.maximized:
            return
        if x <= -20000 or y <= -20000:                         # Windows 최소화 좌표(-32000)
            return
        nx, ny = int(round(x / self._ratio)), int(round(y / self._ratio))
        _later(0.4, self._commit_pos, (nx, ny))

    def _commit_pos(self, xy):
        if self.maximized or self._minimized:
            return
        with self._lock:
            self.x, self.y = xy
        self._schedule_save()

    def _on_maximized(self, *a):
        self._pending = None
        self.maximized = True
        self._minimized = False
        self._schedule_save()

    def _on_minimized(self, *a):
        self._pending = None
        self._minimized = True

    def _on_restored(self, *a):
        if self._minimized:
            self._minimized = False      # 최소화에서 복원: 최대화 여부는 그대로
            return
        self.maximized = False
        self._schedule_save()

    def _on_closing(self, *a):
        with self._lock:
            if self._save_timer:
                self._save_timer.cancel()
        self.save()
