@echo off
cd /d "%~dp0"
echo Building Truck Log App Executable (using local temp directory to prevent OneDrive locks)...

set TEMP_BUILD_DIR=%LOCALAPPDATA%\Temp\Truck_Log_App_Build
if exist "%TEMP_BUILD_DIR%" rmdir /s /q "%TEMP_BUILD_DIR%"

set PYTHON_CMD=python
if exist "%~dp0.venv\Scripts\python.exe" (
    set PYTHON_CMD="%~dp0.venv\Scripts\python.exe"
)

%PYTHON_CMD% -m PyInstaller --noconfirm --distpath "%TEMP_BUILD_DIR%\dist" --workpath "%TEMP_BUILD_DIR%\work" Truck_Log_App.spec

REM NOTE: database.db is intentionally excluded from Truck_Log_App.zip to prevent
REM overwriting live production databases (e.g. C:\Users\Public\Truck_Log_App\database.db)
REM during application upgrades.

if exist "%~dp0MASTERPROFILE.xlsx" (
    echo Copying MASTERPROFILE.xlsx to local dist folder...
    copy /y "%~dp0MASTERPROFILE.xlsx" "%TEMP_BUILD_DIR%\dist\Truck_Log_App\MASTERPROFILE.xlsx"
)

if exist "%~dp0uploads\sds_library" (
    echo Copying offline Safety SDS library to local dist folder...
    xcopy /E /I /Y /Q "%~dp0uploads\sds_library" "%TEMP_BUILD_DIR%\dist\Truck_Log_App\uploads\sds_library" >nul
)

REM Hard safety guard: never bundle local dev/prod databases in the release zip
if exist "%TEMP_BUILD_DIR%\dist\Truck_Log_App\database.db" del /f /q "%TEMP_BUILD_DIR%\dist\Truck_Log_App\database.db"
if exist "%TEMP_BUILD_DIR%\dist\Truck_Log_App\test_database.db" del /f /q "%TEMP_BUILD_DIR%\dist\Truck_Log_App\test_database.db"

echo Packaging into ZIP archive in project root...
if exist "%~dp0Truck_Log_App.zip" del /f /q "%~dp0Truck_Log_App.zip"
powershell -Command "Add-Type -Assembly 'System.IO.Compression.FileSystem'; [System.IO.Compression.ZipFile]::CreateFromDirectory('%TEMP_BUILD_DIR%\dist\Truck_Log_App', '%~dp0Truck_Log_App.zip')"
if exist "%~dp0Truck_Log_App.zip" (
    echo Cleaning up temporary build files...
    rmdir /s /q "%TEMP_BUILD_DIR%"
) else (
    echo [WARNING] ZIP creation failed. Built files preserved at: %TEMP_BUILD_DIR%\dist\Truck_Log_App
)

echo Build and Packaging Complete!
echo Created: Truck_Log_App.zip in the root directory (database.db excluded for production safety).
if "%1"=="--nopause" goto :eof
pause
