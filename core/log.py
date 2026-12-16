"""
공용 로그 - UI가 get_logs(since)로 폴링, 파일에도 일자별 기록
"""
import os
import threading
import time
from collections import deque
from datetime import datetime

from .config import LOG_DIR


class EventLog:
    def __init__(self, maxlen: int = 2000):
        self._buf = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._seq = 0

    def add(self, level: str, src: str, msg: str):
        with self._lock:
            self._seq += 1
            item = {"id": self._seq, "t": time.strftime("%H:%M:%S"), "level": level,
                    "src": src, "msg": str(msg)}
            self._buf.append(item)
        line = f"{datetime.now().isoformat(timespec='milliseconds')} [{level}] [{src}] {msg}"
        print(line)
        try:
            fn = os.path.join(LOG_DIR, datetime.now().strftime("%Y%m%d") + ".log")
            with open(fn, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def info(self, src, msg):
        self.add("INFO", src, msg)

    def warn(self, src, msg):
        self.add("WARN", src, msg)

    def error(self, src, msg):
        self.add("ERROR", src, msg)

    def since(self, last_id: int):
        with self._lock:
            return [x for x in self._buf if x["id"] > last_id]


LOG = EventLog()
