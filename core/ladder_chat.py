"""래더 AI 대화 — 래더 뷰어 폴더의 ladder_agent.py를 따로 띄워 돌리고, 진행 상황을 모아 둔다.

Studio는 래더를 직접 고치지 않는다. AI가 쓰는 도구(ladder_tools.py)는 뷰어 폴더에 있고,
PLC에 쓰는 도구는 없다(읽기만). 설정은 ladder_chat.json (없으면 기본값).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CFG_FILE = BASE / "ladder_chat.json"
DEFAULT = {"viewer_dir": "", "provider": "claude_cli", "model": ""}
# viewer_dir 빈칸 = 자동: Studio 안 ladder_viewer\ (GitHub 업데이트로 같이 받음). 없으면 예전 따로 쓰던 폴더
OLD_VIEWER = Path(r"D:\HSJ\Project\ST2_래더뷰어")
REPO_VIEWER = BASE / "ladder_viewer"


def viewer_dir(c: dict) -> Path:
    if c.get("viewer_dir"):
        return Path(c["viewer_dir"])
    return REPO_VIEWER if (REPO_VIEWER / "ladder_agent.py").exists() else OLD_VIEWER
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def load_cfg() -> dict:
    c = dict(DEFAULT)
    if CFG_FILE.exists():
        try:
            c.update(json.loads(CFG_FILE.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    return c


def save_cfg(c: dict) -> None:
    keep = {k: c.get(k, DEFAULT[k]) for k in DEFAULT}
    CFG_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")


def _python(viewer: Path) -> str:
    """뷰어 폴더의 .venv → 예전 뷰어 폴더의 .venv → Studio를 돌리는 파이썬 (olefile 등은 requirements.txt)"""
    for v in (viewer, OLD_VIEWER):
        for p in (v / ".venv" / "Scripts" / "python.exe", v / ".venv" / "bin" / "python"):
            if p.exists():
                return str(p)
    import sys
    return sys.executable or "python"


class Job:
    def __init__(self, jid: str):
        self.id = jid
        self.events: list[dict] = []
        self.done = False
        self.proc: subprocess.Popen | None = None
        self.started = time.time()


class LadderChat:
    def __init__(self, agent_cmd: list[str] | None = None):
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self._agent_cmd = agent_cmd          # 시험용으로 바꿀 수 있음

    def status(self) -> dict:
        c = load_cfg()
        v = viewer_dir(c)
        ok = (v / "ladder_agent.py").exists()
        return {"ok": True, "cfg": dict(c, viewer_dir=str(v)), "viewer_ok": ok,
                "msg": "" if ok else f"래더 뷰어 폴더에 ladder_agent.py가 없습니다: {v}",
                "busy": any(not j.done for j in self.jobs.values())}

    def send(self, message: str, session: str = "", provider: str = "", model: str = "") -> dict:
        message = (message or "").strip()
        if not message:
            return {"ok": False, "msg": "할 말을 적어 주세요"}
        with self.lock:
            if any(not j.done for j in self.jobs.values()):
                return {"ok": False, "msg": "앞의 요청을 처리하는 중입니다"}
            c = load_cfg()
            prov = provider or c["provider"]
            if prov not in ("claude_cli", "anthropic"):
                return {"ok": False, "msg": "연결은 claude_cli(구독) 또는 anthropic(API 키)"}
            v = viewer_dir(c)
            cmd = self._agent_cmd or [_python(v), str(v / "ladder_agent.py")]
            if not self._agent_cmd and not (v / "ladder_agent.py").exists():
                return {"ok": False, "msg": f"래더 뷰어 폴더를 찾을 수 없습니다: {v}"}
            j = Job(uuid.uuid4().hex[:10])
            self.jobs = {k: x for k, x in self.jobs.items() if time.time() - x.started < 3600}
            self.jobs[j.id] = j
        req = json.dumps({"provider": prov, "model": model or c["model"],
                          "message": message, "session": session or ""}, ensure_ascii=False)
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            j.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=str(v) if not self._agent_cmd else None, env=env,
                                      creationflags=_NO_WINDOW, encoding="utf-8", errors="replace")
        except OSError as e:
            j.events.append({"type": "error", "text": f"실행하지 못했습니다: {e}"})
            j.done = True
            return {"ok": True, "job": j.id}
        j.proc.stdin.write(req)
        j.proc.stdin.close()
        threading.Thread(target=self._pump, args=(j,), daemon=True).start()
        return {"ok": True, "job": j.id}

    def _pump(self, j: Job) -> None:
        got_end = False
        for line in j.proc.stdout:
            try:
                ev = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            ev["t"] = round(time.time() - j.started, 1)
            j.events.append(ev)
            if ev.get("type") in ("done", "error"):
                got_end = True
        j.proc.wait()
        if not got_end:
            err = (j.proc.stderr.read() or "").strip()[-500:]
            j.events.append({"type": "error", "text": err or f"대화 도구가 끝났습니다 (코드 {j.proc.returncode})"})
        j.done = True

    def poll(self, job: str, since: int = 0) -> dict:
        j = self.jobs.get(job)
        if not j:
            return {"ok": False, "msg": "없는 요청"}
        return {"ok": True, "events": j.events[since:], "next": len(j.events), "done": j.done,
                "elapsed": round(time.time() - j.started)}

    def cancel(self, job: str) -> dict:
        j = self.jobs.get(job)
        if j and j.proc and not j.done:
            j.proc.kill()
            return {"ok": True, "msg": "멈췄습니다 (이미 고친 작업본은 백업 폴더에서 되돌릴 수 있음)"}
        return {"ok": True, "msg": "돌고 있는 요청이 없습니다"}
