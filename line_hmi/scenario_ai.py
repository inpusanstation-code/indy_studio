# -*- coding: utf-8 -*-
"""시나리오를 AI(이 PC에 로그인된 Claude Code 또는 Codex)로 쓰게 한다.

통합 HMI [시나리오 실행] 탭의 [AI에게 부탁] → 서버가 `claude -p`를 도구 없이 불러서
가이드(scenarios/시나리오_작성_가이드.md)를 시스템 프롬프트로 주고, 결과 코드를 check_code로 검사한다.
검사에 걸리면 걸린 이유를 붙여 한 번 더 고치게 한다. 저장은 하지 않는다(편집기에 넣기만, 저장은 사람이).

- AI는 파일·명령·인터넷 도구 없이 글만 쓴다 (--tools "", MCP 없음, 빈 폴더에서 실행).
- 이 PC에서 `claude` 로 로그인한 계정(구독)을 쓴다. 로그인이 안 돼 있으면 오류 문구를 그대로 보여 준다.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

import scenario_runner as SR

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_lock = threading.Lock()

RULES = """
너는 K2 라인 시나리오 파일(.py)을 쓰는 도우미다. 아래 가이드만 따른다.
- 답은 python 코드 블록(```python … ```) 하나와, 그 아래 한국어 설명 3줄 이내만.
- 가이드 3장 API만 쓴다. 없는 메서드·라이브러리·PLC 주소 쓰기·통신 코드는 쓰지 않는다.
- 가이드에 없는 동작(정해지지 않은 이송·신호)은 지어내지 말고 line.confirm("…")으로 사람에게 묻는다.
- 모든 wait_until에 timeout과 what. 조건은 lambda 안에서 읽는다. try/except로 실행기 예외를 잡지 않는다.
- 맨 위에 설명 문자열과 NAME, 누르기 전에 check(안 맞을 때 할 일을 괄호로), 그다음 fail_if.
- 시작 전 세 역 초기화와 처음 현장 확인은 실행기가 자동으로 하므로 쓰지 않는다 (reset_all·처음 confirm 넣지 말 것).
"""


def _claude():
    for c in (shutil.which("claude"), os.path.expanduser(r"~\.local\bin\claude.exe"),
              os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd")):
        if c and os.path.isfile(c):
            return c
    return None


def _codex():
    """Codex 앱이 깔아 둔 codex.exe 중 가장 최근 것 (PATH에 있으면 그것)"""
    c = shutil.which("codex")
    if c:
        return c
    base = os.path.join(os.environ.get("LOCALAPPDATA", ""), "OpenAI", "Codex", "bin")
    found = []
    for root, _dirs, files in os.walk(base) if os.path.isdir(base) else []:
        if "codex.exe" in files and root.count(os.sep) - base.count(os.sep) <= 1:
            p = os.path.join(root, "codex.exe")
            found.append((os.path.getmtime(p), p))
    return max(found)[1] if found else None


def providers():
    return {"claude": _claude() is not None, "codex": _codex() is not None}


def available():
    return any(providers().values())


def _clean_env():
    # 이 서버를 켠 프로그램의 Claude 관련 환경 변수는 빼고, 이 PC에서 로그인한 계정을 씀
    return {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLAUDE", "ANTHROPIC"))}


def _guide():
    with open(os.path.join(SR.SCN_DIR, "시나리오_작성_가이드.md"), encoding="utf-8") as f:
        g = f.read()
    i = g.find("## 6.")                  # 사람용 "AI에게 부탁하는 문장"은 AI에게는 빼고 줌
    return (g[:i] if i > 0 else g).rstrip().rstrip("-").rstrip()


def _ask_codex(prompt, timeout):
    exe = _codex()
    if not exe:
        raise SR.Refused("이 PC에 Codex(codex)가 없습니다")
    work = tempfile.mkdtemp(prefix="scn_ai_")      # 빈 폴더, 읽기 전용 샌드박스
    out = os.path.join(work, "answer.md")
    full = RULES + "\n\n" + _guide() + "\n\n---\n\n" + prompt + \
        "\n\n(파일을 만들거나 명령을 실행하지 말고, 답을 글로만 줘.)"
    cmd = [exe, "exec", "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", work,
           "-o", out, "-"]
    try:
        r = subprocess.run(cmd, input=full, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=work, timeout=timeout, env=_clean_env(), creationflags=_NO_WINDOW)
        try:
            with open(out, encoding="utf-8") as f:
                ans = f.read()
        except OSError:
            ans = ""
    except subprocess.TimeoutExpired:
        raise SR.Refused("Codex 응답이 %d초 안에 안 옴" % timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not ans.strip():
        err = (r.stderr or r.stdout or "").strip().splitlines()
        msg = next((ln for ln in reversed(err) if "ERROR" in ln or "rror" in ln), err[-1] if err else "응답 없음")[:300]
        if "401" in msg or "login" in msg.lower() or "API key" in msg:
            msg += "  → 이 PC(.42)에서 터미널에 codex login 으로 ChatGPT 계정에 한 번 로그인하세요"
        raise SR.Refused("Codex 오류: " + msg)
    return ans


def _ask(prompt, timeout, provider="claude"):
    if provider == "codex":
        return _ask_codex(prompt, timeout)
    return _ask_claude(prompt, timeout)


def _ask_claude(prompt, timeout):
    exe = _claude()
    if not exe:
        raise SR.Refused("이 PC에 Claude Code(claude)가 없습니다")
    guide = _guide()
    work = tempfile.mkdtemp(prefix="scn_ai_")      # 빈 폴더: 프로젝트 파일·CLAUDE.md 안 읽게
    sp = os.path.join(work, "system.md")
    with open(sp, "w", encoding="utf-8") as f:
        f.write(RULES + "\n\n" + guide)
    cmd = [exe, "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence",
           "--output-format", "json", "--system-prompt-file", sp]
    try:
        r = subprocess.run(cmd, input=prompt, env=_clean_env(), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=work, timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise SR.Refused("AI 응답이 %d초 안에 안 옴" % timeout)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out = (r.stdout or "").strip()
    try:
        j = json.loads(out)
    except ValueError:
        raise SR.Refused("AI 호출 실패: %s" % ((r.stderr or out or "응답 없음").strip()[:300]))
    if j.get("is_error"):
        msg = str(j.get("result") or j)[:300]
        if "login" in msg.lower():
            msg += "  → 이 PC(.42)에서 터미널에 claude 를 치고 /login 으로 한 번 로그인하세요"
        raise SR.Refused("Claude 오류: %s" % msg)
    return j.get("result") or ""


def _code_of(text):
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    if not m:
        raise SR.Refused("AI 답에 코드가 없습니다: " + text[:200])
    return m.group(1).strip() + "\n", (text[m.end():].strip())[:600]


def generate(request, code="", timeout=240, provider="claude"):
    """request: 원하는 공정 설명. code: 지금 편집기 내용(고쳐 달라는 경우). → {"code","note","fixed"}"""
    request = str(request or "").strip()
    if not request:
        raise SR.Refused("무엇을 원하는지 적어 주세요")
    if not _lock.acquire(blocking=False):
        raise SR.Refused("AI가 다른 요청을 쓰는 중입니다. 잠시 뒤에 다시")
    try:
        t0 = time.time()
        prompt = "원하는 공정:\n" + request
        if code.strip():
            prompt += "\n\n지금 시나리오 코드 (이것을 고쳐서 전체를 다시 써 줘):\n```python\n" + code + "\n```"
        provider = provider if provider in ("claude", "codex") else "claude"
        new, note = _code_of(_ask(prompt, timeout, provider))
        fixed = False
        try:
            SR.check_code("ai.py", new)
        except SR.Refused as e:          # 한 번 더 고치게
            prompt2 = prompt + "\n\n네가 쓴 코드가 검사에 걸렸어. 가이드대로 고쳐서 전체를 다시 써 줘.\n검사 결과:\n" + str(e) + \
                "\n\n네 코드:\n```python\n" + new + "\n```"
            new, note = _code_of(_ask(prompt2, timeout, provider))
            fixed = True
        err = ""
        try:
            SR.check_code("ai.py", new)
        except SR.Refused as e:          # 두 번째도 걸리면 코드는 주고 이유를 같이 보여 줌
            err = str(e)
        return {"code": new, "note": note, "fixed": fixed, "error": err, "sec": round(time.time() - t0),
                "provider": {"claude": "Claude", "codex": "Codex"}[provider]}
    finally:
        _lock.release()


# ---------------------------------------------------------------- 연결 상태 (탭의 AI 연결 안내용)
_st_cache = {"t": 0, "v": None}


def _run(cmd, timeout=20):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=_clean_env(), creationflags=_NO_WINDOW, cwd=tempfile.gettempdir())
    return (r.stdout or "") + (r.stderr or "")


def _claude_status():
    exe = _claude()
    if not exe:
        return {"state": "missing", "text": "설치 안 됨"}
    try:
        out = _run([exe, "auth", "status"])
        j = json.loads(out[out.index("{"):out.rindex("}") + 1])
        if j.get("loggedIn"):
            return {"state": "ok", "text": "연결됨 (%s)" % (j.get("authMethod") or "로그인")}
        return {"state": "login", "text": "로그인 필요"}
    except Exception as e:  # noqa: BLE001
        return {"state": "login", "text": "로그인 확인 실패: %s" % str(e)[:80]}


def _codex_status():
    exe = _codex()
    if not exe:
        return {"state": "missing", "text": "설치 안 됨"}
    try:
        out = _run([exe, "login", "status"])
    except Exception as e:  # noqa: BLE001
        return {"state": "login", "text": "로그인 확인 실패: %s" % str(e)[:80]}
    if "ChatGPT" in out:
        return {"state": "ok", "text": "연결됨 (ChatGPT 계정)", "exe": exe}
    if "API key" in out:                 # 키 모드인데 키가 비어 있으면 로그인 안 된 것
        try:
            with open(os.path.expanduser(os.path.join("~", ".codex", "auth.json")), encoding="utf-8") as f:
                key = json.load(f).get("OPENAI_API_KEY") or ""
        except (OSError, ValueError):
            key = ""
        if key.strip():
            return {"state": "ok", "text": "연결됨 (API 키)", "exe": exe}
        return {"state": "login", "text": "로그인 필요 (빈 API 키로 설정돼 있음)", "exe": exe}
    return {"state": "login", "text": "로그인 필요", "exe": exe}


def status(refresh=False):
    """{"claude": {state: ok|login|missing, text}, "codex": {...}, "host": PC 이름}"""
    if not refresh and _st_cache["v"] and time.time() - _st_cache["t"] < 30:
        return _st_cache["v"]
    import socket
    v = {"claude": _claude_status(), "codex": _codex_status(), "host": socket.gethostname()}
    try:
        v["ips"] = sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)} - {"127.0.0.1"})
    except OSError:
        v["ips"] = []
    _st_cache.update(t=time.time(), v=v)
    return v


def open_login(provider):
    """이 PC(서버가 도는 PC) 화면에 로그인 창(콘솔)을 띄운다. 로그인은 그 PC 앞에서 사람이 끝낸다."""
    if os.name != "nt":
        raise SR.Refused("Windows PC에서만 됩니다")
    if provider == "claude":
        exe = _claude()
        title, cmdline = "Claude 로그인", '"%s" auth login' % exe if exe else None
    elif provider == "codex":
        exe = _codex()
        title, cmdline = "Codex 로그인", '"%s" login' % exe if exe else None
    else:
        raise SR.Refused("claude 또는 codex")
    if not cmdline:
        raise SR.Refused("이 PC에 %s 이(가) 설치돼 있지 않습니다" % title.split()[0])
    bat = os.path.join(tempfile.gettempdir(), "scn_ai_login_%s.bat" % provider)
    with open(bat, "w", encoding="cp949", errors="replace", newline="") as f:
        f.write("@echo off\r\ntitle %s\r\necho.\r\necho  %s : 브라우저가 열리면 계정으로 로그인하세요.\r\n"
                "echo  (다 끝나면 이 창을 닫고 통합 HMI에서 [다시 확인])\r\necho.\r\n%s\r\necho.\r\npause\r\n"
                % (title, title, cmdline))
    subprocess.Popen(["cmd.exe", "/c", "start", title, "cmd.exe", "/k", bat], env=_clean_env(),
                     cwd=tempfile.gettempdir())
    _st_cache["v"] = None
    return "%s 창을 이 PC(%s) 화면에 띄웠습니다" % (title, status().get("host", ""))


def build_prompt(request, code=""):
    """다른 PC의 브라우저 AI(claude.ai, ChatGPT 등)에 붙여 넣을 부탁문 전체 (규칙 + 가이드 + 요청)"""
    request = str(request or "").strip()
    if not request:
        raise SR.Refused("무엇을 원하는지 적어 주세요")
    text = RULES.strip() + "\n\n===== 가이드 시작 =====\n\n" + _guide() + "\n\n===== 가이드 끝 =====\n\n원하는 공정:\n" + request
    if str(code or "").strip():
        text += "\n\n지금 시나리오 코드 (이것을 고쳐서 전체를 다시 써 줘):\n```python\n" + code.rstrip() + "\n```"
    return text + "\n\n(답은 python 코드 블록 하나와 짧은 설명만. 파일 첨부나 캔버스 말고 채팅 글로.)"
