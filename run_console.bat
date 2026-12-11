@echo off
rem 콘솔 창을 띄워서 실행 (오류 메시지를 바로 보고 싶을 때)
set "STUDIO_CONSOLE=1"
call "%~dp0run.bat" %*
