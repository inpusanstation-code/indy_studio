"""
PLC 여러 대 (PlcHub)
--------------------
- 기본 PLC (settings.plc, 보통 내 스테이션 PLC) 는 예전 단일 PLC 와 똑같이 동작한다.
  예전 코드의 m.plc.read("M100") / write / connected 는 그대로 기본 PLC 를 뜻한다.
- 추가 PLC (settings.plcs) 는 이름을 앞에 붙여 쓴다:  "MAIN:D100",  "ST3_PLC:M200"
  신호 규칙·시퀀스(wait_plc/plc_write)·진단 디바이스·K2 JOB 어디서나 같은 형식.
- 추가 PLC 는 기본이 '읽기만' (allow_write=False). 다른 팀 PLC 에 실수로 쓰지 않게.
- MC 프로토콜 포트는 보통 동시 접속 1개라, 다른 프로그램(MAIN 게이트웨이 등)이 쓰는 PLC 에
  붙으려면 그 PLC 담당자가 GX Works 오픈 설정에 MC 포트를 하나 더 열어 주고 그 포트로 연결한다.
"""
from __future__ import annotations

import re
import threading

from core.log import LOG

from .mc_link import PlcLink

NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,15}$")


def split_dev(dev: str):
    """'MAIN:D100' → ('MAIN', 'D100'),  'D100' → ('', 'D100')"""
    s = str(dev or "").strip().upper()
    if ":" in s:
        n, d = s.split(":", 1)
        return n.strip(), d.strip()
    return "", s


def join_dev(name: str, dev: str) -> str:
    n, d = split_dev(dev)
    name = (name or n or "").strip().upper()
    return f"{name}:{d}" if name else d


class PlcView:
    """PLC 하나에 묶인 read/write/connected (K2 JOB 채널 등에서 사용)"""

    def __init__(self, hub, name):
        self.hub, self.name = hub, (name or "").strip().upper()

    @property
    def connected(self):
        return self.hub.ok(self.name + ":") if self.name else self.hub.connected

    def read(self, dev):
        return self.hub.read(join_dev(self.name, dev))

    def write(self, dev, val):
        return self.hub.write(join_dev(self.name, dev), val)

    def write_block(self, dev, values):
        return self.hub.write_block(join_dev(self.name, dev), values)


class PlcHub:
    def __init__(self, virtual: bool = False):
        self.virtual = virtual
        self.primary = self._new()
        self.extra = {}            # 이름 → 링크
        self.extra_cfg = {}        # 이름 → PlcConfig
        self.cfg_fn = None         # 기본 PLC 설정 (저장 직후 이름 반영용)
        self._lock = threading.Lock()

    def _new(self):
        if self.virtual:
            from .virtual_plc import VirtualPlcLink
            return VirtualPlcLink()
        return PlcLink()

    # ---------------------------------------------------- 기본 PLC 인터페이스 (예전 m.plc 그대로)
    @property
    def is_virtual(self):
        return self.virtual

    @property
    def connected(self):
        return self.primary.connected

    @property
    def cfg(self):
        return self.primary.cfg

    @property
    def last_error(self):
        return self.primary.last_error

    def __getattr__(self, k):        # state, rtt_ms, cpu, dump, last_ok … → 기본 PLC
        if k in ("primary", "extra", "extra_cfg", "cfg_fn", "virtual", "_lock"):
            raise AttributeError(k)
        return getattr(self.primary, k)

    def connect(self, cfg):
        return self.primary.connect(cfg)

    def close(self, manual=False):
        self.primary.close(manual)

    def close_all(self):
        self.primary.close()
        for l in list(self.extra.values()):
            l.close()

    # ---------------------------------------------------- 이름으로 고르기
    def primary_name(self):
        c = self.cfg_fn() if self.cfg_fn else self.primary.cfg
        return (getattr(c, "name", "") or "ST_PLC").upper()

    def names(self):
        return [self.primary_name()] + list(self.extra)

    def has(self, name):
        name = (name or "").upper()
        return not name or name == self.primary_name() or name in self.extra

    def link(self, name=""):
        name = (name or "").upper()
        if not name or name == self.primary_name():
            return self.primary
        if name not in self.extra:
            raise KeyError(f"등록되지 않은 PLC '{name}' (PLC 탭 → PLC 목록에서 추가)")
        return self.extra[name]

    def view(self, name=""):
        return PlcView(self, name)

    def ok(self, dev) -> bool:
        """그 디바이스가 속한 PLC 가 연결돼 있나"""
        n, _ = split_dev(dev)
        try:
            return self.link(n).connected
        except KeyError:
            return False

    def any_connected(self):
        return self.primary.connected or any(l.connected for l in self.extra.values())

    # ---------------------------------------------------- 읽기/쓰기 (이름 붙은 디바이스 자동 분배)
    def read(self, dev):
        n, d = split_dev(dev)
        l = self.link(n)
        if not l.connected:
            raise ConnectionError(f"PLC {n or self.primary_name()} 미연결")
        return l.read(d)

    def write(self, dev, val) -> bool:
        n, d = split_dev(dev)
        try:
            l = self.link(n)
        except KeyError as e:
            LOG.warn("PLC", str(e))
            return False
        if l is not self.primary and not getattr(self.extra_cfg.get(n), "allow_write", False):
            LOG.warn("PLC", f"{n}:{d} 쓰기 막음 - '{n}' 은 읽기 전용 PLC (PLC 목록에서 '쓰기 허용' 켜야 함)")
            return False
        return l.write(d, val)

    def write_block(self, dev, values) -> bool:
        n, d = split_dev(dev)
        l = self.link(n)
        if l is not self.primary and not getattr(self.extra_cfg.get(n), "allow_write", False):
            LOG.warn("PLC", f"{n}:{d} 쓰기 막음 - 읽기 전용 PLC")
            return False
        return l.write_block(d, values)

    # ---------------------------------------------------- 유지 (자동 재연결, 생존 확인)
    def maybe_reconnect(self):
        self.primary.maybe_reconnect()
        for l in list(self.extra.values()):
            try:
                l.maybe_reconnect()
            except Exception:
                pass

    def heartbeat(self, period=1.0):
        for l in [self.primary] + list(self.extra.values()):
            try:
                l.heartbeat(period)
            except Exception:
                pass

    def sync(self, cfgs):
        """설정의 추가 PLC 목록 → 링크 만들기/바꾸기/닫기. 바뀌지 않은 연결은 그대로 둔다"""
        want = {c.name.upper(): c for c in cfgs or [] if c.name}
        with self._lock:
            for n in list(self.extra):
                old = self.extra_cfg.get(n)
                c = want.get(n)
                same = c is not None and old is not None and (old.ip, int(old.port), old.plctype, old.commtype, old.enabled) == \
                    (c.ip, int(c.port), c.plctype, c.commtype, c.enabled)
                if not same:
                    self.extra.pop(n).close()
                    self.extra_cfg.pop(n, None)
            for n, c in want.items():
                self.extra_cfg[n] = c         # allow_write·메모 변경은 연결 유지한 채 반영
                if n in self.extra:
                    self.extra[n].cfg = c
                    continue
                l = self._new()
                l.cfg = c
                self.extra[n] = l
                if c.enabled:
                    if self.virtual:
                        l.connect(c)
                    else:
                        threading.Thread(target=l.connect, args=(c,), daemon=True).start()

    def states(self):
        out = []
        for n in self.names():
            l = self.link(n)
            c = (self.cfg_fn() if self.cfg_fn else self.primary.cfg) if l is self.primary else self.extra_cfg.get(n)
            st = l.state() if hasattr(l, "state") else {"connected": l.connected}
            out.append({**st, "name": n, "primary": l is self.primary, "enabled": bool(getattr(c, "enabled", False)),
                        "allow_write": True if l is self.primary else bool(getattr(c, "allow_write", False)),
                        "note": getattr(c, "note", "")})
        return out
