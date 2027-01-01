<div align="center">

# sethop

**Cross-platform installer, mode switcher, and interactive terminal dashboard for [openhop](https://openhop.cfd).**

<p>
  <a href="#quick-start"><img alt="Release" src="https://img.shields.io/badge/version-v1.10.0-19191b?style=flat-square&labelColor=0f0f10&color=5fd787" /></a>
  <a href="#quick-start"><img alt="Platforms" src="https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
  <a href="#interactive-dashboard"><img alt="Dashboard" src="https://img.shields.io/badge/dashboard-TUI%20%2B%20Pixel--Cyber%20Web-19191b?style=flat-square&labelColor=0f0f10&color=5fd787" /></a>
  <a href="#quick-start"><img alt="Stack" src="https://img.shields.io/badge/stack-Python%203.9%2B%20%C2%B7%20Bash%20%C2%B7%20PowerShell-19191b?style=flat-square&labelColor=0f0f10&color=7497b8" /></a>
  <a href="https://one.one.one.one/"><img alt="Tunnel" src="https://img.shields.io/badge/tunnel-Cloudflare%20WARP-19191b?style=flat-square&labelColor=0f0f10&color=ffaf5f" /></a>
  <a href="docs/LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-19191b?style=flat-square&labelColor=0f0f10&color=949494" /></a>
  <a href="https://github.com/d43m0n1z3r/sethop"><img alt="GitHub" src="https://img.shields.io/badge/github-d43m0n1z3r%2Fsethop-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
  <a href="https://openhop.cfd"><img alt="Upstream" src="https://img.shields.io/badge/upstream-openhop.cfd-19191b?style=flat-square&labelColor=0f0f10&color=5fafd7" /></a>
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#interactive-dashboard">TUI Dashboard</a> ·
  <a href="#web-dashboard">Web Dashboard</a> ·
  <a href="#mode-switching">Modes</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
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

╭─ Telemetry ─────────────────────────────────────────────────────── [a] stats ╮
│ Rotations 4                   Quota hits 12                 Last hop 17:34:41        │
│ Log        ~/.local/share/opencode/log/opencode.log                                  │
│ Last quota 17:34:31  AI.Error: Free usage limit reached. Free models work in…        │
╰──────────────────────────────────────────────────────────────────────────────────────╯

╭─ Activity ────────────────────────────────────────────────────────────────── [l] all ╮
│ 17:34:41  ok     Hop verified (198.51.100.42) in 9.4s                                │
│ 17:34:31  warn   Quota hit detected: AI.Error: Free usage limit reached              │
│ 17:33:12  info   Dashboard ready (linux)                                             │
╰──────────────────────────────────────────────────────────────────────────────────────╯

[h] Hop  [d] Doctor  [D] Diag  [E] Report  [t] Toggle  [c] Connect  [s] Disconnect
[f] Fix proxy  [1] Start svc  [0] Stop svc  [r] Refresh  [l] Logs  [a] Stats  [?] Help
────────────────────────────────────────────────────────────────────────────────────────
Click or Tab/←→ · [a] stats · [o] output · [y] copy · [p] pause · [q] quit
```

---

## Highlights

| Area | What it does |
| --- | --- |
| **Automated Installers** | Detects `apt` (deb822 `.sources` + dynamic codename), `dnf`, `pacman`, `zypper`, Homebrew (`launchctl bootstrap/bootout`), and Windows MSI/user-local install (skips `WindowsApps` Python stub, registers `HKCU` uninstall entry); supports zero-`sudo` `--rootless` native `sethop-lane` shims and auto-enables OpenCode Desktop routing |
| **OpenCode Desktop Integration** | Cross-platform loopback-safe launcher wrapping (`NO_PROXY=127.0.0.1,localhost,::1`) for Linux (XDG `.desktop`, Flatpak, AppImage), macOS (`OpenCode (sethop).app` with copied icon), and Windows (`.cmd`, windowless `.vbs`, Start Menu shortcut), plus managed `/sethop*` slash commands and CLI/TUI/Web controls |
| **Pluggable Egress Pool & Proxy** | Pure-stdlib `sethop/backends.py` (WARP, HTTP `CONNECT`, RFC 1928/1929 SOCKS5 / `socks5h://`) + `sethop proxy` (`127.0.0.1:41987` `CONNECT` failover, zero MITM) + optional loopback reverse-proxy (`reverse_port`) for inline `429`/`403` retry with SSE pass-through |
| **Cross-Platform Error Handling** | Unified `sethop/errors.py` (POSIX `errno` + Windows `winerror`), `safe_print` (`cp1252`/broken-pipe safe), CLI `--json` error envelopes, Web `apiFetch` timeout + `400`/`413`/`500` boundaries, and `Collector` probe isolation (`probe_errors`) |
| **Interactive TUI** | Modular `sethop/dashboard/` terminal UI with mouse/keyboard, 4 themes, `NO_COLOR`, `/` log search, `F` follow-tail, `y` clipboard copy, analytics view, deep diagnostics view, report export, and masked sudo password popup (Linux/macOS) |
| **Pixel-Cyber Web Dashboard** | Offline, zero-dependency local web UI (`sethop web`) over `127.0.0.1` — **detaches in background by default** (close terminal anytime, reuses running instance, stop via `sethop web stop` or in-page **stop** button) with token auth, CSRF check, SSE live updates, Usage Tracking card, native guard start/stop toggle, CRT toggle, 4 themes, and full TUI parity |
| **Unified Usage Tracking** | Read-only OpenCode AI usage (`opencode.db`: tokens, sessions, assistant messages, cost, top models) combined with routing metrics (hops, unique IPs/`/64`s, colos, tokens/hop) across `sethop usage`, TUI `[a] Stats`, Web Analytics tab, and Prometheus `/metrics` |
| **Unified Parallel Collector** | `ThreadPoolExecutor` polling with path/settings caching, single-writer lock (`[RO]` fallback), incremental log scanner, size-rotated JSONL history (locked concurrent appends), and explicit `--agent` / `--attach` IPC |
| **Headless Observability** | `--json`, `--watch[=SEC]`, and Prometheus `--metrics[=HOST:PORT]` (`/metrics`, `/healthz`, including usage gauges) with zero `blessed` dependency |
| **Native Fast Hop & Self-Healing** | Native Python hop engine (`sethop hop`) and fast `1.5s` quota guard (`sethop guard`) enforcing `MASQUE` + proxy `:40000`, `0.5s` readiness polling, `opencode.ai` HTTPS verification, burnt `/64` recycling, and stuck-chat auto-resume. Safe self-healing (`heal.enabled = true` default, strictly gated to `unlimited` mode) catches `masque_drift`, proxy drops, and service failures with cooldowns, backoff, and circuit breaker |
| **Deep Diagnostics & Reports** | Mode-aware firewall checks, DNS/IPv6 leak comparison, TLS reachability, TCP `:443` WARP endpoint benchmark, and redacted `.zip`/`.tar.gz` bundle export |
| **Config, Profiles & Notifications** | TOML config (`tomllib` on 3.11+, strict subset parser on 3.9/3.10), `[profiles.<name>]`, and async desktop/ntfy/Discord/Slack notifications |
| **Verified Updates & Rollback** | SHA-256 verified atomic `sethop update`, package-owned mode guardrails, and manifest-driven `sethop uninstall` |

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
| Linux / macOS | `--rootless` | Install native `sethop-lane` shim without `sudo`, WARP, or `openhop.cfd` |
| Linux / macOS | `--backend NAME` | Select router backend: `warp`, `proxy`, or `pool` |
| Linux / macOS | `--proxy URL` | Default proxy URL for native shim (e.g. `http://127.0.0.1:1080`) |
| Linux / macOS | `--legacy-openhop` | Opt into downloading and running the legacy `openhop.cfd` archive |
| Linux / macOS | `--skip-dashboard` | Skip installing `sethop-dash` |
| Linux / macOS | `--openhop-sha256 H` | Override the pinned openhop source archive SHA-256 |
| Linux / macOS | `--allow-unverified-openhop` | Explicitly skip openhop archive hash verification (not recommended) |
| Linux / macOS | `-h`, `--help` | Show usage and exit |
| Windows | `-Account` | Install dashboard without WARP or routing |
| Windows | `-NoWarp` | Skip WARP and openhop download |
| Windows | `-Rootless` | Install native `opencode.cmd` shim without Admin, WARP, or `openhop.exe` |
| Windows | `-Backend NAME` | Select router backend: `warp`, `proxy`, or `pool` |
| Windows | `-Proxy URL` | Default proxy URL for native shim |
| Windows | `-LegacyOpenhop` | Opt into downloading legacy `openhop.exe` |
| Windows | `-SkipDashboard` | Skip creating `sethop-dash.cmd` and copying `dashboard.py` |
| Windows | `-OpenhopSha256 H` | Override the pinned `openhop.exe` SHA-256 |
| Windows | `-AllowUnverifiedOpenhop` | Explicitly skip `openhop.exe` hash verification (not recommended) |

> **Integrity:** Both installers pin the SHA-256 of `release.json` and verify every staged sethop file against it before installing. The openhop source archive (Linux/macOS) and `openhop.exe` (Windows) are also pinned. A mismatch aborts before any files are written; the override flags above are the only way to opt out for third-party mirrors or local builds.

> **Note:** On Linux/macOS, interactive TUI mode uses Python's `blessed` package (`sudo apt install -y python3-blessed` or `python3 -m pip install blessed`). If `blessed` is missing, `sethop` / `sethop dash` prints a notice and automatically falls back to `--once` snapshot output (exit `0`). `sethop dash --json`, `sethop watch`, `sethop metrics`, `sethop web`, and `sethop agent` never import `blessed`.

</details>

---

## Interactive Dashboard

Launch from anywhere after installation using the unified `sethop` CLI (`sethop-dash` remains available as a backwards-compatible alias):

```bash
sethop          # or: sethop dash / sethop tui
```

Or directly from a repository checkout:

```bash
# Linux / macOS
./dashboard/dashboard-launcher.sh

# Windows
dashboard\dashboard.bat
```

### Dashboard & Headless CLI Flags (`sethop dash` / top-level commands)

| Command / Flag | Description |
| --- | --- |
| `sethop` / `sethop dash` | Launch interactive TUI dashboard (aliases: `sethop tui`, `sethop dashboard`) |
| `sethop dash --once` | Print a single non-interactive status snapshot and exit |
| `sethop dash --json` | Emit one schema-versioned JSON snapshot (no `blessed` required) |
| `sethop watch [SEC]` | Stream JSONL snapshots on stdout (clean SIGINT/SIGTERM exit) |
| `sethop metrics [--bind HOST:PORT]` | Serve Prometheus `/metrics` and `/healthz` (default `127.0.0.1:9100`) |
| `sethop web [start\|stop\|status\|url]` | Manage the local pixel-cyber web dashboard (detaches by default on `127.0.0.1:9190`) |
| `sethop agent` | Run explicit local collector agent (`0600` Unix socket / token TCP) |
| `sethop dash --attach` | Attach TUI to a running `sethop agent` (falls back to embedded collector if absent) |
| `--config PATH` | Config file override (default `~/.config/sethop/config.toml`) |
| `--profile NAME` | Named profile from `config.toml` to deep-merge |
| `--theme NAME` | UI theme: `dark`, `light`, `high-contrast`, or `mono` |
| `--refresh SEC` | Set auto-refresh interval (`1`–`30` seconds, default `2` or config) |
| `--no-color` | Disable ANSI colors (also respects `NO_COLOR`) |

### Controls

| Input | Action |
| --- | --- |
| `h` / click **Hop** | Verified IP rotation with retry backoff and burnt `/64` prefix rejection |
| `d` / click **Doctor** | Run upstream health check script and inspect output |
| `D` / click **Diag** | Open read-only **Deep diagnostics** (firewall, leak, TLS, endpoint benchmark) |
| `E` / click **Report** | Export a redacted `.zip` diagnostics bundle (never uploaded) |
| `t` / click **Toggle** | Switch between `unlimited` and `account` mode (inline confirmation + sudo popup if needed) |
| `c` / `s` | Connect / disconnect Cloudflare WARP |
| `f` / click **Fix proxy** | Stop `warp-taskbar`, set MASQUE protocol, switch WARP to proxy `:40000`, reconnect & wait |
| `1` / `0` | Start / stop openhop background services (Linux systemd + masked sudo popup, macOS `launchd`, Windows `openhop.exe`) |
| `a` / click **Stats** | Open **Analytics** view (24h quota-hit sparkline, hop median/p95/rate, UTC reset countdown) |
| `l` / click **Activity** or **Telemetry** | Open **Logs** view (`/` search, `n`/`N` next/prev match, `F` follow-tail) |
| `y` | Copy egress IP, endpoint command, logs, or last output to clipboard (native / OSC 52) |
| `o` | View output from the last command |
| `p` / click refresh timer | Pause / resume auto-refresh |
| `+` / `-` | Adjust refresh interval (`1s`–`30s`) |
| `r` | Trigger immediate refresh (or re-run diagnostics inside `[D]`) |
| `Tab` / `←` `→` + `Enter` | Move focus across action bar buttons and run |
| `[` / `]` | Cycle panel focus border |
| **Scroll wheel** | Scroll Activity feed on main view, or active list in sub-views |
| **Right-click** / `Esc` / `q` | Close overlay, cancel confirmation/password modal, or quit cleanly |
| `?` | Open **Help & diagnostics** view with live resolved binary/log paths |

> **Masked sudo popup (Linux & macOS):** Actions always try `sudo -n` first (using the narrowed allow-list). Only when sudo asks for a password does the TUI open a centered masked popup that sends input via `stdin` to `sudo -S -p "" -v` and wipes the buffer immediately.

### Status Indicators

| Indicator | Meaning |
| --- | --- |
| `●` green | Connected, active, healthy |
| `◐` amber | Connecting, ToS prompt fallback, account mode, warning |
| `○` gray | Disconnected, inactive, not installed |
| `✕` red | Error, failed service, daemon down |

---

## Web Dashboard

Launch the local, zero-dependency **pixel-cyber web dashboard** — it detaches in the background by default, prints the clickable URL, and exits immediately so you can close the terminal:

```bash
# Start in background (or reuse the already-running instance)
sethop web --open

# Custom loopback bind
sethop web --bind 127.0.0.1:9195

# Check status / print link anytime
sethop web status
sethop web url

# Stop from terminal (or click the "stop" button in the web UI topbar)
sethop web stop

# Optional: keep running in the foreground
sethop web --foreground
```

- **No duplicate servers or lock warnings:** Re-running `sethop web` detects the live background instance, prints its existing URL, and exits cleanly without acquiring `writer.lock`.
- **Full TUI parity:** `overview`, `analytics` (24h quota-hit bar chart, hop median/p95/success rate, burnt blocks, reset countdown, **Usage tracking** card with 7d/30d selector, token/session/cost KPIs, daily token bar chart, and top models), `logs` (search, follow-tail, copy), `diagnostics` (mode-aware firewall, leak, TLS, endpoint benchmark + copyable command), `output`, redacted `.zip` report download, native guard start/stop toggle, 4 themes, CRT scanline toggle, confirm modals, masked sudo password modal (Linux/macOS), and in-page **stop** button.
- **Offline & cross-platform:** Pure Python stdlib (`ThreadingHTTPServer` + SSE) and vanilla HTML/CSS/JS bundled under `sethop/web/`. Works on Linux, macOS, and Windows with no Node/npm build step.
- **Security:** Binds `127.0.0.1:9190` only by default, persists a per-user random auth token in `state_dir/web.token` (`0600` on POSIX) exchanged into a 30-day (`Max-Age=2592000`) `HttpOnly; SameSite=Strict` cookie so browser tabs survive restarts, validates `Origin` on `POST` (including `/api/action/shutdown`), exposes only `GET /api/health` unauthenticated, and never stores passwords or webhook secrets.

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

Version **`1.10.0`** ships a single unified Python CLI (`sethop` / `python3 -m sethop`, requiring Python **3.9+**; `sethop-dash` remains available as a backwards-compatible alias). The TUI, web dashboard, toggle/uninstall wrappers, and installers all delegate to it.

| Command | What it does |
| --- | --- |
| `sethop` / `sethop dash [flags]` | Launch the interactive TUI dashboard (aliases: `tui`, `dashboard`; supports `--once`, `--json`, `--attach`, `--theme`, etc.) |
| `sethop watch [SEC]` | Stream schema-versioned JSONL snapshots on stdout |
| `sethop metrics [--bind HOST:PORT]` | Serve Prometheus `/metrics` (incl. usage gauges) and `/healthz` |
| `sethop agent` | Run explicit local collector IPC agent (`0600` socket / token TCP) |
| `sethop status [--json]` | Show mode, installed sethop/openhop versions, and paths |
| `sethop version [--json]` | Print sethop and pinned openhop versions |
| `sethop verify [--json]` | Check installed files against the install manifest (integration-only in package mode) |
| `sethop toggle <unlimited\|account\|status>` | Switch modes / inspect mode (auto-syncs OpenCode Desktop wrapper when installed) |
| `sethop desktop [status\|enable\|disable\|launch\|restart\|commands]` | Integrate OpenCode Desktop with loopback-safe routing (`NO_PROXY=127.0.0.1,localhost,::1`) and `/sethop*` slash commands |
| `sethop config <show\|validate> [--effective] [--profile NAME] [--json]` | Inspect merged effective config (secrets redacted) or validate `config.toml` |
| `sethop history [--limit N] [--type TYPE] [--json]` | Inspect recorded JSONL events |
| `sethop stats [--json]` | Show hop duration median/p95/rate, quota-hit trends, burnt blocks & reset countdown |
| `sethop usage [--days N] [--json]` | Show unified OpenCode AI (`opencode.db`) + routing usage & efficiency metrics |
| `sethop hop [--backend NAME] [--no-resume] [--no-verify-opencode] [--json]` | Native fast hop (or pool switch) with `MASQUE` enforcement, `opencode.ai` check, and auto-resume |
| `sethop proxy [start\|stop\|status] [--foreground] [--json]` | Manage the local stdlib `CONNECT` failover & optional reverse-retry proxy daemon |
| `sethop pool [list\|test\|switch\|burn] [--name NAME] [--ip IP] [--json]` | Inspect, probe, switch, or mark burnt endpoints in the egress pool |
| `sethop guard [start\|stop\|status] [--foreground] [--json]` | Manage the fast `1.5s` native Python quota guard daemon |
| `sethop diagnostics [--skip-endpoints] [--apply-endpoint IP:PORT] [--json]` | Read-only firewall, DNS/IPv6 leak, TLS, and endpoint checks |
| `sethop report [--output FILE] [--no-logs] [--redact-ips MODE] [--json]` | Export a redacted `.zip` or `.tar.gz` diagnostics bundle |
| `sethop web [start\|stop\|status\|url] [--bind HOST:PORT] [--open] [--foreground] [--json]` | Manage the background pixel-cyber web dashboard |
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

    Dash["sethop<br/>(TUI / Web)"] -.->|reads status & trace| Proxy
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
| Config file | `~/.config/sethop/config.toml` | `~/.config/sethop/config.toml` | `%APPDATA%\sethop\config.toml` |
| History store | `~/.local/state/sethop/history.jsonl` | `~/.local/state/sethop/history.jsonl` | `%LOCALAPPDATA%\sethop\history.jsonl` |
| Collector state & lock | `~/.local/state/sethop/{state.json,writer.lock}` | `~/.local/state/sethop/{state.json,writer.lock}` | `%LOCALAPPDATA%\sethop\{state.json,writer.lock}` |
| Web & guard daemon state | `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}` | `~/.local/state/sethop/{web.json,web.token,web.log,guard.json}` | `%LOCALAPPDATA%\sethop\{web.json,web.token,web.log,guard.json}` |
| Proxy & native shim state | `~/.local/state/sethop/{proxy.env,proxy.json,proxy.log}` | `~/.local/state/sethop/{proxy.env,proxy.json,proxy.log}` | `%LOCALAPPDATA%\sethop\{proxy.env,proxy.json,proxy.log}` |
| OpenCode DB (read-only) | `~/.local/share/opencode/opencode.db` | `~/.local/share/opencode/opencode.db` | `%LOCALAPPDATA%\opencode\opencode.db` |
| Installer log | `~/.local/state/sethop/install.log` | `~/.local/state/sethop/install.log` | — |
| Legacy dashboard state | `~/.local/state/sethop-dash/state.json` | `~/.local/state/sethop-dash/state.json` | `%LOCALAPPDATA%\sethop\dashboard-state.json` |
| Web UI assets | `~/.local/share/sethop/sethop/web/` | `~/.local/share/sethop/sethop/web/` | `%LOCALAPPDATA%\sethop\sethop\web\` |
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

**Fix closed proxy `:40000` (`warp-taskbar` & `WireGuard` conflict)** — *When OpenCode can't connect or `sethop` flags `mode=warp` / `wireguard`.* The tray GUI overrides `WarpProxy` back to `Warp` within milliseconds, and proxy mode requires `MASQUE`. Press **`f`** in `sethop` or run:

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

The generated file is headed `# Managed by sethop 1.10.0` and lists only the exact `systemctl`, `warp-cli`, `iptables`, and `ip6tables` commands the guard/keeper/doctor need — no `warp-cli *` wildcard and no `endpoint set`. `sethop sudoers` without `--write` prints the rule; add `--dry-run` to preview installation.

**Handle exhausted `/64` blocks** — *When `sethop` shows many burnt blocks before the ~`01:05 UTC` daily reset.*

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
│   ├── install.sh              # Linux & macOS verified installer (deb822, launchctl bootstrap, install.log)
│   ├── install.ps1             # Windows verified installer (WindowsApps check, HKCU uninstall entry)
│   ├── toggle.sh / toggle.ps1  # Thin wrappers -> python -m sethop toggle
│   ├── uninstall.sh            # Linux & macOS uninstaller wrapper
│   └── uninstall.ps1           # Windows uninstaller wrapper
├── sethop/                     # Single-source-of-truth Python core & CLI
│   ├── cli.py                  # status/version/toggle/config/history/stats/diagnostics/report/web/...
│   ├── config.py / toml_compat.py  # TOML config, profiles, validation, Python 3.9/3.10 subset parser
│   ├── probes.py / collector.py    # Parallel collector, caching, Snapshot, WriterLock
│   ├── logscan.py / history.py     # Incremental log scanner, locked JSONL store & analytics
│   ├── router.py                   # Native fast hop, burnt /64 pool, opencode.ai probe, auto-resume & guard
│   ├── backends.py / proxy.py      # Pluggable WARP/HTTP/SOCKS5 pool, CONNECT failover & reverse-retry proxy
│   ├── errors.py                   # Cross-platform error hierarchy, errno/winerror translation & formatting
│   ├── usage.py                    # Read-only opencode.db + routing usage & efficiency tracker
│   ├── metrics.py                  # Prometheus exporter (incl. usage gauges) & loopback /metrics + /healthz
│   ├── diagnostics.py / report.py  # Mode-aware diagnostics, endpoint benchmark & redacted bundles
│   ├── heal.py / notify.py         # Default-on safe self-healing (masque_drift), verified hops & notifications
│   ├── platform_checks.py      # OS-release/deb822, WSL, and WindowsApps stub helpers
│   ├── web_server.py           # Authenticated loopback HTTP + SSE web dashboard backend
│   ├── web/                    # Offline pixel-cyber UI (index.html, style.css, app.js)
│   ├── dashboard/              # Modular TUI (app, views, render, widgets, theme, input, agent)
│   ├── install.py / uninstall.py / core.py / integrity.py / manifest.py / paths.py / util.py
├── packaging/                  # Homebrew, Scoop, winget, and AUR templates
├── pyproject.toml              # Package metadata & sethop / sethop-dash entry points
├── scripts/generate_release.py # Regenerate release.json (recursive sethop/**/*.py + sethop/web/*)
├── release.json                # Versioned file hashes + upstream pins
├── dashboard/                  # Thin compatibility shim & launchers
├── tests/                      # Isolated pytest/unittest suite (170+ tests)
├── .github/workflows/
│   ├── ci.yml                  # Python 3.9 (ubuntu-24.04) / 3.12 + PowerShell parse
│   └── release.yml             # Tag-triggered source archives + SHA256SUMS release
├── CHANGELOG.md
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

- **[CHANGELOG.md](CHANGELOG.md)** — Release history from `v1.0.0` to `v1.10.0`
- **[docs/README.md](docs/README.md)** — Full user guide and platform setup instructions
- **[docs/DOCUMENTATION.md](docs/DOCUMENTATION.md)** — Technical architecture, config schema, security notes, and troubleshooting

---

## Disclaimer & Credits

This repository is a setup wrapper around the official **[openhop](https://openhop.cfd)** project (originally based on [Opencode Unlimited](https://github.com/ShadowySphinX/Opencode-Unlimited-Limit-Bypass-) by Avatar / ShadowySphinX). openhop is an independent, unofficial tool not affiliated with OpenCode or Cloudflare — use it at your own risk and in accordance with the terms of the services you use.

Released under the [MIT License](docs/LICENSE).
