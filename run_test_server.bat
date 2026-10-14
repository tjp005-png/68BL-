@echo off
title Truck Log - Test Server (Port 5002)
cd /d "%~dp0"

echo ======================================================================
echo   TRUCK LOG OPERATIONS APP - ISOLATED TEST SERVER
echo ======================================================================

:: 1. Initialize isolated sandbox test database if it does not already exist
if not exist "test_database.db" (
    if exist "C:\Users\Public\Truck_Log_App\database.db" (
        echo [1/3] Creating test database from live Public database snapshot...
        copy /y "C:\Users\Public\Truck_Log_App\database.db" "test_database.db" >nul
    ) else if exist "%LOCALAPPDATA%\Truck_Log_App\database.db" (
        echo [1/3] Creating test database from AppData database snapshot...
        copy /y "%LOCALAPPDATA%\Truck_Log_App\database.db" "test_database.db" >nul
    ) else (
        echo [1/3] Initializing new blank test database...
    )
) else (
    echo [1/3] Using existing test database: test_database.db
)

:: 2. Configure isolation environment variables
set DB_PATH=%~dp0test_database.db
set PORT=5002

echo [2/3] Environment configured:
echo       * Port:     5002 (Live server on Port 5000 is unaffected)
echo       * Database: %DB_PATH%
echo.
echo [3/3] Starting Test Server at http://localhost:5002 ...
echo       Press Ctrl+C in this window to stop the test server.
echo ======================================================================
echo.

:: 3. Launch with Python virtual environment
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" app.py
) else (
    python app.py
)

pause
