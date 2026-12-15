@echo off
echo ================================================
echo    LIVE BOT + DASHBOARD - Quick Start
echo ================================================
echo.

REM Check if API is running
echo [1/3] Checking if Control API is running...
curl -s http://localhost:5002/api/health >nul 2>&1
if %errorlevel% equ 0 (
    echo [OK] Control API is already running on port 5002
) else (
    echo [START] Starting Live Control API...
    start "Live Control API" cmd /k "cd /d "%~dp0" && python live_control_api.py"
    timeout /t 3 /nobreak >nul
)

echo.
echo [2/3] Bot should be running separately (check live_bot_v20.py)
echo.

echo [3/3] Opening dashboard in browser...
timeout /t 2 /nobreak >nul
start "" "file:///%~dp0..\htmle do dashboardu\control_panel.html"

echo.
echo ================================================
echo    Dashboard started!
echo ================================================
echo.
echo Dashboard URL: file:///%~dp0..\htmle do dashboardu\control_panel.html
echo API URL: http://localhost:5002/api/status
echo.
echo Live Positions should now be visible on dashboard!
echo.
pause
