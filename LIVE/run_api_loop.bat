@echo off
cd /d "%~dp0"

:restart
echo [%date% %time%] Starting Control API...
..\.venv\Scripts\python.exe live_control_api.py

echo [%date% %time%] API exited (code=%errorlevel%) - restarting in 3s...
timeout /t 3 /nobreak >nul
goto restart
