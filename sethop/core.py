"""Shared core logic: mode detection, lane shim, narrowed sudoers, launchd."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .manifest import find_backup, record_backup, record_sudoers, save_manifest
from .paths import Paths
from .util import (
    atomic_write_text,
    copy_file_atomic,
    force_symlink,
    run_cmd,
    run_tty,
    sha256_file,
    warn,
)

SHIM_MARKERS = ("sethop-lane", "openhop", "zen-lane", "opencode-unlimited")
NATIVE_SHIM_MARKER = "sethop-lane"
KEEPER_UNITS = ("opencode-unlimited-keeper", "opencode-unlimited-keeper.service")


# ---------------------------------------------------------------------------
# Binary discovery
# ---------------------------------------------------------------------------


def resolve_bin(name: str, fallbacks: Tuple[str, ...] = (), env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    search_path = (env or os.environ).get("PATH")
    found = shutil.which(name, path=search_path)
    if found:
        return found
    for candidate in fallbacks:
        if Path(candidate).exists():
            return candidate
    return None


def find_warp_cli(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    return resolve_bin(
        "warp-cli",
        (
            "/usr/bin/warp-cli",
            "/usr/local/bin/warp-cli",
            "/opt/homebrew/bin/warp-cli",
        ),
        env=env,
    )


def find_systemctl(env: Optional[Mapping[str, str]] = None) -> str:
    return resolve_bin("systemctl", ("/usr/bin/systemctl", "/bin/systemctl"), env=env) or "systemctl"


def find_sudo(env: Optional[Mapping[str, str]] = None) -> str:
    return resolve_bin("sudo", ("/usr/bin/sudo", "/bin/sudo"), env=env) or "sudo"


def find_iptables(env: Optional[Mapping[str, str]] = None) -> str:
    return resolve_bin("iptables", ("/usr/sbin/iptables", "/sbin/iptables"), env=env) or "/usr/sbin/iptables"


def find_ip6tables(env: Optional[Mapping[str, str]] = None) -> str:
    return resolve_bin("ip6tables", ("/usr/sbin/ip6tables", "/sbin/ip6tables"), env=env) or "/usr/sbin/ip6tables"


def default_user() -> str:
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        return os.environ.get("USER") or os.environ.get("USERNAME") or "root"


# ---------------------------------------------------------------------------
# Mode detection
# ---------------------------------------------------------------------------


def detect_shim_kind(path: Path) -> str:
    """Return 'native', 'legacy', or 'none' for the opencode shim at ``path``."""
    path = Path(path)
    if not (path.exists() or path.is_symlink()):
        return "none"
    if path.is_symlink():
        try:
            target = os.readlink(path).lower()
        except OSError:
            return "none"
        if NATIVE_SHIM_MARKER in target:
            return "native"
        if any(marker in target for marker in SHIM_MARKERS):
            return "legacy"
        return "none"
    if path.is_file():
        try:
            with path.open("rb") as fh:
                head = fh.read(4096)
        except OSError:
            return "none"
        text = head.decode("utf-8", errors="ignore").lower()
        if path.suffix.lower() in (".cmd", ".bat"):
            if NATIVE_SHIM_MARKER in text:
                return "native"
            if any(marker in text for marker in SHIM_MARKERS):
                return "legacy"
            return "none"
        if head.startswith(b"#!"):
            if NATIVE_SHIM_MARKER in text:
                return "native"
            if any(marker in text for marker in SHIM_MARKERS):
                return "legacy"
    return "none"


def is_lane_shim(path: Path) -> bool:
    return detect_shim_kind(path) != "none"


def detect_mode(paths: Paths) -> Tuple[str, str]:
    """Detect intercept/account/uninstalled mode on POSIX platforms."""
    shim = paths.opencode_shim
    if shim.exists() or shim.is_symlink():
        if is_lane_shim(shim):
            detail = "lane shim"
            if shim.is_symlink():
                try:
                    detail = f"shim -> {Path(os.readlink(shim)).name}"
                except OSError:
                    pass
            return "unlimited", detail
        if shim.is_symlink():
            return "account", "direct link"
        try:
            with shim.open("rb") as fh:
                head = fh.read(2)
        except OSError as exc:
            return "unknown", f"cannot read shim: {exc}"
        if head == b"#!":
            return "account", "direct script"
        return "account", "native binary"
    if paths.real_opencode.exists():
        return "account", "direct opencode binary"
    return "uninstalled", "opencode shim not found"


# ---------------------------------------------------------------------------
# Lane shim install / restore
# ---------------------------------------------------------------------------


def write_proxy_env(paths: Paths, proxy_url: str, no_proxy: str = "127.0.0.1,localhost,::1") -> Path:
    """Atomically persist proxy environment variables for the native lane shim."""
    env_file = paths.proxy_env_file
    if paths.platform == "windows":
        content = (
            "# Managed by sethop (native lane shim proxy environment)\r\n"
            f"SETHOP_PROXY_URL={proxy_url}\r\n"
            f"SETHOP_NO_PROXY={no_proxy}\r\n"
        )
    else:
        content = (
            "# Managed by sethop (native lane shim proxy environment)\n"
            f"SETHOP_PROXY_URL={shlex.quote(proxy_url)}\n"
            f"SETHOP_NO_PROXY={shlex.quote(no_proxy)}\n"
        )
    atomic_write_text(env_file, content, mode=0o600 if os.name != "nt" else None)
    return env_file


def _default_shim_proxy_url(paths: Paths, proxy_url: Optional[str] = None) -> str:
    if proxy_url and proxy_url.strip():
        return proxy_url.strip()
    from .config import load_config

    cfg = load_config(paths=paths)
    if bool(cfg.get("proxy", "enabled", False)):
        host = str(cfg.get("proxy", "listen_host", "127.0.0.1") or "127.0.0.1")
        port = int(cfg.get("proxy", "listen_port", 41987) or 41987)
        return f"http://{host}:{port}"
    cfg_proxy = str(cfg.get("router", "proxy_url", "") or "").strip()
    if cfg_proxy:
        return cfg_proxy
    port = int(cfg.get("collector", "proxy_port", 40000) or 40000)
    host = str(cfg.get("collector", "proxy_host", "127.0.0.1") or "127.0.0.1")
    return f"http://{host}:{port}"


def _native_shim_contents(
    paths: Paths,
    real_target: Path,
    proxy_url: Optional[str] = None,
) -> str:
    default_url = _default_shim_proxy_url(paths, proxy_url)
    env_file_q = shlex.quote(str(paths.proxy_env_file))
    real_q = shlex.quote(str(real_target))
    url_q = shlex.quote(default_url)
    return (
        "#!/usr/bin/env bash\n"
        "# sethop-lane: native self-contained proxy shim\n"
        f"SETHOP_REAL_BIN={real_q}\n"
        f"OUC_REAL_BIN={real_q}\n"
        'export SETHOP_REAL_BIN OUC_REAL_BIN\n'
        f"SETHOP_PROXY_URL={url_q}\n"
        'SETHOP_NO_PROXY="127.0.0.1,localhost,::1"\n'
        f"if [ -f {env_file_q} ]; then\n"
        f"  . {env_file_q}\n"
        "fi\n"
        'if [ -n "${SETHOP_PROXY_URL:-}" ]; then\n'
        '  export HTTP_PROXY="$SETHOP_PROXY_URL"\n'
        '  export HTTPS_PROXY="$SETHOP_PROXY_URL"\n'
        '  export ALL_PROXY="$SETHOP_PROXY_URL"\n'
        '  export http_proxy="$SETHOP_PROXY_URL"\n'
        '  export https_proxy="$SETHOP_PROXY_URL"\n'
        '  export all_proxy="$SETHOP_PROXY_URL"\n'
        "fi\n"
        'export NO_PROXY="${SETHOP_NO_PROXY:-127.0.0.1,localhost,::1}"\n'
        'export no_proxy="$NO_PROXY"\n'
        'exec "$SETHOP_REAL_BIN" "$@"\n'
    )


def _windows_opencode_shim(
    paths: Paths,
    proxy_url: Optional[str] = None,
) -> str:
    default_url = _default_shim_proxy_url(paths, proxy_url)
    share_dir = str(paths.share_dir)
    return (
        "@echo off\r\n"
        "rem sethop-lane: native Windows proxy shim\r\n"
        "setlocal\r\n"
        f'set "SETHOP_PROXY_URL={default_url}"\r\n'
        'set "SETHOP_NO_PROXY=127.0.0.1,localhost,::1"\r\n'
        'set "HTTP_PROXY=%SETHOP_PROXY_URL%"\r\n'
        'set "HTTPS_PROXY=%SETHOP_PROXY_URL%"\r\n'
        'set "ALL_PROXY=%SETHOP_PROXY_URL%"\r\n'
        'set "http_proxy=%SETHOP_PROXY_URL%"\r\n'
        'set "https_proxy=%SETHOP_PROXY_URL%"\r\n'
        'set "all_proxy=%SETHOP_PROXY_URL%"\r\n'
        'set "NO_PROXY=%SETHOP_NO_PROXY%"\r\n'
        'set "no_proxy=%SETHOP_NO_PROXY%"\r\n'
        f'for /f "delims=" %%P in (\'where opencode 2^>nul\') do (\r\n'
        f'    echo %%P | findstr /I /C:"{share_dir}" >nul\r\n'
        "    if errorlevel 1 (\r\n"
        '        "%%P" %*\r\n'
        "        exit /b %errorlevel%\r\n"
        "    )\r\n"
        ")\r\n"
        "echo opencode binary not found on PATH >&2\r\n"
        "exit /b 1\r\n"
    )


def ensure_windows_shim(
    paths: Paths,
    manifest: Optional[Dict[str, Any]] = None,
    proxy_url: Optional[str] = None,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    """Install the native Windows opencode.cmd proxy shim."""
    shim = paths.opencode_shim
    if dry_run:
        return True, f"Would install native Windows shim at {shim}"
    atomic_write_text(shim, _windows_opencode_shim(paths, proxy_url=proxy_url), mode=0o755)
    return True, f"Native Windows lane shim installed at {shim}"


def _shim_contents(
    paths: Paths,
    real_override: Optional[Path] = None,
    *,
    native: bool = True,
    proxy_url: Optional[str] = None,
) -> str:
    real_target: Path
    if real_override is not None and real_override.exists():
        real_target = real_override
    elif paths.real_opencode.exists():
        real_target = paths.real_opencode
    elif paths.sethop_opencode_backup.exists():
        real_target = paths.sethop_opencode_backup
    elif paths.opencode_backup.exists():
        real_target = paths.opencode_backup
    else:
        real_target = paths.real_opencode
    if not native and paths.zen_lane_script.is_file():
        return (
            "#!/usr/bin/env bash\n"
            f"export OUC_REAL_BIN={shlex.quote(str(real_target))}\n"
            f"exec bash {shlex.quote(str(paths.zen_lane_script))} \"$@\"\n"
        )
    return _native_shim_contents(paths, real_target, proxy_url=proxy_url)


def ensure_lane_shim(
    paths: Paths,
    manifest: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
    *,
    native: bool = True,
    proxy_url: Optional[str] = None,
) -> Tuple[bool, str]:
    """Install the lane shim, backing up a pre-existing real opencode file.

    Defaults to the self-contained native ``sethop-lane`` shim so openhop.cfd
    archives are not required. Pass ``native=False`` to wrap legacy
    ``zen-lane.sh`` when present.
    """
    if paths.platform == "windows":
        return ensure_windows_shim(paths, manifest=manifest, proxy_url=proxy_url, dry_run=dry_run)

    shim = paths.opencode_shim
    if is_lane_shim(shim):
        if proxy_url and not dry_run:
            write_proxy_env(paths, proxy_url)
        return True, f"Lane shim already active at {shim}"
    if not native and not paths.zen_lane_script.is_file():
        return False, (
            f"zen-lane.sh not found in {paths.openhop_scripts_dir} "
            "— run installer first"
        )

    use_legacy_backup = (not native) or paths.zen_lane_script.is_file() or paths.openhop_data_dir.is_dir()
    backup = paths.opencode_backup if use_legacy_backup else paths.sethop_opencode_backup
    prior_symlink_target: Optional[Path] = None
    if shim.is_symlink():
        try:
            raw_target = Path(os.readlink(shim))
            if not raw_target.is_absolute():
                raw_target = (shim.parent / raw_target).resolve()
            if raw_target.exists():
                prior_symlink_target = raw_target
        except OSError:
            prior_symlink_target = None
    elif shim.exists() and not shim.is_symlink():
        # A real file we are about to replace: back it up once (never overwrite
        # an existing backup — it holds the user's original binary).
        if not backup.exists() and not paths.opencode_backup.exists():
            if dry_run:
                return True, f"Would back up {shim} -> {backup} and install lane shim"
            backup.parent.mkdir(parents=True, exist_ok=True)
            copy_file_atomic(shim, backup, mode=shim.stat().st_mode & 0o777)
            if manifest is not None:
                record_backup(manifest, shim, backup)
        else:
            existing_bak = backup if backup.exists() else paths.opencode_backup
            if manifest is not None and find_backup(manifest, shim) is None:
                # Legacy backup that was never recorded: hash it once, but never
                # overwrite an existing manifest hash (tamper evidence).
                record_backup(manifest, shim, existing_bak)
    if dry_run:
        return True, f"Would install lane shim at {shim}"

    if native and proxy_url:
        write_proxy_env(paths, proxy_url)
    elif native and not paths.proxy_env_file.exists():
        write_proxy_env(paths, _default_shim_proxy_url(paths, proxy_url))

    # If real opencode exists but no backup, keep it as the restore target;
    # otherwise the backup itself is the real binary.
    atomic_write_text(
        shim,
        _shim_contents(paths, real_override=prior_symlink_target, native=native, proxy_url=proxy_url),
        mode=0o755,
    )
    label = "Native lane shim" if native else "Lane shim"
    return True, f"{label} installed at {shim}"


def _backup_candidates(paths: Paths) -> List[Path]:
    return [
        paths.sethop_opencode_backup,
        paths.opencode_backup,
        paths.openhop_data_dir / "real-opencode",
    ]


def _shim_real_bin(shim: Path) -> Optional[Path]:
    """Read SETHOP_REAL_BIN or OUC_REAL_BIN from a lane shim, if present."""
    try:
        data = shim.read_text(encoding="utf-8", errors="ignore")[:8192]
    except OSError:
        return None
    m = re.search(r"(?:SETHOP_REAL_BIN|OUC_REAL_BIN)=(?:\"([^\"]+)\"|'([^']+)'|(\S+))", data)
    if not m:
        return None
    value = m.group(1) or m.group(2) or m.group(3)
    return Path(value) if value else None


def restore_opencode(
    paths: Paths,
    manifest: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    """Restore the direct opencode entry point. Returns (ok, message).

    A backup is accepted only when its content matches the SHA-256 recorded
    in the install manifest (when a record exists). Never silently restores a
    tampered backup.
    """
    shim = paths.opencode_shim
    if not (shim.exists() or shim.is_symlink()) or not is_lane_shim(shim):
        return True, "No lane shim present — existing opencode left untouched"

    backup: Optional[Path] = None
    original_entry: Optional[Dict[str, Any]] = find_backup(manifest, shim)
    entry: Optional[Dict[str, Any]] = original_entry
    if entry and entry.get("backup"):
        recorded_path = Path(entry["backup"])
        if recorded_path.is_file():
            backup = recorded_path
    if backup is None:
        for candidate in _backup_candidates(paths):
            if candidate.is_file():
                backup = candidate
                # Prefer a manifest record for this exact fallback path. If
                # there is none, keep the original shim record so the fallback
                # is still verified against the hash recorded at install time.
                entry = find_backup(manifest, backup)
                if entry is None and manifest:
                    for record in manifest.get("backups", []):
                        if (
                            isinstance(record, dict)
                            and record.get("backup") == str(backup)
                        ):
                            entry = record
                            break
                if entry is None:
                    entry = original_entry
                break

    if backup is not None:
        if entry and entry.get("sha256"):
            try:
                actual = sha256_file(backup)
            except OSError as exc:
                return False, f"Cannot read backup {backup}: {exc}"
            if actual != entry["sha256"]:
                return False, (
                    f"Refusing to restore {backup}: SHA-256 does not match the "
                    "hash recorded at install time (backup was modified)"
                )
        if dry_run:
            return True, f"Would restore {shim} from backup {backup}"
        copy_file_atomic(backup, shim, mode=0o755)
        try:
            os.chmod(shim, 0o755)
        except OSError:
            pass
        return True, f"Restored original binary from backup ({backup.name})"

    real = _shim_real_bin(shim) or paths.real_opencode
    if real.exists() and real != shim and os.access(real, os.X_OK):
        if dry_run:
            return True, f"Would link {shim} -> {real}"
        force_symlink(real, shim)
        return True, f"Linked {shim} -> {real}"

    if dry_run:
        return True, f"Would remove lane shim {shim}"
    try:
        shim.unlink()
    except OSError as exc:
        return False, f"Could not remove lane shim {shim}: {exc}"
    return True, "Lane shim removed"


# ---------------------------------------------------------------------------
# Sudoers: narrow allow-list instead of unrestricted warp-cli
# ---------------------------------------------------------------------------

# Every warp-cli invocation the guard/keeper/hop/doctor scripts and sethop
# itself can need. Kept exact (no wildcard args).
_WARP_ARGV = (
    ("status",),
    ("settings",),
    ("connect",),
    ("disconnect",),
    ("mode",),
    ("mode", "proxy"),
    ("mode", "warp"),
    ("proxy", "port", "40000"),
    ("registration", "new"),
    ("registration", "delete"),
    ("tunnel", "protocol", "set", "MASQUE"),
    ("tunnel", "protocol", "set", "WireGuard"),
    ("tunnel", "endpoint", "reset"),
    ("tunnel", "rotate-keys"),
)

_SYSTEMCTL_ARGV = tuple(
    (verb, unit)
    for verb in ("stop", "start", "restart")
    for unit in KEEPER_UNITS
)


def _sudoers_path(path: str) -> str:
    # sudoers escapes special characters with a backslash; standard distro
    # binary paths never contain spaces, but be defensive.
    return "".join("\\" + ch if ch in " \t,:\\" else ch for ch in path)


def _sudoers_join(parts: List[str]) -> str:
    return ", ".join(parts)


def build_sudoers_rule(
    user: str,
    systemctl_bin: str,
    warp_bin: str,
    iptables_bin: str,
    ip6tables_bin: str,
) -> str:
    cmds: List[str] = []
    for verb, unit in _SYSTEMCTL_ARGV:
        cmds.append(f"{_sudoers_path(systemctl_bin)} {verb} {unit}")
    for base in ("--accept-tos", ""):
        for args in _WARP_ARGV:
            arg_str = " ".join(args)
            if base:
                cmds.append(f"{_sudoers_path(warp_bin)} {base} {arg_str}")
            else:
                cmds.append(f"{_sudoers_path(warp_bin)} {arg_str}")
    cmds.append(f"{_sudoers_path(iptables_bin)} -nL OUC_LEAKGUARD")
    cmds.append(f"{_sudoers_path(ip6tables_bin)} -nL OUC_LEAKGUARD")
    return f"{user} ALL=(root) NOPASSWD: {_sudoers_join(cmds)}"


def sudoers_contents(
    user: str,
    systemctl_bin: str,
    warp_bin: str,
    iptables_bin: str,
    ip6tables_bin: str,
    version: str,
) -> str:
    return (
        f"# Managed by sethop {version} — narrow allow-list; do not edit.\n"
        "# Regenerate with: sethop sudoers --write\n"
        + build_sudoers_rule(user, systemctl_bin, warp_bin, iptables_bin, ip6tables_bin)
        + "\n"
    )


def _validate_sudoers(tmp_path: Path, env: Mapping[str, str]) -> Tuple[bool, str]:
    visudo = resolve_bin("visudo", ("/usr/sbin/visudo", "/usr/bin/visudo", "/sbin/visudo"), env=env)
    if not visudo:
        return True, "visudo not found; skipped syntax validation"
    rc, out, err, run_err = run_cmd([visudo, "-cf", str(tmp_path)], timeout=10.0, env=env)
    if run_err:
        return False, f"visudo failed to run: {run_err}"
    if rc != 0:
        detail = (err or out).strip().splitlines()[:3]
        return False, "sudoers validation failed: " + " | ".join(detail)
    return True, "visudo validation passed"


def install_sudoers(
    paths: Paths,
    runner=None,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
    user: Optional[str] = None,
    update_manifest: bool = True,
) -> Tuple[bool, str]:
    from . import __version__
    from .util import run_cmd_attached

    if runner is None:
        runner = run_cmd_attached
    env = dict(os.environ if env is None else env)
    user = user or default_user()
    if not user or any(ch in user for ch in " \t\n,:\\"):
        return False, f"refusing unsafe username {user!r}"

    systemctl_bin = find_systemctl(env)
    warp_bin = find_warp_cli(env) or "/usr/bin/warp-cli"
    iptables_bin = find_iptables(env)
    ip6tables_bin = find_ip6tables(env)
    rule = sudoers_contents(
        user, systemctl_bin, warp_bin, iptables_bin, ip6tables_bin, __version__
    )

    tmp_path: Optional[Path] = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix="sethop-sudoers.", suffix=".tmp")
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rule)
        os.chmod(tmp_path, 0o440)

        valid, msg = _validate_sudoers(tmp_path, env)
        if not valid:
            return False, msg

        if dry_run:
            return True, f"Would install narrowed sudoers rule to {paths.sudoers_file}"

        sudo_bin = find_sudo(env)
        paths.sudoers_file.parent.mkdir(parents=True, exist_ok=True)
        rc, out, err, run_err = runner(
            [
                sudo_bin,
                "install",
                "-m",
                "0440",
                "-o",
                "root",
                "-g",
                "root",
                str(tmp_path),
                str(paths.sudoers_file),
            ],
            timeout=20.0,
            env=env,
        )
        if rc != 0:
            detail = run_err or (err.strip() or out.strip() or f"exit {rc}").splitlines()[0]
            return False, f"could not install sudoers file: {detail}"
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    if update_manifest:
        manifest = _load_manifest_for_update(paths)
        record_sudoers(manifest, paths.sudoers_file, rule)
        save_manifest(paths, manifest)
    return True, f"Passwordless sudo configured for {user} ({paths.sudoers_file})"


def _load_manifest_for_update(paths: Paths) -> Dict[str, Any]:
    from .manifest import load_manifest

    return load_manifest(paths)


# ---------------------------------------------------------------------------
# launchd helpers (modern bootstrap/bootout with legacy fallback)
# ---------------------------------------------------------------------------


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def launchd_is_loaded(
    paths: Paths,
    label: str = "opencode-unlimited",
    runner=run_cmd,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    rc, _, _, run_err = runner(
        ["launchctl", "print", f"{_launchd_domain()}/{label}"],
        timeout=5.0,
        env=env,
    )
    return not run_err and rc == 0


def launchd_load(
    paths: Paths,
    label: str = "opencode-unlimited",
    runner=run_cmd,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    plist = paths.launchd_plist
    if not plist.is_file():
        return False, f"launchd plist not found at {plist}"
    if launchd_is_loaded(paths, label, runner, env):
        return True, "launchd agent already loaded"
    if dry_run:
        return True, f"Would bootstrap launchd agent from {plist}"
    rc, out, err, run_err = runner(
        ["launchctl", "bootstrap", _launchd_domain(), str(plist)],
        timeout=10.0,
        env=env,
    )
    if rc == 0 and not run_err:
        return True, "launchd agent loaded (bootstrap)"
    # Older macOS or already-bootstrapped edge cases
    rc2, out2, err2, run_err2 = runner(
        ["launchctl", "load", "-w", str(plist)],
        timeout=10.0,
        env=env,
    )
    if rc2 == 0 and not run_err2:
        return True, "launchd agent loaded (legacy load)"
    detail = run_err or err2.strip() or err.strip() or out.strip() or out2.strip() or f"exit {rc}"
    return False, f"launchd load failed: {detail.splitlines()[0] if detail else rc}"


def launchd_unload(
    paths: Paths,
    label: str = "opencode-unlimited",
    runner=run_cmd,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
) -> Tuple[bool, str]:
    plist = paths.launchd_plist
    if not launchd_is_loaded(paths, label, runner, env) and not plist.is_file():
        return True, "No launchd agent loaded"
    if dry_run:
        return True, "Would unload launchd agent"
    rc, out, err, run_err = runner(
        ["launchctl", "bootout", _launchd_domain(), str(plist)],
        timeout=10.0,
        env=env,
    )
    if rc == 0 and not run_err:
        return True, "launchd agent unloaded (bootout)"
    rc2, out2, err2, run_err2 = runner(
        ["launchctl", "unload", str(plist)],
        timeout=10.0,
        env=env,
    )
    if rc2 == 0 and not run_err2:
        return True, "launchd agent unloaded (legacy unload)"
    if not launchd_is_loaded(paths, label, runner, env):
        return True, "launchd agent not running"
    detail = run_err or err2.strip() or err.strip() or f"exit {rc}"
    return False, f"launchd unload failed: {detail}"


def stop_opencode_service(
    paths: Paths,
    *,
    runner=run_cmd,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
) -> Tuple[int, str]:
    """Stop stale background ``opencode serve --service`` daemons (cross-platform).

    Only matches the background service daemon so interactive ``opencode``
    sessions are left untouched. Returns ``(stopped_count, message)``.
    """
    import signal

    def _run(argv: Sequence[str], timeout: float = 10.0):
        try:
            res = runner(list(argv), timeout=timeout, env=env)
        except TypeError:
            res = runner(list(argv))
        if len(res) == 4:
            return res
        rc_r, out_r, err_r = res
        return rc_r, out_r, err_r, None

    if paths.platform == "windows":
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name='opencode.exe'\" "
            "| Where-Object { $_.CommandLine -match '\\bserve\\b' -and $_.CommandLine -match '--service' } "
            "| Select-Object -ExpandProperty ProcessId"
        )
        rc, out, _, run_err = _run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            timeout=10.0,
        )
        if run_err or rc != 0:
            return 0, "Could not inspect opencode background service"
        pids: List[int] = []
        for line in (out or "").splitlines():
            tok = line.strip()
            if tok.isdigit():
                pid = int(tok)
                if pid != os.getpid():
                    pids.append(pid)
        if not pids:
            return 0, "No stale opencode service running"
        if dry_run:
            return len(pids), f"Would stop {len(pids)} stale opencode service process(es)"
        stopped = 0
        for pid in pids:
            tk_rc, _, _, tk_err = _run(["taskkill", "/PID", str(pid), "/F"], timeout=10.0)
            if tk_rc == 0 and not tk_err:
                stopped += 1
        return stopped, f"Stopped {stopped} stale opencode service process(es)"

    rc, out, _, run_err = _run(["ps", "-eo", "pid=,args="], timeout=8.0)
    if run_err or rc != 0:
        return 0, "Could not inspect opencode background service"
    my_pid = os.getpid()
    pids = []
    for line in (out or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid == my_pid:
            continue
        args = parts[1]
        tokens = args.split()
        # Match only `...opencode serve ... --service` (avoid matching shells/grep).
        if not tokens:
            continue
        exe_name = Path(tokens[0]).name.lower()
        if exe_name in ("opencode", "opencode.exe") and "serve" in tokens[1:] and "--service" in tokens[1:]:
            pids.append(pid)
    if not pids:
        return 0, "No stale opencode service running"
    if dry_run:
        return len(pids), f"Would stop {len(pids)} stale opencode service process(es)"
    stopped = 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            stopped += 1
        except ProcessLookupError:
            continue
        except OSError:
            continue
    return stopped, f"Stopped {stopped} stale opencode service process(es) — restart opencode to apply new mode"


__all__ = [
    "NATIVE_SHIM_MARKER",
    "build_sudoers_rule",
    "default_user",
    "detect_mode",
    "detect_shim_kind",
    "ensure_lane_shim",
    "ensure_windows_shim",
    "find_ip6tables",
    "find_iptables",
    "find_sudo",
    "find_systemctl",
    "find_warp_cli",
    "install_sudoers",
    "is_lane_shim",
    "launchd_is_loaded",
    "launchd_load",
    "launchd_unload",
    "resolve_bin",
    "restore_opencode",
    "stop_opencode_service",
    "sudoers_contents",
    "write_proxy_env",
]
