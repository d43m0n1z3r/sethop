#!/usr/bin/env bash
# sethop mode toggle for Linux and macOS
#
# Switch between routing modes:
#   unlimited — WARP + lane shim + automatic rotation (free tier)
#   account   — direct connection, no routing (paid OpenCode account)
#   status    — show current detected mode without changing anything
#
# Usage:
#   ./installers/toggle.sh unlimited
#   ./installers/toggle.sh account
#   ./installers/toggle.sh status

set -euo pipefail

SCRIPT_DIR=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
    SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

# ---------------------------------------------------------------- styling
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_BRIGHT='\033[38;5;255m'
    C_TEXT='\033[38;5;252m'
    C_SEC='\033[38;5;246m'
    C_MUTED='\033[38;5;241m'
    C_BORDER='\033[38;5;239m'
    C_ACCENT='\033[38;5;74m'
    C_OK='\033[38;5;78m'
    C_WARN='\033[38;5;215m'
    C_ERR='\033[38;5;203m'
    C_BOLD='\033[1m'
    C_RESET='\033[0m'
else
    C_BRIGHT=''; C_TEXT=''; C_SEC=''; C_MUTED=''; C_BORDER=''
    C_ACCENT=''; C_OK=''; C_WARN=''; C_ERR=''; C_BOLD=''; C_RESET=''
fi

say()  { printf "  %b%s%b\n" "$C_TEXT" "$*" "$C_RESET"; }
muted(){ printf "  %b%s%b\n" "$C_MUTED" "$*" "$C_RESET"; }
ok()   { printf "  %b●%b %s\n" "$C_OK" "$C_RESET" "$*"; }
warn() { printf "  %b◐%b %s\n" "$C_WARN" "$C_RESET" "$*"; }
bad()  { printf "  %b✕%b %s\n" "$C_ERR" "$C_RESET" "$*" >&2; }
die()  { bad "$*"; exit 1; }
step() { printf "\n%b[%s]%b %b%s%b\n" "$C_ACCENT" "$1" "$C_RESET" "$C_BRIGHT$C_BOLD" "$2" "$C_RESET"; }

box() {
    local line1="$1"
    local line2="${2:-}"
    local w=58
    local inner=$((w - 4))
    local border_chars
    border_chars="$(printf '─%.0s' $(seq 1 "$w"))"
    local pad1=$((inner - ${#line1}))
    [ "$pad1" -lt 0 ] && pad1=0
    printf "\n%b╭%s╮%b\n" "$C_BORDER" "$border_chars" "$C_RESET"
    printf "%b│%b  %b%s%b%*s  %b│%b\n" "$C_BORDER" "$C_RESET" "$C_BRIGHT$C_BOLD" "$line1" "$C_RESET" "$pad1" "" "$C_BORDER" "$C_RESET"
    if [ -n "$line2" ]; then
        local pad2=$((inner - ${#line2}))
        [ "$pad2" -lt 0 ] && pad2=0
        printf "%b│%b  %b%s%b%*s  %b│%b\n" "$C_BORDER" "$C_RESET" "$C_SEC" "$line2" "$C_RESET" "$pad2" "" "$C_BORDER" "$C_RESET"
    fi
    printf "%b╰%s╯%b\n" "$C_BORDER" "$border_chars" "$C_RESET"
}

PLATFORM="linux"
[ "$(uname -s)" = "Darwin" ] && PLATFORM="macos"

OPENHOP_ARCHIVE_DIR="$HOME/.local/share/sethop"
OPENHOP_LEGACY_ARCHIVE_DIR="$HOME/.local/share/openhop-setup"
OPENHOP_SRC_NAME="openhop-e796fe9"
OPENHOP_DATA_DIR="$HOME/.local/share/opencode-unlimited"
OPENHOP_SHIM="$HOME/.local/bin/opencode"
REAL_OPENCODE="$HOME/.opencode/bin/opencode"
PLIST="$HOME/Library/LaunchAgents/opencode-unlimited.plist"

is_lane_shim() {
    local path="$1"
    [ -e "$path" ] || [ -L "$path" ] || return 1
    if [ -L "$path" ]; then
        local target
        target="$(readlink "$path" 2>/dev/null || true)"
        case "$target" in
            *openhop*|*zen-lane*|*opencode-unlimited*) return 0 ;;
        esac
    fi
    if [ -f "$path" ]; then
        local head_bytes
        head_bytes="$(head -c 2 "$path" 2>/dev/null || true)"
        if [ "$head_bytes" = "#!" ]; then
            if grep -qE "zen-lane|opencode-unlimited|openhop" "$path" 2>/dev/null; then
                return 0
            fi
        fi
    fi
    return 1
}

detect_mode() {
    if is_lane_shim "$OPENHOP_SHIM"; then
        echo "unlimited"
    elif [ -e "$OPENHOP_SHIM" ] || [ -e "$REAL_OPENCODE" ]; then
        echo "account"
    else
        echo "uninstalled"
    fi
}

configure_sudoers() {
    local user_name
    user_name="$(id -un)"
    local sudoers_file="/etc/sudoers.d/opencode-unlimited"
    local systemctl_bin
    systemctl_bin="$(command -v systemctl)"
    local rule="${user_name} ALL=(root) NOPASSWD: ${systemctl_bin} stop opencode-unlimited-keeper, ${systemctl_bin} start opencode-unlimited-keeper, ${systemctl_bin} restart opencode-unlimited-keeper, ${systemctl_bin} stop opencode-unlimited-keeper.service, ${systemctl_bin} start opencode-unlimited-keeper.service, ${systemctl_bin} restart opencode-unlimited-keeper.service"
    local tmp
    tmp="$(mktemp)"
    printf "%s\n" "$rule" > "$tmp"
    if command -v visudo >/dev/null 2>&1; then
        if ! visudo -cf "$tmp" >/dev/null 2>&1; then
            rm -f "$tmp"
            warn "Generated sudoers rule failed validation; skipped"
            return 1
        fi
    fi
    sudo install -m 0440 -o root -g root "$tmp" "$sudoers_file"
    rm -f "$tmp"
    ok "Sudoers configured for ${user_name}"
}

if [ "$#" -ne 1 ]; then
    die "Usage: $0 <unlimited|account|status>"
fi

MODE="$1"
case "$MODE" in
    status)
        cur="$(detect_mode)"
        printf "mode=%s platform=%s\n" "$cur" "$PLATFORM"
        exit 0
        ;;
    unlimited|account) ;;
    -h|--help)
        echo "Usage: $0 <unlimited|account|status>"
        exit 0
        ;;
    *)
        die "Invalid mode: $MODE (use 'unlimited', 'account', or 'status')"
        ;;
esac

if [ "$MODE" = "unlimited" ]; then
    box "sethop  ·  switching to unlimited mode" "WARP + lane shim + automatic rotation"

    step "1/4" "Checking Cloudflare WARP"
    if command -v warp-cli >/dev/null 2>&1; then
        ok "warp-cli found ($(command -v warp-cli))"
    else
        die "warp-cli not installed — run installers/install.sh first"
    fi

    step "2/4" "Checking openhop installation"
    if [ -d "$OPENHOP_DATA_DIR" ] || [ -d "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME" ] || [ -d "$OPENHOP_LEGACY_ARCHIVE_DIR/$OPENHOP_SRC_NAME" ]; then
        ok "openhop installation found"
    else
        die "openhop not installed — run installers/install.sh first"
    fi

    step "3/4" "Restoring lane shim & permissions"
    if [ "$PLATFORM" = "linux" ]; then
        if [ ! -f /etc/sudoers.d/opencode-unlimited ]; then
            configure_sudoers || true
        else
            ok "Sudoers already configured"
        fi
    fi

    if is_lane_shim "$OPENHOP_SHIM"; then
        ok "Lane shim already active at $OPENHOP_SHIM"
    elif [ -f "$OPENHOP_DATA_DIR/scripts/zen-lane.sh" ]; then
        mkdir -p "$(dirname "$OPENHOP_SHIM")"
        if [ -f "$OPENHOP_SHIM" ] && [ ! -f "$OPENHOP_DATA_DIR/opencode.bak" ]; then
            cp -p "$OPENHOP_SHIM" "$OPENHOP_DATA_DIR/opencode.bak"
            muted "Backed up existing opencode -> $OPENHOP_DATA_DIR/opencode.bak"
        fi
        real_target="$REAL_OPENCODE"
        [ ! -e "$real_target" ] && [ -f "$OPENHOP_DATA_DIR/opencode.bak" ] && real_target="$OPENHOP_DATA_DIR/opencode.bak"
        cat > "$OPENHOP_SHIM" <<EOF
#!/usr/bin/env bash
export OUC_REAL_BIN="$real_target"
exec bash "$OPENHOP_DATA_DIR/scripts/zen-lane.sh" "\$@"
EOF
        chmod +x "$OPENHOP_SHIM"
        ok "Lane shim restored at $OPENHOP_SHIM"
    else
        warn "zen-lane.sh not found in $OPENHOP_DATA_DIR/scripts — run install.sh if routing fails"
    fi

    step "4/4" "Starting background services"
    if [ "$PLATFORM" = "macos" ]; then
        if [ -f "$PLIST" ]; then
            launchctl load "$PLIST" >/dev/null 2>&1 || true
            ok "launchd agent loaded"
        else
            warn "launchd plist not found at $PLIST"
        fi
    else
        if sudo systemctl restart opencode-unlimited-keeper.service; then
            ok "keeper service active"
        else
            die "Failed to restart opencode-unlimited-keeper.service"
        fi
        if systemctl --user restart opencode-unlimited-guard.service; then
            ok "guard service active"
        else
            die "Failed to restart opencode-unlimited-guard.service"
        fi
    fi

    box "Unlimited mode active" "Run opencode normally — auto-rotation is enabled"

else
    box "sethop  ·  switching to account mode" "Direct connection — routing disabled"

    step "1/3" "Stopping background services"
    if [ "$PLATFORM" = "macos" ]; then
        if [ -f "$PLIST" ]; then
            launchctl unload "$PLIST" >/dev/null 2>&1 || true
            ok "launchd agent unloaded"
        else
            muted "No launchd agent plist found"
        fi
    else
        if systemctl --user stop opencode-unlimited-guard.service 2>/dev/null; then
            ok "guard service stopped"
        else
            warn "guard service was not running or user bus unavailable"
        fi
        if sudo systemctl stop opencode-unlimited-keeper.service 2>/dev/null; then
            ok "keeper service stopped"
        else
            warn "keeper service could not be stopped (check sudo permissions)"
        fi
    fi

    step "2/3" "Restoring direct opencode"
    if is_lane_shim "$OPENHOP_SHIM"; then
        if [ -f "$OPENHOP_DATA_DIR/opencode.bak" ]; then
            cp -f "$OPENHOP_DATA_DIR/opencode.bak" "$OPENHOP_SHIM"
            chmod +x "$OPENHOP_SHIM"
            ok "Restored original binary from backup"
        elif [ -x "$REAL_OPENCODE" ]; then
            ln -sf "$REAL_OPENCODE" "$OPENHOP_SHIM"
            ok "Linked $OPENHOP_SHIM -> $REAL_OPENCODE"
        else
            rm -f "$OPENHOP_SHIM"
            ok "Lane shim removed"
        fi
    else
        ok "No lane shim present — existing opencode left untouched"
    fi

    step "3/3" "WARP status"
    muted "WARP remains installed for quick switching back"
    muted "Switch back anytime with: $0 unlimited"

    box "Account mode active" "opencode now connects directly without routing"
fi

printf "\n"
