@echo off
REM sethop Dashboard Launcher for Windows (sethop-dash)
REM Prefers local repository dashboard.py when launched from a checkout,
REM otherwise runs the installed sethop-dash command.

set "SCRIPT_DIR=%~dp0"
set "PYTHON_CMD="

where python >nul 2>&1
if %errorlevel% equ 0 (
    set "PYTHON_CMD=python"
) else (
    where py >nul 2>&1
    if %errorlevel% equ 0 set "PYTHON_CMD=py -3"
)

if exist "%SCRIPT_DIR%dashboard.py" (
    if defined PYTHON_CMD (
        %PYTHON_CMD% "%SCRIPT_DIR%dashboard.py" %*
        exit /b %errorlevel%
    )
    echo Python 3 not found. Please install Python 3. >&2
    exit /b 1
)

where sethop-dash >nul 2>&1
if %errorlevel% equ 0 (
    sethop-dash %*
    exit /b %errorlevel%
)

if exist "%LOCALAPPDATA%\sethop\dashboard.py" (
    if defined PYTHON_CMD (
        %PYTHON_CMD% "%LOCALAPPDATA%\sethop\dashboard.py" %*
        exit /b %errorlevel%
    )
    echo Python 3 not found. Please install Python 3. >&2
    exit /b 1
)

if exist "%LOCALAPPDATA%\openhop-setup\dashboard.py" (
    if defined PYTHON_CMD (
        %PYTHON_CMD% "%LOCALAPPDATA%\openhop-setup\dashboard.py" %*
        exit /b %errorlevel%
    )
    echo Python 3 not found. Please install Python 3. >&2
    exit /b 1
)

echo sethop-dash not found. Please run installers\install.ps1 first. >&2
exit /b 1
