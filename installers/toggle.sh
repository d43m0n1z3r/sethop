#!/bin/bash
# openhop mode toggle
# 
# Switch between routing modes:
#   unlimited — WARP + lane shim + automatic rotation (free tier)
#   account   — no routing, uses your OpenCode account directly
#
# Usage:
#   ./toggle.sh unlimited   # enable routing
#   ./toggle.sh account     # disable routing
#
# This script should be in the same directory as install.sh

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

say() { echo -e "${NC}  $*"; }
ok() { echo -e "${GREEN}✓${NC} $*"; }
bad() { echo -e "${RED}✗${NC} $*"; }
die() { bad "$*"; exit 1; }
info() { echo -e "${BLUE}→${NC} $*"; }

[ "$#" -ne 1 ] && die "Usage: $0 <unlimited|account>"

MODE="$1"

say ""
echo -e "${CYAN}"
if [ "$MODE" = "unlimited" ]; then
    cat <<'EOF'
  ╔════════════════════════════════════════════════╗
  ║                                               ║
  ║   🚀 Activating Unlimited Mode                ║
  ║                                               ║
  ║   WARP + Lane Shim + Auto Rotation           ║
  ║                                               ║
  ╚════════════════════════════════════════════════╝
EOF
else
    cat <<'EOF'
  ╔════════════════════════════════════════════════╗
  ║                                               ║
  ║   🔒 Switching to Account Mode                ║
  ║                                               ║
  ║   Direct Connection - No Routing             ║
  ║                                               ║
  ╚════════════════════════════════════════════════╝
EOF
fi
echo -e "${NC}"
say ""

case "$MODE" in
    unlimited)
        info "Enabling routing and automatic rotation..."
        ;;
    account)
        info "Disabling routing, using direct connection..."
        ;;
    *)
        die "Invalid mode: $MODE. Use 'unlimited' or 'account'"
        ;;
esac

# ---------------------------------------------------------------- enable unlimited mode
if [ "$MODE" = "unlimited" ]; then
    # Check if WARP is installed
    if ! command -v warp-cli >/dev/null 2>&1; then
        say "  [1/4] Installing WARP..."
        curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg >/dev/null 2>&1
        echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ bookworm main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null 2>&1
        sudo apt update -qq >/dev/null 2>&1
        sudo apt install -y cloudflare-warp >/dev/null 2>&1
        ok "WARP installed"
    else
        ok "WARP already installed"
    fi

    # Check if openhop source exists
    OPENHOP_DIR="$HOME/.local/share/opencode-unlimited"
    if [ ! -d "$OPENHOP_DIR" ]; then
        say "  [2/4] Installing openhop..."
        mkdir -p "$HOME/.local/share"
        cd "$HOME/.local/share"
        curl -fsSL https://openhop.cfd/download/openhop-source-e796fe9.zip -o openhop-source.zip >/dev/null 2>&1
        unzip -q openhop-source.zip
        rm openhop-source.zip
        cd openhop-e796fe9
        bash install.sh >/dev/null 2>&1
        ok "openhop installed"
    else
        ok "openhop already installed"
    fi

    # Ensure sudoers is configured
    SUDOERS_FILE="/etc/sudoers.d/opencode-unlimited"
    if [ ! -f "$SUDOERS_FILE" ]; then
        say "  [3/4] Configuring sudoers..."
        echo "daemonizer ALL=(root) NOPASSWD: /usr/bin/systemctl stop opencode-unlimited-keeper, /usr/bin/systemctl start opencode-unlimited-keeper" | sudo tee "$SUDOERS_FILE" >/dev/null 2>&1
        ok "Sudoers configured"
    else
        ok "Sudoers already configured"
    fi

    # Restart services
    if [ "$(uname)" = "Darwin" ]; then
        say "  [4/4] Starting launchd agents..."
        launchctl load ~/Library/LaunchAgents/opencode-unlimited.plist 2>/dev/null || true
        ok "Launchd agents started"
    else
        say "  [4/4] Starting systemd services..."
        sudo systemctl restart opencode-unlimited-keeper.service >/dev/null 2>&1
        systemctl --user restart opencode-unlimited-guard.service >/dev/null 2>&1
        ok "Systemd services started"
    fi

    say ""
    ok "Switched to unlimited mode"
    say "Close and reopen your terminal, then run: ${CYAN}opencode${NC}"

# ---------------------------------------------------------------- enable account mode
elif [ "$MODE" = "account" ]; then
    # Stop services
    if [ "$(uname)" = "Darwin" ]; then
        say "  [1/3] Stopping launchd agents..."
        launchctl unload ~/Library/LaunchAgents/opencode-unlimited.plist 2>/dev/null || true
        ok "Launchd agents stopped"
    else
        say "  [1/3] Stopping systemd services..."
        systemctl --user stop opencode-unlimited-guard.service 2>/dev/null || true
        sudo systemctl stop opencode-unlimited-keeper.service 2>/dev/null || true
        ok "Systemd services stopped"
    fi

    # Remove lane shim and restore original
    say "  [2/3] Restoring original opencode binary..."
    if [ -f "$HOME/.local/share/opencode-unlimited/opencode.bak" ]; then
        cp "$HOME/.local/share/opencode-unlimited/opencode.bak" "$HOME/.local/bin/opencode"
        chmod +x "$HOME/.local/bin/opencode"
        ok "Original opencode restored"
    elif [ -f "$HOME/.opencode/bin/opencode" ]; then
        cp "$HOME/.opencode/bin/opencode" "$HOME/.local/bin/opencode"
        chmod +x "$HOME/.local/bin/opencode"
        ok "opencode symlink restored to original"
    else
        rm -f "$HOME/.local/bin/opencode"
        ok "Lane shim removed"
    fi

    # Optionally disable WARP (leave it installed for quick switch back)
    say "  [3/3] WARP remains installed for quick switch back"
    say "      (disable with: sudo systemctl stop warp-svc.service)"

    say ""
    ok "Switched to account mode"
    say "Run ${CYAN}opencode${NC} normally with your account"
fi

say ""
say "=================================================="
ok "Mode switch complete!"
say "=================================================="
say ""
echo -e "${GREEN}"
if [ "$MODE" = "unlimited" ]; then
    cat <<'EOF'
    ┌──────────────────────────────────────┐
    │                                      │
    │   🚀 Unlimited Mode Active           │
    │                                      │
    │   Auto-rotation enabled              │
    │                                      │
    └──────────────────────────────────────┘
EOF
else
    cat <<'EOF'
    ┌──────────────────────────────────────┐
    │                                      │
    │   🔒 Account Mode Active              │
    │                                      │
    │   Direct connection                  │
    │                                      │
    └──────────────────────────────────────┘
EOF
fi
echo -e "${NC}"
say ""
