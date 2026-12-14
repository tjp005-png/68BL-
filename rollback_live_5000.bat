@echo off
setlocal EnableDelayedExpansion
title Rollback Live Port 5000 Engine
cd /d "%~dp0"

set "LIVE_DIR=C:\Users\Public\Truck_Log_App"
set "BACKUP_ROOT=C:\Users\Public\Truck_Log_App_Backups"
set "LATEST_PATH="
set "RESTORE_DIR="

if exist "%BACKUP_ROOT%\latest_backup.txt" (
    set /p LATEST_PATH=<"%BACKUP_ROOT%\latest_backup.txt"
)

echo ======================================================================
echo   68BL OPERATIONS PORTAL - LIVE PORT 5000 ROLLBACK
echo ======================================================================
echo   Live Folder:   %LIVE_DIR%
echo   Backup Folder: %BACKUP_ROOT%
echo ======================================================================
echo.

if not exist "%BACKUP_ROOT%" (
    echo [ERROR] Backup folder does not exist: %BACKUP_ROOT%
    pause
    exit /b 1
)

set /a COUNT=0
for /f "delims=" %%d in ('dir /b /ad /o-n "%BACKUP_ROOT%\Backup_*" 2^>nul') do (
    if exist "%BACKUP_ROOT%\%%d\Truck_Log_App.exe" (
        set /a COUNT+=1
        set "SNAP_NAME_!COUNT!=%%d"
        set "SNAP_PATH_!COUNT!=%BACKUP_ROOT%\%%d"
    )
)

if !COUNT! EQU 0 (
    echo [ERROR] No valid backup snapshots ^(with Truck_Log_App.exe^) found in:
    echo         %BACKUP_ROOT%
    pause
    exit /b 1
)

echo Available Rollback Snapshots ^(newest first^):
echo ----------------------------------------------------------------------
for /l %%i in (1,1,!COUNT!) do (
    set "SNAME=!SNAP_NAME_%%i!"
    set "SPATH=!SNAP_PATH_%%i!"
    set "SDATE=!SNAME:~7,4!-!SNAME:~11,2!-!SNAME:~13,2! !SNAME:~16,2!:!SNAME:~18,2!:!SNAME:~20,2!"
    set "STAG="
    if /i "!SPATH!"=="!LATEST_PATH!" set "STAG= [LATEST]"
    if %%i EQU 1 if not defined STAG set "STAG= [NEWEST]"
    if !COUNT! GTR 1 if %%i EQU !COUNT! set "STAG=!STAG! [OLDEST / ORIGINAL]"
    echo   [%%i] !SNAME!  ^(!SDATE!^)!STAG!
)
echo ----------------------------------------------------------------------
echo   * Rolling back ONLY swaps Truck_Log_App.exe and _internal.
echo   * Your live database.db is NEVER overwritten, and no backups are deleted.
echo.

:SELECT_SNAPSHOT
set "CHOICE="
set /p CHOICE="Enter snapshot number [1-!COUNT!] (Press Enter for [1], or Q to cancel): "
if not defined CHOICE set "CHOICE=1"
if /i "!CHOICE!"=="Q" (
    echo Cancelled. No changes made.
    pause
    exit /b 0
)

set "IS_VALID=0"
for /l %%i in (1,1,!COUNT!) do (
    if "!CHOICE!"=="%%i" (
        set "IS_VALID=1"
        set "RESTORE_DIR=!SNAP_PATH_%%i!"
        set "RESTORE_NAME=!SNAP_NAME_%%i!"
    )
)

if "!IS_VALID!"=="0" (
    echo [ERROR] Invalid selection "!CHOICE!". Enter a number from 1 to !COUNT!, or Q to cancel.
    echo.
    goto SELECT_SNAPSHOT
)

echo.
echo ======================================================================
echo   Selected Snapshot: !RESTORE_NAME!
echo   Full Path:         !RESTORE_DIR!
echo ======================================================================
echo.

if not exist "!RESTORE_DIR!\Truck_Log_App.exe" (
    echo [ERROR] Backup snapshot is missing Truck_Log_App.exe: !RESTORE_DIR!
    pause
    exit /b 1
)

set /p CONFIRM="Roll back Live Port 5000 Engine to !RESTORE_NAME! (keeping current live database.db intact)? (Y/N): "
if /i not "!CONFIRM!"=="Y" (
    echo Cancelled. No changes made.
    pause
    exit /b 0
)

echo.
echo [1/3] Stopping Live Port 5000 process cleanly...
>"%LIVE_DIR%\.watchdog_paused" echo rollback_in_progress
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr /C:":5000 " ^| findstr "LISTENING"') do (
    if not "%%a"=="" if not "%%a"=="0" (
        echo       Stopping PID %%a on Port 5000...
        taskkill /F /T /PID %%a >nul 2>&1
    )
)
timeout /t 2 /nobreak >nul

echo [2/3] Restoring Truck_Log_App.exe and _internal runtime from !RESTORE_NAME!...
copy /y "!RESTORE_DIR!\Truck_Log_App.exe" "%LIVE_DIR%\Truck_Log_App.exe" >nul
if errorlevel 1 (
    if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1
    echo [ERROR] Failed to restore Truck_Log_App.exe!
    pause
    exit /b 1
)

if exist "!RESTORE_DIR!\_internal" (
    robocopy "!RESTORE_DIR!\_internal" "%LIVE_DIR%\_internal" /MIR /NFL /NDL /NJH /NJS /R:2 /W:2 >nul
    if errorlevel 8 (
        if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1
        echo [ERROR] Failed to restore _internal folder!
        pause
        exit /b 1
    )
)

echo [3/3] Restarting rolled-back Live Server on Port 5000...
start "Truck Log Live Server [Port 5000]" /D "%LIVE_DIR%" "%LIVE_DIR%\Truck_Log_App.exe"
timeout /t 3 /nobreak >nul
if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1

echo.
echo ======================================================================
echo   ROLLBACK COMPLETE!
echo   * Live Engine restored from: !RESTORE_DIR!
echo   * Current live database.db was preserved untouched.
echo   * All backups remain saved in: %BACKUP_ROOT%
echo   * Snapshot DB copy also available at: !RESTORE_DIR!\database.db
echo ======================================================================
pause
