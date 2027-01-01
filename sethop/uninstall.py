"""Uninstall / rollback of a sethop installation.

Everything is driven by the install manifest when present, with a conservative
discovery fallback for older or interrupted installs. Service and firewall
cleanup are best-effort; the opencode entry point is restored from a verified
backup before any files are deleted.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .core import (
    detect_mode,
    find_ip6tables,
    find_iptables,
    find_sudo,
    find_systemctl,
    find_warp_cli,
    launchd_unload,
    restore_opencode,
)
from .manifest import load_manifest, save_manifest
from .paths import Paths
from .util import (
    bad,
    heading,
    info,
    is_root,
    make_priv_runner,
    muted,
    ok,
    run_cmd,
    say,
    warn,
)

LEGACY_BIN_TOOLS = ("opencode-unlimited-hop", "opencode-unlimited-doctor")
UPSTREAM_UNIT = "opencode-unlimited-keeper.service"
UPSTREAM_GUARD_UNIT = "opencode-unlimited-guard.service"
SUDOERS_HEADER = "# Managed by sethop"


# ---------------------------------------------------------------------------
# Small filesystem helpers
# ---------------------------------------------------------------------------


def _abs(path: Path) -> Path:
    return Path(os.path.abspath(str(path)))


def _within(path: Path, root: Path) -> bool:
    p = _abs(path)
    r = _abs(root)
    return p == r or r in p.parents


def _remove_file(path: Path) -> bool:
    """Remove a file or symlink. Returns True if something was removed."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
            return True
    except OSError:
        return False
    return False


def _remove_tree(path: Path) -> bool:
    if not (path.exists() or path.is_symlink()):
        return False
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        else:
            shutil.rmtree(path)
        return True
    except OSError:
        return False


def _remove_empty_dir(path: Path) -> bool:
    try:
        if path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
            path.rmdir()
            return True
    except OSError:
        pass
    return False


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------


class _Ctx:
    def __init__(
        self,
        paths: Paths,
        dry_run: bool,
        runner: Callable[..., Tuple],
        priv_runner: Optional[Callable[..., Tuple]],
        env: Mapping[str, str],
    ) -> None:
        self.paths = paths
        self.dry_run = dry_run
        self.runner = runner
        self.priv = priv_runner or make_priv_runner(env)
        self.env = env
        self.failures = 0
        self.opencode_restored = False

    def run(
        self,
        argv: Sequence[str],
        *,
        privileged: bool = False,
        timeout: float = 20.0,
    ) -> Tuple[Optional[int], str, str, Optional[str]]:
        fn = self.priv if privileged else self.runner
        try:
            result = fn(list(argv), timeout=timeout, env=self.env)
        except TypeError:
            result = fn(list(argv))
        if len(result) == 4:
            return result
        rc, out, err = result  # type: ignore[misc]
        return rc, out, err, None

    def step(self, message: str) -> None:
        if self.dry_run:
            say(f"Would {message}")
        else:
            ok(message)


def _is_our_sudoers(path: Path, manifest: Dict[str, Any]) -> bool:
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    text = raw.decode("utf-8", errors="ignore")
    if text.startswith(SUDOERS_HEADER):
        return True
    record = manifest.get("sudoers") or {}
    if record.get("path") == str(path) and record.get("sha256"):
        from .util import sha256_bytes

        if sha256_bytes(raw) == record["sha256"]:
            return True
    # Legacy sethop / upstream openhop allow-list at our dedicated path.
    if (
        "opencode-unlimited-keeper" in text
        or "OUC_LEAKGUARD" in text
        or ("/warp-cli" in text and "NOPASSWD" in text)
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Services / firewall
# ---------------------------------------------------------------------------


def _is_rootless_install(manifest: Dict[str, Any]) -> bool:
    if bool(manifest.get("rootless")):
        return True
    backend = str(manifest.get("backend") or "").lower()
    return backend in ("proxy", "pool") and not bool(manifest.get("sudoers"))


def _stop_services(ctx: _Ctx, *, rootless: bool = False) -> None:
    paths = ctx.paths
    if paths.platform == "linux":
        if rootless:
            # Rootless mode never installed privileged system units or iptables chains.
            if paths.guard_unit_file.exists():
                systemctl = find_systemctl(ctx.env)
                if systemctl:
                    ctx.step("stop and disable guard user service")
                    if not ctx.dry_run:
                        ctx.run([systemctl, "--user", "disable", "--now", UPSTREAM_GUARD_UNIT])
                ctx.step(f"remove {paths.guard_unit_file}")
                if not ctx.dry_run:
                    _remove_file(paths.guard_unit_file)
            return
        systemctl = find_systemctl(ctx.env)
        if systemctl:
            ctx.step("stop and disable guard user service")
            if not ctx.dry_run:
                rc, _, _, err = ctx.run(
                    [systemctl, "--user", "disable", "--now", UPSTREAM_GUARD_UNIT]
                )
                if rc != 0:
                    ctx.run([systemctl, "--user", "stop", UPSTREAM_GUARD_UNIT])
            ctx.step("stop and disable keeper system service")
            if not ctx.dry_run:
                rc, _, _, _ = ctx.run(
                    [systemctl, "disable", "--now", UPSTREAM_UNIT], privileged=True
                )
                if rc != 0:
                    ctx.run([systemctl, "stop", UPSTREAM_UNIT], privileged=True)
        if paths.guard_unit_file.exists():
            ctx.step(f"remove {paths.guard_unit_file}")
            if not ctx.dry_run:
                _remove_file(paths.guard_unit_file)
        if paths.keeper_unit_file.exists() or paths.keeper_path_bin.exists():
            ctx.step("remove keeper service unit and helper binary")
            if not ctx.dry_run:
                for target in (paths.keeper_unit_file, paths.keeper_path_bin):
                    if target.exists():
                        ctx.run(["rm", "-f", str(target)], privileged=True)
        if systemctl:
            if not ctx.dry_run:
                ctx.run([systemctl, "--user", "daemon-reload"])
                ctx.run([systemctl, "daemon-reload"], privileged=True)
        _remove_firewall_rules(ctx)
    elif paths.platform == "macos":
        plist = paths.launchd_plist
        ok_unload, msg = launchd_unload(
            paths, runner=ctx.runner, env=ctx.env, dry_run=ctx.dry_run
        )
        if ctx.dry_run:
            say("Would unload launchd agent (if loaded)")
        elif ok_unload:
            ok(msg)
        else:
            warn(msg)
        if plist.exists():
            ctx.step(f"remove {plist}")
            if not ctx.dry_run:
                _remove_file(plist)
    elif paths.platform == "windows":
        if paths.opencode_shim.exists():
            ctx.step(f"remove {paths.opencode_shim}")
            if not ctx.dry_run:
                _remove_file(paths.opencode_shim)
        if paths.openhop_exe is not None:
            ctx.step("stop openhop.exe")
            if not ctx.dry_run:
                ctx.run(["taskkill", "/IM", "openhop.exe", "/F"], timeout=15.0)


def _remove_firewall_rules(ctx: _Ctx) -> None:
    if ctx.paths.platform != "linux":
        return
    for tool, label in (
        (find_iptables(ctx.env), "iptables"),
        (find_ip6tables(ctx.env), "ip6tables"),
    ):
        if not tool:
            continue
        if ctx.dry_run:
            ctx.step(f"remove {label} kill-switch chain (if present)")
            continue
        # Only touch chains when they actually exist.
        rc, _, _, _ = ctx.run([tool, "-nL", "OUC_LEAKGUARD"], privileged=True)
        if rc != 0:
            continue
        ctx.step(f"remove {label} kill-switch chain")
        for args in (
            ["-D", "OUTPUT", "-j", "OUC_LEAKGUARD"],
            ["-F", "OUC_LEAKGUARD"],
            ["-X", "OUC_LEAKGUARD"],
        ):
            ctx.run([tool, *args], privileged=True)


def _disconnect_warp(ctx: _Ctx) -> None:
    warp = find_warp_cli(ctx.env)
    if not warp:
        return
    ctx.step("disconnect WARP tunnel (client left installed)")
    if ctx.dry_run:
        return
    rc, _, _, run_err = ctx.run([warp, "--accept-tos", "disconnect"])
    if run_err or rc != 0:
        ctx.run([warp, "--accept-tos", "disconnect"], privileged=True)


# ---------------------------------------------------------------------------
# Sudoers
# ---------------------------------------------------------------------------


def _remove_sudoers(ctx: _Ctx, manifest: Dict[str, Any]) -> None:
    path = ctx.paths.sudoers_file
    if not path.exists():
        return
    if not _is_our_sudoers(path, manifest):
        warn(f"Left {path} untouched (not created by this sethop install)")
        return
    ctx.step(f"remove sudoers rule {path}")
    if ctx.dry_run:
        return
    rc, _, err, run_err = ctx.run(["rm", "-f", str(path)], privileged=True)
    if run_err or rc != 0:
        ctx.failures += 1
        bad(f"Could not remove {path}: {run_err or err.strip() or rc}")


# ---------------------------------------------------------------------------
# File / directory cleanup
# ---------------------------------------------------------------------------


def _allowed_roots(paths: Paths) -> List[Path]:
    roots = [
        paths.share_dir,
        paths.bin_dir,
        paths.state_dir,
        paths.dashboard_state_dir,
        paths.manifest_file.parent,
        paths.legacy_setup_dir,
    ]
    # Manifest may record backup files (under the openhop data directory).
    roots.append(paths.openhop_data_dir)
    return roots


def _safe_to_remove(paths: Paths, path: Path) -> bool:
    return any(_within(path, root) for root in _allowed_roots(paths))


def _remove_manifest_files(ctx: _Ctx, manifest: Dict[str, Any]) -> None:
    seen = set()
    for entry in manifest.get("files", []):
        if not isinstance(entry, dict):
            continue
        raw = entry.get("path")
        if not raw or raw in seen:
            continue
        seen.add(raw)
        path = Path(raw)
        kind = entry.get("kind", "file")
        is_recorded_shortcut = kind == "shortcut" and path.suffix.lower() == ".lnk"
        if not _safe_to_remove(ctx.paths, path) and not is_recorded_shortcut:
            warn(f"Skipping unexpected manifest path: {path}")
            continue
        if path.exists() or path.is_symlink():
            ctx.step(f"remove {path}")
            if not ctx.dry_run and not _remove_file(path):
                ctx.failures += 1
                warn(f"Could not remove {path}")


def _discovery_files(paths: Paths) -> List[Path]:
    candidates: List[Path] = []
    share = paths.share_dir
    for name in (
        "dashboard.py",
        "release.json",
        "toggle.sh",
        "toggle.ps1",
        "uninstall.sh",
        "uninstall.ps1",
        "sethop.cmd",
        "sethop-dash.cmd",
        "dashboard-state.json",
    ):
        candidates.append(share / name)
    if paths.package_dir.is_dir():
        for p in sorted(paths.package_dir.rglob("*")):
            if p.is_file() or p.is_symlink():
                candidates.append(p)
    if paths.platform != "windows":
        candidates.extend(
            [
                paths.cli_launcher,
                paths.dashboard_launcher,
                paths.state_dir / "install-manifest.json",
            ]
        )
    else:
        for exe in paths.openhop_exe_candidates:
            candidates.append(exe)
        candidates.append(paths.home / "Desktop" / "openhop.lnk")
    return candidates


def _remove_discovery_files(ctx: _Ctx) -> None:
    for path in _discovery_files(ctx.paths):
        if not (path.exists() or path.is_symlink()):
            continue
        if not _safe_to_remove(ctx.paths, path) and not any(
            _within(path, root)
            for root in (ctx.paths.home / "Desktop", ctx.paths.local_appdata or ctx.paths.share_dir)
        ):
            continue
        ctx.step(f"remove {path}")
        if not ctx.dry_run:
            _remove_file(path)


def _cleanup_upstream(ctx: _Ctx, manifest: Dict[str, Any]) -> None:
    """Remove openhop's installed scripts/services payload.

    User configuration/state (guard blacklist, dashboard state) is kept when
    keep_config is set and wiped when purge is set.
    """
    paths = ctx.paths
    keep_config = bool(manifest.get("_keep_config"))
    purge = bool(manifest.get("_purge"))

    if paths.platform not in ("linux", "macos"):
        return

    # PATH helper symlinks created by openhop.
    for name in LEGACY_BIN_TOOLS:
        link = paths.bin_dir / name
        if link.exists() or link.is_symlink():
            ctx.step(f"remove {link}")
            if not ctx.dry_run:
                _remove_file(link)

    data_dir = paths.openhop_data_dir
    if data_dir.is_dir():
        # Scripts are code, always remove.
        for sub in (data_dir / "scripts",):
            if sub.is_dir():
                ctx.step(f"remove {sub}")
                if not ctx.dry_run:
                    _remove_tree(sub)
        guard_dir = data_dir / "guard"
        if guard_dir.is_dir():
            guardlib = guard_dir / "guardlib.py"
            if guardlib.exists():
                ctx.step(f"remove {guardlib}")
                if not ctx.dry_run:
                    _remove_file(guardlib)
            if not keep_config:
                for state_file in ("state.json", "guard.log"):
                    p = guard_dir / state_file
                    if p.exists():
                        ctx.step(f"remove {p}")
                        if not ctx.dry_run:
                            _remove_file(p)
                if not purge and not ctx.dry_run:
                    _remove_empty_dir(guard_dir)
        # Backups created by openhop / sethop shim toggles. Only delete them
        # after restore_opencode succeeded (or when no shim remains).
        for backup_name in ("real-opencode", "opencode.bak"):
            p = data_dir / backup_name
            if not p.exists():
                continue
            if keep_config:
                continue
            if ctx.opencode_restored or not _is_lane_shim_safe(paths.opencode_shim):
                ctx.step(f"remove backup {p}")
                if not ctx.dry_run:
                    _remove_file(p)
        vps_flag = data_dir / "vps.flag"
        if vps_flag.exists() and not keep_config and not ctx.dry_run:
            _remove_file(vps_flag)
        if purge:
            ctx.step(f"remove {data_dir}")
            if not ctx.dry_run:
                _remove_tree(data_dir)
        elif not keep_config and not ctx.dry_run:
            _remove_empty_dir(data_dir)

    # Also clean up sethop native backup & proxy.env after restore.
    if not keep_config:
        for native_state in (paths.proxy_env_file,):
            if native_state.exists():
                ctx.step(f"remove {native_state}")
                if not ctx.dry_run:
                    _remove_file(native_state)
        if paths.sethop_opencode_backup.exists() and (
            ctx.opencode_restored or not _is_lane_shim_safe(paths.opencode_shim)
        ):
            ctx.step(f"remove backup {paths.sethop_opencode_backup}")
            if not ctx.dry_run:
                _remove_file(paths.sethop_opencode_backup)

    # System flag left by upstream installer on VPS/SSH machines.
    flag = paths.vps_flag
    if flag.exists() and not bool(manifest.get("_rootless")):
        ctx.step(f"remove {flag}")
        if not ctx.dry_run:
            ctx.run(["rm", "-f", str(flag)], privileged=True)

    # Extraction directory / legacy layout.
    for extra in list(manifest.get("extra_dirs") or []):
        p = Path(extra)
        if _safe_to_remove(paths, p) and (p.exists() or p.is_symlink()):
            ctx.step(f"remove {p}")
            if not ctx.dry_run:
                _remove_tree(p)
    if paths.share_dir.is_dir():
        for p in sorted(paths.share_dir.glob("openhop-*")):
            if p.is_dir():
                ctx.step(f"remove {p}")
                if not ctx.dry_run:
                    _remove_tree(p)
    if paths.legacy_setup_dir.is_dir() and purge:
        ctx.step(f"remove {paths.legacy_setup_dir}")
        if not ctx.dry_run:
            _remove_tree(paths.legacy_setup_dir)


def _is_lane_shim_safe(shim: Path) -> bool:
    from .core import is_lane_shim

    try:
        return is_lane_shim(shim)
    except Exception:
        return False


def _remove_pycache(root: Path) -> None:
    if not root.is_dir():
        return
    for cache_dir in sorted(root.rglob("__pycache__"), key=lambda p: len(str(p)), reverse=True):
        if cache_dir.is_dir() and not cache_dir.is_symlink():
            _remove_tree(cache_dir)


def _cleanup_dirs(ctx: _Ctx, manifest: Dict[str, Any], keep_config: bool, purge: bool) -> None:
    paths = ctx.paths
    if not ctx.dry_run:
        _remove_pycache(paths.package_dir)
    if purge:
        targets = [paths.dashboard_state_dir, paths.share_dir]
        if paths.platform != "windows":
            targets.append(paths.state_dir)
        else:
            targets.append(paths.share_dir)
        for target in targets:
            if target.exists():
                ctx.step(f"remove {target}")
                if not ctx.dry_run:
                    _remove_tree(target)
    else:
        if not keep_config and paths.dashboard_state_dir.exists():
            ctx.step(f"remove {paths.dashboard_state_dir}")
            if not ctx.dry_run:
                _remove_tree(paths.dashboard_state_dir)
        created = [d for d in (manifest.get("created_dirs") or []) if isinstance(d, str)]
        for raw in sorted(set(created), key=len, reverse=True):
            p = Path(raw)
            if keep_config and _within(p, paths.dashboard_state_dir):
                continue
            if p.exists() and not ctx.dry_run:
                _remove_empty_dir(p)
        for p in (paths.package_dir, paths.state_dir, paths.share_dir, paths.bin_dir):
            if p.exists() and not ctx.dry_run:
                _remove_empty_dir(p)

    # Windows PATH cleanup.
    if paths.platform == "windows" and not ctx.dry_run:
        _remove_windows_path_entry(str(paths.share_dir))


def _remove_windows_path_entry(entry: str) -> None:
    try:
        import winreg  # type: ignore
    except ImportError:
        return
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_SET_VALUE
        ) as key:
            try:
                current, kind = winreg.QueryValueEx(key, "Path")
            except FileNotFoundError:
                return
            parts = [p for p in str(current).split(";") if p and p.lower() != entry.lower()]
            winreg.SetValueEx(key, "Path", 0, kind, ";".join(parts))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def uninstall(
    paths: Paths,
    dry_run: bool = False,
    yes: bool = False,
    keep_config: bool = False,
    purge: bool = False,
    runner: Optional[Callable[..., Tuple]] = None,
    priv_runner: Optional[Callable[..., Tuple]] = None,
    env: Optional[Mapping[str, str]] = None,
    manifest: Optional[Dict[str, Any]] = None,
) -> int:
    env = dict(os.environ if env is None else env)
    runner = runner or run_cmd
    if keep_config and purge:
        bad("--keep-config and --purge are mutually exclusive")
        return 1
    manifest_exists = paths.manifest_file.is_file()
    manifest = manifest if manifest is not None else load_manifest(paths)
    has_manifest = bool(
        manifest_exists
        and (manifest.get("files") or manifest.get("sudoers") or manifest.get("upstream"))
    )

    if dry_run:
        heading("sethop uninstall (dry run)", f"platform: {paths.platform}")
    else:
        heading("sethop uninstall", f"platform: {paths.platform}")
    mode, detail = detect_mode(paths)
    info(f"Detected mode: {mode} ({detail})")
    if has_manifest:
        info(
            f"Manifest: {paths.manifest_file} "
            f"(sethop {manifest.get('version', 'unknown')})"
        )
    else:
        warn("No usable install manifest — using discovery fallback")
    if keep_config:
        info("Keeping user configuration/state (--keep-config)")
    if purge:
        info("Purging all sethop/openhop data (--purge)")

    if not dry_run and not yes:
        if not sys.stdin.isatty():
            bad("Refusing to uninstall in a non-interactive shell without --yes")
            return 1
        try:
            answer = input("  Remove sethop and restore opencode? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes"):
            say("Cancelled")
            return 0

    ctx = _Ctx(paths, dry_run, runner, priv_runner, env)

    # Restore (or verify the backup for) opencode before touching services or
    # files, so a tampered/missing backup aborts the uninstall cleanly.
    if paths.platform in ("linux", "macos"):
        restored, msg = restore_opencode(paths, manifest, dry_run=dry_run)
        if restored:
            ctx.opencode_restored = True
            if "No lane shim" in msg:
                muted(msg)
            elif dry_run:
                # restore_opencode already returns a "Would ..." message.
                say(msg)
            else:
                ok(msg)
        else:
            ctx.failures += 1
            bad(msg)
            bad("Aborting uninstall before making changes — fix or restore the backup first")
            return 1

    rootless = _is_rootless_install(manifest)
    _stop_services(ctx, rootless=rootless)

    if not rootless:
        _remove_sudoers(ctx, manifest)

    # Remove sethop-managed OpenCode Desktop wrappers and slash commands
    # (restoring any backed-up user .desktop overrides).
    from .desktop import disable_desktop

    ok_desk, desk_msg = disable_desktop(
        paths,
        manifest,
        keep_commands=False,
        dry_run=dry_run,
        env=ctx.env,
        runner=ctx.runner,
    )
    if not ok_desk:
        ctx.failures += 1
        bad(desk_msg)
    elif "No OpenCode Desktop wrapper present" in desk_msg:
        muted(desk_msg)
    elif dry_run:
        say(desk_msg)
    else:
        ok(desk_msg)

    manifest_copy = dict(manifest)
    manifest_copy["_keep_config"] = keep_config
    manifest_copy["_purge"] = purge
    manifest_copy["_rootless"] = rootless
    _cleanup_upstream(ctx, manifest_copy)

    if has_manifest:
        _remove_manifest_files(ctx, manifest)
    else:
        _remove_discovery_files(ctx)
    if paths.platform == "windows":
        for exe in paths.openhop_exe_candidates:
            if exe.exists():
                ctx.step(f"remove {exe}")
                if not dry_run:
                    _remove_file(exe)
        shortcut = paths.home / "Desktop" / "openhop.lnk"
        if shortcut.exists():
            ctx.step(f"remove {shortcut}")
            if not dry_run:
                _remove_file(shortcut)

    _cleanup_dirs(ctx, manifest, keep_config, purge)
    if not rootless:
        _disconnect_warp(ctx)

    if not dry_run and ctx.failures == 0:
        # The manifest may live inside a directory we removed; ensure it's gone.
        if paths.manifest_file.exists():
            _remove_file(paths.manifest_file)
        if paths.manifest_file.parent.exists():
            _remove_empty_dir(paths.manifest_file.parent)
        ok("Uninstall complete")
    elif dry_run:
        if ctx.failures:
            bad("Dry run found problems that would make uninstall fail")
            return 1
        ok("Dry run complete — no changes were made")
    else:
        bad("Uninstall finished with errors — see messages above")
        return 1

    return 0


__all__ = ["uninstall"]
