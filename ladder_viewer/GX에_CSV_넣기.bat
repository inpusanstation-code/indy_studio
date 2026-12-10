@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo 먼저 실행.bat 을 한 번 실행하세요.
  pause
  exit /b 1
)
.venv\Scripts\python.exe -c "import pywinauto" 2>nul || .venv\Scripts\python.exe -m pip install -q pywinauto
echo GX Works2에 out 폴더 CSV 넣기 (PLC 쓰기는 하지 않음)
echo 먼저 확인만 합니다...
.venv\Scripts\python.exe gx_import.py --check %*
echo.
set /p go=위 상태로 시작할까요? (y/n) 
if /i not "%go%"=="y" exit /b 0
.venv\Scripts\python.exe gx_import.py %*