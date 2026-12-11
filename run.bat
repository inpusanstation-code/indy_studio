@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title Indy Studio

rem ---- 1) 필요한 패키지가 이미 깔린 파이썬을 우선 사용 ----
set "PY="
if exist ".venv\Scripts\python.exe" call :try ".venv\Scripts\python.exe"
if not defined PY call :try "python"
if not defined PY call :try "py -3.12"
if not defined PY call :try "py -3"

rem ---- 2) 없으면 사용 가능한 파이썬에 설치 ----
if not defined PY (
    set "INST="
    if exist ".venv\Scripts\python.exe" set "INST=.venv\Scripts\python.exe"
    if not defined INST call :exists "python"
    if not defined INST call :exists "py -3.12"
    if not defined INST call :exists "py -3"
    if not defined INST (
        echo [오류] Python을 찾을 수 없습니다. https://www.python.org 에서 3.12 설치를 권장합니다.
        pause
        exit /b 1
    )
    call :install
    if errorlevel 1 (
        echo [오류] 패키지 설치 실패. 위 메시지를 확인하세요.
        pause
        exit /b 1
    )
)

rem ---- 3) 콘솔 창 없이 켜기 (로그는 앱 안 로그 창 + logs\studio_console.log) ----
rem      콘솔로 보고 싶으면 run_console.bat (또는 set STUDIO_CONSOLE=1)
set "PYW="
if not defined STUDIO_CONSOLE (
    for /f "usebackq delims=" %%i in (`%PY% -c "import sys,os;p=os.path.join(os.path.dirname(sys.executable),'pythonw.exe');print(p if os.path.exists(p) else '')"`) do set "PYW=%%i"
)
if defined PYW (
    start "" "%PYW%" main.py %*
    endlocal
    exit /b 0
)

echo [실행] %PY% main.py %*
%PY% main.py %*
if errorlevel 1 (
    echo.
    echo [종료] 오류로 종료되었습니다. 위 메시지를 확인하세요.
    pause
)
endlocal
exit /b 0

:try
%~1 -c "import webview, pymcprotocol; from neuromeka import IndyDCP3" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0

:exists
%~1 -c "import sys" >nul 2>nul
if not errorlevel 1 set "INST=%~1"
exit /b 0

:install
echo [설치] %INST% 에 필요한 패키지를 설치합니다...
%INST% install_deps.py
if errorlevel 1 exit /b 1
set "PY=%INST%"
exit /b 0
