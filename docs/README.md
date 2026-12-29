# sethop

Automated installer for openhop on Windows, Linux, and macOS. Current release: **sethop 1.9.0**.

**This is a wrapper script** around the official openhop project from [openhop.cfd](https://openhop.cfd).
openhop is an independent, unofficial project that works around OpenCode's free-tier limit.

---

## 📖 Table of Contents

- [About openhop](#about-openhop)
- [Features](#features)
- [Installation](#installation)
  - [Windows](#windows)
  - [Linux](#linux)
  - [macOS](#macos)
- [Usage](#usage)
- [Switching Modes](#switching-modes)
- [Updating](#updating)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Uninstallation](#uninstallation)
- [Architecture](#architecture)
- [License](#license)

---

## About openhop

openhop is free and open source (MIT License). It:

- **Watches** OpenCode's log for the free limit message
- **Hops** to a fresh internet address via Cloudflare WARP (~10 seconds)
- **Continues** your chat automatically by sending "continue"

Original project: https://openhop.cfd
Source: https://openhop.cfd (Download source zip)
License: MIT (Copyright (c) 2026 Avatar (ShadowySphinX), Modifications Copyright (c) 2026 openhop)

---

## Features

### ✨ Cross-Platform Support

- **Windows** — PowerShell installer with automatic WARP setup
- **Linux** — Bash installer with systemd services (Debian/Ubuntu/Kali/Fedora/Arch/openSUSE/NixOS)
- **macOS** — Bash installer with Homebrew support

### 🎯 Two Installation Modes

#### Unlimited Mode (Default)
- WARP + openhop + automatic quota rotation
- Perfect for free-tier OpenCode users
- Edge pinning for better hit rate
- Automatic "continue" when limit is hit

#### Account Mode
- No routing, direct connection
- For paid OpenCode accounts
- No quota limits to worry about
- Lightweight, no background services

### 🔄 Mode Switching

Switch between unlimited and account modes anytime with `sethop toggle unlimited|account|status`, or the thin wrappers:
- Linux: `./installers/toggle.sh unlimited` / `./installers/toggle.sh account`
- Windows: `.\installers\toggle.ps1 unlimited` / `.\installers\toggle.ps1 account`
- macOS: `./installers/toggle.sh unlimited` / `./installers/toggle.sh account`

### 🔐 Integrity, Updates & Rollback

- Every staged sethop file is verified against pinned `release.json` SHA-256 hashes before installation
- The openhop source archive (Linux/macOS) and `openhop.exe` (Windows) have pinned SHA-256 checksums
- `sethop update` verifies all downloaded hashes before atomically replacing files
- `sethop uninstall` restores `opencode` from a hash-verified backup and removes only sethop-owned files and sudoers rules
- `sethop verify` checks installed files against the install manifest

### 🎨 Beautiful Experience

- ASCII art banners
- Progress indicators
- Color-coded output
- Silent, clean installation

---

## Installation

### Download integrity

Release metadata and installer pins fail closed:

- Both installers pin the SHA-256 of `release.json` (`SETHOP_RELEASE_JSON_SHA256` in Bash, `$SethopReleaseJsonSha256` in PowerShell).
- The staged sethop files (`sethop/**/*.py`, `sethop/web/*.{html,css,js}`, `dashboard/dashboard.py`, toggle/uninstall wrappers) are verified against every hash in `release.json`.
- openhop upstream is pinned: source `openhop-e796fe9` zip SHA-256 `b123023567491ebb9fa74600e011e851e31952d2b5959ac3cdd5cf170906b94a`; Windows `openhop.exe` 4.1.4 SHA-256 `65d78384ad92154ae5bc5ba219c13f4c1ccde3f765ec22577fadf3a7ea71a96a`.
- A hash mismatch aborts before installation; no unverified file is executed.

Explicit overrides exist only for third-party mirrors or local builds:

| Platform | Override | Effect |
| --- | --- | --- |
| Linux / macOS | `--openhop-sha256 <64-hex>` | Use a caller-supplied openhop archive SHA-256 |
| Linux / macOS | `--allow-unverified-openhop` | Skip openhop archive hash verification (not recommended) |
| Windows | `-OpenhopSha256 <64-hex>` | Use a caller-supplied `openhop.exe` SHA-256 |
| Windows | `-AllowUnverifiedOpenhop` | Skip `openhop.exe` hash verification (not recommended) |

Installers and `sethop update` also honor `SETHOP_RELEASE_BASE` to fetch release metadata from a mirror.

### Windows

#### Prerequisites
- Windows 10 or 11 (64-bit)
- Administrator privileges (only for routing mode; `-Account` / `-NoWarp` are user-local and need no elevation)
- Python 3.9+ (Microsoft Store `WindowsApps` aliases are skipped automatically; install via `winget install -e --id Python.Python.3.12`)
- OpenCode Desktop or CLI installed
- Internet connection

#### Quick Install

```powershell
# Download the installer
curl.exe -fsSLo install.ps1 https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.ps1

# Run it (right-click -> Run with PowerShell)
powershell -ExecutionPolicy Bypass -File installers\install.ps1
```

#### Account Mode

```powershell
powershell -ExecutionPolicy Bypass -File installers\install.ps1 -Account
```

#### What Gets Installed
- Cloudflare WARP (Windows installer, skipped in `-Account` / `-NoWarp`)
- Verified `openhop.exe` (downloaded from openhop.cfd, SHA-256 checked, skipped in `-Account` / `-NoWarp`)
- sethop Python core, `sethop` / `sethop-dash` launchers (`py -3` aware), pixel-cyber web UI assets, and toggle/uninstall scripts
- Desktop shortcut to openhop and per-user Add/Remove Programs entry (`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\sethop`)
- Install manifest at `%LOCALAPPDATA%\sethop\install-manifest.json`
- First-time setup wizard

#### First Run
1. Complete the setup in the openhop window
2. Accept WARP terms
3. Let openhop configure OpenCode
4. Use OpenCode as normal

---

### Linux

#### Prerequisites
- Linux with systemd (required for routing mode; `--account` / `--no-warp` work on non-systemd/WSL systems)
- Python 3.9+
- curl
- `/dev/net/tun` (TUN device for WARP routing mode)
- sudo access (routing mode only)

> Install logs are saved with timestamps and an `ERR` trap at `~/.local/state/sethop/install.log`. Debian 12+ and Ubuntu 22.04+ use deb822 `/etc/apt/sources.list.d/cloudflare-client.sources`.

#### Quick Install

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
```

Or download and run:
```bash
chmod +x installers/install.sh
./installers/install.sh
```

#### Account Mode

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash -s -- --account
```

#### What Gets Installed
- Cloudflare WARP (via apt/dnf/pacman/zypper)
- Verified sethop core, CLI (`~/.local/bin/sethop`), dashboard, and uninstaller
- openhop source (SHA-256 verified, downloaded from openhop.cfd)
- systemd services (keeper + guard)
- Lane shim (`~/.local/bin/opencode`)
- Narrowed, wildcard-free sudoers rule (`/etc/sudoers.d/opencode-unlimited`)
- Install manifest at `~/.local/state/sethop/install-manifest.json`

#### First Run
Close and reopen your terminal, then:
```bash
opencode
```

---

### macOS

#### Prerequisites
- macOS 10.14 (Mojave) or later
- Homebrew (recommended) or manual WARP installation
- OpenCode Desktop or CLI installed
- sudo access

#### Quick Install

```bash
# Install with Homebrew (recommended)
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
```

Or download and run:
```bash
chmod +x installers/install.sh
./installers/install.sh
```

#### Account Mode

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash -s -- --account
```

#### What Gets Installed
- Cloudflare WARP (via Homebrew or manual download)
- Verified sethop core, CLI (`~/.local/bin/sethop`), dashboard, and uninstaller
- openhop source (SHA-256 verified, downloaded from openhop.cfd)
- launchd agents (alternative to systemd)
- Lane shim (`~/.local/bin/opencode`)
- Install manifest at `~/.local/state/sethop/install-manifest.json`

#### First Run
Close and reopen your terminal, then:
```bash
opencode
```

---

## Usage

### Interactive Dashboard

A beautiful interactive CLI dashboard is included in the unified `sethop` CLI (`sethop-dash` remains available as a backwards-compatible alias):

**Linux / macOS:**
```bash
# From anywhere (after installation)
sethop          # or: sethop dash

# Or from project directory
./dashboard/dashboard-launcher.sh
```

**Windows:**
```cmd
# From anywhere (after installation)
sethop          # or: sethop dash

# Or from project directory
dashboard\dashboard.bat
```

**Interactive Dashboard (TUI) & Web Dashboard:**

- **TUI controls:**
  - `[h]` Hop (native `MASQUE`-enforcing fast hop with `0.5s` readiness poll, `opencode.ai` check, burnt `/64` recycling, and stuck-chat auto-resume)
  - `[d]` Doctor (upstream health script) · `[D]` Deep diagnostics (firewall, leak, TLS, endpoint benchmark)
  - `[E]` Export redacted `.zip` report bundle (never uploaded)
  - `[t]` Toggle mode (unlimited/account, with confirmation)
  - `[c]` / `[s]` Connect / disconnect WARP
  - `[f]` Fix proxy (stop `warp-taskbar`, set MASQUE, switch WARP to `:40000`, wait for listener)
  - `[1]` / `[0]` Start / stop services (with masked sudo password popup on Linux/macOS if needed)
  - `[a]` Analytics & Usage (24h quota-hit sparkline, hop median/p95/rate, UTC reset countdown, plus 7d/today tokens, sessions, messages, cost, tokens/hop, unique IPs, and top models)
  - `[l]` Logs (`/` search, `n`/`N` match jump, `F` follow-tail) · `[y]` Copy · `[o]` Output · `[?]` Help
  - `[r]` Refresh · `[p]` Pause · `[+/-]` Interval · `[`/`]` Panel focus · `[q]` Quit

- **Pixel-cyber Web Dashboard (background by default):**

  **Linux / macOS:**
  ```bash
  # Start detached in background & open browser (terminal can be closed right after)
  sethop web --open

  # Check status / print URL without spawning a duplicate
  sethop web status
  sethop web url

  # Stop anytime from terminal (or use the "stop" button in the web UI topbar)
  sethop web stop

  # Run in foreground instead of detaching
  sethop web --foreground
  ```

  **Windows:**
  ```powershell
  sethop web --open
  sethop web status
  sethop web stop
  ```

  Loopback-only (`127.0.0.1:9190`), token + `Origin` CSRF protected, live SSE stream, native guard start/stop toggle, zero external dependencies, offline across Linux, macOS, and Windows. Re-running `sethop web` while already running prints the existing URL without triggering a `read-only` lock warning.

- **Native Fast Hop & Guard:**
  ```bash
  sethop hop                              # verified MASQUE hop + opencode.ai probe + auto-resume
  sethop hop --no-resume --json           # skip auto-resuming stuck chats, JSON output
  sethop guard start                      # start fast 1.5s native quota guard in background
  sethop guard status                     # check guard PID
  sethop guard stop                       # stop native guard
  ```

- **Unified Usage Tracking:**
  ```bash
  sethop usage                            # 30d AI tokens/cost/sessions + routing hops/unique IPs
  sethop usage --days 7                   # 7d window
  sethop usage --json                     # machine-readable JSON output
  ```

- **Headless modes (no `blessed` required):**
  ```bash
  sethop dash --json
  sethop watch 5
  sethop metrics --bind 127.0.0.1:9100
  sethop agent
  sethop dash --attach
  ```

The dashboard auto-refreshes every 2 seconds and shows:
- Current mode (unlimited/account)
- WARP connection status and egress IP
- Service status across all platforms
- Rotation statistics
- Last quota hit time

### sethop CLI

The installers put a `sethop` command in `~/.local/bin` (Windows: `%LOCALAPPDATA%\sethop\sethop.cmd`). You can also run `python3 -m sethop` from a repo checkout.

| Command | Description |
| --- | --- |
| `sethop` / `sethop dash [flags]` | Launch the interactive TUI dashboard (aliases: `tui`, `dashboard`; `--once`, `--json`, `--attach`, etc.) |
| `sethop watch [SEC]` | Stream JSONL snapshots on stdout |
| `sethop metrics [--bind HOST:PORT]` | Serve Prometheus `/metrics` and `/healthz` |
| `sethop agent` | Run explicit local collector IPC agent |
| `sethop status [--json]` | Show detected mode, versions, and install paths |
| `sethop version [--json]` | Print sethop and pinned openhop versions |
| `sethop verify [--json]` | Verify installed files against the install manifest |
| `sethop toggle unlimited\|account\|status` | Switch mode or print current mode |
| `sethop config show\|validate [--effective] [--profile NAME] [--json]` | Show merged config (secrets redacted) or validate `config.toml` |
| `sethop history [--limit N] [--type TYPE] [--json]` | Show recorded JSONL history events |
| `sethop stats [--json]` | Show hop stats, quota-hit trends, burnt blocks & reset countdown |
| `sethop usage [--days N] [--json]` | Show unified OpenCode AI (`opencode.db`) + routing usage & efficiency metrics |
| `sethop hop [--no-resume] [--no-verify-opencode] [--json]` | Native fast hop with `MASQUE` enforcement, `opencode.ai` check, and auto-resume |
| `sethop guard [start\|stop\|status] [--foreground] [--json]` | Manage the fast `1.5s` native Python quota guard daemon |
| `sethop diagnostics [--skip-endpoints] [--apply-endpoint IP:PORT] [--json]` | Run read-only firewall, leak, TLS, and endpoint checks |
| `sethop report [--output FILE] [--no-logs] [--redact-ips MODE] [--json]` | Export redacted `.zip`/`.tar.gz` diagnostics bundle |
| `sethop web [start\|stop\|status\|url] [--bind HOST:PORT] [--open] [--foreground] [--json]` | Manage the background pixel-cyber web dashboard |
| `sethop update [--check] [--force] [--dry-run]` | Verify and install a newer release |
| `sethop sudoers [--write] [--user USER] [--dry-run]` | Print or install the narrowed sudoers rule |
| `sethop uninstall [--dry-run] [--yes] [--keep-config\|--purge]` | Restore `opencode`, remove sethop-owned files and sudoers safely |
| `sethop install-files --source DIR ...` | Install verified files from a release tree |

### Windows

After installation, openhop lives in the **tray** (icons by the clock):

- **Green dot** — Everything working
- **Amber dot** — Working but needs attention
- **Red dot** — OpenCode can't work right now

**Click the icon** to open openhop. **Right-click** for quick actions:
- Get a new IP
- Fix everything
- Quit openhop

**Manual controls:**
```powershell
openhop.exe --hop      # force fresh identity
openhop.exe --doctor   # health check
openhop.exe --tray     # start in tray
```

### Linux

After installation, just run:
```bash
opencode
```

The lane shim handles everything automatically.

**Manual controls:**
```bash
opencode-unlimited-hop            # force fresh identity
opencode-unlimited-doctor         # health check
./dashboard/dashboard-launcher.sh # launch interactive dashboard
```

**Check services:**
```bash
systemctl --user status opencode-unlimited-guard.service
sudo systemctl status opencode-unlimited-keeper.service
```

### macOS

After installation, just run:
```bash
opencode
```

**Manual controls:**
```bash
opencode-unlimited-hop            # force fresh identity
opencode-unlimited-doctor         # health check
./dashboard/dashboard-launcher.sh # launch interactive dashboard
```

**Check launchd agents:**
```bash
launchctl list | grep opencode
```

---

## Switching Modes

### Linux / macOS

```bash
sethop toggle unlimited   # enable routing
sethop toggle account     # disable routing
sethop toggle status      # show current mode

# Equivalent repo wrappers:
./installers/toggle.sh unlimited
./installers/toggle.sh account
./installers/toggle.sh status
```

### Windows

```powershell
sethop toggle unlimited   # enable routing
sethop toggle account     # disable routing
sethop toggle status      # show current mode

# Equivalent repo wrappers:
.\installers\toggle.ps1 unlimited
.\installers\toggle.ps1 account
.\installers\toggle.ps1 status
```

### What Happens

**Unlimited Mode:**
- Installs/verifies WARP
- Installs/verifies openhop
- Starts systemd/launchd services
- Enables lane shim (backing up a pre-existing real `opencode` once)
- Enables automatic quota rotation

**Account Mode:**
- Stops systemd/launchd services
- Restores original opencode binary or symlink, verifying the backup hash recorded in the install manifest
- Disables lane shim
- WARP remains installed (for quick switch back)
- opencode uses your normal network

---

## Updating

```bash
sethop update --check       # compare installed vs latest release.json
sethop update --dry-run     # download & hash-verify everything, change nothing
sethop update               # verify every updated file, then replace atomically
sethop update --force       # reinstall even when the version matches (repair)
```

`sethop update` fetches `release.json` from the configured release base, refuses files whose SHA-256 does not match the manifest, refreshes the dashboard launcher hash, updates the release metadata copy, and records the new version in the install manifest. Old package files dropped from a release are removed from sethop's own package directory. A failed verification leaves the existing installation untouched.

Use `--base-url URL` or `export SETHOP_RELEASE_BASE=...` to fetch from a mirror. `--check` and `--dry-run` are safe to run at any time.

The checked-in release metadata is generated from the source tree:

```bash
python3 scripts/generate_release.py
python3 scripts/generate_release.py --check
```

---

## Configuration

### Connection Type (Windows)

Open openhop → Advanced → Connection type:

- **Only OpenCode** (recommended) — Only OpenCode goes through WARP
- **Whole PC** — Everything goes through WARP
- **Clean endpoint** — Pinned to unthrottled Cloudflare IP
- **Tor** — Routes through Tor (openhop downloads it)
- **Custom proxies** — Your SOCKS5/HTTP pool

### Linux / macOS

Edit `~/.local/share/opencode-unlimited/config.json` (if exists) or use WARP CLI:

```bash
warp-cli settings
```

### Environment Variables

```bash
# Linux / macOS
export HTTP_PROXY=http://127.0.0.1:40000
export HTTPS_PROXY=http://127.0.0.1:40000

# Windows
set HTTP_PROXY=http://127.0.0.1:40000
set HTTPS_PROXY=http://127.0.0.1:40000
```

sethop-specific overrides:

| Variable | Purpose |
| --- | --- |
| `SETHOP_RELEASE_BASE` | Base URL for `release.json` and release files in installers and `sethop update` (or pass `sethop update --base-url URL`) |
| `SETHOP_SHARE_DIR` | Override installed share directory lookup used by toggle/uninstall wrappers |
| `SETHOP_ETC_DIR` | Override `/etc` prefix for sudoers/system paths (custom prefixes and test isolation) |

---

## Troubleshooting

### Windows

**"Windows protected your PC" warning:**
- Click "More info" → "Run anyway"
- openhop isn't signed yet (paid certificate)

**openhop doesn't open:**
- Wait a minute (first start is slow)
- Check tray (click `^` by clock)
- Check antivirus (Windows Security → Protection history)
- Look for WebView2 or .NET errors

**OpenCode says "Unable to connect":**
- Open openhop → "Fix everything"
- Background service not running

**WARP keeps "Connecting…":**
- Network blocking Cloudflare
- Try "Advanced → Connection type → Clean endpoint"
- Try Tor in restricted countries

### Linux

**Cannot route / port `127.0.0.1:40000` closed:**
- *When to use:* OpenCode refuses connections, `sethop` flags `mode=warp` or `wireguard`, or `:40000` isn't listening.
- *Reason:* `warp-taskbar.service` (tray GUI) overrides `Mode: WarpProxy` back to `Mode: Warp` within milliseconds, and newer `cloudflare-warp` only supports proxy mode over `MASQUE` (not `WireGuard`).
- *Fix:* Press **`f`** in `sethop`, or run:
```bash
systemctl --user disable --now warp-taskbar.service
warp-cli --accept-tos tunnel protocol set MASQUE
warp-cli --accept-tos mode proxy
warp-cli --accept-tos proxy port 40000
warp-cli --accept-tos connect
```

**Verify proxy `:40000` & WARP egress:**
- *When to use:* After fixing proxy mode, after a hop, or to confirm OpenCode traffic routes through WARP.
- *Reason:* Checks daemon state, persisted `WarpProxy` + `MASQUE` settings, open listener on `:40000`, and live `warp=on` egress to `opencode.ai`.
```bash
warp-cli --accept-tos status
warp-cli --accept-tos settings | grep -iE "Mode:|WARP tunnel protocol"
ss -tlnp | grep 40000
curl -fsS --max-time 8 --proxy http://127.0.0.1:40000 https://1.1.1.1/cdn-cgi/trace
curl -fsS --max-time 8 -I --proxy http://127.0.0.1:40000 https://opencode.ai | head -n 5
```

**Sudoers error (`sudo: a password is required`):**
- *When to use:* `opencode-unlimited-doctor` reports false WARP/kill-switch errors or `zen-guard` logs password-required failures.
- *Reason:* `doctor.sh` and `zen-guard.sh` use non-interactive `sudo -n` for `systemctl`, `warp-cli`, and `iptables -nL OUC_LEAKGUARD`. sethop generates a narrow allow-list with no wildcard commands.
```bash
sethop sudoers --write          # validate with visudo and install 0440 rule
# or from a repo checkout:
python3 -m sethop sudoers --write
sudo visudo -cf /etc/sudoers.d/opencode-unlimited
systemctl --user restart opencode-unlimited-guard.service
opencode-unlimited-doctor
```
The generated file starts with `# Managed by sethop 1.9.0` and records its hash in the install manifest so uninstall can verify ownership. `sethop sudoers` without `--write` prints the rule; `--dry-run` previews installation without writing.

**Rate limits persist / `/64` blocks used up:**
- *When to use:* `sethop` shows many burnt blocks (e.g., `Rotations 25 (23 burnt)`).
- *Reason:* Exhausted IPv6 `/64` blocks stay blacklisted in `guard/state.json` until OpenCode's daily reset (~`01:05 UTC`).
```bash
opencode-unlimited-hop                        # force a fresh IP rotation
~/.local/share/sethop/toggle.sh account       # temporarily bypass routing
~/.local/share/sethop/toggle.sh unlimited     # re-enable routing later
```

**WARP CLI Terms of Service prompt:**
- *When to use:* `warp-cli status` blocks on `Accept Terms of Service [y/N]` or `sethop` shows `◐ ToS required`.
- *Reason:* CLI ToS acceptance is separate from the GUI client.
```bash
warp-cli --accept-tos status
```

**Services not running:**
- *When to use:* `sethop` shows `guard` or `keeper` inactive/failed.
```bash
sudo systemctl restart opencode-unlimited-keeper.service
systemctl --user restart opencode-unlimited-guard.service
```

### macOS

**Homebrew not found:**
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

**launchd agents not running:**
```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/opencode-unlimited.plist
launchctl list | grep opencode
```

**Gatekeeper quarantine warning:**
Open **System Settings → Privacy & Security** to allow the app, or explicitly remove quarantine with `xattr -d com.apple.quarantine <path>`.

---

## Uninstallation

Use sethop's manifest-driven uninstaller instead of the upstream helper so the original `opencode` entry point is restored safely.

### Linux / macOS

```bash
sethop uninstall --dry-run          # preview changes; mutates nothing
sethop uninstall                    # interactive confirmation
sethop uninstall --yes              # non-interactive
sethop uninstall --yes --keep-config  # keep guard/dashboard state and backups
sethop uninstall --yes --purge      # remove all sethop/openhop data directories

# Or from a repo checkout:
./installers/uninstall.sh --yes
```

`sethop uninstall`:
- Stops/disables sethop/openhop guard + keeper services and removes firewall chains (best effort)
- Restores `~/.local/bin/opencode` from the recorded backup only if its SHA-256 still matches the install manifest; a tampered backup aborts **before** any files or services are touched
- Removes only sethop-owned files (from `~/.local/state/sethop/install-manifest.json`) plus recorded extracted openhop dirs and legacy upstream helpers
- Removes `/etc/sudoers.d/opencode-unlimited` only when it starts with the `# Managed by sethop` header, matches the recorded manifest hash, or carries the legacy openhop allow-list marker; foreign files are left untouched with a warning
- Falls back to conservative file discovery (preserving unrelated user files in the share directory) when no manifest exists

`--keep-config` and `--purge` are mutually exclusive. In non-interactive shells without `--yes`, uninstall refuses to run and changes nothing.

After sethop removal, uninstall WARP if desired:
```bash
sudo apt remove cloudflare-warp  # Debian/Ubuntu
sudo dnf remove cloudflare-warp  # Fedora
sudo pacman -R cloudflare-warp   # Arch
brew uninstall cloudflare-warp   # macOS
```

### Windows

```powershell
powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -DryRun
powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -Yes
powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -Yes -KeepConfig
powershell -ExecutionPolicy Bypass -File installers\uninstall.ps1 -Yes -Purge
```

The Windows uninstaller stops `openhop.exe`, removes the shortcut and recorded sethop files, cleans the user PATH entry, and keeps or purges `%LOCALAPPDATA%\sethop` data. To remove WARP: uninstall via "Add or remove programs" or run the Cloudflare WARP installer and choose Uninstall. (The upstream openhop tray app's own **Advanced → Uninstall** remains available if you want openhop's own cleanup, but sethop's uninstaller is recommended for removing the wrapper cleanly.)

---

## Architecture

### How It Works

**Lane Shim (`~/.local/bin/opencode` on Linux/macOS, openhop.exe on Windows):**
- Pins opencode.ai to a random IPv6 edge from DNS pool
- Forces requests through WARP (port 40000)
- Every launch = fresh `(edge, /64)` combo

**Systemd/launchd Services:**
- **Keeper** — Manages WARP connection, keeps it alive
- **Guard** — Watches opencode's log for quota hits, triggers rotation

**Quota Detection:**
1. Guard reads opencode's log
2. Spots "free usage limit" message
3. Restarts keeper → new WARP IP
4. Clears limit banner
5. Sends "continue" to chat

**Flow:**
```
OpenCode → Lane Shim → WARP (port 40000) → Cloudflare → Fresh IPv6 /64
```

### File Locations

**Windows:**
- openhop: `%LOCALAPPDATA%\sethop\openhop.exe`
- sethop core / CLI / dashboard / web UI: `%LOCALAPPDATA%\sethop\`
- Config: `%APPDATA%\sethop\config.toml`
- History & collector state: `%LOCALAPPDATA%\sethop\{history.jsonl,state.json,writer.lock}`
- Web & guard daemon state: `%LOCALAPPDATA%\sethop\{web.json,web.token,web.log,guard.json}`
- OpenCode DB (read-only): `%LOCALAPPDATA%\opencode\opencode.db`
- Install manifest: `%LOCALAPPDATA%\sethop\install-manifest.json`
- WARP: `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\`
- Upstream openhop config/logs: `%LOCALAPPDATA%\openhop\`

**Linux:**
- openhop data & guard state: `~/.local/share/opencode-unlimited/`
- sethop core / dashboard / web UI / wrappers: `~/.local/share/sethop/`
- CLI launchers: `~/.local/bin/sethop`, `~/.local/bin/sethop-dash`
- Config: `~/.config/sethop/config.toml`
- History, collector state, lock & install log: `~/.local/state/sethop/{history.jsonl,state.json,writer.lock,install.log}`
- Web & guard daemon state: `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}`
- OpenCode DB (read-only): `~/.local/share/opencode/opencode.db`
- Install manifest: `~/.local/state/sethop/install-manifest.json`
- Legacy dashboard state (migrated once): `~/.local/state/sethop-dash/state.json`
- WARP: `/usr/bin/warp-cli`
- Services: `/etc/systemd/system/opencode-unlimited-keeper.service`
- Narrowed sudoers: `/etc/sudoers.d/opencode-unlimited`
- Lane shim: `~/.local/bin/opencode`

**macOS:**
- openhop data & guard state: `~/.local/share/opencode-unlimited/`
- sethop core / dashboard / web UI / wrappers: `~/.local/share/sethop/`
- Config: `~/.config/sethop/config.toml`
- History, collector state, lock & install log: `~/.local/state/sethop/{history.jsonl,state.json,writer.lock,install.log}`
- Web & guard daemon state: `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}`
- OpenCode DB (read-only): `~/.local/share/opencode/opencode.db`
- Install manifest: `~/.local/state/sethop/install-manifest.json`
- WARP: `/usr/local/bin/warp-cli` or `/opt/homebrew/bin/warp-cli`
- Agents: `~/Library/LaunchAgents/opencode-unlimited.plist`
- Lane shim: `~/.local/bin/opencode`

---

## License

This installer script is licensed under the MIT License (see [LICENSE](LICENSE)).

openhop itself is licensed under the MIT License:
- Copyright (c) 2026 Avatar (ShadowySphinX)
- Modifications Copyright (c) 2026 openhop (https://openhop.cfd)

This script downloads openhop from the official source and does not redistribute their code.
All openhop-related functionality is provided by the openhop project itself.

---

## Disclaimer

openhop is an independent, unofficial project. It isn't affiliated with or endorsed by OpenCode or Cloudflare. It works around OpenCode's free-tier limit; use it at your own risk and follow the terms of the services you use.

---

## Credits

**openhop** · [openhop.cfd](https://openhop.cfd) · based on the original
[Opencode Unlimited](https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-) by **Avatar (ShadowySphinX)**.

**This automated setup** — Cross-platform installer with mode switching
