@echo off
setlocal EnableDelayedExpansion
title Truck Log - Test Server [Port 5002]
cd /d "%~dp0"

:: Parse optional CLI arguments in any order
set "DO_PULL=0"
set "KEEP_BRANCH=0"

:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--pull" set "DO_PULL=1"
if /i "%~1"=="--refresh" set "DO_PULL=1"
if /i "%~1"=="--keep-branch" set "KEEP_BRANCH=1"
if /i "%~1"=="--main" set "KEEP_BRANCH=1"
if /i "%~1"=="--no-checkout" set "KEEP_BRANCH=1"
shift
goto parse_args
:args_done

echo ======================================================================
echo   TRUCK LOG OPERATIONS APP - ISOLATED TEST SERVER
echo ======================================================================

:: 0. Git Branch Verification & Automatic Switch to 'testing'
set "CURRENT_BRANCH="
for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "CURRENT_BRANCH=%%b"

if not defined CURRENT_BRANCH goto git_unknown
if "%KEEP_BRANCH%"=="1" goto git_keep
if /i "%CURRENT_BRANCH%"=="testing" goto git_verified

:: Check whether local 'testing' branch exists before switching
git show-ref --verify --quiet refs/heads/testing 2>nul
if errorlevel 1 goto git_no_testing

echo [GIT] Active branch was '%CURRENT_BRANCH%'. Switching workspace to 'testing'...
git checkout testing >nul 2>&1
if errorlevel 1 goto git_switch_failed

set "CURRENT_BRANCH=testing"
echo [GIT] Successfully switched to 'testing' branch.
goto git_done

:git_verified
echo [GIT] Active branch verified: testing
goto git_done

:git_keep
echo [GIT] Keeping current branch '%CURRENT_BRANCH%' per CLI flag.
goto git_done

:git_no_testing
echo [WARN] Local 'testing' branch not found. Continuing on '%CURRENT_BRANCH%'.
goto git_done

:git_switch_failed
echo [WARN] Could not auto-switch to 'testing' - uncommitted local changes may conflict.
echo        Continuing on branch '%CURRENT_BRANCH%'. Run 'git status' to inspect.
goto git_done

:git_unknown
set "CURRENT_BRANCH=unknown"
echo [WARN] Could not detect active Git branch.

:git_done
set "GIT_BRANCH=%CURRENT_BRANCH%"
title Truck Log - Test Server [Branch: %CURRENT_BRANCH%] - Port 5002
echo.

:: 1. Database Configuration
set "LIVE_DB="
if exist "C:\Users\Public\Truck_Log_App\database.db" set "LIVE_DB=C:\Users\Public\Truck_Log_App\database.db"
if not defined LIVE_DB if exist "I:\Buttonwillow\LAB\Operations App\database.db" set "LIVE_DB=I:\Buttonwillow\LAB\Operations App\database.db"
if not defined LIVE_DB if exist "%LOCALAPPDATA%\Truck_Log_App\database.db" set "LIVE_DB=%LOCALAPPDATA%\Truck_Log_App\database.db"

if "%DO_PULL%"=="1" goto do_pull
if not exist "test_database.db" goto do_pull

echo [1/3] Using existing test database: test_database.db
echo       [Run with --pull to refresh from live database]
goto db_done

:do_pull
if not defined LIVE_DB goto no_live_db
echo [1/3] Copying fresh sandbox database from live snapshot:
echo       %LIVE_DB%
copy /y "%LIVE_DB%" "test_database.db" >nul
echo       Database copy complete: test_database.db
goto db_done

:no_live_db
echo [1/3] No live database found. Initializing blank test_database.db...

:db_done
:: 2. Configure isolation environment variables
set "DB_PATH=%~dp0test_database.db"
set "PORT=5002"
set "BACKUP_DIR=%~dp0test_backups"

:: Free port 5002 if an existing test server or background process is still holding it
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr /C:":5002 " ^| findstr "LISTENING"') do (
    if not "%%a"=="" if not "%%a"=="0" (
        echo [INFO] Freeing port 5002 currently held by PID %%a...
        taskkill /F /T /PID %%a >nul 2>&1
    )
)

:: Find local IPv4 address
set "LOCAL_IP="
for /f "tokens=4" %%a in ('route print 0.0.0.0 2^>nul ^| findstr "\<0.0.0.0\>"') do (
    if not defined LOCAL_IP set "LOCAL_IP=%%a"
)

echo.
echo [2/3] Environment configured:
echo       * Git Branch: %CURRENT_BRANCH% [pass --keep-branch to stay on current branch]
echo       * Port:       5002 [Live server on Port 5000 is unaffected]
echo       * Database:   %DB_PATH%
if defined LOCAL_IP echo       * Local IP:   %LOCAL_IP%

echo.
echo [3/3] Starting Test Server:
echo       * Desktop Access: http://localhost:5002
if defined LOCAL_IP echo       * Network Access: http://%LOCAL_IP%:5002
echo.
echo       Press Ctrl+C in this window to stop the test server.
echo ======================================================================
echo.

:: 3. Launch with Python virtual environment
if exist ".venv\Scripts\python.exe" goto run_venv
python app.py
goto check_exit

:run_venv
".venv\Scripts\python.exe" app.py

:check_exit
if errorlevel 1 (
    echo.
    echo [ERROR] Test server exited with an error.
    pause
)
