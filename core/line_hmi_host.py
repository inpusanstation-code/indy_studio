"""라인 통합 HMI를 Studio 안에서 띄운다 — line_hmi/line_hmi.py 를 뒤에서 켜고(창 없음), [통합 HMI] 탭이 그 화면을 보여 준다.

서버는 0.0.0.0:8100 으로 열려 다른 PC 브라우저에서도 http://<이 PC IP>:8100 으로 볼 수 있다.
각 역 HMI 상태를 GET으로 읽기만 하고 PLC에는 붙지 않는다.
이미 누가 켜 둔 통합 HMI(LINE_HMI 실행.bat)가 같은 포트에 있으면 그것을 쓴다. Studio가 켠 것만 Studio가 끈다.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HMI_DIR = Path(__file__).resolve().parent.parent / "line_hmi"


def _python() -> str:
    """pythonw 대신 같은 폴더의 python.exe (방화벽 허용 규칙이 python.exe 에 있음). 창은 _NO_WINDOW 로 숨김"""
    exe = sys.executable or "python"
    p = Path(exe)
    if p.name.lower() == "pythonw.exe" and (p.parent / "python.exe").exists():
        return str(p.parent / "python.exe")
    return exe


class LineHmiHost:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def port(self) -> int:
        try:
            return int(json.loads((HMI_DIR / "line_hmi.json").read_text(encoding="utf-8")).get("port", 8100))
        except Exception:  # noqa: BLE001
            return 8100

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port()}"

    def lan_urls(self) -> list[str]:
        ips = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
        ips.discard("127.0.0.1")
        return [f"http://{ip}:{self.port()}" for ip in sorted(ips)]

    def alive(self) -> bool:
        try:
            with urllib.request.urlopen(self.url() + "/api/config", timeout=1.5) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001
            return False

    def ensure(self, wait: float = 10.0) -> dict:
        with self._lock:
            out = {"ok": True, "url": self.url(), "lan": self.lan_urls(), "started": False}
            if self.alive():
                return out
            if not (HMI_DIR / "line_hmi.py").exists():
                return {"ok": False, "msg": f"통합 HMI 폴더가 없습니다: {HMI_DIR}"}
            if self.proc is None or self.proc.poll() is not None:
                log = HMI_DIR / "line_hmi.log"
                env = dict(os.environ, PYTHONIOENCODING="utf-8")
                try:
                    self.proc = subprocess.Popen([_python(), str(HMI_DIR / "line_hmi.py"), "--parent-pid", str(os.getpid())],
                                                 cwd=str(HMI_DIR), env=env, stdout=open(log, "w", encoding="utf-8"),
                                                 stderr=subprocess.STDOUT, creationflags=_NO_WINDOW)
                except OSError as e:
                    return {"ok": False, "msg": f"통합 HMI를 켜지 못했습니다: {e}"}
            t0 = time.time()
            while time.time() - t0 < wait:
                if self.alive():
                    out["started"] = True
                    return out
                if self.proc.poll() is not None:
                    break
                time.sleep(0.3)
            tail = ""
            try:
                tail = (HMI_DIR / "line_hmi.log").read_text(encoding="utf-8", errors="replace")[-500:].strip()
            except OSError:
                pass
            return {"ok": False, "msg": "통합 HMI가 켜지지 않았습니다" + (f": {tail}" if tail else "")}

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(3)
            except Exception:  # noqa: BLE001
                pass
        self.proc = None
