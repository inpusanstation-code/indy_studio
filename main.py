"""
Indy Studio - Neuromeka Indy 로봇암(1~3대) 제어 GUI
=================================================
실행:
    python main.py            # pywebview 창
    python main.py --sim      # 모든 로봇을 시뮬레이션으로 강제 (실기 없이 테스트)
    python main.py --web      # 브라우저용 (http://127.0.0.1:8765)
    python main.py --sim --vplc   # 가상 로봇 + 가상 PLC로 K2 JOB 핸드셰이크 시험

필요 패키지:
    pip install neuromeka pywebview pymcprotocol
"""
import argparse
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)


def _no_console_setup():
    """pythonw(콘솔 창 없음)로 켜졌을 때: 출력은 logs/studio_console.log 로 보내고,
    시작하다 죽으면 그 원인을 메시지 창으로 보여 준다(창이 없어서 아무 일도 없는 것처럼 보이지 않게)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    d = os.path.join(BASE, "logs")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "studio_console.log")
    try:
        if os.path.getsize(path) > 5_000_000:          # 너무 커지면 한 번 비운다
            os.replace(path, path + ".old")
    except OSError:
        pass
    f = open(path, "a", encoding="utf-8", buffering=1)
    f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 시작 (콘솔 없이) =====\n")
    sys.stdout = sys.stderr = f

    def hook(tp, val, tb):
        import traceback
        traceback.print_exception(tp, val, tb, file=f)
        f.flush()
        if os.name == "nt":
            import ctypes
            msg = f"Indy Studio가 오류로 꺼졌습니다.\n\n{tp.__name__}: {val}\n\n자세한 내용: {path}\n(콘솔로 보려면 run_console.bat)"
            ctypes.windll.user32.MessageBoxW(None, msg, "Indy Studio 오류", 0x10)
    sys.excepthook = hook


_no_console_setup()

from core.manager import RobotManager  # noqa: E402
from gui.api import Api  # noqa: E402


def _install_close_handler(mgr):
    """콘솔 창 X 버튼/로그오프로 꺼질 때도 PLC·로봇 소켓을 정상 종료.
    (정상 종료 안 하면 PLC MC 포트가 '사용 중'으로 남아 다음 실행 때 연결 타임아웃)"""
    if os.name != "nt":
        return
    import ctypes
    HANDLER = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def on_close(event):
        try:
            mgr.shutdown()
        except Exception:
            pass
        return 0

    _install_close_handler._ref = HANDLER(on_close)  # GC 방지
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_install_close_handler._ref, True)


def main():
    ap = argparse.ArgumentParser(description="Indy Studio")
    ap.add_argument("--sim", action="store_true", help="모든 로봇 시뮬레이션 모드")
    ap.add_argument("--web", action="store_true", help="pywebview 대신 브라우저 서버 모드")
    ap.add_argument("--vplc", action="store_true", help="실제 PLC 대신 메모리 가상 PLC 사용 (K2 핸드셰이크 시험)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    mgr = RobotManager(virtual_plc=args.vplc)
    if args.sim:
        for r in mgr.robots.values():
            mgr.settings.sim_override[r.rid] = r.cfg.simulation   # 파일에는 원래 값 유지
            r.cfg.simulation = True
    api = Api(mgr)
    _install_close_handler(mgr)
    import threading
    threading.Thread(target=mgr.auto_connect_all, daemon=True, name="auto_connect").start()   # 연결만 (움직이지 않음)
    if not args.sim:
        from plc.hmi_relay import start as start_hmi_relay   # ST2 HMI(.36) 로 PLC30 값 보내기 (읽기 전용)
        start_hmi_relay(mgr, BASE)
        # 통합 HMI 서버(:8100)도 바로 켬. .36 현장 HMI [비전] 칸이 이 서버로 카메라를 받음 (예전엔 [통합 HMI] 탭을 열어야 켜졌음)
        threading.Thread(target=api.line_hmi_open, daemon=True, name="line_hmi").start()

    try:
        if args.web:
            from gui.web_server import serve
            serve(api, port=args.port)
            print(f"브라우저에서 http://127.0.0.1:{args.port}/index.html  (Ctrl+C 종료)")
            while True:
                time.sleep(1)
        else:
            import webview
            from gui.window_state import WindowState
            ws = WindowState(os.path.join(BASE, "window_state.json"))   # 마지막 창 크기·위치 기억
            try:
                screens = getattr(webview, "screens", None)       # 버전에 따라 목록 또는 함수
                screens = list((screens() if callable(screens) else screens) or [])
            except Exception:
                screens = []
            win = webview.create_window(
                "Indy Studio", os.path.join(BASE, "gui", "web", "index.html"),
                js_api=api, **ws.window_kwargs(screens))
            ws.attach(win)
            api._set_window(win)
            webview.start(debug=args.debug)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            api._shutdown_ladder_viewer()      # Studio가 켠 래더 뷰어 서버만 끔
        except Exception:
            pass
        mgr.shutdown()


if __name__ == "__main__":
    main()
