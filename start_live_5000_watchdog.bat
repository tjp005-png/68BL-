@echo off
setlocal EnableDelayedExpansion
title 68BL Live Port 5000 Watchdog

set "LIVE_DIR=C:\Users\Public\Truck_Log_App"
set "EXE_PATH=%LIVE_DIR%\Truck_Log_App.exe"
set "PAUSE_FLAG=%LIVE_DIR%\.watchdog_paused"
set "LOG_DIR=%LIVE_DIR%\logs"
set "LOG_FILE=%LOG_DIR%\watchdog.log"
set "HEALTH_URL=http://127.0.0.1:5000/api/health"
set "TASK_NAME=68BL_Live_5000_Watchdog"
set "CHECK_INTERVAL_SEC=10"

if /i "%~1"=="--install-startup" goto INSTALL_STARTUP
if /i "%~1"=="--remove-startup" goto REMOVE_STARTUP
if /i "%~1"=="--help" goto SHOW_HELP

if not exist "%EXE_PATH%" (
    echo [ERROR] Live executable not found: %EXE_PATH%
    pause
    exit /b 1
)

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

echo ======================================================================
echo   68BL OPERATIONS PORTAL - LIVE PORT 5000 AUTO-RESTART WATCHDOG
echo ======================================================================
echo   Executable:     %EXE_PATH%
echo   Health Check:   %HEALTH_URL%
echo   Pause Marker:   %PAUSE_FLAG%
echo   Watchdog Log:   %LOG_FILE%
echo   Check Interval: Every %CHECK_INTERVAL_SEC%s
echo.
echo   * Safe with deploy_live_5000.bat and rollback_live_5000.bat
echo   * To auto-start on Windows logon: "%~nx0" --install-startup
echo   * Press Ctrl+C to stop watchdog (leaves Live Port 5000 running)
echo ======================================================================
echo.

call :LOG "Watchdog started (PID monitoring Port 5000 at %LIVE_DIR%)."

:WATCH_LOOP
if exist "%PAUSE_FLAG%" (
    echo [%date% %time%] Watchdog paused ^(deploy/rollback in progress^)...
    timeout /t 5 /nobreak >nul
    goto WATCH_LOOP
)

set "LISTENING_PID="
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr /C:":5000 " ^| findstr "LISTENING"') do (
    if not "%%a"=="" if not "%%a"=="0" set "LISTENING_PID=%%a"
)

if not defined LISTENING_PID (
    if exist "%PAUSE_FLAG%" goto WATCH_LOOP
    call :LOG "Port 5000 not listening. Launching Truck_Log_App.exe..."
    echo [%date% %time%] Port 5000 down - starting Truck_Log_App.exe...
    start "Truck Log Live Server [Port 5000]" /D "%LIVE_DIR%" "%EXE_PATH%"
    timeout /t 8 /nobreak >nul
    powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri '%HEALTH_URL%' -TimeoutSec 5; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }" >nul 2>&1
    if errorlevel 1 (
        call :LOG "Server launched; awaiting readiness on %HEALTH_URL%."
    ) else (
        call :LOG "Live Port 5000 recovered and passed /api/health (HTTP 200)."
        echo [%date% %time%] Live Port 5000 healthy ^(HTTP 200^).
    )
)

timeout /t %CHECK_INTERVAL_SEC% /nobreak >nul
goto WATCH_LOOP

:INSTALL_STARTUP
echo Registering Windows Logon Scheduled Task "%TASK_NAME%"...
schtasks /Create /TN "%TASK_NAME%" /TR "\"%~f0\"" /SC ONLOGON /RL LIMITED /F
if errorlevel 1 (
    echo [ERROR] Could not create scheduled task "%TASK_NAME%".
    pause
    exit /b 1
)
echo.
echo [OK] Scheduled Task "%TASK_NAME%" registered.
echo      Live Port 5000 Watchdog will start automatically whenever you sign into Windows.
echo      To remove later: "%~nx0" --remove-startup
pause
exit /b 0

:REMOVE_STARTUP
echo Removing Windows Scheduled Task "%TASK_NAME%"...
schtasks /Delete /TN "%TASK_NAME%" /F
pause
exit /b 0

:SHOW_HELP
echo Usage:
echo   %~nx0                   Run Live Port 5000 Watchdog in this window
echo   %~nx0 --install-startup Register auto-start on Windows logon (Task Scheduler)
echo   %~nx0 --remove-startup  Remove auto-start Scheduled Task
exit /b 0

:LOG
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-ddTHH:mm:ss"') do set "LOG_TS=%%t"
>>"%LOG_FILE%" echo [!LOG_TS!] %~1
exit /b 0
