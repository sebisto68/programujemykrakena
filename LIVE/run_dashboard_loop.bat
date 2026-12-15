@echo off
cd /d "%~dp0"

:restart
echo [%date% %time%] Starting Dashboard Runner...
..\.venv\Scripts\python.exe live_dashboard_runner.py

echo [%date% %time%] Dashboard exited (code=%errorlevel%) - restarting in 3s...
timeout /t 3 /nobreak >nul
goto restart
