"""Command-line interface for sethop (``python3 -m sethop``)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import OPENHOP_VERSION, __version__
from .config import load_config
from .core import (
    default_user,
    detect_mode,
    ensure_lane_shim,
    find_warp_cli,
    install_sudoers,
    launchd_load,
    launchd_unload,
    restore_opencode,
    sudoers_contents,
)
from .diagnostics import apply_endpoint_interactive, run_diagnostics
from .history import HistoryStore, compute_stats, load_state
from .report import build_report
from .install import install_files, update, verify_install
from .integrity import IntegrityError, verify_file
from .manifest import (
    file_entry,
    load_manifest,
    record_backup,
    record_extra_dir,
    save_manifest,
    set_manifest_files,
    utc_now,
)
from .paths import Paths
from .uninstall import uninstall
from .util import (
    bad,
    heading,
    info,
    make_priv_runner,
    muted,
    ok,
    run_cmd,
    say,
    sha256_file,
    warn,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _call_runner(
    runner: Optional[Callable[..., Tuple]],
    argv: Sequence[str],
    env: Mapping[str, str],
    timeout: float = 30.0,
) -> Tuple[Optional[int], str, str, Optional[str]]:
    fn = runner or run_cmd
    try:
        result = fn(list(argv), timeout=timeout, env=env)
    except TypeError:
        result = fn(list(argv))
    if len(result) == 4:
        return result
    rc, out, err = result  # type: ignore[misc]
    return rc, out, err, None


def _priv_runner(env: Mapping[str, str], priv_runner: Optional[Callable[..., Tuple]]):
    return priv_runner or make_priv_runner(dict(env))


def _service_cmd(
    verb: str,
    scope_user: bool,
    unit: str,
    env: Mapping[str, str],
    runner: Optional[Callable[..., Tuple]],
    priv_runner: Optional[Callable[..., Tuple]],
    *,
    privileged: bool,
) -> Tuple[Optional[int], str, str, Optional[str]]:
    systemctl = "systemctl"
    argv = [systemctl]
    if scope_user:
        argv.append("--user")
    argv.append(verb)
    if privileged:
        return _call_runner(_priv_runner(env, priv_runner), argv, env)
    return _call_runner(runner, argv, env)


def _openhop_present(paths: Paths) -> bool:
    if paths.platform == "windows":
        return paths.openhop_exe is not None
    candidates = [paths.openhop_data_dir]
    if paths.share_dir.is_dir():
        candidates.extend(paths.share_dir.glob("openhop-*"))
    candidates.append(paths.legacy_setup_dir)
    return any(p.exists() for p in candidates)


# ---------------------------------------------------------------------------
# status / version
# ---------------------------------------------------------------------------


def status_data(paths: Paths) -> Dict[str, Any]:
    manifest = load_manifest(paths)
    mode, detail = detect_mode(paths)
    if paths.platform == "windows":
        mode, detail = _windows_status(paths)
    upstream = manifest.get("upstream") or {}
    return {
        "sethop_version": __version__,
        "platform": paths.platform,
        "mode": mode,
        "mode_detail": detail,
        "installed": bool(manifest.get("files")),
        "installed_version": manifest.get("version"),
        "openhop_version": upstream.get("openhop_version"),
        "pinned_openhop_version": OPENHOP_VERSION,
        "manifest": str(paths.manifest_file),
        "share_dir": str(paths.share_dir),
        "cli_launcher": str(paths.cli_launcher),
    }


def _windows_status(
    paths: Paths,
    runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[str, str]:
    env = dict(os.environ if env is None else env)
    rc, out, _, run_err = _call_runner(
        runner, ["tasklist", "/FI", "IMAGENAME eq openhop.exe", "/NH"], env, timeout=8.0
    )
    running = not run_err and rc == 0 and "openhop.exe" in out.lower()
    if running:
        return "unlimited", "openhop.exe running"
    if paths.openhop_exe is not None:
        return "account", "openhop.exe present, not running"
    return "uninstalled", "openhop.exe not found"


def cmd_status(
    paths: Paths,
    as_json: bool = False,
    runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    data = status_data(paths)
    if paths.platform == "windows":
        mode, detail = _windows_status(paths, runner, env)
        data["mode"], data["mode_detail"] = mode, detail
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    heading(f"sethop {__version__}", f"platform: {paths.platform}")
    info(f"mode: {data['mode']} ({data['mode_detail']})")
    if data["installed"]:
        ok(f"installed: sethop {data['installed_version'] or 'unknown'} -> {paths.share_dir}")
    else:
        muted(f"not installed under {paths.share_dir}")
    info(f"pinned openhop: {OPENHOP_VERSION}")
    if data.get("openhop_version"):
        info(f"installed openhop: {data['openhop_version']}")
    info(f"manifest: {paths.manifest_file}")
    return 0


def cmd_version(as_json: bool = False) -> int:
    if as_json:
        print(json.dumps({"version": __version__, "openhop": OPENHOP_VERSION}, sort_keys=True))
    else:
        print(f"sethop {__version__} (openhop {OPENHOP_VERSION})")
    return 0


# ---------------------------------------------------------------------------
# toggle
# ---------------------------------------------------------------------------


def cmd_toggle(
    paths: Paths,
    mode: str,
    runner: Optional[Callable[..., Tuple]] = None,
    priv_runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
) -> int:
    env = dict(os.environ if env is None else env)

    if mode == "status":
        if paths.platform == "windows":
            cur, _ = _windows_status(paths, runner, env)
        else:
            cur, _ = detect_mode(paths)
        print(f"mode={cur} platform={paths.platform}")
        return 0

    if paths.platform == "windows":
        return _toggle_windows(paths, mode, runner, env, dry_run)

    if mode == "unlimited":
        return _toggle_unlimited_posix(
            paths, runner, priv_runner, env, dry_run
        )
    if mode == "account":
        return _toggle_account_posix(paths, runner, priv_runner, env, dry_run)
    bad(f"Invalid mode: {mode} (use 'unlimited', 'account', or 'status')")
    return 1


def _toggle_unlimited_posix(
    paths: Paths,
    runner: Optional[Callable[..., Tuple]],
    priv_runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> int:
    heading("sethop · switching to unlimited mode", "WARP + lane shim + automatic rotation")
    if not find_warp_cli(env):
        bad("warp-cli not installed — run installers/install.sh first")
        return 1
    ok(f"warp-cli found ({find_warp_cli(env)})")
    if not _openhop_present(paths):
        bad("openhop not installed — run installers/install.sh first")
        return 1
    ok("openhop installation found")

    if paths.platform == "linux" and not paths.sudoers_file.exists():
        from .util import run_cmd_attached

        rc, msg = install_sudoers(
            paths,
            runner=runner or run_cmd_attached,
            env=env,
            dry_run=dry_run,
        )
        if rc:
            ok(msg)
        else:
            warn(msg)

    manifest = load_manifest(paths)
    ok_shim, msg = ensure_lane_shim(paths, manifest, dry_run=dry_run)
    if ok_shim:
        if not dry_run:
            save_manifest(paths, manifest)
        ok(msg)
    else:
        warn(msg)

    if paths.platform == "macos":
        if not dry_run:
            loaded, msg = launchd_load(paths, env=dict(env))
            if loaded:
                ok(msg)
            else:
                bad(msg)
                return 1
        else:
            say("Would load launchd agent")
    else:
        if dry_run:
            say("Would disable warp-taskbar.service (if present)")
            say("Would set WARP tunnel protocol MASQUE")
            say("Would restart opencode-unlimited-keeper.service")
            say("Would restart opencode-unlimited-guard.service")
        else:
            _call_runner(
                runner,
                ["systemctl", "--user", "disable", "--now", "warp-taskbar.service"],
                env,
            )
            warp = find_warp_cli(env)
            if warp:
                _call_runner(
                    runner,
                    [warp, "--accept-tos", "tunnel", "protocol", "set", "MASQUE"],
                    env,
                )
            rc, _, _, _ = _service_cmd(
                "restart",
                False,
                "opencode-unlimited-keeper.service",
                env,
                runner,
                priv_runner,
                privileged=True,
            )
            if rc != 0:
                bad("Failed to restart opencode-unlimited-keeper.service")
                return 1
            ok("keeper service restarted")
            rc, _, _, _ = _service_cmd(
                "restart",
                True,
                "opencode-unlimited-guard.service",
                env,
                runner,
                priv_runner,
                privileged=False,
            )
            if rc != 0:
                bad("Failed to restart opencode-unlimited-guard.service")
                return 1
            ok("guard service restarted")

    heading("Unlimited mode active", "Run opencode normally — auto-rotation is enabled")
    return 0


def _toggle_account_posix(
    paths: Paths,
    runner: Optional[Callable[..., Tuple]],
    priv_runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> int:
    heading("sethop · switching to account mode", "Direct connection — routing disabled")
    if paths.platform == "macos":
        if dry_run:
            say("Would unload launchd agent")
        else:
            loaded, msg = launchd_unload(paths, env=dict(env))
            if loaded:
                ok(msg)
            else:
                warn(msg)
    else:
        if dry_run:
            say("Would stop opencode-unlimited-guard.service")
            say("Would stop opencode-unlimited-keeper.service")
        else:
            rc, _, _, _ = _service_cmd(
                "stop",
                True,
                "opencode-unlimited-guard.service",
                env,
                runner,
                priv_runner,
                privileged=False,
            )
            if rc == 0:
                ok("guard service stopped")
            else:
                warn("guard service was not running or user bus unavailable")
            rc, _, _, _ = _service_cmd(
                "stop",
                False,
                "opencode-unlimited-keeper.service",
                env,
                runner,
                priv_runner,
                privileged=True,
            )
            if rc == 0:
                ok("keeper service stopped")
            else:
                warn("keeper service could not be stopped (check sudo permissions)")

    manifest = load_manifest(paths)
    restored, msg = restore_opencode(paths, manifest, dry_run=dry_run)
    if not restored:
        bad(msg)
        return 1
    if "No lane shim" in msg:
        ok(msg)
    elif dry_run:
        say(msg)
    else:
        ok(msg)

    heading("Account mode active", "opencode now connects directly without routing")
    return 0


def _toggle_windows(
    paths: Paths,
    mode: str,
    runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> int:
    # Windows openhop.exe is the tray app; toggle starts/stops it.
    exe = paths.openhop_exe
    if mode == "unlimited":
        heading("sethop · switching to unlimited mode", "WARP + openhop + automatic rotation")
        if not find_warp_cli(env):
            # Keep parity with toggle.ps1: WARP must be installed.
            bad("Cloudflare WARP not found — run installers\\install.ps1 first")
            return 1
        if exe is None:
            bad("openhop.exe not found — run installers\\install.ps1 first")
            return 1
        if dry_run:
            say(f"Would restart {exe} --tray")
        else:
            _call_runner(runner, ["taskkill", "/IM", "openhop.exe", "/F"], env, timeout=15.0)
            rc, _, err, run_err = _call_runner(
                runner, [str(exe), "--tray"], env, timeout=20.0
            )
            # A tray app does not exit; treat a timeout/spawn as success if no
            # immediate launch error was reported.
            if run_err and "timed out" not in run_err:
                bad(f"Failed to start openhop: {run_err}")
                return 1
            if rc not in (0, None):
                bad(f"Failed to start openhop: {err.strip() or rc}")
                return 1
            ok("openhop started in tray")
        heading("Unlimited mode active", "Use OpenCode normally — auto-rotation is enabled")
        return 0
    if mode == "account":
        heading("sethop · switching to account mode", "Direct connection — routing disabled")
        if dry_run:
            say("Would stop openhop.exe")
        else:
            rc, out, _, run_err = _call_runner(
                runner, ["taskkill", "/IM", "openhop.exe", "/F"], env, timeout=15.0
            )
            if run_err:
                warn(f"openhop could not be stopped: {run_err}")
            elif rc == 0:
                ok("openhop stopped")
            else:
                ok("openhop was not running")
        heading("Account mode active", "OpenCode now connects directly without routing")
        return 0
    bad(f"Invalid mode: {mode} (use 'unlimited', 'account', or 'status')")
    return 1


# ---------------------------------------------------------------------------
# uninstall / update / verify
# ---------------------------------------------------------------------------


def cmd_uninstall(
    paths: Paths,
    dry_run: bool,
    yes: bool,
    keep_config: bool,
    purge: bool,
    runner: Optional[Callable[..., Tuple]] = None,
    priv_runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    return uninstall(
        paths,
        dry_run=dry_run,
        yes=yes,
        keep_config=keep_config,
        purge=purge,
        runner=runner,
        priv_runner=priv_runner,
        env=env,
    )


def cmd_update(
    paths: Paths,
    base_url: Optional[str] = None,
    check_only: bool = False,
    force: bool = False,
    dry_run: bool = False,
    fetcher=None,
) -> int:
    return update(
        paths,
        base_url=base_url,
        check_only=check_only,
        force=force,
        dry_run=dry_run,
        fetcher=fetcher,
    )


def cmd_verify(paths: Paths, as_json: bool = False) -> int:
    ok_install, issues = verify_install(paths)
    if as_json:
        print(json.dumps({"ok": ok_install, "issues": issues}, indent=2, sort_keys=True))
    elif ok_install:
        ok(f"Installed files match the manifest ({paths.share_dir})")
    else:
        for issue in issues:
            bad(issue)
    return 0 if ok_install else 1


# ---------------------------------------------------------------------------
# Installer helper commands
# ---------------------------------------------------------------------------


def cmd_install_files(
    paths: Paths,
    source: Path,
    mode: str,
    skip_dashboard: bool,
    dry_run: bool,
) -> int:
    try:
        install_files(
            source,
            paths,
            mode=mode,
            skip_dashboard=skip_dashboard,
            dry_run=dry_run,
        )
    except IntegrityError as exc:
        bad(f"Integrity check failed: {exc}")
        return 1
    except OSError as exc:
        bad(f"Install failed: {exc}")
        return 1
    return 0


def cmd_manifest_add_file(paths: Paths, file_path: Path, kind: str) -> int:
    if not (file_path.exists() or file_path.is_symlink()):
        bad(f"File not found: {file_path}")
        return 1
    manifest = load_manifest(paths)
    entries = [e for e in manifest.get("files", []) if isinstance(e, dict)]
    entries = [e for e in entries if e.get("path") != str(file_path)]
    entries.append(file_entry(file_path, kind))
    set_manifest_files(manifest, entries)
    save_manifest(paths, manifest)
    ok(f"Recorded {kind}: {file_path}")
    return 0


def cmd_manifest_add_dir(paths: Paths, directory: Path) -> int:
    manifest = load_manifest(paths)
    record_extra_dir(manifest, directory)
    save_manifest(paths, manifest)
    ok(f"Recorded directory for removal: {directory}")
    return 0


def cmd_manifest_record_backup(
    paths: Paths, original: Path, backup: Path, digest: Optional[str]
) -> int:
    if not backup.is_file():
        bad(f"Backup not found: {backup}")
        return 1
    manifest = load_manifest(paths)
    record_backup(manifest, original, backup, digest=digest)
    save_manifest(paths, manifest)
    ok(f"Recorded backup {backup} (original {original})")
    return 0


def cmd_manifest_update_meta(
    paths: Paths, mode: Optional[str], upstream_version: Optional[str]
) -> int:
    manifest = load_manifest(paths)
    if mode:
        manifest["mode"] = mode
    if upstream_version:
        manifest["upstream"] = {"openhop_version": upstream_version}
    manifest["updated_at"] = utc_now()
    save_manifest(paths, manifest)
    ok("Updated manifest metadata")
    return 0


def cmd_verify_file(file_path: Path, expected: Optional[str]) -> int:
    if expected is None:
        try:
            print(sha256_file(file_path))
        except OSError as exc:
            bad(f"Cannot read {file_path}: {exc}")
            return 1
        return 0
    try:
        verify_file(file_path, expected, str(file_path))
    except IntegrityError as exc:
        bad(str(exc))
        return 1
    except OSError as exc:
        bad(f"Cannot read {file_path}: {exc}")
        return 1
    ok(f"SHA-256 verified: {file_path}")
    return 0


def cmd_sudoers(
    paths: Paths,
    write: bool,
    user: Optional[str],
    dry_run: bool,
    runner=None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    env = dict(os.environ if env is None else env)
    if not write:
        from . import __version__ as ver
        from .core import find_ip6tables, find_iptables, find_systemctl

        text = sudoers_contents(
            user or default_user(),
            find_systemctl(env),
            find_warp_cli(env) or "/usr/bin/warp-cli",
            find_iptables(env),
            find_ip6tables(env),
            ver,
        )
        sys.stdout.write(text)
        return 0
    if runner is None:
        from .util import run_cmd_attached

        runner = run_cmd_attached
    done, msg = install_sudoers(
        paths, runner=runner, env=env, dry_run=dry_run, user=user
    )
    if done:
        ok(msg)
        return 0
    bad(msg)
    return 1


# ---------------------------------------------------------------------------
# config / history / stats
# ---------------------------------------------------------------------------


def cmd_config(
    paths: Paths,
    action: str,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    effective: bool = False,
    as_json: bool = False,
    redact: bool = True,
) -> int:
    result = load_config(paths=paths, config_path=config_path, profile=profile)
    if action == "validate":
        payload = {
            "ok": result.ok,
            "path": str(result.source_path),
            "exists": result.source_exists,
            "profile": result.profile,
            "errors": result.errors,
            "warnings": result.warnings,
        }
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            if result.source_exists:
                info(f"config: {result.source_path}")
            else:
                muted(f"no config file at {result.source_path} (using defaults)")
            if result.profile:
                info(f"profile: {result.profile}")
            for w in result.warnings:
                warn(w)
            for e in result.errors:
                bad(e)
            if result.ok:
                ok("Configuration is valid")
        return 0 if result.ok else 1

    # action == "show"
    data = result.effective(redact=redact) if (effective or redact) else result.data
    if as_json or True:
        # JSON output is canonical and unambiguous for effective config
        output = {
            "path": str(result.source_path),
            "exists": result.source_exists,
            "profile": result.profile,
            "warnings": result.warnings,
            "errors": result.errors,
            "config": data,
        }
        print(json.dumps(output if as_json else data, indent=2, sort_keys=True))
    return 0 if result.ok else 1


def _history_store(paths: Paths, config_path: Optional[Path], profile: Optional[str]) -> Tuple[HistoryStore, Any]:
    cfg = load_config(paths=paths, config_path=config_path, profile=profile)
    store = HistoryStore(
        path=paths.history_file,
        enabled=bool(cfg.get("history", "enabled", True)),
        max_bytes=int(cfg.get("history", "max_bytes", 10 * 1024 * 1024)),
        max_files=int(cfg.get("history", "max_files", 5)),
        retention_days=int(cfg.get("history", "retention_days", 30)),
        writable=False,
    )
    return store, cfg


def cmd_history(
    paths: Paths,
    limit: int = 50,
    event_type: Optional[str] = None,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    store, _ = _history_store(paths, config_path, profile)
    events = store.read_events(event_type=event_type, limit=limit)
    if as_json:
        print(json.dumps({"path": str(paths.history_file), "events": events}, indent=2, sort_keys=True))
        return 0
    if not events:
        muted(f"no history events found in {paths.history_file}")
        return 0
    for ev in events:
        ts = ev.get("ts", "")
        etype = ev.get("type", "event")
        data = ev.get("data", {})
        print(f"  {ts}  {etype:<18}  {json.dumps(data, sort_keys=True)}")
    return 0


def cmd_stats(
    paths: Paths,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    store, cfg = _history_store(paths, config_path, profile)
    events = store.read_events()
    reset_utc = str(cfg.get("quota", "reset_time_utc", "01:05"))
    stats = compute_stats(events, reset_time_utc=reset_utc)
    state, _ = load_state(paths)
    stats["rotation_count"] = int(state.get("rotation_count", 0) or 0)
    stats["last_hop_ts"] = state.get("last_hop_ts")
    if as_json:
        print(json.dumps(stats, indent=2, sort_keys=True))
        return 0
    heading("sethop stats", f"history: {paths.history_file}")
    hops = stats["hops"]
    qh = stats["quota_hits"]
    bb = stats["burnt_blocks"]
    rc = stats["reset_countdown"]
    info(
        f"hops: {hops['total']} (ok {hops['succeeded']}, failed {hops['failed']}, "
        f"rate {hops['success_rate_pct'] if hops['success_rate_pct'] is not None else '—'}%)"
    )
    if hops["duration_median_s"] is not None:
        info(f"hop duration: median {hops['duration_median_s']:.1f}s · p95 {hops['duration_p95_s']:.1f}s")
    info(f"quota hits: {qh['total']} total · {qh['last_24h']} last 24h ({qh['trend']})")
    if qh["sparkline_24h"]:
        info(f"quota 24h: {qh['sparkline_24h']}")
    info(f"burnt blocks: {bb['current']} current · peak {bb['peak']} · delta 24h {bb['delta_24h']:+d}")
    info(f"next reset ({reset_utc} UTC): {rc['formatted']} ({rc['next_reset_utc']})")
    return 0


# ---------------------------------------------------------------------------
# diagnostics / report
# ---------------------------------------------------------------------------


def cmd_diagnostics(
    paths: Paths,
    as_json: bool = False,
    skip_endpoints: bool = False,
    apply_endpoint: Optional[str] = None,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    env_map = dict(os.environ if env is None else env)
    if apply_endpoint is not None:
        if not sys.stdin.isatty():
            bad("--apply-endpoint requires an interactive foreground terminal")
            return 1
        applied, msg = apply_endpoint_interactive(apply_endpoint, env=env_map, platform=paths.platform)
        if applied:
            ok(msg)
            return 0
        bad(msg)
        return 1

    cfg = load_config(paths=paths, config_path=config_path, profile=profile, env=env_map)
    data = run_diagnostics(
        paths,
        proxy_host=str(cfg.get("collector", "proxy_host", "127.0.0.1")),
        proxy_port=int(cfg.get("collector", "proxy_port", 40000)),
        timeout=float(cfg.get("diagnostics", "timeout", 10.0)),
        endpoint_samples=int(cfg.get("diagnostics", "endpoint_samples", 3)),
        include_endpoints=not skip_endpoints,
        env=env_map,
    )
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True))
    else:
        heading(f"sethop diagnostics · {data['overall']}", f"platform: {data['platform']}")
        for check in data["checks"]:
            st = check["status"]
            lat = f" ({check['latency_ms']}ms)" if check.get("latency_ms") is not None else ""
            line = f"{check['name']}: {check['detail']}{lat}"
            if st == "ok":
                ok(line)
            elif st == "warn":
                warn(line)
            elif st == "fail":
                bad(line)
            else:
                muted(line)
            if check.get("hint"):
                muted(f"  hint: {check['hint']}")
    return 0 if data["overall"] != "fail" else 1


def cmd_report(
    paths: Paths,
    output: Optional[Path] = None,
    no_logs: bool = False,
    redact_ips: Optional[str] = None,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> int:
    env_map = dict(os.environ if env is None else env)
    cfg = load_config(paths=paths, config_path=config_path, profile=profile, env=env_map)
    result = build_report(
        paths,
        output_path=output,
        config=cfg,
        include_logs=not no_logs,
        redact_ips=redact_ips,
        env=env_map,
    )
    if as_json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        ok(f"Report written -> {result['path']} ({result['format']}, {len(result['files'])} files)")
        info("Privacy summary (never uploaded automatically):")
        for item in result["privacy"]["redacted_fields"]:
            muted(f"  redacted: {item}")
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sethop",
        description="sethop CLI: install, verify, update, toggle and uninstall sethop/openhop.",
    )
    parser.add_argument("--version", action="version", version=f"sethop {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="show mode, version and install status")
    p_status.add_argument("--json", action="store_true", help="machine-readable output")

    p_version = sub.add_parser("version", help="print version")
    p_version.add_argument("--json", action="store_true")

    p_toggle = sub.add_parser("toggle", help="switch between unlimited and account mode")
    p_toggle.add_argument("mode", choices=["unlimited", "account", "status"])
    p_toggle.add_argument("--dry-run", action="store_true")

    p_un = sub.add_parser("uninstall", help="remove sethop and restore opencode")
    p_un.add_argument("--dry-run", action="store_true", help="show what would be removed")
    p_un.add_argument("--yes", "-y", action="store_true", help="do not prompt")
    config_group = p_un.add_mutually_exclusive_group()
    config_group.add_argument("--keep-config", action="store_true", help="keep user config/state")
    config_group.add_argument("--purge", action="store_true", help="also remove all data/config dirs")

    p_update = sub.add_parser("update", help="verify and install a newer release")
    p_update.add_argument("--check", action="store_true", help="only check for updates")
    p_update.add_argument("--force", action="store_true", help="reinstall even if same version")
    p_update.add_argument("--dry-run", action="store_true", help="only download and verify")
    p_update.add_argument("--base-url", default=None, help="release base URL override")

    p_verify = sub.add_parser("verify", help="verify installed files against the manifest")
    p_verify.add_argument("--json", action="store_true")

    p_install = sub.add_parser("install-files", help="install verified files from a source tree")
    p_install.add_argument("--source", required=True, type=Path)
    p_install.add_argument("--mode", default="unlimited")
    p_install.add_argument("--skip-dashboard", action="store_true")
    p_install.add_argument("--dry-run", action="store_true")

    p_sudo = sub.add_parser("sudoers", help="print or install the narrowed sudoers rule")
    p_sudo.add_argument("--write", action="store_true", help="install to /etc/sudoers.d")
    p_sudo.add_argument("--user", default=None)
    p_sudo.add_argument("--dry-run", action="store_true")

    p_mf = sub.add_parser("manifest-add-file", help="record a file in the install manifest")
    p_mf.add_argument("--path", required=True, type=Path)
    p_mf.add_argument("--kind", default="file")

    p_md = sub.add_parser("manifest-add-dir", help="record a directory for removal")
    p_md.add_argument("--path", required=True, type=Path)

    p_mb = sub.add_parser(
        "manifest-record-backup", help="record a backup file and its hash"
    )
    p_mb.add_argument("--original", required=True, type=Path)
    p_mb.add_argument("--backup", required=True, type=Path)
    p_mb.add_argument("--sha256", default=None)

    p_mm = sub.add_parser("manifest-update-meta", help="update manifest metadata")
    p_mm.add_argument("--mode", default=None)
    p_mm.add_argument("--openhop-version", default=None)

    p_vf = sub.add_parser("verify-file", help="verify (or print) a file's SHA-256")
    p_vf.add_argument("--path", required=True, type=Path)
    p_vf.add_argument("--sha256", default=None)

    p_dm = sub.add_parser("detect-mode", help="print the detected mode")

    p_cfg = sub.add_parser("config", help="inspect or validate configuration")
    p_cfg.add_argument("action", choices=["show", "validate"])
    p_cfg.add_argument("--effective", action="store_true", help="show merged effective config")
    p_cfg.add_argument("--config", type=Path, default=None, help="config file path override")
    p_cfg.add_argument("--profile", default=None, help="named profile to merge")
    p_cfg.add_argument("--json", action="store_true", help="machine-readable output")

    p_hist = sub.add_parser("history", help="show recorded history events")
    p_hist.add_argument("--limit", type=int, default=50, help="maximum events to show")
    p_hist.add_argument("--type", dest="event_type", default=None, help="filter by event type")
    p_hist.add_argument("--config", type=Path, default=None)
    p_hist.add_argument("--profile", default=None)
    p_hist.add_argument("--json", action="store_true")

    p_stats = sub.add_parser("stats", help="show hop, quota-hit, and burnt-block analytics")
    p_stats.add_argument("--config", type=Path, default=None)
    p_stats.add_argument("--profile", default=None)
    p_stats.add_argument("--json", action="store_true")

    p_diag = sub.add_parser("diagnostics", help="run read-only firewall, leak, TLS, and endpoint checks")
    p_diag.add_argument("--skip-endpoints", action="store_true", help="skip WARP endpoint latency benchmark")
    p_diag.add_argument(
        "--apply-endpoint",
        default=None,
        metavar="IP:PORT",
        help="foreground interactive sudo command to set a WARP endpoint",
    )
    p_diag.add_argument("--config", type=Path, default=None)
    p_diag.add_argument("--profile", default=None)
    p_diag.add_argument("--json", action="store_true")

    p_rep = sub.add_parser("report", help="export a redacted diagnostics bundle (.zip or .tar.gz)")
    p_rep.add_argument("--output", "-o", type=Path, default=None, help="output archive path")
    p_rep.add_argument("--no-logs", action="store_true", help="exclude redacted log tails")
    p_rep.add_argument("--redact-ips", choices=["none", "partial", "full"], default=None)
    p_rep.add_argument("--config", type=Path, default=None)
    p_rep.add_argument("--profile", default=None)
    p_rep.add_argument("--json", action="store_true")

    p_web = sub.add_parser("web", help="launch the local pixel-cyber web dashboard")
    p_web.add_argument("--bind", default="127.0.0.1:9190", metavar="HOST:PORT", help="bind address (default: 127.0.0.1:9190)")
    p_web.add_argument("--open", action="store_true", dest="open_browser", help="open browser automatically")
    p_web.add_argument("--config", type=Path, default=None)
    p_web.add_argument("--profile", default=None)
    return parser


def _paths_from_args(args) -> Paths:
    return Paths.resolve(config_path=getattr(args, "config", None))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "status":
        return cmd_status(_paths_from_args(args), as_json=args.json)
    if args.command == "version":
        return cmd_version(as_json=args.json)
    if args.command == "toggle":
        return cmd_toggle(_paths_from_args(args), args.mode, dry_run=args.dry_run)
    if args.command == "uninstall":
        return cmd_uninstall(
            _paths_from_args(args),
            dry_run=args.dry_run,
            yes=args.yes,
            keep_config=args.keep_config,
            purge=args.purge,
        )
    if args.command == "update":
        return cmd_update(
            _paths_from_args(args),
            base_url=args.base_url,
            check_only=args.check,
            force=args.force,
            dry_run=args.dry_run,
        )
    if args.command == "verify":
        return cmd_verify(_paths_from_args(args), as_json=args.json)
    if args.command == "install-files":
        return cmd_install_files(
            _paths_from_args(args),
            source=args.source,
            mode=args.mode,
            skip_dashboard=args.skip_dashboard,
            dry_run=args.dry_run,
        )
    if args.command == "sudoers":
        return cmd_sudoers(
            _paths_from_args(args),
            write=args.write,
            user=args.user,
            dry_run=args.dry_run,
        )
    if args.command == "manifest-add-file":
        return cmd_manifest_add_file(_paths_from_args(args), args.path, args.kind)
    if args.command == "manifest-add-dir":
        return cmd_manifest_add_dir(_paths_from_args(args), args.path)
    if args.command == "manifest-record-backup":
        return cmd_manifest_record_backup(
            _paths_from_args(args), args.original, args.backup, args.sha256
        )
    if args.command == "manifest-update-meta":
        return cmd_manifest_update_meta(
            _paths_from_args(args), args.mode, args.openhop_version
        )
    if args.command == "verify-file":
        return cmd_verify_file(args.path, args.sha256)
    if args.command == "detect-mode":
        mode, detail = detect_mode(_paths_from_args(args))
        print(f"mode={mode} detail={detail}")
        return 0
    if args.command == "config":
        return cmd_config(
            _paths_from_args(args),
            action=args.action,
            config_path=args.config,
            profile=args.profile,
            effective=args.effective,
            as_json=args.json,
        )
    if args.command == "history":
        return cmd_history(
            _paths_from_args(args),
            limit=args.limit,
            event_type=args.event_type,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "stats":
        return cmd_stats(
            _paths_from_args(args),
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "diagnostics":
        return cmd_diagnostics(
            _paths_from_args(args),
            as_json=args.json,
            skip_endpoints=args.skip_endpoints,
            apply_endpoint=args.apply_endpoint,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "report":
        return cmd_report(
            _paths_from_args(args),
            output=args.output,
            no_logs=args.no_logs,
            redact_ips=args.redact_ips,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "web":
        from .collector import Collector
        from .web_server import serve_web

        paths = _paths_from_args(args)
        cfg = load_config(paths=paths, config_path=args.config, profile=args.profile)
        with Collector(paths=paths, config=cfg, acquire_lock=True) as collector:
            if collector.read_only:
                warn(collector.writer_status)
            return serve_web(
                collector,
                bind=args.bind,
                open_browser=args.open_browser,
                on_started=lambda url: info(f"Web dashboard ready: {url}"),
            )
    parser.error(f"unknown command: {args.command}")
    return 2


__all__ = ["build_parser", "main"]
