"""
필요 패키지 설치 (run.bat 이 자동 호출)

neuromeka 3.4.x 는 grpcio==1.59.0 / Pillow==9.5.0 / numpy<=1.26.4 로 고정돼 있어서
Python 3.13 이상에서는 휠이 없어 소스 빌드를 시도하다 실패한다.
→ 3.13+ 에서는 neuromeka 를 --no-deps 로 설치하고, 실행에 실제로 필요한 의존성만
  3.13 휠이 있는 버전으로 따로 설치한다.
   protobuf 는 4.25.x 로 고정 (5.26+ 에서 json_format 인자 제거되어 IndyDCP3 가 깨짐)
"""
import subprocess
import sys

COMMON = ["pywebview>=4.0", "pymcprotocol>=0.3", "opencv-python>=4.8"]
PY313_RUNTIME = ["grpcio>=1.66", "protobuf>=4.24.4,<4.26", "numpy", "Pillow", "requests", "netifaces2"]


def pip(*args):
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *args]
    print(">", " ".join(cmd), flush=True)
    return subprocess.call(cmd)


def main():
    v = sys.version_info
    print(f"Python {v.major}.{v.minor}.{v.micro} ({sys.executable})")
    if v < (3, 9):
        print("[오류] Python 3.9 이상이 필요합니다.")
        return 1
    if v < (3, 13):
        rc = pip("neuromeka", *COMMON)
    else:
        print("Python 3.13+ 감지 → neuromeka 를 의존성 고정 없이 설치합니다.")
        rc = pip(*PY313_RUNTIME, *COMMON) or pip("--no-deps", "neuromeka")
    if rc:
        return rc
    try:
        from neuromeka import IndyDCP3  # noqa: F401
        import webview  # noqa: F401
        import pymcprotocol  # noqa: F401
    except Exception as e:
        print(f"[오류] 설치 후 import 실패: {e}")
        return 1
    print("설치 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
