# openhop automated setup for Windows
#
# This script installs Cloudflare WARP and openhop on Windows.
# It handles the full setup: WARP installation, openhop download,
# and verification.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# Options:
#   -Account  Install without routing (for paid OpenCode accounts)
#
# Or download and run:
#   .\install.ps1
#   .\install.ps1 -Account  # skip routing

param(
    [switch]$Account
)

$ErrorActionPreference = "Stop"

# Colors
function Write-Color($Message, $Color = "White") {
    Write-Host $Message -ForegroundColor $Color
}

function Write-Success($Message) {
    Write-Color "✓ $Message" "Green"
}

function Write-Error($Message) {
    Write-Color "✗ $Message" "Red"
    exit 1
}

function Write-Info($Message) {
    Write-Color "→ $Message" "Cyan"
}

# Banner
Write-Color ""
Write-Color "  _____        __  __                " "Cyan"
Write-Color " |  __ \      / _|/ _|               " "Cyan"
Write-Color " | |__) |___| |_| |_ ___ _ __ ___   " "Cyan"
Write-Color " |  ___/ _ \  _|  _/ _ \ '__/ _ \  " "Cyan"
Write-Color " | |  | (_) | | | ||  __/ | | (_) | " "Cyan"
Write-Color " |_|   \___/| |_|_| \___|_|  \___/ " "Cyan"
Write-Color "                 |                   " "Cyan"
Write-Color "    _____          _ _ _            _   " "Cyan"
Write-Color "   / ____|        | (_) |          | |  " "Cyan"
Write-Color "  | |     ___   __| |_| |_ ___ _ __| |_ " "Cyan"
Write-Color "  | |    / _ \ / _` | | __/ _ \ '__| __|" "Cyan"
Write-Color "  | |___| (_) | (_| | | ||  __/ |  | |_ " "Cyan"
Write-Color "   \_____\___/ \__,_|_|\__\___|_|   \__|" "Cyan"
Write-Color ""
Write-Color "  openhop automated setup for Windows" "White"
Write-Color "  https://openhop.cfd" "White"
Write-Color ""
Write-Color "==================================================" "White"
Write-Color ""

# Check if running as admin
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Error "Please run this script as Administrator"
}

# Check prerequisites
Write-Info "Checking prerequisites..."

# Check Windows version
$osVersion = [Environment]::OSVersion.Version
if ($osVersion.Major -lt 10) {
    Write-Error "Windows 10 or 11 required"
}

# Check if curl is available
if (-not (Get-Command curl -ErrorAction SilentlyContinue)) {
    Write-Error "curl not found - Windows 10/11 should have curl built-in"
}

Write-Success "Prerequisites met"

# Account mode - skip routing
if ($Account) {
    Write-Color "Skipping routing installation (-Account flag)" "Yellow"
    Write-Color ""
    Write-Color "Account mode: for paid OpenCode accounts that don't need quota rotation" "White"
    Write-Color "opencode will use your normal network connection" "White"
    Write-Color ""
    Write-Color "To enable routing later, run:" "White"
    Write-Color "  .\toggle.ps1 unlimited" "Cyan"
    Write-Color ""
    Write-Color "==================================================" "White"
    Write-Success "Setup complete (account mode)!"
    Write-Color "==================================================" "White"
    exit 0
}

Write-Color "Starting installation..." "White"
Write-Color ""

# Check if WARP is installed
Write-Info "Checking Cloudflare WARP installation..."

$warpPath = "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe"
if (Test-Path $warpPath) {
    Write-Success "WARP already installed, skipping"
} else {
    Write-Color "  [1/2] Downloading Cloudflare WARP installer..." "White"
    $warpInstaller = "$env:TEMP\Cloudflare_WARP_Setup.exe"
    
    try {
        # Download from Cloudflare (direct download URL)
        Write-Color "     ↓ Downloading from Cloudflare..." "Cyan"
        Invoke-WebRequest -Uri "https://1111-retry.cloudflareclient.com/windows/setup/x64/Cloudflare_WARP_Release-x64.msi" -OutFile $warpInstaller -UseBasicParsing
        Write-Success "Downloaded"
    } catch {
        Write-Error "Failed to download WARP installer: $_"
    }

    Write-Color "  [2/2] Installing Cloudflare WARP..." "White"
    try {
        Start-Process msiexec -ArgumentList "/i `"$warpInstaller`" /quiet /norestart" -Wait
        Write-Success "Cloudflare WARP installed"
    } catch {
        Write-Error "Failed to install WARP: $_"
    }

    # Cleanup
    Remove-Item $warpInstaller -ErrorAction SilentlyContinue
}

# Download openhop
Write-Info "Downloading openhop..."

$openhopDir = "$env:LOCALAPPDATA\openhop-setup"
New-Item -ItemType Directory -Force -Path $openhopDir | Out-Null

$openhopExe = "$openhopDir\openhop.exe"
if (Test-Path $openhopExe) {
    Write-Success "openhop already downloaded, skipping"
} else {
    Write-Color "  ↓ Downloading from openhop.cfd..." "Cyan"
    try {
        Invoke-WebRequest -Uri "https://openhop.cfd/download/openhop.exe" -OutFile $openhopExe -UseBasicParsing
        Write-Success "Downloaded"
    } catch {
        Write-Error "Failed to download openhop: $_"
    }
}

# Run openhop for first-time setup
Write-Info "Running openhop first-time setup..."
try {
    Start-Process $openhopExe -ArgumentList "--tray" -WindowStyle Normal
    Write-Success "openhop launched"
    Write-Color "  Please complete the setup in the openhop window" "Yellow"
    Write-Color "  Accept WARP terms and let openhop configure everything" "Yellow"
} catch {
    Write-Error "Failed to launch openhop: $_"
}

# Verification
Write-Color ""
Write-Info "Verifying installation..."

# Check WARP
if (-not (Test-Path $warpPath)) {
    Write-Error "WARP not found at expected path"
}

# Check openhop
if (-not (Test-Path $openhopExe)) {
    Write-Error "openhop.exe not found"
}

Write-Success "WARP verified"
Write-Success "openhop verified"

# Create desktop shortcut (optional)
$desktopPath = [Environment]::GetFolderPath("Desktop")
$shortcutPath = "$desktopPath\openhop.lnk"
if (-not (Test-Path $shortcutPath)) {
    Write-Info "Creating desktop shortcut..."
    $wsh = New-Object -ComObject WScript.Shell
    $shortcut = $wsh.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $openhopExe
    $shortcut.WorkingDirectory = $openhopDir
    $shortcut.Description = "openhop - OpenCode unlimited"
    $shortcut.Save()
    Write-Success "Desktop shortcut created"
}

# Install dashboard
Write-Info "Installing dashboard..."
$dashboardScript = "$PSScriptRoot\..\dashboard\dashboard.py"
if (Test-Path $dashboardScript) {
    Copy-Item $dashboardScript $openhopDir -Force
    
    # Add to PATH via registry
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -notlike "*$openhopDir*") {
        [Environment]::SetEnvironmentVariable("Path", "$userPath;$openhopDir", "User")
        Write-Color "  Added to PATH (restart terminal to use)" "Yellow"
    }
    
    Write-Success "Dashboard installed"
} else {
    Write-Color "  Dashboard script not found in install directory" "Yellow"
}

Write-Color ""
Write-Color "==================================================" "White"
Write-Success "Installation complete!"
Write-Color "==================================================" "White"
Write-Color ""
Write-Color "    ┌──────────────────────────────────────┐" "Green"
Write-Color "    │                                      │" "Green"
Write-Color "    │   ✓ All systems operational          │" "Green"
Write-Color "    │                                      │" "Green"
Write-Color "    │   Ready to rock your OpenCode         │" "Green"
Write-Color "    │                                      │" "Green"
Write-Color "    └──────────────────────────────────────┘" "Green"
Write-Color ""
Write-Color "Next steps:" "White"
Write-Color "  1. Complete the setup in the openhop window" "Cyan"
Write-Color "  2. Use OpenCode as normal - openhop handles the rest" "Cyan"
Write-Color ""
Write-Color "Manual controls:" "White"
Write-Color "  openhop.exe --hop        # force fresh identity" "Cyan"
Write-Color "  openhop.exe --doctor     # health check" "Cyan"
Write-Color "  openhop.exe --tray       # start in tray" "Cyan"
Write-Color ""
