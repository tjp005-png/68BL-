@echo off
setlocal EnableDelayedExpansion
title Truck Log - Test Server (Port 5002)
cd /d "%~dp0"

echo ======================================================================
echo   TRUCK LOG OPERATIONS APP - ISOLATED TEST SERVER
echo ======================================================================

:: 1. Database Configuration
set "LIVE_DB="
if exist "C:\Users\Public\Truck_Log_App\database.db" (
    set "LIVE_DB=C:\Users\Public\Truck_Log_App\database.db"
) else if exist "I:\Buttonwillow\LAB\Operations App\database.db" (
    set "LIVE_DB=I:\Buttonwillow\LAB\Operations App\database.db"
) else if exist "%LOCALAPPDATA%\Truck_Log_App\database.db" (
    set "LIVE_DB=%LOCALAPPDATA%\Truck_Log_App\database.db"
)

if "%~1"=="--pull" goto do_pull
if "%~1"=="--refresh" goto do_pull

if not exist "test_database.db" (
    goto do_pull
) else (
    echo [1/3] Using existing test database: test_database.db
    echo       (Run with --pull to refresh from live database)
    goto db_done
)

:do_pull
if defined LIVE_DB (
    echo [1/3] Copying fresh sandbox database from live snapshot:
    echo       %LIVE_DB%
    copy /y "%LIVE_DB%" "test_database.db" >nul
    echo       Database copy complete: test_database.db
) else (
    echo [1/3] No live database found. Initializing blank test_database.db...
)

:db_done
:: 2. Configure isolation environment variables
set "DB_PATH=%~dp0test_database.db"
set "PORT=5002"

:: Free port 5002 if an existing test server or background process is still holding it
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr ":5002" ^| findstr "LISTENING"') do (
    if not "%%a"=="" (
        echo [INFO] Freeing port 5002 currently held by PID %%a...
        taskkill /F /PID %%a >nul 2>&1
    )
)

:: Find local IPv4 address
set "LOCAL_IP="
for /f "tokens=4" %%a in ('route print 0.0.0.0 2^>nul ^| findstr "\<0.0.0.0\>"') do (
    if not defined LOCAL_IP set "LOCAL_IP=%%a"
)

echo.
echo [2/3] Environment configured:
echo       * Port:      5002 (Live server on Port 5000 is unaffected)
echo       * Database:  %DB_PATH%
if defined LOCAL_IP (
echo       * Local IP:  %LOCAL_IP%
)
echo.
echo [3/3] Starting Test Server:
echo       * Desktop Access: http://localhost:5002
if defined LOCAL_IP (
echo       * Network Access: http://%LOCAL_IP%:5002
)
echo.
echo       Press Ctrl+C in this window to stop the test server.
echo ======================================================================
echo.

:: 3. Launch with Python virtual environment
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" app.py
) else (
    python app.py
)

if errorlevel 1 (
    echo.
    echo [ERROR] Test server exited with an error.
    pause
)
