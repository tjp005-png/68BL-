@echo off
setlocal EnableDelayedExpansion
title Rollback Live Port 5000 Engine
cd /d "%~dp0"

set "LIVE_DIR=C:\Users\Public\Truck_Log_App"
set "BACKUP_ROOT=C:\Users\Public\Truck_Log_App_Backups"
set "RESTORE_DIR="

if exist "%BACKUP_ROOT%\latest_backup.txt" (
    set /p RESTORE_DIR=<"%BACKUP_ROOT%\latest_backup.txt"
)

if not defined RESTORE_DIR (
    for /f "delims=" %%d in ('dir /b /ad /o-n "%BACKUP_ROOT%\Backup_*" 2^>nul') do (
        if not defined RESTORE_DIR set "RESTORE_DIR=%BACKUP_ROOT%\%%d"
    )
)

echo ======================================================================
echo   68BL OPERATIONS PORTAL - LIVE PORT 5000 ROLLBACK
echo ======================================================================
echo   Live Folder:    %LIVE_DIR%
echo   Backup Source:  %RESTORE_DIR%
echo ======================================================================
echo.

if not defined RESTORE_DIR (
    echo [ERROR] No backup snapshot found in %BACKUP_ROOT%.
    pause
    exit /b 1
)

if not exist "%RESTORE_DIR%\Truck_Log_App.exe" (
    echo [ERROR] Backup snapshot is missing Truck_Log_App.exe: %RESTORE_DIR%
    pause
    exit /b 1
)

set /p CONFIRM="Roll back Live Port 5000 Engine to %RESTORE_DIR% (keeping your current live database.db intact)? (Y/N): "
if /i not "%CONFIRM%"=="Y" (
    echo Cancelled. No changes made.
    pause
    exit /b 0
)

echo.
echo [1/3] Stopping Live Port 5000 process cleanly...
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr /C:":5000 " ^| findstr "LISTENING"') do (
    if not "%%a"=="" if not "%%a"=="0" (
        echo       Stopping PID %%a on Port 5000...
        taskkill /F /T /PID %%a >nul 2>&1
    )
)
timeout /t 2 /nobreak >nul

echo [2/3] Restoring previous Truck_Log_App.exe and _internal runtime...
copy /y "%RESTORE_DIR%\Truck_Log_App.exe" "%LIVE_DIR%\Truck_Log_App.exe" >nul
if errorlevel 1 (
    echo [ERROR] Failed to restore Truck_Log_App.exe!
    pause
    exit /b 1
)

if exist "%RESTORE_DIR%\_internal" (
    robocopy "%RESTORE_DIR%\_internal" "%LIVE_DIR%\_internal" /MIR /NFL /NDL /NJH /NJS /R:2 /W:2 >nul
    if errorlevel 8 (
        echo [ERROR] Failed to restore _internal folder!
        pause
        exit /b 1
    )
)

echo [3/3] Restarting rolled-back Live Server on Port 5000...
start "Truck Log Live Server [Port 5000]" /D "%LIVE_DIR%" "%LIVE_DIR%\Truck_Log_App.exe"

echo.
echo ======================================================================
echo   ROLLBACK COMPLETE!
echo   * Live Engine restored from: %RESTORE_DIR%
echo   * Current live database.db was preserved untouched.
echo   * Snapshot copy also saved at: %RESTORE_DIR%\database.db
echo ======================================================================
pause
