@echo off
echo ========================================
echo   URUCHAMIANIE SYSTEMU LIVE
echo   ⚠️  UWAGA: PRAWDZIWE PIENIĄDZE! ⚠️
echo ========================================
echo.

cd /d "%~dp0"

echo [INFO] Sprawdzanie konfiguracji...
if not exist ".env" (
    echo ❌ BŁĄD: Brak pliku .env w katalogu LIVE!
    echo.
    echo Skopiuj .env.example do .env i uzupełnij:
    echo   - KRAKENF_API_KEY
    echo   - KRAKENF_SECRET
    echo.
    pause
    exit /b 1
)

findstr /C:"WPISZ_TUTAJ" .env >nul
if %errorlevel%==0 (
    echo ❌ BŁĄD: Nie uzupełniono kluczy API w pliku .env!
    echo.
    echo Edytuj plik LIVE\.env i wpisz swoje klucze API.
    echo.
    pause
    exit /b 1
)

echo ✅ Konfiguracja OK
echo.

echo [1/3] Uruchamianie Control API (port 5002 z auto-restart)...
start "LIVE Control API Auto-Restart" /MIN cmd /c "%~dp0run_api_loop.bat"
timeout /t 2 /nobreak >nul

echo [2/3] Uruchamianie Live Bot v20 (z auto-restart)...
start "LIVE Bot v20 Auto-Restart" cmd /c "%~dp0run_bot_loop.bat"
timeout /t 2 /nobreak >nul

echo [3/3] Uruchamianie Live Dashboard Runner (z auto-restart)...
start "LIVE Dashboard Runner Auto-Restart" /MIN cmd /c "%~dp0run_dashboard_loop.bat"
timeout /t 2 /nobreak >nul

echo.
echo ========================================
echo   SYSTEM LIVE URUCHOMIONY
echo ========================================
echo.
echo 💰 LIVE Control API:  http://localhost:5002
echo 📊 Dashboard:         https://www.nathub.nl/ (przełącz na LIVE)
echo.
echo ⚠️  Bot handluje prawdziwymi pieniędzmi!
echo    Limit: $50 sesji, $10 na transakcję
echo.
echo Aby zatrzymać system:
echo   taskkill /F /FI "WINDOWTITLE eq LIVE*"
echo.
pause
