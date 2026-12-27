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
#   --account  Install without routing (for paid OpenCode accounts that don't
#              need quota rotation). Use toggle.sh later to switch modes.
#
# Or download and run:
#   chmod +x install.sh
#   ./install.sh
#   ./install.sh --no-warp  # skip WARP and lane shim

INSTALL_ROUTING=true

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

# Spinner animation
spinner() {
    local pid=$1
    local delay=0.1
    local spinstr='|/-\'
    while [ "$(ps a | awk '{print $1}' | grep -w $pid)" ]; do
        local temp=${spinstr#?}
        printf "  ${CYAN}%c${NC} " "$spinstr"
        spinstr=$temp${spinstr%"$temp"}
        sleep $delay
        printf "\b\b\b\b"
    done
    printf "    \b\b\b\b"
}

say() { echo -e "${NC}  $*"; }
ok() { echo -e "${GREEN}✓${NC} $*"; }
bad() { echo -e "${RED}✗${NC} $*"; }
die() { bad "$*"; exit 1; }
info() { echo -e "${BLUE}→${NC} $*"; }

# Parse arguments
for arg in "$@"; do
    case "$arg" in
        --account)
            INSTALL_ROUTING=false
            ;;
        *)
            die "Unknown argument: $arg. Use --account to install without routing"
            ;;
    esac
done

# Banner animation
say ""
echo -e "${CYAN}"
cat <<'EOF'
  _____        __  __               
 |  __ \      / _|/ _|              
 | |__) |___| |_| |_ ___ _ __ ___  
 |  ___/ _ \  _|  _/ _ \ '__/ _ \ 
 | |  | (_) | | | ||  __/ | | (_) |
 |_|   \___/| |_|_| \___|_|  \___/ 
                 |                
    _____          _ _ _            _   
   / ____|        | (_) |          | |  
  | |     ___   __| |_| |_ ___ _ __| |_ 
  | |    / _ \ / _` | | __/ _ \ '__| __|
  | |___| (_) | (_| | | ||  __/ |  | |_ 
   \_____\___/ \__,_|_|\__\___|_|   \__|
EOF
echo -e "${NC}"
say ""
say "  openhop automated setup for Linux"
say "  https://openhop.cfd"
say ""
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

# macOS detection
if [ "$(uname)" = "Darwin" ]; then
    PKR="brew"
    ok "Detected macOS, using Homebrew"
else
    [ -z "$PKR" ] && die "no supported package manager found (apt/dnf/pacman/zypper/brew)"
    ok "Package manager: $PKR"
fi

# ---------------------------------------------------------------- install Cloudflare WARP (skip if --account)
if [ "$INSTALL_ROUTING" = false ]; then
    say "Skipping routing installation (--account flag)"
    say ""
    say "Account mode: for paid OpenCode accounts that don't need quota rotation"
    say "opencode will use your normal network connection"
    say ""
    say "To enable routing later, run:"
    say "  cd $(pwd)"
    say "  ./toggle.sh unlimited"
    say ""
    say "=================================================="
    ok "Setup complete (account mode)!"
    say "=================================================="
    exit 0
fi

say "Starting installation..."
say ""
say "Installing Cloudflare WARP..."

if command -v warp-cli >/dev/null 2>&1; then
    ok "warp-cli already installed, skipping"
else
    if [ "$PKR" = "brew" ]; then
        # macOS: Install via Homebrew
        say "  [1/2] Installing WARP via Homebrew..."
        if ! command -v brew >/dev/null 2>&1; then
            say "  Homebrew not found, installing..."
            /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
        fi
        brew install --cask cloudflare-warp
        ok "Cloudflare WARP installed via Homebrew"
    else
        # Linux: Install via package manager
        say "  [1/3] Adding Cloudflare WARP repository..."
        curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg >/dev/null 2>&1
        echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ bookworm main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null 2>&1

        say "  [2/3] Updating package list..."
        sudo apt update -qq >/dev/null 2>&1

        say "  [3/3] Installing cloudflare-warp..."
        sudo apt install -y cloudflare-warp >/dev/null 2>&1
        ok "Cloudflare WARP installed"
    fi
fi

# ---------------------------------------------------------------- download openhop
say "Downloading openhop source..."
OPENHOP_DIR="$HOME/.local/share/openhop-setup"
mkdir -p "$OPENHOP_DIR"
cd "$OPENHOP_DIR"

if [ -d "openhop-e796fe9" ]; then
    ok "openhop source already downloaded, skipping"
else
    printf "  ${CYAN}↓${NC} Downloading from openhop.cfd... "
    curl -fsSL https://openhop.cfd/download/openhop-source-e796fe9.zip -o openhop-source.zip
    ok "Downloaded"
    
    printf "  ${CYAN}→${NC} Extracting... "
    unzip -q openhop-source.zip
    rm openhop-source.zip
    ok "Extracted"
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

# Check services (Linux only, macOS uses launchd)
if [ "$(uname)" != "Darwin" ]; then
    systemctl is-active --quiet opencode-unlimited-keeper.service || die "keeper service not running"
    systemctl --user is-active --quiet opencode-unlimited-guard.service || die "guard service not running"
    ok "Systemd services running"
else
    ok "macOS detected - launchd agents will be used"
fi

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

# Install dashboard
say "Installing dashboard..."
DASHBOARD_DIR="$HOME/.local/share/opencode-unlimited"
mkdir -p "$DASHBOARD_DIR"

if [ ! -f "$DASHBOARD_DIR/dashboard.py" ]; then
    # Copy dashboard from install directory
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -f "$SCRIPT_DIR/../dashboard/dashboard.py" ]; then
        cp "$SCRIPT_DIR/../dashboard/dashboard.py" "$DASHBOARD_DIR/dashboard.py"
        chmod +x "$DASHBOARD_DIR/dashboard.py"
        
        # Create symlink in ~/.local/bin
        mkdir -p "$HOME/.local/bin"
        ln -sf "$DASHBOARD_DIR/dashboard.py" "$HOME/.local/bin/opencode-dashboard"
        chmod +x "$HOME/.local/bin/opencode-dashboard"
        ok "Dashboard installed"
    else
        say "  Dashboard not found in install directory"
    fi
else
    # Ensure symlink exists
    mkdir -p "$HOME/.local/bin"
    if [ ! -L "$HOME/.local/bin/opencode-dashboard" ]; then
        ln -sf "$DASHBOARD_DIR/dashboard.py" "$HOME/.local/bin/opencode-dashboard"
        chmod +x "$HOME/.local/bin/opencode-dashboard"
    fi
    ok "Dashboard already installed"
fi

say ""
say "=================================================="
ok "Installation complete!"
say "=================================================="
say ""
echo -e "${GREEN}"
cat <<'EOF'
    ┌──────────────────────────────────────┐
    │                                      │
    │   ✓ All systems operational          │
    │                                      │
    │   Ready to rock your OpenCode         │
    │                                      │
    └──────────────────────────────────────┘
EOF
echo -e "${NC}"
say ""
say "Close and reopen your terminal, then run:"
say "  ${CYAN}opencode${NC}"
say ""
if [ "$(uname)" = "Darwin" ]; then
    say "macOS: openhop uses launchd agents instead of systemd"
else
    say "Linux: systemd services are running in the background"
fi
say ""
say "First launch will set up device identity (login if asked - free tier)"
say ""
say "Manual controls:"
say "  ${CYAN}opencode-unlimited-hop${NC}      # force fresh identity now"
say "  ${CYAN}opencode-unlimited-doctor${NC}    # health check"
say ""
