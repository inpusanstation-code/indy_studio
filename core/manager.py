"""
로봇 1~3대 + PLC + 신호라우터를 묶는 매니저 (GUI / 신호라우터 공용 진입점)
"""
from __future__ import annotations

import threading
import time
from typing import Dict, Tuple

from plc.k2_gateway import K2JobGateway
from plc.hub import PlcHub
from plc.signal_router import SignalRouter
from program import pyfile

from .config import SettingsStore
from .project import ProjectStore
from .executor import ProgramRunner
from .jog import JogController
from .log import LOG
from .robot import RobotController


class RobotManager:
    def __init__(self, virtual_plc: bool = False):
        self.settings = SettingsStore()
        self.projects = ProjectStore()
        self.settings.on_write = self.projects.on_settings_write
        self.projects.tcp_fn = lambda rid: getattr(self.settings.robot(rid), "tcp", None)
        if self.projects.active:                 # 활성 프로필의 설정으로 시작
            raw = self.projects.settings_of(self.projects.active)
            if raw:
                self.settings.replace_all(raw)
        else:
            self.settings.save()                 # '기본' 설정 사본(projects/_default_settings.json) 갱신
        self.plc = PlcHub(virtual=virtual_plc)      # 기본 PLC + 추가 PLC (이름:디바이스)
        self.plc.primary.cfg = self.settings.data.plc
        self.plc.cfg_fn = lambda: self.settings.data.plc
        self.robots: Dict[str, RobotController] = {}
        self.jogs: Dict[str, JogController] = {}
        self.runners: Dict[str, ProgramRunner] = {}
        self.seq_prog: Dict[str, dict] = {}         # [▶ 여기까지] 진행: rid → {seq, sig, done, run, upto}
        self.shared_watch: Dict[str, object] = {}   # 같이 쓰는 로봇(ST3)을 Studio가 잡고 있는 동안의 감시
        self.shared_release_reason: Dict[str, str] = {}
        for rc in self.settings.data.robots:
            self._make(rc)
        from .vision import Vision, work_camera_folder
        self.vision = Vision()
        try:                                     # 작업 자리 카메라 (두 번째 USB 카메라): 기준 사진·네모 따로, 검사(CHECK)에는 안 씀
            self.vision2 = Vision(work_camera_folder())
        except Exception as e:
            self.vision2 = None
            LOG.warn("VISION", f"작업 자리 카메라 준비 실패: {e}")
        self.cam_watch = None                    # 작업 카메라가 많이 움직이면 알려 줌 (12/21 Dan, 알림만)
        if self.vision2 is not None:
            try:
                from .cam_watch import CamWatch
                self.cam_watch = CamWatch(self.vision2)
                self.cam_watch.start()
            except Exception as e:
                LOG.warn("VISION", f"작업 카메라 움직임 확인 시작 실패: {e}")
        self.router = SignalRouter(self)
        self.k2 = K2JobGateway(self)
        try:                                     # 비전 화면을 ST2 웹 HMI·통합 HMI 로 (127.0.0.1:8103, 읽기 전용)
            from .vision_http import VisionHttp
            self.vision_http = VisionHttp(self)
            self.vision_http.start()
        except Exception as e:
            LOG.warn("VISION", f"비전 화면 서버 시작 실패: {e}")
        if virtual_plc:
            self.plc.connect(self.settings.data.plc)
        elif self.settings.data.plc.enabled:
            threading.Thread(target=lambda: self.plc.connect(self.settings.data.plc), daemon=True).start()
        self.plc.sync(self.settings.data.plcs)
        if self.settings.data.signal_router_enabled:
            self.router.start()
        self.k2.refresh()
        self._hb_stop = threading.Event()
        threading.Thread(target=self._plc_heartbeat, daemon=True).start()
        from .process_log import ProcessLog
        from . import config as _cfgmod
        self.plog = ProcessLog(self, _cfgmod.LOG_DIR)

    def _plc_heartbeat(self):
        """PLC 연결이 진짜 살아 있는지 1초마다 확인 (다른 통신이 있었으면 생략)"""
        while not self._hb_stop.wait(0.5):
            try:
                self.plc.heartbeat(1.0)
            except Exception:
                pass

    def _make(self, rc):
        r = RobotController(rc)
        self.robots[rc.rid] = r
        self.jogs[rc.rid] = JogController(r)
        self.runners[rc.rid] = ProgramRunner(
            r, plc_write=self._plc_write, plc_read=self._plc_read, feedback=self.feedback)
        self.runners[rc.rid].guide = self._vision_guide
        self.runners[rc.rid].insert_shot = self._insert_shot
        self.runners[rc.rid].release_shot = self._release_shot
        self.runners[rc.rid].di_policy = lambda label, state, rid=rc.rid: self._di_policy(rid, label, state)

    def _di_policy(self, rid, label, state):
        """SLIDE_END 센서 무시 설정이면 기다릴 초, 아니면 None (보통 대기)"""
        if label != "SLIDE_END":
            return None
        try:
            k2 = self.settings.robot(rid).k2
        except Exception:
            return None
        if str(getattr(k2, "slide_end_mode", "stop")) != "ignore":
            return None
        try:
            w = float(getattr(k2, "slide_ignore_wait_s", 1.5) or 0)
        except (TypeError, ValueError):
            w = 1.5
        return max(0.0, min(w, 30.0)) if state else 0.0

    def guide_calibrate(self, rid):
        """놓는 위치 보정 캘리브레이션: 지금 자세에서 X·Y 몇 mm, 툴 몇 ° 를 저속으로 움직여 보고 제자리로 (사람이 지켜볼 때만)"""
        v = getattr(self, "vision2", None)
        if v is None:
            raise ValueError("작업 자리 카메라가 없습니다")
        r = self.robots.get(rid)
        if r is None or not r.connected:
            raise ValueError(f"{rid} 로봇이 연결돼 있지 않습니다")
        if r.owner or self.runners[rid].running:
            raise ValueError(f"{rid} 로봇이 다른 동작 중입니다 ({r.owner or '프로그램'})")
        ev = threading.Event()
        r.add_abort_hook(ev.set)
        r.owner = "vision_guide"
        try:
            return v.guide_calibrate(r, ev)
        except Exception:
            r.stop()
            raise
        finally:
            r.owner = None
            r.remove_abort_hook(ev.set)

    def guide_meas_pose(self, rid, point):
        """재는 높이 자세: 놓는 점에서 진입 방향으로 guide_meas_mm (0 이면 None = 진입 지점 그대로)"""
        v = getattr(self, "vision2", None)
        h = float((v.cfg if v else {}).get("guide_meas_mm") or 0)
        if not h or not point:
            return None
        from core.project import point_dir
        from program.palletizing import approach_of
        pt = self.projects.context(rid)["PT"][point]
        return [round(x, 3) for x in approach_of(list(pt["task"]), h, point_dir(pt))]

    def _vision_guide(self, robot, abort, point=None):
        v = getattr(self, "vision2", None)
        if v is None:
            raise RuntimeError("놓는 위치 보정: 작업 자리 카메라가 없습니다")
        return v.guide_run(robot, abort, self.guide_meas_pose(robot.rid, point), self.guide_step_poses(robot.rid, point))

    def _insert_shot(self, rid, point):
        v = getattr(self, "vision2", None)
        if v is not None:
            v.insert_shot(f"{rid}_{point}")

    def _release_shot(self, rid, point):
        v = getattr(self, "vision2", None)
        if v is not None and hasattr(v, "release_shot"):
            v.release_shot(f"{rid}_{point}")

    def guide_step_poses(self, rid, point):
        """넣으며 다시 잴 낮은 높이 자세들 [(높이 mm, 자세)] - 재는 높이보다 낮은 것만"""
        v = getattr(self, "vision2", None)
        h = float((v.cfg if v else {}).get("guide_meas_mm") or 0)
        if not h or not point:
            return []
        from core.project import point_dir
        from core.vision_guide import STEP_HEIGHTS
        from program.palletizing import approach_of
        pt = self.projects.context(rid)["PT"][point]
        return [(hh, [round(x, 3) for x in approach_of(list(pt["task"]), hh, point_dir(pt))]) for hh in STEP_HEIGHTS if hh < h - 1]

    # ------------------------------------------------------------ 설정 반영
    def apply_robot_config(self, rid: str, d: dict) -> Tuple[bool, str]:
        r = self.robots[rid]
        if r.owner or self.runners[rid].running:
            return False, "동작 중에는 설정을 바꿀 수 없습니다"
        if self.k2.ch[rid].state == "BUSY":
            return False, "K2 JOB 실행 중에는 설정을 바꿀 수 없습니다"
        if rid in self.shared_watch:
            return False, "Studio가 이 로봇을 제어하는 중입니다 - 먼저 [연결 해제] 후 설정을 바꾸세요"
        was = r.connected
        new = self.settings.update_robot(rid, d)
        if not new.enabled:                      # 제어 끔 → 즉시 연결 해제, 다시 붙지 않음
            self.jogs[rid].stop()
            self.runners[rid].stop()
            if r.connected:
                r.disconnect()
            r.cfg = new
            r.validator.cfg = new.safety
            if self.k2.ch[rid].state in ("IDLE", "CONFIG_ERROR"):
                self.k2.ch[rid].state = "OFF"
            self.k2.refresh()
            LOG.info(rid, "이 PC에서 제어 안 함 - 연결 해제")
            return True, "저장됨 (이 PC에서 제어 안 함)"
        conn_changed = (new.ip != r.cfg.ip or new.simulation != r.cfg.simulation or new.index != r.cfg.index)
        if conn_changed and was:
            r.disconnect()
        r.cfg = new
        r.validator.cfg = new.safety
        if self.k2.ch[rid].state in ("IDLE", "CONFIG_ERROR"):   # 주소 재검사 (ERROR 래치는 유지)
            self.k2.ch[rid].state = "OFF"
        self.k2.refresh()
        if conn_changed and was:
            return self.connect(rid)
        return True, "저장됨"

    # ------------------------------------------------------------ 연결
    def controlled(self, rid) -> bool:
        return bool(self.robots[rid].cfg.enabled)

    def connect(self, rid, force: bool = False) -> Tuple[bool, str]:
        r = self.robots[rid]
        if not r.cfg.enabled:
            return False, "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        if r.connected and r.cfg.shared and rid in self.shared_watch:
            return True, "이미 Studio가 제어 중"
        ok, msg = r.connect()
        if ok and r.cfg.shared and not r.cfg.simulation:
            # 같이 쓰는 로봇(ST3): 아무 명령도 보내기 전에 남이 쓰는지 확인. 쓰고 있으면 바로 연결을 놓는다
            from .shared_robot import takeover_check
            why = takeover_check(r, force_no_gateway=force)
            if why:
                r.disconnect()
                LOG.warn(rid, f"제어권 가져오기 거부: {why}")
                return False, why
        if ok and r.cfg.shared:
            from .shared_robot import SharedWatch
            self.shared_watch[rid] = SharedWatch(self, rid)
            self.shared_release_reason.pop(rid, None)
            LOG.info(rid, f"Studio가 {r.cfg.name} 제어 중 - 연결을 끊으면 Gateway·Conty가 다시 씁니다")
            msg = f"Studio가 {r.cfg.name} 제어 중"
        if ok and r.cfg.safety.read_limits_from_controller:
            self.settings.save()  # 컨트롤러에서 읽은 관절한계 저장 (Studio 자신의 설정 파일만)
        if not ok:
            LOG.error(rid, msg)
        return ok, msg

    def auto_connect_all(self) -> list:
        """앱 시작 때 '자동 연결'이 켜진 로봇에 연결만 한다. 이동·HOME·프로그램은 하지 않는다.
        K2 JOB 요청은 원래대로 엣지로만 받으므로, 시작 때 이미 켜져 있던 요청은 실행되지 않는다.
        같이 쓰는 로봇(ST3)은 자동 연결하지 않는다 (연결 = 제어권 가져오기 → 사람이 버튼으로만)"""
        out = []
        for rid, r in self.robots.items():
            if r.cfg.enabled and getattr(r.cfg, "auto_connect", False) and not r.cfg.shared and not r.connected:
                ok, msg = self.connect(rid)
                LOG.info(rid, f"앱 시작 자동 연결: {'성공' if ok else '실패 - ' + msg}")
                out.append((rid, ok, msg))
        return out

    def _release_own(self, rid):
        """Studio 가 시작한 조그·프로그램·HOME 만 멈춤 (로봇 설정·DO 는 건드리지 않음)"""
        r = self.robots[rid]
        jog_on = r.owner == "jog"
        busy = bool(r.owner) or self.runners[rid].running
        self.jogs[rid].stop()
        self.runners[rid].stop()
        if r.connected and r.indy is not None:
            if busy:
                r.stop()                         # Studio 동작 감속 정지 (CAT2)
            if jog_on:
                try:
                    r.indy.stop_teleop()
                except Exception:
                    pass
            t0 = time.time()
            while (r.owner or self.runners[rid].running) and time.time() - t0 < 1.5:
                time.sleep(0.05)

    def release_shared(self, rid, reason: str = ""):
        w = self.shared_watch.pop(rid, None)
        if w:
            w.stop()
        self._release_own(rid)
        self.robots[rid].disconnect()
        if reason:
            self.shared_release_reason[rid] = f"{time.strftime('%H:%M:%S')} {reason}"
        LOG.info(rid, "Studio 제어 해제 - Gateway·Conty가 로봇을 쓸 수 있음")

    def disconnect(self, rid):
        if self.robots[rid].cfg.shared:
            self.release_shared(rid)
            return True, "해제 - 다른 곳(Gateway·Conty)에서 조작 가능"
        self._release_own(rid)
        self.robots[rid].disconnect()
        return True, "해제"

    def shared_status(self, rid) -> dict:
        r = self.robots[rid]
        if not r.cfg.shared:
            return {}
        w = self.shared_watch.get(rid)
        return {"shared": True, "controlling": bool(r.connected and w),
                "since": w.since if w else 0, "note": w.note if w else "",
                "released": self.shared_release_reason.get(rid, ""), "gateway_url": r.cfg.gateway_url}

    # ------------------------------------------------------------ 안전 동작
    def home(self, rid) -> Tuple[bool, str]:
        r = self.robots[rid]
        if not r.cfg.enabled:
            return False, "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        if not r.connected:
            return False, "미연결"
        self.seq_prog.pop(rid, None)                 # HOME 으로 가면 [▶ 여기까지] 이어 할 위치가 아님
        ok, msg = r.emergency_home()
        fb = r.cfg.feedback
        if ok and fb.home_device:
            self._plc_write(fb.home_device, 1)
        return ok, msg

    def home_all(self):
        res = {}
        ths = []
        for rid, r in self.robots.items():
            if r.connected and r.cfg.enabled and not r.cfg.shared:   # 같이 쓰는 로봇(ST3)은 개별 HOME 으로만
                def job(rid=rid):
                    res[rid] = self.home(rid)
                t = threading.Thread(target=job, daemon=True)
                t.start()
                ths.append(t)
        for t in ths:
            t.join()
        ok = all(v[0] for v in res.values()) if res else False
        return ok, "; ".join(f"{k}: {v[1]}" for k, v in res.items()) or "연결된 로봇 없음"

    def estop_all(self):
        """소프트웨어 정지 (하드웨어 비상정지 대체 아님)"""
        for rid, r in self.robots.items():
            if not r.cfg.enabled:                # 다른 팀 로봇에는 정지 명령도 보내지 않음 (접속 안 함)
                continue
            self.jogs[rid].stop()
            self.runners[rid].stop()
            if r.connected:
                r.stop()  # CAT2: 감속 정지, 서보 유지 (CAT1은 브레이크 체결+서보OFF → STOP_AND_OFF 상태가 됨)
                try:
                    r.indy.stop_teleop()
                except Exception:
                    pass
        LOG.warn("SYS", "전체 정지 명령")
        return True, "전체 정지"

    def disable_controller_sim(self, rid):
        r = self.robots[rid]
        if self.runners[rid].running:
            return False, "프로그램 실행 중"
        ok, msg = r.disable_controller_sim()
        (LOG.info if ok else LOG.error)(rid, msg)
        return ok, msg

    def recover(self, rid):
        r = self.robots[rid]
        if not r.cfg.enabled:
            return False, "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        if not r.connected:
            return False, "미연결"
        if self.runners[rid].running:
            return False, "프로그램 실행 중"
        return r.recover()

    # ------------------------------------------------------------ 프로그램
    def run_program(self, rid, name, cmds, loop=False):
        if not self.robots[rid].cfg.enabled:
            return False, "이 PC에서 제어하지 않는 로봇입니다 (연결 탭 '이 PC에서 제어' 꺼짐 - 다른 팀 담당)"
        fb = self.robots[rid].cfg.feedback
        if fb.home_device:
            self._plc_write(fb.home_device, 0)
        ok, msg = self.runners[rid].start(name, cmds, loop, plc_ok=self.plc.any_connected())
        if ok:      # 다른 움직임(안전 이동·점 이동·프로그램 등)이 시작되면 [▶ 여기까지] 진행 지움 (조그는 그대로). 여기까지 실행은 run_sequence 가 다시 기록
            self.seq_prog.pop(rid, None)
        (LOG.info if ok else LOG.error)(rid, msg)
        return ok, msg

    def run_program_file(self, rid, file, loop=False, source="manual"):
        path = pyfile.resolve_program(file)
        if not path:
            return False, f"프로그램 파일 없음: {file}"
        try:
            prog = pyfile.load_py(path, self.projects.context(rid))
        except Exception as e:
            return False, f"로드 실패: {e}"
        return self.run_program(rid, prog["name"], prog["commands"], loop)

    def stop_program(self, rid):
        self.runners[rid].stop()
        self.jogs[rid].stop()
        if self.robots[rid].connected:
            self.robots[rid].stop()
        return True, "정지"

    # ------------------------------------------------------------ 프로젝트 프로필
    def busy_reason(self) -> str:
        for rid, r in self.robots.items():
            if r.owner or self.runners[rid].running:
                return f"{rid} 동작 중"
            if self.k2.ch[rid].state == "BUSY":
                return f"{rid} K2 JOB 실행 중"
        return ""

    def activate_project(self, pid: str) -> Tuple[bool, str]:
        """프로필 전환: 설정(로봇·신호·K2·PLC)과 프로그램 폴더를 그 프로필 것으로 바꾼다"""
        why = self.busy_reason()
        if why:
            return False, f"{why} - 멈춘 뒤 바꾸세요"
        pid = pid or ""
        raw = self.projects.settings_of(pid)       # 먼저 읽어 봄 (깨진 파일이면 전환 안 함)
        old_plc = dict(vars(self.settings.data.plc))
        self.projects.sync_enabled = False
        try:
            self.projects.set_active(pid)
            if raw:
                raw = dict(raw)
                raw["robots"] = [dict(r) for r in raw.get("robots", [])]
                for r in raw["robots"]:            # --sim 실행 중이면 가상 로봇 유지
                    if r.get("rid") in self.settings.sim_override:
                        self.settings.sim_override[r["rid"]] = bool(r.get("simulation", False))
                        r["simulation"] = True
                for r in raw["robots"]:
                    rid = r.get("rid")
                    if rid in self.robots:
                        ok, msg = self.apply_robot_config(rid, r)
                        if not ok:
                            LOG.error(rid, f"프로필 설정 적용 실패: {msg}")
                self.settings.update_plc(raw.get("plc", old_plc), bool(raw.get("signal_router_enabled", False)))
        finally:
            self.projects.sync_enabled = True
        self.settings.save()                         # 새 프로필에 한 번 저장
        new_plc = dict(vars(self.settings.data.plc))
        if new_plc != old_plc and not getattr(self.plc, "is_virtual", False):
            self.plc.close()
            if self.settings.data.plc.enabled:
                threading.Thread(target=lambda: self.plc.connect(self.settings.data.plc), daemon=True).start()
        self.plc.sync(self.settings.data.plcs)
        if self.settings.data.signal_router_enabled:
            self.router.start()
        elif self.router.enabled:
            self.router.stop()
        self.k2.refresh()
        name = self.projects.active_name()
        LOG.info("PROJECT", f"프로필 전환: {name}")
        return True, f"프로필 '{name}' 사용"

    @staticmethod
    def _steps_sig(steps) -> str:
        import json
        return json.dumps(steps, sort_keys=True, ensure_ascii=False)

    def seq_progress(self, rid) -> dict:
        """[▶ 여기까지] 진행 상태. 실행이 끝나면 완료 → done 갱신, 중단·오류·다른 프로그램 실행 → 진행 지움"""
        p = self.seq_prog.get(rid)
        if not p:
            return {}
        run = self.runners[rid]
        if p.get("run"):
            if run.running and run.state.get("name") == p["run"]:
                return {"seq": p["seq"], "done": p["done"], "running": [p["start"], p["upto"]]}
            if not run.running:
                if run.state.get("name") == p["run"] and run.state.get("msg") == "완료" and not run.state.get("error"):
                    p.update(done=p["upto"], run="")
                else:
                    self.seq_prog.pop(rid, None)
                    return {"seq": p["seq"], "done": 0, "lost": "중간에 멈춤 - 처음부터 다시"}
        elif run.running:                            # 다른 프로그램이 돌기 시작 → 이어 할 위치 아님
            self.seq_prog.pop(rid, None)
            return {}
        return {"seq": p["seq"], "done": p["done"]}

    def seq_progress_reset(self, rid):
        self.seq_prog.pop(rid, None)
        return True, "진행 표시 지움"

    def run_sequence(self, rid, name, upto=None, start=None):
        """upto = N 이면 저장된 순서의 start~N 단계만 실행하고 멈춤 (흡착·그리퍼는 그 상태 그대로 → 들고 있는 채로 교시).
        start > 1 이면 '이어 하기': 지금 로봇 위치에서 start 단계부터 (앞쪽 속도 설정은 가져옴, HOME 은 안 함)"""
        from .project import seq_filename, render_sequence
        if not upto:
            self.seq_prog.pop(rid, None)
            return self.run_program_file(rid, seq_filename(name), source="sequence")
        import os
        import tempfile
        d = self.projects.load()
        seq = d["sequences"].get(name)
        if not seq:
            return False, f"순서 없음: {name}"
        if seq.get("rid") != rid:
            return False, f"'{name}' 은(는) {seq.get('rid')} 순서입니다"
        n = int(upto)
        a = int(start or 1)
        steps = seq.get("steps", [])
        if not 1 <= n <= len(steps):
            return False, f"단계 번호 범위 밖: {n} (1~{len(steps)})"
        sig = self._steps_sig(steps)
        if a > 1:
            self.seq_progress(rid)
            p = self.seq_prog.get(rid)
            if not p or p["seq"] != name or p.get("run") or p["done"] != a - 1:
                return False, f"이어 할 진행이 없습니다 ({a - 1}단계까지 끝난 기록 없음) - 처음부터 실행하세요"
            if p["sig"] != sig:
                self.seq_prog.pop(rid, None)
                return False, "순서가 바뀌어 이어 할 수 없습니다 - 처음부터 실행하세요"
            if a > n:
                return False, f"이미 {a - 1}단계까지 했습니다"
        pre = [s for s in steps[:a - 1] if s.get("type") == "speed"][-1:]   # 이어 할 때도 속도 설정은 그대로
        part = dict(seq, steps=pre + steps[a - 1:n])
        src = render_sequence(name, part, d["io_names"], d.get("name", ""), self.projects.approach(d))
        fd, path = tempfile.mkstemp(prefix="indy_upto_", suffix=".py")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(src)
            prog = pyfile.load_py(path, self.projects.context(rid))
        except Exception as e:
            return False, f"로드 실패: {e}"
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        run_name = f"{prog['name']} ({a}~{n}단계{' 이어 하기' if a > 1 else '까지'})"
        ok, msg = self.run_program(rid, run_name, prog["commands"])
        if ok:
            self.seq_prog[rid] = {"seq": name, "sig": sig, "done": a - 1, "run": run_name, "start": a, "upto": n}
        return ok, msg

    # ------------------------------------------------------------ PLC
    def _plc_write(self, dev, val):
        if not dev:
            return False
        ok = self.plc.write(dev, val)
        if not ok:
            LOG.warn("PLC", f"{dev} 쓰기 실패 (미연결?)")
        return ok

    def _plc_read(self, dev):
        return self.plc.read(dev)

    def feedback(self, rid, state):
        fb = self.robots[rid].cfg.feedback
        vals = {"busy": (1, 0, 0), "done": (0, 1, 0), "error": (0, 0, 1)}[state]
        for dev, v in zip((fb.busy_device, fb.done_device, fb.error_device), vals):
            if dev and self.plc.ok(dev):          # 'MAIN:M10' 처럼 다른 PLC 도 가능
                self.plc.write(dev, v)

    def shutdown(self):
        self._hb_stop.set()
        try:
            self.plog.emit("INFO", "app", "line", 0, "STUDIO_STOP", "Studio 종료")
            self.plog.stop()
        except Exception:
            pass
        self.router.stop()
        self.k2.stop()
        for rid in self.robots:
            self.jogs[rid].shutdown()
            self.runners[rid].stop()
            self.robots[rid].disconnect()
        self.plc.close_all()
        self.vision.stop()
        if getattr(self, "cam_watch", None):
            self.cam_watch.stop()
        if getattr(self, "vision2", None):
            self.vision2.stop()
