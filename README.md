<div align="center">

# sethop

**Cross-platform installer, mode switcher, and interactive terminal dashboard for [openhop](https://openhop.cfd).**

<p>
  <a href="#quick-start"><img alt="Platforms" src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
  <a href="#interactive-dashboard"><img alt="Dashboard" src="https://img.shields.io/badge/dashboard-TUI%20%C2%B7%20Mouse%20%2B%20Keys-19191b?style=flat-square&labelColor=0f0f10&color=5fd787" /></a>
  <a href="#quick-start"><img alt="Stack" src="https://img.shields.io/badge/stack-Python%203%20%C2%B7%20Bash%20%C2%B7%20PowerShell-19191b?style=flat-square&labelColor=0f0f10&color=7497b8" /></a>
  <a href="https://one.one.one.one/"><img alt="Tunnel" src="https://img.shields.io/badge/tunnel-Cloudflare%20WARP-19191b?style=flat-square&labelColor=0f0f10&color=ffaf5f" /></a>
  <a href="docs/LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-19191b?style=flat-square&labelColor=0f0f10&color=949494" /></a>
  <a href="https://github.com/d43m0n1z3r/sethop"><img alt="GitHub" src="https://img.shields.io/badge/github-d43m0n1z3r%2Fsethop-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
  <a href="https://openhop.cfd"><img alt="Upstream" src="https://img.shields.io/badge/upstream-openhop.cfd-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#interactive-dashboard">Dashboard</a> ·
  <a href="#mode-switching">Modes</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#project-structure">Structure</a> ·
  <a href="docs/DOCUMENTATION.md">Docs</a>
</p>

</div>

---

```text
sethop  ● unlimited  ·  linux                                          next 2s  17:35:50
────────────────────────────────────────────────────────────────────────────────────────

╭─ WARP link ────────────────── 203ms ╮  ╭─ Services ────────────────────────── 3/3 up ╮
│ Status   ● Connected                │  │ guard      ● Active   running               │
│ Detail   SIN · warp=on · via :40000 │  │ keeper     ● Active   running               │
│ Egress   198.51.100.42  163ms       │  │ warp-svc   ● Active   running               │
│ Uptime   01:14:22                   │  │                                             │
│ Proxy    ● :40000 listening         │  │ Mode       ● unlimited  lane shim           │
╰─────────────────────────────────────╯  ╰─────────────────────────────────────────────╯

╭─ Telemetry ──────────────────────────────────────────────────────────────────────────╮
│ Rotations 4                   Quota hits 12                 Last hop 17:34:41        │
│ Log        ~/.local/share/opencode/log/opencode.log                                  │
│ Last quota 17:34:31  AI.Error: Free usage limit reached. Free models work in…        │
╰──────────────────────────────────────────────────────────────────────────────────────╯

╭─ Activity ────────────────────────────────────────────────────────────────── [l] all ╮
│ 17:34:41  ok     Hop completed in 9.4s                                               │
│ 17:34:31  warn   Quota hit detected: AI.Error: Free usage limit reached              │
│ 17:33:12  info   Dashboard ready (linux)                                             │
╰──────────────────────────────────────────────────────────────────────────────────────╯

[h] Hop  [d] Doctor  [t] Toggle  [c] Connect  [s] Disconnect  [1] Start svc  [0] Stop svc
[r] Refresh  [l] Logs  [?] Help
────────────────────────────────────────────────────────────────────────────────────────
Click or Tab/←→ · Scroll lists · [o] output · [p] pause · [q] quit
```

---

## Highlights

| Area | What it does |
| --- | --- |
| **Automated Installers** | Detects `apt` (dynamic distro codename), `dnf`, `pacman`, `zypper`, Homebrew on macOS, and silent 64-bit MSI on Windows |
| **Interactive TUI** | Responsive terminal dashboard with SGR mouse clicks, scroll wheel, keyboard navigation, and zero-flicker rendering |
| **Live Telemetry** | Real WARP status with Cloudflare trace fallback (`:40000`), egress latency, session uptime, and `systemd` / `launchd` / Windows service monitoring |
| **Logfmt Quota Parsing** | Pure-Python tail scanner that parses OpenCode logfmt timestamps and messages into local time without external `tail` |
| **Safe Mode Switching** | Toggle between `unlimited` and `account` modes, verify lane shims before modifying binaries, and validate narrowed, wildcard-free sudoers rules with `visudo -cf` |
| **Verified Self-Update** | `sethop update` fetches the pinned `release.json`, verifies every file's SHA-256 before writing, and replaces files atomically |
| **Reversible Uninstall** | Manifest-driven removal, SHA-256-verified restore of the original `opencode`, and ownership-checked sudoers cleanup |
| **Diagnostics Built In** | Non-blocking `doctor`, `hop`, and service actions with captured scrollable output and live environment path checks |

---

## Quick Start

### Linux & macOS

From a local checkout:

```bash
./installers/install.sh
```

Or install without routing (for paid OpenCode accounts):

```bash
./installers/install.sh --account
```

Remote one-liner:

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash
```

Account mode (no routing):

```bash
curl -fsSL https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.sh | bash -s -- --account
```

### Windows (Administrator PowerShell)

```powershell
curl.exe -fsSLo install.ps1 https://raw.githubusercontent.com/d43m0n1z3r/sethop/main/installers/install.ps1
powershell -ExecutionPolicy Bypass -File install.ps1
```

Or from a local checkout:

```powershell
powershell -ExecutionPolicy Bypass -File installers\install.ps1
```

Or install without routing:

```powershell
powershell -ExecutionPolicy Bypass -File installers\install.ps1 -Account
```

<details>
<summary><strong>Installer flags &amp; options</strong></summary>

| Platform | Flag | Description |
| --- | --- | --- |
| Linux / macOS | `--account` | Install dashboard without WARP or routing (paid accounts) |
| Linux / macOS | `--no-warp` | Skip WARP and lane shim setup |
| Linux / macOS | `--skip-dashboard` | Skip installing `sethop-dash` |
| Linux / macOS | `--openhop-sha256 H` | Override the pinned openhop source archive SHA-256 |
| Linux / macOS | `--allow-unverified-openhop` | Explicitly skip openhop archive hash verification (not recommended) |
| Linux / macOS | `-h`, `--help` | Show usage and exit |
| Windows | `-Account` | Install dashboard without WARP or routing |
| Windows | `-NoWarp` | Skip WARP and openhop download |
| Windows | `-SkipDashboard` | Skip creating `sethop-dash.cmd` and copying `dashboard.py` |
| Windows | `-OpenhopSha256 H` | Override the pinned `openhop.exe` SHA-256 |
| Windows | `-AllowUnverifiedOpenhop` | Explicitly skip `openhop.exe` hash verification (not recommended) |

> **Integrity:** Both installers pin the SHA-256 of `release.json` and verify every staged sethop file against it before installing. The openhop source archive (Linux/macOS) and `openhop.exe` (Windows) are also pinned. A mismatch aborts before any files are written; the override flags above are the only way to opt out for third-party mirrors or local builds.

> **Note:** On Linux, interactive dashboard mode requires Python's `blessed` package (`sudo apt install -y python3-blessed` or `python3 -m pip install blessed`). Snapshot mode (`--once`) works without it.

</details>

---

## Interactive Dashboard

Launch from anywhere after installation:

```bash
sethop-dash
```

Or directly from a repository checkout:

```bash
# Linux / macOS
./dashboard/dashboard-launcher.sh

# Windows
dashboard\dashboard.bat
```

### CLI Flags

| Flag | Description |
| --- | --- |
| `--once` | Print a single non-interactive status snapshot and exit |
| `--refresh SEC` | Set auto-refresh interval (`1`–`30` seconds, default `2`) |
| `--no-color` | Disable ANSI colors (also respects `NO_COLOR`) |

### Controls

| Input | Action |
| --- | --- |
| `h` / click **Hop** | Force a fresh IP / identity (`rotation_count` increments only on success) |
| `d` / click **Doctor** | Run health check and inspect full output in a scrollable viewer |
| `t` / click **Toggle** | Switch between `unlimited` and `account` mode (inline confirmation) |
| `c` / `s` | Connect / disconnect Cloudflare WARP |
| `f` / click **Fix proxy** | Stop `warp-taskbar`, set MASQUE protocol, switch WARP to proxy `:40000`, and reconnect |
| `1` / `0` | Start / stop openhop background services (non-interactive `sudo -n` on Linux) |
| `l` / click **Activity** or **Telemetry** | Open scrollable **Logs** view (`Activity` and `OpenCode log` tabs) |
| `o` | View output from the last command |
| `p` / click refresh timer | Pause / resume auto-refresh |
| `+` / `-` | Adjust refresh interval (`1s`–`30s`) |
| `r` | Trigger immediate refresh and egress IP re-check |
| `Tab` / `←` `→` + `Enter` | Move focus across action bar buttons and run |
| **Scroll wheel** | Scroll Activity feed on main view, or active list in Logs / Output / Help |
| **Right-click** / `Esc` / `q` | Close overlay, cancel confirmation, or quit cleanly |
| `?` | Open **Help & diagnostics** view with live resolved binary/log paths |

### Status Indicators

| Indicator | Meaning |
| --- | --- |
| `●` green | Connected, active, healthy |
| `◐` amber | Connecting, ToS prompt fallback, account mode, warning |
| `○` gray | Disconnected, inactive, not installed |
| `✕` red | Error, failed service, daemon down |

---

## Mode Switching

Switch between routing modes anytime without reinstalling:

**Linux / macOS**

```bash
sethop toggle unlimited   # Enable WARP + lane shim + auto-rotation
sethop toggle account     # Stop services & restore direct opencode
sethop toggle status      # Print current detected mode

# Repo wrappers delegate to the same Python core:
./installers/toggle.sh unlimited
./installers/toggle.sh account
./installers/toggle.sh status
```

**Windows**

```powershell
sethop toggle unlimited
sethop toggle account
sethop toggle status

.\installers\toggle.ps1 unlimited
.\installers\toggle.ps1 account
.\installers\toggle.ps1 status
```

| Mode | Routing | Background Services | Best For |
| --- | --- | --- | --- |
| `unlimited` | WARP (`127.0.0.1:40000`) + lane shim | Running (`guard` + `keeper` / `launchd` / `openhop.exe`) | Free-tier automatic rotation |
| `account` | Direct connection | Stopped | Paid OpenCode accounts |

---

## CLI, Updates & Uninstall

Version `1.0.0` ships a single Python core (`python3 -m sethop`, installed as `sethop`). The toggle and uninstall wrappers, installers, and dashboard all delegate to it.

| Command | What it does |
| --- | --- |
| `sethop status [--json]` | Show mode, installed sethop/openhop versions, and paths |
| `sethop version [--json]` | Print sethop and pinned openhop versions |
| `sethop verify [--json]` | Check every installed file against the install manifest |
| `sethop toggle <unlimited\|account\|status>` | Switch modes / inspect mode |
| `sethop update [--check] [--force] [--dry-run] [--base-url URL]` | Fetch `release.json`, verify all file hashes, then update atomically |
| `sethop sudoers [--write] [--user USER] [--dry-run]` | Print (or install) the exact-allow-list sudoers rule |
| `sethop uninstall [--dry-run] [--yes] [--keep-config\|--purge]` | Remove sethop/openhop, restore `opencode`, clean up sudoers |
| `sethop install-files --source DIR [--skip-dashboard] [--dry-run]` | Install verified files from a release tree (used by installers) |

**Updates.** The installed release metadata lives in `~/.local/share/sethop/release.json` (Windows: `%LOCALAPPDATA%\sethop\release.json`). `sethop update` downloads the remote `release.json`, compares semantic versions, downloads every updated file, verifies each SHA-256 against the manifest, and only then replaces files atomically. A mismatch fails before anything is modified. Set `SETHOP_RELEASE_BASE` (or pass `--base-url`) to use a mirror or custom release host.

**Uninstall & rollback.** The install manifest is stored at `~/.local/state/sethop/install-manifest.json` (Windows: `%LOCALAPPDATA%\sethop\install-manifest.json`). It records every installed file and hash, created directories, extracted upstream directories, the narrowed sudoers path/hash, and backup paths with SHA-256 hashes. `sethop uninstall` (or `installers/uninstall.sh` / `installers/uninstall.ps1`) restores the original `opencode` from its backup only after verifying the recorded hash; if the backup was modified, it aborts before deleting anything. The sudoers file is removed only when sethop owns it (managed header, matching manifest hash, or legacy openhop marker). Prefer `--dry-run` first; non-interactive shells require `--yes`. `--keep-config` preserves guard state, dashboard state, and backups, while `--purge` removes all sethop/openhop data directories. The two flags are mutually exclusive.

---

## Architecture

```mermaid
flowchart LR
    User([User]) --> OC["opencode"]
    OC --> Shim["Lane Shim<br/>(~/.local/bin/opencode)"]
    Shim --> Proxy["Cloudflare WARP Proxy<br/>127.0.0.1:40000"]
    Proxy --> CF["Cloudflare Edge<br/>(Fresh IPv6 / IPv4)"]

    Log["opencode.log"] --> Guard["guard service<br/>(watches quota hits)"]
    Guard -->|triggers restart| Keeper["keeper service<br/>(rotates WARP)"]
    Keeper --> Proxy

    Dash["sethop-dash<br/>(TUI)"] -.->|reads status & trace| Proxy
    Dash -.->|queries units| Guard
    Dash -.->|queries units| Keeper
    Dash -.->|tails logfmt| Log
```

<details>
<summary><strong>Platform file locations</strong></summary>

| Component | Linux | macOS | Windows |
| --- | --- | --- | --- |
| Dashboard | `~/.local/share/sethop/dashboard.py` | `~/.local/share/sethop/dashboard.py` | `%LOCALAPPDATA%\sethop\dashboard.py` |
| Launcher | `~/.local/bin/sethop-dash` | `~/.local/bin/sethop-dash` | `%LOCALAPPDATA%\sethop\sethop-dash.cmd` |
| CLI console | `~/.local/bin/sethop` | `~/.local/bin/sethop` | `%LOCALAPPDATA%\sethop\sethop.cmd` |
| Python core | `~/.local/share/sethop/sethop/` | `~/.local/share/sethop/sethop/` | `%LOCALAPPDATA%\sethop\sethop\` |
| Toggle / uninstall scripts | `~/.local/share/sethop/{toggle,uninstall}.sh` | `~/.local/share/sethop/{toggle,uninstall}.sh` | `%LOCALAPPDATA%\sethop\{toggle,uninstall}.ps1` |
| Release metadata copy | `~/.local/share/sethop/release.json` | `~/.local/share/sethop/release.json` | `%LOCALAPPDATA%\sethop\release.json` |
| Install manifest | `~/.local/state/sethop/install-manifest.json` | `~/.local/state/sethop/install-manifest.json` | `%LOCALAPPDATA%\sethop\install-manifest.json` |
| Dashboard state | `~/.local/state/sethop-dash/state.json` | `~/.local/state/sethop-dash/state.json` | `%LOCALAPPDATA%\sethop\dashboard-state.json` |
| openhop source / bin | `~/.local/share/sethop/openhop-e796fe9` | `~/.local/share/sethop/openhop-e796fe9` | `%LOCALAPPDATA%\sethop\openhop.exe` |
| Lane shim | `~/.local/bin/opencode` | `~/.local/bin/opencode` | Managed by `openhop.exe` |
| WARP CLI | `/usr/bin/warp-cli` | `/usr/local/bin/warp-cli` or `/opt/homebrew/bin/warp-cli` | `%ProgramFiles%\Cloudflare\Cloudflare WARP\warp-cli.exe` |
| Services | `systemd` (`guard`, `keeper`, `warp-svc`) | `~/Library/LaunchAgents/opencode-unlimited.plist` | `openhop.exe`, `warp-svc` |
| Sudoers (Linux) | `/etc/sudoers.d/opencode-unlimited` (`0440`, exact allow-list) | — | — |

</details>

---

## Troubleshooting

<details>
<summary><strong>Quick recovery commands (Linux)</strong></summary>

**Fix closed proxy `:40000` (`warp-taskbar` & `WireGuard` conflict)** — *When OpenCode can't connect or `sethop-dash` flags `mode=warp` / `wireguard`.* The tray GUI overrides `WarpProxy` back to `Warp` within milliseconds, and proxy mode requires `MASQUE`. Press **`f`** in `sethop-dash` or run:

```bash
systemctl --user disable --now warp-taskbar.service
warp-cli --accept-tos tunnel protocol set MASQUE
warp-cli --accept-tos mode proxy
warp-cli --accept-tos proxy port 40000
warp-cli --accept-tos connect
```

**Verify proxy & Cloudflare egress** — *After fixing proxy mode or a hop, to confirm traffic traverses `:40000` with `warp=on`.*

```bash
warp-cli --accept-tos status
warp-cli --accept-tos settings | grep -iE "Mode:|WARP tunnel protocol"
ss -tlnp | grep 40000
curl -fsS --max-time 8 --proxy http://127.0.0.1:40000 https://1.1.1.1/cdn-cgi/trace
curl -fsS --max-time 8 -I --proxy http://127.0.0.1:40000 https://opencode.ai | head -n 5
```

**Fix sudoers (`a password is required`)** — *When `opencode-unlimited-doctor` reports false WARP/kill-switch errors or `zen-guard` fails on `sudo -n`.*

```bash
sethop sudoers --write          # regenerate & install the exact allow-list rule
# or from a repo checkout:
python3 -m sethop sudoers --write
sudo visudo -cf /etc/sudoers.d/opencode-unlimited
systemctl --user restart opencode-unlimited-guard.service
opencode-unlimited-doctor
```

The generated file is headed `# Managed by sethop 1.0.0` and lists only the exact `systemctl`, `warp-cli`, `iptables`, and `ip6tables` commands the guard/keeper/doctor need — no `warp-cli *` wildcard. `sethop sudoers` without `--write` prints the rule; add `--dry-run` to preview installation.

**Handle exhausted `/64` blocks** — *When `sethop-dash` shows many burnt blocks before the ~`01:05 UTC` daily reset.*

```bash
opencode-unlimited-hop                        # Force a fresh IP rotation
~/.local/share/sethop/toggle.sh account       # Temporarily bypass routing
~/.local/share/sethop/toggle.sh unlimited     # Re-enable routing later
```

See [docs/DOCUMENTATION.md](docs/DOCUMENTATION.md#troubleshooting-guide) for full troubleshooting details across all platforms.

</details>

---

## Project Structure

```text
sethop/
├── installers/
│   ├── install.sh              # Linux & macOS verified installer
│   ├── install.ps1             # Windows verified installer
│   ├── toggle.sh / toggle.ps1  # Thin wrappers -> python -m sethop toggle
│   ├── uninstall.sh            # Linux & macOS uninstaller wrapper
│   └── uninstall.ps1           # Windows uninstaller wrapper
├── sethop/                     # Single-source-of-truth Python core & CLI
│   ├── cli.py                  # status/version/toggle/update/verify/uninstall/...
│   ├── install.py              # verified install + atomic update
│   ├── uninstall.py            # manifest-driven rollback & cleanup
│   ├── core.py                 # lane shim, narrowed sudoers, launchd
│   ├── integrity.py            # SHA-256 verification & release schema checks
│   ├── manifest.py             # install manifest helpers
│   ├── paths.py                # platform path resolution
│   └── util.py                 # atomic writes, version compare, runners
├── scripts/
│   └── generate_release.py     # Regenerate release.json and installer pins
├── release.json                # Versioned file hashes + upstream pins
├── dashboard/
│   ├── dashboard.py            # Cross-platform interactive TUI (keyboard + mouse)
│   ├── dashboard-launcher.sh   # POSIX launcher (prefers local checkout)
│   └── dashboard.bat           # Windows launcher (prefers local checkout)
├── tests/                      # Isolated stdlib/unittest + pytest suite
├── .github/workflows/ci.yml    # Python 3.9/3.12 tests + installer syntax checks
├── docs/
│   ├── README.md               # User guide
│   ├── DOCUMENTATION.md        # Architecture, configuration & troubleshooting
│   └── LICENSE                 # MIT license
└── README.md
```

After changing any installed file, regenerate and verify release metadata:

```bash
python3 scripts/generate_release.py
python3 scripts/generate_release.py --check
```

---

## Documentation

- **[docs/README.md](docs/README.md)** — Full user guide and platform setup instructions
- **[docs/DOCUMENTATION.md](docs/DOCUMENTATION.md)** — Technical architecture, security notes, and troubleshooting

---

## Disclaimer & Credits

This repository is a setup wrapper around the official **[openhop](https://openhop.cfd)** project (originally based on [Opencode Unlimited](https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-) by Avatar / ShadowySphinX). openhop is an independent, unofficial tool not affiliated with OpenCode or Cloudflare — use it at your own risk and in accordance with the terms of the services you use.

Released under the [MIT License](docs/LICENSE).
