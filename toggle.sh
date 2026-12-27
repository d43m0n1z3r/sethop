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
NC='\033[0m'

say() { echo -e "${NC}  $*"; }
ok() { echo -e "${GREEN}✓${NC} $*"; }
bad() { echo -e "${RED}✗${NC} $*"; }
die() { bad "$*"; exit 1; }

[ "$#" -ne 1 ] && die "Usage: $0 <unlimited|account>"

MODE="$1"

case "$MODE" in
    unlimited)
        say "Switching to unlimited mode (routing enabled)..."
        ;;
    account)
        say "Switching to account mode (routing disabled)..."
        ;;
    *)
        die "Invalid mode: $MODE. Use 'unlimited' or 'account'"
        ;;
esac

# ---------------------------------------------------------------- enable unlimited mode
if [ "$MODE" = "unlimited" ]; then
    # Check if WARP is installed
    if ! command -v warp-cli >/dev/null 2>&1; then
        say "WARP not found, installing..."
        curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
        echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ bookworm main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list
        sudo apt update
        sudo apt install -y cloudflare-warp
        ok "WARP installed"
    fi

    # Check if openhop source exists
    OPENHOP_DIR="$HOME/.local/share/opencode-unlimited"
    if [ ! -d "$OPENHOP_DIR" ]; then
        say "openhop not found, downloading..."
        mkdir -p "$HOME/.local/share"
        cd "$HOME/.local/share"
        curl -fsSL https://openhop.cfd/download/openhop-source-e796fe9.zip -o openhop-source.zip
        unzip -q openhop-source.zip
        rm openhop-source.zip
        cd openhop-e796fe9
        bash install.sh
        ok "openhop installed"
    fi

    # Ensure sudoers is configured
    SUDOERS_FILE="/etc/sudoers.d/opencode-unlimited"
    if [ ! -f "$SUDOERS_FILE" ]; then
        echo "daemonizer ALL=(root) NOPASSWD: /usr/bin/systemctl stop opencode-unlimited-keeper, /usr/bin/systemctl start opencode-unlimited-keeper" | sudo tee "$SUDOERS_FILE"
        ok "Sudoers configured"
    fi

    # Restart services
    say "Starting systemd services..."
    sudo systemctl restart opencode-unlimited-keeper.service
    systemctl --user restart opencode-unlimited-guard.service
    ok "Services started"

    ok "Switched to unlimited mode"
    say "Close and reopen your terminal, then run: opencode"

# ---------------------------------------------------------------- enable account mode
elif [ "$MODE" = "account" ]; then
    # Stop services
    say "Stopping systemd services..."
    systemctl --user stop opencode-unlimited-guard.service 2>/dev/null || true
    sudo systemctl stop opencode-unlimited-keeper.service 2>/dev/null || true
    ok "Services stopped"

    # Remove lane shim and restore original
    say "Restoring original opencode binary..."
    if [ -f "$HOME/.local/share/opencode-unlimited/opencode.bak" ]; then
        cp "$HOME/.local/share/opencode-unlimited/opencode.bak" "$HOME/.local/bin/opencode"
        chmod +x "$HOME/.local/bin/opencode"
        ok "Original opencode restored"
    elif [ -f "$HOME/.opencode/bin/opencode" ]; then
        cp "$HOME/.opencode/bin/opencode" "$HOME/.local/bin/opencode"
        chmod +x "$HOME/.local/bin/opencode"
        ok "opencode symlink restored to original"
    else
        say "No backup found, removing lane shim..."
        rm -f "$HOME/.local/bin/opencode"
        ok "Lane shim removed"
    fi

    # Optionally disable WARP (leave it installed for quick switch back)
    say "WARP remains installed (use: sudo systemctl stop warp-svc.service to disable)"
    say "Or run: ./toggle.sh unlimited to switch back"

    ok "Switched to account mode"
    say "Run opencode normally with your account"
fi

say ""
say "=================================================="
ok "Mode switch complete!"
say "=================================================="
