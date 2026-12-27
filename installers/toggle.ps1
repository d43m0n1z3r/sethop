# openhop mode toggle for Windows
#
# Switch between routing modes:
#   unlimited — WARP + openhop + automatic rotation (free tier)
#   account   — no routing, uses your OpenCode account directly
#
# Usage:
#   .\toggle.ps1 unlimited   # enable routing
#   .\toggle.ps1 account     # disable routing

param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("unlimited", "account")]
    [string]$Mode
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
if ($Mode -eq "unlimited") {
    Write-Color "  ╔════════════════════════════════════════════════╗" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ║   🚀 Activating Unlimited Mode                ║" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ║   WARP + openhop + Auto Rotation             ║" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ╚════════════════════════════════════════════════╝" "Cyan"
} else {
    Write-Color "  ╔════════════════════════════════════════════════╗" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ║   🔒 Switching to Account Mode                ║" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ║   Direct Connection - No Routing             ║" "Cyan"
    Write-Color "  ║                                               ║" "Cyan"
    Write-Color "  ╚════════════════════════════════════════════════╝" "Cyan"
}
Write-Color ""

if ($Mode -eq "unlimited") {
    Write-Info "Enabling routing and automatic rotation..."
} else {
    Write-Info "Disabling routing, using direct connection..."
}

# Paths
$openhopDir = "$env:LOCALAPPDATA\openhop-setup"
$openhopExe = "$openhopDir\openhop.exe"
$warpPath = "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe"

# Enable unlimited mode
if ($Mode -eq "unlimited") {
    # Check if WARP is installed
    if (-not (Test-Path $warpPath)) {
        Write-Color "  [1/3] WARP not found - please run install.ps1 first" "Yellow"
        Write-Error "WARP installation required"
    } else {
        Write-Success "WARP already installed"
    }

    # Check if openhop is installed
    if (-not (Test-Path $openhopExe)) {
        Write-Color "  [2/3] openhop not found - please run install.ps1 first" "Yellow"
        Write-Error "openhop installation required"
    } else {
        Write-Success "openhop already installed"
    }

    # Stop any existing openhop processes
    Write-Color "  [3/3] Starting openhop..." "White"
    try {
        Get-Process -Name "openhop" -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Seconds 1
        Start-Process $openhopExe -ArgumentList "--tray" -WindowStyle Normal
        Write-Success "openhop started"
    } catch {
        Write-Error "Failed to start openhop: $_"
    }

    Write-Color ""
    Write-Success "Switched to unlimited mode"
    Write-Color "Use OpenCode as normal - openhop handles the rest" "Cyan"

# Enable account mode
} else {
    # Stop openhop
    Write-Color "  [1/2] Stopping openhop..." "White"
    try {
        Get-Process -Name "openhop" -ErrorAction SilentlyContinue | Stop-Process -Force
        Write-Success "openhop stopped"
    } catch {
        Write-Color "  openhop was not running" "Yellow"
    }

    # Optionally disable WARP (leave it installed for quick switch back)
    Write-Color "  [2/2] WARP remains installed for quick switch back" "White"
    Write-Color "      (disable via Cloudflare One Client if desired)" "Yellow"

    Write-Color ""
    Write-Success "Switched to account mode"
    Write-Color "Use OpenCode normally with your account" "Cyan"
}

Write-Color ""
Write-Color "==================================================" "White"
Write-Success "Mode switch complete!"
Write-Color "==================================================" "White"
Write-Color ""
Write-Color "    ┌──────────────────────────────────────┐" "Green"
if ($Mode -eq "unlimited") {
    Write-Color "    │                                      │" "Green"
    Write-Color "    │   🚀 Unlimited Mode Active           │" "Green"
    Write-Color "    │                                      │" "Green"
    Write-Color "    │   Auto-rotation enabled              │" "Green"
    Write-Color "    │                                      │" "Green"
} else {
    Write-Color "    │                                      │" "Green"
    Write-Color "    │   🔒 Account Mode Active              │" "Green"
    Write-Color "    │                                      │" "Green"
    Write-Color "    │   Direct connection                  │" "Green"
    Write-Color "    │                                      │" "Green"
}
Write-Color "    └──────────────────────────────────────┘" "Green"
Write-Color ""
