@echo off
REM openhop Dashboard Launcher for Windows
REM Starts the interactive CLI dashboard

REM Check if dashboard is in PATH
where opencode-dashboard >nul 2>&1
if %errorlevel% equ 0 (
    opencode-dashboard
    exit /b 0
)

REM Check if dashboard is installed
if exist "%LOCALAPPDATA%\openhop-setup\dashboard.py" (
    python "%LOCALAPPDATA%\openhop-setup\dashboard.py"
    exit /b 0
)

REM Check in project directory
set SCRIPT_DIR=%~dp0
if exist "%SCRIPT_DIR%..\dashboard\dashboard.py" (
    python "%SCRIPT_DIR%..\dashboard\dashboard.py"
    exit /b 0
)

echo Dashboard not found. Please run installers\install.ps1 first.
pause
exit /b 1
