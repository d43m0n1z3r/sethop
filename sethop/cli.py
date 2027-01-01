"""Command-line interface for sethop (``python3 -m sethop``)."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import OPENHOP_VERSION, __version__
from .config import load_config
from .errors import (
    SethopError,
    format_exception_payload,
    is_client_disconnect,
    translate_os_error,
)
from .core import (
    default_user,
    detect_mode,
    detect_shim_kind,
    ensure_lane_shim,
    ensure_windows_shim,
    find_warp_cli,
    install_sudoers,
    launchd_load,
    launchd_unload,
    restore_opencode,
    stop_opencode_service,
    sudoers_contents,
    write_proxy_env,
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
    argv.extend([verb, unit])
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


def _effective_router_mode(paths: Paths, env: Optional[Mapping[str, str]] = None) -> Tuple[str, bool, str]:
    """Return (backend, rootless, proxy_url) from config + manifest + env."""
    cfg = load_config(paths=paths, env=env)
    manifest = load_manifest(paths)
    backend = str(cfg.get("router", "backend", "warp") or "warp").lower()
    if backend == "warp" and manifest.get("backend") in ("proxy", "pool") and not cfg.source_exists:
        backend = str(manifest["backend"])
    proxy_url = str(cfg.get("router", "proxy_url", "") or "").strip()
    rootless_cfg = bool(cfg.get("router", "rootless", False))
    manifest_rootless = bool(manifest.get("rootless", False))
    include_warp = bool(cfg.get("pool", "include_warp", True))
    rootless = rootless_cfg or manifest_rootless or (
        backend == "proxy" or (backend == "pool" and not include_warp)
    )
    if not proxy_url:
        if bool(cfg.get("proxy", "enabled", False)):
            host = str(cfg.get("proxy", "listen_host", "127.0.0.1") or "127.0.0.1")
            port = int(cfg.get("proxy", "listen_port", 41987) or 41987)
            proxy_url = f"http://{host}:{port}"
        else:
            host = str(cfg.get("collector", "proxy_host", "127.0.0.1") or "127.0.0.1")
            port = int(cfg.get("collector", "proxy_port", 40000) or 40000)
            proxy_url = f"http://{host}:{port}"
    return backend, rootless, proxy_url


def status_data(paths: Paths) -> Dict[str, Any]:
    from .desktop import detect_desktop

    manifest = load_manifest(paths)
    mode, detail = detect_mode(paths)
    if paths.platform == "windows":
        mode, detail = _windows_status(paths)
    backend, rootless, _ = _effective_router_mode(paths)
    upstream = manifest.get("upstream") or {}
    desktop_info = detect_desktop(paths, check_running=False)
    return {
        "sethop_version": __version__,
        "platform": paths.platform,
        "mode": mode,
        "mode_detail": detail,
        "backend": backend,
        "rootless": rootless,
        "shim_kind": detect_shim_kind(paths.opencode_shim),
        "installed": bool(manifest.get("files")),
        "installed_version": manifest.get("version"),
        "openhop_version": upstream.get("openhop_version"),
        "pinned_openhop_version": OPENHOP_VERSION,
        "manifest": str(paths.manifest_file),
        "share_dir": str(paths.share_dir),
        "cli_launcher": str(paths.cli_launcher),
        "desktop": desktop_info.to_dict(),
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
    if paths.opencode_shim.exists():
        return "unlimited", "native opencode.cmd shim"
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
    desk = data.get("desktop") or {}
    if desk.get("installed"):
        info(f"desktop: {desk.get('detail', 'installed')}")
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
    backend, rootless, proxy_url = _effective_router_mode(paths, env)
    cfg = load_config(paths=paths, env=env)
    if rootless or backend in ("proxy", "pool"):
        heading(
            f"sethop · switching to unlimited mode ({backend}, rootless)",
            f"Native lane shim -> {proxy_url}",
        )
        manifest = load_manifest(paths)
        ok_shim, msg = ensure_lane_shim(
            paths,
            manifest,
            dry_run=dry_run,
            native=True,
            proxy_url=proxy_url,
        )
        if not ok_shim:
            bad(msg)
            return 1
        if not dry_run:
            write_proxy_env(paths, proxy_url)
            manifest["backend"] = backend
            manifest["rootless"] = True
            save_manifest(paths, manifest)
        ok(msg)
        if bool(cfg.get("proxy", "enabled", False)):
            if dry_run:
                say("Would start local sethop proxy daemon")
            else:
                from .proxy import start_proxy_daemon

                rc, st = start_proxy_daemon(paths)
                if rc == 0:
                    ok(f"Local proxy daemon running (PID {st.get('pid')})")
                else:
                    warn(str(st.get("error") or "could not start local proxy daemon"))
        svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
        if svc_count > 0:
            ok(svc_msg)
        _sync_desktop_on_toggle(paths, cfg, manifest, unlimited=True, proxy_url=proxy_url, runner=runner, env=env, dry_run=dry_run)
        heading("Unlimited mode active (rootless)", "Zero sudo — run opencode normally")
        return 0

    heading("sethop · switching to unlimited mode", "WARP + lane shim + automatic rotation")
    if not find_warp_cli(env):
        bad("warp-cli not installed — run installers/install.sh first")
        return 1
    ok(f"warp-cli found ({find_warp_cli(env)})")
    use_legacy = _openhop_present(paths) and paths.zen_lane_script.is_file()
    if use_legacy:
        ok("openhop installation found")
    else:
        info("using native sethop lane shim (no openhop archive required)")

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
    ok_shim, msg = ensure_lane_shim(
        paths,
        manifest,
        dry_run=dry_run,
        native=not use_legacy,
        proxy_url=proxy_url if not use_legacy else None,
    )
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

    svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
    if svc_count > 0:
        ok(svc_msg)
    _sync_desktop_on_toggle(paths, cfg, manifest, unlimited=True, proxy_url=proxy_url, runner=runner, env=env, dry_run=dry_run)

    heading("Unlimited mode active", "Run opencode normally — auto-rotation is enabled")
    return 0


def _toggle_account_posix(
    paths: Paths,
    runner: Optional[Callable[..., Tuple]],
    priv_runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> int:
    backend, rootless, _ = _effective_router_mode(paths, env)
    heading("sethop · switching to account mode", "Direct connection — routing disabled")
    if dry_run:
        say("Would stop local sethop proxy / guard daemons (if running)")
    else:
        from .router import stop_guard_daemon

        stop_guard_daemon(paths)
        try:
            from .proxy import stop_proxy_daemon

            stop_proxy_daemon(paths)
        except ImportError:
            pass

    if rootless or backend in ("proxy", "pool"):
        pass
    elif paths.platform == "macos":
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

    svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
    if svc_count > 0:
        ok(svc_msg)
    cfg = load_config(paths=paths, env=env)
    _sync_desktop_on_toggle(paths, cfg, manifest, unlimited=False, proxy_url=None, runner=runner, env=env, dry_run=dry_run)

    heading("Account mode active", "opencode now connects directly without routing")
    return 0


def _sync_desktop_on_toggle(
    paths: Paths,
    cfg: Any,
    manifest: Optional[Dict[str, Any]],
    *,
    unlimited: bool,
    proxy_url: Optional[str],
    runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> None:
    """Keep OpenCode Desktop wrapper in sync during `sethop toggle`."""
    from .desktop import detect_desktop, disable_desktop, enable_desktop, restart_desktop

    info_d = detect_desktop(paths, env=env, runner=runner, check_running=not dry_run, config=cfg)
    if not info_d.installed:
        return
    if unlimited:
        if not bool(cfg.get("desktop", "enabled", True)):
            return
        ok_d, msg_d = enable_desktop(
            paths,
            manifest,
            proxy_url=proxy_url,
            install_commands=bool(cfg.get("desktop", "install_commands", True)),
            dry_run=dry_run,
            env=env,
            runner=runner or run_cmd,
            config=cfg,
        )
        if ok_d:
            if dry_run:
                say(msg_d)
            else:
                ok(msg_d)
                if manifest is not None:
                    save_manifest(paths, manifest)
        else:
            warn(msg_d)
    else:
        if not info_d.wrapped:
            return
        ok_d, msg_d = disable_desktop(
            paths,
            manifest,
            keep_commands=True,
            dry_run=dry_run,
            env=env,
            runner=runner or run_cmd,
        )
        if ok_d:
            say(msg_d) if dry_run else ok(msg_d)
        else:
            warn(msg_d)

    if not dry_run and info_d.running:
        if bool(cfg.get("desktop", "auto_restart_on_toggle", False)):
            ok_r, msg_r = restart_desktop(
                paths,
                routed=unlimited,
                runner=runner or run_cmd,
                env=env,
                config=cfg,
            )
            ok(msg_r) if ok_r else warn(msg_r)
        else:
            info("OpenCode Desktop is running — restart to apply new mode: sethop desktop restart")


def _toggle_windows(
    paths: Paths,
    mode: str,
    runner: Optional[Callable[..., Tuple]],
    env: Mapping[str, str],
    dry_run: bool,
) -> int:
    backend, rootless, proxy_url = _effective_router_mode(paths, env)
    exe = paths.openhop_exe
    if mode == "unlimited":
        if rootless or backend in ("proxy", "pool") or exe is None:
            heading(
                f"sethop · switching to unlimited mode ({backend}, native shim)",
                f"opencode.cmd -> {proxy_url}",
            )
            ok_shim, msg = ensure_windows_shim(paths, proxy_url=proxy_url, dry_run=dry_run)
            if not ok_shim:
                bad(msg)
                return 1
            ok(msg)
            svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
            if svc_count > 0:
                ok(svc_msg)
            cfg_w = load_config(paths=paths, env=env)
            _sync_desktop_on_toggle(paths, cfg_w, load_manifest(paths), unlimited=True, proxy_url=proxy_url, runner=runner, env=env, dry_run=dry_run)
            heading("Unlimited mode active", "Use OpenCode normally — proxy shim enabled")
            return 0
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
        svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
        if svc_count > 0:
            ok(svc_msg)
        cfg_w = load_config(paths=paths, env=env)
        _sync_desktop_on_toggle(paths, cfg_w, load_manifest(paths), unlimited=True, proxy_url=proxy_url, runner=runner, env=env, dry_run=dry_run)
        heading("Unlimited mode active", "Use OpenCode normally — auto-rotation is enabled")
        return 0
    if mode == "account":
        heading("sethop · switching to account mode", "Direct connection — routing disabled")
        if dry_run:
            if paths.opencode_shim.exists():
                say(f"Would remove {paths.opencode_shim}")
            if exe is not None:
                say("Would stop openhop.exe")
        else:
            if paths.opencode_shim.exists():
                try:
                    paths.opencode_shim.unlink()
                    ok(f"Removed {paths.opencode_shim}")
                except OSError as exc:
                    warn(f"Could not remove {paths.opencode_shim}: {exc}")
            if exe is not None:
                rc, out, _, run_err = _call_runner(
                    runner, ["taskkill", "/IM", "openhop.exe", "/F"], env, timeout=15.0
                )
                if run_err:
                    warn(f"openhop could not be stopped: {run_err}")
                elif rc == 0:
                    ok("openhop stopped")
                else:
                    ok("openhop was not running")
        svc_count, svc_msg = stop_opencode_service(paths, runner=runner or run_cmd, env=env, dry_run=dry_run)
        if svc_count > 0:
            ok(svc_msg)
        cfg_w = load_config(paths=paths, env=env)
        _sync_desktop_on_toggle(paths, cfg_w, load_manifest(paths), unlimited=False, proxy_url=None, runner=runner, env=env, dry_run=dry_run)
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
    backend: Optional[str] = None,
    rootless: Optional[bool] = None,
) -> int:
    try:
        install_files(
            source,
            paths,
            mode=mode,
            skip_dashboard=skip_dashboard,
            dry_run=dry_run,
            backend=backend,
            rootless=rootless,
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


def cmd_usage(
    paths: Paths,
    days: int = 30,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .usage import compute_usage

    cfg = load_config(paths=paths, config_path=config_path, profile=profile)
    data = compute_usage(paths, config=cfg, days=days)
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    oc = data["opencode"]
    win = oc["window"]
    today = oc["today"]
    rt = data["routing"]
    eff = data["efficiency"]
    heading(f"sethop usage ({data['days']}d)", f"db: {'ok' if oc['available'] else 'unavailable'}")
    info(
        f"tokens ({data['days']}d): {win['tokens_total']:,} "
        f"(in {win['tokens_input']:,} · out {win['tokens_output']:,} · "
        f"reason {win['tokens_reasoning']:,} · cache r/w {win['tokens_cache_read']:,}/{win['tokens_cache_write']:,})"
    )
    info(
        f"today: {today['tokens_total']:,} tokens · {today['sessions']} sessions · "
        f"{today['messages']} assistant msgs · ${today['cost_usd']:.4f}"
    )
    info(
        f"window: {win['sessions']} sessions · {win['messages']} assistant msgs · "
        f"${win['cost_usd']:.4f} estimated"
    )
    info(
        f"routing: {rt['hops_window']} hops ({rt['hops_today']} today, "
        f"rate {rt['hop_success_rate_pct'] if rt['hop_success_rate_pct'] is not None else '—'}%) · "
        f"{rt['unique_egress_ips']} unique IPs · {rt['unique_prefixes']} /64s · "
        f"{rt['quota_hits_window']} quota walls"
    )
    if eff["tokens_per_hop"] is not None:
        info(
            f"efficiency: {eff['tokens_per_hop']:,} tok/hop · "
            f"{eff['messages_per_hop']} msgs/hop · "
            f"{eff['quota_hits_per_100k_tokens']} walls/100k tok"
        )
    if oc["models"]:
        info("top models:")
        for m in oc["models"][:5]:
            muted(f"  {m['model']}: {m['tokens_total']:,} tok · {m['sessions']} sessions · ${m['cost_usd']:.4f}")
    return 0


def cmd_hop(
    paths: Paths,
    *,
    auto_resume: bool = True,
    verify_opencode: bool = True,
    backend_name: Optional[str] = None,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .backends import BackendPool
    from .probes import resolve_runtime_paths
    from .router import BurntPool, run_native_hop

    cfg = load_config(paths=paths, config_path=config_path, profile=profile)
    resolved = resolve_runtime_paths(paths)
    pool: Optional[BackendPool] = None
    router_backend = str(cfg.get("router", "backend", "warp") or "warp").lower()
    if router_backend in ("pool", "proxy") or backend_name:
        burnt = BurntPool(paths.guard_state_file, reset_time_utc=str(cfg.get("quota", "reset_time_utc", "01:05")))
        pool = BackendPool.from_config(
            cfg,
            burnt_checker=burnt.is_burnt,
            burn_fn=burnt.burn,
            recycle_fn=burnt.recycle_oldest,
        )
    res = run_native_hop(
        paths=paths,
        warp_cli=resolved.warp_cli,
        hop_bin=resolved.hop_bin,
        proxy_host=str(cfg.get("collector", "proxy_host", "127.0.0.1")),
        proxy_port=int(cfg.get("collector", "proxy_port", 40000)),
        max_retries=int(cfg.get("heal", "hop_max_retries", 5)),
        backoff_base=float(cfg.get("heal", "hop_backoff_base", 1.0)),
        backoff_cap=float(cfg.get("heal", "hop_backoff_cap", 10.0)),
        connect_timeout=float(cfg.get("router", "connect_timeout", 18.0)),
        verify_opencode=verify_opencode,
        auto_resume=auto_resume,
        reset_time_utc=str(cfg.get("quota", "reset_time_utc", "01:05")),
        pool=pool,
        backend_name=backend_name,
    )
    store = HistoryStore(
        path=paths.history_file,
        enabled=bool(cfg.get("history", "enabled", True)),
        max_bytes=int(cfg.get("history", "max_bytes", 10 * 1024 * 1024)),
        max_files=int(cfg.get("history", "max_files", 5)),
        retention_days=int(cfg.get("history", "retention_days", 30)),
        writable=True,
    )
    store.append(
        "hop",
        {
            "ok": res.ok,
            "duration_s": round(res.duration_s, 3),
            "attempts": res.attempts,
            "pre_ip": res.pre_ip,
            "post_ip": res.post_ip,
            "colo": res.colo,
            "verified": res.ok,
            "opencode_ok": res.opencode_ok,
            "resumed_sessions": res.resumed_sessions,
            "burnt": res.burnt,
            "recycled_burnt": res.recycled_burnt,
            "error": res.error,
            "source": "cli",
        },
    )
    if as_json:
        print(json.dumps(res.to_dict(), indent=2, sort_keys=True))
    elif res.ok:
        extra = f" · {res.colo}" if res.colo else ""
        if res.resumed_sessions:
            extra += f" · resumed {res.resumed_sessions} chat(s)"
        ok(f"Hop verified: {res.pre_ip or '?'} -> {res.post_ip}{extra} in {res.duration_s:.1f}s ({res.attempts} attempt(s))")
    else:
        bad(f"Hop failed after {res.attempts} attempt(s): {res.error}")
    return 0 if res.ok else 1


def cmd_proxy(
    paths: Paths,
    action: str = "status",
    *,
    foreground: bool = False,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .proxy import proxy_daemon_status, serve_proxy, start_proxy_daemon, stop_proxy_daemon

    if action == "status":
        st = proxy_daemon_status(paths)
        if as_json:
            print(json.dumps(st, indent=2, sort_keys=True))
        elif st["running"]:
            rev = f", reverse :{st['reverse_port']}" if st.get("reverse_port") else ""
            ok(f"Local proxy running (PID {st['pid']}): {st['host']}:{st['port']}{rev}")
        else:
            muted("Local proxy daemon is not running")
        return 0 if st["running"] else 1
    if action == "stop":
        rc, msg = stop_proxy_daemon(paths)
        if as_json:
            print(json.dumps({"ok": rc == 0, "message": msg}, sort_keys=True))
        else:
            ok(msg)
        return rc
    if foreground:
        cfg = load_config(paths=paths, config_path=config_path, profile=profile)
        try:
            return serve_proxy(paths, cfg=cfg)
        except OSError as exc:
            err = translate_os_error(exc, "local proxy bind")
            if as_json:
                print(json.dumps(err.to_dict(), sort_keys=True))
            else:
                bad(err.message)
                if err.hint:
                    muted(f"hint: {err.hint}")
            return err.exit_code
    try:
        rc, st = start_proxy_daemon(paths, config_path=config_path, profile=profile)
    except (ValueError, OSError) as exc:
        rc, st = 1, {"ok": False, "running": False, "error": str(exc)}
    if as_json:
        print(json.dumps(st, indent=2, sort_keys=True))
    elif rc == 0:
        ok(f"Local proxy running (PID {st['pid']}): {st.get('host')}:{st.get('port')}")
        muted("Stop anytime with: sethop proxy stop")
    else:
        bad(str(st.get("error") or "failed to start local proxy daemon"))
    return rc


def cmd_pool(
    paths: Paths,
    action: str = "list",
    *,
    name: Optional[str] = None,
    ip: Optional[str] = None,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .backends import BackendPool
    from .router import BurntPool

    cfg = load_config(paths=paths, config_path=config_path, profile=profile)
    burnt = BurntPool(paths.guard_state_file, reset_time_utc=str(cfg.get("quota", "reset_time_utc", "01:05")))
    pool = BackendPool.from_config(
        cfg,
        burnt_checker=burnt.is_burnt,
        burn_fn=burnt.burn,
        recycle_fn=burnt.recycle_oldest,
    )
    if action == "test":
        results = pool.probe_all(timeout=float(cfg.get("collector", "egress_timeout", 4.0)))
        if as_json:
            print(json.dumps({"strategy": pool.strategy, "endpoints": results}, indent=2, sort_keys=True))
        else:
            for item in results:
                h = item["health"]
                marker = ok if h["healthy"] else bad
                lat = f"{h['latency_ms']}ms" if h.get("latency_ms") is not None else "n/a"
                marker(f"{item['name']} ({item['kind']}): {h.get('egress_ip') or 'unreachable'} · {lat}")
        return 0 if any(r["health"]["healthy"] for r in results) else 1
    if action == "switch":
        chosen = pool.switch_next(prefer_name=name)
        if chosen is None:
            bad("No endpoints configured")
            return 1
        data = {"ok": True, "active": chosen.name, "kind": chosen.kind}
        if as_json:
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            ok(f"Active endpoint: {chosen.name} ({chosen.kind})")
        return 0
    if action == "burn":
        target_name = name or (pool.active().name if pool.active() else "")
        key = pool.mark_burnt(target_name, egress_ip=ip or "")
        data = {"ok": bool(key or target_name), "backend": target_name, "burnt_key": key}
        if as_json:
            print(json.dumps(data, indent=2, sort_keys=True))
        else:
            ok(f"Marked burnt: {key or target_name}")
        return 0
    summary = pool.summary()
    if as_json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        heading(f"Egress pool ({summary['strategy']})", f"{summary['healthy']}/{summary['total']} healthy · active: {summary['active'] or 'none'}")
        for ep in summary["endpoints"]:
            muted(f"  {ep['name']} [{ep['kind']}] -> {ep['url']}")
    return 0


def cmd_guard(
    paths: Paths,
    action: str = "status",
    *,
    foreground: bool = False,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .router import NativeGuard, guard_daemon_status, start_guard_daemon, stop_guard_daemon

    if action == "status":
        st = guard_daemon_status(paths)
        if as_json:
            print(json.dumps(st, indent=2, sort_keys=True))
        elif st["running"]:
            ok(f"Native guard running (PID {st['pid']})")
        else:
            muted("Native guard is not running")
        return 0 if st["running"] else 1
    if action == "stop":
        rc, msg = stop_guard_daemon(paths)
        if as_json:
            print(json.dumps({"ok": rc == 0, "message": msg}, sort_keys=True))
        else:
            ok(msg)
        return rc
    if foreground:
        cfg = load_config(paths=paths, config_path=config_path, profile=profile)
        return NativeGuard(paths, config=cfg).run()
    rc, st = start_guard_daemon(paths, config_path=config_path, profile=profile)
    if as_json:
        print(json.dumps(st, indent=2, sort_keys=True))
    elif rc == 0:
        ok(f"Native guard running (PID {st['pid']})")
        muted("Stop anytime with: sethop guard stop")
    else:
        bad(str(st.get("error") or "failed to start native guard"))
    return rc


def cmd_web(
    paths: Paths,
    action: str = "start",
    *,
    bind: str = "127.0.0.1:9190",
    open_browser: bool = False,
    foreground: bool = False,
    refresh_interval: Optional[float] = None,
    theme: Optional[str] = None,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> int:
    from .web_server import serve_web, start_web_daemon, stop_web_daemon, web_daemon_status

    if action == "stop":
        rc, msg = stop_web_daemon(paths)
        if as_json:
            print(json.dumps({"ok": rc == 0, "message": msg}, sort_keys=True))
        else:
            ok(msg)
        return rc

    if action == "status":
        st = web_daemon_status(paths)
        if as_json:
            print(json.dumps(st, indent=2, sort_keys=True))
        elif st["running"]:
            ok(f"Web dashboard running (PID {st['pid']}): {st['url']}")
            muted("Stop anytime with: sethop web stop")
        else:
            muted("Web dashboard is not running")
        return 0 if st["running"] else 1

    if action == "url":
        st = web_daemon_status(paths)
        if st["running"] and st.get("url"):
            if as_json:
                print(json.dumps({"running": True, "url": st["url"]}, sort_keys=True))
            else:
                print(st["url"])
            return 0
        if as_json:
            print(json.dumps({"running": False, "url": None}, sort_keys=True))
        else:
            muted("Web dashboard is not running")
        return 1

    if foreground:
        from .collector import Collector

        cli_overrides: Dict[str, Any] = {}
        if refresh_interval is not None:
            cli_overrides.setdefault("collector", {})["refresh_interval"] = float(refresh_interval)
        if theme:
            cli_overrides.setdefault("ui", {})["theme"] = theme
        cfg = load_config(
            paths=paths,
            config_path=config_path,
            profile=profile,
            cli_overrides=cli_overrides or None,
        )
        with Collector(paths=paths, config=cfg, acquire_lock=True) as collector:
            if collector.read_only:
                warn(collector.writer_status)
            try:
                return serve_web(
                    collector,
                    bind=bind,
                    refresh_interval=refresh_interval,
                    open_browser=open_browser,
                    on_started=lambda url: info(f"Web dashboard ready: {url}"),
                )
            except (ValueError, OSError, SethopError) as exc:
                code, payload = format_exception_payload(exc)
                if as_json:
                    print(json.dumps(payload, sort_keys=True))
                else:
                    bad(str(payload.get("error") or exc))
                    if payload.get("hint"):
                        muted(f"hint: {payload['hint']}")
                return code

    try:
        rc, st = start_web_daemon(
            paths,
            bind=bind,
            refresh_interval=refresh_interval,
            open_browser=open_browser,
            config_path=config_path,
            profile=profile,
            theme=theme,
        )
    except (ValueError, OSError, SethopError) as exc:
        code, payload = format_exception_payload(exc)
        if as_json:
            print(json.dumps(payload, sort_keys=True))
        else:
            bad(str(payload.get("error") or exc))
            if payload.get("hint"):
                muted(f"hint: {payload['hint']}")
        return code
    if as_json:
        print(json.dumps(st, indent=2, sort_keys=True))
    elif rc == 0:
        if st.get("warning"):
            warn(str(st["warning"]))
        label = "already running" if st.get("reused") else "running in background"
        ok(f"Web dashboard {label} (PID {st['pid']}): {st['url']}")
        muted("You can close this terminal — stop anytime with: sethop web stop")
    else:
        bad(str(st.get("error") or "failed to start web dashboard"))
    return rc


def _dash_argv_from_args(args: argparse.Namespace) -> List[str]:
    dash_argv: List[str] = []
    if getattr(args, "once", False):
        dash_argv.append("--once")
    if getattr(args, "json", False):
        dash_argv.append("--json")
    watch = getattr(args, "watch", None)
    if watch is not None:
        if watch < 0:
            dash_argv.append("--watch")
        else:
            dash_argv.extend(["--watch", str(watch)])
    metrics = getattr(args, "metrics", None)
    if metrics is not None:
        dash_argv.extend(["--metrics", str(metrics)])
    web = getattr(args, "web", None)
    if web is not None:
        dash_argv.extend(["--web", str(web)])
    if getattr(args, "web_stop", False):
        dash_argv.append("--web-stop")
    if getattr(args, "web_status", False):
        dash_argv.append("--web-status")
    if getattr(args, "foreground", False):
        dash_argv.append("--foreground")
    if getattr(args, "open_browser", False):
        dash_argv.append("--open")
    if getattr(args, "agent", False):
        dash_argv.append("--agent")
    if getattr(args, "attach", False):
        dash_argv.append("--attach")
    refresh = getattr(args, "refresh", None)
    if refresh is not None:
        dash_argv.extend(["--refresh", str(refresh)])
    cfg = getattr(args, "config", None)
    if cfg is not None:
        dash_argv.extend(["--config", str(cfg)])
    profile = getattr(args, "profile", None)
    if profile:
        dash_argv.extend(["--profile", str(profile)])
    theme = getattr(args, "theme", None)
    if theme:
        dash_argv.extend(["--theme", str(theme)])
    if getattr(args, "no_color", False):
        dash_argv.append("--no-color")
    return dash_argv


def cmd_desktop(
    paths: Paths,
    action: str = "status",
    *,
    install_commands: bool = True,
    remove_commands: bool = False,
    routed: Optional[bool] = None,
    dry_run: bool = False,
    as_json: bool = False,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
    popen_fn: Optional[Callable[..., Any]] = None,
) -> int:
    from .desktop import (
        detect_desktop,
        disable_desktop,
        enable_desktop,
        install_opencode_commands,
        launch_desktop,
        remove_opencode_commands,
        restart_desktop,
    )

    env_map = dict(os.environ if env is None else env)
    cfg = load_config(paths=paths, config_path=config_path, profile=profile, env=env_map)

    if action == "status":
        d_info = detect_desktop(paths, env=env_map, runner=runner, check_running=True, config=cfg)
        payload = d_info.to_dict()
        if as_json:
            print(json.dumps(payload, indent=2, sort_keys=True))
            return 0
        heading("sethop desktop", f"platform: {paths.platform}")
        info(f"installed: {d_info.installed}")
        if d_info.binary_path:
            info(f"binary: {d_info.binary_path}")
        info(f"routing: {d_info.detail}")
        if d_info.launcher_path:
            info(f"launcher: {d_info.launcher_path}")
        info(f"slash commands: {'installed' if d_info.commands_installed else 'not installed'} ({d_info.commands_dir})")
        return 0

    if action == "enable":
        _, _, proxy_url = _effective_router_mode(paths, env_map)
        manifest = load_manifest(paths)
        ok_d, msg = enable_desktop(
            paths,
            manifest,
            proxy_url=proxy_url,
            install_commands=install_commands,
            dry_run=dry_run,
            env=env_map,
            runner=runner or run_cmd,
            config=cfg,
        )
        if ok_d and not dry_run:
            save_manifest(paths, manifest)
        if as_json:
            print(json.dumps({"ok": ok_d, "action": "enable", "message": msg}, sort_keys=True))
            return 0 if ok_d else 1
        (ok if ok_d else bad)(msg)
        return 0 if ok_d else 1

    if action == "disable":
        manifest = load_manifest(paths)
        ok_d, msg = disable_desktop(
            paths,
            manifest,
            keep_commands=not remove_commands,
            dry_run=dry_run,
            env=env_map,
            runner=runner or run_cmd,
        )
        if ok_d and not dry_run:
            save_manifest(paths, manifest)
        if as_json:
            print(json.dumps({"ok": ok_d, "action": "disable", "message": msg}, sort_keys=True))
            return 0 if ok_d else 1
        (ok if ok_d else bad)(msg)
        return 0 if ok_d else 1

    if action == "launch":
        ok_l, msg = launch_desktop(
            paths,
            routed=routed,
            runner=runner or run_cmd,
            env=env_map,
            popen_fn=popen_fn,
            dry_run=dry_run,
            config=cfg,
        )
        if as_json:
            print(json.dumps({"ok": ok_l, "action": "launch", "message": msg}, sort_keys=True))
            return 0 if ok_l else 1
        (ok if ok_l else bad)(msg)
        return 0 if ok_l else 1

    if action == "restart":
        ok_r, msg = restart_desktop(
            paths,
            routed=routed,
            runner=runner or run_cmd,
            env=env_map,
            popen_fn=popen_fn,
            dry_run=dry_run,
            config=cfg,
        )
        if as_json:
            print(json.dumps({"ok": ok_r, "action": "restart", "message": msg}, sort_keys=True))
            return 0 if ok_r else 1
        (ok if ok_r else bad)(msg)
        return 0 if ok_r else 1

    if action == "commands":
        if remove_commands:
            count, items = remove_opencode_commands(paths, dry_run=dry_run)
            msg = f"{'Would remove' if dry_run else 'Removed'} {count} managed slash command(s)"
        else:
            count, items = install_opencode_commands(paths, dry_run=dry_run)
            msg = f"{'Would install' if dry_run else 'Installed'} {count} managed slash command(s) in {paths.opencode_commands_dir}"
        if as_json:
            print(json.dumps({"ok": True, "action": "commands", "count": count, "files": [str(p) for p in items], "message": msg}, sort_keys=True))
            return 0
        ok(msg)
        return 0

    bad(f"unknown desktop action: {action}")
    return 2


def cmd_dash(dash_argv: Optional[List[str]] = None) -> int:
    from .dashboard.app import main as dash_main

    return dash_main(list(dash_argv) if dash_argv is not None else [])


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sethop",
        description=(
            "sethop CLI: interactive TUI dashboard (default when run with no subcommand), "
            "pixel-cyber web UI, fast hop/guard, usage analytics, diagnostics, and setup tools."
        ),
    )
    parser.add_argument("--version", action="version", version=f"sethop {__version__}")
    sub = parser.add_subparsers(dest="command", required=False)

    p_dash = sub.add_parser(
        "dash",
        aliases=["tui", "dashboard"],
        help="launch the interactive terminal dashboard (also the default when running bare `sethop`)",
    )
    p_dash.add_argument("--once", action="store_true", help="print a single status snapshot and exit")
    p_dash.add_argument("--json", action="store_true", help="print a schema-versioned JSON snapshot (no blessed)")
    p_dash.add_argument("--watch", nargs="?", const=-1.0, default=None, type=float, metavar="SEC", help="stream JSONL snapshots on stdout")
    p_dash.add_argument("--metrics", nargs="?", const="127.0.0.1:9100", default=None, metavar="HOST:PORT", help="serve Prometheus /metrics and /healthz")
    p_dash.add_argument("--web", nargs="?", const="127.0.0.1:9190", default=None, metavar="HOST:PORT", help="launch local web dashboard in background")
    p_dash.add_argument("--web-stop", action="store_true", help="stop the background local web dashboard")
    p_dash.add_argument("--web-status", action="store_true", help="show status and URL of the background local web dashboard")
    p_dash.add_argument("--foreground", action="store_true", help="keep --web running in the foreground instead of detaching")
    p_dash.add_argument("--open", action="store_true", dest="open_browser", help="open the local web dashboard URL in your default browser")
    p_dash.add_argument("--agent", action="store_true", help="run explicit local collector agent")
    p_dash.add_argument("--attach", action="store_true", help="attach TUI to a running local collector agent")
    p_dash.add_argument("--refresh", type=float, default=None, metavar="SEC", help="auto-refresh interval (1-30s)")
    p_dash.add_argument("--config", type=Path, default=None, help="path to config.toml override")
    p_dash.add_argument("--profile", default=None, help="named profile from config.toml to merge")
    p_dash.add_argument("--theme", choices=["dark", "light", "high-contrast", "mono"], default=None, help="UI theme override")
    p_dash.add_argument("--no-color", action="store_true", help="disable ANSI colors")

    p_watch = sub.add_parser("watch", help="stream JSONL collector snapshots on stdout")
    p_watch.add_argument("interval", nargs="?", default=None, type=float, metavar="SEC", help="polling interval in seconds")
    p_watch.add_argument("--config", type=Path, default=None, help="path to config.toml override")
    p_watch.add_argument("--profile", default=None, help="named profile from config.toml to merge")

    p_metrics = sub.add_parser("metrics", help="serve Prometheus /metrics and /healthz endpoint")
    p_metrics.add_argument("--bind", default="127.0.0.1:9100", metavar="HOST:PORT", help="bind address (default: 127.0.0.1:9100)")
    p_metrics.add_argument("--refresh", type=float, default=None, metavar="SEC", help="refresh interval override")
    p_metrics.add_argument("--config", type=Path, default=None, help="path to config.toml override")
    p_metrics.add_argument("--profile", default=None, help="named profile from config.toml to merge")

    p_agent = sub.add_parser("agent", help="run explicit local collector agent over Unix socket / token TCP")
    p_agent.add_argument("--refresh", type=float, default=None, metavar="SEC", help="refresh interval override")
    p_agent.add_argument("--config", type=Path, default=None, help="path to config.toml override")
    p_agent.add_argument("--profile", default=None, help="named profile from config.toml to merge")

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
    p_install.add_argument("--backend", choices=["warp", "proxy", "pool"], default=None)
    p_install.add_argument("--rootless", action="store_true", default=None)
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

    p_web = sub.add_parser("web", help="manage the local pixel-cyber web dashboard (detaches by default)")
    p_web.add_argument("web_action", nargs="?", choices=["start", "stop", "status", "url"], default="start")
    p_web.add_argument("--bind", default="127.0.0.1:9190", metavar="HOST:PORT", help="bind address (default: 127.0.0.1:9190)")
    p_web.add_argument("--open", action="store_true", dest="open_browser", help="open browser automatically")
    p_web.add_argument("--foreground", action="store_true", help="run in foreground instead of detaching")
    p_web.add_argument("--refresh", type=float, default=None, metavar="SEC", help="refresh interval override")
    p_web.add_argument("--theme", default=None, help="UI theme override")
    p_web.add_argument("--json", action="store_true", help="machine-readable output")
    p_web.add_argument("--config", type=Path, default=None)
    p_web.add_argument("--profile", default=None)

    p_usage = sub.add_parser("usage", help="show unified OpenCode AI + routing usage analytics")
    p_usage.add_argument("--days", type=int, default=30, help="window in days (default: 30)")
    p_usage.add_argument("--config", type=Path, default=None)
    p_usage.add_argument("--profile", default=None)
    p_usage.add_argument("--json", action="store_true")

    p_hop = sub.add_parser("hop", help="rotate to a verified fresh egress IP using native fast hop")
    p_hop.add_argument("--no-resume", action="store_true", help="skip auto-resuming stuck OpenCode chats")
    p_hop.add_argument("--no-verify-opencode", action="store_true", help="skip opencode.ai HTTPS readiness check")
    p_hop.add_argument("--backend", default=None, metavar="NAME", help="target backend name from [pool]")
    p_hop.add_argument("--config", type=Path, default=None)
    p_hop.add_argument("--profile", default=None)
    p_hop.add_argument("--json", action="store_true")

    p_proxy = sub.add_parser("proxy", help="manage the local stdlib CONNECT failover & reverse-retry proxy")
    p_proxy.add_argument("proxy_action", nargs="?", choices=["start", "stop", "status"], default="status")
    p_proxy.add_argument("--foreground", action="store_true", help="run in foreground instead of detaching")
    p_proxy.add_argument("--config", type=Path, default=None)
    p_proxy.add_argument("--profile", default=None)
    p_proxy.add_argument("--json", action="store_true")

    p_pool = sub.add_parser("pool", help="inspect, test, switch, or burn egress pool endpoints")
    p_pool.add_argument("pool_action", nargs="?", choices=["list", "test", "switch", "burn"], default="list")
    p_pool.add_argument("--name", default=None, help="endpoint name for switch/burn")
    p_pool.add_argument("--ip", default=None, help="IP/prefix to mark burnt")
    p_pool.add_argument("--config", type=Path, default=None)
    p_pool.add_argument("--profile", default=None)
    p_pool.add_argument("--json", action="store_true")

    p_guard = sub.add_parser("guard", help="manage the fast native Python quota guard daemon")
    p_guard.add_argument("guard_action", nargs="?", choices=["start", "stop", "status"], default="status")
    p_guard.add_argument("--foreground", action="store_true", help="run in foreground instead of detaching")
    p_guard.add_argument("--config", type=Path, default=None)
    p_guard.add_argument("--profile", default=None)
    p_guard.add_argument("--json", action="store_true")

    p_desk = sub.add_parser("desktop", help="integrate OpenCode Desktop with sethop routing and slash commands")
    p_desk.add_argument(
        "desktop_action",
        nargs="?",
        choices=["status", "enable", "disable", "launch", "restart", "commands"],
        default="status",
    )
    p_desk.add_argument("--no-commands", action="store_true", help="skip installing /sethop* slash commands on enable")
    p_desk.add_argument("--remove", action="store_true", dest="remove_commands", help="remove managed /sethop* slash commands")
    desk_mode = p_desk.add_mutually_exclusive_group()
    desk_mode.add_argument("--routed", action="store_true", help="force launching/restarting through sethop wrapper")
    desk_mode.add_argument("--direct", action="store_true", help="force launching/restarting directly without proxy")
    p_desk.add_argument("--dry-run", action="store_true")
    p_desk.add_argument("--config", type=Path, default=None)
    p_desk.add_argument("--profile", default=None)
    p_desk.add_argument("--json", action="store_true")
    return parser


def _paths_from_args(args) -> Paths:
    return Paths.resolve(config_path=getattr(args, "config", None))


def _wants_json(argv: Optional[Sequence[str]]) -> bool:
    tokens = sys.argv[1:] if argv is None else list(argv)
    return "--json" in tokens


def _emit_cli_error(exc: BaseException, *, as_json: bool) -> int:
    if is_client_disconnect(exc):
        return 0
    exit_code, payload = format_exception_payload(exc)
    if as_json:
        try:
            print(json.dumps(payload, sort_keys=True))
        except BrokenPipeError:
            return 0
    elif isinstance(exc, KeyboardInterrupt):
        warn("Interrupted")
    else:
        bad(str(payload.get("error") or exc))
        if payload.get("hint"):
            muted(f"hint: {payload['hint']}")
        if os.environ.get("SETHOP_DEBUG") == "1" and not isinstance(exc, (SethopError, ValueError)):
            traceback.print_exc(file=sys.stderr)
    return exit_code


def _dispatch(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        return cmd_dash([])
    if args.command in ("dash", "tui", "dashboard"):
        return cmd_dash(_dash_argv_from_args(args))
    if args.command == "watch":
        dash_argv = ["--watch"] if args.interval is None else ["--watch", str(args.interval)]
        if args.config is not None:
            dash_argv.extend(["--config", str(args.config)])
        if args.profile:
            dash_argv.extend(["--profile", str(args.profile)])
        return cmd_dash(dash_argv)
    if args.command == "metrics":
        dash_argv = ["--metrics", str(args.bind)]
        if args.refresh is not None:
            dash_argv.extend(["--refresh", str(args.refresh)])
        if args.config is not None:
            dash_argv.extend(["--config", str(args.config)])
        if args.profile:
            dash_argv.extend(["--profile", str(args.profile)])
        return cmd_dash(dash_argv)
    if args.command == "agent":
        dash_argv = ["--agent"]
        if args.refresh is not None:
            dash_argv.extend(["--refresh", str(args.refresh)])
        if args.config is not None:
            dash_argv.extend(["--config", str(args.config)])
        if args.profile:
            dash_argv.extend(["--profile", str(args.profile)])
        return cmd_dash(dash_argv)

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
            backend=args.backend,
            rootless=args.rootless,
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
        return cmd_web(
            _paths_from_args(args),
            action=args.web_action,
            bind=args.bind,
            open_browser=args.open_browser,
            foreground=args.foreground,
            refresh_interval=args.refresh,
            theme=args.theme,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "usage":
        return cmd_usage(
            _paths_from_args(args),
            days=args.days,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "hop":
        return cmd_hop(
            _paths_from_args(args),
            auto_resume=not args.no_resume,
            verify_opencode=not args.no_verify_opencode,
            backend_name=args.backend,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "proxy":
        return cmd_proxy(
            _paths_from_args(args),
            action=args.proxy_action,
            foreground=args.foreground,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "pool":
        return cmd_pool(
            _paths_from_args(args),
            action=args.pool_action,
            name=args.name,
            ip=args.ip,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "guard":
        return cmd_guard(
            _paths_from_args(args),
            action=args.guard_action,
            foreground=args.foreground,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    if args.command == "desktop":
        routed_opt: Optional[bool] = True if args.routed else (False if args.direct else None)
        return cmd_desktop(
            _paths_from_args(args),
            action=args.desktop_action,
            install_commands=not args.no_commands,
            remove_commands=args.remove_commands,
            routed=routed_opt,
            dry_run=args.dry_run,
            as_json=args.json,
            config_path=args.config,
            profile=args.profile,
        )
    parser.error(f"unknown command: {args.command}")
    return 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    as_json = _wants_json(argv)
    try:
        return _dispatch(argv)
    except SystemExit:
        raise
    except KeyboardInterrupt as exc:
        return _emit_cli_error(exc, as_json=as_json)
    except BrokenPipeError:
        return 0
    except BaseException as exc:
        if isinstance(exc, (GeneratorExit,)):
            raise
        return _emit_cli_error(exc, as_json=as_json)


__all__ = ["build_parser", "main"]
