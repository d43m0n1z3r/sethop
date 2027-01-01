#!/usr/bin/env bash
# sethop automated setup for Linux and macOS
#
# Installs Cloudflare WARP, openhop, background services, toggle script,
# and the unified sethop CLI/dashboard.
#
# Usage:
#   ./installers/install.sh [options]
#   curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
#
# Options:
#   --account          Install without routing (for paid OpenCode accounts)
#   --no-warp          Skip WARP and lane shim installation (still installs sethop)
#   --skip-dashboard   Skip installing dashboard launcher alias (sethop-dash)
#   --openhop-sha256 H Override the pinned openhop source archive SHA-256
#   --allow-unverified-openhop  Explicitly skip openhop archive hash verification
#   -h, --help         Show this help message
#
# Every sethop file and the openhop archive are SHA-256 verified against the
# pinned release metadata (release.json) before use.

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
  --rootless         Install native lane shim without sudo, WARP, or openhop.cfd
  --backend NAME     Select router backend: warp, proxy, or pool
  --proxy URL        Default proxy URL for native shim (e.g. http://127.0.0.1:1080)
  --legacy-openhop   Download and run the legacy openhop.cfd archive
  --skip-dashboard   Do not install the dashboard launcher alias (sethop-dash)
  --openhop-sha256 H Override the pinned openhop source archive SHA-256
  --allow-unverified-openhop  Explicitly skip openhop archive hash verification
  -h, --help         Show this help and exit
EOF
}

# ---------------------------------------------------------------- options
INSTALL_ROUTING=true
INSTALL_DASHBOARD=true
MODE_LABEL="unlimited"
ROOTLESS=false
BACKEND=""
PROXY_URL=""
LEGACY_OPENHOP=false
OPENHOP_SHA256_OVERRIDE=""
ALLOW_UNVERIFIED_OPENHOP=false

while [ "$#" -gt 0 ]; do
    case "$1" in
        --account)
            INSTALL_ROUTING=false
            MODE_LABEL="account"
            shift
            ;;
        --no-warp)
            INSTALL_ROUTING=false
            MODE_LABEL="no-warp"
            shift
            ;;
        --rootless)
            ROOTLESS=true
            INSTALL_ROUTING=false
            [ -z "$BACKEND" ] && BACKEND="proxy"
            MODE_LABEL="unlimited"
            shift
            ;;
        --backend)
            [ "$#" -ge 2 ] || die "--backend requires warp, proxy, or pool"
            BACKEND="$2"
            shift 2
            ;;
        --backend=*)
            BACKEND="${1#*=}"
            shift
            ;;
        --proxy)
            [ "$#" -ge 2 ] || die "--proxy requires a URL"
            PROXY_URL="$2"
            shift 2
            ;;
        --proxy=*)
            PROXY_URL="${1#*=}"
            shift
            ;;
        --legacy-openhop)
            LEGACY_OPENHOP=true
            shift
            ;;
        --skip-dashboard)
            INSTALL_DASHBOARD=false
            shift
            ;;
        --openhop-sha256)
            [ "$#" -ge 2 ] || die "--openhop-sha256 requires a 64-hex value"
            OPENHOP_SHA256_OVERRIDE="$2"
            shift 2
            ;;
        --openhop-sha256=*)
            OPENHOP_SHA256_OVERRIDE="${1#*=}"
            shift
            ;;
        --allow-unverified-openhop)
            ALLOW_UNVERIFIED_OPENHOP=true
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "Unknown option: $1 (run with --help for usage)"
            ;;
    esac
done

if [ -n "$BACKEND" ]; then
    case "$BACKEND" in
        warp|proxy|pool) ;;
        *) die "--backend must be one of: warp, proxy, pool" ;;
    esac
    if [ "$BACKEND" = "proxy" ]; then
        ROOTLESS=true
        INSTALL_ROUTING=false
    fi
fi

if [ -n "$OPENHOP_SHA256_OVERRIDE" ]; then
    case "$OPENHOP_SHA256_OVERRIDE" in
        *[!0-9a-fA-F]*|"")
            die "--openhop-sha256 must be a 64-character hex SHA-256"
            ;;
    esac
    [ "${#OPENHOP_SHA256_OVERRIDE}" -eq 64 ] || die "--openhop-sha256 must be a 64-character hex SHA-256"
fi

OS_NAME="$(uname -s)"
PLATFORM="linux"
if [ "$OS_NAME" = "Darwin" ]; then
    PLATFORM="macos"
elif [ "$OS_NAME" != "Linux" ]; then
    die "Unsupported OS: $OS_NAME (expected Linux or macOS)"
fi

SHARE_DIR="$HOME/.local/share/sethop"
OPENHOP_ARCHIVE_DIR="$SHARE_DIR"
OPENHOP_DATA_DIR="$HOME/.local/share/opencode-unlimited"
OPENHOP_SRC_NAME="openhop-e796fe9"
OPENHOP_ZIP_URL="https://openhop.cfd/download/openhop-source-e796fe9.zip"
OPENHOP_ZIP_SHA256="b123023567491ebb9fa74600e011e851e31952d2b5959ac3cdd5cf170906b94a"

# Timestamped install log + ERR trap (created only after arg validation passes)
INSTALL_LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/sethop"
INSTALL_LOG_FILE="$INSTALL_LOG_DIR/install.log"
log_line() {
    if [ -w "$INSTALL_LOG_DIR" ] 2>/dev/null; then
        printf '[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >>"$INSTALL_LOG_FILE" 2>/dev/null || true
    fi
}
init_install_log() {
    mkdir -p "$INSTALL_LOG_DIR" 2>/dev/null || true
    log_line "sethop install started (platform=$PLATFORM mode=$MODE_LABEL)"
    trap 'ec=$?; log_line "ERROR line=$LINENO exit=$ec cmd=$BASH_COMMAND"; bad "Install failed at line $LINENO (exit $ec): $BASH_COMMAND"; bad "Install log: $INSTALL_LOG_FILE"' ERR
}
REPO_RAW_BASE="${SETHOP_RELEASE_BASE:-https://raw.githubusercontent.com/d43m0n1z3r/sethop/main}"
DASHBOARD_DIR="$SHARE_DIR"
BIN_DIR="$HOME/.local/bin"
SETHOP_RELEASE_JSON_SHA256="4f8da143f05fe7bc0e030f1453347c54da31736e65bdf62d37a40650f8990b86"

SOURCE_DIR=""
TMP_PATHS=()
cleanup() {
    local p
    for p in "${TMP_PATHS[@]:-}"; do
        [ -n "$p" ] && rm -rf "$p" 2>/dev/null || true
    done
    return 0
}
trap cleanup EXIT

# ---------------------------------------------------------------- helpers
verify_sha256() {
    local file="$1" expected="$2" label="${3:-$1}"
    python3 - "$file" "$expected" "$label" <<'PY'
import hashlib, sys
path, expected, label = sys.argv[1], sys.argv[2].strip().lower(), sys.argv[3]
h = hashlib.sha256()
try:
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            h.update(chunk)
except OSError as exc:
    sys.exit(f"cannot read {label}: {exc}")
actual = h.hexdigest()
if actual != expected:
    sys.exit(f"SHA-256 mismatch for {label}: expected {expected}, got {actual}")
PY
}

download_release_tree() {
    local dest="$1"
    python3 - "$REPO_RAW_BASE" "$SETHOP_RELEASE_JSON_SHA256" "$dest" <<'PY'
import hashlib, json, pathlib, sys, urllib.request

base, expected_pin, dest = sys.argv[1].rstrip("/"), sys.argv[2].strip().lower(), pathlib.Path(sys.argv[3])

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "sethop-installer/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except Exception as exc:
        sys.exit(f"download failed for {url}: {exc}")

def check(data, label, expected):
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        sys.exit(f"SHA-256 mismatch for {label}: expected {expected}, got {actual}")

release_bytes = fetch(f"{base}/release.json")
check(release_bytes, "release.json", expected_pin)
try:
    release = json.loads(release_bytes.decode("utf-8"))
except Exception as exc:
    sys.exit(f"release.json is not valid JSON: {exc}")
files = release.get("files")
if not isinstance(files, dict) or not files:
    sys.exit("release.json has no files map")
(dest / "release.json").write_bytes(release_bytes)
for rel, digest in sorted(files.items()):
    p = pathlib.PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts:
        sys.exit(f"unsafe path in release.json: {rel!r}")
    data = fetch(f"{base}/{rel}")
    check(data, rel, str(digest).strip().lower())
    out = dest.joinpath(*p.parts)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
print(release.get("version", ""))
PY
}

prepare_source() {
    if [ -n "$SOURCE_DIR" ]; then
        return 0
    fi
    if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/../release.json" ] && [ -f "$SCRIPT_DIR/../sethop/__main__.py" ]; then
        SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
        if ! verify_sha256 "$SOURCE_DIR/release.json" "$SETHOP_RELEASE_JSON_SHA256" "release.json"; then
            die "local release.json does not match this installer's pinned hash — run scripts/generate_release.py"
        fi
        ok "Using local source tree ($SOURCE_DIR)"
        return 0
    fi
    local staging
    staging="$(mktemp -d)"
    TMP_PATHS+=("$staging")
    muted "Fetching release manifest & verified files..."
    if ! download_release_tree "$staging"; then
        die "Could not fetch/verify the sethop release from $REPO_RAW_BASE"
    fi
    SOURCE_DIR="$staging"
    ok "Release files downloaded & verified against release.json"
}

sethop_cli() {
    PYTHONPATH="$DASHBOARD_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -m sethop "$@"
}

# ---------------------------------------------------------------- header
box "sethop  ·  automated setup ($PLATFORM)" "https://openhop.cfd  ·  mode: $MODE_LABEL"

# ---------------------------------------------------------------- sethop files
install_sethop_files() {
    prepare_source
    local args=(install-files --source "$SOURCE_DIR" --mode "$MODE_LABEL")
    [ -n "$BACKEND" ] && args+=(--backend "$BACKEND")
    [ "$ROOTLESS" = true ] && args+=(--rootless)
    [ "$INSTALL_DASHBOARD" = false ] && args+=(--skip-dashboard)
    PYTHONPATH="$SOURCE_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -m sethop "${args[@]}" \
        || die "Failed to install verified sethop files"

    if [ "$INSTALL_DASHBOARD" = true ]; then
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
    else
        muted "Dashboard installation skipped (--skip-dashboard)"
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
            local codename=""
            local id_val=""
            local id_like=""
            if [ -r /etc/os-release ]; then
                # shellcheck disable=SC1091
                . /etc/os-release
                id_val="${ID:-}"
                id_like="${ID_LIKE:-}"
                case "${VERSION_CODENAME:-}" in
                    focal|jammy|noble|oracular|plucky|bullseye|bookworm|trixie)
                        codename="$VERSION_CODENAME"
                        ;;
                esac
                if [ -z "$codename" ]; then
                    case "${UBUNTU_CODENAME:-}" in
                        focal|jammy|noble|oracular|plucky)
                            codename="$UBUNTU_CODENAME"
                            ;;
                    esac
                fi
            fi
            if [ -z "$codename" ]; then
                die "Unsupported apt distro/codename (ID=${id_val:-unknown}, ID_LIKE=${id_like:-none}, VERSION_CODENAME=${VERSION_CODENAME:-none}). Supported: bullseye, bookworm, trixie, focal, jammy, noble, oracular, plucky."
            fi
            muted "Adding Cloudflare WARP apt repository ($codename)..."
            sudo mkdir -p /usr/share/keyrings
            curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg \
                | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
            case "$codename" in
                bookworm|trixie|jammy|noble|oracular|plucky)
                    # Modern deb822 source format; remove stale .list to avoid duplicate warnings.
                    sudo rm -f /etc/apt/sources.list.d/cloudflare-client.list
                    cat <<EOF | sudo tee /etc/apt/sources.list.d/cloudflare-client.sources >/dev/null
Types: deb
URIs: https://pkg.cloudflareclient.com/
Suites: $codename
Components: main
Signed-By: /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
EOF
                    ;;
                *)
                    sudo rm -f /etc/apt/sources.list.d/cloudflare-client.sources
                    echo "deb [signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $codename main" \
                        | sudo tee /etc/apt/sources.list.d/cloudflare-client.list >/dev/null
                    ;;
            esac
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
    # Narrow allow-list lives in the shared Python core (single source of truth).
    sethop_cli sudoers --write --user "$(id -un)"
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
    muted "Gatekeeper note: if macOS blocks an app, open System Settings -> Privacy & Security"
    muted "  or explicitly remove quarantine with: xattr -d com.apple.quarantine <path>"
else
    if [ "$INSTALL_ROUTING" = true ]; then
        IS_WSL=false
        grep -qi microsoft /proc/version 2>/dev/null && IS_WSL=true
        if ! command -v systemctl >/dev/null 2>&1 || [ ! -d /run/systemd/system ]; then
            if [ "$IS_WSL" = true ]; then
                die "systemd is not active in WSL. Add '[boot]\\nsystemd=true' to /etc/wsl.conf, run 'wsl --shutdown', or re-run with --account / --no-warp."
            else
                die "systemd is required for routing mode on Linux. Re-run with --account or --no-warp on non-systemd systems."
            fi
        fi
        command -v unzip >/dev/null 2>&1 || die "unzip is required (install it via your package manager)"
        if [ ! -e /dev/net/tun ]; then
            if [ "$IS_WSL" = true ]; then
                die "/dev/net/tun missing in WSL — try 'sudo modprobe tun' or verify WSL2 kernel support, or use --account."
            else
                die "/dev/net/tun missing — enable TUN in your VM/container settings or re-run with --account."
            fi
        fi
    else
        ok "Non-routing mode ($MODE_LABEL): skipping systemd and /dev/net/tun checks"
    fi
    command -v apt-get >/dev/null 2>&1 && PKR="apt"
    [ -z "$PKR" ] && command -v dnf >/dev/null 2>&1 && PKR="dnf"
    [ -z "$PKR" ] && command -v pacman >/dev/null 2>&1 && PKR="pacman"
    [ -z "$PKR" ] && command -v zypper >/dev/null 2>&1 && PKR="zypper"
    if [ -z "$PKR" ] && [ "$INSTALL_ROUTING" = true ]; then
        die "No supported package manager found (apt, dnf, pacman, zypper)"
    fi
    ok "Platform: Linux (${PKR:-none})"
fi

init_install_log

# ---------------------------------------------------------------- account / no-warp / rootless path
if [ "$INSTALL_ROUTING" = false ]; then
    if [ "$ROOTLESS" = true ]; then
        step "2/2" "Installing sethop (rootless native shim)"
        say "Rootless mode (${BACKEND:-proxy}) — skipping sudo, systemd, WARP, and openhop.cfd"
        install_sethop_files
        if [ -n "$PROXY_URL" ]; then
            SETHOP_BACKEND="${BACKEND:-proxy}" SETHOP_ROOTLESS=1 SETHOP_PROXY_URL="$PROXY_URL" sethop_cli toggle unlimited \
                || warn "Native shim could not be activated automatically — run: sethop toggle unlimited"
        else
            SETHOP_BACKEND="${BACKEND:-proxy}" SETHOP_ROOTLESS=1 sethop_cli toggle unlimited \
                || warn "Native shim could not be activated automatically — run: sethop toggle unlimited"
        fi
        if sethop_cli desktop enable >/dev/null 2>&1; then
            ok "OpenCode Desktop routing & slash commands enabled"
        fi
        box "Setup complete  ·  rootless mode" "Zero sudo — run sethop to monitor & control"
    else
        step "2/2" "Installing sethop (no routing)"
        say "Routing skipped ($MODE_LABEL mode) — opencode uses your direct network"
        install_sethop_files
        box "Setup complete  ·  $MODE_LABEL mode" "Switch later with: sethop toggle unlimited"
    fi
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
    TMP_PATHS+=("$tmp_zip")
    muted "Downloading $OPENHOP_ZIP_URL..."
    curl -fsSL "$OPENHOP_ZIP_URL" -o "$tmp_zip" || die "Failed to download openhop source archive"
    expected_sha="${OPENHOP_SHA256_OVERRIDE:-$OPENHOP_ZIP_SHA256}"
    if [ "$ALLOW_UNVERIFIED_OPENHOP" = true ]; then
        warn "Skipping openhop source SHA-256 verification (--allow-unverified-openhop)"
    else
        if [ -n "$BACKEND" ]; then
    case "$BACKEND" in
        warp|proxy|pool) ;;
        *) die "--backend must be one of: warp, proxy, pool" ;;
    esac
    if [ "$BACKEND" = "proxy" ]; then
        ROOTLESS=true
        INSTALL_ROUTING=false
    fi
fi

if [ -n "$OPENHOP_SHA256_OVERRIDE" ]; then
            muted "Using caller-supplied openhop SHA-256 pin"
        fi
        verify_sha256 "$tmp_zip" "$expected_sha" "openhop source archive" \
            || die "openhop source archive failed integrity verification — aborting"
        ok "openhop source SHA-256 verified (${expected_sha:0:12}…)"
    fi
    unzip -q -o "$tmp_zip" -d "$OPENHOP_ARCHIVE_DIR" || die "Failed to extract openhop source archive"
    rm -f "$tmp_zip"
    ok "Extracted to $OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME"
fi

# ---------------------------------------------------------------- step 4: sethop CLI & dashboard
step "4/6" "Installing sethop CLI & dashboard"

install_sethop_files
if [ -d "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME" ]; then
    sethop_cli manifest-add-dir --path "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME" >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- step 5: run openhop installer
step "5/6" "Running openhop installer"

if [ ! -f "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME/install.sh" ]; then
    die "Missing installer at $OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME/install.sh"
fi
(
    cd "$OPENHOP_ARCHIVE_DIR/$OPENHOP_SRC_NAME"
    bash install.sh
)
if [ -f "$OPENHOP_DATA_DIR/real-opencode" ]; then
    sethop_cli manifest-record-backup \
        --original "$BIN_DIR/opencode" \
        --backup "$OPENHOP_DATA_DIR/real-opencode" >/dev/null 2>&1 || true
fi
if [ -f "$OPENHOP_DATA_DIR/opencode.bak" ]; then
    sethop_cli manifest-record-backup \
        --original "$BIN_DIR/opencode" \
        --backup "$OPENHOP_DATA_DIR/opencode.bak" >/dev/null 2>&1 || true
fi
ok "openhop installer completed"

# ---------------------------------------------------------------- step 6: services, sudoers & verify
step "6/6" "Configuring services & verifying setup"

if [ "$PLATFORM" = "linux" ]; then
    configure_sudoers || warn "Could not install narrowed sudoers rule (re-run: sethop sudoers --write)"
    if systemctl --user is-active --quiet warp-taskbar.service 2>/dev/null || systemctl --user is-enabled --quiet warp-taskbar.service 2>/dev/null; then
        systemctl --user disable --now warp-taskbar.service >/dev/null 2>&1 || true
        ok "Disabled warp-taskbar.service (prevents GUI from overriding proxy :40000)"
    fi
    if command -v warp-cli >/dev/null 2>&1; then
        warp-cli --accept-tos tunnel protocol set MASQUE >/dev/null 2>&1 || true
    fi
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
        gui_domain="gui/$(id -u)"
        launchctl bootout "$gui_domain" "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1 \
            || launchctl unload "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1 || true
        if launchctl bootstrap "$gui_domain" "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1; then
            ok "launchd agent loaded (bootstrap $gui_domain)"
        elif launchctl load -w "$HOME/Library/LaunchAgents/opencode-unlimited.plist" >/dev/null 2>&1; then
            ok "launchd agent loaded (legacy load)"
        else
            warn "launchd agent could not be loaded automatically"
        fi
    else
        warn "launchd plist not found yet — openhop may configure it on first launch"
    fi
fi

if sethop_cli verify >/dev/null 2>&1; then
    ok "sethop files verified against install manifest"
else
    warn "Installed files differ from manifest — run: sethop verify"
fi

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

if sethop_cli desktop enable >/dev/null 2>&1; then
    ok "OpenCode Desktop routing & slash commands enabled"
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

box "Installation complete" "Run sethop (or sethop web) to monitor & control"
printf "\n"
say "Next steps:"
printf "    %bopencode%b                     launch OpenCode through openhop\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop%b                       open interactive TUI (or sethop dash)\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop web --open%b            open background pixel-cyber web dashboard\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop status%b                show mode, version and install health\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop desktop status%b        show OpenCode Desktop routing & commands\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop hop%b                   force a fresh verified IP now\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop toggle account%b        switch between unlimited and direct mode\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop update%b                verify and install the latest sethop\n" "$C_ACCENT" "$C_RESET"
printf "    %bsethop uninstall%b             remove sethop and restore opencode\n" "$C_ACCENT" "$C_RESET"
printf "    %bopencode-unlimited-doctor%b    run health diagnostics\n" "$C_ACCENT" "$C_RESET"
printf "\n"
