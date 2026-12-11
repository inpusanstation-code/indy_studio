"""
입력 신호 라우터
----------------
로봇 DI 포트(PLC 출력 배선) 또는 PLC 디바이스(MC 프로토콜)를 주기적으로 읽어
상승엣지(OFF→ON)에서 설정된 동작(run/stop/home/recover/estop)을 실행.

- 시작 직후 이미 ON 인 신호로는 동작하지 않음 (첫 주기는 현재값만 기억)
- 동작 실행은 별도 스레드 → 폴링 주기가 막히지 않음
"""
from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

from core.log import LOG


class SignalRouter:
    def __init__(self, manager):
        self.m = manager
        self._prev = {}
        self._values = {}
        self._stop = threading.Event()
        self._thread = None
        self.enabled = False
        self._io_cache = (None, 0.0, [])          # (프로필 파일 mtime, 읽은 시각, 규칙)

    def _io_rules(self):
        """프로젝트 탭 '신호 이름' 의 동작 (파일이 바뀌었을 때만 다시 읽음)"""
        P = getattr(self.m, "projects", None)
        if P is None or not P.active:
            return []
        try:
            mt = os.path.getmtime(P._file(P.active))
        except OSError:
            return []
        if self._io_cache[0] != (P.active, mt):
            try:
                rules = [SimpleNamespace(enabled=True, plc="", loop=False, label=f"신호 이름 {x['name']}", **x)
                         for x in P.io_triggers()]
            except Exception as e:
                LOG.error("SIGNAL", f"신호 이름 동작 읽기 실패: {e}")
                rules = []
            self._io_cache = ((P.active, mt), time.time(), rules)
        return self._io_cache[2]

    def _warn_overlaps(self):
        try:
            from core.trigger_check import find_overlaps
            for w in find_overlaps(self.m):
                LOG.warn("SIGNAL", "겹침 경고: " + w)
        except Exception as e:
            LOG.error("SIGNAL", f"겹침 검사 오류: {e}")

    def start(self):
        if self._thread and self._thread.is_alive():
            self.enabled = True
            return
        self._prev.clear()
        self.enabled = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        LOG.info("SIGNAL", "신호 감시 시작")
        self._warn_overlaps()

    def stop(self):
        self.enabled = False
        self._stop.set()
        LOG.info("SIGNAL", "신호 감시 정지")

    def values(self) -> dict:
        return dict(self._values)

    def _read(self, robot, rule):
        if rule.source == "robot_di":
            if not robot.connected:
                return None
            return robot.di(int(rule.address))
        from .hub import join_dev
        dev = join_dev(getattr(rule, "plc", ""), rule.address)     # 여러 PLC: 규칙마다 PLC 선택
        if not self.m.plc.ok(dev):
            return None
        return self.m.plc.read(dev) != 0

    def _loop(self):
        while not self._stop.is_set():
            poll = max(20, int(self.m.settings.data.plc.poll_ms)) / 1000.0
            try:
                self.m.plc.maybe_reconnect()
            except Exception:
                pass
            jobs = [(rid, f"{rid}:{idx}", rule) for rid, robot in self.m.robots.items()
                    for idx, rule in enumerate(robot.cfg.signals)]
            jobs += [(r.rid, f"io:{r.name}", r) for r in self._io_rules() if r.rid in self.m.robots]
            for rid, key, rule in jobs:
                robot = self.m.robots[rid]
                if not rule.enabled or not robot.cfg.enabled or getattr(robot.cfg, "shared", False):   # 다른 팀 로봇 규칙은 읽지도 않음
                    self._values[key] = None
                    continue
                try:
                    v = self._read(robot, rule)
                except Exception as e:
                    v = None
                    self._values[key + ":err"] = str(e)
                self._values[key] = v
                if v is None:
                    self._prev.pop(key, None)
                    continue
                prev = self._prev.get(key)
                self._prev[key] = v
                if prev is False and v is True:
                    LOG.info("SIGNAL", f"{rid} {getattr(rule, 'label', rule.name)} ({rule.source}:{rule.address}) ↑ → {rule.action}")
                    threading.Thread(target=self._dispatch, args=(rid, rule), daemon=True).start()
            self._stop.wait(poll)

    def _dispatch(self, rid, rule):
        try:
            a = rule.action
            if a == "run":
                ok, msg = self.m.run_program_file(rid, rule.program, rule.loop)
            elif a == "stop":
                ok, msg = self.m.stop_program(rid)
            elif a == "home":
                ok, msg = self.m.home(rid)
            elif a == "recover":
                ok, msg = self.m.recover(rid)
            elif a == "estop":
                ok, msg = self.m.estop_all()
            else:
                ok, msg = False, f"알 수 없는 동작 {a}"
            (LOG.info if ok else LOG.error)("SIGNAL", f"{rid} {rule.name} → {msg}")
        except Exception as e:
            LOG.error("SIGNAL", f"{rid} {rule.name} 처리 오류: {e}")
