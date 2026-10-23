@echo off
title Truck Log - Test Server (Port 5002)
cd /d "%~dp0"

echo ======================================================================
echo   TRUCK LOG OPERATIONS APP - ISOLATED TEST SERVER
echo ======================================================================

:: 1. Initialize or refresh isolated sandbox test database
set "LIVE_DB="
if exist "C:\Users\Public\Truck_Log_App\database.db" (
    set "LIVE_DB=C:\Users\Public\Truck_Log_App\database.db"
) else if exist "I:\Buttonwillow\LAB\Operations App\database.db" (
    set "LIVE_DB=I:\Buttonwillow\LAB\Operations App\database.db"
) else if exist "%LOCALAPPDATA%\Truck_Log_App\database.db" (
    set "LIVE_DB=%LOCALAPPDATA%\Truck_Log_App\database.db"
)

if not exist "test_database.db" (
    if defined LIVE_DB (
        echo [1/3] Pulling fresh sandbox database from live snapshot:
        echo       %LIVE_DB% ...
        copy /y "%LIVE_DB%" "test_database.db" >nul
        echo       Live snapshot pull complete.
    ) else (
        echo [1/3] No live database found. Initializing blank test database...
    )
) else (
    if "%~1"=="--pull" (
        if defined LIVE_DB (
            echo [1/3] Refreshing sandbox database from live snapshot (--pull flag)...
            copy /y "%LIVE_DB%" "test_database.db" >nul
            echo       Live snapshot pull complete.
        )
    ) else if "%~1"=="--keep" (
        echo [1/3] Keeping existing sandbox database (--keep flag).
    ) else (
        if defined LIVE_DB (
            echo [1/3] Live production database detected:
            echo       %LIVE_DB%
            choice /C YN /T 5 /D Y /M "      Pull latest live DB snapshot into test_database.db? [Default: Y in 5s]"
            if errorlevel 2 (
                echo       Keeping existing test_database.db.
            ) else (
                echo       Pulling fresh live database snapshot...
                copy /y "%LIVE_DB%" "test_database.db" >nul
                echo       Live snapshot pull complete.
            )
        ) else (
            echo [1/3] Using existing test database: test_database.db
        )
    )
)

:: 2. Configure isolation environment variables
set DB_PATH=%~dp0test_database.db
set PORT=5002

:: Free port 5002 if an existing test server or background process is still holding it
set "OLD_PID="
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :5002 ^| findstr LISTENING 2^>nul') do (
    set "OLD_PID=%%a"
)
if defined OLD_PID (
    echo [INFO] Port 5002 is currently held by PID %OLD_PID%.
    echo        Freeing port 5002 for new test server...
    taskkill /F /PID %OLD_PID% >nul 2>&1
    timeout /t 1 /nobreak >nul
)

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
