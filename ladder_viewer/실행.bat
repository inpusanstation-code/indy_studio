@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 처음 실행: 필요한 것을 설치합니다...
  python -m venv .venv || (echo Python 3.11 이상이 필요합니다 & pause & exit /b 1)
  .venv\Scripts\python.exe -m pip install -q olefile
)
.venv\Scripts\python.exe server.py %*
pause
