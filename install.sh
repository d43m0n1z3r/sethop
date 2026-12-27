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
#   --no-warp  Skip WARP installation and lane shim (for paid OpenCode accounts
#             that don't need routing/rotation)
#
# Or download and run:
#   chmod +x install.sh
#   ./install.sh
#   ./install.sh --no-warp  # skip WARP and lane shim

INSTALL_WARP=true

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
        --no-warp)
            INSTALL_WARP=false
            ;;
        *)
            die "Unknown argument: $arg. Use --no-warp to skip WARP installation"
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

# ---------------------------------------------------------------- install Cloudflare WARP (skip if --no-warp)
if [ "$INSTALL_WARP" = false ]; then
    say "Skipping WARP installation (--no-warp flag)"
    say ""
    say "No routing mode: for paid OpenCode accounts that don't need quota rotation"
    say "opencode will use your normal network connection"
    say ""
    say "=================================================="
    ok "Setup complete (no routing)!"
    say "=================================================="
    exit 0
fi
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
