"""GitHub에서 Studio 최신본 받아오기.

    check()  GitHub main의 최신 커밋과 이 PC에 마지막으로 받은 커밋(.studio_update.json)을 비교
    apply()  최신본 zip을 받아 Studio 폴더에 덮어쓴다. 받기 전에 바뀔 파일은 backup_update_<시각>\\ 에 복사

지키는 것(덮어쓰지 않음): 이 PC 설정·프로젝트·작업본 — KEEP 목록. 그 파일이 GitHub 쪽에서 바뀌었으면
'로컬 유지' 목록으로 알려 주기만 한다. GitHub에 없는 로컬 파일은 지우지 않는다.
폴더가 git 저장소(.git)면 zip 대신 `git pull --ff-only`.
적용 후에는 Studio를 다시 켜야 새 코드가 돈다.
"""
from __future__ import annotations

import hashlib
import io
import os
import json
import shutil
import subprocess
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0     # 콘솔 없이 켠 Studio에서 git 창이 번쩍이지 않게

BASE = Path(__file__).resolve().parent.parent
REPO = "inpusanstation-code/indy_studio"
BRANCH = "main"
STATE = BASE / ".studio_update.json"
UA = {"User-Agent": "indy-studio-updater", "Accept": "application/vnd.github+json"}

# 이 PC 것 — GitHub 내용으로 덮어쓰지 않는다 (없을 때만 새로 만든다)
KEEP_FILES = {"settings.json", "hmi_relay.json", "window_state.json", "ladder_chat.json",
              "ladder_viewer/config.json", "ladder_viewer/ladder_tools.json"}
KEEP_DIRS = ("projects/", "programs/", "logs/", "exports/", "vision_data/", "ladder_viewer/work/",
             "ladder_viewer/out/", "ladder_viewer/ladder_chat/", "ladder_viewer/.venv/", "ladder_viewer/backup/")
SKIP = (".git/", "__pycache__/")


def _get(url: str, timeout: float = 20) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def _state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _is_git() -> bool:
    return (BASE / ".git").exists()


def _kept(rel: str) -> bool:
    return rel in KEEP_FILES or rel.startswith(KEEP_DIRS)


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def check() -> dict:
    """{ok, latest:{sha,date,message}, current, up_to_date}"""
    try:
        j = json.loads(_get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": f"GitHub에 연결하지 못했습니다: {e}"}
    latest = {"sha": j["sha"], "date": j["commit"]["committer"]["date"],
              "message": j["commit"]["message"].splitlines()[0][:120]}
    cur = _state().get("sha", "")
    if _is_git():
        try:
            cur = subprocess.run(["git", "-C", str(BASE), "rev-parse", "HEAD"], capture_output=True, text=True, creationflags=_NO_WINDOW,
                                 timeout=10).stdout.strip()
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "latest": latest, "current": cur, "current_at": _state().get("at", ""),
            "up_to_date": bool(cur) and cur == latest["sha"], "git": _is_git(),
            "msg": "최신입니다" if cur == latest["sha"] else
                   f"새 버전이 있습니다: {latest['message']} ({latest['date'][:10]})" if cur else
                   f"이 PC 버전을 모릅니다 (처음 받기). GitHub 최신: {latest['message']}"}


def _plan(files: dict[str, bytes]) -> dict:
    old_hash = _state().get("files", {})
    write, kept, same = [], [], 0
    for rel, data in files.items():
        dst = BASE / rel
        cur = dst.read_bytes() if dst.exists() else None
        if cur is not None and (cur == data or cur.replace(b"\r\n", b"\n") == data.replace(b"\r\n", b"\n")):
            same += 1                       # 줄 끝(CRLF/LF)만 다른 것은 같은 것으로
            continue
        if _kept(rel) and cur is not None:
            kept.append(rel)
            continue
        local_edit = cur is not None and rel in old_hash and _md5(cur) != old_hash[rel]
        write.append({"path": rel, "new": cur is None, "local_edit": local_edit})
    return {"write": write, "kept": kept, "same": same}


def _download() -> tuple[str, dict[str, bytes]]:
    c = check()
    if not c["ok"]:
        raise RuntimeError(c["msg"])
    sha = c["latest"]["sha"]
    z = zipfile.ZipFile(io.BytesIO(_get(f"https://codeload.github.com/{REPO}/zip/{sha}", timeout=120)))
    files = {}
    for n in z.namelist():
        if n.endswith("/"):
            continue
        rel = n.split("/", 1)[1] if "/" in n else n
        if not rel or rel.startswith(SKIP) or "/__pycache__/" in rel or ".." in Path(rel).parts:
            continue
        files[rel] = z.read(n)
    return sha, files


def preview() -> dict:
    try:
        sha, files = _download()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": str(e)}
    p = _plan(files)
    return {"ok": True, "sha": sha, "write": [w["path"] for w in p["write"]][:200], "count": len(p["write"]),
            "local_edit": [w["path"] for w in p["write"] if w["local_edit"]], "kept": p["kept"], "same": p["same"]}


def apply() -> dict:
    if _is_git():
        r = subprocess.run(["git", "-C", str(BASE), "pull", "--ff-only", "origin", BRANCH], capture_output=True, creationflags=_NO_WINDOW,
                           text=True, timeout=120)
        ok = r.returncode == 0
        return {"ok": ok, "msg": ("받았습니다. Studio를 다시 켜 주세요. " if ok else "git pull 실패: ") +
                (r.stdout + r.stderr).strip()[-500:], "restart": ok}
    try:
        sha, files = _download()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "msg": str(e)}
    p = _plan(files)
    bk = BASE / f"backup_update_{datetime.now():%Y%m%d_%H%M%S}"
    done = []
    for w in p["write"]:
        dst = BASE / w["path"]
        if dst.exists():
            (bk / w["path"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bk / w["path"])
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".upd")
        tmp.write_bytes(files[w["path"]])
        tmp.replace(dst)
        done.append(w["path"])
    STATE.write_text(json.dumps({"sha": sha, "at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                 "files": {k: _md5(v) for k, v in files.items()}}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    local = [w["path"] for w in p["write"] if w["local_edit"]]
    return {"ok": True, "sha": sha, "updated": done, "kept": p["kept"], "backup": str(bk) if done else "",
            "local_edit_overwritten": local, "restart": bool(done),
            "msg": (f"{len(done)}개 파일을 받았습니다. Studio를 다시 켜 주세요." if done else "바뀐 파일이 없습니다 (이미 최신).")
                   + (f" 이 PC 설정이라 그대로 둔 파일 {len(p['kept'])}개." if p["kept"] else "")
                   + (f" 이전 파일은 {bk.name}에 있습니다." if done else "")}
