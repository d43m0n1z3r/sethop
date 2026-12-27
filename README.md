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
| **Safe Mode Switching** | Toggle between `unlimited` and `account` modes, verify lane shims before modifying binaries, and validate sudoers rules with `visudo -cf` |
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
| Linux / macOS | `-h`, `--help` | Show usage and exit |
| Windows | `-Account` | Install dashboard without WARP or routing |
| Windows | `-NoWarp` | Skip WARP and openhop download |
| Windows | `-SkipDashboard` | Skip creating `sethop-dash.cmd` and copying `dashboard.py` |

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
./installers/toggle.sh unlimited   # Enable WARP + lane shim + auto-rotation
./installers/toggle.sh account     # Stop services & restore direct opencode
./installers/toggle.sh status      # Print current detected mode
```

**Windows**

```powershell
.\installers\toggle.ps1 unlimited
.\installers\toggle.ps1 account
.\installers\toggle.ps1 status
```

| Mode | Routing | Background Services | Best For |
| --- | --- | --- | --- |
| `unlimited` | WARP (`127.0.0.1:40000`) + lane shim | Running (`guard` + `keeper` / `launchd` / `openhop.exe`) | Free-tier automatic rotation |
| `account` | Direct connection | Stopped | Paid OpenCode accounts |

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
| Toggle script | `~/.local/share/sethop/toggle.sh` | `~/.local/share/sethop/toggle.sh` | `%LOCALAPPDATA%\sethop\toggle.ps1` |
| Dashboard state | `~/.local/state/sethop-dash/state.json` | `~/.local/state/sethop-dash/state.json` | `%LOCALAPPDATA%\sethop\dashboard-state.json` |
| openhop source / bin | `~/.local/share/sethop/openhop-e796fe9` | `~/.local/share/sethop/openhop-e796fe9` | `%LOCALAPPDATA%\sethop\openhop.exe` |
| Lane shim | `~/.local/bin/opencode` | `~/.local/bin/opencode` | Managed by `openhop.exe` |
| WARP CLI | `/usr/bin/warp-cli` | `/usr/local/bin/warp-cli` or `/opt/homebrew/bin/warp-cli` | `%ProgramFiles%\Cloudflare\Cloudflare WARP\warp-cli.exe` |
| Services | `systemd` (`guard`, `keeper`, `warp-svc`) | `~/Library/LaunchAgents/opencode-unlimited.plist` | `openhop.exe`, `warp-svc` |
| Sudoers (Linux) | `/etc/sudoers.d/opencode-unlimited` (`0440`) | — | — |

</details>

---

## Project Structure

```text
sethop/
├── installers/
│   ├── install.sh              # Linux & macOS automated installer
│   ├── install.ps1             # Windows automated installer
│   ├── toggle.sh               # Linux & macOS mode switcher (unlimited / account / status)
│   └── toggle.ps1              # Windows mode switcher (unlimited / account / status)
├── dashboard/
│   ├── dashboard.py            # Cross-platform interactive TUI (keyboard + mouse)
│   ├── dashboard-launcher.sh   # POSIX launcher (prefers local checkout)
│   └── dashboard.bat           # Windows launcher (prefers local checkout)
├── docs/
│   ├── README.md               # User guide
│   ├── DOCUMENTATION.md        # Architecture, configuration & troubleshooting
│   └── LICENSE                 # MIT license
└── README.md
```

---

## Documentation

- **[docs/README.md](docs/README.md)** — Full user guide and platform setup instructions
- **[docs/DOCUMENTATION.md](docs/DOCUMENTATION.md)** — Technical architecture, security notes, and troubleshooting

---

## Disclaimer & Credits

This repository is a setup wrapper around the official **[openhop](https://openhop.cfd)** project (originally based on [Opencode Unlimited](https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-) by Avatar / ShadowySphinX). openhop is an independent, unofficial tool not affiliated with OpenCode or Cloudflare — use it at your own risk and in accordance with the terms of the services you use.

Released under the [MIT License](docs/LICENSE).
