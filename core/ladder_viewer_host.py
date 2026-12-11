"""래더 뷰어를 Studio 안에서 띄운다 — 뷰어 폴더의 server.py를 뒤에서 켜고(창 없음), Studio [래더] 탭이 그 화면을 보여 준다.

PLC 프로그램 읽기·본 파일 맞추기도 이 서버를 거친다(뷰어가 보는 파일도 같이 바뀌게). PLC에 쓰는 기능은 없다.
이미 누가 켜 둔 뷰어(실행.bat)가 같은 포트에 있으면 그것을 쓴다. Studio가 켠 것만 Studio가 끈다.
"""
from __future__ import annotations

import json
import os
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
        try:
            with urllib.request.urlopen(self.url() + "/api/state", timeout=1.5) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False

    def ensure(self, wait: float = 15.0) -> dict:
        with self._lock:
            return self._ensure(wait)

    def _ensure(self, wait: float) -> dict:
        if self.alive():
            return {"ok": True, "url": self.url(), "started": False}
        v = self._dir()
        if not (v / "server.py").exists():
            return {"ok": False, "msg": f"래더 뷰어 폴더가 없습니다: {v}"}
        if self.proc is None or self.proc.poll() is not None:
            log = v / "viewer_server.log"
            env = dict(os.environ, PYTHONIOENCODING="utf-8")
            try:
                self.proc = subprocess.Popen([_python(v), str(v / "server.py"), "--no-browser"], cwd=str(v), env=env,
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
            self.proc.terminate()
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
