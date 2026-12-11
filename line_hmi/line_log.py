# -*- coding: utf-8 -*-
"""통합 HMI 공통 로그.

한 줄 = {"seq", "t"(epoch), "ts"(ISO, PC 시각), "st"(st1/st2/st3/line), "src", "level"(info/warn/alarm), "text", "key"}
- 역 HMI가 내주는 기록: ST1 모니터 log, ST3 패널 events/alarms, ST2 Studio 일별 로그(이 PC logs/YYYYMMDD.log)
- 통합 서버가 본 변화: 연결 끊김/복구, 상태·단계·알람·제어 표시 변화 (모든 역 같은 형식)
- 통합 HMI에서 누른 버튼 (ST1 PLC10 쓰기)
저장: logs/line_YYYYMMDD.jsonl (하루 한 파일, 한 줄 JSON). 시나리오 실행기 등은 /api/logs?after=seq 로 이어 받으면 된다.
"""
import collections
import datetime
import glob
import json
import os
import re
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HERE, "logs")


class LogHub:
    def __init__(self, keep=5000):
        self.lock = threading.Lock()
        self.items = collections.deque(maxlen=keep)
        self.seen = collections.deque(maxlen=3000)      # 역 원본 기록 중복 막기
        self.seen_set = set()
        self.seq = 0
        self.last = {}                                  # (st, 항목) → 마지막 값 (변화 감지)
        os.makedirs(LOG_DIR, exist_ok=True)
        self._load_today()

    # ---------------------------------------------------------------- 저장·읽기
    def _path(self, day=None):
        return os.path.join(LOG_DIR, "line_%s.jsonl" % (day or time.strftime("%Y%m%d")))

    def _load_today(self):
        p = self._path()
        if not os.path.exists(p):
            return
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    it = json.loads(line)
                except ValueError:
                    continue
                self.seq = max(self.seq, it.get("seq", 0))
                self.items.append(it)
                if it.get("key"):
                    self._mark(it["key"])

    def _mark(self, key):
        if len(self.seen) == self.seen.maxlen:
            self.seen_set.discard(self.seen[0])
        self.seen.append(key)
        self.seen_set.add(key)

    def add(self, st, src, text, level="info", key=None):
        with self.lock:
            if key:
                if key in self.seen_set:
                    return
                self._mark(key)
            self.seq += 1
            now = time.time()
            it = {"seq": self.seq, "t": round(now, 3),
                  "ts": datetime.datetime.fromtimestamp(now).isoformat(timespec="milliseconds"),
                  "st": st, "src": src, "level": level, "text": text}
            if key:
                it["key"] = key
            self.items.append(it)
            try:
                with open(self._path(), "a", encoding="utf-8") as f:
                    f.write(json.dumps(it, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def query(self, after=0, st=None, limit=500):
        with self.lock:
            out = [i for i in self.items if i["seq"] > after and (not st or i["st"] in st)]
        return {"seq": self.seq, "items": out[-limit:]}

    def days(self):
        return sorted(os.path.basename(p)[5:13] for p in glob.glob(os.path.join(LOG_DIR, "line_*.jsonl")))

    # ---------------------------------------------------------------- 변화 감지 (모든 역 공통)
    def change(self, st, name, value, text, level="info"):
        k = (st, name)
        if self.last.get(k) == value:
            return
        first = k not in self.last
        self.last[k] = value
        if first and level == "info":                   # 서버 켤 때 처음 본 값은 '현재'로 한 번만
            text = "[현재] " + text
        self.add(st, "변화", text, level)

    def from_summary(self, st, info):
        if not info.get("ok"):
            self.change(st, "conn", "down", "HMI 연결 끊김: " + (info.get("err") or ""), "warn")
            return
        self.change(st, "conn", "up", "HMI 연결됨")
        self.change(st, "status", info.get("status"), "상태: " + str(info.get("status")),
                    "alarm" if info.get("color") == "#c0392b" else "info")
        if info.get("step"):
            self.change(st, "step", info.get("step"), "단계: " + str(info.get("step")))
        if info.get("detail") and st != "st1":          # ST1 detail(사이클 문구)은 모니터 로그에 이미 있음
            self.change(st, "detail", info.get("detail"), info.get("detail"))
        a = info.get("alarm") or ""
        if a or self.last.get((st, "alarm")):
            self.change(st, "alarm", a, ("알람: " + a) if a else "알람 해제", "alarm" if a else "info")

    # ---------------------------------------------------------------- 역 HMI 원본 기록
    def from_raw(self, st, j):
        if st == "st1":
            for line in j.get("log") or []:
                lv = "warn" if (re.search(r"\bNG\b", line) or "오류" in line or "에러" in line) else "info"
                self.add("st1", "ST1 모니터", line, lv, key="st1|" + line)
        elif st == "st3":
            for e in j.get("events") or []:
                self.add("st3", "ST3 " + str(e.get("source", "")), "%s %s" % (e.get("time", ""), e.get("text", "")), "info",
                         key="st3e|%s|%s|%s" % (e.get("no"), e.get("time"), e.get("text")))
            for a in j.get("alarms") or []:
                kind = str(a.get("kind", ""))
                lv = "info" if kind == "조작" else "alarm"
                self.add("st3", "ST3 " + kind, "%s %s" % (a.get("time", ""), a.get("text", "")), lv,
                         key="st3a|%s|%s|%s" % (a.get("no"), a.get("time"), a.get("text")))


class StudioTail:
    """ST2: 이 PC의 Indy Studio 일별 로그(logs/YYYYMMDD.log)에서 새 줄만 가져온다 (읽기만)"""

    def __init__(self, hub, log_dir, first_lines=30):
        self.hub, self.dir, self.first = hub, log_dir, first_lines
        self.file, self.pos = None, 0

    def poll(self):
        if not self.dir or not os.path.isdir(self.dir):
            return
        p = os.path.join(self.dir, time.strftime("%Y%m%d") + ".log")
        if not os.path.exists(p):
            return
        if p != self.file:
            self.file = p
            with open(p, "rb") as f:
                data = f.read()
            lines = data.decode("utf-8", "replace").splitlines()[-self.first:]
            self.pos = len(data)
            self._emit(lines)
            return
        size = os.path.getsize(p)
        if size < self.pos:
            self.pos = 0
        if size == self.pos:
            return
        with open(p, "rb") as f:
            f.seek(self.pos)
            data = f.read()
        cut = data.rfind(b"\n") + 1                       # 끝까지 안 쓴 줄은 다음에
        self.pos += cut
        self._emit(data[:cut].decode("utf-8", "replace").splitlines())

    def _emit(self, lines):
        for line in lines:
            line = line.strip()
            if not line:
                continue
            lv = "alarm" if "[ERROR]" in line else "warn" if "[WARN" in line else "info"
            self.hub.add("st2", "Studio", line, lv, key="st2s|" + line)
