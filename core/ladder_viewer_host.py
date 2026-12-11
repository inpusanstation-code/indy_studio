"""래더 뷰어를 Studio 안에서 띄운다 — 뷰어 폴더의 server.py를 뒤에서 켜고(창 없음), Studio [래더] 탭이 그 화면을 보여 준다.

PLC 프로그램 읽기·본 파일 맞추기도 이 서버를 거친다(뷰어가 보는 파일도 같이 바뀌게). PLC에 쓰는 기능은 없다.
이미 누가 켜 둔 뷰어(실행.bat)가 같은 포트에 있으면 그것을 쓴다. Studio가 켠 것만 Studio가 끈다.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from core.ladder_chat import _NO_WINDOW, _python, load_cfg, viewer_dir


class LadderViewerHost:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()        # 화면 여러 곳에서 동시에 불러도 서버는 하나만

    # ------------------------------------------------------------ 위치
    def _dir(self) -> Path:
        return viewer_dir(load_cfg())

    def port(self) -> int:
        try:
            c = json.loads((self._dir() / "config.json").read_text(encoding="utf-8"))
            return int(c.get("port", 8780))
        except Exception:  # noqa: BLE001
            return 8780

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port()}"

    # ------------------------------------------------------------ 켜기·끄기
    def alive(self) -> bool:
        return self._state() is not None

    def _state(self) -> dict | None:
        try:
            with urllib.request.urlopen(self.url() + "/api/state", timeout=1.5) as r:
                return json.loads(r.read().decode("utf-8")) if r.status == 200 else None
        except Exception:  # noqa: BLE001
            return None

    def _code_ver(self) -> str:
        """뷰어 폴더 server.py 의 VIEWER_VER (떠 있는 뷰어가 이것과 다르면 예전 코드)"""
        try:
            m = re.search(r'^VIEWER_VER\s*=\s*"([^"]+)"', (self._dir() / "server.py").read_text(encoding="utf-8"), re.M)
            return m.group(1) if m else ""
        except OSError:
            return ""

    def _retire_old(self) -> str:
        """예전 코드로 떠 있는 뷰어를 끈다. 새 뷰어는 /api/shutdown, 그 전 뷰어는
        이 포트를 쓰는 프로세스 중 Studio가 켠 것(server.py --no-browser)만 끝낸다. 실행.bat으로 켠 뷰어는 두고 알린다."""
        try:
            urllib.request.urlopen(urllib.request.Request(self.url() + "/api/shutdown", data=b"{}", method="POST"),
                                   timeout=2).read()
        except Exception:  # noqa: BLE001
            pass
        for _ in range(10):
            if not self.alive():
                return ""
            time.sleep(0.3)
        if os.name != "nt":
            return "예전 뷰어가 아직 떠 있습니다"
        killed = []
        for pid in _listen_pids(self.port()):
            cmd = _cmdline(pid)
            if "server.py" in cmd and "--no-browser" in cmd:          # --no-browser = Studio가 켠 뷰어
                parent = _parent_pid(pid)
                _kill_tree(pid)
                killed.append(pid)
                if parent and "server.py" in _cmdline(parent):          # venv 런처(python.exe → 진짜 python)
                    _kill_tree(parent)
        for _ in range(10):
            if not self.alive():
                return ""
            time.sleep(0.3)
        return "" if killed else "예전 래더 뷰어(실행.bat으로 켠 것)가 포트를 쓰고 있습니다. 그 창을 닫고 다시 여세요"

    def ensure(self, wait: float = 15.0) -> dict:
        with self._lock:
            return self._ensure(wait)

    def _ensure(self, wait: float) -> dict:
        st = self._state()
        if st is not None:
            want = self._code_ver()
            if not want or st.get("ver") == want:
                return {"ok": True, "url": self.url(), "started": False}
            msg = self._retire_old()                          # 업데이트 전 코드로 남아 있던 뷰어
            if msg:
                return {"ok": True, "url": self.url(), "started": False, "warn": msg}
        v = self._dir()
        if not (v / "server.py").exists():
            return {"ok": False, "msg": f"래더 뷰어 폴더가 없습니다: {v}"}
        if self.proc is None or self.proc.poll() is not None:
            log = v / "viewer_server.log"
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            try:
                self.proc = subprocess.Popen([_python(v), str(v / "server.py"), "--no-browser",
                                              "--parent-pid", str(os.getpid())], cwd=str(v), env=env,
                                             stdout=open(log, "w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                             creationflags=_NO_WINDOW)
            except OSError as e:
                return {"ok": False, "msg": f"래더 뷰어를 켜지 못했습니다: {e}"}
        t0 = time.time()
        while time.time() - t0 < wait:
            if self.alive():
                return {"ok": True, "url": self.url(), "started": True}
            if self.proc.poll() is not None:
                break
            time.sleep(0.3)
        tail = ""
        try:
            tail = (v / "viewer_server.log").read_text(encoding="utf-8", errors="replace")[-600:]
        except OSError:
            pass
        return {"ok": False, "msg": "래더 뷰어가 켜지지 않았습니다" + (f": {tail.strip()}" if tail.strip() else
                                                                  " (뷰어 폴더에서 requirements.txt 설치 필요할 수 있음)")}

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                urllib.request.urlopen(urllib.request.Request(self.url() + "/api/shutdown", data=b"{}", method="POST"),
                                       timeout=2).read()
                self.proc.wait(3)
            except Exception:  # noqa: BLE001
                _kill_tree(self.proc.pid)                     # venv 런처면 자식 python까지
        self.proc = None

    # ------------------------------------------------------------ 뷰어 API 부르기
    def call(self, path: str, body: dict | None = None, timeout: float = 120) -> dict:
        r = self.ensure()
        if not r["ok"]:
            return r
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.url() + path, data=data, method="GET" if body is None else "POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "msg": f"래더 뷰어 응답 없음: {e}"}


# ---------------------------------------------------------------- Windows 프로세스 도우미 (끄기는 Studio가 켠 뷰어만)
def _ps(cmd: str) -> str:
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                              timeout=15, creationflags=_NO_WINDOW).stdout
    except Exception:  # noqa: BLE001
        return ""


def _listen_pids(port: int) -> list[int]:
    out = _ps(f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue).OwningProcess")
    return sorted({int(x) for x in out.split() if x.strip().isdigit()})


def _cmdline(pid: int) -> str:
    return _ps(f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine").strip()


def _parent_pid(pid: int) -> int:
    out = _ps(f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').ParentProcessId").strip()
    return int(out) if out.isdigit() else 0


def _kill_tree(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=10,
                       creationflags=_NO_WINDOW)
    except Exception:  # noqa: BLE001
        pass
