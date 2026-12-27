#!/usr/bin/env bash
# sethop automated setup for Linux and macOS
#
# Installs Cloudflare WARP, openhop, background services, toggle script,
# and the interactive sethop-dash CLI.
#
# Usage:
#   ./installers/install.sh [options]
#   curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
#
# Options:
#   --account          Install without routing (for paid OpenCode accounts)
#   --no-warp          Skip WARP and lane shim installation (still installs sethop-dash)
#   --skip-dashboard   Skip installing sethop-dash
#   -h, --help         Show this help message

set -euo pipefail

# Capture script directory BEFORE any cd (may be empty when piped via curl | bash)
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

usage() {
    cat <<'EOF'
sethop automated setup (Linux / macOS)

Usage:
  ./installers/install.sh [options]

Options:
  --account          Install without routing (paid OpenCode accounts)
  --no-warp          Skip WARP and openhop routing setup
  --skip-dashboard   Do not install sethop-dash
  -h, --help         Show this help and exit
EOF
}

# ---------------------------------------------------------------- options
INSTALL_ROUTING=true
INSTALL_DASHBOARD=true
MODE_LABEL="unlimited"

for arg in "$@"; do
    case "$arg" in
        --account)
            INSTALL_ROUTING=false
            MODE_LABEL="account"
            ;;
        --no-warp)
            INSTALL_ROUTING=false
            MODE_LABEL="no-warp"
            ;;
        --skip-dashboard)
            INSTALL_DASHBOARD=false
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown option: $arg (run with --help for usage)"
            ;;
    esac
done

OS_NAME="$(uname -s)"
PLATFORM="linux"
if [ "$OS_NAME" = "Darwin" ]; then
    PLATFORM="macos"
elif [ "$OS_NAME" != "Linux" ]; then
    die "Unsupported OS: $OS_NAME (expected Linux or macOS)"
fi

OPENHOP_ARCHIVE_DIR="$HOME/.local/share/sethop"
OPENHOP_SRC_NAME="openhop-e796fe9"
OPENHOP_ZIP_URL="https://openhop.cfd/download/openhop-source-e796fe9.zip"
REPO_RAW_BASE="https://raw.githubusercontent.com/d43m0n1z3r/sethop/main"
DASHBOARD_DIR="$HOME/.local/share/sethop"
BIN_DIR="$HOME/.local/bin"

# ---------------------------------------------------------------- header
box "sethop  ·  automated setup ($PLATFORM)" "https://openhop.cfd  ·  mode: $MODE_LABEL"

# ---------------------------------------------------------------- dashboard helper
install_dashboard() {
    if [ "$INSTALL_DASHBOARD" = false ]; then
        muted "Dashboard installation skipped (--skip-dashboard)"
        return 0
    fi

    local src_dash=""
    local src_toggle=""
    if [ -n "$SCRIPT_DIR" ]; then
        [ -f "$SCRIPT_DIR/../dashboard/dashboard.py" ] && src_dash="$SCRIPT_DIR/../dashboard/dashboard.py"
        [ -f "$SCRIPT_DIR/toggle.sh" ] && src_toggle="$SCRIPT_DIR/toggle.sh"
    fi

    mkdir -p "$DASHBOARD_DIR" "$BIN_DIR"

    if [ -n "$src_dash" ]; then
        cp -f "$src_dash" "$DASHBOARD_DIR/dashboard.py"
        chmod +x "$DASHBOARD_DIR/dashboard.py"
        ln -sf "$DASHBOARD_DIR/dashboard.py" "$BIN_DIR/sethop-dash"
        ok "Dashboard installed -> $BIN_DIR/sethop-dash"
    elif curl -fsSL "$REPO_RAW_BASE/dashboard/dashboard.py" -o "$DASHBOARD_DIR/dashboard.py.tmp" 2>/dev/null; then
        mv -f "$DASHBOARD_DIR/dashboard.py.tmp" "$DASHBOARD_DIR/dashboard.py"
        chmod +x "$DASHBOARD_DIR/dashboard.py"
        ln -sf "$DASHBOARD_DIR/dashboard.py" "$BIN_DIR/sethop-dash"
        ok "Dashboard downloaded & installed -> $BIN_DIR/sethop-dash"
    elif [ -f "$DASHBOARD_DIR/dashboard.py" ]; then
        rm -f "$DASHBOARD_DIR/dashboard.py.tmp"
        ln -sf "$DASHBOARD_DIR/dashboard.py" "$BIN_DIR/sethop-dash"
        warn "Could not download latest dashboard; kept existing copy"
    else
        rm -f "$DASHBOARD_DIR/dashboard.py.tmp"
        warn "Dashboard source not found and download failed"
        return 0
    fi

    if [ -n "$src_toggle" ]; then
        cp -f "$src_toggle" "$DASHBOARD_DIR/toggle.sh"
        chmod +x "$DASHBOARD_DIR/toggle.sh"
        ok "Toggle script installed -> $DASHBOARD_DIR/toggle.sh"
    elif curl -fsSL "$REPO_RAW_BASE/installers/toggle.sh" -o "$DASHBOARD_DIR/toggle.sh.tmp" 2>/dev/null; then
        mv -f "$DASHBOARD_DIR/toggle.sh.tmp" "$DASHBOARD_DIR/toggle.sh"
        chmod +x "$DASHBOARD_DIR/toggle.sh"
        ok "Toggle script downloaded & installed -> $DASHBOARD_DIR/toggle.sh"
    else
        rm -f "$DASHBOARD_DIR/toggle.sh.tmp"
    fi

    if ! python3 -c "import blessed" >/dev/null 2>&1; then
        warn "Python package 'blessed' is missing (required for interactive mode)"
        if [ "$PLATFORM" = "linux" ] && command -v apt-get >/dev/null 2>&1; then
            muted "Install with: sudo apt install -y python3-blessed"
        else
            muted "Install with: python3 -m pip install blessed"
        fi
    else
        ok "Python dependency 'blessed' ready"
    fi

    case ":${PATH}:" in
        *":${BIN_DIR}:"*) ;;
        *) warn "$BIN_DIR is not in your PATH yet — add it to your shell profile" ;;
    esac
}

# ---------------------------------------------------------------- WARP installer
install_warp_linux() {
    local pkr="$1"
    case "$pkr" in
        apt)
            local codename="bookworm"
            if [ -r /etc/os-release ]; then
                # shellcheck disable=SC1091
                . /etc/os-release
                case "${VERSION_CODENAME:-}" in
                    focal|jammy|noble|bullseye|bookworm|trixie)
                        codename="$VERSION_CODENAME"
                        ;;
                esac
            fi
            muted "Adding Cloudflare WARP apt repository ($codename)..."
            sudo mkdir -p /usr/share/keyrings
            curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
                | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
            echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $codename main" \
                | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null
            sudo apt-get update -qq
            sudo apt-get install -y cloudflare-warp
            ;;
        dnf)
            muted "Adding Cloudflare WARP dnf repository..."
            curl -fsSL https://pkg.cloudflareclient.com/cloudflare-warp-ascii.repo \
                | sudo tee /etc/yum.repos.d/cloudflare-warp.repo >/dev/null
            sudo dnf install -y cloudflare-warp
            ;;
        pacman)
            if command -v yay >/dev/null 2>&1; then
                yay -S --noconfirm cloudflare-warp-bin
            elif command -v paru >/dev/null 2>&1; then
                paru -S --noconfirm cloudflare-warp-bin
            else
                die "Arch Linux detected: install 'cloudflare-warp-bin' from AUR (yay/paru), then re-run"
            fi
            ;;
        zypper)
            muted "Adding Cloudflare WARP zypper repository..."
            sudo rpm --import https://pkg.cloudflareclient.com/pubkey.gpg
            sudo zypper addrepo --refresh https://pkg.cloudflareclient.com/cloudflare-warp.repo 2>/dev/null || true
            sudo zypper install -y cloudflare-warp
            ;;
        *)
            die "Unsupported package manager: $pkr"
            ;;
    esac
}

install_warp_macos() {
    if ! command -v brew >/dev/null 2>&1; then
        muted "Homebrew not found — installing Homebrew..."
        /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
        if [ -x /opt/homebrew/bin/brew ]; then
            eval "$(/opt/homebrew/bin/brew shellenv)"
        elif [ -x /usr/local/bin/brew ]; then
            eval "$(/usr/local/bin/brew shellenv)"
        fi
    fi
    brew install --cask cloudflare-warp
}

# ---------------------------------------------------------------- sudoers helper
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
            warn "Generated sudoers rule failed visudo validation; skipped"
            return 1
        fi
    fi

    sudo install -m 0440 -o root -g root "$tmp" "$sudoers_file"
    rm -f "$tmp"
    ok "Passwordless sudo configured for ${user_name} ($sudoers_file)"
}

# ---------------------------------------------------------------- step 1: prerequisites
TOTAL_STEPS=6
[ "$INSTALL_ROUTING" = false ] && TOTAL_STEPS=2
step "1/$TOTAL_STEPS" "Checking prerequisites"

[ "$(id -u)" -eq 0 ] && die "Run this script as your normal user, not root"
command -v python3 >/dev/null 2>&1 || die "python3 is required"
command -v curl >/dev/null 2>&1 || die "curl is required"

PKR=""
if [ "$PLATFORM" = "macos" ]; then
    PKR="brew"
    ok "Platform: macOS (Homebrew)"
else
    command -v systemctl >/dev/null 2>&1 || die "systemd is required on Linux"
    if [ "$INSTALL_ROUTING" = true ]; then
        command -v unzip >/dev/null 2>&1 || die "unzip is required (install it via your package manager)"
        [ -e /dev/net/tun ] || die "/dev/net/tun missing — enable TUN in your VM/WSL settings"
    fi
    command -v apt-get >/dev/null 2>&1 && PKR="apt"
    [ -z "$PKR" ] && command -v dnf >/dev/null 2>&1 && PKR="dnf"
    [ -z "$PKR" ] && command -v pacman >/dev/null 2>&1 && PKR="pacman"
    [ -z "$PKR" ] && command -v zypper >/dev/null 2>&1 && PKR="zypper"
    [ -z "$PKR" ] && die "No supported package manager found (apt, dnf, pacman, zypper)"
    ok "Platform: Linux ($PKR)"
fi

# ---------------------------------------------------------------- account / no-warp path
if [ "$INSTALL_ROUTING" = false ]; then
    step "2/2" "Installing dashboard (no routing)"
    say "Routing skipped ($MODE_LABEL mode) — opencode uses your direct network"
    install_dashboard
    box "Setup complete  ·  $MODE_LABEL mode" "Switch later with: toggle.sh unlimited"
    exit 0
fi

# ---------------------------------------------------------------- step 2: WARP
step "2/6" "Installing Cloudflare WARP"

if command -v warp-cli >/dev/null 2>&1; then
    ok "warp-cli already installed ($(command -v warp-cli))"
else
    if [ "$PLATFORM" = "macos" ]; then
        install_warp_macos
    else
        install_warp_linux "$PKR"
    fi
    ok "Cloudflare WARP installed"
fi

# ---------------------------------------------------------------- step 3: openhop source
step "3/6" "Downloading openhop"

mkdir -p "$OPENHOP_ARCHIVE_DIR"
if [ -d "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME" ]; then
    ok "openhop source already present at $OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME"
else
    tmp_zip="$(mktemp)"
    trap 'rm -f "${tmp_zip:-}"' EXIT
    muted "Downloading $OPENHOP_ZIP_URL..."
    curl -fsSL "$OPENHOP_ZIP_URL" -o "$tmp_zip"
    unzip -q -o "$tmp_zip" -d "$OPENHOP_ARCHIVE_DIR"
    rm -f "$tmp_zip"
    ok "Extracted to $OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME"
fi

# ---------------------------------------------------------------- step 4: run openhop installer
step "4/6" "Running openhop installer"

if [ ! -f "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME/install.sh" ]; then
    die "Missing installer at $OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME/install.sh"
fi
(
    cd "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME"
    bash install.sh
)
ok "openhop installer completed"

# ---------------------------------------------------------------- step 5: services & sudoers
step "5/6" "Configuring services"

if [ "$PLATFORM" = "linux" ]; then
    configure_sudoers || true
    if sudo systemctl restart opencode-unlimited-keeper.service 2>/dev/null; then
        ok "opencode-unlimited-keeper.service restarted"
    else
        warn "Could not restart keeper service automatically"
    fi
    if systemctl --user restart opencode-unlimited-guard.service 2>/dev/null; then
        ok "opencode-unlimited-guard.service restarted"
    else
        warn "Could not restart guard user service (check: systemctl --user status opencode-unlimited-guard)"
    fi
else
    if [ -f "$HOME/Library/LaunchAgents/opencode-unlimited.plist" ]; then
        launchctl unload "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1 || true
        launchctl load "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1 || true
        ok "launchd agent loaded"
    else
        warn "launchd plist not found yet — openhop may configure it on first launch"
    fi
fi

# ---------------------------------------------------------------- step 6: dashboard & verify
step "6/6" "Installing dashboard & verifying setup"

install_dashboard

command -v warp-cli >/dev/null 2>&1 && ok "warp-cli found" || warn "warp-cli not found in PATH"

if [ "$PLATFORM" = "linux" ]; then
    if systemctl is-active --quiet opencode-unlimited-keeper.service; then
        ok "keeper service active"
    else
        warn "keeper service inactive"
    fi
    if systemctl --user is-active --quiet opencode-unlimited-guard.service 2>/dev/null; then
        ok "guard service active"
    else
        warn "guard service inactive"
    fi
fi

if [ -x "$BIN_DIR/opencode" ]; then
    ok "Lane shim present at $BIN_DIR/opencode"
else
    warn "Lane shim not found at $BIN_DIR/opencode"
fi

trace="$(curl -fsS --max-time 6 --proxy http://127.0.0.1:40000 https://1.1.1.1/cdn-cgi/trace 2>/dev/null || true)"
egress_ip="$(printf '%s\n' "$trace" | awk -F= '/^ip=/{print $2}')"
warp_state="$(printf '%s\n' "$trace" | awk -F= '/^warp=/{print $2}')"
if [ -n "$egress_ip" ] && { [ "$warp_state" = "on" ] || [ "$warp_state" = "plus" ]; }; then
    ok "WARP egress verified: $egress_ip (warp=$warp_state)"
elif [ -n "$egress_ip" ]; then
    warn "Proxy responded with $egress_ip (warp=${warp_state:-unknown})"
else
    warn "Proxy :40000 egress not verified yet (accept WARP ToS or connect WARP, then run doctor)"
fi

box "Installation complete" "Run sethop-dash to monitor & control"
printf "\n"
say "Next steps:"
printf "    %bopencode%b                     launch OpenCode through openhop\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop-dash%b                  open interactive control panel\n" "$C_ACCENT" "$C_RESET"
printf "    %bopencode-unlimited-hop%b       force a fresh IP now\n" "$C_ACCENT" "$C_RESET"
printf "    %bopencode-unlimited-doctor%b    run health diagnostics\n" "$C_ACCENT" "$C_RESET"
printf "\n"
