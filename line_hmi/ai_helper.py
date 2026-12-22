# -*- coding: utf-8 -*-
"""K2 통합 HMI · 내 PC AI 도우미

이 PC에 로그인된 Claude Code(claude) 또는 Codex(codex)로 시나리오를 자동으로 쓰게 한다.
실행:  python ai_helper.py            (통합 서버 주소가 다르면  --hmi http://192.168.3.8:8100)
그러면 브라우저가 http://127.0.0.1:8791/#scn 으로 열린다. 이 주소는 통합 HMI를 그대로 보여 주고(중계),
[AI에게 부탁]을 누르면 이 PC의 AI가 답을 써서 편집기에 넣는다.

- AI는 파일·명령 도구 없이 글만 쓴다 (claude: --tools "" / codex: 읽기 전용 샌드박스, 빈 폴더).
- 127.0.0.1 에서만 받는다 (다른 PC에서 못 씀). 표준 라이브러리만 씀 (Python 3.8+).
- 처음 한 번 이 PC에서 로그인:  claude  → /login   또는   codex login
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2026-12-11"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
HMI = "http://192.168.3.8:8100"
LOCK = threading.Lock()
STUDIO_JSON = "http://192.168.3.37:8102/studio.json"   # 고정 IP 인 ST2 HMI PC 가 알려 주는 Studio PC 지금 주소


def follow_studio():
    """통합 서버(Studio PC) IP 가 바뀌었으면(DHCP) 새 주소로 바꿈. 바뀌었으면 True"""
    global HMI
    try:
        with urllib.request.urlopen(STUDIO_JSON, timeout=3) as r:
            new = str(json.loads(r.read().decode("utf-8"))["vision"]).rstrip("/")
    except Exception:  # noqa: BLE001
        return False
    if not re.fullmatch(r"http://192\.168\.3\.\d{1,3}:8100", new) or new == HMI:
        return False
    print("  통합 HMI 주소가 바뀜: %s -> %s" % (HMI, new))
    HMI = new
    return True


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLAUDE", "ANTHROPIC"))}


def find_claude():
    for c in (shutil.which("claude"), os.path.expanduser(os.path.join("~", ".local", "bin", "claude.exe")),
              os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")):
        if c and os.path.isfile(c):
            return c
    return None


def find_codex():
    c = shutil.which("codex")
    if c:
        return c
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OpenAI", "Codex", "bin")
    found = []
    if os.path.isdir(base):
        for root, _d, files in os.walk(base):
            if "codex.exe" in files and root.count(os.sep) - base.count(os.sep) <= 1:
                p = os.path.join(root, "codex.exe")
                found.append((os.path.getmtime(p), p))
    return max(found)[1] if found else None


def run(cmd, inp=None, timeout=30, cwd=None):
    r = subprocess.run(cmd, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=clean_env(), creationflags=NO_WINDOW, cwd=cwd or tempfile.gettempdir())
    return r


def status():
    out = {"version": VERSION}
    exe = find_claude()
    if not exe:
        out["claude"] = {"state": "missing", "text": "설치 안 됨"}
    else:
        try:
            t = run([exe, "auth", "status"], timeout=20).stdout
            j = json.loads(t[t.index("{"):t.rindex("}") + 1])
            out["claude"] = {"state": "ok", "text": "연결됨"} if j.get("loggedIn") else {"state": "login", "text": "로그인 필요"}
        except Exception as e:  # noqa: BLE001
            out["claude"] = {"state": "login", "text": "확인 실패: %s" % str(e)[:60]}
    exe = find_codex()
    if not exe:
        out["codex"] = {"state": "missing", "text": "설치 안 됨"}
    else:
        try:
            r = run([exe, "login", "status"], timeout=20)
            t = (r.stdout or "") + (r.stderr or "")
            key = ""
            try:
                with open(os.path.expanduser(os.path.join("~", ".codex", "auth.json")), encoding="utf-8") as f:
                    key = json.load(f).get("OPENAI_API_KEY") or ""
            except (OSError, ValueError):
                pass
            ok = "ChatGPT" in t or ("API key" in t and key.strip())
            out["codex"] = {"state": "ok", "text": "연결됨"} if ok else {"state": "login", "text": "로그인 필요"}
        except Exception as e:  # noqa: BLE001
            out["codex"] = {"state": "login", "text": "확인 실패: %s" % str(e)[:60]}
    return out


def ask(provider, prompt, timeout=240):
    """prompt(규칙+가이드+요청 전체)를 이 PC의 AI에 보내고 답 글을 돌려줌"""
    work = tempfile.mkdtemp(prefix="k2_ai_")
    try:
        if provider == "codex":
            exe = find_codex()
            if not exe:
                raise RuntimeError("이 PC에 Codex가 없습니다")
            ans = os.path.join(work, "answer.md")
            r = run([exe, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", work,
                     "-o", ans, "-"], inp=prompt + "\n\n(파일을 만들거나 명령을 실행하지 말고, 답을 글로만 줘.)",
                    timeout=timeout, cwd=work)
            try:
                with open(ans, encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = ""
            if not text.strip():
                lines = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()
                msg = next((ln for ln in reversed(lines) if "rror" in ln), lines[-1] if lines else "응답 없음")[:300]
                if "401" in msg or "API key" in msg or "login" in msg.lower():
                    msg += "  → 이 PC에서 codex login 으로 ChatGPT 계정에 로그인하세요"
                raise RuntimeError("Codex 오류: " + msg)
            return text
        exe = find_claude()
        if not exe:
            raise RuntimeError("이 PC에 Claude Code(claude)가 없습니다")
        r = run([exe, "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--output-format", "json"],
                inp=prompt, timeout=timeout, cwd=work)
        try:
            j = json.loads((r.stdout or "").strip())
        except ValueError:
            raise RuntimeError("Claude 호출 실패: " + ((r.stderr or r.stdout or "응답 없음").strip()[:300]))
        if j.get("is_error"):
            msg = str(j.get("result") or j)[:300]
            if "login" in msg.lower():
                msg += "  → 이 PC에서 터미널에 claude 를 치고 /login 으로 로그인하세요"
            raise RuntimeError("Claude 오류: " + msg)
        return j.get("result") or ""
    except subprocess.TimeoutExpired:
        raise RuntimeError("AI 응답이 %d초 안에 안 옴" % timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _proxy(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else None
        req = urllib.request.Request(HMI + self.path, data=body, method=method)
        for h in ("Content-Type", "Accept", "Range"):
            if self.headers.get(h):
                req.add_header(h, self.headers[h])
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                code, hdrs, data = r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            code, hdrs, data = e.code, e.headers, e.read()
        except Exception as e:  # noqa: BLE001
            if follow_studio() and method == "GET":      # 조작(POST)은 두 번 눌리지 않게 다시 보내지 않음
                return self._proxy(method)
            data = ("통합 HMI 서버(%s)에 연결 안 됨: %s" % (HMI, e)).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(code)
        for h in ("Content-Type", "Cache-Control", "Last-Modified", "ETag", "Content-Disposition"):
            if hdrs.get(h):
                self.send_header(h, hdrs[h])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/__local_ai/status"):
            return self._json(200, status())
        return self._proxy("GET")

    def do_POST(self):
        if self.path.startswith("/__local_ai/ask"):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                b = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._json(400, {"ok": False, "msg": "JSON 아님"})
            if not LOCK.acquire(blocking=False):
                return self._json(200, {"ok": False, "msg": "이 PC의 AI가 다른 요청을 쓰는 중입니다"})
            t0 = time.time()
            try:
                text = ask(str(b.get("provider") or "claude"), str(b.get("prompt") or ""))
                return self._json(200, {"ok": True, "text": text, "sec": round(time.time() - t0)})
            except Exception as e:  # noqa: BLE001
                return self._json(200, {"ok": False, "msg": str(e)})
            finally:
                LOCK.release()
        return self._proxy("POST")


def main():
    global HMI
    ap = argparse.ArgumentParser(description="K2 통합 HMI 내 PC AI 도우미")
    ap.add_argument("--hmi", default=HMI, help="통합 HMI 서버 주소 (기본 %(default)s)")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    HMI = a.hmi.rstrip("/")
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    url = "http://127.0.0.1:%d/#scn" % a.port
    print("K2 AI 도우미 %s" % VERSION)
    print("  통합 HMI: %s (중계)" % HMI)
    st = status()
    print("  Claude: %s · Codex: %s" % (st["claude"]["text"], st["codex"]["text"]))
    print("  브라우저 주소: %s   (이 창을 닫으면 도우미도 꺼짐)" % url)
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
