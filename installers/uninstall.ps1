# sethop uninstaller for Windows
#
# Removes sethop/openhop files, stops openhop.exe, removes the desktop
# shortcut, restores the user PATH entry and keeps or purges config/state.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1
#   powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -DryRun
#   powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -Yes -Purge

param(
    [switch]$DryRun,
    [switch]$Yes,
    [switch]$KeepConfig,
    [switch]$Purge
)

$ErrorActionPreference = "Stop"

$shareDir = if ($env:SETHOP_SHARE_DIR) { $env:SETHOP_SHARE_DIR } else { Join-Path $env:LOCALAPPDATA "sethop" }
$python = $null
$pythonPrefix = @()
foreach ($name in @("python", "python3", "py")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) {
        $python = $cmd.Source
        if ($name -eq "py") { $pythonPrefix = @("-3") }
        break
    }
}
if (-not $python) {
    Write-Host "  ✕ Python 3 not found — install Python 3 to run the uninstaller" -ForegroundColor Red
    exit 1
}

$argsList = @("-m", "sethop", "uninstall")
if ($DryRun) { $argsList += "--dry-run" }
if ($Yes) { $argsList += "--yes" }
if ($KeepConfig) { $argsList += "--keep-config" }
if ($Purge) { $argsList += "--purge" }

if (Test-Path (Join-Path $shareDir "sethop\__main__.py")) {
    $env:PYTHONPATH = "$shareDir;$env:PYTHONPATH"
    & $python @($pythonPrefix + $argsList)
    $rc = $LASTEXITCODE
    if ($rc -eq 0 -and -not $DryRun) {
        Remove-Item -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\sethop" -Recurse -Force -ErrorAction SilentlyContinue
    }
    exit $rc
}

$repoRoot = Split-Path -Parent $PSScriptRoot
if (Test-Path (Join-Path $repoRoot "sethop\__main__.py")) {
    $env:PYTHONPATH = "$repoRoot;$env:PYTHONPATH"
    & $python @($pythonPrefix + $argsList)
    exit $LASTEXITCODE
}

Write-Host "  ✕ sethop package not found — nothing to uninstall (or reinstall first)" -ForegroundColor Red
exit 1
