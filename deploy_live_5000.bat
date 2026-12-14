@echo off
setlocal EnableDelayedExpansion
title Deploy 68BL Release to Live Port 5000
cd /d "%~dp0"

set "LIVE_DIR=C:\Users\Public\Truck_Log_App"
set "BACKUP_ROOT=C:\Users\Public\Truck_Log_App_Backups"
set "ZIP_PATH=%~dp0Truck_Log_App.zip"
set "STAGE_DIR=%TEMP%\Truck_Log_App_Stage"

echo ======================================================================
echo   68BL OPERATIONS PORTAL - SAFE LIVE PORT 5000 UPGRADE
echo ======================================================================
echo   Live Folder:   %LIVE_DIR%
echo   Release Zip:   %ZIP_PATH%
echo   Backup Folder: %BACKUP_ROOT%
echo ======================================================================
echo.

if not exist "%ZIP_PATH%" (
    echo [ERROR] Truck_Log_App.zip was not found in: %~dp0
    echo         Run build_exe.bat first to generate the release package.
    pause
    exit /b 1
)

if not exist "%LIVE_DIR%" (
    echo [ERROR] Live directory does not exist: %LIVE_DIR%
    pause
    exit /b 1
)

set /p CONFIRM="Ready to upgrade Live Port 5000 at %LIVE_DIR%? (Y/N): "
if /i not "%CONFIRM%"=="Y" (
    echo Cancelled. No changes were made to Live Port 5000.
    pause
    exit /b 0
)

for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "TS=%%t"
set "BACKUP_DIR=%BACKUP_ROOT%\Backup_%TS%"

echo.
echo [1/4] Creating full safety backup of existing Live folder...
if not exist "%BACKUP_ROOT%" mkdir "%BACKUP_ROOT%"
robocopy "%LIVE_DIR%" "%BACKUP_DIR%" /E /NFL /NDL /NJH /NJS /R:2 /W:2 >nul
if errorlevel 8 (
    echo [ERROR] Safety backup failed! Aborting upgrade before touching Port 5000.
    pause
    exit /b 1
)
if exist "%LIVE_DIR%\database.db" (
    if not exist "%BACKUP_DIR%\database.db" (
        echo [ERROR] Safety backup missing database.db! Aborting upgrade.
        pause
        exit /b 1
    )
)
>"%BACKUP_ROOT%\latest_backup.txt" echo %BACKUP_DIR%
echo       Saved backup to: %BACKUP_DIR%

echo [2/4] Extracting release package to staging folder...
if exist "%STAGE_DIR%" rmdir /s /q "%STAGE_DIR%"
mkdir "%STAGE_DIR%"
powershell -NoProfile -Command "Add-Type -Assembly 'System.IO.Compression.FileSystem'; [System.IO.Compression.ZipFile]::ExtractToDirectory('%ZIP_PATH%', '%STAGE_DIR%')"
if not exist "%STAGE_DIR%\Truck_Log_App.exe" (
    echo [ERROR] Staged Truck_Log_App.exe missing after extract. Aborting.
    pause
    exit /b 1
)

echo [3/4] Stopping Live Port 5000 process cleanly...
>"%LIVE_DIR%\.watchdog_paused" echo deploy_in_progress
for /f "tokens=5" %%a in ('netstat -aon 2^>nul ^| findstr /C:":5000 " ^| findstr "LISTENING"') do (
    if not "%%a"=="" if not "%%a"=="0" (
        echo       Stopping PID %%a on Port 5000...
        taskkill /F /T /PID %%a >nul 2>&1
    )
)
timeout /t 2 /nobreak >nul

echo [4/4] Upgrading engine files (preserving database.db and config)...
copy /y "%STAGE_DIR%\Truck_Log_App.exe" "%LIVE_DIR%\Truck_Log_App.exe" >nul
if errorlevel 1 (
    if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1
    echo [ERROR] Failed to replace Truck_Log_App.exe. Check open file locks or run rollback_live_5000.bat.
    pause
    exit /b 1
)

if exist "%STAGE_DIR%\_internal" (
    robocopy "%STAGE_DIR%\_internal" "%LIVE_DIR%\_internal" /MIR /NFL /NDL /NJH /NJS /R:2 /W:2 >nul
    if errorlevel 8 (
        if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1
        echo [ERROR] Failed to update _internal runtime folder! Run rollback_live_5000.bat.
        pause
        exit /b 1
    )
)

if exist "%STAGE_DIR%\MASTERPROFILE.xlsx" (
    copy /y "%STAGE_DIR%\MASTERPROFILE.xlsx" "%LIVE_DIR%\MASTERPROFILE.xlsx" >nul
)

if exist "%STAGE_DIR%\uploads\sds_library" (
    if not exist "%LIVE_DIR%\uploads\sds_library" mkdir "%LIVE_DIR%\uploads\sds_library"
    robocopy "%STAGE_DIR%\uploads\sds_library" "%LIVE_DIR%\uploads\sds_library" /E /NFL /NDL /NJH /NJS /R:2 /W:1 >nul
)

if exist "%STAGE_DIR%" rmdir /s /q "%STAGE_DIR%"

echo.
echo Starting upgraded Live Server on Port 5000...
start "Truck Log Live Server [Port 5000]" /D "%LIVE_DIR%" "%LIVE_DIR%\Truck_Log_App.exe"
timeout /t 3 /nobreak >nul
if exist "%LIVE_DIR%\.watchdog_paused" del /f /q "%LIVE_DIR%\.watchdog_paused" >nul 2>&1

echo.
echo ======================================================================
echo   UPGRADE COMPLETE!
echo   * Live Portal:   http://localhost:5000
echo   * Live Database: Untouched at %LIVE_DIR%\database.db
echo   * Safety Backup: %BACKUP_DIR%
echo   * Rollback Tool: %~dp0rollback_live_5000.bat
echo ======================================================================
pause
