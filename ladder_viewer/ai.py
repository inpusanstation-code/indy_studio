"""AI 연결 — 회로 해설·질문.

두 가지 길:
  1) 구독(키 없이): 각 회사의 공식 명령줄 도구에 로그인해 두면 그 도구를 불러 답을 받는다.
       claude  — Claude Code (Claude Pro/Max)     `claude -p`
       codex   — OpenAI Codex (ChatGPT Plus/Pro)  `codex exec -`
       gemini  — Gemini CLI (Google 계정)         `gemini -p`
     (gxw-projector의 aicli.py와 같은 방식. 질문은 표준 입력으로만 보낸다.)
  2) API 키: Anthropic(Claude) · OpenAI · Google Gemini · OpenRouter.
     키는 Windows 자격 증명 관리자(keyring)나 환경변수에만 둔다. config.json·저장소에는 쓰지 않는다.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

SERVICE = "st2-ladder-viewer"

PROVIDERS = {
    "claude_cli": {"label": "Claude 구독 (Claude Code 로그인)", "kind": "cli", "exe": "claude",
                   "install": "irm https://claude.ai/install.ps1 | iex",
                   "login": "PowerShell에서 claude 를 한 번 켜고 /login 으로 Claude 계정에 로그인",
                   "models": ["", "opus", "sonnet", "haiku", "fable"]},
    "codex_cli": {"label": "ChatGPT 구독 (Codex 로그인)", "kind": "cli", "exe": "codex",
                  "install": "npm install -g @openai/codex", "login": "codex login 으로 'Sign in with ChatGPT'",
                  "models": [""]},
    "gemini_cli": {"label": "Google 계정 (Gemini CLI 로그인)", "kind": "cli", "exe": "gemini",
                   "install": "npm install -g @google/gemini-cli", "login": "gemini 를 한 번 켜고 'Sign in with Google'",
                   "models": [""]},
    "anthropic": {"label": "Claude API 키", "kind": "api", "key": "anthropic_key", "env": ["ANTHROPIC_API_KEY"],
                  "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"],
                  "key_url": "https://platform.claude.com/settings/keys"},
    "openai": {"label": "OpenAI API 키", "kind": "api", "key": "openai_key", "env": ["OPENAI_API_KEY"],
               "base_url": None, "models": [""], "key_url": "https://platform.openai.com/api-keys"},
    "gemini": {"label": "Google Gemini API 키", "kind": "api", "key": "gemini_key", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
               "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "models": [""],
               "key_url": "https://aistudio.google.com/apikey"},
    "openrouter": {"label": "OpenRouter API 키 (여러 회사 모델)", "kind": "api", "key": "openrouter_key", "env": ["OPENROUTER_API_KEY"],
                   "base_url": "https://openrouter.ai/api/v1", "models": [""], "key_url": "https://openrouter.ai/keys"},
}

SYSTEM = ("너는 미쓰비시 Q03UDV PLC 래더를 설명하는 도우미다. 사용자는 ST2(조립 스테이션, 로봇·스토퍼·컨베이어) 담당 학생이다. "
          "주어진 명령 목록·디바이스 코멘트·지금 값만 근거로, 한국어로 짧고 쉽게 답한다. 모르는 것은 모른다고 말한다. "
          "래더를 고치라고 하면 고친 명령 목록(한 줄에 명령 하나, 예: LD X10)을 코드 블록으로 보여 준다. PLC에 직접 쓰는 방법은 안내하지 않는다.")

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class AIError(Exception):
    pass


# ---------------------------------------------------------------- 키 (자격 증명 관리자)
try:
    import keyring
except ImportError:  # pragma: no cover
    keyring = None


def get_key(prov: str) -> tuple[str, str]:
    p = PROVIDERS[prov]
    if keyring is not None:
        try:
            v = keyring.get_password(SERVICE, p["key"])
            if v:
                return v, "자격 증명 관리자"
        except Exception:  # noqa: BLE001
            pass
    for e in p.get("env", []):
        if os.environ.get(e):
            return os.environ[e], e
    return "", ""


def set_key(prov: str, value: str) -> None:
    if keyring is None:
        raise AIError("keyring이 없어 키를 저장할 수 없습니다 (환경변수를 쓰세요)")
    name = PROVIDERS[prov]["key"]
    if value.strip():
        keyring.set_password(SERVICE, name, value.strip())
    else:
        try:
            keyring.delete_password(SERVICE, name)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- 명령줄 도구 찾기
def find_cli(exe: str) -> str | None:
    p = shutil.which(exe)
    if p:
        return p
    home = Path.home()
    for d in (Path(os.environ.get("APPDATA", "")) / "npm", home / ".local" / "bin", home / ".claude" / "local",
              Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "claude"):
        p = shutil.which(exe, path=str(d))
        if p:
            return p
    return None


def status() -> dict:
    out = {}
    for k, p in PROVIDERS.items():
        d = {"label": p["label"], "kind": p["kind"], "models": p["models"]}
        if p["kind"] == "cli":
            d.update(ready=bool(find_cli(p["exe"])), install=p["install"], login=p["login"])
        else:
            v, src = get_key(k)
            d.update(ready=bool(v), source=src, masked=("…" + v[-4:]) if len(v) > 8 else "", key_url=p["key_url"])
        out[k] = d
    return out


# ---------------------------------------------------------------- 묻기
def ask(prov: str, model: str, user: str, history: list[dict] | None = None) -> str:
    """history: [{role: user|assistant, content}] — 이번 질문 앞의 대화"""
    if prov not in PROVIDERS:
        raise AIError(f"모르는 연결: {prov}")
    msgs = list(history or []) + [{"role": "user", "content": user}]
    p = PROVIDERS[prov]
    if p["kind"] == "cli":
        return _ask_cli(prov, model, msgs)
    key, _ = get_key(prov)
    if not key:
        raise AIError(f"{p['label']}가 없습니다 — [AI 설정]에서 넣어 주세요")
    if prov == "anthropic":
        return _ask_anthropic(key, model or p["models"][0], msgs)
    return _ask_openai_compat(prov, key, model, msgs)


def _ask_anthropic(key: str, model: str, msgs: list[dict]) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=key)
    kw = {}
    if model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"):
        # 안전 분류기가 거절하면 서버가 다른 모델로 이어 답한다(기본 경로)
        kw = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    try:
        r = client.beta.messages.create(model=model, max_tokens=16000, system=SYSTEM, messages=msgs,
                                        output_config={"effort": "medium"}, **kw)
    except anthropic.AuthenticationError:
        raise AIError("Claude API 키가 맞지 않습니다")
    except anthropic.PermissionDeniedError:
        raise AIError("이 키로는 이 모델을 쓸 수 없습니다")
    except anthropic.NotFoundError:
        raise AIError(f"모델 이름을 찾을 수 없습니다: {model}")
    except anthropic.RateLimitError:
        raise AIError("요청이 너무 많습니다 — 잠시 뒤 다시")
    except anthropic.APIStatusError as e:
        raise AIError(f"Claude API 오류 {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        raise AIError("인터넷 연결을 확인하세요")
    if r.stop_reason == "refusal":
        raise AIError("AI가 이 질문에 답하지 않았습니다")
    return "".join(b.text for b in r.content if b.type == "text").strip()


def _ask_openai_compat(prov: str, key: str, model: str, msgs: list[dict]) -> str:
    import openai
    p = PROVIDERS[prov]
    client = openai.OpenAI(api_key=key, base_url=p.get("base_url"))
    if not model:
        raise AIError(f"{p['label']}: 모델 이름을 [AI 설정]에 적어 주세요 (예: OpenAI gpt-…, Gemini gemini-…)")
    try:
        r = client.chat.completions.create(model=model, messages=[{"role": "system", "content": SYSTEM}] + msgs)
    except openai.AuthenticationError:
        raise AIError("API 키가 맞지 않습니다")
    except openai.NotFoundError:
        raise AIError(f"모델 이름을 찾을 수 없습니다: {model}")
    except openai.APIStatusError as e:
        raise AIError(f"API 오류 {e.status_code}: {e.message}")
    except openai.APIConnectionError:
        raise AIError("인터넷 연결을 확인하세요")
    return (r.choices[0].message.content or "").strip()


def _ask_cli(prov: str, model: str, msgs: list[dict]) -> str:
    p = PROVIDERS[prov]
    exe = find_cli(p["exe"])
    if not exe:
        raise AIError(f"{p['label']}: 도구가 설치돼 있지 않습니다. PowerShell에서 `{p['install']}` 실행 뒤 {p['login']}")
    parts = [f"[지시]\n{SYSTEM}"]
    for m in msgs:
        parts.append(("[이전 답]\n" if m["role"] == "assistant" else "[질문]\n") + m["content"])
    text = "\n\n".join(parts)
    out_file = None
    if prov == "claude_cli":
        args = [exe, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
                "--system-prompt", "Answer the user's message. Reply with text only."] + (["--model", model] if model else [])
    elif prov == "codex_cli":
        out_file = tempfile.mktemp(suffix=".txt")
        args = [exe, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never", "-o", out_file] \
            + (["-m", model] if model else []) + ["-"]
    else:
        args = [exe, "-p", "Follow the instructions above and reply."] + (["-m", model] if model else [])
    try:
        r = subprocess.run(args, input=text.encode("utf-8"), capture_output=True, timeout=240,
                           creationflags=_NO_WINDOW, cwd=str(Path.home()))
    except subprocess.TimeoutExpired:
        raise AIError("답이 4분 안에 오지 않았습니다")
    out = r.stdout.decode("utf-8", "replace").strip()
    err = r.stderr.decode("utf-8", "replace").strip()
    if prov == "claude_cli":
        try:
            d = json.loads(out)
            if d.get("is_error"):
                raise AIError("Claude Code: " + str(d.get("result") or "오류") + " (로그인이 필요하면 claude 를 켜고 /login)")
            return str(d.get("result", "")).strip()
        except ValueError:
            pass
    if out_file and Path(out_file).exists():
        out = Path(out_file).read_text(encoding="utf-8", errors="replace").strip()
        Path(out_file).unlink(missing_ok=True)
    if r.returncode != 0 and not out:
        raise AIError(f"{p['label']} 실패: {(err or out)[:400]}")
    return out
