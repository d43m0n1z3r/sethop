"""Install/update the sethop CLI + dashboard files with hash verification."""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import REPO_RAW_BASE, __version__
from .integrity import (
    IntegrityError,
    fetch_bytes,
    load_json_bytes,
    load_release,
    validate_release_schema,
    verify_file,
)
from .manifest import (
    load_manifest,
    save_manifest,
    set_manifest_files,
    file_entry,
    utc_now,
)
from .paths import Paths
from .util import (
    atomic_write_bytes,
    atomic_write_text,
    copy_file_atomic,
    force_symlink,
    ok,
    say,
    sha256_bytes,
    sha256_file,
    version_newer,
    warn,
)

# Files from the release manifest that we install, mapped to a kind.
PACKAGE_PREFIX = "sethop/"
WEB_PREFIX = "sethop/web/"
WEB_SUFFIXES = (".html", ".css", ".js")
DASHBOARD_KEY = "dashboard/dashboard.py"
WRAPPER_KEYS_POSIX = {
    "installers/toggle.sh": ("toggle.sh", "toggle"),
    "installers/uninstall.sh": ("uninstall.sh", "uninstall"),
}
WRAPPER_KEYS_WINDOWS = {
    "installers/toggle.ps1": ("toggle.ps1", "toggle"),
    "installers/uninstall.ps1": ("uninstall.ps1", "uninstall"),
}
MANAGED_KINDS = {
    "package",
    "web",
    "dashboard",
    "release",
    "launcher",
    "dashboard-launcher",
    "toggle",
    "uninstall",
    "opencode-shim",
    "desktop-launcher",
    "desktop-entry",
    "opencode-command",
}
DASHBOARD_KINDS = {"dashboard", "dashboard-launcher"}


def _is_managed_install_path(paths: Paths, path: Path) -> bool:
    """Only ever delete stale files at locations sethop itself owns."""
    path = Path(path)
    try:
        if paths.package_dir in path.parents:
            return True
    except OSError:
        pass
    allowed = {
        paths.dashboard_py,
        paths.installed_release_file,
        paths.toggle_script,
        paths.uninstall_script,
        paths.cli_launcher,
        paths.dashboard_launcher,
    }
    if path in allowed:
        return True
    if path == paths.opencode_shim:
        from .core import is_lane_shim

        return is_lane_shim(path)
    return False


def _release_path(source_dir: Path) -> Path:
    return Path(source_dir) / "release.json"


def verify_source_against_release(source_dir: Path, release: Dict[str, Any]) -> None:
    files = release["files"]
    for rel in files:
        if not (
            rel.startswith(PACKAGE_PREFIX)
            or rel in (DASHBOARD_KEY, *WRAPPER_KEYS_POSIX, *WRAPPER_KEYS_WINDOWS)
        ):
            continue
        src = Path(source_dir) / rel
        if not src.is_file():
            raise IntegrityError(f"release file missing from source: {rel}")
        verify_file(src, files[rel], rel)


def _posix_cli_launcher(share_dir: Path) -> str:
    return (
        "#!/bin/sh\n"
        f"SETHOP_HOME={shlex.quote(str(share_dir))}\n"
        'PYTHONPATH="$SETHOP_HOME${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m sethop "$@"\n'
    )


def _windows_cmd_launcher(module_args: str) -> str:
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        'set "PYTHONPATH=%~dp0;%PYTHONPATH%"\r\n'
        "where py >nul 2>&1\r\n"
        "if %errorlevel% equ 0 (\r\n"
        f"    py -3 {module_args} %*\r\n"
        "    exit /b %errorlevel%\r\n"
        ")\r\n"
        'for /f "delims=" %%P in (\'where python 2^>nul\') do (\r\n'
        '    echo %%P | findstr /I /C:"WindowsApps" >nul\r\n'
        "    if errorlevel 1 (\r\n"
        f'        "%%P" {module_args} %*\r\n'
        "        exit /b %errorlevel%\r\n"
        "    )\r\n"
        ")\r\n"
        "echo Python 3 not found (Microsoft Store WindowsApps aliases are skipped). Install with winget install Python.Python.3.12 and re-run. >&2\r\n"
        "exit /b 1\r\n"
    )


def install_files(
    source_dir: Path,
    paths: Paths,
    mode: str = "unlimited",
    skip_dashboard: bool = False,
    dry_run: bool = False,
    backend: Optional[str] = None,
    rootless: Optional[bool] = None,
) -> Dict[str, Any]:
    """Install release files from source_dir into paths and write the manifest.

    Every installed file is verified against source_dir/release.json first.
    """
    source_dir = Path(source_dir)
    release = load_release(_release_path(source_dir))
    if release.get("version") != __version__:
        raise IntegrityError(
            f"release.json version {release.get('version')!r} does not match "
            f"sethop package version {__version__!r}"
        )
    verify_source_against_release(source_dir, release)

    files_map: Dict[str, str] = release["files"]
    planned: List[Tuple[str, Path, int, str]] = []
    for rel, digest in sorted(files_map.items()):
        src = source_dir / rel
        if rel.startswith(PACKAGE_PREFIX) and rel.endswith(".py"):
            planned.append((rel, paths.share_dir / rel, 0o644, "package"))
        elif rel.startswith(WEB_PREFIX) and rel.endswith(WEB_SUFFIXES):
            planned.append((rel, paths.share_dir / rel, 0o644, "web"))
    if not skip_dashboard and DASHBOARD_KEY in files_map:
        planned.append((DASHBOARD_KEY, paths.dashboard_py, 0o755, "dashboard"))
    wrappers = WRAPPER_KEYS_WINDOWS if paths.platform == "windows" else WRAPPER_KEYS_POSIX
    for rel, (filename, kind) in wrappers.items():
        if rel in files_map:
            mode_bits = 0o644 if filename.endswith(".ps1") else 0o755
            planned.append((rel, paths.share_dir / filename, mode_bits, kind))

    # Verify every file once more before mutating anything.
    for rel, _, _, _ in planned:
        verify_file(source_dir / rel, files_map[rel], rel)

    if dry_run:
        for _, dest, _, kind in planned:
            say(f"Would install {kind}: {dest}")
        return {"planned": [str(d) for _, d, _, _ in planned]}

    previous = load_manifest(paths)
    created_dirs: List[str] = list(previous.get("created_dirs") or [])

    def ensure_dir(d: Path) -> None:
        if d.exists():
            return
        missing: List[Path] = []
        cur = d
        while not cur.exists() and cur != cur.parent:
            missing.append(cur)
            cur = cur.parent
        d.mkdir(parents=True, exist_ok=True)
        for created in reversed(missing):
            if str(created) not in created_dirs:
                created_dirs.append(str(created))

    ensure_dir(paths.share_dir)
    if any(kind == "package" for _, _, _, kind in planned):
        ensure_dir(paths.package_dir)
    if paths.platform != "windows":
        ensure_dir(paths.bin_dir)

    entries: List[Dict[str, str]] = []
    for rel, dest, mode_bits, kind in planned:
        dest.parent.mkdir(parents=True, exist_ok=True)
        copy_file_atomic(source_dir / rel, dest, mode=mode_bits)
        entries.append(file_entry(dest, kind))

    # Keep the manifest itself for offline inspection/update bookkeeping.
    release_dest = paths.installed_release_file
    atomic_write_text(
        release_dest,
        json.dumps(release, indent=2, sort_keys=True) + "\n",
        mode=0o644,
    )
    entries.append(file_entry(release_dest, "release"))

    # Launchers
    if paths.platform == "windows":
        cmd_cli = paths.cli_launcher
        atomic_write_text(cmd_cli, _windows_cmd_launcher("-m sethop"), mode=0o644)
        entries.append(file_entry(cmd_cli, "launcher"))
        if not skip_dashboard and (paths.share_dir / "dashboard.py").exists():
            cmd_dash = paths.dashboard_launcher
            atomic_write_text(
                cmd_dash,
                _windows_cmd_launcher('"%~dp0dashboard.py"'),
                mode=0o644,
            )
            entries.append(file_entry(cmd_dash, "dashboard-launcher"))
    else:
        launcher = paths.cli_launcher
        atomic_write_text(launcher, _posix_cli_launcher(paths.share_dir), mode=0o755)
        entries.append(file_entry(launcher, "launcher"))
        if not skip_dashboard and paths.dashboard_py.exists():
            force_symlink(paths.dashboard_py, paths.dashboard_launcher)
            entries.append(file_entry(paths.dashboard_launcher, "dashboard-launcher"))

    # Keep manifest records that this installer does not manage (e.g. the
    # upstream openhop.exe, shortcuts, or files added by installer helpers).
    # With --skip-dashboard, existing dashboard files stay recorded untouched.
    previous_entries = [
        f for f in previous.get("files", []) if isinstance(f, dict) and f.get("path")
    ]
    preserved: List[Dict[str, str]] = []
    for entry in previous_entries:
        kind = entry.get("kind", "")
        if kind not in MANAGED_KINDS:
            preserved.append(entry)
        elif skip_dashboard and kind in DASHBOARD_KINDS:
            preserved.append(entry)
    entries = preserved + entries

    # Remove managed files we previously installed that are no longer present.
    previous_managed = [
        entry
        for entry in previous_entries
        if entry.get("kind", "") in MANAGED_KINDS
        and not (skip_dashboard and entry.get("kind", "") in DASHBOARD_KINDS)
    ]
    current_paths = {e["path"] for e in entries}
    for stale_entry in previous_managed:
        stale = stale_entry["path"]
        if stale in current_paths:
            continue
        stale_path = Path(stale)
        if _is_managed_install_path(paths, stale_path) and (
            stale_path.is_file() or stale_path.is_symlink()
        ):
            try:
                stale_path.unlink()
            except OSError:
                pass

    manifest: Dict[str, Any] = {
        "schema": 1,
        "version": release["version"],
        "platform": paths.platform,
        "mode": mode,
        "backend": backend or previous.get("backend") or "warp",
        "rootless": bool(rootless if rootless is not None else previous.get("rootless", False)),
        "installed_at": previous.get("installed_at") or utc_now(),
        "updated_at": utc_now(),
        "files": [],
        "backups": previous.get("backups", []),
        "created_dirs": created_dirs,
        "extra_dirs": previous.get("extra_dirs", []),
    }
    if previous.get("sudoers"):
        manifest["sudoers"] = previous["sudoers"]
    upstream = (release.get("upstream") or {}).get("openhop") or {}
    if upstream.get("version"):
        manifest["upstream"] = {"openhop_version": upstream["version"]}
    set_manifest_files(manifest, entries)
    save_manifest(paths, manifest)

    ok(f"CLI installed -> {paths.cli_launcher} (run `sethop` or `sethop dash`)")
    if skip_dashboard:
        say("Dashboard installation skipped (--skip-dashboard)")
    else:
        ok(f"Dashboard alias installed -> {paths.dashboard_launcher} (alias for `sethop dash`)")
    ok(f"Toggle script installed -> {paths.toggle_script}")
    ok(f"Uninstaller installed -> {paths.uninstall_script}")
    pin = upstream.get("version")
    say(
        f"sethop {release['version']}"
        + (f" · openhop {pin}" if pin else "")
    )
    return manifest


def is_package_owned(
    paths: Paths,
    package_file: Optional[Path] = None,
    manifest: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True when the running sethop package is owned by a package manager.

    Package-owned mode is detected when the running core package lives outside
    ``paths.share_dir`` or is not recorded as manifest-owned (``kind == "package"``).
    """
    pkg_file = Path(package_file if package_file is not None else __file__).resolve()
    try:
        share_resolved = paths.share_dir.resolve()
        inside_share = share_resolved in pkg_file.parents or pkg_file == share_resolved
    except OSError:
        inside_share = False

    if not inside_share:
        return True

    mf = manifest if manifest is not None else load_manifest(paths)
    owned_pkg_paths = {
        str(Path(e["path"]).resolve())
        for e in mf.get("files", [])
        if isinstance(e, dict) and e.get("kind") == "package" and e.get("path")
    }
    return bool(owned_pkg_paths) and str(pkg_file) not in owned_pkg_paths


def verify_install(
    paths: Paths,
    package_file: Optional[Path] = None,
) -> Tuple[bool, List[str]]:
    manifest = load_manifest(paths)
    issues: List[str] = []
    if not manifest.get("files"):
        return False, ["no install manifest found"]
    pkg_owned = is_package_owned(paths, package_file=package_file, manifest=manifest)
    for entry in manifest["files"]:
        if not isinstance(entry, dict):
            continue
        if pkg_owned and entry.get("kind") == "package":
            continue
        path = Path(entry.get("path", ""))
        expected = entry.get("sha256", "")
        if not expected:
            continue
        if not path.exists():
            issues.append(f"missing: {path}")
            continue
        actual = sha256_file(path)
        if actual != expected:
            issues.append(f"modified: {path} (expected {expected[:12]}…, got {actual[:12]}…)")
    return not issues, issues


def update(
    paths: Paths,
    base_url: Optional[str] = None,
    check_only: bool = False,
    force: bool = False,
    dry_run: bool = False,
    fetcher: Optional[Callable[..., bytes]] = None,
    package_file: Optional[Path] = None,
) -> int:
    """Fetch release.json, verify every updated file, then replace atomically.

    Returns a process exit code (0 success/up-to-date, 1 failure).
    """
    import os as _os

    base = (base_url or _os.environ.get("SETHOP_RELEASE_BASE") or REPO_RAW_BASE).rstrip("/")
    manifest = load_manifest(paths)
    installed_version = manifest.get("version") or __version__
    pkg_owned = (
        is_package_owned(paths, package_file=package_file, manifest=manifest)
        if package_file is not None
        else False
    )
    installed = bool(manifest.get("files")) or paths.dashboard_py.exists() or paths.package_dir.exists()
    if not installed and not pkg_owned:
        say(f"sethop is not installed under {paths.share_dir}")
        return 1

    fetch = fetcher or fetch_bytes
    try:
        release_bytes = fetch(f"{base}/release.json", timeout=30.0)
        release = load_json_bytes(release_bytes, "remote release manifest")
        validate_release_schema(release)
        remote_version = release["version"]
        from .util import parse_version

        parse_version(remote_version)
        if not force and not version_newer(remote_version, installed_version):
            if check_only:
                ok(f"Up to date: sethop {installed_version} (latest {remote_version})")
            else:
                ok(f"sethop {installed_version} is already up to date")
            return 0
        if check_only:
            say(f"Update available: sethop {installed_version} -> {remote_version}")
            return 0
        if pkg_owned:
            say(
                f"Update available: sethop {installed_version} -> {remote_version}. "
                "This installation is managed by a package manager — refusing self-replacement. "
                "Upgrade via your package manager (Homebrew, Scoop, winget, AUR, or pipx)."
            )
            return 1

        targets = _update_targets(paths, manifest, release)
        if not targets:
            say("No installed components matched the release manifest")
            return 1

        staged: List[Tuple[Path, bytes, int, str]] = []
        for rel, dest, mode_bits, kind in targets:
            expected = release["files"][rel]
            url = f"{base}/{rel}"
            data = fetch(url, timeout=30.0)
            actual = sha256_bytes(data)
            if actual != expected:
                raise IntegrityError(
                    f"SHA-256 mismatch for {rel}: expected {expected}, got {actual}"
                )
            staged.append((dest, data, mode_bits, kind))

        if dry_run:
            for dest, _, _, _ in staged:
                say(f"Would update {dest}")
            say(f"Would update sethop {installed_version} -> {remote_version}")
            return 0

        for dest, data, mode_bits, _ in staged:
            atomic_write_bytes(dest, data, mode=mode_bits)

        entries = [
            {
                "path": e["path"],
                "sha256": e.get("sha256", ""),
                "kind": e.get("kind", "file"),
            }
            for e in manifest.get("files", [])
            if isinstance(e, dict) and e.get("path")
        ]
        staged_paths = {str(d) for d, _, _, _ in staged}
        entries = [e for e in entries if e["path"] not in staged_paths]

        # Drop package files that were installed by an older release but are
        # no longer part of this one.
        release_files = set(release.get("files", {}))
        kept_entries: List[Dict[str, str]] = []
        for entry in entries:
            entry_path = Path(entry["path"])
            if entry.get("kind") in ("package", "web") and paths.package_dir in entry_path.parents:
                try:
                    rel = entry_path.relative_to(paths.share_dir).as_posix()
                except ValueError:
                    rel = ""
                if rel and rel not in release_files:
                    if entry_path.is_file() or entry_path.is_symlink():
                        try:
                            entry_path.unlink()
                        except OSError:
                            pass
                    continue
            kept_entries.append(entry)
        entries = kept_entries

        # A POSIX dashboard launcher is a symlink to dashboard.py: when the
        # dashboard changes, its recorded hash changes too.
        if paths.platform != "windows" and str(paths.dashboard_py) in staged_paths:
            had_launcher = any(
                e["path"] == str(paths.dashboard_launcher) for e in entries
            )
            if (
                had_launcher
                or paths.dashboard_launcher.exists()
                or paths.dashboard_launcher.is_symlink()
            ):
                force_symlink(paths.dashboard_py, paths.dashboard_launcher)
                entries = [
                    e for e in entries if e["path"] != str(paths.dashboard_launcher)
                ]
                entries.append(
                    file_entry(paths.dashboard_launcher, "dashboard-launcher")
                )
        for dest, data, _, kind in staged:
            entries.append(
                {"path": str(dest), "sha256": sha256_bytes(data), "kind": kind}
            )
        # Release manifest copy
        atomic_write_text(
            paths.installed_release_file,
            json.dumps(release, indent=2, sort_keys=True) + "\n",
            mode=0o644,
        )
        entries = [e for e in entries if e["path"] != str(paths.installed_release_file)]
        entries.append(file_entry(paths.installed_release_file, "release"))

        manifest["version"] = remote_version
        manifest["updated_at"] = utc_now()
        manifest.setdefault("installed_at", utc_now())
        upstream = (release.get("upstream") or {}).get("openhop") or {}
        if upstream.get("version"):
            manifest["upstream"] = {"openhop_version": upstream["version"]}
        set_manifest_files(manifest, entries)
        save_manifest(paths, manifest)
        ok(f"Updated sethop {installed_version} -> {remote_version} ({len(staged)} files)")
        return 0
    except IntegrityError as exc:
        say(f"Update failed: {exc}")
        return 1
    except (OSError, ValueError) as exc:
        say(f"Update failed: {exc}")
        return 1


def _update_targets(
    paths: Paths, manifest: Dict[str, Any], release: Dict[str, Any]
) -> List[Tuple[str, Path, int, str]]:
    targets: List[Tuple[str, Path, int, str]] = []
    files = release.get("files", {})
    for rel in sorted(files):
        if rel.startswith(PACKAGE_PREFIX) and rel.endswith(".py"):
            targets.append((rel, paths.share_dir / rel, 0o644, "package"))
        elif rel.startswith(WEB_PREFIX) and rel.endswith(WEB_SUFFIXES):
            targets.append((rel, paths.share_dir / rel, 0o644, "web"))
        elif rel == DASHBOARD_KEY:
            if paths.dashboard_py.exists():
                targets.append((rel, paths.dashboard_py, 0o755, "dashboard"))
        elif paths.platform != "windows" and rel in WRAPPER_KEYS_POSIX:
            filename, kind = WRAPPER_KEYS_POSIX[rel]
            dest = paths.share_dir / filename
            if dest.exists():
                targets.append((rel, dest, 0o755, kind))
        elif paths.platform == "windows" and rel in WRAPPER_KEYS_WINDOWS:
            filename, kind = WRAPPER_KEYS_WINDOWS[rel]
            dest = paths.share_dir / filename
            if dest.exists():
                targets.append((rel, dest, 0o644, kind))
    return targets


__all__ = [
    "install_files",
    "is_package_owned",
    "update",
    "verify_install",
    "verify_source_against_release",
]
