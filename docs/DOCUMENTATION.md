# sethop Documentation

Complete documentation for the openhop automated setup project (**sethop v1.9.1**).

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Architecture](#architecture)
3. [Installation Details](#installation-details)
4. [Mode Switching](#mode-switching)
5. [Uninstall & Rollback](#uninstall--rollback)
6. [Updates, Versioning & Integrity](#updates-versioning--integrity)
7. [Configuration](#configuration)
8. [Troubleshooting Guide](#troubleshooting-guide)
9. [Development](#development)
10. [Security Considerations](#security-considerations)
11. [Contributing](#contributing)

---

## Project Overview

### What is sethop?

sethop is a cross-platform automated installer for [openhop](https://openhop.cfd), an open-source tool that works around OpenCode's free-tier usage limit by automatically switching to a fresh internet address when the limit is reached.

### Why This Project Exists

The original openhop project provides excellent functionality but requires manual installation steps:

1. Downloading the source zip
2. Running platform-specific installers
3. Configuring WARP manually
4. Setting up systemd/launchd services
5. Configuring sudoers permissions

This project automates all of that with:
- **One-line installation** across Windows, Linux, and macOS
- **Mode switching** between unlimited (free tier) and account (paid) modes
- **Beautiful UI** with ASCII art and progress indicators
- **Comprehensive documentation** for all platforms

### Key Features

- ✅ Cross-platform support (Windows, Linux, macOS)
- ✅ One-line installation with fail-closed SHA-256 verification
- ✅ Automatic WARP setup
- ✅ Mode switching (`unlimited` / `account`) via unified `sethop` CLI
- ✅ Systemd/launchd service management
- ✅ Narrowed, wildcard-free sudoers allow-list validated with `visudo -cf`
- ✅ Manifest-driven install, verification, updates, and rollback/uninstall
- ✅ Single-source-of-truth Python core (`sethop/`) shared by installers and wrappers
- ✅ Isolated automated test suite and GitHub Actions CI
- ✅ MIT licensed

---

## Architecture

### High-Level Flow

```
User runs installer
    ↓
Pin-check & stage release tree (release.json hash + per-file SHA-256)
    ↓
Detect platform (Windows/Linux/macOS)
    ↓
Check prerequisites
    ↓
Install Cloudflare WARP (routing modes)
    ↓
Download & verify openhop (pinned SHA-256)
    ↓
Install verified sethop core/CLI/dashboard via `python3 -m sethop install-files`
    ↓
Run openhop installer
    ↓
Configure narrowed sudoers (POSIX) & services (systemd/launchd/Windows)
    ↓
Record manifest (files, hashes, backups, directories) & verify
    ↓
Display success message
```

### Shared Python Core (`sethop/`)

All automation logic lives in the stdlib-only `sethop` package, invoked as `python3 -m sethop` and installed as `sethop`:

| Module | Responsibility |
|---|---|
| `cli.py` | Unified CLI entry point (`sethop` launches TUI; subcommands: `dash`/`tui`/`dashboard`, `watch`, `metrics`, `agent`, `status`, `version`, `verify`, `toggle`, `update`, `uninstall`, `sudoers`, `install-files`, `config`, `history`, `stats`, `usage`, `hop`, `guard`, `diagnostics`, `report`, `web`, manifest helpers, `detect-mode`) |
| `router.py` | Native `MASQUE`-enforcing hop engine, burnt `/64` pool, `opencode.ai` readiness probe, drafts clearing, stuck-session auto-resume, and fast `1.5s` `NativeGuard` daemon |
| `usage.py` | Unified read-only `opencode.db` AI usage + routing metrics & efficiency tracker (`UsageTracker`) |
| `heal.py` | Default-on safe self-healing policy (`unlimited` mode only, `masque_drift`, cooldowns, circuit breaker) and verified hop retry wrapper |
| `web_server.py` | Authenticated loopback HTTP + SSE web dashboard server with background daemon lifecycle (`start_web_daemon`, `stop_web_daemon`, `web_daemon_status`), `/api/usage`, `/api/health`, and `/api/action/shutdown` |
| `metrics.py` | Prometheus text exposition formatter (including `sethop_usage_*` gauges) and loopback `/metrics` + `/healthz` server |
| `install.py` | Verified file installation, manifest recording, install verification, atomic update flow |
| `uninstall.py` | Manifest-driven rollback, verified `opencode` restore, ownership-checked sudoers cleanup, discovery fallback |
| `core.py` | Mode detection, lane shim install/restore, narrowed sudoers generation/validation, launchd helpers |
| `integrity.py` | SHA-256 helpers, release schema validation (safe paths, 64-hex digests), verified download |
| `manifest.py` | Install manifest load/save/update and backup/dir/sudoers records |
| `paths.py` | Platform-specific path resolution (`HOME`, `XDG_STATE_HOME`, `LOCALAPPDATA`, `SETHOP_ETC_DIR` override) |
| `util.py` | Atomic writes, symlink replacement, version comparison, command runners, output helpers |

Installers and toggle/uninstall scripts are thin entry points that delegate to this core instead of duplicating logic. `release.json` is the versioned file manifest consumed by installers and `sethop update`; `scripts/generate_release.py` regenerates it and embeds its SHA-256 pin into `installers/install.sh` and `installers/install.ps1`.

### Platform-Specific Components

#### Windows

| Component | Technology | Location |
|---|---|---|
| Installer | PowerShell | `install.ps1` |
| Toggle | PowerShell wrapper → Python core | `toggle.ps1` |
| Uninstaller | PowerShell wrapper → Python core | `uninstall.ps1` |
| CLI / core | Python | `%LOCALAPPDATA%\sethop\sethop\`, `sethop.cmd` |
| Release metadata / manifest | JSON | `%LOCALAPPDATA%\sethop\{release,install-manifest}.json` |
| WARP | MSI installer | `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\` |
| openhop | Executable | `%LOCALAPPDATA%\sethop\openhop.exe` |
| Services | Windows Services | `warp-svc`, `openhop background` |
| Configuration | Registry | `HKCU\Software\openhop` |

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux

| Component | Technology | Location |
|---|---|---|
| Installer | Bash | `install.sh` |
| Toggle | Bash wrapper → Python core | `toggle.sh` |
| Uninstaller | Bash wrapper → Python core | `uninstall.sh` |
| CLI / core | Python | `~/.local/bin/sethop`, `~/.local/share/sethop/sethop/` |
| Release metadata / manifest | JSON | `~/.local/share/sethop/release.json`, `~/.local/state/sethop/install-manifest.json` |
| WARP | Package (apt/dnf/pacman) | `/usr/bin/warp-cli` |
| openhop | Source | `~/.local/share/opencode-unlimited/` |
| Services | systemd | `/etc/systemd/system/opencode-unlimited-keeper.service` |
| Sudoers | Narrow allow-list `0440` | `/etc/sudoers.d/opencode-unlimited` |
| Lane Shim | Wrapper script | `~/.local/bin/opencode` |
| Configuration | JSON | `~/.local/share/opencode-unlimited/config.json` |

#### macOS

| Component | Technology | Location |
|---|---|---|
| Installer | Bash | `install.sh` |
| Toggle | Bash wrapper → Python core | `toggle.sh` |
| Uninstaller | Bash wrapper → Python core | `uninstall.sh` |
| CLI / core | Python | `~/.local/bin/sethop`, `~/.local/share/sethop/sethop/` |
| Release metadata / manifest | JSON | `~/.local/share/sethop/release.json`, `~/.local/state/sethop/install-manifest.json` |
| WARP | Homebrew cask | `/usr/local/bin/warp-cli` |
| openhop | Source | `~/.local/share/opencode-unlimited/` |
| Services | launchd | `~/Library/LaunchAgents/opencode-unlimited.plist` |
| Lane Shim | Wrapper script | `~/.local/bin/opencode` |
| Configuration | JSON | `~/.local/share/opencode-unlimited/config.json` |

### Service Architecture

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux (systemd)

**Keeper Service (root):**
- Path: `/etc/systemd/system/opencode-unlimited-keeper.service`
- Runs as: root
- Purpose: Manages WARP connection, keeps it alive
- Actions: Connect/disconnect WARP, handle rotation requests

**Guard Service (user):**
- Path: `~/.config/systemd/user/opencode-unlimited-guard.service`
- Runs as: current user
- Purpose: Watches OpenCode logs for quota hits
- Actions: Detect limit, trigger keeper restart, send "continue"

#### macOS (launchd)

**Launchd Agent:**
- Path: `~/Library/LaunchAgents/opencode-unlimited.plist`
- Runs as: current user
- Purpose: Combines keeper + guard functionality
- Actions: Manage WARP, watch logs, trigger rotation

#### Windows (Windows Services)

**WARP Service:**
- Name: `warp-svc`
- Runs as: SYSTEM
- Purpose: WARP background service

**openhop Background:**
- Name: `openhop background`
- Runs as: current user
- Purpose: OpenCode log watching, quota detection

### Lane Shim Architecture

The lane shim wraps the real OpenCode binary:

```
User runs: opencode
    ↓
Lane shim executes
    ↓
1. Resolves opencode.ai AAAA records
2. Picks random IPv6 edge
3. Creates mount namespace (Linux/macOS)
4. Writes /etc/hosts (edge pinning)
5. Generates random machine-id
6. Sets HTTP_PROXY=127.0.0.1:40000
7. Executes real opencode
    ↓
OpenCode runs with:
- Pinned edge
- WARP proxy
- Fresh identity
```

---

## Installation Details

### Windows Installation Flow

1. **Privilege Check**
   - Verify running as Administrator for routing installs; `-Account` / `-NoWarp` work without admin
   - Exit if not elevated when routing is requested

2. **Prerequisites Check**
   - Windows 10/11 (64-bit)
   - Python 3.8+ found (`python`, `python3`, or `py -3`)
   - Verify local or downloaded release tree against pinned `$SethopReleaseJsonSha256`

3. **Account / No-Warp Check**
   - If `-Account` or `-NoWarp`: skip WARP/openhop, install verified sethop files and exit

4. **WARP Installation**
   - Check if already installed
   - Download MSI installer from Cloudflare
   - Run silent install
   - Cleanup installer

5. **openhop Download**
   - Check existing `openhop.exe` against pinned SHA-256 (or `-OpenhopSha256` override)
   - Download from openhop.cfd to a temp path, verify SHA-256, then move into place
   - On mismatch delete temp file and abort before install

6. **sethop File Installation**
   - Run `python -m sethop install-files --source <verified-release> --mode <mode>`
   - Write manifest at `%LOCALAPPDATA%\sethop\install-manifest.json`
   - Add `%LOCALAPPDATA%\sethop` to user PATH if absent

7. **First-Time Setup**
   - Launch `openhop.exe --tray`
   - User completes setup wizard and accepts WARP terms
   - Create/record desktop shortcut

8. **Verification**
   - Run `python -m sethop verify` against the manifest
   - Check WARP CLI and `openhop.exe` presence
   - Display next steps

### Linux Installation Flow

1. **Privilege Check**
   - Verify not running as root
   - Exit if root

2. **Prerequisites Check**
   - python3, curl, systemd available
   - `/dev/net/tun` exists when routing is enabled
   - Package manager detected (apt/dnf/pacman/zypper) or Homebrew on macOS

3. **Account / No-Warp Check**
   - If `--account` or `--no-warp`: install verified sethop files in selected mode and exit

4. **WARP Installation**
   - Check if already installed
   - Add Cloudflare repository (Linux) and install via package manager
   - Or install via Homebrew (macOS)

5. **openhop Download**
   - Check `~/.local/share/sethop/openhop-e796fe9`; otherwise download pinned zip
   - Verify archive SHA-256 against pinned value (or explicit `--openhop-sha256` / `--allow-unverified-openhop`)
   - Extract to `~/.local/share/sethop/` and record the extracted directory in the manifest

6. **sethop File Installation**
   - Stage local source tree (verify installer's `release.json` pin) or download release tree over network
   - Run `python3 -m sethop install-files --source <staged> --mode <mode>`
   - Installs core, CLI launcher, dashboard launcher, wrappers, release copy, and manifest at `~/.local/state/sethop/install-manifest.json`

7. **Run openhop Installer**
   - Execute upstream `bash install.sh` from the verified source directory
   - Configure WARP and systemd/launchd services
   - Install upstream lane shim; record any `real-opencode` / `opencode.bak` backup with its SHA-256

8. **Narrowed Sudoers Configuration (Linux)**
   - `sethop sudoers --write --user <user>` generates the exact allow-list (no wildcard args)
   - Validate temp file with `visudo -cf`, install atomically via `sudo install -m 0440`, record path + hash in manifest

9. **Service Restart**
   - Restart keeper and guard services; disable conflicting `warp-taskbar.service` if present

10. **Verification**
    - `sethop verify` checks all manifest files
    - Check warp-cli, services, lane shim, and WARP egress
    - Display next steps

### macOS Installation Flow

Similar to Linux, with these differences:

1. **Package Manager**
   - Use Homebrew instead of apt/dnf/pacman
   - Install Homebrew if not found

2. **WARP Installation**
   - `brew install --cask cloudflare-warp`

3. **Services**
   - Use launchd instead of systemd
   - Use `~/Library/LaunchAgents/opencode-unlimited.plist` via `core.launchd_*` helpers (modern `bootstrap`/`bootout` with legacy fallback)

4. **Sudoers**
   - Linux-only; macOS uses launchd and does not install a sudoers rule

5. **Verification**
   - Check launchd agents instead of systemd

---

## Mode Switching

### Unlimited Mode

**Purpose:** Enable automatic quota rotation for free-tier OpenCode

**What Happens:**

1. **Verify WARP**
   - Check if warp-cli exists
   - If not, attempt installation

2. **Verify openhop**
   - Check if openhop source exists
   - If not, download and install

3. **Configure Sudoers**
   - If missing, install the narrowed exact allow-list via `sethop sudoers --write` (validated with `visudo -cf`)
   - Hash is recorded in the install manifest

4. **Start Services**
   - Linux: `systemctl restart opencode-unlimited-keeper.service`
   - Linux: `systemctl --user restart opencode-unlimited-guard.service`
   - macOS: `launchctl bootstrap gui/<uid> opencode-unlimited.plist` (legacy fallback)
   - Windows: Start openhop.exe --tray

5. **Enable Lane Shim**
   - Back up a pre-existing real `~/.local/bin/opencode` once and record its SHA-256
   - Install the lane shim to `~/.local/bin/opencode` with executable permissions
   - Preserve a prior symlink target as `OUC_REAL_BIN` if applicable

**Result:** OpenCode automatically hops to fresh IPs when quota is hit

### Account Mode

**Purpose:** Disable routing for paid OpenCode accounts

**What Happens:**

1. **Stop Services**
   - Linux: `systemctl stop opencode-unlimited-keeper`
   - Linux: `systemctl --user stop opencode-unlimited-guard`
   - macOS: `launchctl bootout gui/<uid> opencode-unlimited.plist` (legacy fallback)
   - Windows: Stop openhop.exe process

2. **Restore Original opencode**
   - Restore from the manifest-recorded backup only if its SHA-256 matches the install-time hash
   - Or symlink to `~/.opencode/bin/opencode` when no backup exists
   - If the backup was tampered with, refuse and leave the shim unchanged
   - Remove lane shim from `~/.local/bin/opencode` only if neither restore path applies

3. **WARP Remains Installed**
   - Keep WARP for quick switch back
   - User can disable manually if desired

**Result:** OpenCode uses direct connection with normal network

### Toggle Command Reference

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux / macOS

```bash
sethop toggle unlimited   # Enable routing
sethop toggle account     # Disable routing
sethop toggle status      # Print detected mode

# Repo wrappers delegate to the same core:
./installers/toggle.sh unlimited
./installers/toggle.sh account
./installers/toggle.sh status
```

#### Windows

```powershell
sethop toggle unlimited   # Enable routing
sethop toggle account     # Disable routing
sethop toggle status      # Print detected mode

.\installers\toggle.ps1 unlimited
.\installers\toggle.ps1 account
.\installers\toggle.ps1 status
```

---

## Uninstall & Rollback

### Install Manifest

Every installation writes a JSON manifest:

- POSIX: `~/.local/state/sethop/install-manifest.json` (or `$XDG_STATE_HOME/sethop/install-manifest.json`)
- Windows: `%LOCALAPPDATA%\sethop\install-manifest.json`

Recorded fields:

| Field | Contents |
|---|---|
| `version`, `mode`, `platform`, `timestamps` | Installed sethop version, mode (`unlimited`/`account`/`no-warp`), OS, timestamps |
| `files` | Every installed file path, kind (`package`, `dashboard`, `launcher`, wrappers, `release`, upstream exe/shortcut), SHA-256 |
| `backups` | Original path, backup path, SHA-256 recorded at install time |
| `created_dirs` | Every parent directory sethop created (removed only when empty) |
| `extra_dirs` | Extracted/downloaded directories to remove on uninstall |
| `sudoers` | Narrowed rule path and SHA-256 |
| `upstream` | Pinned/installed openhop version |

`python3 -m sethop verify` recomputes hashes for all `files` entries and reports `missing:` / `modified:` issues; `verify --json` emits `{"ok": bool, "issues": [...]}`.

### Uninstall Flow

`sethop uninstall` / `installers/uninstall.sh` / `installers/uninstall.ps1` performs:

1. Detect current mode and print manifest or discovery-fallback status
2. Unless `--dry-run`, require `--yes` in non-interactive shells (otherwise refuse and change nothing)
3. **Before touching services or files on POSIX:** validate and restore `opencode` from the backup whose SHA-256 matches the manifest record; abort with nonzero status if the backup was modified or restore fails
4. Stop/disable guard + keeper units (Linux) or unload launchd (macOS) or stop `openhop.exe` (Windows)
5. Remove `/etc/sudoers.d/opencode-unlimited` only if it starts with `# Managed by sethop`, matches the recorded manifest hash, or carries the legacy upstream allow-list/keeper marker; leave foreign files untouched with a warning
6. Remove recorded managed files and extracted upstream directories; preserve non-managed manifest entries and unrelated user files
7. With `--keep-config`, retain guard/dashboard state and backups; with `--purge`, remove all sethop/openhop data directories; remove empty `created_dirs`
8. Remove Windows desktop shortcut and user PATH entry; disconnect WARP (client remains installed)
9. Best-effort remove firewall chains and `opencode-unlimited-{hop,doctor}` helper symlinks
10. If no manifest existed, use a conservative discovery fallback for known sethop files only

### Flags

| Flag | Bash | PowerShell | Behavior |
|---|---|---|---|
| Preview only | `--dry-run` | `-DryRun` | Print planned actions and run no commands; report nonzero if problems detected |
| Non-interactive | `--yes` / `-y` | `-Yes` | Skip confirmation prompt |
| Keep user data | `--keep-config` | `-KeepConfig` | Keep guard/dashboard state and backups (extracted code still removed) |
| Purge all data | `--purge` | `-Purge` | Remove state/config/backup directories too |

`--keep-config` and `--purge` are mutually exclusive and rejected before any mutation. Examples:

```bash
sethop uninstall --dry-run
sethop uninstall --yes
sethop uninstall --yes --keep-config
sethop uninstall --yes --purge
```

---

## Updates, Versioning & Integrity

### Versioning

- Package version: `sethop.__version__ = "1.9.1"` in `sethop/__init__.py`
- Release metadata: `release.json` (`schema: 1`, `version`, per-file SHA-256 `files`, pinned `upstream` openhop source and Windows exe metadata)
- Pinned upstream: openhop source `e796fe9` (`https://openhop.cfd/download/openhop-source-e796fe9.zip`, SHA-256 `b123023567491ebb9fa74600e011e851e31952d2b5959ac3cdd5cf170906b94a`); Windows `openhop.exe` `4.1.4` (`https://openhop.cfd/download/openhop.exe`, SHA-256 `65d78384ad92154ae5bc5ba219c13f4c1ccde3f765ec22577fadf3a7ea71a96a`)
- `scripts/generate_release.py` walks tracked files (`sethop/**/*.py`, `sethop/web/*.{html,css,js}`, `dashboard/dashboard.py`, `installers/toggle.*`, `installers/uninstall.*`), writes `release.json`, and updates installer pins
- `scripts/generate_release.py --check` fails if `release.json` or either installer pin is stale (also enforced in tests and CI)

### Installer Integrity

- `installers/install.sh` pins `SETHOP_RELEASE_JSON_SHA256`; `installers/install.ps1` pins `$SethopReleaseJsonSha256`
- Local checkouts must match the pinned `release.json`; remote installs download `release.json`, verify its pin, validate paths (no traversal), then fetch and verify every listed file before invoking `python3 -m sethop install-files`
- `install-files` re-verifies every source file against `release.json`, checks package version matches `sethop.__version__`, and fails closed before writing on any mismatch/missing file/unsafe path
- Openhop downloads are verified against pinned hashes; explicit overrides exist for mirrors or custom builds:

| Purpose | Linux/macOS | Windows |
|---|---|---|
| Override openhop hash | `--openhop-sha256 <64-hex>` | `-OpenhopSha256 <64-hex>` |
| Skip openhop hash check | `--allow-unverified-openhop` | `-AllowUnverifiedOpenhop` |

- `SETHOP_RELEASE_BASE` overrides the release base URL for both installers and `sethop update` (or pass `sethop update --base-url URL`)

### Self-Update

`sethop update` flow:

1. Download and schema-validate remote `release.json`; reject non-semver versions
2. Compare semantic versions with the installed manifest (or `__version__` fallback); `--check` prints up-to-date/available, `--force` reinstalls the same version
3. Select update targets for installed components (core package files, dashboard if present, wrappers if present, release copy)
4. Download every target file and verify each SHA-256 against remote `release.json` **before** writing anything
5. `--dry-run` stops here and reports planned replacements
6. Atomically replace files, refresh the POSIX dashboard launcher symlink hash, prune stale package files no longer in the release, write the release copy, update manifest version/upstream/timestamp
7. Any mismatch/network/schema error returns exit code 1 and leaves existing files and manifest version unchanged

Tests use injected fetchers/mock release trees; no live network is required.

---

## Configuration

### Upstream Routing & WARP Modes

> **Note:** Connection/routing modes below are upstream `openhop` / Cloudflare WARP behaviors. `sethop toggle` and `sethop-dash` manage switching between **unlimited** and **account** mode, local proxy checks, and monitoring — they do not configure Tor or custom proxy pools.

#### Only OpenCode (Recommended)
- Only OpenCode traffic goes through WARP
- Browser, games, calls stay on normal connection
- No interruption when openhop switches IP

#### Whole PC
- All traffic goes through WARP
- System-wide VPN-like behavior
- May affect other applications

#### Clean Endpoint
- WARP pinned to unthrottled Cloudflare IP
- Bypasses some network restrictions
- Useful when Cloudflare is slow/blocked

#### Tor
- Routes through Tor network
- openhop downloads Tor automatically
- New circuit per hop
- Slower but more private

#### Custom Proxies
- Your own SOCKS5/HTTP proxy pool
- Round-robin rotation
- Manual configuration required

### Environment Variables

```bash
# Linux / macOS
export HTTP_PROXY=http://127.0.0.1:40000
export HTTPS_PROXY=http://127.0.0.1:40000
export NO_PROXY=127.0.0.1,localhost,::1

# Windows PowerShell
$env:HTTP_PROXY = "http://127.0.0.1:40000"
$env:HTTPS_PROXY = "http://127.0.0.1:40000"
$env:NO_PROXY = "127.0.0.1,localhost,::1"

# Windows CMD
set HTTP_PROXY=http://127.0.0.1:40000
set HTTPS_PROXY=http://127.0.0.1:40000
set NO_PROXY=127.0.0.1,localhost,::1
```

Release/update and test-isolation overrides:

| Variable | Purpose |
|---|---|
| `SETHOP_RELEASE_BASE` | Base URL for `release.json` and release files in installers and `sethop update` (default: repository `raw.githubusercontent.com` main branch) |
| `SETHOP_SHARE_DIR` | Override installed share path lookup used by toggle/uninstall wrappers |
| `SETHOP_ETC_DIR` | Override `/etc` prefix for sudoers/system paths (custom prefixes and test isolation; production uses `/etc`) |

### WARP CLI Commands

```bash
# Check status
warp-cli status

# Connect/Disconnect
warp-cli connect
warp-cli disconnect

# View settings
warp-cli settings

# Set connection type
warp-cli settings
# Then choose from menu
```

### openhop Configuration Files

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux / macOS

```
~/.local/share/opencode-unlimited/config.json
```

Contains:
- Connection type
- Proxy settings
- Edge preferences
- Log paths

#### Windows

```
%LOCALAPPDATA%\openhop\config.json
```

Same as Linux/macOS but in Windows AppData.

---

## Interactive Dashboard

### Overview

The sethop includes an interactive CLI dashboard for real-time monitoring of your openhop installation. It provides a beautiful terminal-based interface to:

- Monitor WARP connection status
- Track rotation statistics
- View service status across all platforms
- Detect quota hits from OpenCode logs
- Execute common commands with keyboard shortcuts

### Starting the Dashboard

**Terminal UI (TUI)** (`sethop-dash` remains available as a backwards-compatible alias):
```bash
# Linux / macOS
sethop                  # or: sethop dash
./dashboard/dashboard-launcher.sh

# Windows
sethop                  # or: sethop dash
dashboard\dashboard.bat
```

**Pixel-Cyber Web Dashboard (detaches in background by default):**
```bash
sethop web --open                 # Start in background & open browser (or reuse live instance)
sethop web status                 # Show PID, state, and URL
sethop web url                    # Print URL only (exit 1 if stopped)
sethop web stop                   # Graceful HTTP shutdown (SIGTERM/taskkill fallback)
sethop web --foreground           # Optional blocking foreground mode
```

State is persisted in `web.json` (`0600` on POSIX) and logs in `web.log` under `state_dir`. Re-running `sethop web` while already running reuses the existing instance and prints its URL. You can also toggle the native guard daemon or stop the server from the browser via the web UI controls.

### Dashboard Features

#### Real-Time Monitoring

The dashboard displays:

- **Platform & Mode:** Shows current platform (Windows/Linux/macOS) and mode (unlimited/account)
- **WARP Status:** Connection status (connected/disconnected/not installed) and egress IP
- **Services:** Status of systemd services (Linux), launchd agents (macOS), or Windows Services
- **Statistics & Usage:** Rotation count, quota hits, UTC reset countdown, and unified AI + routing usage (`[a] Stats` in TUI, **Usage tracking** card in Web Analytics tab with 7d/30d selector, daily token chart, top models, and tokens/hop)
- **Auto-refresh:** Updates every 2 seconds (SSE live push in the web dashboard)

#### Visual Indicators

- `●` **Green** — Connected, active, healthy
- `◐` **Amber** — Connecting, ToS required, warning, account mode
- `○` **Gray** — Disconnected, inactive, not installed
- `✕` **Red** — Failed, error, daemon down

#### Keyboard Controls

| Key | Action |
|---|---|
| `h` | Hop (force new IP) |
| `d` | Doctor (run health check in scrollable viewer) |
| `t` | Toggle mode (unlimited ↔ account, with confirmation) |
| `c` / `s` | Connect / disconnect Cloudflare WARP |
| `f` | Fix proxy (stop `warp-taskbar.service`, set MASQUE, switch to proxy `:40000`, reconnect) |
| `1` / `0` | Start / stop openhop services |
| `l` | Open scrollable Activity & OpenCode logs (`Tab` switches) |
| `o` | View output from the last command |
| `p` | Pause / resume auto-refresh |
| `+` / `-` | Adjust refresh interval (1s–30s) |
| `Tab` / `←→` | Move focus across quick actions (`Enter` runs) |
| `r` | Refresh dashboard manually |
| `?` | Help & environment diagnostics |
| `q` / `Esc` | Close overlay or quit |

### Dashboard Architecture

The dashboard is built with Python and the `blessed` library for cross-platform TUI support:

```
dashboard.py
    ↓
Detect platform (Windows/Linux/macOS)
    ↓
Setup paths (platform-specific)
    ↓
Main loop:
    ├─ Check mode (unlimited/account)
    ├─ Check WARP status
    ├─ Check services
    ├─ Check quota hits
    ├─ Draw dashboard
    └─ Handle keyboard input
```

### Platform-Specific Implementation

#### Windows

- Uses `tasklist` to check openhop.exe process
- WARP status via `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\warp-cli.exe status`
- Services checked via Windows Services
- Logs in `%LOCALAPPDATA%\openhop\logs\`

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux

- Checks lane shim in `~/.local/bin/opencode`
- WARP status via `warp-cli status`
- Services checked via systemd
- Logs in `~/.local/share/opencode/log/opencode.log`

#### macOS

- Similar to Linux (lane shim check)
- WARP status via `warp-cli status`
- Services checked via launchd
- Logs in `~/.local/share/opencode/log/opencode.log`

### Customization

You can customize the dashboard by editing `dashboard.py`:

**Change refresh interval:**
```python
self.refresh_interval = 2  # Change to desired seconds
```

**Add custom statistics:**
```python
def draw_stats(self):
    # Add your custom stats here
    stats += f"\n│ {f'Custom stat: {self.custom_value:<54}'} │"
```

**Add custom key bindings:**
```python
elif key == 'x':
    self.custom_action()
```

### Troubleshooting Dashboard

**Dashboard won't start:**
```bash
# Install blessed library
pip install blessed

# Or use the installer's auto-install
```

**Colors not displaying:**
- Ensure your terminal supports ANSI colors
- Try a different terminal (Windows Terminal, iTerm2, etc.)

**Services showing as unknown:**
- Check that services are actually installed
- Run `opencode-unlimited-doctor` first
- Verify paths in dashboard.py setup_paths()

**Quota hits not detected:**
- Ensure OpenCode is logging to the expected path
- Check that log file exists and is readable
- Verify log parsing logic in check_quota_hits()

---

## Troubleshooting Guide

### Windows

#### "Windows protected your PC" Warning

**Cause:** openhop.exe isn't signed with a paid certificate

**Solution:**
1. Click "More info"
2. Click "Run anyway"
3. Consider adding exception in antivirus

#### openhop Doesn't Open

**Cause 1:** First start is slow (Windows SmartScreen scan)

**Solution:** Wait 1-2 minutes, don't double-click

**Cause 2:** Already running in tray

**Solution:** Click `^` by clock, check for openhop icon

**Cause 3:** Antivirus blocked it

**Solution:**
1. Open Windows Security
2. Virus & threat protection → Protection history
3. Find openhop, allow/restore

**Cause 4:** WebView2 or .NET missing

**Solution:** Install required runtime from error message

#### OpenCode Says "Unable to connect"

**Cause:** openhop background service not running

**Solution:**
1. Open openhop
2. Press "Fix everything"
3. Takes 2-3 seconds

#### WARP Keeps "Connecting…"

**Cause 1:** Network blocking Cloudflare

**Solution:**
1. Open openhop → Advanced → Connection type
2. Select "Clean endpoint"
3. Press "Test"
4. Apply fastest one

**Cause 2:** Very restricted country

**Solution:** Try Tor connection type

### Linux

#### Cannot Route Anything / Port `127.0.0.1:40000` Closed (`warp-taskbar.service` & `WireGuard` Conflict)

**When to use:** OpenCode fails to connect or refuses connections, `sethop-dash` shows `Proxy ✕ :40000 closed (mode=warp · [f] fix)` or `(wireguard · [f] fix)`, or `ss -tlnp | grep 40000` returns nothing.

**Reason:** Two conflicts break WARP proxy mode on Linux:
1. `warp-taskbar.service` (Cloudflare One Client tray GUI) listens for settings broadcasts and immediately overrides `Mode: WarpProxy` back to full-tunnel `Mode: Warp` (~27 ms later), closing port `40000`.
2. Newer `cloudflare-warp` releases only support `WarpProxy` over **`MASQUE`** — if the tunnel protocol is set to `WireGuard`, `warp-svc` rejects proxy startup with `InvalidKey("Proxy mode only supports MASQUE")`.

**Commands:** Press **`f`** (or click **`[f] Fix proxy`**) inside `sethop-dash`, or run:
```bash
systemctl --user disable --now warp-taskbar.service
warp-cli --accept-tos tunnel protocol set MASQUE
warp-cli --accept-tos mode proxy
warp-cli --accept-tos proxy port 40000
warp-cli --accept-tos connect
```
*(If you switch permanently to `account` mode and want the tray GUI back later: `systemctl --user enable --now warp-taskbar.service`.)*

#### Verify Proxy `:40000` & Cloudflare WARP Egress

**When to use:** After fixing proxy mode, after forcing an IP hop, or whenever you want to confirm OpenCode traffic is actually routing through WARP on `127.0.0.1:40000`.

**Reason:** Independently checks all four layers: daemon connection state, persisted `WarpProxy` + `MASQUE` settings, open TCP listener on `:40000`, and real Cloudflare `warp=on` egress reaching `opencode.ai`.

**Commands:**
```bash
warp-cli --accept-tos status
warp-cli --accept-tos settings | grep -iE "Mode:|WARP tunnel protocol"
ss -tlnp | grep 40000
curl -fsS --max-time 8 --proxy http://127.0.0.1:40000 https://1.1.1.1/cdn-cgi/trace
curl -fsS --max-time 8 -I --proxy http://127.0.0.1:40000 https://opencode.ai | head -n 5
```

#### Sudoers Error (`sudo: a password is required` in `doctor` or `zen-guard`)

**When to use:** `opencode-unlimited-doctor` falsely reports `✗ warp not connected` or `kill-switch gone`, or `journalctl --user -u opencode-unlimited-guard` logs `a password is required` on `warp-cli` or `systemctl`.

**Reason:** `doctor.sh` exclusively calls `sudo -n /usr/bin/warp-cli` and `sudo -n /usr/sbin/iptables -nL OUC_LEAKGUARD`, and `zen-guard.sh` uses `sudo -n` fallbacks for keeper restarts and WARP registration. If `/etc/sudoers.d/opencode-unlimited` only whitelists `systemctl`, those non-interactive calls fail silently.

**Commands:**
```bash
sethop sudoers --write          # regenerate & install the narrow allow-list
# or from a repo checkout:
python3 -m sethop sudoers --write
sudo visudo -cf /etc/sudoers.d/opencode-unlimited
systemctl --user restart opencode-unlimited-guard.service
opencode-unlimited-doctor
```

The generated file is headed `# Managed by sethop 1.9.1` and contains only exact `systemctl`, `warp-cli`, `iptables`, and `ip6tables` commands — no `warp-cli *` wildcard. Its hash is recorded in the install manifest so uninstall can verify ownership; foreign sudoers files are left untouched. `sethop sudoers` (without `--write`) prints the rule to stdout, and `--dry-run` previews installation without writing.

#### Rate Limits Persist / All Cloudflare `/64` Blocks Used Up

**When to use:** `sethop-dash` shows many burnt blocks (e.g., `Rotations 25 (23 burnt)`) and new hops immediately hit the free usage limit again.

**Reason:** `zen-guard` tracks exhausted IPv6 `/64` blocks in `~/.local/share/opencode-unlimited/guard/state.json` until OpenCode's daily reset (~`01:05 UTC`). After heavy daily usage, Cloudflare may hand back previously used blocks until the reset.

**Commands:**
```bash
# Force a fresh IP rotation now
opencode-unlimited-hop

# Inspect recent guard rotation logs
tail -n 30 ~/.local/share/opencode-unlimited/guard/guard.log

# Or temporarily switch to direct account mode (and back later)
~/.local/share/sethop/toggle.sh account
~/.local/share/sethop/toggle.sh unlimited
```

#### WARP CLI Terms of Service Prompt

**When to use:** `warp-cli status` hangs or prints `Accept Terms of Service and Privacy Policy? [y/N]`, or `sethop-dash` shows `◐ ToS required`.

**Reason:** Cloudflare tracks CLI ToS acceptance separately from the GUI client, so plain `warp-cli` invocations block waiting for confirmation.

**Commands:**
```bash
warp-cli --accept-tos status
```

#### WARP Keeps Disconnecting/Reconnecting

**When to use:** WARP flaps repeatedly even when you are not hitting quota limits.

**Reason:** Brief disconnects are normal while `zen-guard` rotates IPs after a limit hit; continuous flapping usually means `zen-guard` is reacting to stale log entries or fighting `warp-taskbar.service`.

**Commands:**
```bash
opencode service restart
```

#### Services Not Running

**When to use:** `sethop-dash` shows `guard` or `keeper` as `inactive` / `failed`, or installation did not finish starting services.

**Reason:** One or both systemd units stopped, failed, or were never restarted after setup changes.

**Commands:**
```bash
sudo systemctl restart opencode-unlimited-keeper.service
systemctl --user restart opencode-unlimited-guard.service
```

### macOS

#### Homebrew Not Found

**Cause:** Homebrew not installed

**Solution:**
```bash
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

#### launchd Agents Not Running

**Cause:** Agents not loaded or failed to start

**Solution:**
```bash
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/opencode-unlimited.plist
launchctl list | grep opencode
```

#### WARP Not in PATH

**Cause:** Homebrew not in PATH

**Solution:**
```bash
# Add to ~/.zshrc or ~/.bash_profile
eval "$(/opt/homebrew/bin/brew shellenv)"
```

---

## Development

### Project Structure

```
sethop/
├── installers/         # Entry points / thin wrappers
│   ├── install.sh      # Linux/macOS verified installer
│   ├── install.ps1     # Windows verified installer
│   ├── toggle.sh       # Linux/macOS toggle wrapper -> python3 -m sethop toggle
│   ├── toggle.ps1      # Windows toggle wrapper
│   ├── uninstall.sh    # Linux/macOS uninstaller wrapper
│   └── uninstall.ps1   # Windows uninstaller wrapper
├── sethop/             # Shared Python core & CLI (stdlib only)
│   ├── __init__.py     # Version + upstream pins
│   ├── __main__.py     # python3 -m sethop entry point
│   ├── cli.py          # Subcommands and argument parser
│   ├── core.py         # Shim, narrowed sudoers, launchd, mode detection
│   ├── router.py       # Native fast hop, burnt /64 pool, opencode.ai probe, auto-resume & guard
│   ├── usage.py        # Read-only opencode.db + routing usage & efficiency tracker
│   ├── heal.py         # Default-on safe self-healing (masque_drift) & verified hop retries
│   ├── metrics.py      # Prometheus exporter (incl. usage gauges) & /metrics server
│   ├── web_server.py   # Authenticated loopback web dashboard + daemon lifecycle
│   ├── web/            # Offline pixel-cyber UI (index.html, style.css, app.js)
│   ├── install.py      # Verified install, manifest write, update
│   ├── integrity.py    # SHA-256 verification, release schema validation
│   ├── manifest.py     # Install manifest helpers
│   ├── paths.py        # Cross-platform path resolution
│   ├── uninstall.py    # Manifest-driven uninstall/rollback
│   └── util.py         # Atomic writes, version compare, runners
├── scripts/
│   └── generate_release.py  # Writes release.json + installer pins; --check mode
├── release.json        # Versioned file hashes + upstream pins
├── dashboard/          # Interactive dashboard
│   ├── dashboard.py    # Python TUI dashboard (installed via release manifest)
│   ├── dashboard-launcher.sh  # Linux/macOS launcher
│   └── dashboard.bat   # Windows launcher
├── tests/              # Isolated unittest/pytest suite (temp HOME, mocks)
│   ├── support.py      # Paths fixture, fake release tree, mock runners/fetchers
│   ├── test_core.py
│   ├── test_router.py
│   ├── test_usage.py
│   ├── test_web.py
│   ├── test_install.py
│   ├── test_uninstall.py
│   ├── test_cli.py
│   ├── test_integrity.py
│   ├── test_manifest.py
│   └── test_scripts.py
├── .github/workflows/ci.yml  # CI: Python 3.9/3.12, compile, pins, pytest, syntax
├── docs/               # Documentation
│   ├── README.md       # User documentation
│   ├── DOCUMENTATION.md # Technical documentation
│   └── LICENSE         # MIT license
└── README.md
```

### Adding New Platforms

To add support for a new platform:

1. Add path/platform branches in `sethop/paths.py` (keep paths overridable for tests)
2. Create an installer entry point that stages/verifies the release tree and delegates installation to `python -m sethop install-files`
3. Implement platform-specific behavior in `sethop/core.py` / `install.py` / `uninstall.py`
4. Add thin toggle/uninstall wrappers delegating to the shared CLI
5. Update README.md and docs with platform-specific instructions
6. Add isolated tests using temp directories and mocked runners; never live services
7. Run `python3 scripts/generate_release.py` to refresh `release.json` and installer pins

### Adding New Features

1. Implement logic in the shared `sethop` package (not duplicated in shell scripts)
2. Add CLI/API tests under `tests/` with temp HOME/fixtures/mocks
3. Update docs and help text
4. Update `sethop/__init__.py` version and any upstream pins if needed
5. Run `python3 scripts/generate_release.py`, then all verification commands below

### Code Style

**Python:**
- Standard library only for runtime (`sethop`, installers helpers, generators)
- Type hints with `from __future__ import annotations`
- Atomic writes/symlinks via `sethop/util.py`; no shell interpolation of untrusted paths
- Tests isolate `HOME`, `XDG_STATE_HOME`, `LOCALAPPDATA`, and `SETHOP_ETC_DIR` in temp dirs

**Bash:**
- `set -euo pipefail` at the top
- Delegate logic to `python3 -m sethop`; use functions for reusable code
- Color output with ANSI codes; respect `NO_COLOR`

**PowerShell:**
- `ErrorActionPreference = "Stop"`
- Delegate logic to `python -m sethop` (use `py -3` prefix when needed)
- Use functions for reusable code; `Write-Host -ForegroundColor`

### Testing

Automated tests require only Python 3.9+, bash, and pytest (PowerShell parse checks run when `pwsh` is available):

```bash
python -m compileall -q sethop scripts tests
python scripts/generate_release.py --check
bash -n installers/*.sh
python -m pytest -q
```

The suite uses only temporary directories, fake release trees, mocked command runners, and injected URL fetchers. It never touches live `~/.local`, `/etc`, systemd services, running WARP/openhop processes, or requires network/GPU access. CI (`.github/workflows/ci.yml`) runs these checks on Python 3.9 and 3.12 plus a PowerShell syntax parse job.

**Manual Testing Checklist:**

- [ ] Fresh install on Windows 10
- [ ] Fresh install on Windows 11
- [ ] Fresh install on Ubuntu 22.04
- [ ] Fresh install on Debian 12
- [ ] Fresh install on Fedora 38
- [ ] Fresh install on Arch Linux
- [ ] Fresh install on macOS 13 (Ventura)
- [ ] Fresh install on macOS 14 (Sonoma)
- [ ] Mode switch unlimited → account
- [ ] Mode switch account → unlimited
- [ ] Reinstall on top of existing
- [ ] `sethop update --check` / `--dry-run` / update
- [ ] `sethop uninstall --dry-run` then full uninstall on all platforms
- [ ] Tampered backup/sudoers mismatch aborts cleanly

---

## Security Considerations

### What openhop Changes

From openhop's SECURITY.md:

- **WARP settings:** Changes mode and protocol
- **OpenCode proxy:** Points to openhop's local proxy
- **Background helpers:** Two processes (keeper + guard)
- **OpenCode database:** Clears free-limit lock only
- **OpenCode app.asar:** Patches limit banner (with backup)
- **Auto-update:** Checks openhop.cfd for updates

### What This Wrapper Changes

- **Installs WARP:** Via official package manager or installer
- **Downloads verified openhop:** From official openhop.cfd with pinned SHA-256; sethop release files verified against pinned `release.json`
- **Configures narrowed sudoers:** Exact allow-list (no wildcard args) validated with `visudo -cf`, recorded by hash in the install manifest; removed only if sethop/upstream-owned
- **Creates services:** systemd/launchd/Windows services
- **Modifies PATH:** Adds `~/.local/bin` (Linux/macOS) or user PATH entry (Windows)
- **Records an install manifest:** Files, hashes, backups, created dirs, extracted dirs, sudoers path/hash under `~/.local/state/sethop` (`%LOCALAPPDATA%\sethop` on Windows)

### Security Best Practices

1. **Verify Downloads**
   - Installers pin `release.json` SHA-256 and verify every staged file before execution
   - openhop source/exe hashes are pinned; only use `--openhop-sha256` / `-OpenhopSha256` or the unverified overrides if you trust the source/mirror
   - Run `sethop verify` after install/update to confirm installed files match the manifest

2. **Review Code**
   - openhop and sethop are open source
   - Review both source trees before running

3. **Run as Non-Root**
   - Linux/macOS installer checks for root
   - Only runs sudo for specific, allow-listed commands
   - In non-interactive shells, `sethop uninstall` requires explicit `--yes`

4. **Use Account Mode**
   - If you have a paid account, use account mode
   - No routing needed

5. **Monitor Network**
   - Check egress IP: `curl --proxy http://127.0.0.1:40000 https://api.ipify.org`
   - Should be Cloudflare IP range

6. **Keep Updated**
   - openhop auto-updates
   - Update this wrapper with `sethop update` (hashes verified before atomic replacement)

### Known Risks

- **WARP Trust:** You're trusting Cloudflare with your traffic
- **openhop Trust:** You're trusting openhop with OpenCode traffic
- **Sudoers:** Passwordless sudo is still powerful, but narrowed to exact allow-listed `systemctl`, `warp-cli`, `iptables`, and `ip6tables` commands (no wildcard arguments)
- **Backup Integrity:** Uninstall refuses to restore a modified `opencode` backup; keep the manifest backup intact until you intend to uninstall
- **System Changes:** Modifies system services and configuration

---

## Contributing

### How to Contribute

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test on all platforms
5. Update documentation
6. Submit a pull request

### Contribution Guidelines

- **Code:** Follow existing code style
- **Documentation:** Update README.md and DOCUMENTATION.md
- **Testing:** Test on at least 2 platforms
- **Commits:** Use clear commit messages
- **License:** MIT license applies to contributions

### Reporting Issues

When reporting issues, include:

- Platform (Windows/Linux/macOS + version)
- openhop version
- Steps to reproduce
- Expected behavior
- Actual behavior
- Error messages/logs

### Feature Requests

When requesting features:

- Describe the use case
- Explain why it's needed
- Suggest implementation approach
- Consider platform differences

---

## Appendix

### Useful Commands

#### sethop Routing, Usage & Web Commands (All Platforms)

```bash
sethop hop                                  # Native fast hop + opencode.ai check + auto-resume
sethop hop --no-resume --json               # JSON output without sending 'continue'
sethop guard start                          # Start fast 1.5s native Python guard daemon
sethop guard status                         # Check native guard PID
sethop guard stop                           # Stop native guard daemon
sethop usage --days 7                       # Unified AI (opencode.db) + routing usage
sethop usage --json                         # Machine-readable usage JSON
sethop web --open                           # Start/reuse background web dashboard & open URL
sethop web status                           # Show web daemon PID & URL
sethop web url                              # Print bare web URL if running
sethop web stop                             # Stop background web dashboard
sethop dash --json                          # Single JSON snapshot (sethop-dash alias also works)
sethop watch 5                              # Stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100        # Serve Prometheus /metrics & /healthz
```

#### Linux

```bash
# Check WARP status
warp-cli status

# Check services
systemctl --user status opencode-unlimited-guard.service
sudo systemctl status opencode-unlimited-keeper.service

# Check egress
curl --proxy http://127.0.0.1:40000 https://api.ipify.org

# View logs
journalctl --user -u opencode-unlimited-guard.service -f
sudo journalctl -u opencode-unlimited-keeper.service -f

# OpenCode logs
tail -f ~/.local/share/opencode/log/opencode.log
```

#### macOS

```bash
# Check WARP status
warp-cli status

# Check launchd agents
launchctl list | grep opencode

# Check egress
curl --proxy http://127.0.0.1:40000 https://api.ipify.org

# View logs
log stream --predicate 'process == "opencode"' --level debug
```

#### Windows

```powershell
# Check WARP status
& "$env:LOCALAPPDATA\Cloudflare\Cloudflare WARP\warp-cli.exe" status

# Check processes
Get-Process | Where-Object {$_.Name -like "*opencode*"}

# Check egress
Invoke-WebRequest -Uri "https://api.ipify.org" -Proxy "http://127.0.0.1:40000"

# View logs
Get-Content "$env:LOCALAPPDATA\openhop\logs\*.log" -Tail 50 -Wait
```

### File Locations Summary

| File | Windows | Linux | macOS |
|---|---|---|---|
| openhop | `%LOCALAPPDATA%\sethop\openhop.exe` | `~/.local/share/opencode-unlimited/` | `~/.local/share/opencode-unlimited/` |
| sethop core | `%LOCALAPPDATA%\sethop\sethop\` | `~/.local/share/sethop/sethop/` | `~/.local/share/sethop/sethop/` |
| CLI launcher | `%LOCALAPPDATA%\sethop\sethop.cmd` | `~/.local/bin/sethop` | `~/.local/bin/sethop` |
| Dashboard | `%LOCALAPPDATA%\sethop\dashboard.py` | `~/.local/share/sethop/dashboard.py` | `~/.local/share/sethop/dashboard.py` |
| Web UI assets | `%LOCALAPPDATA%\sethop\sethop\web\` | `~/.local/share/sethop/sethop/web/` | `~/.local/share/sethop/sethop/web/` |
| Toggle / uninstall scripts | `%LOCALAPPDATA%\sethop\{toggle,uninstall}.ps1` | `~/.local/share/sethop/{toggle,uninstall}.sh` | `~/.local/share/sethop/{toggle,uninstall}.sh` |
| Release metadata copy | `%LOCALAPPDATA%\sethop\release.json` | `~/.local/share/sethop/release.json` | `~/.local/share/sethop/release.json` |
| sethop config | `%APPDATA%\sethop\config.toml` | `~/.config/sethop/config.toml` | `~/.config/sethop/config.toml` |
| sethop history / state / lock | `%LOCALAPPDATA%\sethop\{history.jsonl,state.json,writer.lock}` | `~/.local/state/sethop/{history.jsonl,state.json,writer.lock}` | `~/.local/state/sethop/{history.jsonl,state.json,writer.lock}` |
| sethop web & guard state | `%LOCALAPPDATA%\sethop\{web.json,web.token,web.log,guard.json}` | `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}` | `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}` |
| OpenCode DB (read-only) | `%LOCALAPPDATA%\opencode\opencode.db` | `~/.local/share/opencode/opencode.db` | `~/.local/share/opencode/opencode.db` |
| Install manifest | `%LOCALAPPDATA%\sethop\install-manifest.json` | `~/.local/state/sethop/install-manifest.json` | `~/.local/state/sethop/install-manifest.json` |
| Installer log | — | `~/.local/state/sethop/install.log` | `~/.local/state/sethop/install.log` |
| Legacy dashboard state | `%LOCALAPPDATA%\sethop\dashboard-state.json` | `~/.local/state/sethop-dash/state.json` | `~/.local/state/sethop-dash/state.json` |
| Sudoers (narrow allow-list) | — | `/etc/sudoers.d/opencode-unlimited` | — |
| WARP | `%LOCALAPPDATA%\Cloudflare\Cloudflare WARP\` | `/usr/bin/warp-cli` | `/usr/local/bin/warp-cli` |
| Lane shim | N/A (openhop.exe handles it) | `~/.local/bin/opencode` | `~/.local/bin/opencode` |
| Config | `%LOCALAPPDATA%\openhop\config.json` | `~/.local/share/opencode-unlimited/config.json` | `~/.local/share/opencode-unlimited/config.json` |
| Logs | `%LOCALAPPDATA%\openhop\logs\` | `~/.local/share/opencode-unlimited/logs/` | `~/.local/share/opencode-unlimited/logs/` |
| Services | Windows Services | systemd | launchd |

### Advanced Features Reference (v1.1.0 – v1.9.1)

#### State & Configuration Paths

- **sethop config**: `~/.config/sethop/config.toml` (`XDG_CONFIG_HOME` aware; Windows `%APPDATA%\sethop\config.toml`; override with `SETHOP_CONFIG` or `--config`).
- **sethop history**: `~/.local/state/sethop/history.jsonl` (size-rotated append-only JSONL; Windows `%LOCALAPPDATA%\sethop\history.jsonl`).
- **sethop collector state & lock**: `~/.local/state/sethop/state.json`, `~/.local/state/sethop/writer.lock`.
- **sethop installer log**: `~/.local/state/sethop/install.log`.
- **Upstream openhop data & guard state**: `~/.local/share/opencode-unlimited/` (distinct from sethop assets under `~/.local/share/sethop/`).

#### Configuration & Profiles

Sections supported in `config.toml`: `[ui]`, `[keys]`, `[collector]`, `[history]`, `[quota]`, `[heal]`, `[router]`, `[proxy]`, `[pool]`, `[notifications]`, `[diagnostics]`, `[updates]`, and named `[profiles.<name>]`.
Precedence: **CLI flags > environment variables > selected profile > config file > defaults**.

```toml
[router]
backend = "warp"           # "warp" | "proxy" | "pool"
proxy_url = ""             # explicit single proxy URL when backend = "proxy"
rootless = false           # auto-true for proxy or pool without WARP
native_hop = true          # Use native Python hop engine instead of shell script
verify_opencode = true     # Verify HTTPS reachability to opencode.ai via proxy
auto_resume = true         # Clear drafts.sqlite and resume stuck OpenCode chats
connect_timeout = 18.0     # Fast 0.5s readiness polling timeout (seconds)
poll_interval = 1.5        # Native guard log polling interval (seconds)
cooldown_seconds = 45      # Normal gap between guard-triggered hops
hunt_gap_seconds = 5       # Gap while hunting for an unburnt /64 prefix

[proxy]
enabled = false            # Local stdlib CONNECT failover proxy on listen_host:listen_port
listen_host = "127.0.0.1"
listen_port = 41987
reverse_port = 0           # >0 enables loopback HTTP reverse-proxy for inline 429/403 retry
reverse_upstream = "https://opencode.ai"
retry_statuses = [429, 403]
max_retries = 2
max_body_bytes = 10485760

[pool]
strategy = "priority"      # "priority" | "round_robin" | "least_latency"
health_interval = 30.0
include_warp = true
endpoints = ["warp"]       # ordered names matching [pool.nodes.<name>]

# [pool.nodes.proxy1]
# url = "socks5h://user:pass@127.0.0.1:1080"
# weight = 1
```

#### Rootless Mode, Pluggable Pool & Local Proxy

- **Install without `sudo`, WARP, or `openhop.cfd`:**
  - Linux/macOS: `./installers/install.sh --rootless --proxy http://127.0.0.1:1080`
  - Windows: `.\installers\install.ps1 -Rootless -Proxy http://127.0.0.1:1080`
  - Legacy upstream archives remain available via `--legacy-openhop` / `-LegacyOpenhop`.
- **Commands:** `sethop proxy {start,stop,status} [--foreground] [--json]`, `sethop pool {list,test,switch,burn} [--name NAME] [--ip IP] [--json]`, `sethop hop --backend NAME`.
- **TLS note:** Forward `CONNECT` (`:41987`) is an opaque end-to-end TLS tunnel (zero MITM) and provides connection-level failover only. Inline HTTP `429`/`403` transparent retry requires configuring a provider `baseURL` to the optional loopback HTTP reverse-proxy (`reverse_port > 0`).

#### Cross-Platform Error Handling

- **`sethop/errors.py`:** Unified `SethopError` hierarchy with `translate_os_error()` (POSIX `errno` and Windows `winerror` codes) and `is_client_disconnect()`.
- **CLI:** `--json` emits `{"ok": false, "code": "...", "error": "...", "hint": "..."}`; human mode prints safe ASCII-fallback glyphs on legacy Windows codepages (`cp1252`). `KeyboardInterrupt` exits `130`; `BrokenPipeError` exits `0`. Set `SETHOP_DEBUG=1` to print unexpected tracebacks.
- **Web & Metrics:** Backend enforces `64 KiB` POST body cap (`413`), strict `Content-Length`/JSON object validation (`400`), silent client-disconnect handling, and secret-free `500` envelopes. Frontend (`sethop/web/app.js`) uses `apiFetch()` with `12s` timeout, `401` handling, SSE disconnect warnings, and global `error`/`unhandledrejection` handlers.
- **Collector:** Each probe future is isolated via `_safe_future()`, surfacing transient failures under additive `collector.probe_errors` without crashing `refresh()`.

Prometheus `/metrics` also exposes additive backend/pool gauges: `sethop_backend_info{backend="...",rootless="0|1",shim="..."}`, `sethop_pool_endpoints_healthy`, and `sethop_pool_endpoints_total`.

```bash
sethop config validate
sethop config show --effective --profile work
```

#### Headless Observability, Web Dashboard & Local Agent

```bash
sethop web --open                      # background pixel-cyber web UI (127.0.0.1:9190)
sethop web status                      # check PID & URL
sethop web stop                        # graceful stop (SIGTERM/taskkill fallback)
sethop web --bind 127.0.0.1:9195       # alternate bind address (detaches by default)
sethop web --foreground                # optional blocking foreground mode
sethop dash --json                     # single JSON snapshot
sethop watch 5                         # stream JSONL snapshots every 5s
sethop metrics --bind 127.0.0.1:9100   # serves /metrics (incl. sethop_usage_*) and /healthz
sethop agent                           # explicit local IPC agent (0600 socket / token TCP)
sethop dash --attach                   # attach TUI to running agent (falls back if absent)
```

*(Note: `sethop-dash` remains installed as a backwards-compatible alias for `sethop dash`.)*

The web dashboard (`sethop/web_server.py` + `sethop/web/`) uses only the Python standard library and offline vanilla HTML/CSS/JS, binds strictly to loopback by default, enforces a per-session random auth token (`HttpOnly; SameSite=Strict` cookie) + `Origin` CSRF check on `POST` (including `/api/action/shutdown` and native guard start/stop toggles), exposes only `GET /api/health` unauthenticated, and provides full parity with the `sethop` TUI across Linux, macOS, and Windows.

Prometheus `/metrics` also exposes unified usage gauges: `sethop_usage_tokens_total{type="..."}`, `sethop_usage_sessions_total`, `sethop_usage_messages_total`, `sethop_usage_cost_usd`, and `sethop_usage_unique_egress_ips`.

#### History, Diagnostics & Redacted Report

```bash
sethop history --limit 50 --json
sethop stats --json
sethop diagnostics --json
sethop diagnostics --apply-endpoint <ip:port>  # foreground CLI only; interactive sudo on POSIX, direct on Windows
sethop report --output sethop-report.zip --redact-ips partial
```

- **Firewall check parity:** Linux inspects `OUC_LEAKGUARD` via exact allow-listed `iptables`/`ip6tables -nL` calls **only** in full TUN `warp` mode (skipped in `WarpProxy` / VPS mode to match upstream `warp-keeper.sh`), falling back to non-privileged `systemctl is-active` and `nft list tables` when missing; macOS runs read-only `pfctl -s info`; Windows runs read-only `netsh advfirewall show allprofiles state`.
- **Endpoint benchmark:** Probes TCP `:443` RTT on default UDP `:2408` candidate IPs cross-platform and outputs a copyable manual command (never auto-applied).
- **Masked password popup (Linux & macOS):** TUI and web actions always try `sudo -n` first and open a masked modal sending input once via `stdin` to `sudo -S -p "" -v` only when sudo requests a password.

#### Safety Defaults

- Safe self-healing (`[heal].enabled = true` by default) runs **strictly in `unlimited` mode only** — it is always suppressed in `account` / `uninstalled` modes, while paused, or during manual actions, and protects against loops with cooldowns, exponential backoff, hourly caps, and a circuit breaker. It detects proxy drops, service failures, WARP flapping, and `masque_drift` (stopping `warp-taskbar.service` on Linux before restoring `MASQUE` + proxy mode).
- Notifications (`[notifications].enabled`) remain **disabled by default**.
- Passwordless sudoers contains **exact allow-list entries only** (never wildcards and never `warp-cli tunnel endpoint set`).
- Webhook secrets are read exclusively from environment variables named in config and are redacted from reports, errors, and history.
- Package-manager installs (Homebrew, Scoop, winget, AUR, pipx) own only the CLI/TUI package files; `sethop update` refuses self-replacement in package-owned mode.

### Support

- **openhop Official:** https://openhop.cfd
- **OpenCode:** https://opencode.ai
- **Cloudflare WARP:** https://one.one.one.one/

---

*Last updated: December 2026 (sethop v1.9.1)*
