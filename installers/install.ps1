# sethop automated setup for Windows
#
# Installs Cloudflare WARP, openhop, toggle script, and sethop-dash.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -Account
#   powershell -ExecutionPolicy Bypass -File installers\install.ps1 -NoWarp

param(
    [switch]$Account,
    [switch]$NoWarp,
    [switch]$SkipDashboard
)

$ErrorActionPreference = "Stop"

# ---------------------------------------------------------------- styling
function Write-Step([string]$Num, [string]$Msg) {
    Write-Host ""
    Write-Host "[$Num] " -ForegroundColor Cyan -NoNewline
    Write-Host $Msg -ForegroundColor White
}
function Write-Ok([string]$Msg)   { Write-Host "  ● $Msg" -ForegroundColor Green }
function Write-Warn([string]$Msg) { Write-Host "  ◐ $Msg" -ForegroundColor Yellow }
function Write-Muted([string]$Msg){ Write-Host "  $Msg" -ForegroundColor DarkGray }
function Write-Fail([string]$Msg) {
    Write-Host "  ✕ $Msg" -ForegroundColor Red
    exit 1
}

function Write-Box([string]$Line1, [string]$Line2 = "") {
    $w = 58
    $bar = "─" * $w
    Write-Host ""
    Write-Host "╭$bar╮" -ForegroundColor DarkGray
    $p1 = $Line1.PadRight($w - 4)
    Write-Host "│  " -ForegroundColor DarkGray -NoNewline
    Write-Host $p1 -ForegroundColor White -NoNewline
    Write-Host "  │" -ForegroundColor DarkGray
    if ($Line2 -ne "") {
        $p2 = $Line2.PadRight($w - 4)
        Write-Host "│  " -ForegroundColor DarkGray -NoNewline
        Write-Host $p2 -ForegroundColor Gray -NoNewline
        Write-Host "  │" -ForegroundColor DarkGray
    }
    Write-Host "╰$bar╯" -ForegroundColor DarkGray
}

function Find-WarpCli {
    $cmd = Get-Command warp-cli.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        "$env:ProgramFiles\Cloudflare\Cloudflare WARP\warp-cli.exe",
        "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe"
    )
    foreach ($p in $candidates) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}

function Install-Dashboard([string]$OpenhopDir, [string]$ScriptDir) {
    if ($SkipDashboard) {
        Write-Muted "Dashboard installation skipped (-SkipDashboard)"
        return
    }

    New-Item -ItemType Directory -Force -Path $OpenhopDir | Out-Null
    $srcDash = if ($ScriptDir) { Join-Path $ScriptDir "..\dashboard\dashboard.py" } else { $null }
    $srcToggle = if ($ScriptDir) { Join-Path $ScriptDir "toggle.ps1" } else { $null }

    $repoRawBase = "https://raw.githubusercontent.com/d43m0n1z3r/sethop/main"
    $destDash = Join-Path $OpenhopDir "dashboard.py"
    $destToggle = Join-Path $OpenhopDir "toggle.ps1"
    $dashReady = $false

    if ($srcDash -and (Test-Path $srcDash)) {
        Copy-Item $srcDash $destDash -Force
        $dashReady = $true
    } else {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri "$repoRawBase/dashboard/dashboard.py" -OutFile $destDash -UseBasicParsing
            $dashReady = $true
        } catch {
            Write-Warn "Could not download dashboard.py: $_"
        }
    }

    if ($dashReady) {
        # Create sethop-dash.cmd wrapper so the command works from any terminal
        $cmdWrapper = @"
@echo off
where python >nul 2>&1
if %errorlevel% equ 0 (
    python "%~dp0dashboard.py" %*
    exit /b %errorlevel%
)
where py >nul 2>&1
if %errorlevel% equ 0 (
    py -3 "%~dp0dashboard.py" %*
    exit /b %errorlevel%
)
echo Python 3 not found. Install Python 3 and re-run. >&2
exit /b 1
"@
        Set-Content -Path (Join-Path $OpenhopDir "sethop-dash.cmd") -Value $cmdWrapper -Encoding ASCII
        Write-Ok "Dashboard installed -> $OpenhopDir\sethop-dash.cmd"
    } else {
        Write-Warn "dashboard.py not found and download failed; skipped"
    }

    if ($srcToggle -and (Test-Path $srcToggle)) {
        Copy-Item $srcToggle $destToggle -Force
        Write-Ok "Toggle script installed -> $destToggle"
    } else {
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri "$repoRawBase/installers/toggle.ps1" -OutFile $destToggle -UseBasicParsing
            Write-Ok "Toggle script downloaded & installed -> $destToggle"
        } catch {
            Write-Warn "Could not download toggle.ps1: $_"
        }
    }

    # Add install directory to user PATH
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if (-not $userPath) { $userPath = "" }
    $parts = $userPath.Split(";") | Where-Object { $_ -ne "" }
    if ($parts -notcontains $OpenhopDir) {
        $newPath = ($parts + $OpenhopDir) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Warn "Added $OpenhopDir to user PATH (open a new terminal to use sethop-dash)"
    }

    # Soft check for Python + blessed
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pyCmd) { $pyCmd = Get-Command py -ErrorAction SilentlyContinue }
    if (-not $pyCmd) {
        Write-Warn "Python 3 not found — install it to use sethop-dash"
    } else {
        & $pyCmd.Source -c "import blessed" 2>$null
        if ($LASTEXITCODE -ne 0) {
            Write-Warn "Python package 'blessed' is missing (interactive mode requires: pip install blessed)"
        } else {
            Write-Ok "Python dependency 'blessed' ready"
        }
    }
}

$scriptDir = $PSScriptRoot
$openhopDir = "$env:LOCALAPPDATA\sethop"
$openhopExe = "$openhopDir\openhop.exe"
$skipRouting = $Account -or $NoWarp
$modeLabel = if ($Account) { "account" } elseif ($NoWarp) { "no-warp" } else { "unlimited" }

Write-Box "sethop  ·  automated setup (windows)" "https://openhop.cfd  ·  mode: $modeLabel"

# ---------------------------------------------------------------- 1: prerequisites
Write-Step "1/5" "Checking prerequisites"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Fail "Run this script from an Administrator PowerShell window"
}

$osVersion = [Environment]::OSVersion.Version
if ($osVersion.Major -lt 10) {
    Write-Fail "Windows 10 or 11 (64-bit) is required"
}
if (-not [Environment]::Is64BitOperatingSystem) {
    Write-Fail "64-bit Windows is required"
}
Write-Ok "Platform: Windows $($osVersion.Major) (x64, elevated)"

# ---------------------------------------------------------------- account / no-warp path
if ($skipRouting) {
    Write-Step "2/2" "Installing dashboard (no routing)"
    Write-Muted "Routing skipped ($modeLabel mode) — opencode uses your direct network"
    Install-Dashboard -OpenhopDir $openhopDir -ScriptDir $scriptDir
    Write-Box "Setup complete  ·  $modeLabel mode" "Switch later with: toggle.ps1 unlimited"
    exit 0
}

# ---------------------------------------------------------------- 2: WARP
Write-Step "2/5" "Installing Cloudflare WARP"

$warpPath = Find-WarpCli
if ($warpPath) {
    Write-Ok "warp-cli already installed ($warpPath)"
} else {
    $warpUrl = "https://1111-releases.cloudflareclient.com/windows/Cloudflare_WARP_Release-x64.msi"
    $warpInstaller = Join-Path $env:TEMP "Cloudflare_WARP_Release-x64.msi"
    Write-Muted "Downloading $warpUrl..."
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $warpUrl -OutFile $warpInstaller -UseBasicParsing
    } catch {
        Write-Fail "Failed to download WARP installer: $_"
    }

    Write-Muted "Running silent MSI installer..."
    $proc = Start-Process msiexec.exe -ArgumentList "/i `"$warpInstaller`" /quiet /norestart" -Wait -PassThru
    Remove-Item $warpInstaller -ErrorAction SilentlyContinue
    if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {
        Write-Fail "Cloudflare WARP MSI exited with code $($proc.ExitCode)"
    }
    $warpPath = Find-WarpCli
    if ($proc.ExitCode -eq 3010) {
        Write-Warn "Cloudflare WARP installed (reboot may be required)"
    } else {
        Write-Ok "Cloudflare WARP installed"
    }
}

# ---------------------------------------------------------------- 3: openhop
Write-Step "3/5" "Downloading openhop"

New-Item -ItemType Directory -Force -Path $openhopDir | Out-Null
if (Test-Path $openhopExe) {
    Write-Ok "openhop.exe already present at $openhopExe"
} else {
    $openhopUrl = "https://openhop.cfd/download/openhop.exe"
    Write-Muted "Downloading $openhopUrl..."
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $openhopUrl -OutFile $openhopExe -UseBasicParsing
        Write-Ok "Downloaded openhop.exe"
    } catch {
        Write-Fail "Failed to download openhop.exe: $_"
    }
}

# ---------------------------------------------------------------- 4: launch & shortcut
Write-Step "4/5" "Launching openhop & creating shortcut"

try {
    Start-Process $openhopExe -ArgumentList "--tray" -WorkingDirectory $openhopDir
    Write-Ok "openhop launched in tray"
    Write-Muted "Complete the first-run setup in the openhop window and accept WARP terms"
} catch {
    Write-Warn "Could not launch openhop automatically: $_"
}

$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = Join-Path $desktopPath "openhop.lnk"
if (-not (Test-Path $shortcutPath)) {
    try {
        $wsh = New-Object -ComObject WScript.Shell
        $shortcut = $wsh.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $openhopExe
        $shortcut.WorkingDirectory = $openhopDir
        $shortcut.Description = "openhop - OpenCode routing control"
        $shortcut.Save()
        Write-Ok "Desktop shortcut created"
    } catch {
        Write-Warn "Could not create desktop shortcut: $_"
    }
} else {
    Write-Ok "Desktop shortcut already exists"
}

# ---------------------------------------------------------------- 5: dashboard & verify
Write-Step "5/5" "Installing dashboard & verifying setup"

Install-Dashboard -OpenhopDir $openhopDir -ScriptDir $scriptDir

$warpPath = Find-WarpCli
if ($warpPath) { Write-Ok "warp-cli verified ($warpPath)" } else { Write-Warn "warp-cli not found yet (check PATH or restart)" }
if (Test-Path $openhopExe) { Write-Ok "openhop.exe verified ($openhopExe)" } else { Write-Fail "openhop.exe missing at $openhopExe" }

Write-Box "Installation complete" "Run sethop-dash to monitor & control"
Write-Host ""
Write-Muted "Manual controls:"
Write-Host "    openhop.exe --hop        " -ForegroundColor Cyan -NoNewline; Write-Host "force a fresh IP now" -ForegroundColor Gray
Write-Host "    openhop.exe --doctor     " -ForegroundColor Cyan -NoNewline; Write-Host "run health diagnostics" -ForegroundColor Gray
Write-Host "    sethop-dash              " -ForegroundColor Cyan -NoNewline; Write-Host "open interactive control panel" -ForegroundColor Gray
Write-Host ""
