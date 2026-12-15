@echo off
cd /d "%~dp0"

:restart
echo [%date% %time%] Starting live_bot_v20.py...
..\.venv\Scripts\python.exe live_bot_v20.py

echo [%date% %time%] Bot exited (code=%errorlevel%) - restarting in 3s...
timeout /t 3 /nobreak >nul
goto restart
