# sethop mode toggle for Windows
#
# Thin wrapper around the shared Python core (`python -m sethop toggle`).
#
# Usage:
#   .\installers\toggle.ps1 unlimited
#   .\installers\toggle.ps1 account
#   .\installers\toggle.ps1 status

param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("unlimited", "account", "status")]
    [string]$Mode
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
    Write-Host "  ✕ Python 3 not found — install Python 3 and re-run" -ForegroundColor Red
    exit 1
}

$env:PYTHONPATH = "$shareDir;$env:PYTHONPATH"

if (Test-Path (Join-Path $shareDir "sethop\__main__.py")) {
    & $python @($pythonPrefix + @("-m", "sethop", "toggle", $Mode))
    exit $LASTEXITCODE
}

$repoRoot = Split-Path -Parent $PSScriptRoot
if (Test-Path (Join-Path $repoRoot "sethop\__main__.py")) {
    $env:PYTHONPATH = "$repoRoot;$env:PYTHONPATH"
    & $python @($pythonPrefix + @("-m", "sethop", "toggle", $Mode))
    exit $LASTEXITCODE
}

Write-Host "  ✕ sethop package not found — run installers\install.ps1 first" -ForegroundColor Red
exit 1
