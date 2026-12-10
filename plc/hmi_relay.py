"""
PLC30 값 → ST2 HMI(.36) 중계 (읽기 전용)
----------------------------------------
Studio 가 이미 쓰는 PLC 연결로 값을 읽어, .36 공유 폴더의 파일 하나(plc30.dat)로 보낸다.
- PLC 에 새로 접속하지 않고, PLC 에 아무것도 쓰지 않는다.
- 블록마다 잠금을 잠깐만 잡아 JOB/CHECK 핸드셰이크가 사이에 들어갈 수 있다.
- 읽기와 파일 보내기는 따로 돈다: .36 이 꺼져 있어도 PLC 통신은 느려지지 않는다.
- HMI 버튼: .36 이 hmi_cmd.dat 에 남긴 명령을 write_bits 에 적힌 M 비트에만 쓴다 (2026-12-09 요청).
  방금 보낸 값 번호(seq)를 담은 명령만 받아, 옛 명령이나 Studio 재시작 전 명령은 버린다.
설정: hmi_relay.json (없으면 동작 안 함)  {"enabled": true, "plc_ip": "192.168.3.30", "path": "...plc30.dat", "period_ms": 500}
"""
from __future__ import annotations

import json
import os
import threading
import time

from core.log import LOG

# (머리 디바이스, 워드 수). 비트 디바이스도 16점 단위 워드로 읽는다
BLOCKS = [("D", 200, 13), ("D", 1000, 75), ("D", 7000, 30), ("X", 0x10, 1), ("X", 0x100, 1), ("Y", 0x20, 1), ("Y", 0x120, 1), ("M", 2992, 9)]


def dev_name(pre, num):
    return f"{pre}{num:X}" if pre in ("X", "Y") else f"{pre}{num}"


def read_block(link, dev, n):
    """연결은 Studio 것 그대로. PLC 가 거절한 응답(MC 오류 코드)이면 연결은 두고, 통신 자체가 깨졌으면 기존과 같이 끊고 재연결에 맡긴다"""
    if not link._lock.acquire(timeout=1.0):
        raise TimeoutError("PLC 연결이 바쁨")
    try:
        if not link.connected:
            raise ConnectionError("Studio-PLC30 연결 끊김")
        try:
            v = link.mc.batchread_wordunits(dev, n)
        except Exception as e:
            if type(e).__name__ not in ("MCProtocolError", "UnsupportedComandError"):
                link._fail(e)
            raise
        link.last_ok = time.time()
        return v
    finally:
        link._lock.release()


class HmiRelay:
    def __init__(self, hub, cfg):
        self.hub, self.ip, self.path = hub, cfg.get("plc_ip", "192.168.3.30"), cfg["path"]
        self.period = max(0.3, float(cfg.get("period_ms", 500)) / 1000.0)
        self.run_id = int(time.time())
        self.seq = 0
        self._text = None
        self._new = threading.Event()
        self._stop = threading.Event()
        self._last_err = ""
        self.write_bits = {k.upper(): v for k, v in (cfg.get("write_bits") or {}).items() if v in ("pulse", "switch")}
        self.cmd_path = os.path.join(os.path.dirname(self.path), "hmi_cmd.dat")
        self._recent = []          # 최근 보낸 seq
        self._last_cmd = None
        self._cmd = None           # 실행 대기 (id, dev, value)
        self._cmd_note = ""        # HMI 에 보일 결과 "id 글"

    def start(self):
        for fn in (self._poll, self._send):
            threading.Thread(target=fn, daemon=True, name="hmi_relay" + fn.__name__).start()
        LOG.info("HMI", f"ST2 HMI 중계 시작 → {self.path}" + (f" · 버튼 허용 {sorted(self.write_bits)}" if self.write_bits else " (읽기 전용)"))
        return self

    def stop(self):
        self._stop.set()
        self._new.set()

    def snapshot(self):
        link = self.hub.primary
        cfg = link.cfg
        if getattr(cfg, "ip", "") != self.ip:
            raise ConnectionError(f"Studio 기본 PLC 가 {self.ip} 가 아님")
        out = []
        for pre, head, n in BLOCKS:
            vals = read_block(link, dev_name(pre, head), n)
            out.append("%s %d %s" % (pre, head, " ".join(str(int(x)) for x in vals)))
            time.sleep(0.01)
        return out

    def _poll(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                lines, err = self.snapshot(), ""
            except Exception as e:
                lines, err = [], (str(e) or type(e).__name__).replace("\n", " ")[:80]
            cmd, self._cmd = self._cmd, None
            if cmd:
                self._cmd_note = f"{cmd[0]} " + self._do(cmd)
            self.seq += 1
            sq = f"{self.run_id}.{self.seq}"
            self._recent = (self._recent + [sq])[-20:]
            extra = [f"cmd {self._cmd_note}"] if self._cmd_note else []
            self._text = "\n".join(["ST2HMI1", f"seq {sq}", f"err {err}"] + extra + lines + ["END", ""])
            self._new.set()
            self._stop.wait(max(0.1, self.period - (time.time() - t0)))

    def _do(self, cmd):
        cid, dev, val = cmd
        link = self.hub.primary
        if getattr(link.cfg, "ip", "") != self.ip:
            return "실패 (PLC30 아님)"
        LOG.info("HMI", f"ST2 HMI 버튼: {dev} {'펄스' if val is None else '수동 모드+펄스' if val == 'man' else val}")
        if val == "resume":                   # 멈춘 곳부터 계속: 알람 리셋 M3104 펄스 → 1초 뒤 M3106 펄스
            ok = link.write("M3104", 1)
            time.sleep(0.5)
            ok = link.write("M3104", 0) and ok
            time.sleep(1.0)
            val = None
            if not ok:
                return "실패 (PLC 연결)"
        if val == "man":                      # 시작 버튼: 수동 모드 M3000 먼저 켜고 0.2초 뒤 펄스
            ok = link.write("M3000", 1)
            time.sleep(0.2)
            val = None
            if not ok:
                return "실패 (PLC 연결)"
        if val is None:
            ok = link.write(dev, 1)
            time.sleep(0.5)
            ok = link.write(dev, 0) and ok
        else:
            ok = link.write(dev, val)
        return "완료" if ok else "실패 (PLC 연결)"

    def _read_cmd(self):
        """hmi_cmd.dat: ST2CMD1 / id N / seq S / dev M3001 / val 1|0|pulse / END"""
        try:
            with open(self.cmd_path, encoding="utf-8") as f:
                ls = f.read().replace("\r", "").split("\n")
        except OSError:
            return
        if len(ls) < 6 or ls[0] != "ST2CMD1" or "END" not in ls:
            return
        kv = dict(x.split(" ", 1) for x in ls[1:] if " " in x)
        cid = kv.get("id", "")
        if cid == self._last_cmd:
            return
        first = self._last_cmd is None
        self._last_cmd = cid
        if first and kv.get("seq") not in self._recent:
            return                                   # Studio 켜기 전부터 있던 파일
        dev, v = kv.get("dev", "").upper(), kv.get("val", "")
        kind = self.write_bits.get(dev)
        if kv.get("seq") not in self._recent:
            why = "거부 (오래된 명령)"
        elif not kind:
            why = "거부 (허용 안 된 주소)"
        elif v == "resume" and (dev != "M3106" or "M3104" not in self.write_bits):
            why = "거부 (잘못된 명령)"
        elif v == "manpulse" and (dev not in ("M3001", "M3004") or "M3000" not in self.write_bits):
            why = "거부 (잘못된 명령)"
        elif (kind == "pulse") != (v in ("pulse", "manpulse", "resume")) or (kind == "switch" and v not in ("0", "1")):
            why = "거부 (잘못된 명령)"
        else:
            self._cmd = (cid, dev, None if v == "pulse" else "man" if v == "manpulse" else "resume" if v == "resume" else int(v))
            return
        self._cmd_note = f"{cid} {why}"
        LOG.warn("HMI", f"ST2 HMI 버튼 {why}: {dev} {v}")

    def _send(self):
        tmp = self.path + ".tmp"
        while not self._stop.is_set():
            self._new.wait()
            self._new.clear()
            text = self._text
            if self._stop.is_set() or text is None:
                continue
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                os.replace(tmp, self.path)
                if self._last_err:
                    LOG.info("HMI", "ST2 HMI 중계 다시 정상")
                self._last_err = ""
                if self.write_bits:
                    self._read_cmd()
            except PermissionError:          # HMI 가 읽는 순간과 겹침 → 다음 차례에
                pass
            except OSError as e:
                if not self._last_err:
                    LOG.warn("HMI", f"ST2 HMI PC 로 보내지 못함 (계속 시도): {e}")
                self._last_err = str(e)
                self._stop.wait(5)


def start(mgr, base):
    """hmi_relay.json 이 있고 enabled 일 때만. 어떤 오류도 Studio 를 막지 않는다"""
    try:
        p = os.path.join(base, "hmi_relay.json")
        if not os.path.exists(p) or getattr(mgr.plc, "is_virtual", False):
            return None
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        return HmiRelay(mgr.plc, cfg).start() if cfg.get("enabled") else None
    except Exception as e:
        LOG.warn("HMI", f"ST2 HMI 중계를 켜지 못함: {e}")
        return None
