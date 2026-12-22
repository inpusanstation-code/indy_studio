"""
프로그램 실행기
---------------
1) 실행 전 전체 명령을 '현재 자세부터 순서대로' 시뮬레이션하며 사전검증
   → 하나라도 무리한 동작이 있으면 아예 시작하지 않음
2) 실행 중에도 각 이동 직전에 실제 현재 자세 기준으로 다시 검증 (robot.movej/movel)
3) 이상 상태(충돌/위반) 발생 시 자동 Recover 하지 않고 정지 → 사람이 확인 후 HOME/Recover
"""
from __future__ import annotations

import threading
import time
from typing import Callable, List, Optional

from program.commands import describe, normalize_all
from . import io_control
from .log import LOG
from .robot import NEED_RECOVER, OP_NAMES, RobotController


def resolve_ik(robot: RobotController, cmds: List[dict]) -> List[dict]:
    """movej 의 ik_tpos(작업좌표 목표)를 IK 로 관절값으로 바꾼다. 시작값 = 교시 자세(jpos) → 같은 팔 자세 유지.
    로봇 미연결(기구학 없음)이거나 해가 없으면 ValueError"""
    if not any(c.get("type") == "movej" and c.get("ik_tpos") for c in cmds):
        return cmds
    kin = getattr(robot.validator, "kin", None) if robot.connected else None
    if kin is None:
        raise ValueError("'관절 이동 + 위로' 단계는 로봇에 연결해야 계산됩니다 (IK)")
    out = []
    cur = robot.current_q()
    for i, c in enumerate(cmds):
        if c.get("type") == "movej" and c.get("ik_tpos"):
            seeds = [c["jpos"], cur, list(robot.cfg.home_jpos)]
            if c.get("ik_dir"):                      # 툴 방향 진입
                h, hmin = c.get("ik_h", 0.0), c.get("ik_min_h", c.get("ik_h", 0.0))
                q, s = ik_search_dir(kin, c["ik_tpos"], seeds, c["ik_dir"], max(0.0, h - hmin))
                if q is None:
                    raise ValueError(f"{i + 1}번 {c.get('label') or ''}: 툴 방향 진입 {h:g}mm ~ {hmin:g}mm 까지 낮춰도 "
                                     f"IK 해 없음 (도달 불가) → 진입 높이를 낮추거나 교시점을 로봇 쪽으로")
                lab = c.get("label") or ""
                if s > 0.05:
                    lab = f"{lab} [툴 방향 진입 {h:.0f}→{h - s:.0f}mm 로 낮춤: 도달 불가]"
                    LOG.warn(robot.rid, f"{i + 1}번 {c.get('label') or ''}: 툴 방향 진입 {h:.0f}→{h - s:.0f}mm 로 낮춤")
                c = {k: v for k, v in c.items() if not k.startswith("ik_")}
                c["jpos"] = [round(x, 4) for x in q]
                c["label"] = lab
                cur = c["jpos"]
                out.append(c)
                continue
            q, z = ik_search(kin, c["ik_tpos"], seeds, c.get("ik_min_z"))
            if q is None:
                lo = f" ~ Z{c['ik_min_z']:.0f} 까지 낮춰도" if c.get("ik_min_z") is not None else ""
                raise ValueError(f"{i + 1}번 {c.get('label') or ''}: 관절 이동 목표 {[round(x, 1) for x in c['ik_tpos'][:3]]}{lo} "
                                 f"IK 해 없음 (도달 불가) → 진입 높이를 낮추거나 교시점을 로봇 쪽으로")
            lab = c.get("label") or ""
            if abs(z - c["ik_tpos"][2]) > 0.05:      # 진입 높이를 낮춰서 풀림 → 화면·로그에 실제 높이
                ref = c.get("ik_ref_z")
                h = f"{c['ik_tpos'][2] - ref:.0f}→{z - ref:.0f}mm" if ref is not None else f"Z{c['ik_tpos'][2]:.0f}→{z:.0f}"
                lab = f"{lab} [진입 높이 {h} 로 낮춤: 위쪽 도달 불가]"
                LOG.warn(robot.rid, f"{i + 1}번 {c.get('label') or ''}: 진입 높이 {h} 로 낮춤 (원래 높이는 도달 불가)")
            c = {k: v for k, v in c.items() if not k.startswith("ik_")}
            c["jpos"] = [round(x, 4) for x in q]
            c["label"] = lab
            cur = c["jpos"]
        elif c.get("type") == "movej":
            cur = c["jpos"]
        elif c.get("type") == "home":
            cur = list(robot.cfg.home_jpos)
        elif c.get("type") == "via":
            vp = robot.via_plan(c.get("dir", "in"), cur, c.get("near"), c.get("set", "@home"))
            if vp:
                cur = vp[-1]
        out.append(c)
    return out


def unwrap_joints(robot: RobotController, cmds: List[dict]) -> List[dict]:
    """관절 이동 최소 회전: movej 목표의 각 관절을 ±360° 같은 자세 가운데 관절 한계(여유 포함) 안에서
    바로 앞 자세에 가장 가까운 값으로 바꾼다 (예: J6 160° ↔ -200° 는 툴 자세가 같음).
    앞 자세 = 시작 때 현재 자세 → 명령을 따라가며 갱신 (movel 끝 자세는 IK 로 추정, HOME = HOME 관절값)"""
    v = robot.validator
    c0 = v.cfg
    try:
        lo = [float(c0.joint_lower[i]) + float(c0.joint_margin_deg) for i in range(6)]
        hi = [float(c0.joint_upper[i]) - float(c0.joint_margin_deg) for i in range(6)]
    except Exception:
        return cmds
    kin = v.kin if robot.connected else None
    cur = robot.current_q() if robot.connected else None
    out = []
    for i, c in enumerate(cmds):
        t = c.get("type")
        if t == "movej" and c.get("jpos") and not c.get("ik_tpos"):
            q = [float(x) for x in c["jpos"]]
            if cur is not None:
                nq = []
                for j in range(6):
                    best = q[j]
                    for k in (-2, -1, 0, 1, 2):
                        x = q[j] + 360.0 * k
                        if lo[j] - 1e-6 <= x <= hi[j] + 1e-6 and (
                                not (lo[j] - 1e-6 <= best <= hi[j] + 1e-6) or abs(x - cur[j]) < abs(best - cur[j]) - 1e-6):
                            best = x
                    nq.append(best)
                if any(abs(nq[j] - q[j]) > 1e-6 for j in range(6)):
                    js = ", ".join(f"J{j + 1} {q[j]:.1f}→{nq[j]:.1f}" for j in range(6) if abs(nq[j] - q[j]) > 1e-6)
                    lab = c.get("label") or ""
                    LOG.info(robot.rid, f"{i + 1}번 {lab}: 같은 자세로 덜 도는 쪽 선택 ({js}°)")
                    c = dict(c, jpos=[round(x, 4) for x in nq], label=f"{lab} [최소 회전 {js}]")
                    q = nq
            cur = q
        elif t == "movel" and c.get("tpos"):
            if kin is not None and cur is not None:
                e = kin.ik(c["tpos"], cur)
                cur = e if e is not None else None
            else:
                cur = None
        elif t == "home":
            cur = list(robot.cfg.home_jpos)
        elif t == "via":
            try:
                vp = robot.via_plan(c.get("dir", "in"), cur, c.get("near"), c.get("set", "@home"))
                cur = list(vp[-1]) if vp else cur
            except Exception:
                cur = None
        out.append(c)
    return out


def ik_search(kin, tpos, seeds, min_z=None, step=10.0):
    """IK: 목표 높이에서 안 풀리면 시작값(교시 관절값·현재 자세·HOME)을 바꿔 보고,
    그래도 안 되면 min_z 까지 step mm 씩 낮춰 본다. → (관절값, 실제 Z) / (None, None)"""
    z0 = float(tpos[2])
    zs = [z0]
    if min_z is not None and min_z < z0:
        z = z0 - step
        while z > min_z + 1e-6:
            zs.append(z)
            z -= step
        zs.append(float(min_z))
    for z in zs:
        t = list(tpos)
        t[2] = z
        for s in seeds:
            if not s:
                continue
            q = kin.ik(t, s)
            if q is not None:
                return q, z
    return None, None


def ik_search_dir(kin, tpos, seeds, d, back, step=10.0):
    """ik_search 의 방향 버전: 목표에서 d(단위벡터) 반대쪽으로 step mm 씩, 최대 back mm 까지 당겨 본다.
    → (관절값, 당긴 거리) / (None, None)"""
    ss = [0.0]
    s = step
    while s < back - 1e-6:
        ss.append(s)
        s += step
    if back > 1e-6:
        ss.append(float(back))
    for s in ss:
        t = [tpos[k] - s * d[k] for k in range(3)] + list(tpos[3:6])
        for sd in seeds:
            if not sd:
                continue
            q = kin.ik(t, sd)
            if q is not None:
                return q, s
    return None, None


def validate_program(robot: RobotController, cmds: List[dict], plc_ok: bool = True) -> dict:
    v = robot.validator
    q = robot.current_q() if robot.connected else None
    items, n_err, n_warn = [], 0, 0
    for i, c in enumerate(cmds):
        t = c["type"]
        chk = None
        if t == "movej":
            chk = v.check_movej(q, c["jpos"], c.get("vel"), c.get("acc"))
        elif t == "home":
            for via in robot.home_via_plan(q):         # 경유점도 같은 기준으로 검사
                chk = v.check_movej(q, via, robot.cfg.home_via_vel, robot.cfg.home_via_acc)
                if not chk.ok:
                    break
                q = chk.end_q if chk.end_q is not None else via
            else:
                chk = v.check_movej(q, robot.cfg.home_jpos, robot.cfg.home_vel, robot.cfg.home_acc)
        elif t == "via":
            if robot.via_list(c.get("set", "@home")) is None:
                from .safety import Check
                chk = Check()
                vs = c.get("set", "@home")
                chk.err("HOME 경유점이 없습니다 (안전 설정 → HOME 경유점에서 교시)" if vs in ("", "@home") else
                        f"경유점 '{vs}' 이(가) 없습니다 (안전 설정 → 이름 붙인 경유점)")
            else:
                from .safety import Check
                chk = Check()
                vv, va = robot.via_speed(c.get("set", "@home"))
                for via in robot.via_plan(c.get("dir", "in"), q, c.get("near"), c.get("set", "@home")):
                    chk = v.check_movej(q, via, vv, va)
                    if not chk.ok:
                        break
                    q = chk.end_q if chk.end_q is not None else via
        elif t == "movel":
            chk = v.check_movel(q, c["tpos"], c.get("vel"), c.get("acc"))
        if chk is not None:
            if chk.ok:
                q = chk.end_q if chk.end_q is not None else q
            items.append({"i": i, "ok": chk.ok, "errors": chk.errors, "warnings": chk.warnings})
            n_err += 0 if chk.ok else 1
            n_warn += len(chk.warnings)
            if not chk.ok:
                q = None  # 이후 명령은 시작자세 불명 → IK 연쇄검사 불가 (오류 수정 후 재검증)
        else:
            w = []
            if t in ("plc_write", "wait_plc") and not plc_ok:
                w.append("PLC 미연결")
            items.append({"i": i, "ok": True, "errors": [], "warnings": w})
            n_warn += len(w)
    return {"ok": n_err == 0, "errors": n_err, "warnings": n_warn, "items": items,
            "connected": robot.connected}


RELEASE_WAIT_S = 0.5      # 12/22 보정해서 넣은 뒤 흡착을 끄고 올라가기까지 (그 밖의 흡착은 tool.vacuum_delay 그대로)


class ProgramRunner:
    def __init__(self, robot: RobotController,
                 plc_write: Optional[Callable] = None,
                 plc_read: Optional[Callable] = None,
                 feedback: Optional[Callable] = None):
        self.robot = robot
        self.plc_write = plc_write
        self.plc_read = plc_read
        self.feedback = feedback or (lambda rid, state: None)
        self.guide = None                 # 놓는 위치 카메라 보정: fn(robot, abort) → {"dx","dy","dth"} (manager 가 넣음)
        self.insert_shot = None           # 12/17 보정해서 넣은 직후 작업 자리 카메라 사진 (넣기 성공 판정 학습용): fn(rid, point)
        self.release_shot = None          # 12/22 보정해서 넣은 뒤 흡착을 끈 다음 사진 (놓는 순간 틀어짐 확인용): fn(rid, point), 짧게 기다림
        self._placed = None               # 바로 앞 명령이 보정해서 넣은 직선이면 그 점 이름 (흡착 끌 때 더 기다림·사진)
        self.di_policy = None             # fn(label, state) → None(보통 대기) 또는 초(센서 무시: 그만큼만 기다리고 통과) (manager 가 넣음)
        self._goff = {}
        self._abort = threading.Event()
        self._pause = threading.Event()   # 일시정지 (PLC 정지 버튼 등): 움직임은 감속 정지, 풀리면 같은 명령부터 이어감
        self._thread: Optional[threading.Thread] = None
        self.state = {"running": False, "name": "", "index": -1, "total": 0, "loop": 0,
                      "msg": "", "error": ""}
        robot.add_abort_hook(self.stop)

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self, name: str, commands: List[dict], loop: bool = False, plc_ok: bool = True):
        r = self.robot
        if not r.connected:
            return False, "로봇 미연결"
        if self.running:
            return False, "이미 실행 중"
        if r.owner:
            return False, f"{r.owner} 동작 중"
        blk = r.motion_block_reason()
        if blk:
            return False, blk
        op = r.op_state()
        if op in NEED_RECOVER:
            return False, f"로봇 상태 {OP_NAMES.get(op, op)} - Recover/HOME 먼저 실행하세요"
        try:
            cmds = resolve_ik(r, normalize_all(commands))     # '관절 이동 + 위로' → IK 로 관절값
            cmds = unwrap_joints(r, cmds)                     # 관절 이동은 ±360° 중 덜 도는 쪽
        except ValueError as e:
            return False, str(e)
        if any(c.get("ik_tpos") for c in cmds):
            return False, "IK 변환 안 된 관절 이동 명령"
        if not cmds:
            return False, "명령이 없습니다"
        rep = validate_program(r, cmds, plc_ok)
        if not rep["ok"]:
            first = next(x for x in rep["items"] if not x["ok"])
            return False, (f"사전검증 실패 {rep['errors']}건 - {first['i']+1}번 "
                           f"[{describe(cmds[first['i']])}] {' / '.join(first['errors'])}")
        self._abort.clear()
        self._pause.clear()
        self.state = {"running": True, "name": name, "index": -1, "total": len(cmds),
                      "loop": 0, "msg": "시작", "error": "", "section": ""}
        r.owner = "program"
        self._thread = threading.Thread(target=self._run, args=(name, cmds, loop), daemon=True)
        self._thread.start()
        return True, f"실행 시작 ({len(cmds)}개 명령, 경고 {rep['warnings']}건)"

    def stop(self):
        self._abort.set()

    # 일시정지: 이동 중이면 감속 정지 → 풀리면 같은 목표로 다시 이동, 대기·DI 대기는 시간을 멈춤
    @property
    def paused(self):
        return self._pause.is_set()

    def pause(self):
        if self.running and not self._pause.is_set():
            self._pause.set()
            LOG.warn(self.robot.rid, "프로그램 일시정지")

    def resume(self):
        if self._pause.is_set():
            self._pause.clear()
            LOG.info(self.robot.rid, "프로그램 이어서 실행")

    def _hold(self):
        """일시정지가 풀릴 때까지 대기 (중단되면 _Stop). 멈춘 시간(초)을 돌려줌"""
        if not self._pause.is_set():
            return 0.0
        t0, msg = time.time(), self.state.get("msg", "")
        self.state["msg"] = "일시정지 - " + msg
        while self._pause.is_set():
            if self._abort.is_set():
                raise _Stop()
            time.sleep(0.05)
        self.state["msg"] = msg
        return time.time() - t0

    def _move(self, fn):
        """이동 명령: 일시정지로 끊기면 풀린 뒤 같은 명령을 다시 보냄 (목표는 절대 위치)"""
        while True:
            ok, msg = fn(_Trip(self._abort, self._pause))
            if ok or self._abort.is_set() or not self._pause.is_set():
                return ok, msg
            self._hold()

    # ---------------------------------------------------------------
    def _run(self, name, cmds, loop):
        r = self.robot
        LOG.info(r.rid, f"프로그램 '{name}' 시작{' (반복)' if loop else ''}")
        self._goff = {}
        self.feedback(r.rid, "busy")
        err = ""
        try:
            while True:
                self.state["loop"] += 1
                for i, c in enumerate(cmds):
                    if self._abort.is_set():
                        raise _Stop()
                    self._hold()
                    self.state["index"] = i
                    self.state["msg"] = describe(c)
                    if c.get("type") == "comment":      # 시퀀스 구간 (예: "4) 끝 센서 도착 확인") → 공정 로그
                        self.state["section"] = str(c.get("text", ""))[:80]
                    ok, msg = self._exec(c)
                    if not ok:
                        if self._abort.is_set():
                            raise _Stop()
                        raise RuntimeError(f"{i+1}번 [{describe(c)}] {msg}")
                if not loop:
                    break
        except _Stop:
            err = ""
            LOG.warn(r.rid, f"프로그램 '{name}' 중단됨")
            self.state["msg"] = "중단됨"
        except Exception as e:
            err = str(e)
            r.stop()
            r.last_error = err
            LOG.error(r.rid, f"프로그램 정지: {err}")
            self.state["msg"] = "오류 정지"
        finally:
            if r.owner == "program":
                r.owner = None
            self.state["running"] = False
            self.state["error"] = err
            if not err and not self._abort.is_set():
                LOG.info(r.rid, f"프로그램 '{name}' 완료")
                self.state["msg"] = "완료"
            self.feedback(r.rid, "error" if err else "done")

    def _exec(self, c):
        placed, self._placed = self._placed, None
        r, t = self.robot, c["type"]
        if t == "movej":
            return self._move(lambda ab: r.movej(c["jpos"], c.get("vel"), c.get("acc"), ab))
        if t == "movel":
            tp = c["tpos"]
            off = self._goff.get(c.get("guide")) if c.get("guide") else None
            if off:
                from .vision_guide import shifted, INSERT_VEL
                tp = shifted(tp, off["dx"], off["dy"], off["dth"])
                # 보정해서 홈에 넣는 마지막 직선은 자동 설정과 같이 천천히 (빠르면 흡착 컵에서 부품이 흔들려 걸림)
                v = min(float(c.get("vel") or INSERT_VEL), INSERT_VEL)
                a = min(float(c.get("acc") or INSERT_VEL), INSERT_VEL)
                res = self._move(lambda ab: r.movel(tp, v, a, ab))
                if res and res[0] and self.insert_shot:
                    try:
                        self.insert_shot(r.rid, c.get("guide"))
                    except Exception:
                        pass
                if res and res[0]:
                    self._placed = c.get("guide")
                return res
            return self._move(lambda ab: r.movel(tp, c.get("vel"), c.get("acc"), ab))
        if t == "vision_guide":
            if not self.guide:
                return False, "놓는 위치 카메라 보정을 쓸 수 없습니다 (작업 자리 카메라 없음)"
            try:
                self._goff[c["point"]] = self.guide(r, _Trip(self._abort, self._pause), c["point"])
            except Exception as e:
                return False, str(e)
            return True, ""
        if t == "home":
            return self._move(lambda ab: r.go_home(ab))          # 경유점 설정 시 거쳐서 HOME
        if t == "via":
            return self._move(lambda ab: r.via_move(c.get("dir", "in"), c.get("near"), ab, c.get("set", "@home")))
        if t == "do":
            return r.set_do(c["addr"], c["state"]), "DO 설정"
        if t == "gripper":
            io_control.gripper(r, c["action"])
            return True, ""
        if t == "vacuum":
            io_control.vacuum(r, c["action"])
            if placed and c["action"] == "off":
                # 12/22 Dan: 넣은 팩이 흡착이 끊어지는 순간 틀어짐 → 흡착이 다 풀리도록 조금 더 기다린 뒤 올라가고, 그 자리 사진을 남김
                extra = max(0.0, RELEASE_WAIT_S - float(getattr(r.cfg.tool, "vacuum_delay", 0.3) or 0))
                if extra:
                    self._sleep(extra)
                if self.release_shot:
                    try:
                        self.release_shot(r.rid, placed)
                    except Exception:
                        pass
            return True, ""
        if t == "wait":
            return self._sleep(c["sec"])
        if t == "wait_di":
            lab = c.get("label", "")
            skip = self.di_policy(lab, c["state"]) if self.di_policy else None
            if skip is not None:                            # 센서 무시 설정: 정해진 시간만 기다리고 계속
                LOG.warn(r.rid, f"DI{c['addr']} {lab} 센서 무시 설정 → {skip:g}s 기다리고 계속 (지금 {'ON' if r.di(c['addr']) else 'OFF'})")
                return self._sleep(skip)
            return self._wait_until(lambda: r.di(c["addr"]) == c["state"], c["timeout"],
                                    f"DI{c['addr']}{' ' + lab if lab else ''} {'ON' if c['state'] else 'OFF'} 대기 타임아웃")
        if t == "plc_write":
            if not self.plc_write:
                return False, "PLC 미연결"
            return self.plc_write(c["device"], c["value"]), "PLC 쓰기"
        if t == "wait_plc":
            if not self.plc_read:
                return False, "PLC 미연결"
            return self._wait_until(lambda: self.plc_read(c["device"]) == c["value"], c["timeout"],
                                    f"PLC {c['device']} 대기 타임아웃")
        return True, ""  # comment

    def _sleep(self, sec):
        end = time.time() + sec
        while time.time() < end:
            if self._abort.is_set():
                raise _Stop()
            end += self._hold()
            time.sleep(min(0.05, max(0, end - time.time())))
        return True, ""

    def _wait_until(self, cond, timeout, msg):
        end = time.time() + timeout
        while time.time() < end:
            if self._abort.is_set():
                raise _Stop()
            end += self._hold()
            try:
                if cond():
                    return True, ""
            except Exception as e:
                return False, f"조건 확인 오류: {e}"
            time.sleep(0.03)
        return False, msg


class _Stop(Exception):
    pass


class _Trip:
    """이동 대기(wait_done)용: 중단 또는 일시정지면 켜짐"""
    def __init__(self, *evs):
        self.evs = evs

    def is_set(self):
        return any(e.is_set() for e in self.evs)
