@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (start "" ".venv\Scripts\pythonw.exe" tools\cam_align.py) else (start "" pythonw tools\cam_align.py)
