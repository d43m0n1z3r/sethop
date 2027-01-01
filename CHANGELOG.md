# Changelog

All notable changes to `sethop` are documented in this file.

## [1.10.0] - 2027-01-02

### Added
- **Cross-platform OpenCode Desktop integration (`sethop/desktop.py`)**:
  - Loopback-safe launcher wrappers exporting `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` (upper/lower) with `NO_PROXY=127.0.0.1,localhost,::1` so Tauri webview ↔ sidecar traffic stays direct:
    - **Linux**: XDG `.desktop` overrides (`~/.local/share/applications/`) with backup & restore of pre-existing user entries, Flatpak export discovery (user & system), and `~/Applications/OpenCode*.AppImage` fallback.
    - **macOS**: non-destructive `~/Applications/OpenCode (sethop).app` launcher bundle copying the real app's `.icns` icon and `CFBundleIconFile` into `Info.plist`.
    - **Windows**: non-destructive `%LOCALAPPDATA%\sethop\sethop-desktop.cmd`, windowless `sethop-desktop.vbs` forwarding `WScript.Arguments`, expanded `OpenCode.exe` install path detection (incl. `Program Files (x86)` and `Programs\opencode*`), and Start Menu `OpenCode (sethop).lnk` shortcut.
  - Managed OpenCode slash commands (`/sethop`, `/sethop-hop`, `/sethop-status`, `/sethop-toggle`, `/sethop-usage`, `/sethop-diag`, `/sethop-web`) tagged with `<!-- Managed by sethop -->` so user-owned commands are never overwritten or deleted.
  - New CLI command `sethop desktop [status|enable|disable|launch|restart|commands]` (`--no-commands`, `--remove`, `--routed`, `--direct`, `--dry-run`, `--json`), `[desktop]` config section (`enabled`, `binary_path`, `install_commands`, `auto_restart_on_toggle`), and `check_desktop` diagnostic.
  - Automatic `sethop toggle` sync (`unlimited` ↔ `account`), `sethop uninstall` cleanup & backup restoration, and best-effort `sethop desktop enable` hook in `installers/install.sh` and `installers/install.ps1`.
  - Full monitoring and control parity in the TUI `Services` panel and Web Dashboard (`desktop route/unroute`, `desktop restart`, and status badge).
- **Multi-directory log scanning (`sethop/logscan.py`) & CLI binary guard (`sethop/router.py`)**:
  - Added `find_latest_log_in_dirs()` and `Paths.opencode_log_dirs` so quota monitoring covers CLI and Desktop logs across Linux, macOS, and Windows.
  - Added `is_desktop_gui_binary()` so `find_real_opencode_binary()` skips the Linux Desktop GUI binary when auto-resuming stuck sessions.

### Fixed
- **Windows `proxy.env` quoting (`sethop/core.py`)**: write unquoted `SETHOP_PROXY_URL` / `SETHOP_NO_PROXY` on Windows (and strip stray single quotes in `sethop-desktop.cmd`) so `cmd.exe` parses proxy URLs cleanly.

## [1.9.1] - 2026-12-30

### Fixed
- **Stale background `opencode serve --service` after mode toggle (`sethop/core.py`, `sethop/cli.py`)**:
  - Added cross-platform `stop_opencode_service()` (`SIGTERM` via `ps` on Linux/macOS, `taskkill` via `Get-CimInstance` on Windows) targeting only `opencode serve --service` daemons so interactive `opencode` sessions stay untouched.
  - Invoked `stop_opencode_service()` on `unlimited` ↔ `account` toggles across Linux, macOS, and Windows so OpenCode never stays stuck on a stale `HTTP_PROXY`/`HTTPS_PROXY=http://127.0.0.1:40000` (causing `ECONNREFUSED: Unable to connect. Is the computer able to access the url?`) or `unshare` namespace.
- **`_service_cmd()` missing `unit` argument (`sethop/cli.py`)**: fixed `_service_cmd()` to append the unit name (`argv.extend([verb, unit])`) so `systemctl --user` / `sudo systemctl` stop and restart calls actually target `opencode-unlimited-guard.service` and `opencode-unlimited-keeper.service`.
- **Native daemon cleanup on `toggle account` (`sethop/cli.py`)**: always stops `sethop guard` and `sethop proxy` daemons in `toggle account` (for both WARP and rootless modes).

## [1.9.0] - 2026-12-29

### Added
- **Pluggable egress pool (`sethop/backends.py`) & local proxy daemon (`sethop/proxy.py`)**:
  - Pure Python 3.9+ stdlib `http_connect()` (HTTP `CONNECT` + optional Basic auth) and RFC 1928/1929 `socks5_connect()` (no-auth, user/pass, IPv4, IPv6, and `socks5h://` remote DNS resolution).
  - `WarpBackend`, `HttpProxyBackend`, `Socks5Backend`, and `BackendPool` with `priority`, `round_robin`, and `least_latency` selection, burnt IPv6 `/64` prefix tracking, and oldest-entry recycling.
  - Local `LocalProxyServer` daemon (`127.0.0.1:41987`): forward `CONNECT` failover proxy (opaque end-to-end TLS, zero MITM) plus optional loopback HTTP reverse-proxy (`reverse_port > 0`) for transparent `429`/`403` buffered retries across pool backends and SSE pass-through streaming.
  - New CLI commands: `sethop proxy [start|stop|status] [--foreground] [--json]`, `sethop pool [list|test|switch|burn] [--name NAME] [--ip IP] [--json]`, and `sethop hop --backend NAME`.
  - New config schema sections: `[router]` (`backend`, `proxy_url`, `rootless`), `[proxy]`, and `[pool]` with TOML 1.0–valid `[pool.nodes.<name>]` sub-tables (Python 3.9/3.10 `toml_compat` safe), `SETHOP_BACKEND`/`SETHOP_PROXY_URL`/`SETHOP_ROOTLESS` env overrides, and `socks5://`/`socks5h://` credential redaction.
- **Native-first lane shim & rootless zero-`sudo` mode**:
  - Self-contained `sethop-lane` shims on POSIX (`~/.local/bin/opencode` reading `state_dir/proxy.env`) and Windows (`%LOCALAPPDATA%\sethop\opencode.cmd`), making `openhop.cfd` archives optional (`--legacy-openhop` / `-LegacyOpenhop`).
  - Added `--rootless`, `--backend <warp|proxy|pool>`, and `--proxy <url>` flags (and PowerShell equivalents) to `installers/install.sh` and `installers/install.ps1`.
  - Rootless `toggle` and `uninstall` execute zero privileged (`sudo`/`warp-cli`/`systemctl`/firewall) commands even on hosts with legacy `openhop` installs present; legacy backups retain SHA-256 tamper verification.
- **Complete cross-platform error handling (`sethop/errors.py`)**:
  - Structured `SethopError` hierarchy (`ConfigError`, `ValidationError`, `NetworkError`, `BindError`, `PermissionDeniedError`, `NotFoundError`, `OperationTimeoutError`), cross-platform POSIX `errno` + Windows `winerror` translation (`translate_os_error`), and `is_client_disconnect()` handling.
  - `safe_print()` in `sethop/util.py` with ASCII glyph fallbacks for legacy Windows codepages (`cp1252`) and silent `BrokenPipeError` handling; `run_cmd*` catch `(OSError, ValueError, UnicodeError)`.
  - Top-level CLI error boundary in `sethop/cli.py` (structured `--json` error envelopes, clean stderr + hints, `SETHOP_DEBUG=1` tracebacks, exit `130` on `KeyboardInterrupt`, exit `0` on `BrokenPipeError`) and POSIX `SIGPIPE` handling in `sethop/__main__.py`.
  - Web backend (`sethop/web_server.py`) `_ReusableThreadingHTTPServer`, strict `Content-Length` / `64 KiB` body limit (`413`), malformed/non-object JSON rejection (`400`), client-disconnect suppression, bind error translation, and clean `500` envelopes without leaking secrets or tracebacks.
  - Web frontend (`sethop/web/app.js`) centralized `apiFetch()` with `12s` `AbortController` timeout, `401` handling, SSE disconnect warnings, and global `error` / `unhandledrejection` handlers.
  - Backend hardening: `_safe_future()` probe isolation + `collector.probe_errors` in `Snapshot`, `MetricsServer` / `LocalProxyServer` error boundaries and `400` invalid `Content-Length`, SOCKS5 IDNA/port validation, and resilient `NativeGuard.tick()`.

### Changed
- **Internal consolidation & additive observability**:
  - Extracted shared PID/daemon helpers (`is_pid_alive`, `read_pid_state`, `write_pid_state`, `remove_pid_state`, `spawn_detached_python`) into `sethop/util.py` and replaced copies in `router.py` and `web_server.py`.
  - Deduplicated `heal.is_ip_burnt()` to delegate to `router.is_burnt()`.
  - Added additive `Snapshot.backend` metadata (`name`, `rootless`, `shim_kind`, `pool_healthy`, `pool_total`, `active_endpoint`, `proxy_daemon_running`), `HealPolicy` gating for non-WARP/rootless modes, Prometheus gauges (`sethop_backend_info`, `sethop_pool_endpoints_healthy`, `sethop_pool_endpoints_total`), and TUI/Web backend/rootless/pool badges.

## [1.8.1] - 2026-12-29

### Fixed
- `sethop/web/style.css`: added `[hidden] { display: none !important; }` so `.pill`/`.btn` display rules never override the HTML `hidden` attribute (fixes `read-only` pill and `copy` button appearing while hidden).
- `sethop/web/app.js`: stopped the SSE reconnect loop on HTTP `401` and showed a clear `"Unauthorized — open the tokenized URL from 'sethop web url' or run 'sethop web --open'."` banner.
- `sethop/web_server.py`: persisted the per-user loopback auth token in `state_dir/web.token` (`0600` on POSIX) and added `Max-Age=2592000` (30 days) to the `HttpOnly; SameSite=Strict` `sethop_token` cookie so authenticated browser tabs survive both server and browser restarts.

## [1.8.0] - 2026-12-29

### Added
- **Unified `sethop` CLI**:
  - Running bare `sethop` (no subcommand) now launches the interactive TUI dashboard directly; added `sethop dash` (aliases `tui`, `dashboard`), `sethop watch [SEC]`, `sethop metrics [--bind HOST:PORT]`, and `sethop agent`.
  - `sethop-dash` remains installed and fully functional as a backwards-compatible alias.
- **Native fast hop & guard (`sethop/router.py`)**:
  - `BurntPool` with normalized IPv6 `/64` prefix keys, UTC reset expiry, legacy 4-hextet compatibility, and oldest-prefix recycling when all retries return burnt IPs.
  - `run_native_hop()` enforcing `MASQUE` + proxy mode, pausing `opencode-unlimited-keeper.service` & stopping `warp-taskbar.service` (restoring the keeper in `finally`), `0.5s` readiness polling, HTTPS reachability verification to `https://opencode.ai`, `drafts.sqlite` clearing, and detached auto-resume for stuck OpenCode sessions.
  - `NativeGuard` daemon (`sethop guard start|stop|status [--foreground] [--json]`) with `1.5s` log polling and concurrent POSIX `fcntl.flock` locking on `HistoryStore.append()`.
  - CLI subcommand `sethop hop [--no-resume] [--no-verify-opencode] [--json]` and `[router]` config section (`native_hop`, `verify_opencode`, `auto_resume`, `connect_timeout`, `poll_interval`, `cooldown_seconds`, `hunt_gap_seconds`).
  - Wired native hop into TUI `[h] Hop` and Web **hop (verified)**.
- **Unified usage tracking (`sethop/usage.py`)**:
  - Read-only `opencode.db` (`mode=ro`) aggregation (sessions, assistant messages, input/output/reasoning/cache tokens, estimated cost, top models, daily chart) combined with routing metrics (hops, success rate, unique IPs/`/64`s, colos, avg minutes between hops, tunnel connected time) and efficiency metrics (`tokens_per_hop`, `messages_per_hop`, `quota_hits_per_100k_tokens`).
  - Surfaced via `sethop usage [--days N] [--json]`, TUI `[a] Stats`, Web `GET /api/usage?days=...` + **Usage tracking** card (7d/30d selector, daily token chart, top models), and Prometheus `/metrics` gauges (`sethop_usage_*`).
- **Daemonized web dashboard lifecycle**:
  - `sethop web [start|stop|status|url] [--bind] [--open] [--foreground] [--json]` and `sethop-dash --web` / `--web-stop` / `--web-status` / `--foreground` detach in the background by default, reuse an already-running instance without `writer.lock` contention, and allow closing the terminal immediately.
  - Added `GET /api/health`, `POST /api/action/shutdown`, stale PID cleanup via `web.json`, an in-page **stop** button in the web UI topbar, and a native guard start/stop toggle in the web UI.

### Changed
- Safe self-healing is now enabled by default (`heal.enabled = true`, strictly gated to `unlimited` mode only) with faster hop defaults (`hop_max_retries = 5`, `hop_backoff_base = 1.0`, `hop_backoff_cap = 10.0`), a new `masque_drift` healing rule, and `warp-taskbar.service` suppression in `HealEngine._run_fix_proxy()`.

## [1.7.0] - 2026-12-29

### Added
- Local-only **pixel-cyber web dashboard** (`sethop web` / `sethop-dash --web[=HOST:PORT] [--open]`):
  - Zero extra dependencies (`http.server.ThreadingHTTPServer` + SSE live stream + offline vanilla HTML/CSS/JS under `sethop/web/`).
  - Full `sethop-dash` feature parity across Linux, macOS, and Windows: Overview, Analytics (24h quota-hit chart, hop median/p95/success rate, burnt blocks, reset countdown), Logs (Activity + OpenCode tail, search, follow-tail, copy), Diagnostics (mode-aware firewall, leak, TLS, endpoint benchmark + copyable manual command), Last Output, verified Hop, Doctor, Toggle, Connect/Disconnect, Fix proxy, Start/Stop services, redacted `.zip` Report download, themes (`dark`, `light`, `high-contrast`, `mono`), CRT scanline toggle, confirm modals, and masked sudo password modal (Linux/macOS).
  - Security: loopback-only default (`127.0.0.1:9190`), per-session random token (`HttpOnly; SameSite=Strict` cookie exchange), `Origin` CSRF validation on `POST`, never stores passwords/secrets.
- Updated `scripts/generate_release.py`, `sethop/install.py`, and `pyproject.toml` to bundle/verify `sethop/web/*`.

## [1.6.6] - 2026-12-29

### Fixed
- `sethop/diagnostics.py`: skip `OUC_LEAKGUARD` check with an informational message in `WarpProxy` mode or when `/etc/opencode-unlimited-vps.flag` is present (matching upstream `warp-keeper.sh`, which intentionally removes/skips `OUC_LEAKGUARD` outside full TUN `warp` mode).

## [1.6.5] - 2026-12-29

### Fixed
- `sethop/diagnostics.py`:
  - `endpoint_benchmark`: probe TCP `:443` on default WARP `:2408` candidate IPs (since `:2408` speaks UDP and drops TCP SYN) and report `skip` rather than a noisy `warn` if no candidate responds.
  - `check_firewall`: when `OUC_LEAKGUARD` is missing on Linux, check non-privileged `systemctl is-active opencode-unlimited-keeper.service` and `nft list tables` to distinguish inactive keeper / `nftables` hosts from a hard failure (zero new sudoers entries).

## [1.6.4] - 2026-12-29

### Fixed
- Cross-platform parity across Linux, macOS, and Windows:
  - `sethop/heal.py`: added macOS `launchd` (`launchctl kickstart -k`) and Windows `openhop` / `warp-svc` (`sc start warp-svc`) monitoring and restart support in `HealPolicy` and `HealEngine`.
  - `sethop/diagnostics.py`: added read-only macOS `pfctl -s info` and Windows `netsh advfirewall` checks, platform-aware `format_endpoint_command()`, and direct (no-`sudo`) `apply_endpoint_interactive()` on Windows.
  - `sethop/dashboard/app.py`: enabled sudo password popup retry on both Linux and macOS (toggle, fix proxy, start/stop services, diagnostics), and added clear missing-`openhop.exe` / elevation hints on Windows.
  - `sethop/install.py`: updated `_windows_cmd_launcher()` to prefer `py -3` and skip Microsoft Store `WindowsApps` Python aliases.

## [1.6.3] - 2026-12-29

### Added
- Reusable centered masked password popup modal (`PasswordPromptState` + `overlay_password_popup`) in `sethop/dashboard/` with hidden `•` input, key interception, retry counter, and immediate in-memory wipe.
- `run_cmd_stdin()`, `is_sudo_password_required()`, and `is_sudo_incorrect_password()` helpers in `sethop/util.py`.
- Wired the sudo password popup across starting/stopping services (`keeper`), mode toggling (`toggle.sh`), `fix_proxy`, and deep diagnostics firewall checks (`sudo -n` always tried first).

## [1.6.2] - 2026-12-29

### Fixed
- Fixed `AttributeError: 'Collector' object has no attribute 'rotation_count'` when migrating a legacy `sethop-dash/state.json` on first run (moved `self._persist_state()` after attribute initialization in `Collector.__init__`).

## [1.6.1] - 2026-12-29

### Added
- In-TUI deep diagnostics view (`[D]` / `Diag`) displaying read-only firewall, DNS/IPv6 leak, TLS, and endpoint benchmark checks with `[y]` copy for manual endpoint command.
- In-TUI redacted report export (`[E]` / `Report`) saving a `.zip` bundle to `state_dir` without uploading.
- Action bar buttons for `Diag` and `Report`, and help screen updates.

### Fixed
- Wired manual TUI `action_hop()` to `run_verified_hop()` with retry backoff and burnt `/64` prefix rejection.
- Restored macOS `launchd` (`launchctl bootstrap`/`bootout` with legacy fallback) in TUI `action_start_services()` / `action_stop_services()`.
- Restored stopping `warp-taskbar.service` on Linux and the 10s proxy-port listening verification loop in TUI `action_fix_proxy()`.

## [1.6.0] - 2026-12-29

### Added
- `pyproject.toml` with console entry points (`sethop`, `sethop-dash`) and Python 3.9+ metadata.
- Package-owned vs installer-owned detection (`sethop.install.is_package_owned`): package-manager installs refuse self-replacement on `sethop update` and verify only manifest-owned integration files.
- GitHub Actions release workflow (`.github/workflows/release.yml`) publishing versioned `.tar.gz`, `.zip`, and `SHA256SUMS` assets on tags.
- Packaging templates under `packaging/` for Homebrew, Scoop, winget, and AUR.
- Documentation updates for modern `launchctl bootstrap/bootout`, XDG/Windows paths, and new CLI/config/observability features.

## [1.5.0] - 2026-12-29

### Added
- `sethop/platform_checks.py` with pure helpers for apt deb822 vs legacy `.list` resolution, derivative codename validation, Windows Store `WindowsApps` Python stub detection, and WSL/non-systemd routing diagnostics.
- Linux installer (`installers/install.sh`): deb822 `.sources` support on Debian 12+ / Ubuntu 22.04+, `UBUNTU_CODENAME` resolution without silent `bookworm` fallback, non-systemd/WSL `--account`/`--no-warp` support, and timestamped `~/.local/state/sethop/install.log` with ERR trap.
- macOS installer: migrated to `launchctl bootstrap`/`bootout` with legacy fallback and added Gatekeeper quarantine guidance.
- Windows installer/uninstaller: skips Microsoft Store `WindowsApps` Python aliases, adds `winget` guidance, keeps `-Account`/`-NoWarp` strictly user-local, and registers/removes per-user `HKCU\...\Uninstall\sethop`.

## [1.4.0] - 2026-12-29

### Added
- Modular TUI package under `sethop/dashboard/` (`theme.py`, `widgets.py`, `input.py`, `views.py`, `render.py`, `agent.py`, `app.py`) with `dashboard/dashboard.py` kept as a thin compatibility entry point.
- Themes (`dark`, `light`, `high-contrast`, `mono`), `NO_COLOR` support, and Windows VT console detection.
- Log search (`/` + `n`/`N`), non-conflicting follow-tail toggle (`F`), argv-safe clipboard copy (`y` + OSC 52 fallback), panel focus borders (`[`/`]`), analytics view (`a`), and automatic `--once` fallback when `blessed` is unavailable.
- Explicit local-only `--agent` / `--attach` IPC over `0600` Unix socket (POSIX) or per-user token loopback TCP (Windows).
- Recursive `sethop/**/*.py` tracking in `scripts/generate_release.py` and directory creation in `sethop/install.py`.

## [1.3.0] - 2026-12-29

### Added
- `sethop/heal.py`: opt-in (`heal.enabled = false` default) self-healing watchdog policy engine (cooldowns, exponential backoff, hourly caps, circuit breaker, account-mode guard, exact sudoers-only commands) and verified hop retry engine with IPv6 `/64` burnt-prefix matching.
- `sethop/notify.py`: bounded async notification dispatcher supporting Linux `notify-send`, argv-safe macOS `osascript`, Windows PowerShell toast, and ntfy/Discord (`allowed_mentions` disabled)/Slack webhooks with URL redaction and per-event cooldowns.

## [1.2.0] - 2026-12-29

### Added
- `sethop/diagnostics.py`: read-only `OUC_LEAKGUARD` firewall inspection (exact `-nL` allow-listed calls), direct vs proxied `cdn-cgi/trace` DNS/IPv6 leak comparison, TLS reachability check to `opencode.ai:443` through local proxy, WARP endpoint latency benchmark, and foreground-only interactive `--apply-endpoint`.
- `sethop/report.py`: redacted `.zip`/`.tar.gz` diagnostics bundle export (`sethop report`) scrubbing webhook URLs, API keys, tokens, cookies, query strings, usernames, home paths, and IPs.
- CLI subcommands: `sethop diagnostics` and `sethop report`.

## [1.1.0] - 2026-12-29

### Added
- `sethop/toml_compat.py` (stdlib `tomllib` on 3.11+, strict line-numbered subset parser on 3.9/3.10) and `sethop/config.py` (schema, named profiles, precedence, validation, secret redaction).
- `sethop/logscan.py`: incremental quota-log scanner tracking file ID, byte offset, partial lines, rotation, truncation, and restart deduplication.
- `sethop/history.py`: size-rotated JSONL history store, legacy `dashboard-state.json` migration, and analytics/reset countdown.
- `sethop/probes.py` and `sethop/collector.py`: parallel `ThreadPoolExecutor` collector with path/settings caching, single-writer advisory lock, and schema-versioned `Snapshot`.
- `sethop/metrics.py`: Prometheus exposition formatter and loopback `/metrics` + `/healthz` HTTP server.
- Headless dashboard flags (`--json`, `--watch`, `--metrics`) with zero `blessed` dependency.
- CLI subcommands: `sethop config show|validate`, `sethop history`, and `sethop stats`.

## [1.0.0]

- Initial cross-platform installer, mode switcher, narrowed sudoers allow-list, hash-verified updater/manifest, and interactive terminal dashboard.
