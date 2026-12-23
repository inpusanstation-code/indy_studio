# -*- coding: utf-8 -*-
"""비전 검사 지금 화면(ST3) 중계 + 비전 검사 녹화 (ST2·ST3)   2026-12-21

- ST3 지금 화면: ST3 Gateway 의 /ws/live (읽기 전용, 최신 장면만) 를 이 서버가 받아서
  /st3v/live.mjpg (img 태그로 바로 보임) · /st3v/live.jpg 로 다시 내보냄.
  Gateway 는 다른 주소(Origin)에서 오는 브라우저 접속을 막기 때문에 서버가 대신 받는다.
  보는 사람·녹화가 없으면 Gateway 에 붙지 않는다(카메라 미리보기 부담 없음).
  Gateway 가 촬영·판정 중(vision.busy)이면 Gateway 가 미리보기를 안 보내므로 마지막 장면에 '촬영 중'.
- ST2 지금 화면: Studio 비전(127.0.0.1:8103) /vision/live.jpg(검사 카메라)·live2.jpg(작업 자리)
- 녹화: 역마다 [녹화 시작]/[정지] + [자동 녹화](검사하는 동안 저절로). 파일은 MP4(H.264) — 크롬·윈도우·폰에서 바로 재생.
  녹화 중엔 _work 폴더에 크게 저장하고, 끝나면 윈도우 변환기(shrink_mp4.ps1)로 KBPS 까지 줄여 제자리에 둠(몇 초 걸림).
  예전 WebM 은 서버를 켤 때 MP4 로 바꾸고 원본은 휴지통(7일)으로.
  ST3 검사 중 = main.req_inspect · inspect.requested · inspect.checking · vision.busy
  ST2 검사 중 = PLC30 D1060(공정 검사) ≠ 0 · Studio 판정 중(judging) · Studio 검사 채널 상태가 IDLE 아님
- 자동 녹화 구간 (12/21): 탱크가 화면에 들어올 때 ~ 판정 뒤 빠질 때. 단계로 잡고, 단계를 늦게 알아도 앞부분이
  들어가게 사이클이 도는 동안 최근 화면을 메모리에 들고 있다가 PRE_S 초 전부터 저장한다.
  ST2 = D200(스텝) 11~24(인수·팔레트 검사 → JOB201 넣기(작업 카메라 보정) → 검사 → 조립 위치로), 한 사이클에 한 개
  ST3 = main.step 60~100(검사 위치로 이동 ~ 로봇이 판에서 집어 분류)
  ST3 는 판정하는 동안 Gateway 가 화면을 안 보내므로, 판정이 나오면 Gateway 의 판정 사진(/api/vision/last.jpg)에
  결과를 적어 JUDGE_HOLD_S 초 끼워 넣는다. 분류(100) 는 탱크가 화면에서 빠지는 ST3_SORT_S 초만 찍는다.
- 녹화 도중 서버가 다시 켜져도 앞부분이 안 사라지게 _work/*.spool(장면 JPEG 줄줄이)에 쌓고, 끝날 때 MP4 로 만든다.
  다시 켜진 뒤 같은 검사가 진행 중이면 이어서 찍고, 아니면 그때까지를 영상으로 마무리한다.
- 12/23 멈춰 있을 때는 안 찍음: ST3 보류·비상정지, ST2 정지 요청(M3003)·시간 초과 경고(D212), 또는 단계가 STALL_S 초 그대로면
  (검사 중·ST2 넣기(21) 빼고). 다시 단계가 바뀌면 새로 찍음. 한 사이클이 끝난 뒤 같은 탱크로 구간에 다시 들어와도
  안 찍고, 새 탱크(ST2 D200 < 11, ST3 step < 60)를 거쳐야 다시 찍음. 단계 바뀜은 _work/steps_날짜.log 에 남김.
  단계 없이 손으로 검사할 때는 위의 '검사 중' 신호로 녹화.
- 영상에 같이 그리는 것 (12/21): ST2 = Studio /vision/overlay.json(네모·보정 기준선·보정 값·찾은 자리·판정),
  ST3 = Gateway /api/state 의 판정 결과·QR (Gateway 가 네모 좌표는 안 줌). 옛 Studio 면 boxes.json·state.json 으로 되는 만큼만.
- PLC 에는 아무것도 쓰지 않는다. Gateway·Studio 에도 읽기만.
"""
import base64
import collections
import json
import os
import re
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import cv2
    import numpy as np
except Exception:  # noqa: BLE001  cv2 없으면 녹화만 안 됨(중계는 됨)
    cv2 = None
    np = None

FPS = 8.0
MAX_MANUAL_S = 15 * 60      # 수동 녹화를 잊고 둬도 15분에서 멈춤
MAX_AUTO_S = 10 * 60        # 자동 녹화 한 건 최대 10분
AUTO_TAIL_S = 4.0           # 구간이 끝난 뒤 4초 더 찍고 멈춤
PRE_S = 4.0                 # 자동 녹화는 시작 신호보다 4초 앞 화면부터 저장
BUF_S = 15.0                # 메모리에 들고 있는 최근 화면 길이
ST2_WIN = {11, 14, 15, 12, 13, 16, 20, 18, 21, 22, 23, 24}   # D200(스텝): 탱크 진입 ~ 넣기(21) ~ 검사 뒤 빠짐
ST3_WIN = {60, 70, 80, 90, 100}                          # main.step: 검사 위치로 이동 ~ 분류
ST3_BUF = {40, 50} | ST3_WIN                             # 적재부터 화면을 미리 받아 둠
CAP_BYTES = 15 * 1024 ** 3  # 녹화 폴더 합계가 15GB 넘으면 가장 오래된 것부터 지움
WORK = "_work"             # 녹화 중·압축 전 파일. 윈도우 인코더가 한글 경로를 못 써서 폴더·파일 이름 모두 영문
KBPS = 500                  # 저장 영상 비트레이트 (1분에 약 4MB)
TRASH = "_휴지통"          # 지운 녹화는 여기로 옮기고 TRASH_DAYS 일 뒤 완전히 지움
TRASH_DAYS = 7
NAMES = {"st2": "ST2 파워팩 조립", "st3": "ST3 최종 검사"}


GREEN, RED, AMBER, BLUE = (90, 200, 60), (70, 70, 240), (40, 170, 250), (255, 167, 63)   # BGR
GUIDE_SHOW_S = 6.0          # 보정 값·찾은 네모는 잰 뒤 이만큼만 (그 뒤엔 화면과 안 맞음)
ST2_VERDICT_S = 15.0        # 판정 글자를 띄워 두는 시간
ST3_VERDICT_S = 60.0
ST3_SORT_S = 10.0           # 분류 단계는 탱크가 화면에서 빠지는 동안만
ST3_DELAY_S = 3.0           # 판정 결과를 안 뒤에 그 장면을 저장하려고 ST3 는 3초 늦게 저장
JUDGE_HOLD_S = 3.0          # 판정 사진 + 결과를 보여 주는 시간
STALL_S = 90.0              # 단계가 이만큼 안 바뀌면(검사·로봇 넣기 빼고) 멈춘 것으로 보고 녹화 안 함
RESUME_S = 60.0             # 서버가 이 안에 다시 켜지면 찍던 녹화에 이어 찍음


def _bgr(c):
    return tuple(int(c[i:i + 2], 16) for i in (5, 3, 1))


def _label(img, t, x, y, sc=0.5, col=(255, 255, 255), th=1, bg=(0, 0, 0)):
    """바탕을 깐 글자. (x, y) = 바탕의 왼쪽 위. 바탕 높이를 돌려줌"""
    (tw, h), base = cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, sc, th)
    H = h + base + 6
    x, y = max(0, min(int(x), img.shape[1] - tw - 8)), max(0, min(int(y), img.shape[0] - H))
    cv2.rectangle(img, (x, y), (x + tw + 8, y + H), bg, -1)
    cv2.putText(img, t, (x + 4, y + h + 3), cv2.FONT_HERSHEY_SIMPLEX, sc, col, th, cv2.LINE_AA)
    return H


def _poly(img, pts, col, w=2, dash=False):
    n = len(pts)
    for i in range(n if n > 2 else 1):
        a, b = np.array(pts[i], float), np.array(pts[(i + 1) % n], float)
        if not dash:
            cv2.line(img, tuple(map(int, a)), tuple(map(int, b)), col, w, cv2.LINE_AA)
            continue
        L = float(np.hypot(*(b - a)))
        for s in np.arange(0, L, 11):
            p, q = a + (b - a) * s / L, a + (b - a) * min(L, s + 7) / L
            cv2.line(img, tuple(map(int, p)), tuple(map(int, q)), col, w, cv2.LINE_AA)


def _draw_boxes(img, boxes, fresh, found, plain=True):
    """Studio 비전 탭과 같은 네모. fresh=이번 판정(색 그대로), found=방금 잰 자리(돌아간 네모)를 그릴까"""
    h, w = img.shape[:2]
    for b in boxes or []:
        col = _bgr(b["col"])
        if b.get("rot"):
            if found:
                cx, cy, bw, bh, deg = b["rot"]
                cx, cy = cx * w, cy * h
                _poly(img, cv2.boxPoints(((cx, cy), (bw * w, bh * h), deg)), col, 2)
                cv2.drawMarker(img, (int(cx), int(cy)), col, cv2.MARKER_CROSS, 12, 2)
            continue
        t = b.get("label") or ""
        guide = t.startswith("보정")
        if not guide and not plain:
            continue
        if not guide and not fresh:
            col = BLUE                  # 지난번 판정 색은 안 보여 줌
        pts = [(p[0] * w, p[1] * h) for p in b["pts"]]
        _poly(img, pts, col, 1 if guide else 2, b.get("dash"))
        if t:
            _label(img, t, pts[0][0], pts[2][1] - 20 if b.get("lbl_bottom") else pts[0][1], 0.42, col)


# 12/23 ST3 노란 표식 박스 (흰색 회전 검사 기준). static/st3cal.html·st3.html 과 같은 계산
# 기준: 팀 저장소 stations/st3/gateway/st3_gateway/rotation_vision/field_rotation.py MARKERS ±25px @640x360
ST3_MARK, ST3_WIN = ((144, 80), (151.5, 226.5)), 25


def _st3_marks(img):
    """화면에 표식 자리 네모 두 개 + 찾은 노란 표식 점. 둘 다 맞으면 '노란 표식 맞음'"""
    h, w = img.shape[:2]
    sx, sy = w / 640.0, h / 360.0
    small = cv2.resize(img, (640, 360), interpolation=cv2.INTER_AREA)[:, :300]
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, (18, 100, 95), (42, 255, 255))
    n, _, st, cen = cv2.connectedComponentsWithStats(m, connectivity=4)
    found = [cen[i] for i in range(1, n) if 65 <= st[i][4] <= 650 and 8 <= st[i][2] <= 30 and 7 <= st[i][3] <= 29]
    ok = seen = 0
    dx = None
    for k, (mx, my) in enumerate(ST3_MARK):
        b = min(found, key=lambda c: (c[0] - mx) ** 2 + (c[1] - my) ** 2, default=None)
        if b is not None and ((b[0] - mx) ** 2 + (b[1] - my) ** 2) ** 0.5 > 90:
            b = None
        good = b is not None and abs(b[0] - mx) <= ST3_WIN and abs(b[1] - my) <= ST3_WIN
        p0, p1 = (int((mx - ST3_WIN) * sx), int((my - ST3_WIN) * sy)), (int((mx + ST3_WIN) * sx), int((my + ST3_WIN) * sy))
        cv2.rectangle(img, p0, p1, GREEN, 2)
        _label(img, ("아래" if k else "위") + " 표식 자리", p0[0], p0[1] - 20, 0.42, GREEN)
        if b is not None:
            seen += 1
            ok += good
            if k == 0:
                dx = b[0] - mx
            c, col = (int(b[0] * sx), int(b[1] * sy)), GREEN if good else RED
            cv2.circle(img, c, 6, col, -1, cv2.LINE_AA)
            cv2.line(img, c, (int(mx * sx), int(my * sy)), col, 2, cv2.LINE_AA)
    if ok == 2:
        _label(img, "노란 표식 맞음", 10, h - 50, 0.6, (255, 255, 255), 2, GREEN)
    elif seen:
        _label(img, "노란 표식 어긋남" + (" (가로 %+.0fpx)" % dx if dx is not None else ""), 10, h - 50, 0.6, (255, 255, 255), 2, RED)
    return img


def _banner(img, v, x, y, big):
    """판정 결과 크게. v = (글자, 색, 작은 글자 줄들)"""
    if v:
        y += _label(img, v[0], x, y, big, (255, 255, 255), 3, v[1]) + 2
        for t in v[2]:
            y += _label(img, t[:70], x, y, 0.5)


def _age(hms):
    """HH:MM:SS 가 몇 초 전인지 (이 PC 시계)"""
    try:
        a, b, c = map(int, hms.split(":"))
    except (AttributeError, ValueError):
        return 1e9
    n = time.localtime()
    return (n.tm_hour * 3600 + n.tm_min * 60 + n.tm_sec - a * 3600 - b * 60 - c) % 86400


class _Buf:
    """최근 BUF_S 초 화면 [(시각, 화면)]"""

    def __init__(self):
        self.q, self.lk = collections.deque(), threading.Lock()

    def add(self, t, x):
        with self.lk:
            self.q.append((t, x))
            while self.q[0][0] < t - BUF_S:
                self.q.popleft()

    def at(self, ts):
        """ts 때 보이던 화면 (시각, 화면). 없으면 None"""
        with self.lk:
            for e in reversed(self.q):
                if e[0] <= ts:
                    return e
        return None


# ───────────────────────── ST3 Gateway /ws/live 받기 (표준 라이브러리 웹소켓) ─────────────────────────
class _WS:
    def __init__(self, url, timeout=5.0):
        u = urllib.parse.urlsplit(url)
        self.s = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = ("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n") % (u.path or "/", u.netloc, key)
        self.s.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.s.recv(1024)
            if not c:
                raise OSError("연결 끊김")
            head += c
        head, self.buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise OSError("웹소켓 거절: " + head.split(b"\r\n", 1)[0].decode("latin-1"))

    def _read(self, n):
        while len(self.buf) < n:
            c = self.s.recv(65536)
            if not c:
                raise OSError("연결 끊김")
            self.buf += c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, op, data=b""):
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        """(opcode, payload) 한 통. 핑은 알아서 응답"""
        parts, first = [], None
        while True:
            b0, b1 = self._read(2)
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mk = self._read(4) if b1 & 0x80 else None
            data = self._read(n)
            if mk:
                data = bytes(b ^ mk[i % 4] for i, b in enumerate(data))
            if op == 9:
                self._send(10, data)
                continue
            if op == 10:
                continue
            if op == 8:
                raise OSError("Gateway 가 미리보기를 닫음")
            if op != 0:
                first = op
            parts.append(data)
            if b0 & 0x80:
                return first, b"".join(parts)

    def close(self):
        try:
            self._send(8, b"\x03\xe8")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.s.close()
        except Exception:  # noqa: BLE001
            pass


class St3Live:
    """ST3 Gateway 미리보기를 필요할 때만 받아 최신 JPEG 하나만 들고 있음"""

    def __init__(self, base_fn):
        self.base_fn = base_fn          # 지금 ST3 Gateway 주소 (http://x:8080)
        self.jpeg, self.seq, self.t, self.err = None, 0, 0.0, "아직 안 붙음"
        self.want_until = 0.0
        self.hold = 0                   # 녹화 중이면 계속 받음
        self.gap_end = 0.0              # 판정으로 끊겼던 화면이 다시 나온 시각
        self.buf = _Buf()
        self.cv = threading.Condition()
        threading.Thread(target=self._loop, name="st3-live", daemon=True).start()

    def want(self, s=6.0):
        self.want_until = max(self.want_until, time.time() + s)

    def wanted(self):
        return self.hold > 0 or time.time() < self.want_until

    def _loop(self):
        while True:
            if not self.wanted():
                time.sleep(0.3)
                continue
            base = (self.base_fn() or "").rstrip("/")
            if not base:
                self.err = "ST3 Gateway 주소 없음"
                time.sleep(2)
                continue
            ws = None
            try:
                ws = _WS("ws" + base[4:] + "/ws/live")
                ws.s.settimeout(3.0)
                self.err = ""
                while self.wanted() and (self.base_fn() or "").rstrip("/") == base:
                    try:
                        op, data = ws.recv()
                    except socket.timeout:
                        continue          # 촬영 중엔 Gateway 가 미리보기를 안 보냄
                    if op == 2:
                        with self.cv:
                            if time.time() - self.t > 1.5:
                                self.gap_end = time.time()
                            self.jpeg, self.t = data, time.time()
                            self.seq += 1
                            self.buf.add(self.t, data)
                            self.cv.notify_all()
                    elif op == 1:
                        try:
                            self.err = json.loads(data.decode("utf-8")).get("error", "") or ""
                        except ValueError:
                            pass
            except Exception as e:  # noqa: BLE001
                self.err = "ST3 카메라 미리보기 연결 안 됨: %s" % e
                time.sleep(2)
            finally:
                if ws:
                    ws.close()

    def wait_next(self, seq, timeout=2.0):
        with self.cv:
            if self.seq == seq:
                self.cv.wait(timeout)
            return self.seq, self.jpeg


class St2Live:
    """Studio 비전 live.jpg·live2.jpg 를 필요할 때만 받아 둠"""

    def __init__(self, vision_url):
        self.url = vision_url.rstrip("/")
        self.jpeg = [None, None]
        self.t = [0.0, 0.0]
        self.err = ""
        self.hold = 0
        self.want_until = 0.0
        self.ov = {}                    # 같이 그릴 것 (0.4초마다)
        self.old_until, self.rot, self.rot_t = 0.0, None, 0.0
        self.buf = _Buf()               # 화면 = (검사 카메라, 작업 자리 카메라 또는 None, 같이 그릴 것)
        threading.Thread(target=self._loop, name="st2-live", daemon=True).start()

    def want(self, s=6.0):
        self.want_until = max(self.want_until, time.time() + s)

    def _json(self, p):
        with urllib.request.urlopen(self.url + p, timeout=1.0) as r:
            return json.loads(r.read().decode("utf-8"))

    def _overlay(self):
        """Studio 에서 네모·보정 값·판정 읽기 → t_guide/t_judge = 잰·판정한 시각"""
        o = None
        if time.time() > self.old_until:
            try:
                o = self._json("/vision/overlay.json")
            except urllib.error.HTTPError:      # 옛 Studio (다시 켜기 전)
                self.old_until = time.time() + 30
        if o is None:
            s = self._json("/vision/state.json")
            o = {"boxes": [self._json("/vision/boxes.json")["boxes"], self._json("/vision/boxes.json?cam=2")["boxes"]],
                 "last": s.get("last"), "judging": s.get("judging"), "check": s.get("check")}
        now, g = time.time(), o.get("guide")
        rot = [b["rot"] for b in o["boxes"][1] if b.get("rot")]
        if self.rot is not None and rot != self.rot:
            self.rot_t = now
        self.rot = rot
        o["t_guide"] = now - _age(g["time"]) if g else self.rot_t
        o["t_judge"] = now - _age((o.get("last") or {}).get("time"))
        self.ov = o

    def _loop(self):
        n = 0
        while True:
            if self.hold <= 0 and time.time() >= self.want_until:
                time.sleep(0.3)
                continue
            t0 = time.time()
            if n % 3 == 0:
                try:
                    self._overlay()
                except Exception:  # noqa: BLE001  못 읽으면 화면만
                    self.ov = {}
            for i, p in enumerate(("/vision/live.jpg", "/vision/live2.jpg")):
                if i == 1 and n % 2:      # 작업 자리 카메라는 절반 속도
                    continue
                try:
                    with urllib.request.urlopen(self.url + p, timeout=2.0) as r:
                        self.jpeg[i], self.t[i] = r.read(), time.time()
                    if i == 0:
                        self.err = ""
                        self.buf.add(self.t[0], (self.jpeg[0], self.jpeg[1] if self.t[0] - self.t[1] < 5 else None, self.ov))
                except Exception as e:  # noqa: BLE001
                    if i == 0:
                        self.err = "Studio 비전 화면 없음: %s" % e
            n += 1
            time.sleep(max(0.02, 1.0 / FPS - (time.time() - t0)))


# ───────────────────────── 녹화 ─────────────────────────
def _purge_trash(root):
    d = os.path.join(root, TRASH)
    if not os.path.isdir(d):
        return
    for f in os.listdir(d):
        m = re.match(r"(\d{10})__(st[23])__(\d{8})__(.+\.(?:webm|mp4))$", f)
        if m and time.time() - int(m.group(1)) > TRASH_DAYS * 86400:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass


def _dir_size_trim(root):
    _purge_trash(root)
    files = []
    for dp, _, fs in os.walk(root):
        if os.path.basename(dp) == WORK:
            continue
        for f in fs:
            if f.endswith(EXT):
                p = os.path.join(dp, f)
                try:
                    st = os.stat(p)
                    files.append((st.st_mtime, st.st_size, p))
                except OSError:
                    pass
    total = sum(f[1] for f in files)
    for _, sz, p in sorted(files):
        if total <= CAP_BYTES:
            break
        try:
            os.remove(p)
            total -= sz
        except OSError:
            pass


EXT = (".webm", ".mp4")
_shrink_lock = threading.Lock()     # 압축은 한 번에 하나


def _writer(path, size):
    """MP4(H.264, 윈도우 인코더)"""
    w = cv2.VideoWriter(path, cv2.CAP_MSMF, cv2.VideoWriter_fourcc(*"H264"), FPS, size)
    return w if w.isOpened() else None


def _count(path):
    c, n = cv2.VideoCapture(path), 0
    while c.grab():
        n += 1
    c.release()
    return n


def _shrink(src, dst):
    """src(MP4) → dst(작은 MP4). 장면 수까지 확인하고 되면 True (src 는 그대로 둠)"""
    tmp = os.path.join(os.path.dirname(src), "압축_" + os.path.basename(dst))
    try:
        with _shrink_lock:
            r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                os.path.join(os.path.dirname(os.path.abspath(__file__)), "shrink_mp4.ps1"),
                                os.path.abspath(src), os.path.abspath(tmp), str(KBPS)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        n = _count(src)
        if r.returncode == 0 and n and abs(_count(tmp) - n) <= 1:
            os.replace(tmp, dst)
            return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


SPOOL = struct.Struct("<dI")        # 장면마다 [시각, JPEG 길이][JPEG]


def _spool_read(path):
    """(시각, JPEG) 차례로. 쓰다 끊긴 마지막 장면은 버림"""
    with open(path, "rb") as f:
        while True:
            h = f.read(SPOOL.size)
            if len(h) < SPOOL.size:
                return
            t, n = SPOOL.unpack(h)
            j = f.read(n)
            if len(j) < n:
                return
            yield t, j


def _spool_final(root, path):
    """_work/st3__20261221__151237_auto.spool → (역, 완성 파일 경로)"""
    m = re.match(r"(st[23])__(\d{8})__(\d{6})_(auto|manual)\.spool$", os.path.basename(path))
    return (m[1], os.path.join(root, m[1], m[2], m[3] + ("_자동" if m[4] == "auto" else "_수동") + ".mp4")) if m else (None, None)


def _finish(spool, final):
    """spool → 작은 MP4. (완성 파일, 장면 수, 오류). 끝나면 spool 은 지움"""
    work, w, n, err, size = spool[:-6] + ".mp4", None, 0, "", None
    for _, j in _spool_read(spool):
        img = cv2.imdecode(np.frombuffer(j, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        if w is None:
            size = (img.shape[1], img.shape[0])
            w = _writer(work, size)
            if w is None:                    # 윈도우 인코더가 안 되면 예전 방식(WebM, 큼)
                work = final = final[:-4] + ".webm"
                w = cv2.VideoWriter(final, cv2.VideoWriter_fourcc(*"VP80"), FPS, size)
            if not w.isOpened():
                raise OSError("영상 파일을 못 만듦")
        w.write(img if (img.shape[1], img.shape[0]) == size else cv2.resize(img, size))
        n += 1
    if w is not None:
        w.release()
        if work != final:
            if _shrink(work, final):
                os.remove(work)
            else:
                os.replace(work, final)     # 압축이 안 되면 큰 채로라도 남김
                err = "압축 안 됨, 원래 크기로 저장"
    os.remove(spool)
    return final, n, err


class _Sess:
    """녹화 한 건"""

    def __init__(self, final, spool, last=0.0):
        self.final, self.spool, self.last, self.end = final, spool, last, 0.0      # end = 멈춘 시각 (0 = 찍는 중)


class Recorder:
    def __init__(self, key, root, frame_fn, hold_obj, log=None, delay=0.0, insert_fn=None):
        self.why = ""
        self.delay, self.insert_fn, self.sess = delay, insert_fn or (lambda ts: None), None
        self.key, self.root, self.frame_fn, self.hold_obj = key, root, frame_fn, hold_obj
        self.log = log or (lambda *a: None)
        self.on = False
        self.reason = ""
        self.t0 = 0.0
        self.file = ""
        self.err = "" if cv2 is not None else "이 PC 파이썬에 opencv 없음 → 녹화 불가"
        self.last_file = ""
        self.stop_at = 0.0
        self.limit_hit = False          # 최대 시간이라 멈춤 → 이 구간에서는 다시 안 켬
        self.lock = threading.Lock()

    def leftover(self):
        """서버가 꺼지기 직전까지 찍던 자동 녹화 (spool 경로, 마지막 장면 시각) 또는 None"""
        d = os.path.join(self.root, WORK)
        for f in sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []:
            p = os.path.join(d, f)
            if f.startswith(self.key + "__") and f.endswith("_auto.spool") and time.time() - os.path.getmtime(p) < RESUME_S:
                t = 0.0
                for t, _ in _spool_read(p):
                    pass
                if t:
                    return p, t
        return None

    def start(self, reason, resume=None):
        with self.lock:
            if self.on or cv2 is None:
                return self.on
            if resume:
                sess = _Sess(_spool_final(self.root, resume[0])[1], *resume)
            else:
                day, hms = time.strftime("%Y%m%d"), time.strftime("%H%M%S")
                sess = _Sess(os.path.join(self.root, self.key, day, hms + ("_자동" if reason == "auto" else "_수동") + ".mp4"),
                             os.path.join(self.root, WORK, "%s__%s__%s_%s.spool" % (self.key, day, hms, "auto" if reason == "auto" else "manual")))
            os.makedirs(os.path.dirname(sess.final), exist_ok=True)
            os.makedirs(os.path.dirname(sess.spool), exist_ok=True)
            self.sess, self.file = sess, sess.final
            self.on, self.reason, self.t0, self.stop_at = True, reason, time.time(), 0.0
            self.hold_obj.hold += 1
        threading.Thread(target=self._run, args=(sess,), name="rec-" + self.key, daemon=True).start()
        self.log("info", "%s 비전 녹화 %s (%s)" % (NAMES[self.key], "이어서 시작" if resume else "시작", ("자동 · " + self.why) if reason == "auto" and self.why else "자동" if reason == "auto" else "수동"))
        return True

    def stop(self):
        with self.lock:
            was = self.on
            self.on = False
            if self.sess and not self.sess.end:
                self.sess.end = time.time()
        return was

    def _run(self, me):
        auto, t0, err, n = self.reason == "auto", self.t0, "", 0
        # ts = 지금 저장하는 장면의 시각. 자동은 PRE_S 초 전부터 시작해 메모리 화면으로 금방 따라잡는다.
        ts = first = max(t0 - (PRE_S if auto else 0.0), me.last + 1.0 / FPS if me.last else 0.0)
        final = me.final
        try:
            with open(me.spool, "ab") as f:
                if me.last:                     # 꺼질 때 반쯤 쓴 장면은 잘라 내고 이어 씀
                    f.truncate(sum(SPOOL.size + len(j) for _, j in _spool_read(me.spool)))

                def put(img, note):
                    h = img.shape[0]
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) + "  " + self.key.upper() + ("  " + note if note else "")
                    _label(img, stamp, 8, h, 0.55)
                    j = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes()
                    f.write(SPOOL.pack(ts, len(j)) + j)
                    return j

                while not me.end or ts < me.end:
                    lim = MAX_AUTO_S if auto else MAX_MANUAL_S
                    if time.time() - t0 > lim:
                        err = "최대 %d분이라 멈춤" % (lim // 60)
                        self.limit_hit = True
                        break
                    extra = self.insert_fn(ts)              # 판정 사진: 시계는 그대로 두고 끼워 넣음
                    if extra is not None:
                        j = put(extra, "판정 사진")
                        for _ in range(int(JUDGE_HOLD_S * FPS) - 1):
                            f.write(SPOOL.pack(ts, len(j)) + j)
                        n += int(JUDGE_HOLD_S * FPS)
                    img, note = self.frame_fn(ts, first - 1.0 if n == 0 else 0.0)   # 첫 장면으로 옛날 화면은 안 씀
                    if img is not None:
                        put(img, note)
                        f.flush()
                        n += 1
                    ts += 1.0 / FPS
                    while time.time() < ts + self.delay and not me.end:
                        time.sleep(max(0.0, min(0.1, ts + self.delay - time.time())))
                    if time.time() - ts > BUF_S - 2.0:      # 메모리에 남은 것보다 더 밀리면 시계 다시 맞춤
                        ts = time.time() - self.delay
        except Exception as e:  # noqa: BLE001
            err = str(e)
        finally:
            with self.lock:
                if self.sess is me:
                    self.on = False
                    me.end = me.end or time.time()
                self.hold_obj.hold = max(0, self.hold_obj.hold - 1)
            total = 0
            try:
                final, total, e2 = _finish(me.spool, final)
                err = err or e2 or ("" if total else "카메라 화면이 없어 저장 안 함")
            except Exception as e:  # noqa: BLE001
                err = err or "저장 마무리 실패: %s" % e
            if total:
                self.last_file = final
            self.err = err
            self.log("warn" if err else "info", "%s 비전 녹화 끝 %d초%s%s" % (
                NAMES[self.key], total / FPS, (" · %s (%.1fMB)" % (os.path.basename(final), os.path.getsize(final) / 1048576.0)) if os.path.isfile(final) else "", (" · " + err) if err else ""))
            try:
                _dir_size_trim(self.root)
            except Exception:  # noqa: BLE001
                pass

    def status(self):
        return {"recording": self.on, "reason": self.reason if self.on else "",
                "elapsed_s": round(time.time() - self.t0, 1) if self.on else 0,
                "file": os.path.basename(self.file) if self.on else "",
                "last": os.path.relpath(self.last_file, self.root).replace("\\", "/") if self.last_file else "",
                "error": self.err, "can_record": cv2 is not None}


def _int(v):
    try:
        return int(float(v or 0))
    except (TypeError, ValueError):
        return 0


class VisionRec:
    def __init__(self, root, st3_base_fn, st3_state_fn, st2_state_fn, vision_url, log=None):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.log = log or (lambda *a: None)
        self.st3_state_fn, self.st2_state_fn = st3_state_fn, st2_state_fn
        self.st3 = St3Live(st3_base_fn)
        self.st2 = St2Live(vision_url)
        self.studio = {}
        self.cfg_file = os.path.join(root, "rec_settings.json")
        try:
            self.cfg = json.load(open(self.cfg_file, encoding="utf-8"))
        except (OSError, ValueError):
            self.cfg = {"st2": {"auto": True}, "st3": {"auto": True}}
        self.rec = {"st3": Recorder("st3", root, self._st3_frame, self.st3, self.log, ST3_DELAY_S, self._st3_photo),
                    "st2": Recorder("st2", root, self._st2_frame, self.st2, self.log)}
        self.insp = {"st2": False, "st3": False}
        self.skip_auto = {"st2": False, "st3": False}   # 자동 녹화를 사람이 멈추면 그 구간 끝날 때까지 다시 안 켬
        self.busy3 = False
        self.st3_v, self.shot, self.shot_t = _Buf(), None, 0.0   # ST3 판정 글자 기록, 마지막 촬영과 본 시각
        self.t_up, self.t100, self.busy_t, self.photo = time.time(), 0.0, 0.0, None     # photo = (끼울 시각, 그림)
        self.sc = {"st2": (None, time.time()), "st3": (None, time.time())}   # (단계, 바뀐 시각)
        self.armed = {"st2": True, "st3": True}         # 새 탱크를 거쳤나 (구간 자동 녹화를 켜도 되나)
        self.stalled = {"st2": False, "st3": False}
        self.why = {"st2": "", "st3": ""}
        self.win = {"st2": False, "st3": False}         # 자동 녹화 구간
        self.win_off_t = {"st2": 0.0, "st3": 0.0}
        self.warm = {"st2": False, "st3": False}        # 화면을 메모리에 미리 받아 두는 중
        threading.Thread(target=self._watch, name="rec-watch", daemon=True).start()
        if cv2 is not None:
            threading.Thread(target=self._convert_old, name="rec-convert", daemon=True).start()

    def _convert_old(self):
        """서버를 켤 때 한 번: 압축 전에 꺼져 남은 파일 마무리 + 예전 WebM → 작은 MP4 (원본은 휴지통)"""
        time.sleep(20)
        wd = os.path.join(self.root, WORK)
        idle = lambda: not any(r.on for r in self.rec.values())  # noqa: E731
        t0 = time.time()
        for f in sorted(os.listdir(wd)) if os.path.isdir(wd) else []:
            p = os.path.join(wd, f)
            if f.endswith(".spool"):                    # 찍다가 서버가 꺼진 녹화: 지금 이어 찍는 것이 아니면 거기까지를 영상으로
                k, dst = _spool_final(self.root, p)
                if k and not (self.rec[k].sess and self.rec[k].sess.spool == p):
                    try:
                        dst, cnt, _ = _finish(p, dst)
                        self.log("info", "%s 서버가 꺼져 끊긴 녹화 %d초를 저장함 · %s" % (NAMES[k], cnt / FPS, os.path.basename(dst)))
                    except Exception as e:  # noqa: BLE001
                        self.log("warn", "끊긴 녹화 마무리 실패 %s: %s" % (f, e))
                continue
            m = re.match(r"(st[23])__(\d{8})__(.+\.mp4)$", f)
            try:
                if os.path.getmtime(p) > t0 - 30:       # 이번에 켠 뒤 만든 것
                    continue
                if not m or not _count(p):              # 녹화 도중 꺼져서 못 여는 파일
                    os.remove(p)
                elif _shrink(p, os.path.join(self.root, *m.groups()).replace("_auto.", "_자동.").replace("_manual.", "_수동.")):
                    os.remove(p)
            except OSError:
                pass
        n = a = b = 0
        for k in ("st2", "st3"):
            for it in self.listing(k):
                if not it["path"].endswith(".webm"):
                    continue
                while not idle():
                    time.sleep(5)
                src = os.path.join(self.root, *it["path"].split("/"))
                dst, tmp = src[:-5] + ".mp4", os.path.join(wd, "convert_%s.mp4" % k)
                try:
                    st = os.stat(src)
                    os.makedirs(wd, exist_ok=True)
                    c, w = cv2.VideoCapture(src), None
                    while True:
                        ok, img = c.read()
                        if not ok:
                            break
                        w = w or _writer(tmp, (img.shape[1], img.shape[0]))
                        if w is None:
                            return
                        w.write(img)
                        time.sleep(0.005)               # 다른 일에 양보
                    c.release()
                    if w is None:
                        continue
                    w.release()
                    if abs(_count(tmp) - _count(src)) <= 1 and _shrink(tmp, dst):
                        os.utime(dst, (st.st_atime, st.st_mtime))
                        if self.delete([it["path"]], quiet=True)[0]:
                            n, a, b = n + 1, a + st.st_size, b + os.path.getsize(dst)
                    os.remove(tmp)
                except Exception as e:  # noqa: BLE001
                    self.log("warn", "예전 녹화 줄이기 실패 %s: %s" % (it["path"], e))
        if n:
            self.log("info", "예전 녹화 %d개를 MP4 로 줄임: %.0fMB → %.0fMB (원본은 휴지통 %d일)" % (n, a / 1048576.0, b / 1048576.0, TRASH_DAYS))

    # 화면 만들기 -------------------------------------------------
    def _st3_frame(self, ts, oldest=0.0):
        e = self.st3.buf.at(ts)
        if e is None or e[0] < oldest or cv2 is None:
            return None, ""
        img = cv2.imdecode(np.frombuffer(e[1], np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None, ""
        if img.shape[1] > 960:
            img = cv2.resize(img, (960, int(img.shape[0] * 960 / img.shape[1])), interpolation=cv2.INTER_AREA)
        return self._st3_mark(img, ts, e[0])

    def _st3_mark(self, img, ts, seen):
        try:
            _st3_marks(img)
        except Exception:  # noqa: BLE001  표식을 못 그려도 화면은 저장
            pass
        _banner(img, self.st3_v.at(ts) and self.st3_v.at(ts)[1], 10, 8, 1.5)
        gap = ts - seen                 # 촬영·판정 중엔 Gateway 가 화면을 안 보내 마지막 장면이 이어짐
        v = self.st3_v.at(ts)
        note = "촬영·판정 중" if gap > 0.6 and v and v[1] and v[1][0] == "판정 중" else ("화면 멈춤" if gap > 2.0 else "")
        return img, note

    def _st3_photo(self, ts):
        """판정 사진을 끼울 때가 됐으면 결과를 적은 그림 한 번, 아니면 None"""
        p = self.photo
        if p is None or ts < p[0]:
            return None
        self.photo = None
        return p[1] if ts - p[0] < 10 else None

    def _judged(self, last, v):
        """새 판정이 나옴 → 화면이 다시 나온 때부터 결과를 띄우고, 그 앞에 판정 사진을 끼움"""
        now = time.time()
        at = self.st3.gap_end if self.busy_t and self.busy_t < self.st3.gap_end <= now else now
        at = max(at, now - ST3_DELAY_S + 0.3)       # 이미 저장한 앞으로는 못 감
        self.st3_v.add(at, v)
        if not self.rec["st3"].on or cv2 is None:
            return
        try:
            with urllib.request.urlopen("%s/api/vision/last.jpg?n=%s" % ((self.st3.base_fn() or "").rstrip("/"), _int(last.get("shot"))), timeout=2.0) as r:
                img = cv2.imdecode(np.frombuffer(r.read(), np.uint8), cv2.IMREAD_COLOR)
            img = cv2.resize(img, (960, int(img.shape[0] * 960 / img.shape[1])), interpolation=cv2.INTER_AREA)
            try:
                _st3_marks(img)
            except Exception:  # noqa: BLE001
                pass
            _banner(img, v, 10, 8, 1.5)
            self.photo = (at, img)
        except Exception as e:  # noqa: BLE001  사진이 없으면 결과 글자만
            self.log("warn", "ST3 판정 사진을 못 받음: %s" % e)

    def _st2_frame(self, ts, oldest=0.0):
        e = self.st2.buf.at(ts)
        if e is None or e[0] < oldest or cv2 is None:
            return None, ""
        a = cv2.imdecode(np.frombuffer(e[1][0], np.uint8), cv2.IMREAD_COLOR)
        if a is None:
            return None, ""
        h = 450
        a = cv2.resize(a, (int(a.shape[1] * h / a.shape[0]), h))
        b = cv2.imdecode(np.frombuffer(e[1][1], np.uint8), cv2.IMREAD_COLOR) if e[1][1] else None
        ov = e[1][2]
        if ov:
            age = ts - ov["t_judge"]
            fresh = -1.0 <= age < ST2_VERDICT_S
            _draw_boxes(a, ov["boxes"][0], fresh, False)
            last, v = ov.get("last") or {}, None
            if fresh:
                t = str(last.get("text") or "")
                v = ("판정 " + t, GREEN if t == "PASS" else RED if t.startswith("NG") else AMBER, [str(last.get("msg") or "").split(" · ")[0]])
            elif ov.get("judging") or any((c or {}).get("state", "IDLE") not in ("IDLE", "OFF", "", None) for c in (ov.get("check") or {}).values()):
                v = ("판정 중", AMBER, [])
            _banner(a, v, 8, 6, 1.3)
        # 작업 자리 화면이 아직 없어도 자리는 비워 둠 (첫 장면 크기로 영상 크기가 정해져 찌그러지지 않게)
        b = np.zeros_like(a) if b is None else cv2.resize(b, (int(b.shape[1] * h / b.shape[0]), h))
        if ov and e[1][1]:
            found, g = -1.0 <= ts - ov["t_guide"] < GUIDE_SHOW_S, ov.get("guide")
            _draw_boxes(b, ov["boxes"][1], False, found, plain=False)
            if g and found:
                for s in g["segs"]:
                    p = [(int(x * b.shape[1]), int(y * b.shape[0])) for x, y in s["pts"]]
                    _poly(b, p, _bgr(s["col"]), 2)
                    for q in p:
                        cv2.circle(b, q, 4, _bgr(s["col"]), -1, cv2.LINE_AA)
                y = 6
                for t in g["lines"]:
                    y += _label(b, t, 6, y, 0.5, (255, 255, 255) if g["ok"] else (80, 80, 255)) + 1
        a = cv2.hconcat([a, b])
        if a.shape[1] % 2:
            a = a[:, :-1]
        return a, "화면 멈춤" if ts - e[0] > 2.0 else ""

    # 검사 중 판단 -------------------------------------------------
    def _st3_inspecting(self):
        d = self.st3_state_fn() or {}
        m, i, v = d.get("main") or {}, d.get("inspect") or {}, d.get("vision") or {}
        self.busy3 = bool(v.get("busy"))
        return bool(m.get("req_inspect") or i.get("requested") or i.get("checking") or v.get("busy"))

    def _st3_verdict(self):
        new = False
        """지금 ST3 영상에 띄울 판정 (글자, 색, 작은 줄) 또는 None"""
        d = self.st3_state_fn() or {}
        m, i, v = d.get("main") or {}, d.get("inspect") or {}, d.get("vision") or {}
        last = v.get("last") or {}
        key = (last.get("shot"), last.get("at"))
        if d and key != self.shot:
            now_cycle = _int(m.get("step")) in (80, 90, 100) and _age(last.get("at")) % 86390 < RESUME_S   # 서버가 꺼진 사이 나온 이번 판정
            new = bool(last) and (self.shot is not None or now_cycle)       # 서버 켤 때 있던 옛 판정은 안 씀
            self.shot_t = time.time() if new else 0.0
            self.shot = key
        if v.get("busy"):
            self.busy_t = self.busy_t or time.time()
            return ("판정 중", AMBER, [])
        step = _int(m.get("step"))
        names = {"pass": ("합격", GREEN), "ng": ("불량", RED), "err": ("오류", AMBER)}
        if last and time.time() - self.shot_t < ST3_VERDICT_S and step not in (40, 50, 60):
            det = last.get("details") or {}
            t, col = names.get(last.get("result"), (str(last.get("text") or "-"), AMBER))
            if det.get("verdict") == "재검사":
                t = "재검사"
            lines = [str(x) for x in last.get("reasons") or []][:2]
            lines += ["%s QR %s" % (n, det[k]) for n, k in (("차체", "body_qr"), ("포탑", "top_qr")) if det.get(k)]
            if new:
                self._judged(last, ("판정 " + t, col, lines))
                self.busy_t = 0.0
            return ("판정 " + t, col, lines)
        r = i.get("answer") or ({1: "pass", 2: "ng"}.get(m.get("result")) if step in (80, 90, 100) else None)   # 사람이 누른 판정
        return ("판정 " + names[r][0], names[r][1], []) if r in names else None

    def _st2_inspecting(self):
        vals = self.st2_state_fn() or {}
        try:
            d1060 = int(float(vals.get("D1060") or 0))
        except (TypeError, ValueError):
            d1060 = 0
        try:
            with urllib.request.urlopen(self.st2.url + "/vision/state.json", timeout=1.0) as r:
                self.studio = json.loads(r.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            self.studio = {}
        busy = bool(self.studio.get("judging")) or any(
            (c or {}).get("state", "IDLE") not in ("IDLE", "OFF", "", None) for c in (self.studio.get("check") or {}).values())
        return d1060 != 0 or busy

    def _step_windows(self):
        """{역: (자동 녹화 구간인가, 화면을 미리 받아 둘까)} 공정 단계로"""
        m = (self.st3_state_fn() or {}).get("main") or {}
        s3 = _int(m.get("step"))
        moved = m.get("ok") and not m.get("plate_at_home") and not m.get("plate_at_inspect")   # 수동으로 판을 옮기는 중
        s2 = _int((self.st2_state_fn() or {}).get("D200"))
        self.t100 = (self.t100 or time.time()) if s3 == 100 else 0.0
        w3 = s3 in ST3_WIN and not (self.t100 and time.time() - self.t100 > ST3_SORT_S)
        return {"st3": (w3, s3 in ST3_BUF or bool(moved)),
                "st2": (s2 in ST2_WIN, 5 <= s2 < 30)}

    def _stall(self, k, step, on):
        """멈춰 있나 (단계·정지 신호). 단계 바뀜을 기록하고 새 탱크·다시 움직임이면 armed"""
        now, (old, t) = time.time(), self.sc[k]
        if k == "st3":
            m = (self.st3_state_fn() or {}).get("main") or {}
            d = self.st3_state_fn() or {}
            stop, extra = bool(m.get("hold") or d.get("estop")), "hold=%d estop=%d busy=%d" % (bool(m.get("hold")), bool(d.get("estop")), self.busy3)
            new_tank, keep = step < 60, False
        else:
            v = self.st2_state_fn() or {}
            stop = bool(v.get("M3003") or _int(v.get("D212")))
            extra = "M3003=%d D212=%d D1060=%d studio=%s" % (bool(v.get("M3003")), _int(v.get("D212")), _int(v.get("D1060")),
                    ",".join("%s:%s" % (i, (c or {}).get("state")) for i, c in (self.studio.get("check") or {}).items()) + (" 판정중" if self.studio.get("judging") else ""))
            new_tank, keep = step < 11, step == 21
        if step != old:
            if self.stalled[k] and old is not None:
                self.armed[k] = True                    # 멈췄다가 다시 움직임 → 이어서 찍음
            self.sc[k] = (step, now)
            t = now
            try:
                d = os.path.join(self.root, WORK)
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, "steps_%s.log" % time.strftime("%Y%m%d")), "a", encoding="utf-8") as f:
                    f.write("%s %s 단계 %s → %s · 검사신호=%d %s\n" % (time.strftime("%H:%M:%S"), k, old, step, on, extra))
            except OSError:
                pass
        if new_tank:
            self.armed[k] = True
        self.stalled[k] = stop or (not on and not keep and now - t > STALL_S)
        return self.stalled[k]

    def _watch(self):
        while True:
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                self.log("warn", "비전 녹화 감시 오류: %s" % e)
                time.sleep(5)
            time.sleep(0.5)

    def _tick(self):
        steps = self._step_windows()
        self.st3_v.add(time.time(), self._st3_verdict())
        for k, fn in (("st3", self._st3_inspecting), ("st2", self._st2_inspecting)):
            try:
                on = fn()
            except Exception:  # noqa: BLE001
                on = False
            self.insp[k] = on           # 검사 중 (.43 지금 화면이 저절로 뜨는 신호)
            now, r, live = time.time(), self.rec[k], self.st3 if k == "st3" else self.st2
            step = _int(((self.st3_state_fn() or {}).get("main") or {}).get("step")) if k == "st3" else _int((self.st2_state_fn() or {}).get("D200"))
            stalled = self._stall(k, step, on)
            sw = steps[k][0] and not stalled and (self.armed[k] or self.win[k])
            win, warm = on or sw, on or steps[k][1]
            auto = bool(self.cfg.get(k, {}).get("auto"))
            if win and not self.win[k]:
                self.why[k] = ("검사 신호" if on else "단계 %d" % step)
            if self.win[k] and not win:
                self.win_off_t[k] = now
                self.skip_auto[k] = r.limit_hit = False
                self.armed[k] = False                   # 같은 탱크로 구간에 다시 들어와도 안 찍음 (새 탱크·다시 움직임에서 풀림)
            self.win[k] = win
            self.warm[k] = warm and auto
            if on or self.warm[k]:
                live.want(3.0)
            if win:
                if auto and not r.on and not self.skip_auto[k] and not r.limit_hit:
                    r.why = self.why[k]
                    r.start("auto", r.leftover() if now - self.t_up < 20 else None)
            elif r.on and r.reason == "auto" and now - self.win_off_t[k] > AUTO_TAIL_S:
                r.stop()

    # 바깥에서 부르는 것 -------------------------------------------------
    def state(self):
        out = {}
        for k in ("st2", "st3"):
            s = self.rec[k].status()
            s.update(inspecting=self.insp[k], auto=bool(self.cfg.get(k, {}).get("auto")), name=NAMES[k])
            out[k] = s
        out["st3"].update(busy=self.busy3, live_err=self.st3.err, live_age_s=round(time.time() - self.st3.t, 1) if self.st3.t else None)
        out["st2"].update(live_err=self.st2.err)
        return out

    def command(self, key, what, body):
        if key not in self.rec:
            return False, "역 이름 틀림"
        r = self.rec[key]
        if what == "start":
            if cv2 is None:
                return False, r.err
            if r.on:
                return True, "이미 녹화 중"
            (self.st3 if key == "st3" else self.st2).want(5.0)
            r.start("manual")
            return True, "녹화 시작"
        if what == "stop":
            if r.on and r.reason == "auto":
                self.skip_auto[key] = True
            return True, "녹화 정지" if r.stop() else "녹화 중 아님"
        if what == "auto":
            on = bool(body.get("on"))
            self.cfg.setdefault(key, {})["auto"] = on
            try:
                with open(self.cfg_file, "w", encoding="utf-8") as fh:
                    json.dump(self.cfg, fh, ensure_ascii=False, indent=1)
            except OSError:
                pass
            if not on and r.on and r.reason == "auto":
                r.stop()
            self.log("info", "%s 자동 녹화 %s" % (NAMES[key], "켬" if on else "끔"))
            return True, "자동 녹화 " + ("켬" if on else "끔")
        return False, "모르는 명령"

    def listing(self, key):
        out = []
        base = os.path.join(self.root, key)
        if not os.path.isdir(base):
            return out
        cur = os.path.abspath(self.rec[key].file) if self.rec[key].on else ""
        for day in sorted(os.listdir(base), reverse=True):
            d = os.path.join(base, day)
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d), reverse=True):
                if not f.endswith(EXT):
                    continue
                p = os.path.join(d, f)
                if os.path.abspath(p) == cur:
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out.append({"path": "%s/%s/%s" % (key, day, f), "day": day, "time": "%s:%s:%s" % (f[0:2], f[2:4], f[4:6]),
                            "auto": "_자동" in f, "mb": round(st.st_size / 1048576.0, 1)})
            if len(out) > 400:
                break
        return out

    def delete(self, paths, quiet=False):
        """녹화를 휴지통 폴더로 옮김. (지운 것 [{path, trash}], 못 지운 것 [{path, msg}])"""
        done, bad = [], []
        os.makedirs(os.path.join(self.root, TRASH), exist_ok=True)
        for rel in paths[:500]:
            rel = str(rel)
            m = re.match(r"(st[23])/(\d{8})/([^/\\]+\.(?:webm|mp4))$", rel)
            src = os.path.join(self.root, *m.groups()) if m else ""
            if not m or not os.path.isfile(src):
                bad.append({"path": rel, "msg": "파일이 없음"})
                continue
            r = self.rec[m.group(1)]
            if r.on and os.path.abspath(r.file) == os.path.abspath(src):
                bad.append({"path": rel, "msg": "지금 녹화 중"})
                continue
            name = "%d__%s__%s__%s" % ((int(time.time()),) + m.groups())
            try:
                os.replace(src, os.path.join(self.root, TRASH, name))
                done.append({"path": rel, "trash": name})
            except OSError as e:
                bad.append({"path": rel, "msg": "다른 곳에서 재생·사용 중" if isinstance(e, PermissionError) else str(e)})
        if done and not quiet:
            self.log("info", "비전 녹화 %d개 삭제 (휴지통, %d일 보관): %s" % (len(done), TRASH_DAYS, ", ".join(x["path"] for x in done[:5])))
        return done, bad

    def trash(self, key):
        """휴지통 목록 (최근에 지운 것부터). MP4 로 바꾸고 남은 WebM 원본은 뺌"""
        d = os.path.join(self.root, TRASH)
        rows = []
        for f in os.listdir(d) if os.path.isdir(d) else []:
            m = re.match(r"(\d{10})__(st[23])__(\d{8})__([^/\\]+)\.(webm|mp4)$", f)
            if m and m.group(2) == key:
                rows.append((f,) + m.groups())
        mp4 = {(r[3], r[4]) for r in rows if r[5] == "mp4"}
        out = []
        for f, t, _, day, stem, ext in sorted(rows, reverse=True):
            if ext == "webm" and ((day, stem) in mp4 or os.path.isfile(os.path.join(self.root, key, day, stem + ".mp4"))):
                continue
            try:
                mb = round(os.path.getsize(os.path.join(d, f)) / 1048576.0, 1)
            except OSError:
                continue
            out.append({"path": TRASH + "/" + f, "trash": f, "day": day, "time": "%s:%s:%s" % (stem[0:2], stem[2:4], stem[4:6]), "auto": "_자동" in f,
                        "mb": mb, "deleted": time.strftime("%m-%d %H:%M", time.localtime(int(t))),
                        "left_days": max(0, int(TRASH_DAYS - (time.time() - int(t)) / 86400.0 + 0.999))})
        return out

    def restore(self, names):
        """휴지통 → 원래 자리"""
        n = 0
        for name in names[:500]:
            m = re.match(r"\d{10}__(st[23])__(\d{8})__([^/\\]+\.(?:webm|mp4))$", str(name))
            if not m:
                continue
            dst = os.path.join(self.root, *m.groups())
            try:
                if os.path.exists(dst):
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(os.path.join(self.root, TRASH, str(name)), dst)
                n += 1
            except OSError:
                pass
        if n:
            self.log("info", "비전 녹화 %d개 되살림" % n)
        return n

    def file_path(self, rel):
        rel = urllib.parse.unquote(rel).replace("\\", "/")
        p = os.path.normpath(os.path.join(self.root, rel))
        if p.endswith(".webm") and not os.path.isfile(p) and os.path.isfile(p[:-5] + ".mp4"):
            p = p[:-5] + ".mp4"             # MP4 로 바꾸기 전에 공유한 링크
        if not p.startswith(os.path.normpath(self.root) + os.sep) or not p.endswith(EXT) or not os.path.isfile(p):
            return None
        return p
