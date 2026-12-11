"""ST2 래더 뷰어 — 브라우저 화면용 작은 서버 (이 PC 안에서만: 127.0.0.1)."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import ai
import core

WEB = core.BASE / "web"


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.cfg = core.load_cfg()
        self.src = None
        self.src_key = None
        self.err = ""
        self.comments = {}
        self.com_key = None
        self.values = None
        self.values_key = None

    def source(self):
        """원본이 바뀌었으면(GX Works2에서 저장) 다시 읽는다"""
        with self.lock:
            path = self.cfg["source"]
            try:
                key = (path, core.source_mtime(path))
            except OSError as e:
                self.err = str(e)
                return self.src
            if key != self.src_key:
                try:
                    self.src = core.load_source(path)
                    self.err = ""
                    self.src_key = key
                    self.src["loaded_at"] = time.strftime("%H:%M:%S")
                except Exception as e:  # noqa: BLE001 — 저장 중이라 반쯤 쓰인 파일일 수 있다. 다음에 다시
                    self.err = f"읽기 실패: {e}"
            cp = self.cfg.get("comments", "")
            ck = (cp, core.source_mtime(cp) if cp and Path(cp).exists() else 0)
            if ck != self.com_key:
                self.comments = core.load_comments(cp)
                self.com_key = ck
            return self.src

    def value_source(self):
        k = (self.cfg.get("values"), self.cfg.get("relay_path"), self.cfg.get("mc_host"), self.cfg.get("mc_port"))
        if k != self.values_key:
            old = self.values
            if old is not None and hasattr(old, "close"):     # 예전 MC 연결을 놓는다(포트 하나에 연결 하나)
                with getattr(old, "lock", threading.Lock()):
                    old.close()
            self.values = core.make_value_source(self.cfg)
            self.values_key = k
        return self.values


S = State()
VIEWER_VER = "2026-12-11e"      # Studio가 이 값으로 예전 코드로 떠 있는 뷰어를 알아보고 다시 켠다
SRV = {}


def work_mtime(name):
    p = core.work_path(name)
    return p.stat().st_mtime if p.exists() else 0


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/state":
                src = S.source()
                progs = []
                if src:
                    for n, ins in src["programs"].items():
                        progs.append({"name": n, "steps": len(ins), "work": work_mtime(n)})
                return self._send(200, {
                    "ver": VIEWER_VER, "source": S.cfg["source"], "kind": src and src["kind"], "cpu": src and src["cpu"],
                    "name": src and src["name"], "loaded_at": src and src.get("loaded_at"),
                    "key": [str(S.src_key), [p["work"] for p in progs]],
                    "unknown": src["unknown"] if src else [], "programs": progs, "error": S.err,
                    "comments": len(S.comments), "cfg": {k: S.cfg.get(k) for k in ("values", "relay_path", "mc_host", "mc_port", "comments", "plc")},
                })
            if u.path == "/api/ai/status":
                return self._send(200, {"providers": ai.status(), "provider": S.cfg.get("ai_provider", "claude_cli"),
                                        "model": S.cfg.get("ai_model", "")})
            if u.path == "/api/gx/checklog":
                p = GX.get("check")
                f = core.BASE / "backup" / "_확인" / "기록.txt"
                running = p is not None and p.poll() is None
                age = time.time() - GX.get("check_t", time.time())
                if running and age > 60:
                    p.kill()
                    running = False
                    GX["check_err"] = "60초가 지나도 끝나지 않아 멈췄습니다. GX Works2가 다른 창(대화 상자)을 띄워 두고 있거나 응답이 없을 수 있습니다."
                return self._send(200, {"running": running, "log": f.read_text(encoding="utf-8") if f.exists() else "",
                                        "sec": round(age), "error": GX.get("check_err", "")})
            if u.path == "/api/plc/status":
                import plc_program
                return self._send(200, plc_program.status())
            if u.path == "/api/gx/log":
                return self._send(200, gx_log())
            if u.path == "/api/program":
                src = S.source()
                name = q["name"]
                base = src["programs"][name]
                work = core.load_work(name) if q.get("view") == "work" else None
                ins = work if work is not None else base
                rungs = core.program_view(ins, S.comments, base if work is not None else None, prog=name)
                devs = sorted({o for r in rungs for v in r["ins"].values() for o in v["ops"] if core.parse_dev(o)})
                return self._send(200, {
                    "name": name, "view": "work" if work is not None else "orig", "rungs": rungs,
                    "removed": core.removed_rungs(ins, base) if work is not None else [],
                    "devices": devs, "comments": {d: S.comments[d] for d in devs if d in S.comments},
                    "has_work": core.work_path(name).exists(),
                })
            return self._send(404, {"error": "없음"})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            req = {}
        try:
            if u.path == "/api/values":
                vs = S.value_source()
                if vs is None:
                    return self._send(200, {"values": {}, "error": "값 읽기 꺼짐", "at": ""})
                try:
                    v = vs.read(req.get("devs", []))
                    return self._send(200, {"values": v, "error": "", "at": time.strftime("%H:%M:%S")})
                except Exception as e:  # noqa: BLE001
                    return self._send(200, {"values": {}, "error": str(e) or type(e).__name__, "at": ""})
            if u.path == "/api/open":
                path = req.get("path", "").strip().strip('"')
                if req.get("dialog"):
                    path = pick_file()
                    if not path:
                        return self._send(200, {"ok": False})
                if not Path(path).exists():
                    return self._send(200, {"ok": False, "error": f"없는 경로: {path}"})
                S.cfg["source"] = path
                core.save_cfg(S.cfg)
                S.src_key = None
                return self._send(200, {"ok": True, "path": path})
            if u.path == "/api/config":
                for k in ("values", "relay_path", "mc_host", "mc_port", "comments"):
                    if k in req:
                        S.cfg[k] = int(req[k]) if k == "mc_port" else req[k]
                core.save_cfg(S.cfg)
                S.com_key = None
                return self._send(200, {"ok": True})
            if u.path == "/api/work":
                src = S.source()
                p = core.make_work(req["name"], src["programs"][req["name"]], force=bool(req.get("reset")))
                return self._send(200, {"ok": True, "path": str(p)})
            if u.path == "/api/export":
                src = S.source()
                name = req["name"]
                ins = core.load_work(name) or src["programs"][name]
                p = core.export_csv(name, ins, src["cpu"] or S.cfg["cpu"])
                return self._send(200, {"ok": True, "path": str(p), "from": "작업본" if core.work_path(name).exists() else "원본"})
            if u.path == "/api/ai/config":
                if req.get("provider") in ai.PROVIDERS:
                    S.cfg["ai_provider"] = req["provider"]
                if "model" in req:
                    S.cfg["ai_model"] = str(req["model"]).strip()
                core.save_cfg(S.cfg)                       # 키는 여기에 쓰지 않는다
                if req.get("key") is not None and S.cfg.get("ai_provider") in ai.PROVIDERS \
                        and ai.PROVIDERS[S.cfg["ai_provider"]]["kind"] == "api":
                    ai.set_key(S.cfg["ai_provider"], req["key"])
                return self._send(200, {"ok": True})
            if u.path == "/api/ai/ask":
                src = S.source()
                name = req["name"]
                base = src["programs"][name]
                work = core.load_work(name) if req.get("view") == "work" else None
                ins = work if work is not None else base
                vals = {}
                vs = S.value_source()
                if vs is not None:
                    try:
                        devs = sorted({o.text for i in ins for o in i.operands if core.parse_dev(o.text)})
                        vals = vs.read(devs)
                    except Exception:  # noqa: BLE001 — 값 없이도 답한다
                        pass
                rf = req.get("rung")
                ctx = core.ai_context(name, ins, S.comments, vals, rf, "work" if work is not None else "orig")
                q = req.get("question") or ("'← 이 회로'로 표시한 회로가 무엇을 하는지, 어떤 조건에서 켜지고 "
                                             "공정(스텝 D200)에서 어떤 역할인지 3~6줄로 설명해 줘.")
                history = req.get("history") or []
                user = (ctx + "\n\n질문: " + q) if not history else q
                if history:
                    history = [{"role": "user", "content": ctx + "\n\n질문: " + history[0]["content"]}] + history[1:]
                try:
                    t0 = time.time()
                    ans = ai.ask(S.cfg.get("ai_provider", "claude_cli"), S.cfg.get("ai_model", ""), user, history)
                    return self._send(200, {"ok": True, "answer": ans, "sec": round(time.time() - t0, 1)})
                except ai.AIError as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if u.path == "/api/gx/check":
                import gx_import
                progs = gx_import.changed_programs()
                gx_check_start(progs)
                return self._send(200, {"programs": progs, "all": sorted(core.load_source(str(core.BASE / "data"))["programs"]),
                                        "running": GX["proc"] is not None and GX["proc"].poll() is None})
            if u.path == "/api/gx/run":
                if GX["proc"] is not None and GX["proc"].poll() is None:
                    return self._send(200, {"ok": False, "error": "이미 돌고 있습니다"})
                src = S.source()
                progs = [p for p in req.get("programs", []) if p in src["programs"]]
                if not progs:
                    return self._send(200, {"ok": False, "error": "고른 프로그램이 없습니다"})
                for p in progs:                                    # out\ CSV를 작업본과 맞춰 다시 씀
                    core.export_csv(p, core.load_work(p) or src["programs"][p], src["cpu"] or S.cfg["cpu"])
                GX["since"] = time.time()
                gx_run(progs + (["--force"] if req.get("force", True) else []), wait=False)
                return self._send(200, {"ok": True})
            if u.path in ("/api/plc/read", "/api/plc/base"):
                # PLC30에 들어 있는 프로그램·파라미터 읽기(MC 파일 읽기, 쓰기 없음) → 본 파일 맞추기
                import contextlib
                import ladder_tools
                import plc_program
                vs = S.values if isinstance(S.values, core.McSource) else None
                try:
                    # 값 보기용 MC 연결이 같은 포트를 쥐고 있으면 놓고 읽는다(포트 하나에 연결 하나), 끝나면 다음 값 읽기 때 다시 연결
                    with (vs.lock if vs else contextlib.nullcontext()):
                        if vs:
                            vs.close()
                        pid = (req.get("plc") or S.cfg.get("plc") or plc_program.OWN).upper()
                        if pid == plc_program.OWN and u.path == "/api/plc/read":
                            res = ladder_tools.plc_read_local()
                        elif pid == plc_program.OWN:
                            res = ladder_tools.plc_make_base_local(bool(req.get("start_work", True)))
                        elif u.path == "/api/plc/read":
                            res = plc_program.read_any(pid)
                            res.pop("_progs", None)
                        else:
                            res = plc_program.make_base(plc_id=pid)
                            if req.get("start_work", True):
                                res["work"] = plc_program.start_work(res["base"], plc_id=pid)
                    if u.path == "/api/plc/base":
                        st = S.cfg.setdefault("plc_state", {}).setdefault(pid, {})
                        st.update(base=res["base"], at=res.get("at", ""), source=res["base"])
                        if pid == (S.cfg.get("plc") or plc_program.OWN).upper():
                            S.cfg["source"] = res["base"]              # 뷰어도 PLC와 같은 본 파일을 보여 줌
                            S.src_key = None
                        core.save_cfg(S.cfg)
                    return self._send(200, {"ok": True, **res})
                except (ladder_tools.ToolError, plc_program.PlcReadError) as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if u.path == "/api/shutdown":
                # Studio가 끌 때·새 코드로 다시 켤 때 (127.0.0.1에서만 받음)
                self._send(200, {"ok": True})
                threading.Thread(target=SRV["srv"].shutdown, daemon=True).start()
                return None
            if u.path == "/api/plc/add":
                # 네트워크에서 찾은 PLC를 목록에 넣기 (보기만. config.json plcs)
                import plc_program
                try:
                    p = plc_program.add_plc(req.get("host"), req.get("port"), req.get("name"), req.get("cpu"))
                except plc_program.PlcReadError as e:
                    return self._send(200, {"ok": False, "error": str(e)})
                with S.lock:
                    S.cfg["plcs"] = core.load_cfg().get("plcs", [])
                return self._send(200, {"ok": True, "plc": p})
            if u.path == "/api/plc/select":
                # 볼 PLC 바꾸기: 값 읽기(MC, 읽기만)와 화면에 띄울 래더를 그 PLC 것으로. ST2가 아닌 PLC는 보기만
                import plc_program
                try:
                    p = plc_program.plc_info(req.get("plc"))
                except plc_program.PlcReadError as e:
                    return self._send(200, {"ok": False, "error": str(e)})
                with S.lock:
                    cur = (S.cfg.get("plc") or plc_program.OWN).upper()
                    states = S.cfg.setdefault("plc_state", {})
                    states.setdefault(cur, {}).update(source=S.cfg.get("source", ""), comments=S.cfg.get("comments", ""))
                    st = states.get(p["id"], {})
                    S.cfg["plc"] = p["id"]
                    import ladder_tools
                    ladder_tools.use_target(p["id"])               # 작업본 폴더도 그 PLC 것(work_<ID>)
                    S.cfg["mc_host"] = p["host"]
                    S.cfg["mc_port"] = int(p.get("port") or 0)
                    S.cfg["values"] = "mc" if p.get("port") else "off"
                    if p.get("own"):
                        S.cfg["source"] = st.get("source") or core.DEFAULT_CFG["source"]
                        S.cfg["comments"] = st.get("comments") or core.DEFAULT_CFG["comments"]
                    else:
                        empty = plc_program.inbox(p["id"])
                        empty.mkdir(parents=True, exist_ok=True)
                        src = st.get("base") or ""
                        S.cfg["source"] = src if src and Path(src).exists() else str(empty)
                        S.cfg["comments"] = ""
                    core.save_cfg(S.cfg)
                    S.src_key = None
                    S.com_key = None
                return self._send(200, {"ok": True, "plc": p["id"], "source": S.cfg["source"],
                                        "has_ladder": S.cfg["source"].lower().endswith(".gxw") or bool(p.get("own"))})
            if u.path == "/api/reveal":
                target = {"out": core.OUT, "work": core.WORK}.get(req.get("what"), core.BASE)
                target.mkdir(exist_ok=True)
                os.startfile(str(target))
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "없음"})
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            return self._send(500, {"error": str(e)})


GX = {"proc": None, "since": 0.0}


def gx_run(args: list[str], wait: bool):
    """gx_import.py 실행. wait면 출력(확인 모드), 아니면 새 콘솔 창에서 (y/n 묻는 창이 거기 뜬다)"""
    import subprocess
    cmd = [sys.executable, str(core.BASE / "gx_import.py")] + args
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if wait:
        r = subprocess.run(cmd, cwd=core.BASE, capture_output=True, timeout=120, env=env)
        return (r.stdout + r.stderr).decode("utf-8", "replace")
    GX["proc"] = subprocess.Popen(cmd, cwd=core.BASE, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    return ""


def gx_check_start(progs):
    import subprocess
    old = GX.get("check")
    if old is not None and old.poll() is None:
        old.kill()
    f = core.BASE / "backup" / "_확인" / "기록.txt"
    if f.exists():
        f.unlink()
    GX["check_err"] = ""
    GX["check_t"] = time.time()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    GX["check"] = subprocess.Popen([sys.executable, str(core.BASE / "gx_import.py"), "--check"] + progs, cwd=core.BASE,
                                   env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)


def gx_log() -> dict:
    root = core.BASE / "backup"
    logs = [p for p in root.glob("2*/기록.txt")] if root.exists() else []
    logs = [p for p in logs if p.stat().st_mtime >= GX["since"] - 2] if GX["since"] else []
    last = max(logs, key=lambda p: p.stat().st_mtime) if logs else None
    p = GX["proc"]
    return {"running": p is not None and p.poll() is None, "code": None if p is None else p.poll(),
            "log": last.read_text(encoding="utf-8") if last else "", "folder": str(last.parent) if last else ""}


def pick_file() -> str:
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    p = filedialog.askopenfilename(title="GX Works2 프로젝트(.gxw) 열기",
                                   filetypes=[("GX Works2 프로젝트", "*.gxw"), ("GX Works2 CSV", "*.csv"), ("모든 파일", "*.*")])
    root.destroy()
    return p or ""


def _watch_parent(srv):
    """--parent-pid N: Studio가 꺼지면(창을 그냥 닫아도) 뷰어도 끈다. 남은 뷰어가 예전 코드로 계속 응답하지 않게"""
    if "--parent-pid" not in sys.argv:
        return
    try:
        pid = int(sys.argv[sys.argv.index("--parent-pid") + 1])
    except (IndexError, ValueError):
        return

    def alive() -> bool:
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x00100000, False, pid)   # QUERY_LIMITED | SYNCHRONIZE
            if not h:
                return False
            try:
                return ctypes.windll.kernel32.WaitForSingleObject(h, 0) == 0x102            # WAIT_TIMEOUT = 아직 살아 있음
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def loop():
        while True:
            time.sleep(3)
            if not alive():
                print(f"Studio(pid {pid})가 꺼져서 뷰어도 끕니다")
                srv.shutdown()
                return
    threading.Thread(target=loop, daemon=True).start()


def main():
    core._utf8()
    try:
        import ladder_tools
        ladder_tools.use_target(S.cfg.get("plc"))          # 작업본 폴더 = 고른 PLC 것
    except Exception as e:  # noqa: BLE001
        print(f"대상 PLC 작업본 폴더를 못 정함: {e}")
    port = int(S.cfg.get("port", 8780))
    ThreadingHTTPServer.allow_reuse_address = False      # Windows에서는 True면 같은 포트에 서버가 둘 뜬다
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    except OSError as e:
        print(f"포트 {port}를 이미 쓰는 중입니다 (뷰어가 이미 켜져 있음): {e}")
        sys.exit(3)
    SRV["srv"] = srv
    _watch_parent(srv)
    url = f"http://127.0.0.1:{port}/"
    print(f"ST2 래더 뷰어: {url}  (이 창을 닫으면 꺼집니다)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
