# -*- coding: utf-8 -*-
"""ST2 비전 녹화 → 팀장 PC 웹 공유(05_ST2/Vision_Results/녹화영상/날짜/) 동기화.   2026-12-21

- 녹화 화면의 [동기화] 를 눌렀을 때만 한 번 돈다. 한 방향: 공유 쪽 파일은 지우지 않고, 여기서 올리지 않은 같은 이름 파일은 덮어쓰지 않는다.
- 팀장 PC 찾기·로그인·올리기는 D:\\HSJ\\Project\\VISION_SYNC\\vision_sync.py 것을 그대로 씀 (비밀번호는 Windows 자격 증명 관리자에만 있음).
- 틀린 비밀번호로는 다시 로그인하지 않는다 (아이디 잠김 방지).
"""
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
REMOTE = "녹화영상"


def _sync_dir():
    for up in ("../..", ".."):               # indy_studio/line_hmi 또는 LINE_HMI 에서
        d = os.path.normpath(os.path.join(HERE, up, "VISION_SYNC"))
        if os.path.isfile(os.path.join(d, "vision_sync.py")):
            return d
    return None


class RecSync:
    def __init__(self, root, busy_file=lambda: "", log=None, share=None):
        self.root, self.busy_file, self.log = root, busy_file, log or (lambda *a: None)
        self.share, self.bad_pw = share, None
        self.path = os.path.join(root, "sync_state.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.sent = json.load(f)     # "날짜/파일" → [크기, ok|try]
        except (OSError, ValueError):
            self.sent = {}
        self.lk = threading.Lock()
        self.running, self.n, self.total, self.msg, self.level = False, 0, 0, "", ""

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.sent, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _local(self):
        out, base, cur = {}, os.path.join(self.root, "st2"), os.path.abspath(self.busy_file() or "-")
        for day in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            d = os.path.join(base, day)
            for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
                p = os.path.join(d, f)
                if f.endswith((".mp4", ".webm")) and os.path.abspath(p) != cur:
                    try:
                        out[day + "/" + f] = (p, os.path.getsize(p))
                    except OSError:
                        pass
        return out

    def synced(self, key, size=None):
        s = self.sent.get(key)
        return bool(s and s[1] == "ok" and (size is None or s[0] == size))

    def state(self):
        loc = self._local()
        return {"running": self.running, "n": self.n, "total": self.total, "msg": self.msg, "level": self.level, "count": len(loc),
                "left": sum(not self.synced(k, v[1]) for k, v in loc.items()), "done": [k for k, v in loc.items() if self.synced(k, v[1])]}

    def start(self):
        with self.lk:
            if self.running:
                return
            self.running, self.n, self.total, self.msg, self.level = True, 0, 0, "팀장 PC 확인 중", ""
        threading.Thread(target=self._run, name="rec-sync", daemon=True).start()

    def _run(self):
        try:
            self.level, self.msg = self._sync()
        except Exception as e:  # noqa: BLE001
            self.level, self.msg = "err", str(e) or type(e).__name__
        finally:
            self.running = False
        self.log("info" if self.level == "ok" else "warn", "ST2 녹화 동기화: " + self.msg)

    def _connect(self):
        d = _sync_dir()
        if not d:
            raise RuntimeError("업로드 프로그램(VISION_SYNC)을 찾지 못했습니다")
        if d not in sys.path:
            sys.path.append(d)
        import vision_sync as VS
        if self.share is None:
            with open(os.path.join(d, "sync_config.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            self.share = VS.Share(cfg, VS.Finder(cfg, lambda m: self.log("info", m)))
        return VS

    def _login(self, VS):
        pw = VS.load_password()
        if not pw or pw == self.bad_pw:
            raise RuntimeError("저장된 비밀번호로 로그인되지 않습니다. Studio PC의 VISION_SYNC\\비밀번호_넣기.bat 로 다시 넣어 주세요")
        try:
            self.share.login(pw)
        except VS.BadPassword as e:
            self.bad_pw = pw
            raise RuntimeError("로그인 거절: %s" % e)

    def _sync(self):
        VS = self._connect()
        base = self.share.cfg["remote_dir"]

        def call(fn, *a):
            if not self.share.cookie:
                self._login(VS)
            try:
                return fn(*a)
            except VS.NeedLogin:            # 로그인이 풀림 → 한 번만 다시
                self.share.cookie = None
                self._login(VS)
                return fn(*a)
        r = call(self.share.listing, base)
        if not r.get("ok") or not r.get("w"):
            raise RuntimeError("%s 폴더에 올릴 수 없습니다: %s" % (base, r.get("err", "쓰기 권한 없음")))
        loc, remote = self._local(), {}
        for day in sorted({k.split("/")[0] for k in loc}):      # 실제로 공유에 있는지 보고 판단 (없으면 다시 올림)
            r = call(self.share.listing, "%s/%s/%s" % (base, REMOTE, day))
            remote.update({day + "/" + i["n"]: i.get("s") for i in r.get("items") or [] if not i.get("d")})
        todo, clash = [], 0
        for k, (p, size) in loc.items():
            if remote.get(k) == size:
                self.sent[k] = [size, "ok"]
            elif k in remote and k not in self.sent:
                clash += 1                                      # 남이 올린 같은 이름 파일: 그대로 둠
            else:
                todo.append((k, p))
        self._save()
        self.total = len(todo)
        up = bad = 0
        why = ""
        for k, p in todo:
            self.msg = "올리는 중"
            try:
                data = VS.read_shared(p)
            except OSError:                                     # 그 사이 지웠거나 옮김
                self.n += 1
                continue
            mine = k in self.sent
            self.sent[k] = [len(data), "try"]
            self._save()
            r = call(self.share.upload, base, REMOTE + "/" + k, data, mine)
            if r.get("ok"):
                self.sent[k] = [len(data), "ok"]
                up += 1
            else:
                bad += 1
                why = r.get("err") or "?"
                if why == "exists":
                    self.sent.pop(k, None)
            self._save()
            self.n += 1
        tail = (" · %d개는 공유에 이름이 같은 다른 파일이 있어 건너뜀" % clash) if clash else ""
        if bad:
            return "err", "%d개 올림, %d개 실패 (%s)%s" % (up, bad, why, tail)
        if up:
            return "ok", "동기화 완료: %d개 올림%s" % (up, tail)
        return ("ok", "이미 모두 동기화된 상태입니다 (%d개)%s" % (len(loc) - clash, tail)) if loc else ("ok", "올릴 녹화가 없습니다")
