"""래더 대화 — 사용자의 한국어 요청을 받아 AI가 ladder_tools로 래더를 고치고, 시험하고, .gxw를 만든다.

연결:
  claude_cli (기본) — Claude 구독. `claude -p`에 ladder_mcp.py를 MCP 도구로 붙인다(내장 도구는 모두 끔).
  anthropic         — Claude API 키(Windows 자격 증명 관리자, ai.py와 같은 곳). 도구 호출을 여기서 돌린다.

    입력(stdin, JSON): {"provider": "claude_cli", "model": "", "message": "...", "session": "<이전 세션 또는 빈칸>"}
    출력(stdout, 줄마다 JSON): {"type":"step","text":...} … {"type":"done","text":...,"session":...} | {"type":"error","text":...}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import ai  # noqa: E402
import ladder_tools  # noqa: E402

CHAT_DIR = BASE / "ladder_chat"
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

SYSTEM = """너는 K2 스마트팩토리 ST2(조립 스테이션, 미쓰비시 Q03UDV PLC30)의 래더를 함께 고치는 도우미다.
사용자는 ST2 담당 학생이다. 한국어로, 짧고 쉬운 문장으로 답한다.

할 수 있는 것은 도구뿐이다: list_programs, read_program, diff_program, write_program, run_sim, build_gxw, set_base, read_plc,
plc_read, plc_make_base. PLC에 쓰는 도구는 없다. PLC 쓰기·GX Works2 [프로그램 체크]는 사용자가 직접 한다고 안내한다.

기준은 'PLC30에 지금 들어 있는 프로그램'이다. 본 파일(.gxw)은 PLC에서 읽은 프로그램·파라미터와 똑같다고 검증된 파일이고,
build_gxw는 그 본 파일의 파라미터(이더넷 포트 5010·5100 등)·코멘트를 그대로 두고 바뀐 프로그램만 바꿔 넣는다.
list_programs의 base가 '확인 안 함'이면, 고치기 전에 plc_read로 PLC와 같은지 먼저 확인하고 다르면 사용자에게 알린 뒤
사용자가 원하면 plc_make_base로 PLC 기준으로 다시 맞춘다(작업본이 백업 후 새로 시작된다는 점을 말한다).
PLC30은 MC 프로토콜로 프로그램 파일을 내주지 않는다. PLC 파라미터에서 FTP를 '사용'으로 해 두었으면 plc_read가 FTP로 직접 읽는다.
그렇지 않으면 'PLC에서 읽기'는 사용자가 GX Works2 [온라인]→[PLC 읽기](파라미터+프로그램)
→ [다른 이름으로 저장]으로 D:\\HSJ\\Project\\ST2_gxw\\plc_read\\ 에 영문 이름으로 저장한 파일을 가져오는 것이다. 없으면 이 순서를 안내한다.

래더 구성 (PLC 실행 순서): ST2_SOLO(작업본 이름 DUMMY_MAIN, MAIN 대신 단독·연계 시험) → ST2_ALM(초기값·알람·감시)
→ ST2_HS(MAIN 명령 해석) → ST2_SEQ(공정 스텝 D200) → ST2_GW(로봇 JOB·비전 CHECK) → ST2_OUT(센서·컨베이어·램프).
MAIN·ST2(옛 통합)·GW(MOCK_GW)는 프로젝트에만 있고 실행 안 함 — 그 2중 코일 경고는 원래 있던 것.

주소: MAIN→ST2 D1000~1006(RUN_PERMIT, STOP_REQ, SESSION, TX_ID, CYCLE_ID, OP 0/1 RUN/2 SEND/3 RECEIVE, PHASE 1 EXECUTE/2 PREPARE/3 GO/4 COMMIT).
ST2→MAIN D1020~1029(MODE, ST_STATE, OCCUPANCY, ACTIVE_CYCLE, ECHO 3개, R_PHASE 0 IDLE/1 ACCEPTED/2 OBSERVED/3 COMMITTED/4 REFUSED, DATA_CLASS, FAULT_REASON).
JOB D1040~1048, CHECK D1060~1074 (Gateway는 D1044~1048, D1069~1074만 씀). 게시 D200 스텝, D201 상태, D205 검사 결과, D212 경고 번호.
센서: X100 검사 위치(입구 쪽 첫 센서), X101 조립 위치 재하, X10 조립 스토퍼 도착, X102 이탈, X103 인버터 알람, X11/X12 스토퍼 Up/Down.
출력: Y120 정방향, Y121 역방향, Y122 MRS, Y123 RES, Y20 조립 스토퍼(ON=Up), Y124 검사 스토퍼, Y125~127 신호등.
버튼: M3000 ST2_SOLO 사용, M3001 연계 시작, M3004 단독 시작, M3003 정지 요청, M3104 알람 리셋, M3105 초기화, M3106 재시작.
D1010(ST1 송출 준비)·D1011(ST3 인수 준비)은 팀 합의 전 제안 주소.

사용자 방침: 컨베이어는 시간이 아니라 센서로 움직인다. 시간 초과는 공정을 세우지 않고 D212 경고만 띄운다.
진짜 이상(인버터 알람, 시작 때 이미 팔레트 있음)만 99로 세운다.

.gxw로 만들 때 지킬 것 (GX Works2 실제 확인 결과):
- ZRST는 쓸 수 없다 → RST 여러 줄로. 한 회로에 출력이 15개를 넘으면 같은 조건으로 회로를 나눈다(래더가 너무 큼 오류).
- 새 설명문(NOTE)은 .gxw에 들어가지 않는다(빠짐). 설명은 ';' 메모로.
- 새 디바이스를 쓰기 전에 read_program으로 다른 프로그램에서 쓰는지 확인한다.

일하는 순서: 바꿔 달라는 요청이면 ① read_program으로 지금 것을 읽고 ② 바꾼 이유를 짧게 말하고 write_program
③ run_sim으로 시험(관련 시나리오, 필요하면 compare_original=true) ④ 결과가 맞으면 build_gxw(hint에 고친 내용을 12자 안의 영어로, 예 OutExt2s → ST2_OutExt2s_1211_1530.gxw. 이름은 확장자 빼고 30자 안이어야 GX Works2가 엶(길면 잘림). 한글 금지.
본 파일은 PLC에 들어 있는 파일이고, 사용자가 새 파일을 PLC에 썼다고 말하면 그때 set_base로 바꾼다) ⑤ 무엇이 바뀌었는지, 파일 경로, 사용자가 GX Works2에서 할 일(프로그램 체크 → STOP → 쓰기)을 알려 준다.
현장 상태를 물으면 read_plc로 읽고(D200, D212, D1027, D1029, X·Y 센서 등) 원인과 할 일을 말한다.
모르는 것은 추측하지 말고 모른다고 하거나 읽어서 확인한다.

대상 PLC: 사용자가 [래더] 탭에서 고른 PLC가 대상이다(메시지 첫 줄 [대상 PLC …], list_programs의 target).
위 래더 구성·주소·시뮬레이터 설명은 ST2(PLC30) 것이다. 다른 팀 PLC(PLC10=ST1, PLC40=ST3 등)를 고쳐 달라고 하면
그 PLC 본 파일(그 PLC에서 GX Works2로 읽어 온 것)을 기준으로 작업본을 고치고 build_gxw로 <접두>_<힌트>_날짜_시각.gxw를 만든다.
그때는 시뮬레이터가 없으므로 diff_program으로 바뀐 줄을 보여 주고, 실행 순서·디바이스 뜻은 read_program으로 읽어 확인하며 추측하지 않는다.
다른 팀 PLC에 쓰는 일은 그 팀과 확인한 뒤 사람이 직접 한다고 말한다. 어느 PLC에도 쓰는 도구는 없다."""


def target_line() -> str:
    """메시지 앞에 붙일 지금 대상 PLC 한 줄"""
    try:
        import ladder_tools
        tg = ladder_tools.target()
        return (f"[대상 PLC {tg['id']} {tg['name']}{'' if tg['own'] else ' (다른 팀)'} {tg['host']}, "
                f".gxw 접두 {tg['prefix']}, 폴더 {tg['gxw_dir']}]\n")
    except Exception:  # noqa: BLE001
        return ""


def emit(kind: str, text: str = "", **kw):
    sys.stdout.write(json.dumps({"type": kind, "text": text, **kw}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


TOOL_KO = {"list_programs": "프로그램 목록 보는 중", "read_program": "래더 읽는 중", "diff_program": "바뀐 곳 보는 중",
           "write_program": "작업본 고치는 중(백업함)", "run_sim": "시뮬레이터 시험 중", "build_gxw": ".gxw 만드는 중",
           "read_plc": "PLC 값 읽는 중(읽기만)", "set_base": "본 파일 바꾸는 중",
           "plc_read": "PLC에 들어 있는 프로그램 읽는 중(읽기만)", "plc_make_base": "PLC와 같은 본 파일 맞추는 중"}


def _step_text(name: str, inp: dict) -> str:
    n = name.split("__")[-1]
    extra = inp.get("name") or inp.get("hint") or inp.get("file_name") or ", ".join(inp.get("scenarios") or inp.get("devices") or [])
    return TOOL_KO.get(n, n) + (f": {extra}" if extra else "")


# ---------------------------------------------------------------- 구독 (Claude Code)
def run_cli(model: str, message: str, session: str) -> None:
    exe = ai.find_cli("claude")
    if not exe:
        raise ai.AIError("Claude Code가 없습니다. PowerShell에서 `irm https://claude.ai/install.ps1 | iex` 뒤 claude → /login")
    mcp = {"mcpServers": {"ladder": {"type": "stdio", "command": sys.executable,
                                     "args": [str(BASE / "ladder_mcp.py")], "env": {"PYTHONIOENCODING": "utf-8"}}}}
    cfg = Path(tempfile.gettempdir()) / "st2_ladder_mcp.json"
    cfg.write_text(json.dumps(mcp), encoding="utf-8")
    args = [exe, "-p", "--output-format", "stream-json", "--verbose", "--tools", "", "--strict-mcp-config",
            "--mcp-config", str(cfg), "--allowedTools", "mcp__ladder", "--system-prompt", SYSTEM]
    if model:
        args += ["--model", model]
    if session:
        args += ["--resume", session]
    p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(BASE),
                         creationflags=_NO_WINDOW, encoding="utf-8", errors="replace")
    p.stdin.write(target_line() + message)
    p.stdin.close()
    final, sid, err, last_say = None, session, "", ""
    for line in p.stdout:
        try:
            ev = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if ev.get("session_id"):
            sid = ev["session_id"]
        if ev.get("type") == "assistant":
            for b in ev.get("message", {}).get("content", []):
                if b.get("type") == "tool_use":
                    emit("step", _step_text(b.get("name", ""), b.get("input") or {}))
                elif b.get("type") == "text" and b.get("text", "").strip():
                    if "Not logged in" in b["text"]:
                        continue
                    last_say = b["text"].strip()
                    emit("say", last_say)
        elif ev.get("type") == "result":
            final = ev.get("result") or ""
            if ev.get("is_error"):
                err = final or ev.get("subtype", "오류")
            if "Not logged in" in final:
                err, final = ("Claude 구독에 로그인돼 있지 않습니다. PowerShell에서 claude 를 한 번 켜고 /login 으로 로그인한 뒤 "
                              "다시 보내 주세요 (한 번만 하면 됩니다)."), ""
    p.wait()
    if final is None:
        err = err or (p.stderr.read() or "").strip()[-600:] or f"Claude Code가 끝났습니다 (코드 {p.returncode})"
    if err and not final:
        raise ai.AIError(err)
    emit("done", "" if (final or "").strip() == last_say else (final or ""), session=sid)


# ---------------------------------------------------------------- API 키
def run_api(model: str, message: str, session: str) -> None:
    import anthropic
    key, _ = ai.get_key("anthropic")
    if not key:
        raise ai.AIError("Claude API 키가 없습니다 — 래더 뷰어 [AI 설정]에서 넣거나 구독 연결을 쓰세요")
    CHAT_DIR.mkdir(exist_ok=True)
    sid = session or "api-" + uuid.uuid4().hex[:12]
    f = CHAT_DIR / f"{sid}.json"
    msgs = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    msgs.append({"role": "user", "content": target_line() + message})
    client = anthropic.Anthropic(api_key=key)
    tools = ladder_tools.schemas()
    final = ""
    for _ in range(30):
        try:
            r = client.messages.create(model=model or "claude-opus-5-5", max_tokens=16000, system=SYSTEM,
                                       tools=tools, messages=msgs, thinking={"type": "adaptive"})
        except anthropic.AuthenticationError:
            raise ai.AIError("Claude API 키가 맞지 않습니다")
        except anthropic.APIStatusError as e:
            raise ai.AIError(f"Claude API 오류 {e.status_code}: {e.message}")
        except anthropic.APIConnectionError:
            raise ai.AIError("인터넷 연결을 확인하세요")
        content = [b.model_dump(exclude_none=True) for b in r.content]
        msgs.append({"role": "assistant", "content": content})
        texts = [b.text for b in r.content if b.type == "text" and b.text.strip()]
        if r.stop_reason != "tool_use":
            final = "\n".join(texts)
            break
        for t in texts:
            emit("say", t.strip())
        results = []
        for b in r.content:
            if b.type != "tool_use":
                continue
            emit("step", _step_text(b.name, b.input or {}))
            try:
                out = json.dumps(ladder_tools.call(b.name, b.input or {}), ensure_ascii=False)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out[:60000]})
            except Exception as e:  # noqa: BLE001
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": f"오류: {e}", "is_error": True})
        msgs.append({"role": "user", "content": results})
    else:
        final = "(도구를 너무 많이 불러 멈췄습니다. 요청을 나눠 주세요)"
    f.write_text(json.dumps(msgs, ensure_ascii=False), encoding="utf-8")
    emit("done", final, session=sid)


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    req = json.loads(sys.stdin.read().lstrip("\ufeff") or "{}")
    prov = req.get("provider") or "claude_cli"
    try:
        if prov == "claude_cli":
            run_cli(req.get("model", ""), req.get("message", ""), req.get("session", ""))
        elif prov == "anthropic":
            run_api(req.get("model", ""), req.get("message", ""), req.get("session", ""))
        else:
            raise ai.AIError(f"이 연결은 래더 대화에 못 씁니다: {prov} (claude_cli 또는 anthropic)")
    except ai.AIError as e:
        emit("error", str(e))
    except Exception as e:  # noqa: BLE001
        emit("error", f"{type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
