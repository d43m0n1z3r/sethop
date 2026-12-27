#!/bin/bash
# openhop automated setup
# 
# This script installs Cloudflare WARP and openhop on Debian/Ubuntu/Kali Linux.
# It handles the full setup: WARP repository, installation, openhop source,
# sudoers configuration, and verification.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/<user>/<repo>/main/install.sh | bash
#
# Options:
#   --no-lane  Skip the lane shim (opencode won't be wrapped - you get WARP
#             /64 rotation but no edge pinning)
#
# Or download and run:
#   chmod +x install.sh
#   ./install.sh
#   ./install.sh --no-lane  # skip lane shim

INSTALL_LANE=true

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

say() { echo -e "${NC}  $*"; }
ok() { echo -e "${GREEN}✓${NC} $*"; }
bad() { echo -e "${RED}✗${NC} $*"; }
die() { bad "$*"; exit 1; }

# Parse arguments
for arg in "$@"; do
    case "$arg" in
        --no-lane)
            INSTALL_LANE=false
            ;;
        *)
            die "Unknown argument: $arg. Use --no-lane to skip lane shim"
            ;;
    esac
done

say "=================================================="
say "openhop automated setup"
say "=================================================="
say ""

# ---------------------------------------------------------------- prerequisites
say "Checking prerequisites..."

[ "$(id -u)" = "0 ] && die "run me as your normal user, not root"
command -v systemctl >/dev/null 2>&1 || die "systemd not found — this requires systemd"
command -v python3 >/dev/null 2>&1 || die "python3 required"
command -v curl >/dev/null 2>&1 || die "curl required"
[ -e /dev/net/tun ] || die "/dev/net/tun missing — enable TUN in your VM/WSL settings"

ok "Prerequisites met"

# ---------------------------------------------------------------- detect distro
say "Detecting package manager..."
PKR=""
command -v apt-get >/dev/null 2>&1 && PKR=apt
[ -z "$PKR" ] && command -v dnf >/dev/null 2>&1 && PKR=dnf
[ -z "$PKR" ] && command -v pacman >/dev/null 2>&1 && PKR=pacman
[ -z "$PKR" ] && command -v zypper >/dev/null 2>&1 && PKR=zypper

[ -z "$PKR" ] && die "no supported package manager found (apt/dnf/pacman/zypper)"
ok "Package manager: $PKR"

# ---------------------------------------------------------------- install Cloudflare WARP
say "Installing Cloudflare WARP..."

if command -v warp-cli >/dev/null 2>&1; then
    ok "warp-cli already installed, skipping"
else
    say "Adding Cloudflare WARP repository..."
    curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
    echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ bookworm main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list
    
    say "Updating package list..."
    sudo apt update
    
    say "Installing cloudflare-warp..."
    sudo apt install -y cloudflare-warp
    ok "Cloudflare WARP installed"
fi

# ---------------------------------------------------------------- download openhop
say "Downloading openhop source..."
OPENHOP_DIR="$HOME/.local/share/openhop-setup"
mkdir -p "$OPENHOP_DIR"
cd "$OPENHOP_DIR"

if [ -d "openhop-e796fe9" ]; then
    ok "openhop source already downloaded, skipping"
else
    curl -fsSL https://openhop.cfd/download/openhop-source-e796fe9.zip -o openhop-source.zip
    unzip -q openhop-source.zip
    rm openhop-source.zip
    ok "openhop source downloaded"
fi

# ---------------------------------------------------------------- skip lane if requested
if [ "$INSTALL_LANE" = false ]; then
    say "Skipping lane shim installation (--no-lane flag)"
    say ""
    say "WARP-only mode: you get /64 rotation but no edge pinning"
    say "To use WARP, set: export HTTP_PROXY=http://127.0.0.1:40000 HTTPS_PROXY=http://127.0.0.1:40000"
    say ""
    say "Verification:"
    command -v warp-cli >/dev/null 2>&1 || die "warp-cli not found"
    systemctl is-active --quiet warp-svc.service || die "WARP service not running - start Cloudflare One Client"
    ok "WARP verified - you can set HTTP_PROXY manually"
    say ""
    say "=================================================="
    ok "Installation complete (WARP only mode)!"
    say "=================================================="
    exit 0
fi

# ---------------------------------------------------------------- run openhop installer
say "Running openhop installer..."
cd openhop-e796fe9
bash install.sh

# ---------------------------------------------------------------- fix sudoers (if installer failed this part)
say "Setting up passwordless sudo for keeper restart..."
SUDOERS_FILE="/etc/sudoers.d/opencode-unlimited"
if [ ! -f "$SUDOERS_FILE" ]; then
    echo "daemonizer ALL=(root) NOPASSWD: /usr/bin/systemctl stop opencode-unlimited-keeper, /usr/bin/systemctl start opencode-unlimited-keeper" | sudo tee "$SUDOERS_FILE"
    ok "Sudoers configured"
else
    ok "Sudoers already configured"
fi

# ---------------------------------------------------------------- restart guard service
say "Restarting zen-guard service..."
systemctl --user restart opencode-unlimited-guard.service
ok "zen-guard restarted"

# ---------------------------------------------------------------- verification
say "Verifying installation..."

# Check WARP
command -v warp-cli >/dev/null 2>&1 || die "warp-cli not found"

# Check services
systemctl is-active --quiet opencode-unlimited-keeper.service || die "keeper service not running"
systemctl --user is-active --quiet opencode-unlimited-guard.service || die "guard service not running"

# Check egress
WARP_IP=$(curl -s --max-time 10 --proxy http://127.0.0.1:40000 https://api.ipify.org 2>/dev/null || "")
if [[ "$WARP_IP" =~ ^[0-9a-fA-F:]+$ ]] || [[ "$WARP_IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    ok "Egress verified: $WARP_IP (Cloudflare)"
else
    bad "Egress verification failed - check WARP is connected"
fi

# Check shim
if [ -x "$HOME/.local/bin/opencode" ]; then
    ok "Lane shim installed at ~/.local/bin/opencode"
else
    bad "Lane shim not found"
fi

say ""
say "=================================================="
ok "Installation complete!"
say "=================================================="
say ""
say "Close and reopen your terminal, then run:"
say "  opencode"
say ""
say "First launch will set up device identity (login if asked - free tier)"
say ""
say "Manual controls:"
say "  opencode-unlimited-hop      # force fresh identity now"
say "  opencode-unlimited-doctor    # health check"
say ""
