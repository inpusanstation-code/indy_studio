"""
pywebview JS ↔ Python 브리지
모든 메서드는 JSON 직렬화 가능한 dict 반환: {"ok": bool, "msg": str, ...}
(언더스코어로 시작하는 속성은 JS에 노출되지 않음)
"""
from __future__ import annotations

import os
import threading
import time
import traceback
from dataclasses import asdict

from core.log import LOG
from core import config as core_config
from core.executor import validate_program
from core import io_control
from program import palletizing, pyfile
from program.commands import describe, normalize, normalize_all
from program.legacy_json import load_legacy_json
from plc.mc_link import HAVE_MC


def _safe(fn):
    def wrap(*a, **k):
        try:
            r = fn(*a, **k)
            return r if isinstance(r, dict) else {"ok": True, "data": r}
        except (ValueError, ConnectionError) as e:
            # 입력값 오류 / 미연결: 사용자에게 메시지만 (스택트레이스 불필요)
            LOG.warn("API", f"{fn.__name__}: {e}")
            return {"ok": False, "msg": str(e)}
        except Exception as e:
            LOG.error("API", f"{fn.__name__}: {e}")
            traceback.print_exc()
            return {"ok": False, "msg": str(e)}
    wrap.__name__ = fn.__name__
    return wrap


def _res(t):
    ok, msg = t
    return {"ok": bool(ok), "msg": msg}



def _plog_brief(P):
    try:
        state, top, act = P.overall()
        return {"state": state, "count": len(act), "seq": P.seq,
                "top": {k: top[k] for k in ("code", "name", "level", "msg")} if top else None,
                "hmi": {"enabled": P.cfg.hmi_enabled, "connected": P.hmi_state.get("connected"), "error": P.hmi_state.get("error")}}
    except Exception as e:
        return {"state": 0, "count": 0, "seq": 0, "top": None, "error": str(e)}


class Api:
    def __init__(self, manager):
        self._m = manager
        self._window = None

    def _set_window(self, w):
        self._window = w

    # ================================================================ 설정
    @_safe
    def get_settings(self):
        from core.robot import HAVE_NEUROMEKA
        return {"ok": True, "settings": self._m.settings.as_dict(),
                "have_neuromeka": HAVE_NEUROMEKA, "have_mc": HAVE_MC, "program_dir": core_config.program_dir(),
                "project": {"id": self._m.projects.active, "name": self._m.projects.active_name()}}

    @_safe
    def save_robot(self, rid, cfg):
        ok, msg = self._m.apply_robot_config(rid, cfg)
        return {"ok": ok, "msg": msg, "settings": self._m.settings.as_dict()}

    @_safe
    def reload_limits(self, rid):
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "미연결"}
        r._read_limits()
        self._m.settings.save()
        return {"ok": True, "msg": "컨트롤러 관절한계 적용", "settings": self._m.settings.as_dict()}

    @_safe
    def save_plc(self, cfg, router_enabled):
        self._m.settings.update_plc(cfg, router_enabled)
        if router_enabled:
            self._m.router.start()
        else:
            self._m.router.stop()
        return {"ok": True, "msg": "PLC 설정 저장"}

    # ================================================================ 연결/상태
    @_safe
    def connect(self, rid, force=False):
        return _res(self._m.connect(rid, bool(force)))

    @_safe
    def disconnect(self, rid):
        self._m.plog.manual_disconnect(rid)
        return _res(self._m.disconnect(rid))

    @_safe
    def status(self, log_since=0):
        m = self._m
        robots = {}
        for rid, r in m.robots.items():
            st = r.status()
            st["io"] = r.io_state() if r.connected else {"di": {}, "do": {}}
            st["run"] = dict(m.runners[rid].state)
            st["seq_prog"] = m.seq_progress(rid)
            st["jog_block"] = m.jogs[rid].block_msg
            st["shared"] = m.shared_status(rid)
            robots[rid] = st
        return {"ok": True, "robots": robots,
                "plc": {**m.plc.state(), "enabled": m.settings.data.plc.enabled,
                        "cfg_ip": m.settings.data.plc.ip, "cfg_port": m.settings.data.plc.port},
                "plcs": m.plc.states(),
                "router": {"enabled": m.router.enabled, "values": m.router.values()},
                "k2": m.k2.status(),
                "vplc": bool(getattr(m.plc, "is_virtual", False)),
                "project": {"id": m.projects.active, "name": m.projects.active_name()},
                "plog": _plog_brief(m.plog),
                "cam_move": self._m.cam_watch.state() if getattr(self._m, "cam_watch", None) else None,
                "logs": LOG.since(int(log_since or 0))}

    # ================================================================ 안전 동작
    @_safe
    def estop_all(self):
        self._m.plog.operator("SOFT_STOP", "Studio [전체 정지] 버튼", "WARNING")
        return _res(self._m.estop_all())

    @_safe
    def home(self, rid):
        return _res(self._m.home(rid))

    @_safe
    def home_all(self):
        self._m.plog.operator("HOME_ALL", "Studio [전체 HOME] 버튼")
        return _res(self._m.home_all())

    @_safe
    def disable_controller_sim(self, rid):
        return _res(self._m.disable_controller_sim(rid))

    @_safe
    def recover(self, rid):
        return _res(self._m.recover(rid))

    # ================================================================ 조그
    @_safe
    def jog_start(self, rid, mode, axis, direction, fine, frame="base"):
        msg = self._m.jogs[rid].start(mode, int(axis), int(direction), bool(fine), frame)
        return {"ok": not msg, "msg": msg}

    @_safe
    def jog_release(self, rid, axis):
        self._m.jogs[rid].release(int(axis))
        return {"ok": True}

    @_safe
    def jog_keepalive(self, rid, axes=None):
        self._m.jogs[rid].keepalive(axes)
        return {"ok": True}

    @_safe
    def jog_stop(self, rid):
        self._m.jogs[rid].stop()
        return {"ok": True}

    @_safe
    def capture(self, rid):
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "미연결"}
        q, p = r.current_q(), r.current_p()
        return {"ok": True, "q": [round(x, 3) for x in q], "p": [round(x, 3) for x in p]}

    # ================================================================ IO
    @_safe
    def set_do(self, rid, addr, state):
        ok = self._m.robots[rid].set_do(int(addr), bool(state))
        return {"ok": ok, "msg": f"DO{addr}={'ON' if state else 'OFF'}"}

    @_safe
    def all_do_off(self, rid):
        offs = self._m.robots[rid].all_do_off()
        return {"ok": True, "msg": f"DO OFF {offs}"}

    @_safe
    def tool(self, rid, kind, action):
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "미연결"}
        (io_control.gripper if kind == "gripper" else io_control.vacuum)(r, action)
        return {"ok": True, "msg": f"{kind} {action}"}

    @_safe
    def sim_set_di(self, rid, addr, state):
        r = self._m.robots[rid]
        if not (r.connected and r.cfg.simulation):
            return {"ok": False, "msg": "시뮬레이션 모드에서만 가능"}
        r.indy.set_di([(int(addr), bool(state))])
        return {"ok": True}

    # ================================================================ 프로그램
    @_safe
    def describe(self, commands):
        cmds = normalize_all(commands)
        return {"ok": True, "commands": cmds, "text": [describe(c) for c in cmds]}

    @_safe
    def validate(self, rid, commands):
        from core.executor import resolve_ik, unwrap_joints
        cmds = unwrap_joints(self._m.robots[rid], resolve_ik(self._m.robots[rid], normalize_all(commands)))
        rep = validate_program(self._m.robots[rid], cmds, self._m.plc.any_connected())
        return {"ok": True, "report": rep}

    @_safe
    def dry_run(self, rid, commands):
        """가상 실행: 로봇을 움직이지 않고 궤적/시간/IO 이벤트만 계산"""
        from core.dryrun import dry_run
        return dry_run(self._m.robots[rid], commands)

    @_safe
    def move_single(self, rid, cmd):
        """편집기에서 선택한 명령 1개만 실행 (위치 확인용) - 검증 후 이동"""
        c = normalize(cmd)
        if c["type"] not in ("movej", "movel", "home"):
            return {"ok": False, "msg": "이동 명령만 단독 실행 가능"}
        return _res(self._m.run_program(rid, "single", [c], False))

    @_safe
    def run(self, rid, name, commands, loop):
        return _res(self._m.run_program(rid, name or "untitled", commands, bool(loop)))

    @_safe
    def stop(self, rid):
        return _res(self._m.stop_program(rid))

    # ================================================================ 파일
    @_safe
    def export_program(self, rid, name, commands, description=""):
        model = self._m.robots[rid].cfg.model
        path = pyfile.export_program(name, commands, model, description)
        LOG.info("FILE", f"Export: {path}")
        return {"ok": True, "msg": f"저장: {os.path.basename(path)}", "path": path}

    @_safe
    def export_positions(self, rid, name, positions):
        model = self._m.robots[rid].cfg.model
        path = pyfile.export_positions(name, positions, model)
        LOG.info("FILE", f"Export: {path}")
        return {"ok": True, "msg": f"저장: {os.path.basename(path)}", "path": path}

    @_safe
    def list_programs(self):
        return {"ok": True, "files": pyfile.list_program_files()}

    @_safe
    def import_program(self, file, rid=None):
        path = pyfile.resolve_program(file) or file
        return self._load_any(path, rid)

    @_safe
    def browse_import(self):
        if self._window is None:
            return {"ok": False, "msg": "창 없음"}
        import webview
        dlg = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        res = self._window.create_file_dialog(
            dlg, directory=core_config.program_dir(), allow_multiple=False,
            file_types=("Indy 프로그램 (*.py;*.json)", "All files (*.*)"))
        if not res:
            return {"ok": False, "msg": "취소"}
        path = res[0] if isinstance(res, (list, tuple)) else res
        return self._load_any(path)

    def _load_any(self, path, rid=None):
        if path.lower().endswith(".json"):
            prog = load_legacy_json(path)
            prog["kind"] = "legacy_json"
        else:
            prog = pyfile.load_py(path, self._m.projects.context(rid))
        cmds = prog["commands"]
        LOG.info("FILE", f"Import: {os.path.basename(path)} ({len(cmds)}개 명령)")
        return {"ok": True, "msg": f"불러옴: {os.path.basename(path)} ({len(cmds)}개)",
                "name": prog["name"], "commands": cmds, "text": [describe(c) for c in cmds],
                "file": os.path.basename(path)}

    # ================================================================ 팔레타이징
    @_safe
    def pallet_build(self, prm):
        p1, p2, p3 = prm["p1"], prm["p2"], prm["p3"]
        if prm.get("unify"):
            p2, p3 = palletizing.unify_axes(p1, p2, p3, prm["unify"])
        grid = palletizing.generate_grid(p1, p2, p3, prm["rows"], prm["cols"], prm["layers"], prm["dz"])
        cmds = palletizing.build_sequence(
            prm["pick"], grid, float(prm["approach"]), int(prm["vel"]), int(prm["acc"]),
            prm["tool"], bool(prm["depal"]), prm["approach_mode"])
        cmds = normalize_all(cmds)
        return {"ok": True, "commands": cmds, "text": [describe(c) for c in cmds],
                "msg": f"{len(grid)}개 위치, {len(cmds)}개 명령 생성"}

    # ================================================================ PLC
    @_safe
    def plc_scan(self, ip, spec):
        """PLC IP의 열린 포트 탐색 + MC 프로토콜 판별. 현재 연결 중인 포트는 건너뜀"""
        from plc.port_scan import scan, DEFAULT_SPEC
        cfg = self._m.settings.data.plc
        skip = int(cfg.port) if (self._m.plc.connected and ip.strip() == cfg.ip) else None
        r = scan(ip, spec or DEFAULT_SPEC, cfg.plctype, skip)
        LOG.info("PLC", f"포트 탐색 {r['ip']}: {r['scanned']}개 중 열림 {[o['port'] for o in r['open']]}")
        return {"ok": True, **r}

    @_safe
    def plc_discover_info(self):
        """이 PC 의 IP 와 기본 찾기 범위 (같은 /24 대역)"""
        from plc.discover import local_ipv4, default_ranges
        return {"ok": True, "local": local_ipv4(), "ranges": ", ".join(default_ranges())}

    @_safe
    def plc_discover(self, ranges=""):
        """네트워크에서 PLC 찾기. 로봇 IP·이 PC 에는 MC 시험을 보내지 않고, 연결 중인 PLC 포트는 건너뜀"""
        from plc.discover import discover
        cfg = self._m.settings.data.plc
        known = {r.ip: f"로봇 {r.rid}" + ("" if r.enabled else " (다른 팀)") for r in self._m.settings.data.robots}
        skip = (cfg.ip, int(cfg.port)) if self._m.plc.connected and not getattr(self._m.plc, "is_virtual", False) else None
        r = discover(ranges, int(cfg.port), cfg.plctype, skip, known)
        LOG.info("PLC", f"PLC 찾기 {r['ranges']}: {r['hosts']}개 IP, 응답 장비 {len(r['found'])}, PLC {r['plcs']}")
        return {"ok": True, **r, "current": {"ip": cfg.ip, "port": cfg.port, "connected": self._m.plc.connected}}

    @_safe
    def plc_use(self, ip, port, plctype, commtype, connect=True):
        """찾은 PLC 를 설정에 넣고 (저장) 바로 연결"""
        d = dict(self._m.settings.as_dict()["plc"])
        d.update({"ip": str(ip).strip(), "port": int(port), "plctype": plctype, "commtype": commtype})
        self._m.settings.update_plc(d)
        cfg = self._m.settings.data.plc
        if not connect:
            return {"ok": True, "msg": f"PLC 설정 저장 {cfg.ip}:{cfg.port}", "settings": self._m.settings.as_dict()}
        if getattr(self._m.plc, "is_virtual", False):
            return {"ok": False, "msg": "가상 PLC(--vplc)로 실행 중이라 실제 PLC 에 연결하지 않습니다. 설정은 저장됨",
                    "settings": self._m.settings.as_dict()}
        self._m.plc.close()
        ok, msg = self._m.plc.connect(cfg)
        return {"ok": ok, "msg": f"{cfg.ip}:{cfg.port} {msg}", "settings": self._m.settings.as_dict()}

    @_safe
    def plc_add(self, name, ip, port, plctype, commtype):
        """찾기 결과를 추가 PLC 목록에 넣음 (읽기 전용, 자동 연결 켬)"""
        from core.config import norm_plc_name
        lst = [vars(c) for c in self._m.settings.data.plcs]
        n = norm_plc_name(name) or f"PLC_{str(ip).split('.')[-1]}"
        names = {x["name"] for x in lst} | {self._m.plc.primary_name()}
        base, i = n, 2
        while n in names:
            n, i = f"{base}_{i}", i + 1
        lst.append({"name": n, "enabled": True, "ip": str(ip).strip(), "port": int(port), "plctype": plctype,
                    "commtype": commtype, "allow_write": False, "note": ""})
        r = self.plcs_save(lst)
        if r.get("ok"):
            r["msg"] = f"{n} ({ip}:{port}) 목록에 추가 · 읽기 전용"
        return r

    @_safe
    def plc_scan_default(self):
        from plc.port_scan import DEFAULT_SPEC
        return {"ok": True, "spec": DEFAULT_SPEC}

    @_safe
    def plc_connect(self, name=""):
        m = self._m
        n = str(name or "").upper()
        if n and n != m.plc.primary_name():
            l, c = m.plc.link(n), m.plc.extra_cfg.get(n)
            m.plog.operator("PLC_CONNECT", f"{n} PLC [연결] 버튼")
            return _res(l.connect(c))
        m.plog.operator("PLC_CONNECT", f"{m.plc.primary_name()} PLC [연결] 버튼")
        return _res(m.plc.connect(m.settings.data.plc))

    @_safe
    def plcs_save(self, lst):
        """추가 PLC 목록 저장 → 바뀐 것만 다시 연결. 같은 IP:포트 중복은 거부"""
        from core.config import plcs_from_list, norm_plc_name
        m = self._m
        prim = m.settings.data.plc
        new = plcs_from_list(lst, prim.name)
        seen = {(prim.ip, int(prim.port)): prim.name}
        for x in lst or []:
            n = norm_plc_name(x.get("name"))
            if not n:
                return {"ok": False, "msg": "PLC 이름을 입력하세요 (영문 대문자·숫자·_ , 예 MAIN)"}
            if n == norm_plc_name(prim.name):
                return {"ok": False, "msg": f"'{n}' 은 기본 PLC 이름과 같습니다"}
        if len(new) != len(lst or []):
            return {"ok": False, "msg": "PLC 이름이 겹칩니다"}
        for c in new:
            k = (c.ip, int(c.port))
            if k in seen:
                return {"ok": False, "msg": f"{c.name} 와 {seen[k]} 가 같은 {c.ip}:{c.port} 입니다. MC 포트는 보통 동시 접속 1개라 "
                                           f"다른 프로그램과 같이 쓰려면 담당자에게 포트를 하나 더 열어 달라고 하세요"}
            seen[k] = c.name
        old = {c.name: c for c in m.settings.data.plcs}
        m.settings.update_plcs([vars(c) for c in new])
        m.plc.sync(m.settings.data.plcs)
        for c in new:
            if c.allow_write and not getattr(old.get(c.name), "allow_write", False):
                m.plog.operator("PLC_WRITE_ALLOWED", f"{c.name} ({c.ip}:{c.port}) 쓰기 허용 켬", "WARNING")
        LOG.info("PLC", f"PLC 목록 저장: {', '.join(c.name for c in new) or '(추가 PLC 없음)'}")
        return {"ok": True, "msg": f"PLC 목록 저장 ({len(new)}대 추가)", "settings": m.settings.as_dict()}

    @_safe
    def plc_reconnect(self, name):
        m = self._m
        n = str(name or "").upper()
        if not n or n == m.plc.primary_name():
            return self.plc_connect()
        l, c = m.plc.link(n), m.plc.extra_cfg.get(n)
        l.close()
        return _res(l.connect(c))

    @_safe
    def plc_disconnect(self, name=""):
        """[해제] = 수동 해제. 자동 재연결 멈춤 → [연결] 누를 때만 다시 붙음"""
        m = self._m
        n = str(name or "").upper() or m.plc.primary_name()
        m.plc.link(n).close(manual=True)
        m.plog.operator("PLC_DISCONNECT", f"{n} PLC [해제] 버튼 - 자동 재연결 멈춤")
        return {"ok": True, "msg": f"{n} 해제됨 ([연결]을 누르면 다시 연결)"}

    @_safe
    def plc_read(self, dev):
        return {"ok": True, "value": self._m.plc.read(dev)}

    @_safe
    def plc_write(self, dev, val):
        ok = self._m.plc.write(dev, int(val))
        return {"ok": ok, "msg": f"{dev} ← {val}" if ok else "쓰기 실패 (미연결 또는 읽기 전용 PLC - 로그 확인)"}

    # ================================================================ K2 JOB 핸드셰이크
    @_safe
    def k2_check(self, rid, k2cfg):
        """저장 전 주소 검사"""
        from core.config import K2JobConfig, _filter
        from plc.k2_gateway import check_config
        errs = check_config(K2JobConfig(**_filter(K2JobConfig, k2cfg)), rid)
        return {"ok": not errs, "msg": "주소 검사 통과" if not errs else "; ".join(errs), "errors": errs}

    @_safe
    def k2_skip(self, rid, on):
        """JOB 했다치고 넘어가기 (로봇 실행 없이 바로 DONE). 앱 켜 있는 동안만"""
        ok, msg = self._m.k2.set_skip(rid, bool(on))
        return {"ok": ok, "msg": msg}

    @_safe
    def k2_jig(self, rid, color, state):
        """색별 지그 상태를 화면에서 고침 (WHITE/BLACK/BLUE, full/empty/check)"""
        ok, msg = self._m.k2.set_jig(rid, color, state)
        return {"ok": ok, "msg": msg}

    @_safe
    def k2_check_result(self, rid, result):
        """CHECK(Camera 1) 판정 결과를 화면에서 게시 (1 PASS, 2 NG, 3 ERROR)"""
        ok, msg = self._m.k2.check_result(rid, result)
        return {"ok": ok, "msg": msg}

    # ================================================================ 비전 카메라
    @property
    def _vis(self):
        """비전 탭이 보고 있는 카메라: main = 검사 카메라(D435), work = 작업 자리 카메라"""
        if getattr(self, "_vsel", "main") == "work":
            if not getattr(self._m, "vision2", None):
                raise ValueError("작업 자리 카메라를 준비하지 못했습니다 (로그 확인)")
            return self._m.vision2
        return self._m.vision

    @_safe
    def vision_guide_measure(self):
        """놓는 위치 보정: 재기만 (로봇 안 움직임). 작업 자리 카메라"""
        v = self._m.vision2
        if v is None:
            raise ValueError("작업 자리 카메라가 없습니다")
        return {"ok": True, "m": v.guide_measure()}

    @_safe
    def vision_guide_save(self, d):
        v = self._m.vision2
        if v is None:
            raise ValueError("작업 자리 카메라가 없습니다")
        v.save({k: x for k, x in (d or {}).items() if k.startswith("guide_") and k != "guide_cal"}, restart=False)
        return {"ok": True, "msg": "놓는 위치 보정 설정 저장", **v.state()}

    @_safe
    def vision_guide_cal(self, rid):
        cal = self._m.guide_calibrate(rid)
        return {"ok": True, "msg": f"캘리브레이션 저장: {cal['px_per_mm']} 픽셀/mm · 로봇은 제자리로 돌아옴", "cal": cal}

    # ---- 자동 설정: 진입 지점 이동 → 재기 → 캘리브레이션 → 다시 재기 (사람이 지켜볼 때만, [중단] 또는 전체 정지로 멈춤)
    _auto = None

    GUIDE_PICK = "SLIDE_END_PICK"          # 자동 설정 집기: JOB201 처럼 파워팩 슬라이드 끝에서 주움
    GUIDE_AUTO_VEL = 60                    # 자동 설정 집기·옮기기 속도 % (JOB201 과 같음)
    GUIDE_INSERT_VEL = 30                  # 홈에 넣으며 내려가는 마지막 직선만 천천히

    @_safe
    def vision_guide_auto(self, rid, name="TANK_INSERT", pick=False, put_back=True, auto_ref=True, only_move=False):
        if self._auto and self._auto.get("running"):
            return {"ok": False, "msg": "자동 설정이 이미 진행 중입니다"}
        if self._m.vision2 is None:
            raise ValueError("작업 자리 카메라가 없습니다")
        st = self._auto = {"running": True, "step": 0, "lines": [], "ok": False, "need_ref": False, "stop": threading.Event()}
        if pick and self.GUIDE_PICK not in self._m.projects.context(rid)["PT"]:
            self._auto = None
            return {"ok": False, "msg": f"{rid} 에 {self.GUIDE_PICK} 교시점이 없습니다"}
        threading.Thread(target=self._guide_auto, args=(rid, name, st, bool(pick), bool(put_back), bool(auto_ref), bool(only_move)), daemon=True, name="vision-guide-auto").start()
        return {"ok": True, "msg": "자동 설정 시작"}

    @_safe
    def vision_guide_auto_state(self):
        st = self._auto or {}
        return {"ok": True, **{k: v for k, v in st.items() if k != "stop"}}

    @_safe
    def vision_guide_teach(self, rid, name="TANK_INSERT"):
        """부품이 실제로 홈에 제대로 들어간 자리(손으로 맞춤, 흡착 켠 채)에서 툴 방향으로 '재는 높이'만큼 천천히 들어 올려
        그 화면을 정답 사진으로. → 보정은 '진짜로 들어간 자리'를 따라감 (교시 좌표·그린 네모가 아니라)"""
        from core.project import point_dir
        from program.palletizing import approach_of
        m, v = self._m, self._m.vision2
        if v is None:
            raise ValueError("작업 자리 카메라가 없습니다")
        if self._auto and self._auto.get("running"):
            raise ValueError("자동 설정이 진행 중입니다")
        pt = m.projects.context(rid)["PT"].get(name)
        if not pt or not pt.get("task"):
            raise ValueError(f"{name} 교시점이 없습니다")
        r = m.robots[rid]
        cur = r.current_p()
        if not cur:
            raise ValueError("로봇 현재 위치를 못 읽음")
        d = [cur[i] - pt["task"][i] for i in range(3)]
        if abs(d[0]) > 15 or abs(d[1]) > 15 or abs(d[2]) > 15:
            raise ValueError(f"로봇이 {name} 에서 너무 멉니다 (X {d[0]:+.1f} Y {d[1]:+.1f} Z {d[2]:+.1f} mm) - "
                             f"부품을 홈에 제대로 넣은 자리(15 mm 안)에서 누르세요")
        h = float(v.cfg.get("guide_meas_mm") or 0) or 100.0
        vel = int(v.cfg.get("guide_vel", 10))
        from core.vision_guide import STEP_HEIGHTS

        def lift(hh):
            up = [round(x, 3) for x in approach_of(list(cur), hh, point_dir(pt))]
            ok, msg = m.run_program(rid, "넣은 자리에서 정답 잡기", [normalize(
                {"type": "movel", "tpos": up, "vel": vel, "acc": vel, "label": f"넣은 자리에서 {hh:g} mm 들어 올림"})], False)
            if not ok:
                raise ValueError(f"들어 올리기 시작 못 함: {msg}")
            t0 = time.time()
            time.sleep(0.5)
            while m.runners[rid].running or r.owner:
                if time.time() - t0 > 60:
                    raise ValueError("들어 올리기가 너무 오래 안 끝남")
                time.sleep(0.2)
            err = (getattr(m.runners[rid], "state", None) or {}).get("error") or ""
            if err:
                raise ValueError(f"들어 올리기 실패: {err}")
            time.sleep(1.0)

        lows, zs = {}, {}                          # 넣으며 다시 잴 낮은 높이에서도 한 장씩 (12/16 Dan: 넣으면서 계속 추적) + 그때 툴 Z
        for hh in sorted(x for x in STEP_HEIGHTS if x < h - 1):
            lift(hh)
            lows[hh] = v._grab(5)
            p = r.current_p()
            if p:
                zs[hh] = p[2]
        lift(h)
        p = r.current_p()
        if p:
            zs[h] = p[2]
        n_alt0 = list(v.alt_names)
        g0 = v.guide_measure(settle=0.0) if v.ref is not None else {}
        same = (g0.get("ref") == "정답 사진" and (g0.get("part") or {}).get("score", 0) >= 0.85
                and max(float(g0.get("tone_diff") or 0), float(g0.get("tank_diff") or 0)) <= 70)
        if v.ref is not None and not same:
            # (12/15 19:50: 다른 색 사진과 맞은 것을 '같은 색'으로 보고 정답 사진을 바꾸며 다른 색들을 치웠음 → 기본 정답 사진과 같은 색일 때만 바꿈)
            # 지금 정답 사진과 잘 안 맞음 = 대개 다른 색 → 정답 사진은 그대로 두고 '다른 색' 정답 사진으로 추가 (네모 그대로)
            n_alt = v.add_alt_reference()
            new = [a for a in v.alt_names if a not in n_alt0]
            for hh, fr in lows.items():
                if new:
                    v.save_href(new[-1], hh, fr)
            if new and zs:
                v.save_href_z(new[-1], zs, [round(x, 3) for x in cur])
            LOG.info(rid, f"넣은 자리에서 {h:g} mm 들어 올려 '다른 색' 정답 사진 추가 (모두 {n_alt}장" + (f", {'·'.join(f'{x:g}' for x in lows)} mm 사진 같이" if lows and new else "") + ")")
            return {"ok": True, "msg": f"색이 달라 '다른 색' 정답 사진으로 추가했습니다 (모두 {n_alt}장) · 네모와 기존 정답 사진은 그대로", **v.state()}
        info = v.guide_auto_reference(taught=True, same_h=True)
        for hh, fr in lows.items():
            v.save_href("main", hh, fr)
        if zs:
            v.save_href_z("main", zs, [round(x, 3) for x in cur])
        g = v.guide_measure(settle=0.3)
        LOG.info(rid, f"넣은 자리({[round(x, 1) for x in cur[:3]]})에서 {h:g} mm 들어 올려 정답 사진 잡음 · 다시 재기 "
                      + (f"{g['ex']:+.1f}, {g['ey']:+.1f}px" if g.get("ok") else g.get("why", "")))
        return {"ok": True, "msg": f"정답 사진을 넣은 자리 기준으로 새로 잡음 (부품 일치 {info['score']}) · "
                                   f"이제 보정은 이 자리를 따라갑니다. 캘리브레이션이 없으면 6번을 하세요", **v.state()}

    @_safe
    def vision_guide_return(self, rid, name="TANK_INSERT"):
        """자동 설정이 멈춘 뒤 들고 있는 부품을 슬라이드 끝(SLIDE_END_PICK)에 다시 내려놓음.
        지금 자리 → 놓는 점 진입 지점(툴 방향 위로) → 경유점 → 슬라이드 진입 지점 → 내려가 흡착 풀기 → 진입 지점"""
        from program.pyfile import ProgramBuilder, via_set
        if self._auto and self._auto.get("running"):
            raise ValueError("자동 설정이 진행 중입니다")
        m = self._m
        PT = m.projects.context(rid)["PT"]
        gp = self.GUIDE_PICK
        if gp not in PT or name not in PT:
            raise ValueError(f"{gp} 또는 {name} 교시점이 없습니다")
        b = ProgramBuilder()
        b._zone = via_set(PT[name].get("via")) if "via" in PT[name] else ""
        b.speed(vel=self.GUIDE_AUTO_VEL, acc=self.GUIDE_AUTO_VEL)
        b.movel(b.approach(PT[name], 100.0), label=f"{name} 진입100 (위로)")
        b.movel(b.approach(PT[gp], 100.0), label=f"{gp} 진입100")
        b._add({"type": "movel", "tpos": list(PT[gp]["task"]), "vel": self.GUIDE_INSERT_VEL, "acc": self.GUIDE_INSERT_VEL, "label": gp})
        b.vacuum("off")
        b.wait(0.4, label="흡착 풀림 기다림")
        b.movel(b.approach(PT[gp], 100.0), label=f"{gp} 진입100")
        ok, msg = m.run_program(rid, "자동 설정: 부품 슬라이드에 되돌리기", [normalize(c) for c in b.commands], False)
        return {"ok": ok, "msg": "부품을 슬라이드에 되돌리는 중" if ok else msg}

    @_safe
    def vision_guide_auto_stop(self, rid):
        st = self._auto or {}
        if st.get("stop"):
            st["stop"].set()
        self._m.stop_program(rid)
        return {"ok": True, "msg": "자동 설정 중단 (로봇 정지)"}

    def _guide_auto(self, rid, name, st, pick=False, put_back=True, auto_ref=True, only_move=False):
        from program.pyfile import ProgramBuilder, via_set
        v, m = self._m.vision2, self._m
        stop = st["stop"]
        held = {"on": False}
        PT = m.projects.context(rid)["PT"]

        def wait_idle(limit=180):
            t0 = time.time()
            time.sleep(0.5)
            while m.runners[rid].running or m.robots[rid].owner:
                if stop.is_set():
                    return "중단함"
                if time.time() - t0 > limit:
                    return "동작이 너무 오래 안 끝남"
                time.sleep(0.2)
            return "중단함" if stop.is_set() else ""

        def run(b, what):
            ok, msg = m.run_program(rid, f"자동 설정: {what}", b.commands, False)
            if not ok:
                return f"{what} 시작 못 함: {msg}"
            e = wait_idle()
            if e:
                return e
            err = (getattr(m.runners[rid], "state", None) or {}).get("error") or ""
            return f"{what} 실패: {err}" if err else ""

        def builder(at):
            b = ProgramBuilder()
            b._zone = via_set(PT[at].get("via")) if "via" in PT[at] else ""   # 이미 그 점의 진입 지점에 있음
            b.speed(vel=self.GUIDE_AUTO_VEL, acc=self.GUIDE_AUTO_VEL)
            return b

        def say(step, t):
            st["step"] = step
            st["lines"].append(t)
            LOG.info("VISION", f"자동 설정 {step}: {t}")

        def halt(t, need_ref=False):
            if held["on"]:
                t += " · 부품은 흡착한 채 그 자리에 있습니다"
            st["lines"].append("✕ " + t)
            st["need_ref"] = need_ref
            st["held"] = bool(held["on"])
            st["why"] = t
            LOG.warn("VISION", f"자동 설정 멈춤: {t}")

        try:
            if pick:                                  # JOB201 5)번과 같은 순서: 슬라이드 끝에서 흡착 → 탱크 진입 지점
                gp = self.GUIDE_PICK
                say(1, f"{gp} 진입 지점으로 안전 이동")
                r = self.point_move_safe(rid, gp, True, False)     # 슬라이드는 진입 지점에서 멈춤 (재는 높이 없음)
                if not r.get("ok"):
                    return halt(f"이동 시작 못 함: {r.get('msg')}")
                e = wait_idle()
                if e:
                    return halt(e)
                say(1, f"슬라이드에서 파워팩 흡착 → {name} 진입 지점으로 (속도 {self.GUIDE_AUTO_VEL}%)")
                b = builder(gp)
                b.movel(PT[gp], label=gp)
                b.vacuum("on")
                b.wait(0.5, label="흡착 기다림")
                b.movel(b.approach(PT[gp], 100.0), label=f"{gp} 진입100")
                b.movel(b.approach(PT[name], 100.0), label=f"{name} 진입100")
                for c in self._meas_down(rid, name, force=True):
                    b._add(c)
                held["on"] = True
                e = run(b, "슬라이드에서 집기")
                if e:
                    return halt(e)
            else:
                say(1, f"{name} 진입 지점으로 안전 이동")
                r = self.point_move_safe(rid, name, True)
                if not r.get("ok"):
                    return halt(f"이동 시작 못 함: {r.get('msg')}")
                e = wait_idle()
                if e:
                    return halt(e)
            if only_move:                             # 1번 버튼: 집어서 재는 자리까지만 (재기·캘리브레이션은 안 함)
                say(1, f"{name} 위 재는 자리에 도착 · " + ("부품을 흡착한 채 멈춤" if pick else "멈춤"))
                st["ok"] = True
                return
            say(2, "흔들림이 멈출 때까지 대기 (1.5초)")
            time.sleep(1.5)
            say(3, "재기")
            g = v.guide_measure(settle=1.0)
            need = max(float(v.cfg.get("guide_min_score", 0.7)), 0.85)
            ps = (g.get("part") or {}).get("score", 0)
            from core.vision_guide import height_ok
            same_h = height_ok(v.cfg)
            if (not g.get("ok") or ps < need or not same_h) and auto_ref and v.cfg.get("guide_ref_taught") and same_h:
                st["lines"].append("   정답 사진이 '넣은 자리에서 잡기'로 찍은 것이라 자동으로 바꾸지 않음")
            elif (not g.get("ok") or ps < need) and auto_ref and same_h and v.ref is not None:
                # 같은 높이인데 안 맞음 = 대개 파워팩·탱크 색이 다름 → 네모는 그대로 두고 '다른 색' 정답 사진으로 추가
                st["lines"].append(f"   정답 사진과 안 맞음 (부품 일치 {ps}) → 색이 다른 것으로 보고 지금 화면을 '다른 색' 정답 사진으로 추가 (네모는 그대로)")
                n_alt = v.add_alt_reference()
                LOG.info("VISION", f"자동 설정: 다른 색 정답 사진 추가 (모두 {n_alt}장)")
                time.sleep(0.3)
                g = v.guide_measure(settle=0.3)
                ps = (g.get("part") or {}).get("score", 0)
            elif (not g.get("ok") or ps < need or not same_h) and auto_ref:
                st["lines"].append(f"   " + (f"정답 사진과 안 맞음 (부품 일치 {ps})" if same_h else f"재는 높이({v.cfg.get('guide_meas_mm', 0):g} mm)가 정답 사진 높이와 다름")
                                   + f" → 지금 자리({name} 위 재는 높이)를 정답으로 새로 잡음")
                info = v.guide_auto_reference()
                st["ref_moved"] = True          # 재는 높이·네모가 바뀜 → 캘리브레이션 다시
                st["lines"].append(f"   부품 찾음 (일치 {info['score']}, 크기 x{info['scale']}) · 부품 네모 옮김 · 예전 정답 사진은 '이전 기준'으로")
                time.sleep(0.3)
                g = v.guide_measure(settle=0.5)
                ps = (g.get("part") or {}).get("score", 0)
            if not height_ok(v.cfg):
                return halt("재는 높이가 정답 사진 높이와 다릅니다 - '정답 사진이 안 맞으면 새로 잡기'를 켜고 다시 하세요")
            if not g.get("ok") or ps < need:
                return halt(f"정답 사진과 잘 안 맞음 (부품 일치 {ps}, {need} 이상 필요). 이 색의 정답 사진이 없거나, 부품을 제대로 물지 않았거나(슬라이드에 부품이 없었거나), 높이가 다릅니다",
                            need_ref=bool(g.get("hole")))
            if max(abs(g["ex"]), abs(g["ey"])) > 60:
                return halt(f"정답 사진에서 너무 많이 벗어남 ({g['ex']:+.0f}, {g['ey']:+.0f} 픽셀). 위치·높이를 확인하세요")
            st["lines"].append(f"   화면 차이 {g['ex']:+.1f}, {g['ey']:+.1f} 픽셀 · 부품 일치 {ps} · {g.get('ref', '')}")
            if stop.is_set():
                return halt("중단함")
            old = v.cfg.get("guide_cal")
            mh = float(v.cfg.get("guide_meas_mm") or 0)
            keep = bool(old) and (old.get("h", -1) < 0 or abs(old["h"] - mh) < 0.5) \
                and (old.get("rot") or not v.cfg.get("guide_rot_on", True)) and not st.get("ref_moved")
            if keep:      # 픽셀↔mm 관계는 카메라·높이로 정해짐 → 색만 바뀌면 다시 안 함 (6번 버튼으로 언제든 다시)
                say(4, f"캘리브레이션: 이미 되어 있어 그대로 씀 ({old.get('px_per_mm')} 픽셀/mm" + (", 회전 포함" if old.get("rot") else "") + f" · {old.get('at', '')[11:16]})")
            else:
                say(4, "캘리브레이션 (로봇이 조금 움직였다가 제자리로)")
                cal = m.guide_calibrate(rid)
                st["lines"].append(f"   {cal['px_per_mm']} 픽셀/mm" + ("" if 2.5 <= cal["px_per_mm"] <= 6 else "  ← 보통 3~4 근처. 이상하면 다시 하세요"))
            if stop.is_set():
                return halt("중단함")
            say(5, "다시 재서 확인")
            time.sleep(0.5)
            g2 = v.guide_measure(settle=1.0)
            if not g2.get("ok"):
                return halt("다시 잰 결과를 못 찾음")
            st["lines"].append(f"   보정량 X {g2.get('dx_mm', 0):+.2f}  Y {g2.get('dy_mm', 0):+.2f} mm")
            if held["on"] and put_back:              # JOB201 과 같이 탱크에 넣음: 카메라로 재서 맞춘 뒤 내려감 (JOB 의 '카메라 보정'과 같은 길)
                say(6, f"탱크에 넣기: 재서 맞추고 → {name} 까지 내려가 흡착 풀기 → 진입 지점으로 올라옴")
                b = builder(name)
                b.vision_guide(PT[name], label=f"{name} 카메라 보정")
                b._add({"type": "movel", "tpos": list(PT[name]["task"]), "vel": self.GUIDE_INSERT_VEL, "acc": self.GUIDE_INSERT_VEL,
                        "guide": name, "label": f"{name} (보정 적용)"})
                b.vacuum("off")
                b.wait(0.4, label="흡착 풀림 기다림")
                b.movel(b.approach(PT[name], 100.0), label=f"{name} 진입100")
                e = run(b, "탱크에 넣기")
                if e:
                    return halt(e)
                held["on"] = False
            say(6, "끝. 이 값만큼 움직이면 홈에 맞게 됩니다. 놓는 점에 '카메라 보정'을 켜면 JOB 에서 씁니다"
                + (" · 부품은 흡착한 채 진입 지점에 있습니다" if held["on"] else ""))
            st["ok"] = True
        except Exception as e:
            halt(f"오류: {e}")
        finally:
            st["running"] = False

    def _meas_down(self, rid, name, force=False):
        if not force and not getattr(self, "_safe_meas", True):
            return []
        mp = self._m.guide_meas_pose(rid, name)
        if not mp:
            return []
        vel = int(self._m.vision2.cfg.get("guide_down_vel", 40))
        return [{"type": "movel", "tpos": mp, "vel": vel, "acc": vel, "label": f"{name} 재는 높이까지 천천히"}]

    @_safe
    def vision_guide_cal_clear(self):
        v = self._m.vision2
        v.save({"guide_cal": None}, restart=False)
        return {"ok": True, "msg": "캘리브레이션 지움", **v.state()}

    @_safe
    def vision_select(self, which):
        self._vsel = "work" if which == "work" else "main"
        return {"ok": True, "cam": self._vsel}

    @_safe
    def vision_state(self):
        return {"ok": True, "cam": getattr(self, "_vsel", "main"), **self._vis.state()}

    @_safe
    def vision_frame(self):
        return self._vis.frame_jpg()

    @_safe
    def vision_ref(self):
        return {"ok": True, "img": self._vis.ref_jpg()}

    @_safe
    def vision_drift(self):
        return {"ok": True, "drift": self._vis.drift()}

    @_safe
    def vision_refs(self):
        v = self._vis                      # cam = 어느 카메라의 사진인지 (화면이 카메라마다 새 사진을 따로 가려냄)
        return {"ok": True, "refs": v.ref_list(), "cam": "work" if v is self._m.vision2 else "main"}

    @_safe
    def vision_ref_combos(self):
        return {"ok": True, **self._vis.ref_combos(), "cam": "work" if self._vis is self._m.vision2 else "main"}

    @_safe
    def vision_ref_prev_to_alt(self, rid):
        n = self._vis.ref_prev_to_alt(rid)
        return {"ok": True, "msg": f"다른 색 기준으로 추가 (기준 모두 {n + 1}장)", **self._vis.state()}

    @_safe
    def vision_alt_remove(self, rid):
        n = self._vis.alt_remove(rid)
        return {"ok": True, "msg": f"빼서 '이전 기준'으로 옮김 (기준 모두 {n + 1}장)", **self._vis.state()}

    @_safe
    def vision_ref_set_combo(self, ids, pack, tank):
        self._vis.ref_set_combo(ids, pack, tank)
        return {"ok": True, "msg": "색 조합을 고쳤습니다"}

    @_safe
    def vision_refs_remove(self, ids):
        a = p = 0
        for rid in ids or []:
            if rid == "main":
                continue
            if str(rid).startswith("prev:"):
                self._vis.ref_prev_remove(rid); p += 1
            else:
                self._vis.alt_remove(rid); a += 1
        msg = []
        if a:
            msg.append(f"다른 색 {a}장 → '이전 기준'으로 옮김")
        if p:
            msg.append(f"이전 기준 {p}장 → reference_뺀것 폴더로 옮김")
        if "main" in (ids or []):
            msg.append("지금 쓰는 기준 사진은 빼지 않음 (다른 사진으로 바꾼 뒤 빼세요)")
        return {"ok": True, "msg": " · ".join(msg) or "뺀 사진 없음", **self._vis.state()}

    @_safe
    def vision_ref_restore(self, rid):
        self._vis.ref_restore(rid)
        return {"ok": True, "msg": "이 사진을 기준 사진으로 되돌렸습니다 (지금 것은 이전 기준으로 남김)", **self._vis.state()}

    @_safe
    def vision_ref_view(self, rid):
        return {"ok": True, "img": self._vis.ref_view(rid)}

    @_safe
    def vision_power(self, on):
        v = self._vis
        if on:
            v.start()
        else:
            v.stop()
        return {"ok": True, "msg": "카메라 켜는 중" if on else "카메라 끔"}

    @_safe
    def vision_save(self, cfg):
        self._vis.save(cfg)
        return {"ok": True, "msg": "비전 설정 저장", **self._vis.state()}

    @_safe
    def vision_props(self):
        return {"ok": True, "props": self._vis.props()}

    @_safe
    def vision_set_prop(self, name, value):
        ok, now = self._vis.set_prop(name, value)
        return {"ok": ok, "value": now, "msg": "" if ok else "이 카메라는 이 항목을 바꿀 수 없습니다"}

    @_safe
    def vision_capture(self, label):
        path = self._vis.capture(label)
        ds = " · 학습 사진에도 넣음" if self._vis.last_capture_ds else " (학습 사진은 기준 사진·네모가 있어야 들어감)"
        return {"ok": True, "msg": f"사진 저장: {os.path.basename(path)}{ds}", "counts": self._vis.counts()}

    @_safe
    def vision_samples(self):
        return {"ok": True, "items": self._vis.sample_list()}

    @_safe
    def vision_guide_photos(self):
        v = self._m.vision2
        return {"ok": True, "items": v.guide_photo_list() if v else []}

    @_safe
    def vision_guide_photo_remove(self, names):
        n = self._m.vision2.guide_photo_remove(names)
        return {"ok": True, "msg": f"{n}장을 뺐습니다 (지우지 않고 vision_work\\guide_photos_뺀것 으로 옮김)"}

    @_safe
    def vision_guide_photo_img(self, name, big=False):
        return {"ok": True, "img": self._m.vision2.guide_photo_img(name, 1280 if big else 200)}

    @_safe
    def vision_seg_train_state(self):
        return {"ok": True, **self._m.vision2.seg_trainer.state()}

    @_safe
    def vision_seg_train(self, epochs, model=""):
        self._m.vision2.seg_trainer.start(int(epochs), str(model or ""))
        return {"ok": True, "msg": "넣기 보정 학습 시작 (라인을 안 돌릴 때. 끝나면 지금보다 나을 때만 바꿈)"}

    @_safe
    def vision_seg_train_stop(self):
        self._m.vision2.seg_trainer.stop()
        return {"ok": True, "msg": "넣기 보정 학습 멈춤 (모델은 그대로)"}

    @_safe
    def vision_insert_img(self, stamp):
        return {"ok": True, "img": self._m.vision2.insert_img(stamp)}

    @_safe
    def vision_insert_mark(self, stamp, ok):
        return self._m.vision2.insert_mark(stamp, bool(ok))

    @_safe
    def vision_guide_photo_folder(self):
        d = os.path.join(self._m.vision2.dir, "guide_photos_boxed")
        os.makedirs(d, exist_ok=True)
        os.startfile(d)
        return {"ok": True, "msg": d}

    @_safe
    def vision_sample_img(self, sid, big=False):
        return {"ok": True, "img": self._vis.sample_img(sid, 1280 if big else 200)}

    @_safe
    def vision_sample_relabel(self, sid, label):
        nid = self._vis.sample_relabel(sid, label)
        return {"ok": True, "id": nid, "msg": "사진 종류를 바꿨습니다", "counts": self._vis.counts()}

    @_safe
    def vision_sample_remove(self, ids):
        n = self._vis.sample_remove(ids)
        return {"ok": True, "msg": f"{n}장을 뺐습니다 (지우지 않고 vision_data\\samples_예전 으로 옮김, 학습 사진도 같이)", "counts": self._vis.counts()}

    @_safe
    def vision_set_ref(self):
        self._vis.set_reference()
        return {"ok": True, "msg": "기준 사진 저장", **self._vis.state()}

    @_safe
    def vision_add_ref(self):
        n = self._vis.add_alt_reference()
        return {"ok": True, "msg": f"추가 기준 사진 저장 (모두 {n}장)", **self._vis.state()}

    @_safe
    def vision_pick_ref(self):
        """저장된 사진을 골라 기준 사진으로"""
        if self._window is None:
            return {"ok": False, "msg": "Studio 창에서만 고를 수 있습니다"}
        import webview
        d = os.path.join(self._vis.dir, "samples")
        os.makedirs(d, exist_ok=True)
        dlg = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        res = self._window.create_file_dialog(dlg, directory=d, allow_multiple=False,
                                              file_types=("Image files (*.png;*.jpg;*.jpeg;*.bmp)",))
        if not res:
            return {"ok": False, "msg": "취소"}
        path = res[0] if isinstance(res, (list, tuple)) else res
        self._vis.reference_from_file(path)
        return {"ok": True, "msg": f"기준 사진: {os.path.basename(path)}", **self._vis.state()}

    @_safe
    def vision_clear(self, kind):
        n = self._vis.clear_photos(kind)
        return {"ok": True, "msg": f"사진 {n}장을 휴지통으로 보냈습니다" if n else "지울 사진이 없습니다", **self._vis.state()}

    @_safe
    def vision_label(self, stamp, index, state):
        self._vis.label(stamp, index, state)
        return {"ok": True}

    @_safe
    def vision_label_ok(self, stamp):
        self._vis.label_ok(stamp)
        return {"ok": True, "msg": "라벨 확인"}

    @_safe
    def vision_dataset(self):
        return {"ok": True, "items": self._vis.dataset_list()}

    @_safe
    def vision_dataset_thumb(self, stamp):
        return {"ok": True, "img": self._vis.dataset_thumb(stamp)}

    @_safe
    def vision_dataset_view(self, stamp):
        return {"ok": True, **self._vis.dataset_view(stamp)}

    @_safe
    def vision_dataset_remove(self, stamps):
        n = self._vis.dataset_remove(stamps)
        return {"ok": True, "msg": f"{n}장을 학습에서 뺐습니다 (vision_data\\dataset_예전 으로 옮김)"}

    @_safe
    def vision_yolo_state(self):
        return {"ok": True, **self._vis.yolo_state()}

    @_safe
    def vision_train(self, epochs, only_reviewed):
        self._vis.train(int(epochs), bool(only_reviewed))
        return {"ok": True, "msg": "학습 시작 (끝나면 다음 판정부터 새 모델)"}

    @_safe
    def vision_train_stop(self):
        self._vis.trainer.stop()
        return {"ok": True, "msg": "학습 멈춤"}

    @_safe
    def vision_judge(self):
        """시험 판정: 결과를 화면에만 보여 줌 (PLC 에 보내지 않음)"""
        return {"ok": True, "result": self._vis.judge("시험")}

    @_safe
    def vision_folder(self):
        d = self._vis.dir
        os.makedirs(d, exist_ok=True)
        if os.name == "nt":
            os.startfile(d)
        return {"ok": True, "msg": d}

    @_safe
    def export_standalone(self, rid):
        """지금 프로젝트(저장된 설정·교시점·JOB 프로그램)를 Studio 없이 도는 단독 실행 폴더로 내보냄"""
        from core import standalone_export
        try:
            out = standalone_export.export(self._m, rid)
        except ValueError as e:
            return {"ok": False, "msg": f"Export 안 됨: {e}"}
        LOG.info(rid, f"단독 실행 스크립트 Export: {out}")
        if os.name == "nt" and not os.environ.get("INDY_NO_OPEN"):      # 시험·명령줄 실행에서는 탐색기 안 띄움
            try:
                os.startfile(out)
            except Exception:
                pass
        return {"ok": True, "msg": f"내보냄: {out}", "path": out}

    @_safe
    def k2_vplc_dump(self):
        dump = getattr(self._m.plc, "dump", None)
        return {"ok": dump is not None, "mem": dump() if dump else {}}

    @_safe
    def trigger_overlaps(self, draft=None):
        """'신호가 오면 동작' 기능(신호 매핑·신호 이름 동작·K2)끼리 겹침 경고. draft = 아직 저장 안 한 화면 값"""
        from core.trigger_check import find_overlaps
        return {"ok": True, "warnings": find_overlaps(self._m, draft)}

    @_safe
    def router_enable(self, on):
        if on:
            self._m.router.start()
        else:
            self._m.router.stop()
        self._m.settings.data.signal_router_enabled = bool(on)
        self._m.settings.save()
        return {"ok": True, "msg": "신호 감시 " + ("ON" if on else "OFF")}

    # ================================================================ 프로젝트 프로필
    def _proj(self, extra=None):
        P = self._m.projects
        d = {"ok": True, "list": P.list(), "active": P.active, "active_name": P.active_name(),
             "program_dir": core_config.program_dir(), "settings": self._m.settings.as_dict()}
        if P.active:
            pd = P.load()
            d.update({"meta": {"name": pd.get("name", ""), "description": pd.get("description", ""),
                               "created": pd.get("created", ""), "modified": pd.get("modified", "")},
                      "points": pd["points"], "io_names": pd["io_names"], "sequences": pd["sequences"],
                      "snapshots": P.snapshots(), "approach_mm": P.approach(pd)})
        if extra:
            d.update(extra)
        return d

    @_safe
    def project_get(self):
        return self._proj()

    @_safe
    def project_create(self, name, description="", mode="current", activate=True):
        """mode: current(지금 설정만) | blank(연결·안전만, PLC 연계 비움) | clone(활성 프로필 통째로)"""
        P = self._m.projects
        if mode == "clone" and not P.active:
            mode = "current"
        pid = P.create(name, description, self._m.settings.as_dict(),
                       copy_from=(P.active if mode == "clone" else None), blank_links=(mode == "blank"))
        msg = f"프로젝트 '{name}' 만듦"
        if activate:
            ok, m2 = self._m.activate_project(pid)
            msg += " · " + m2
            if not ok:
                return self._proj({"ok": False, "msg": msg})
        return self._proj({"msg": msg})

    @_safe
    def project_activate(self, pid):
        ok, msg = self._m.activate_project(pid)
        return self._proj({"ok": ok, "msg": msg})

    @_safe
    def project_archive(self, pid):
        dst = self._m.projects.archive(pid)
        try:
            shown = os.path.relpath(dst, core_config.BASE_DIR)
        except ValueError:            # Windows: 다른 드라이브(C: ↔ D:)면 상대경로 불가 → 전체 경로
            shown = dst
        return self._proj({"msg": f"보관함으로 옮김: {shown}"})

    @_safe
    def project_delete(self, pid):
        name = self._m.projects.delete(pid)
        LOG.info("PROJECT", f"프로필 삭제: {name}")
        return self._proj({"msg": f"프로필 삭제: {name}"})

    @_safe
    def project_meta(self, name, description):
        self._m.projects.update_meta(name, description)
        return self._proj({"msg": "저장"})

    @_safe
    def point_save(self, rid, point):
        self._m.projects.point_upsert(rid, point)
        if "approach_dir" in point or "via" in point:   # 진입 방향·경유가 바뀌면 순서 파일(.py) 다시 생성
            self._m.projects.regenerate()
        return self._proj({"msg": f"교시점 {point.get('name')} 저장"})

    @_safe
    def point_teach(self, rid, name):
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "미연결 - 연결한 뒤 교시하세요"}
        q = [round(x, 3) for x in r.current_q()]
        p = [round(x, 3) for x in r.current_p()]
        self._m.projects.point_teach(rid, name, q, p)
        LOG.info(rid, f"교시점 {name} 저장: {p}")
        return self._proj({"msg": f"{name} ← 현재 위치 (실수면 Ctrl+Z 또는 ⋯ → 되돌리기)", "taught": name})

    @_safe
    def point_undo(self, rid, name, redo=False):
        it = self._m.projects.point_undo(rid, name, bool(redo))
        LOG.info(rid, f"교시점 {name} {'다시 실행' if redo else '되돌리기'} → {it.get('task')}")
        return self._proj({"msg": f"{name} {'다시 실행' if redo else '되돌림'}: {[round(v, 1) for v in (it.get('task') or [])][:3]}"})

    @_safe
    def point_reorder(self, rid, names):
        self._m.projects.point_reorder(rid, list(names or []))
        return self._proj({"msg": "교시점 순서 저장"})

    @_safe
    def point_delete(self, rid, name):
        self._m.projects.point_delete(rid, name)
        return self._proj({"msg": f"{name} 삭제"})

    def _via_wrap(self, rid, name, cmds, at=0):
        """교시점 버튼 이동에 경유점 끼우기: 목표가 '경유' 점이면 들어갈 때, 지금 '경유' 점 근처(150 mm)에 있고
        목표가 아니면 나올 때 경유점을 거침"""
        P = self._m.projects
        pts = P.context(rid)["PT"]
        pt = pts.get(name) if hasattr(pts, "get") else pts[name]
        r = self._m.robots[rid]
        cmds = list(cmds)
        want = (pt or {}).get("via") or ""
        add = []
        cp = r.current_p() if r.connected else None
        if cp:                                         # 지금 다른 경유 구역 점 근처면 먼저 그 구역에서 나옴
            import math as _m
            for x in pts.values():
                xs = x.get("via") or ""
                if xs and xs != want and x.get("task") and _m.dist(cp[:3], x["task"][:3]) < r.VIA_NEAR_MM:
                    add.append({"type": "via", "dir": "out", "set": xs, "label": f"경유점 거쳐 나옴 ({x.get('name')} 근처)"})
                    break
        if want:
            add.append({"type": "via", "dir": "in", "set": want, "near": list(pt["task"][:3]) if pt.get("task") else None,
                        "label": f"경유점({'HOME 경유점' if want == '@home' else want}) 거쳐 {name} 쪽으로"})
        return cmds[:at] + add + cmds[at:]

    @_safe
    def point_move(self, rid, name, how="movej", dz=0):
        """교시점 확인 이동 (검증 후). movej=관절값, movel=직선, dz=위로 띄운 위치"""
        pt = self._m.projects.context(rid)["PT"][name]
        if how == "movej" and not dz:
            if not pt.get("joint"):
                return {"ok": False, "msg": f"{name}: 관절값 없음 (교시 안 됨)"}
            c = {"type": "movej", "jpos": pt["joint"], "label": name}
        else:
            if not pt.get("task"):
                return {"ok": False, "msg": f"{name}: 좌표 없음 (교시 안 됨)"}
            t = list(pt["task"])
            t[2] += float(dz or 0)
            c = {"type": "movel", "tpos": t, "label": f"{name} +Z{dz}" if dz else name}
        return _res(self._m.run_program(rid, f"point:{name}", [normalize(x) for x in self._via_wrap(rid, name, [c])], False))

    @_safe
    def io_names_save(self, io_names):
        self._m.projects.io_save(io_names)
        return self._proj({"msg": "신호 이름 저장"})

    @_safe
    def seq_save(self, name, seq, orig=""):
        fn = self._m.projects.seq_save(name, seq, orig)
        return self._proj({"msg": f"저장 → {fn}", "file": fn})

    @_safe
    def seq_delete(self, name):
        self._m.projects.seq_delete(name)
        return self._proj({"msg": f"순서 {name} 삭제"})

    @_safe
    def seq_run(self, rid, name, upto=None, start=None):
        return _res(self._m.run_sequence(rid, name, upto, start))

    @_safe
    def seq_progress_reset(self, rid):
        return _res(self._m.seq_progress_reset(rid))

    # ------------------------------------------------ 백업 저장/불러오기 · 내보내기/가져오기
    @_safe
    def project_snapshot_save(self, memo=""):
        fn = self._m.projects.snapshot_save(memo or "")
        LOG.info("PROJECT", f"백업 저장: {fn}")
        return self._proj({"msg": f"백업 저장: {fn}"})

    @_safe
    def project_snapshot_delete(self, fn):
        name = self._m.projects.snapshot_delete(fn)
        LOG.info("PROJECT", f"백업 삭제: {name}")
        return self._proj({"msg": f"백업 삭제: {name}"})

    @_safe
    def project_snapshot_restore(self, fn):
        why = self._m.busy_reason()
        if why:
            return {"ok": False, "msg": f"{why} - 멈춘 뒤 불러오세요"}
        auto = self._m.projects.snapshot_restore(fn)
        ok, msg = self._m.activate_project(self._m.projects.active)   # 설정 다시 적용
        LOG.info("PROJECT", f"백업 불러옴: {fn} (이전 상태는 {auto})")
        return self._proj({"ok": ok, "msg": f"불러옴: {fn} · 이전 상태 자동 백업 {auto}" + ("" if ok else f" · {msg}")})

    def _dialog(self, save, default_name=""):
        if self._window is None:
            return None
        import webview
        FD = getattr(webview, "FileDialog", None)
        dlg = (getattr(FD, "SAVE", None) if save else getattr(FD, "OPEN", None)) or \
              (webview.SAVE_DIALOG if save else webview.OPEN_DIALOG)
        kw = {"directory": os.path.join(core_config.BASE_DIR, "projects"),
              "file_types": ("Indy Studio 프로젝트 (*.json)", "All files (*.*)")}
        if save:
            kw["save_filename"] = default_name
        else:
            kw["allow_multiple"] = False
        res = self._window.create_file_dialog(dlg, **kw)
        if not res:
            return ""
        return res[0] if isinstance(res, (list, tuple)) else res

    @_safe
    def project_export(self, path=""):
        P = self._m.projects
        if not P.active:
            return {"ok": False, "msg": "활성 프로젝트가 없습니다"}
        from datetime import datetime
        default = f"{P.active}_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
        if not path:
            path = self._dialog(True, default)
            if path == "":
                return {"ok": False, "msg": "취소"}
            if path is None:                     # 브라우저 모드: projects/_export/ 에 저장
                d = os.path.join(core_config.BASE_DIR, "projects", "_export")
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, default)
        P.export_to(path)
        return self._proj({"msg": f"내보냄: {path}"})

    @_safe
    def project_import(self, path=""):
        if not path:
            path = self._dialog(False)
            if not path:
                return {"ok": False, "msg": "취소" if path == "" else "파일 경로를 입력하세요"}
        pid = self._m.projects.import_from(path)
        return self._proj({"msg": f"가져옴 → 새 프로필 '{pid}' (사용하려면 [사용])"})

    @_safe
    def project_approach(self, mm, apply_all=True):
        n = self._m.projects.set_approach(mm, bool(apply_all))
        return self._proj({"msg": f"진입 높이 {float(mm):g} mm" + (f" · 순서 {n}개 단계를 일괄 적용으로 바꿈" if n else "")})

    @_safe
    def point_move_up(self, rid, name):
        """교시점 위 '진입 높이' 지점으로 직선 이동 (점별 진입 높이 우선)"""
        from core.project import point_approach, point_dir
        from program.palletizing import approach_of
        P = self._m.projects
        pt = P.context(rid)["PT"][name]
        if not pt.get("task"):
            return {"ok": False, "msg": f"{name}: 좌표 없음 (교시 안 됨)"}
        up = point_approach(pt, P.approach(P.load()))
        mode = point_dir(pt)
        c = {"type": "movel", "tpos": approach_of(list(pt["task"]), up, mode),
             "label": f"{name} {'툴 방향 ' if mode == 'tool_z' else ''}진입 {up:g}"}
        return _res(self._m.run_program(rid, f"point:{name}", [normalize(x) for x in self._via_wrap(rid, name, [c])], False))

    @_safe
    def point_move_up_joint(self, rid, name):
        """교시점 위 진입 높이 지점으로 '관절 이동' (IK, 시작값 = 교시 관절값).
        위쪽이 도달 불가면 교시점 위 20 mm 까지 10 mm 씩 낮춰서 감 (실제 높이 표시)"""
        from core.project import point_approach, point_dir
        from program.pyfile import MIN_APPROACH_MM
        from program.palletizing import approach_dir, approach_of
        P = self._m.projects
        pt = P.context(rid)["PT"][name]
        if not pt.get("task") or not pt.get("joint"):
            return {"ok": False, "msg": f"{name}: 교시 안 됨 (좌표·관절값 필요)"}
        up = point_approach(pt, P.approach(P.load()))
        tgt = list(pt["task"])
        if point_dir(pt) == "tool_z":
            c = {"type": "movej", "jpos": list(pt["joint"]), "ik_tpos": approach_of(tgt, up, "tool_z"),
                 "ik_dir": approach_dir(tgt, "tool_z"), "ik_h": up, "ik_min_h": min(up, MIN_APPROACH_MM),
                 "label": f"{name} 툴 방향 진입 {up:g} (관절)"}
            ok, msg = self._m.run_program(rid, f"pointup:{name}", [normalize(x) for x in self._via_wrap(rid, name, [c])], False)
            return {"ok": ok, "msg": msg}
        above = list(tgt)
        above[2] += up
        c = {"type": "movej", "jpos": list(pt["joint"]), "ik_tpos": above, "ik_ref_z": tgt[2],
             "ik_min_z": tgt[2] + min(up, MIN_APPROACH_MM), "label": f"{name} 위 {up:g} (관절)"}
        ok, msg = self._m.run_program(rid, f"pointup:{name}", [normalize(x) for x in self._via_wrap(rid, name, [c])], False)
        run = self._m.runners[rid].state
        return {"ok": ok, "msg": msg}

    @_safe
    def point_move_safe(self, rid, name, above=False, meas=True):
        """안전 이동: 수직 상승 → 목표 위까지 관절 이동 → 수직 하강 (높이 = 진입 높이).
        지금 '툴 Z' 교시점(예: 슬라이드 끝 집기)에 있으면 수직 상승 대신 먼저 그 점의 툴 방향으로 빠진다.
        above=True: 마지막 하강 없이 진입 지점에서 멈춤 (놓는 위치 보정 1단계)"""
        self._safe_above = bool(above)
        self._safe_meas = bool(meas)           # above 일 때 '재는 높이'까지 더 내려감 (놓는 점만. 슬라이드 집기 등은 False)
        from core.project import safe_move_cmds
        P = self._m.projects
        pt = P.context(rid)["PT"][name]
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "로봇 미연결"}
        from core.project import find_safe_z, point_approach
        from program.pyfile import MIN_APPROACH_MM
        if not pt.get("task") or not pt.get("joint"):
            return {"ok": False, "msg": f"{name}: 교시 안 됨 (좌표·관절값 필요)"}
        up = point_approach(pt, P.approach(P.load()))
        cur_p, cur_q = r.current_p(), r.current_q()
        from core.project import point_dir
        pre, pre_note = self._tool_exit_pre(rid, name, cur_p, cur_q)
        if pre is False:
            return {"ok": False, "msg": pre_note}
        if pre:
            cur_p, cur_q = pre["tpos"], pre.pop("_q", None)
        if point_dir(pt) == "tool_z":
            return self._safe_tool(rid, name, pt, up, cur_p, cur_q, pre, pre_note)
        tgt_z = float(pt["task"][2])
        want = cur_p[2] if cur_p[2] >= tgt_z + up else max(cur_p[2], tgt_z) + up
        note = ""
        kin = getattr(r.validator, "kin", None)
        safe_z = None
        if kin is not None:
            safe_z, _ = find_safe_z(kin, cur_p, cur_q, pt, want, tgt_z + min(up, MIN_APPROACH_MM))
            if safe_z is None:
                return {"ok": False, "msg": f"{name}: 진입 높이를 교시점 위 {min(up, MIN_APPROACH_MM):g} mm 까지 낮춰도 "
                                            f"도달할 수 없습니다 (IK 해 없음) → 교시점을 로봇 쪽으로 다시 잡거나 [관절 이동]"}
            if safe_z < want - 0.5:
                note = f" · 진입 높이 {want - tgt_z:.0f}→{safe_z - tgt_z:.0f}mm 로 낮춤 (원래 높이 Z{want:.0f} 도달 불가)"
                LOG.warn(rid, f"안전 이동 {name}: 진입 높이 Z{want:.0f}→Z{safe_z:.0f} 로 낮춤 (위쪽 도달 불가)")
        cmds = safe_move_cmds(name, pt, cur_p, up, safe_z)
        at = 1 if cmds and cmds[0]["type"] == "movel" and len(cmds) == 3 else 0
        if above:
            cmds = cmds[:-1]                       # 진입 지점에서 멈춤
            sz = safe_z if safe_z is not None else cmds[-1]["ik_tpos"][2]
            if sz > tgt_z + up + 1.0:              # 더 높이 지나왔으면 진입 높이까지 내려와 멈춤 (JOB 의 진입 지점과 같은 높이)
                a = list(pt["task"]); a[2] = tgt_z + up
                cmds.append({"type": "movel", "tpos": a, "label": f"안전: {name} 위 {up:g} (진입 지점)"})
            cmds += self._meas_down(rid, name)
        cmds = self._via_wrap(rid, name, cmds, at)
        if pre:
            cmds = [pre] + cmds
        ok, msg = self._m.run_program(rid, f"safe:{name}", [normalize(c) for c in cmds], False)
        return {"ok": ok, "msg": msg + (note + pre_note if ok else "")}

    @_safe
    def via_move_safe(self, rid, q, label="", vset=""):
        """경유점 위치 확인용 안전 이동 (경유 속도): (툴 Z 교시점에 있으면 툴 방향 이탈) → (경유점이 더 높으면 수직 상승)
        → 경유점 관절값으로 관절 이동. 실행 전 사전검증은 run_program 이 함"""
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "로봇 미연결"}
        try:
            q = [float(x) for x in q]
        except (TypeError, ValueError):
            q = []
        if len(q) != 6:
            return {"ok": False, "msg": "경유점 관절값 6개가 필요합니다"}
        label = str(label or "경유점")
        cur_p, cur_q = r.current_p(), r.current_q()
        pre, note = self._tool_exit_pre(rid, "", cur_p, cur_q)
        if pre is False:
            return {"ok": False, "msg": note}
        cmds = []
        if pre:
            cur_p, cur_q = pre["tpos"], pre.pop("_q", None) or cur_q
            cmds.append(pre)
        kin = getattr(r.validator, "kin", None)
        pv = kin.fk(q) if kin is not None else None
        if pv and cur_p and pv[2] - cur_p[2] > 1.0:
            # 경유점이 더 높으면 먼저 수직 상승 (최대 진입 높이만큼, 도달 가능한 높이까지만 - 지그·팔레트에서 빠지는 용도)
            from core.executor import ik_search
            from core.safety import Check
            P = self._m.projects
            dz = min(pv[2] - cur_p[2], P.approach(P.load()) if P.active else 100.0)
            while dz >= 10.0:
                lift = list(cur_p[:6])
                lift[2] = cur_p[2] + dz
                if r.validator.workspace_ok(lift, Check()) and ik_search(kin, lift, [cur_q])[0] is not None:
                    cmds.append({"type": "movel", "tpos": lift, "label": f"안전: 수직 상승 {dz:.0f}mm"})
                    note += f" · 수직 상승 {dz:.0f}mm 후"
                    break
                dz -= 10.0
        vel, acc = r.via_speed(str(vset or "@home"))
        cmds.append({"type": "movej", "jpos": q, "vel": vel, "acc": acc,
                     "label": f"{label} (경유 속도 {vel}%)"})
        ok, msg = self._m.run_program(rid, f"via:{label}", [normalize(x) for x in cmds], False)
        return {"ok": ok, "msg": msg + (note if ok else "")}

    def _tool_exit_pre(self, rid, name, cur_p, cur_q):
        """지금 '툴 Z' 교시점에 있으면 그 점의 툴 방향으로 빠지는 명령. → (명령|None, 메모) / (False, 오류)"""
        from core.project import at_tool_point, point_approach, tool_exit
        from program.pyfile import MIN_APPROACH_MM
        P = self._m.projects
        src = at_tool_point(cur_p, P.context(rid)["PT"], exclude=name)
        if src is None:
            return None, ""
        r = self._m.robots[rid]
        up = point_approach(src, P.approach(P.load()))
        cmd, e, q, h = tool_exit(getattr(r.validator, "kin", None), cur_p, cur_q, src, up, min(up, MIN_APPROACH_MM))
        if cmd is None:
            return False, (f"{src.get('name')} 에서 툴 방향으로 {min(up, MIN_APPROACH_MM):g} mm 도 빠질 수 없습니다 (IK 해 없음) "
                           f"→ 조그로 빼낸 뒤 다시 하세요")
        cmd["_q"] = q
        LOG.info(rid, f"안전 이동 {name}: 지금 {src.get('name')}(툴 Z 점) 위치 → 툴 방향 {h:g}mm 이탈부터")
        return cmd, f" · {src.get('name')} 에서 툴 방향 {h:g}mm 이탈 후 이동"

    def _safe_tool(self, rid, name, pt, up, cur_p, cur_q, pre=None, pre_note=""):
        """안전 이동 (툴 방향 진입 점)"""
        from core.project import find_safe_tool, safe_move_tool_cmds
        from program.pyfile import MIN_APPROACH_MM
        r = self._m.robots[rid]
        kin = getattr(r.validator, "kin", None)
        h, note = up, ""
        if kin is not None:
            h, _ = find_safe_tool(kin, cur_p, cur_q, pt, up, min(up, MIN_APPROACH_MM))
            if h is None:
                return {"ok": False, "msg": f"{name}: 툴 방향 진입 거리를 {min(up, MIN_APPROACH_MM):g} mm 까지 낮춰도 "
                                            f"도달할 수 없습니다 (IK 해 없음) → 교시점을 다시 잡거나 진입 방향을 '수직 위'로"}
            if h < up - 0.5:
                note = f" · 툴 방향 진입 {up:.0f}→{h:.0f}mm 로 낮춤 (원래 거리 도달 불가)"
                LOG.warn(rid, f"안전 이동 {name}: 툴 방향 진입 {up:.0f}→{h:.0f}mm 로 낮춤")
        cmds = safe_move_tool_cmds(name, pt, cur_p, h)
        at = 1 if cmds and cmds[0]["type"] == "movel" and len(cmds) == 3 else 0
        if getattr(self, "_safe_above", False):
            cmds = cmds[:-1]                       # 진입 지점에서 멈춤 (놓는 위치 보정)
            cmds += self._meas_down(rid, name)
        cmds = self._via_wrap(rid, name, cmds, at)
        if pre:
            cmds = [pre] + cmds
        ok, msg = self._m.run_program(rid, f"safe:{name}", [normalize(c) for c in cmds], False)
        return {"ok": ok, "msg": msg + (note + pre_note if ok else "")}

    # ================================================================ TCP (흡착 파이프 끝)
    @_safe
    def tcp_save(self, rid, tcp):
        """TCP 저장. 교시점은 관절값 그대로 두고 좌표만 새 TCP 기준으로 자동 환산"""
        import json as _json
        from core.tcp import norm_tcp
        v = norm_tcp(tcp)
        if any(abs(x) > 500 for x in v[:3]) or any(abs(x) > 360 for x in v[3:]):
            return {"ok": False, "msg": "TCP 값 범위: X/Y/Z ±500 mm, U/V/W ±360°"}
        i = [x.rid for x in self._m.settings.data.robots].index(rid)
        d = _json.loads(_json.dumps(self._m.settings.as_dict()["robots"][i]))
        old = d.get("tcp")
        d["tcp"] = v
        ok, msg = self._m.apply_robot_config(rid, d)
        if not ok:
            return {"ok": False, "msg": msg}
        LOG.info(rid, f"TCP {old} → {v}")
        P = self._m.projects
        if P.active:
            P.load()                                   # 교시점 좌표 환산
            try:
                P.regenerate()
            except Exception:
                pass
        return self._proj({"msg": f"TCP 저장 {v} · 교시점 좌표는 새 기준으로 환산됨 (관절값·실제 위치 그대로)"})

    @_safe
    def tcp_pivot(self, rid, action="add"):
        """피벗(4점) 측정: 파이프 끝을 한 점(뾰족한 핀 등)에 대고 자세만 바꿔 기록 → TCP 위치 계산.
        action: add(현재 자세 기록) / clear / calc"""
        from core.tcp import pivot_solve
        store = self.__dict__.setdefault("_pivot", {})
        lst = store.setdefault(rid, [])
        r = self._m.robots[rid]
        if action == "clear":
            lst.clear()
            return {"ok": True, "n": 0, "msg": "기록 지움"}
        if action == "add":
            if not r.connected:
                return {"ok": False, "msg": "로봇 미연결"}
            pf = r.flange_p()
            if lst and max(abs(((pf[3 + i] - lst[-1][3 + i]) + 180) % 360 - 180) for i in range(3)) < 5:
                return {"ok": False, "n": len(lst), "msg": "직전 기록과 자세가 거의 같습니다 - 손목을 15° 이상 기울여서 다시"}
            lst.append(pf)
            return {"ok": True, "n": len(lst), "msg": f"{len(lst)}번째 자세 기록" + (" (4개 이상이면 [계산])" if len(lst) < 4 else "")}
        if len(lst) < 4:
            return {"ok": False, "n": len(lst), "msg": f"자세 {len(lst)}개 - 4개 이상 필요"}
        t, P, rms = pivot_solve(lst)
        if t is None:
            return {"ok": False, "n": len(lst), "msg": "자세 차이가 너무 작습니다 - 여러 방향으로 크게 기울여서 다시 기록"}
        warn = "" if rms <= 1.0 else f" · 오차 {rms} mm 가 큽니다 - 끝이 점에서 떨어졌는지 확인 후 다시"
        return {"ok": True, "n": len(lst), "tcp_xyz": t, "point": P, "rms": rms,
                "msg": f"계산: TCP X{t[0]} Y{t[1]} Z{t[2]} (오차 {rms} mm){warn} → 값 확인 후 [TCP 저장]"}

    @_safe
    def tcp_test(self, rid, deg=10, vel=10):
        """TCP 확인 동작: 지금 위치에서 끝점은 그대로 두고 툴 X·Y 로 ±deg° 기울이고 툴 Z 로 ±2×deg° 돌린 뒤 원위치.
        끝점이 한 점에 머물면 TCP 가 맞음. 실행 전 전체 검증, 느린 속도"""
        from core.tcp import tilt_poses
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "로봇 미연결"}
        deg = max(3.0, min(20.0, float(deg)))
        vel = max(3, min(30, int(vel)))
        p0 = r.current_p()
        cmds = [{"type": "comment", "text": f"TCP 확인 동작 (TCP {r.tcp})"}]
        for name, t in tilt_poses(p0, deg, deg * 2):
            cmds.append({"type": "movel", "tpos": [round(v, 4) for v in t], "vel": vel, "acc": vel, "label": f"TCP 확인: {name}"})
            cmds.append({"type": "wait", "sec": 0.5})
        ok, msg = self._m.run_program(rid, "tcp_test", [normalize(c) for c in cmds], False)
        return {"ok": ok, "msg": (f"TCP 확인 동작 시작: 끝점 Z{p0[2]:.0f} 에서 ±{deg:g}° 기울이기·±{deg * 2:g}° 돌리기 → 끝이 한 점에 머물면 TCP 맞음"
                                  if ok else msg)}

    @_safe
    def tcp_ctrl_info(self, rid):
        """컨트롤러(Conty)에 설정된 툴 프레임 (참고용 - 앱 TCP 와 이중 적용 확인)"""
        r = self._m.robots[rid]
        if not r.connected:
            return {"ok": False, "msg": "로봇 미연결"}
        fn = getattr(r.indy, "get_tool_frame_list", None)
        if fn is None:
            return {"ok": True, "info": "가상 로봇 - 컨트롤러 툴 설정 없음"}
        try:
            return {"ok": True, "info": str(fn())[:600]}
        except Exception as e:
            if "UNIMPLEMENTED" in str(e):
                return {"ok": True, "info": "이 컨트롤러 버전은 툴 설정 읽기를 지원하지 않습니다. 확인 방법: Studio TCP 를 0 으로 둔 채 "
                                            "[툴] 조그 W 를 미세로 짧게 → 플랜지 중심이 제자리에서 돌면 컨트롤러 툴 = 0 (정상), "
                                            "파이프 끝이 제자리면 컨트롤러에 이미 파이프 길이가 들어가 있음"}
            return {"ok": True, "info": f"읽기 실패: {e}"}

    # ================================================================ 공정 로그
    @_safe
    def proclog_get(self, since=0, level="INFO", day=""):
        P = self._m.plog
        from core.process_log import HMI_LAYOUT, HMI_WORDS, offset_device, word_device_ok
        c = self._m.settings.data.proclog
        evs = [e for e in P.read_day(day) if e["seq"] > int(since or 0)][-500:] if day else P.events(int(since or 0), 500, level)
        end = offset_device(c.hmi_base, HMI_WORDS - 1) if word_device_ok(c.hmi_base) else "?"
        return {"ok": True, "events": evs, "status": P.status(), "days": P.days(),
                "cfg": self._m.settings.as_dict()["proclog"],
                "layout": [{"off": o, "dev": offset_device(c.hmi_base, o) if word_device_ok(c.hmi_base) else "",
                            "name": n, "desc": d} for o, n, d in HMI_LAYOUT], "range": f"{c.hmi_base}~{end}"}

    @_safe
    def proclog_save(self, cfg):
        from core.process_log import word_device_ok, HMI_WORDS
        if cfg.get("hmi_enabled") and not word_device_ok(str(cfg.get("hmi_base", ""))):
            return {"ok": False, "msg": f"시작 주소 {cfg.get('hmi_base')} 는 워드 디바이스(D/W/R/ZR)여야 합니다"}
        old = self._m.settings.data.proclog
        new = self._m.settings.update_proclog(cfg)
        self._m.plog.apply_http()
        if (old.hmi_enabled, old.hmi_ip, old.hmi_port, old.hmi_base, old.hmi_plc) != (new.hmi_enabled, new.hmi_ip, new.hmi_port, new.hmi_base, new.hmi_plc):
            self._m.plog.operator("PROCLOG_CONFIG", f"메인 컨트롤 전달 {'켜짐' if new.hmi_enabled else '꺼짐'} "
                                                    f"{new.hmi_ip}:{new.hmi_port} {new.hmi_base}부터 {HMI_WORDS}워드")
        return {"ok": True, "msg": "공정 로그 설정 저장", "settings": self._m.settings.as_dict()}

    @_safe
    def proclog_hmi_test(self, cfg):
        return _res(self._m.plog.hmi_test(cfg))

    @_safe
    def proclog_export(self, day=""):
        fn = self._m.plog.export_csv(day or None)
        return {"ok": True, "msg": f"CSV 저장: {fn}", "file": fn}

    @_safe
    def proclog_clear(self, code, device):
        ok = self._m.plog.clear_alarm(code, device)
        return {"ok": ok, "msg": "알람 확인·해제" if ok else "이미 해제됨"}

    @_safe
    def proclog_note(self, text):
        """작업자 메모 (예: '센서 케이블 다시 꽂음') - 나중에 로그에서 조치 내용 확인"""
        t = str(text or "").strip()
        if not t:
            return {"ok": False, "msg": "메모를 입력하세요"}
        self._m.plog.operator("OPERATOR_NOTE", t)
        return {"ok": True, "msg": "메모 기록"}


    # ================================================================ 래더 AI 대화 (래더 뷰어 폴더의 도구, PLC 쓰기 없음)
    def _ladder(self):
        if getattr(self, "_lad", None) is None:
            from core.ladder_chat import LadderChat
            self._lad = LadderChat()
        return self._lad

    @_safe
    def ladder_status(self):
        return self._ladder().status()

    @_safe
    def ladder_save_cfg(self, cfg):
        from core import ladder_chat
        c = ladder_chat.load_cfg()
        c.update({k: str(v) for k, v in (cfg or {}).items() if k in ladder_chat.DEFAULT})
        ladder_chat.save_cfg(c)
        return {"ok": True, "msg": "래더 AI 설정 저장"}

    @_safe
    def ladder_send(self, message, session="", provider="", model=""):
        return self._ladder().send(message, session, provider, model)

    @_safe
    def ladder_poll(self, job, since=0):
        return self._ladder().poll(job, int(since or 0))

    @_safe
    def ladder_cancel(self, job):
        return self._ladder().cancel(job)

    # ================================================================ 래더 뷰어 (Studio 안 탭) · PLC에 들어 있는 프로그램 읽기 (쓰기 없음)
    def _lvh(self):
        if getattr(self, "_lv", None) is None:
            from core.ladder_viewer_host import LadderViewerHost
            self._lv = LadderViewerHost()
        return self._lv

    @_safe
    def ladder_viewer_open(self):
        """래더 뷰어 서버를 켜고(이미 켜져 있으면 그대로) 주소를 준다"""
        return self._lvh().ensure()

    @_safe
    def ladder_plc_status(self):
        r = self._lvh().call("/api/plc/status")
        return dict(r, ok=r.get("ok", True))

    @_safe
    def ladder_plc_read(self):
        """PLC30 프로그램 메모리의 프로그램·파라미터를 MC 파일 읽기로 가져와 본 파일과 비교 (PLC 쓰기 없음)"""
        r = self._lvh().call("/api/plc/read", {})
        if not r.get("ok"):
            r["msg"] = r.get("error") or r.get("msg") or "PLC 읽기 실패"
        return r

    @_safe
    def ladder_plc_base(self, start_work=True):
        """최근 PLC 읽기와 똑같은 .gxw(프로그램+파라미터)를 래더 AI 본 파일로 정하고 작업본을 거기서 다시 시작"""
        r = self._lvh().call("/api/plc/base", {"start_work": bool(start_work)})
        if not r.get("ok"):
            r["msg"] = r.get("error") or r.get("msg") or "본 파일 맞추기 실패"
        return r

    @_safe
    def ladder_plc_select(self, plc_id):
        """래더 탭에서 볼 PLC 바꾸기 (값 읽기·화면만, 쓰기 없음)"""
        r = self._lvh().call("/api/plc/select", {"plc": str(plc_id or "")})
        if not r.get("ok"):
            r["msg"] = r.get("error") or r.get("msg") or "PLC 바꾸기 실패"
        return r

    @_safe
    def ladder_plc_discover(self, ranges=""):
        """[래더] 탭 'PLC 찾기': 같은 네트워크(/24)에서 미쓰비시 PLC를 찾는다. 접속 확인과 MC 읽기(SM400·CPU 형명)만,
        쓰기 없음. 로봇·이 PC에는 MC 시험을 보내지 않고, Studio가 연결 중인 PLC 포트는 건너뛴다"""
        from plc.discover import discover
        cfg = self._m.settings.data.plc
        known = {r.ip: f"로봇 {r.rid}" for r in self._m.settings.data.robots}
        skip = (cfg.ip, int(cfg.port)) if self._m.plc.connected and not getattr(self._m.plc, "is_virtual", False) else None
        st = self._lvh().call("/api/plc/status")
        listed = {p.get("host"): p for p in st.get("plcs", [])}
        extra = sorted({int(p.get("port") or 0) for p in listed.values() if p.get("port")} | {1028, 5100, 5101, 5102})
        r = discover(ranges, int(cfg.port), cfg.plctype, skip, known, extra_ports=extra)
        rows = []
        for f in r["found"]:
            if not f["is_plc"]:
                continue
            mc = f["mc"][0] if f["mc"] else {}
            have = listed.get(f["ip"])
            rows.append({"ip": f["ip"], "open": f["open"], "melsoft": f["melsoft"], "cpu": mc.get("cpu", ""),
                         "mc_port": mc.get("port", 0), "mc_ports": [m["port"] for m in f["mc"]],
                         "connected_port": f.get("connected_port"), "listed": have["id"] if have else ""})
        LOG.info("PLC", f"래더 탭 PLC 찾기 {r['ranges']}: PLC {len(rows)}대 ({', '.join(x['ip'] for x in rows)})")
        return {"ok": True, "ranges": r["ranges"], "hosts": r["hosts"], "plcs": rows}

    @_safe
    def ladder_plc_add(self, host, port=0, cpu=""):
        """찾은 PLC를 [래더] 탭 목록에 넣는다(보기만)"""
        r = self._lvh().call("/api/plc/add", {"host": host, "port": int(port or 0), "cpu": cpu or ""})
        if not r.get("ok"):
            r["msg"] = r.get("error") or r.get("msg") or "PLC 넣기 실패"
        return r

    @_safe
    def ladder_open_inbox(self):
        """GX Works2로 PLC 읽기 한 .gxw를 저장할 폴더(ST2_gxw\\plc_read)를 탐색기로 연다"""
        import os
        r = self._lvh().call("/api/plc/status")
        p = r.get("inbox")
        if not p:
            return {"ok": False, "msg": r.get("msg") or "폴더를 모릅니다"}
        os.makedirs(p, exist_ok=True)
        os.startfile(p)
        return {"ok": True, "msg": p}

    def _shutdown_ladder_viewer(self):
        if getattr(self, "_lv", None) is not None:
            self._lv.stop()
        if getattr(self, "_lh", None) is not None:     # Studio가 켠 통합 HMI 서버도 같이 끔
            self._lh.stop()

    # ================================================================ 라인 통합 HMI (Studio 안 탭, 다른 PC는 :8100)
    @_safe
    def line_hmi_open(self):
        """통합 HMI 서버를 켜고(이미 켜져 있으면 그대로) 주소를 준다. 각 역 HMI를 읽기만 함"""
        if getattr(self, "_lh", None) is None:
            from core.line_hmi_host import LineHmiHost
            self._lh = LineHmiHost()
        return self._lh.ensure()

    @_safe
    def line_hmi_restart(self):
        """통합 HMI 서버를 끄고 다시 켠다 (코드 고친 뒤 반영). PLC10 연결이 잠깐 끊김"""
        if getattr(self, "_lh", None) is None:
            from core.line_hmi_host import LineHmiHost
            self._lh = LineHmiHost()
        return self._lh.restart()

    @_safe
    def line_hmi_browser(self):
        """통합 HMI를 기본 브라우저로 연다"""
        r = self.line_hmi_open()
        if r.get("ok"):
            import webbrowser
            webbrowser.open(r["url"])
        return r

    # ================================================================ Studio 다시 켜기 (12/16 Dan)
    _CODE_DIRS = ("core", "gui", "gui/web", "plc", ".")
    _CODE_EXT = (".py", ".js", ".html", ".css")

    def _code_mtimes(self):
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = {}
        for d in self._CODE_DIRS:
            p = os.path.join(base, d)
            try:
                names = os.listdir(p)
            except OSError:
                continue
            for n in names:
                if n.endswith(self._CODE_EXT) and ".bak" not in n:
                    try:
                        out[os.path.join(d, n)] = os.path.getmtime(os.path.join(p, n))
                    except OSError:
                        pass
        return out

    @_safe
    def studio_stale(self):
        """켠 뒤 바뀐 코드 파일 (다시 켜야 적용)"""
        if not hasattr(self, "_mt0"):
            self._mt0 = self._code_mtimes()
            return {"ok": True, "files": []}
        now = self._code_mtimes()
        ch = sorted(k.replace("\\", "/").lstrip("./") for k, t in now.items() if self._mt0.get(k) != t)
        return {"ok": True, "files": ch}

    @_safe
    def studio_restart(self, force=False):
        """Studio 다시 켜기: 로봇이 움직이거나 JOB 중이면 거절 → 정상 종료(PLC·로봇 소켓 닫음) → 같은 방법으로 다시 켬"""
        import sys
        import subprocess
        why = self._m.busy_reason()
        if why and not force:
            return {"ok": False, "msg": f"{why} - 멈춘 뒤 다시 켜세요"}
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        exe = sys.executable
        if os.name == "nt" and os.path.basename(exe).lower() == "python.exe":
            w = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.exists(w) and not os.environ.get("STUDIO_CONSOLE"):
                exe = w
        args = [a for a in sys.argv[1:]]
        # 이 프로세스가 완전히 끝난 뒤(PLC 포트가 풀린 뒤) 새로 켜는 작은 도우미
        helper = ("import ctypes,subprocess,sys,time\n"
                  "pid=int(sys.argv[1]); k=ctypes.windll.kernel32\n"
                  "h=k.OpenProcess(0x00100000,False,pid)\n"
                  "if h: k.WaitForSingleObject(h,30000); k.CloseHandle(h)\n"
                  "time.sleep(1.0)\n"
                  "subprocess.Popen([sys.argv[2],'main.py']+sys.argv[3:])\n")
        flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0     # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen([exe, "-c", helper, str(os.getpid()), exe] + args, cwd=base, creationflags=flags, close_fds=True)
        LOG.info("APP", "Studio 다시 켜기: 끄는 중 → 곧 다시 켜짐")

        def bye():
            time.sleep(0.5)
            w = getattr(self, "_window", None)
            if w is not None:
                try:
                    w.destroy()                    # webview.start 가 끝나고 main 의 finally 에서 정상 종료
                    return
                except Exception:
                    pass
            try:
                self._m.shutdown()
            finally:
                os._exit(0)
        threading.Thread(target=bye, daemon=True, name="studio-restart").start()
        return {"ok": True}

    # ================================================================ GitHub 업데이트
    @_safe
    def update_check(self):
        from core import updater
        return updater.check()

    @_safe
    def update_preview(self):
        from core import updater
        return updater.preview()

    @_safe
    def update_apply(self):
        from core import updater
        r = updater.apply()
        LOG.info("UPDATE", r.get("msg", ""))
        return r
