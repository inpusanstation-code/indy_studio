@echo off
rem 지금 바로 GitHub main 에 올리기
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0auto_push.ps1"
type "%~dp0logs\auto_push.log" | more +0
pause
