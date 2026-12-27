@echo off
REM openhop Dashboard Launcher for Windows
REM Starts the interactive CLI dashboard

set SCRIPT_DIR=%~dp0

REM Check if dashboard is installed
if exist "%LOCALAPPDATA%\openhop-setup\dashboard.py" (
    python "%LOCALAPPDATA%\openhop-setup\dashboard.py"
) else if exist "%SCRIPT_DIR%dashboard.py" (
    python "%SCRIPT_DIR%dashboard.py"
) else (
    echo Dashboard not found. Please run install.ps1 first.
    pause
    exit /b 1
)
