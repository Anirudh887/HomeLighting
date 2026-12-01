@echo off
rem Double-click to start the Home Lighting control panel.
cd /d "%~dp0"
start "" http://localhost:8765
".venv\Scripts\python.exe" app.py
pause
