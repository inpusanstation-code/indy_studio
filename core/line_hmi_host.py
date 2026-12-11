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

    def _listen_pid(self) -> int:
        """포트를 쥐고 있는 프로세스 번호 (없으면 0)"""
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                 creationflags=_NO_WINDOW, timeout=10).stdout
        except Exception:  # noqa: BLE001
            return 0
        for ln in out.splitlines():
            f = ln.split()
            if len(f) >= 5 and f[3].upper() == "LISTENING" and f[1].endswith(":%d" % self.port()):
                return int(f[4])
        return 0

    @staticmethod
    def _cmdline(pid: int) -> str:
        try:
            return subprocess.run(["powershell", "-NoProfile", "-Command",
                                   f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                                  capture_output=True, text=True, creationflags=_NO_WINDOW, timeout=15).stdout.strip()
        except Exception:  # noqa: BLE001
            return ""

    def restart(self) -> dict:
        """통합 HMI 서버를 끄고 이 Studio의 line_hmi로 다시 켠다 (코드를 고친 뒤 반영).
        누가 켰든(실행.bat 포함) 포트의 line_hmi.py 를 끈다. line_hmi.py가 아닌 프로그램이면 건드리지 않음.
        PLC10 5103 연결이 끊겼다가 다시 붙는다 (보통 30초 안)."""
        try:  # 시나리오가 도는 중이면 끄지 않음 (전체 정지 없이 끊기면 위험)
            with urllib.request.urlopen(self.url() + "/api/scn", timeout=1.5) as r:
                st = json.loads(r.read().decode("utf-8")).get("status", {}).get("state")
            if st in ("running", "confirm", "aborting"):
                return {"ok": False, "msg": "시나리오가 실행 중입니다. [시나리오 실행] 탭에서 정지한 뒤 다시 켜세요"}
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            killed = ""
            if self.proc is not None and self.proc.poll() is None:
                self.stop()
                killed = "Studio가 켠 서버"
            pid = self._listen_pid()
            if pid:
                cmd = self._cmdline(pid)
                if "line_hmi" not in cmd:
                    return {"ok": False, "msg": f"포트 {self.port()}를 다른 프로그램이 쓰고 있어 끄지 않았습니다 (PID {pid}: {cmd[:120]})"}
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=_NO_WINDOW)
                killed = f"PID {pid} ({cmd[:80]})"
            t0 = time.time()
            while self._listen_pid() and time.time() - t0 < 5:
                time.sleep(0.3)
        r = self.ensure(wait=15)
        r["killed"] = killed or "켜져 있던 서버 없음"
        return r

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(3)
            except Exception:  # noqa: BLE001
                pass
        self.proc = None
