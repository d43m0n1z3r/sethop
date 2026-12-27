# sethop mode toggle for Windows
#
# Switch between routing modes:
#   unlimited — WARP + openhop + automatic rotation (free tier)
#   account   — direct connection, no routing (paid OpenCode account)
#   status    — show current detected mode without changing anything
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

function Write-Step([string]$Num, [string]$Msg) {
    Write-Host ""
    Write-Host "[$Num] " -ForegroundColor Cyan -NoNewline
    Write-Host $Msg -ForegroundColor White
}
function Write-Ok([string]$Msg)    { Write-Host "  ● $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg)  { Write-Host "  ◐ $Msg" -ForegroundColor Yellow }
function Write-Muted([string]$Msg) { Write-Host "  $Msg" -ForegroundColor DarkGray }
function Write-Fail([string]$Msg)  {
    Write-Host "  ✕ $Msg" -ForegroundColor Red
    exit 1
}

function Write-Box([string]$Line1, [string]$Line2 = "") {
    $w = 58
    $bar = "─" * $w
    Write-Host ""
    Write-Host "╭$bar╮" -ForegroundColor DarkGray
    Write-Host "│  " -ForegroundColor DarkGray -NoNewline
    Write-Host $Line1.PadRight($w - 4) -ForegroundColor White -NoNewline
    Write-Host "  │" -ForegroundColor DarkGray
    if ($Line2 -ne "") {
        Write-Host "│  " -ForegroundColor DarkGray -NoNewline
        Write-Host $Line2.PadRight($w - 4) -ForegroundColor Gray -NoNewline
        Write-Host "  │" -ForegroundColor DarkGray
    }
    Write-Host "╰$bar╯" -ForegroundColor DarkGray
}

function Find-WarpCli {
    $cmd = Get-Command warp-cli.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @(
        "$env:ProgramFiles\Cloudflare\Cloudflare WARP\warp-cli.exe",
        "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe"
    )) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}

$openhopDir = "$env:LOCALAPPDATA\sethop"
$legacyDir = "$env:LOCALAPPDATA\openhop-setup"
$openhopExe = if (Test-Path "$openhopDir\openhop.exe") { "$openhopDir\openhop.exe" } elseif (Test-Path "$legacyDir\openhop.exe") { "$legacyDir\openhop.exe" } else { "$openhopDir\openhop.exe" }

if ($Mode -eq "status") {
    $proc = Get-Process -Name "openhop" -ErrorAction SilentlyContinue
    $cur = if ($proc) { "unlimited" } elseif (Test-Path $openhopExe) { "account" } else { "uninstalled" }
    Write-Output "mode=$cur platform=windows"
    exit 0
}

if ($Mode -eq "unlimited") {
    Write-Box "sethop  ·  switching to unlimited mode" "WARP + openhop + automatic rotation"

    Write-Step "1/3" "Checking Cloudflare WARP"
    $warpPath = Find-WarpCli
    if (-not $warpPath) {
        Write-Fail "Cloudflare WARP not found — run installers\install.ps1 first"
    }
    Write-Ok "warp-cli found ($warpPath)"

    Write-Step "2/3" "Checking openhop"
    if (-not (Test-Path $openhopExe)) {
        Write-Fail "openhop.exe not found — run installers\install.ps1 first"
    }
    Write-Ok "openhop.exe found ($openhopExe)"

    Write-Step "3/3" "Starting openhop"
    try {
        Get-Process -Name "openhop" -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Milliseconds 600
        Start-Process $openhopExe -ArgumentList "--tray" -WorkingDirectory $openhopDir
        Write-Ok "openhop started in tray"
    } catch {
        Write-Fail "Failed to start openhop: $_"
    }

    Write-Box "Unlimited mode active" "Use OpenCode normally — auto-rotation is enabled"
} else {
    Write-Box "sethop  ·  switching to account mode" "Direct connection — routing disabled"

    Write-Step "1/2" "Stopping openhop"
    $procs = Get-Process -Name "openhop" -ErrorAction SilentlyContinue
    if ($procs) {
        try {
            $procs | Stop-Process -Force
            Write-Ok "openhop stopped"
        } catch {
            Write-Fail "Failed to stop openhop: $_"
        }
    } else {
        Write-Ok "openhop was not running"
    }

    Write-Step "2/2" "WARP status"
    Write-Muted "WARP remains installed for quick switching back"
    Write-Muted "Switch back anytime with: toggle.ps1 unlimited"

    Write-Box "Account mode active" "OpenCode now connects directly without routing"
}

Write-Host ""
