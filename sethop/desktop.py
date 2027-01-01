"""OpenCode Desktop app integration: discovery, loopback-safe launcher wrapping,
process lifecycle, and in-app OpenCode slash commands.

Pure Python standard library only (Python 3.9+ compatible).
"""

from __future__ import annotations

import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .core import (
    _default_shim_proxy_url,
    is_lane_shim,
    stop_opencode_service,
    write_proxy_env,
)
from .manifest import find_backup, record_backup
from .paths import Paths
from .util import atomic_write_text, copy_file_atomic, run_cmd, sha256_file

DESKTOP_MARKER = "sethop-desktop"
COMMAND_MARKER = "<!-- Managed by sethop -->"
LINUX_DESKTOP_NAMES: Tuple[str, ...] = (
    "ai.opencode.desktop.desktop",
    "opencode-desktop.desktop",
)
DEFAULT_NO_PROXY = "127.0.0.1,localhost,::1"
_FIELD_CODES_RE = re.compile(r"\s+%[fFuUdDnNickvm]\b")

_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "SETHOP_PROXY_URL",
)

# Managed OpenCode slash commands installed into ~/.config/opencode/commands/
MANAGED_COMMANDS: Dict[str, Tuple[str, str]] = {
    "sethop.md": (
        "Show sethop routing status, desktop integration, and quick actions",
        "Run `sethop status --json` and `sethop desktop status --json` using your shell tool, then summarize mode, egress/proxy state, OpenCode Desktop routing status, and available actions (`/sethop-hop`, `/sethop-toggle`, `/sethop-usage`, `/sethop-diag`, `/sethop-web`).\n\nRequest: $ARGUMENTS\n",
    ),
    "sethop-hop.md": (
        "Rotate to a verified fresh egress IP using sethop",
        "Run `sethop hop --json $ARGUMENTS` using your shell tool and report the old/new egress IP, colo, duration, and whether rotation succeeded.\n",
    ),
    "sethop-status.md": (
        "Show live sethop status snapshot (WARP, proxy, services, desktop)",
        "Run `sethop dash --json` using your shell tool and present a concise summary of mode, WARP/proxy link, services, telemetry, and OpenCode Desktop status.\n",
    ),
    "sethop-toggle.md": (
        "Switch sethop between unlimited and account routing modes",
        "Run `sethop toggle ${ARGUMENTS:-status}` using your shell tool (pass `unlimited`, `account`, or `status`). If OpenCode Desktop needs a restart to pick up the new mode, let the user know to run `sethop desktop restart`.\n",
    ),
    "sethop-usage.md": (
        "Show unified OpenCode AI and sethop routing usage analytics",
        "Run `sethop usage --json $ARGUMENTS` using your shell tool and summarize token usage, sessions, cost, top models, hops, and tokens per hop.\n",
    ),
    "sethop-diag.md": (
        "Run read-only sethop diagnostics (firewall, leaks, TLS, desktop)",
        "Run `sethop diagnostics --json $ARGUMENTS` using your shell tool and summarize any warnings or failures along with their hints.\n",
    ),
    "sethop-web.md": (
        "Open or manage the local sethop pixel-cyber web dashboard",
        "Run `sethop web ${ARGUMENTS:-start --open}` using your shell tool and share the local dashboard URL.\n",
    ),
}


@dataclass
class DesktopInfo:
    installed: bool = False
    platform: str = "linux"
    binary_path: Optional[str] = None
    desktop_entries: List[str] = field(default_factory=list)
    launcher_path: Optional[str] = None
    wrapped: bool = False
    wrap_kind: str = "none"  # none | launcher | xdg | app_bundle | windows_cmd
    running: bool = False
    pids: List[int] = field(default_factory=list)
    commands_installed: bool = False
    commands_dir: Optional[str] = None
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "installed": self.installed,
            "platform": self.platform,
            "binary_path": self.binary_path,
            "desktop_entries": list(self.desktop_entries),
            "launcher_path": self.launcher_path,
            "wrapped": self.wrapped,
            "wrap_kind": self.wrap_kind,
            "running": self.running,
            "pids": list(self.pids),
            "commands_installed": self.commands_installed,
            "commands_dir": self.commands_dir,
            "detail": self.detail,
        }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _call_runner(
    runner: Optional[Callable[..., Any]],
    argv: Sequence[str],
    timeout: float = 10.0,
    env: Optional[Mapping[str, str]] = None,
) -> Tuple[Optional[int], str, str, Optional[str]]:
    fn = runner or run_cmd
    try:
        res = fn(list(argv), timeout=timeout, env=env)
    except TypeError:
        try:
            res = fn(list(argv), timeout=timeout)
        except TypeError:
            res = fn(list(argv))
    if len(res) == 4:
        return res
    rc, out, err = res
    return rc, out, err, None


def _allow_system_paths(paths: Paths) -> bool:
    """Only inspect host system locations when not isolated via custom etc_dir."""
    return paths.etc_dir == Path("/etc")


def _file_contains_marker(path: Path, marker: str = DESKTOP_MARKER) -> bool:
    try:
        if not path.is_file():
            return False
        data = path.read_text(encoding="utf-8", errors="ignore")[:8192]
        return marker in data
    except OSError:
        return False


def _config_binary_override(config: Any) -> Optional[str]:
    if config is None:
        return None
    val = ""
    if hasattr(config, "get"):
        try:
            val = str(config.get("desktop", "binary_path", "") or "").strip()
        except TypeError:
            desktop_sec = config.get("desktop")
            if isinstance(desktop_sec, Mapping):
                val = str(desktop_sec.get("binary_path", "") or "").strip()
    if val:
        return val
    return None


def _parse_desktop_exec(entry_path: Path) -> Optional[str]:
    """Extract executable path from a .desktop file's Exec= line."""
    try:
        text = entry_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("Exec="):
            continue
        cmd = stripped[5:].strip()
        cmd = _FIELD_CODES_RE.sub("", cmd).strip()
        if not cmd:
            return None
        try:
            tokens = shlex.split(cmd)
        except ValueError:
            tokens = cmd.split()
        if not tokens:
            return None
        return tokens[0]
    return None


def _parse_macos_app_binary(app_path: Path) -> Optional[Path]:
    """Resolve CFBundleExecutable inside a macOS .app bundle."""
    plist_path = app_path / "Contents" / "Info.plist"
    if plist_path.is_file():
        try:
            with plist_path.open("rb") as fh:
                data = plistlib.load(fh)
            exe_name = data.get("CFBundleExecutable")
            if isinstance(exe_name, str) and exe_name.strip():
                cand = app_path / "Contents" / "MacOS" / exe_name.strip()
                if cand.is_file():
                    return cand
        except Exception:
            pass
    macos_dir = app_path / "Contents" / "MacOS"
    if macos_dir.is_dir():
        for name in ("OpenCode", "ai.opencode.desktop", "opencode"):
            cand = macos_dir / name
            if cand.is_file():
                return cand
        try:
            for cand in sorted(macos_dir.iterdir()):
                if cand.is_file() and os.access(cand, os.X_OK):
                    return cand
        except OSError:
            pass
    return None


def _linux_system_apps_dirs(
    paths: Paths,
    env: Mapping[str, str],
    system_apps_dirs: Optional[Sequence[Path]] = None,
) -> List[Path]:
    if system_apps_dirs is not None:
        return [Path(d) for d in system_apps_dirs]
    override = env.get("SETHOP_DESKTOP_SYSTEM_APPS", "").strip()
    if override:
        return [Path(p) for p in override.split(os.pathsep) if p.strip()]
    dirs: List[Path] = [
        paths.home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
    ]
    if _allow_system_paths(paths):
        dirs.extend(
            [
                Path("/usr/share/applications"),
                Path("/usr/local/share/applications"),
                Path("/var/lib/flatpak/exports/share/applications"),
            ]
        )
    return dirs


def _linux_system_bin_candidates(
    paths: Paths,
    system_bin_candidates: Optional[Sequence[Path]] = None,
) -> List[Path]:
    if system_bin_candidates is not None:
        return [Path(p) for p in system_bin_candidates]
    if _allow_system_paths(paths):
        return [Path("/usr/bin/opencode"), Path("/opt/OpenCode/ai.opencode")]
    return []


def _macos_app_candidates(paths: Paths) -> List[Path]:
    cands: List[Path] = [paths.home / "Applications" / "OpenCode.app"]
    if _allow_system_paths(paths):
        cands.insert(0, Path("/Applications/OpenCode.app"))
    return cands


def _windows_exe_candidates(paths: Paths, env: Mapping[str, str]) -> List[Path]:
    cands: List[Path] = []
    local = paths.local_appdata or (
        Path(env["LOCALAPPDATA"]) if env.get("LOCALAPPDATA") else paths.home / "AppData" / "Local"
    )
    cands.extend(
        [
            local / "Programs" / "OpenCode" / "OpenCode.exe",
            local / "Programs" / "opencode-desktop" / "OpenCode.exe",
            local / "Programs" / "opencode" / "OpenCode.exe",
            local / "OpenCode" / "OpenCode.exe",
        ]
    )
    if _allow_system_paths(paths):
        prog = env.get("ProgramFiles") or r"C:\Program Files"
        cands.append(Path(prog) / "OpenCode" / "OpenCode.exe")
        prog86 = env.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
        cands.append(Path(prog86) / "OpenCode" / "OpenCode.exe")
    return cands


def _windows_start_menu_shortcut(paths: Paths, env: Mapping[str, str]) -> Path:
    appdata = paths.appdata or (
        Path(env["APPDATA"]) if env.get("APPDATA") else paths.home / "AppData" / "Roaming"
    )
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "OpenCode (sethop).lnk"


# ---------------------------------------------------------------------------
# Managed OpenCode slash commands
# ---------------------------------------------------------------------------


def _render_command_md(description: str, body: str) -> str:
    return (
        "---\n"
        f"description: {description}\n"
        "---\n\n"
        f"{COMMAND_MARKER}\n\n"
        f"{body}"
    )


def _commands_installed(commands_dir: Path) -> bool:
    if not commands_dir.is_dir():
        return False
    for name in MANAGED_COMMANDS:
        path = commands_dir / name
        if _file_contains_marker(path, COMMAND_MARKER):
            return True
    return False


def install_opencode_commands(paths: Paths, *, dry_run: bool = False) -> Tuple[int, List[Path]]:
    """Install managed /sethop* slash commands into OpenCode commands directory."""
    cmd_dir = paths.opencode_commands_dir
    installed: List[Path] = []
    for name, (desc, body) in sorted(MANAGED_COMMANDS.items()):
        dest = cmd_dir / name
        if dest.exists() and not _file_contains_marker(dest, COMMAND_MARKER):
            # Never overwrite a user-owned command file.
            continue
        if not dry_run:
            cmd_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_text(dest, _render_command_md(desc, body), mode=0o644)
        installed.append(dest)
    return len(installed), installed


def remove_opencode_commands(paths: Paths, *, dry_run: bool = False) -> Tuple[int, List[Path]]:
    """Remove only sethop-managed slash commands, leaving user files untouched."""
    cmd_dir = paths.opencode_commands_dir
    if not cmd_dir.is_dir():
        return 0, []
    removed: List[Path] = []
    for name in sorted(MANAGED_COMMANDS):
        dest = cmd_dir / name
        if not dest.is_file():
            continue
        if not _file_contains_marker(dest, COMMAND_MARKER):
            continue
        if not dry_run:
            try:
                dest.unlink()
            except OSError:
                continue
        removed.append(dest)
    return len(removed), removed


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def is_desktop_gui_binary(
    cand: str,
    paths: Paths,
    *,
    env: Optional[Mapping[str, str]] = None,
    system_apps_dirs: Optional[Sequence[Path]] = None,
) -> bool:
    """Return True if ``cand`` appears to be the Linux OpenCode Desktop GUI binary."""
    if paths.platform != "linux" or not cand:
        return False
    env_map = os.environ if env is None else env
    try:
        cand_path = Path(cand)
        cand_resolved = str(cand_path.resolve()) if cand_path.exists() else str(cand_path)
    except OSError:
        cand_resolved = str(cand)

    if _allow_system_paths(paths) and cand_resolved in ("/opt/OpenCode/ai.opencode",):
        return True
    if cand_path.name == "opencode-desktop":
        return True

    apps_dirs: List[Path] = [paths.xdg_applications_dir]
    apps_dirs.extend(_linux_system_apps_dirs(paths, env_map, system_apps_dirs))
    for apps_dir in apps_dirs:
        if not apps_dir.is_dir():
            continue
        for fname in LINUX_DESKTOP_NAMES:
            entry = apps_dir / fname
            if not entry.is_file() or _file_contains_marker(entry, DESKTOP_MARKER):
                continue
            exec_bin = _parse_desktop_exec(entry)
            if not exec_bin:
                continue
            try:
                exec_resolved = str(Path(exec_bin).resolve()) if Path(exec_bin).exists() else exec_bin
            except OSError:
                exec_resolved = exec_bin
            if cand_resolved == exec_resolved or str(cand_path) == exec_bin:
                return True
    return False


def detect_desktop(
    paths: Paths,
    *,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[Callable[..., Any]] = None,
    check_running: bool = False,
    config: Any = None,
    system_apps_dirs: Optional[Sequence[Path]] = None,
    system_bin_candidates: Optional[Sequence[Path]] = None,
) -> DesktopInfo:
    """Detect OpenCode Desktop installation, wrapping state, and commands."""
    env_map = os.environ if env is None else env
    plat = paths.platform
    override = _config_binary_override(config)
    cmd_dir = paths.opencode_commands_dir
    cmds_ok = _commands_installed(cmd_dir)

    binary_path: Optional[str] = None
    entries: List[str] = []
    wrapped = False
    wrap_kind = "none"
    launcher_path: Optional[str] = None

    if override and Path(override).exists():
        binary_path = str(Path(override))

    if plat == "linux":
        sys_dirs = _linux_system_apps_dirs(paths, env_map, system_apps_dirs)
        user_apps = paths.xdg_applications_dir
        for d in sys_dirs:
            for fname in LINUX_DESKTOP_NAMES:
                p = d / fname
                if p.is_file():
                    entries.append(str(p))
                    if binary_path is None:
                        exe = _parse_desktop_exec(p)
                        if exe and not exe.endswith(DESKTOP_MARKER) and Path(exe).exists():
                            binary_path = exe
        # Check user applications dir for unmanaged entries or sethop overrides.
        user_wrapped_entries: List[str] = []
        if user_apps.is_dir():
            for fname in LINUX_DESKTOP_NAMES:
                p = user_apps / fname
                if not p.is_file():
                    continue
                if _file_contains_marker(p, DESKTOP_MARKER):
                    user_wrapped_entries.append(str(p))
                else:
                    entries.append(str(p))
                    if binary_path is None:
                        exe = _parse_desktop_exec(p)
                        if exe and not exe.endswith(DESKTOP_MARKER) and Path(exe).exists():
                            binary_path = exe
        if binary_path is None:
            local_cands = [paths.bin_dir / "opencode-desktop"]
            local_cands.extend(_linux_system_bin_candidates(paths, system_bin_candidates))
            for cand in local_cands:
                if cand.exists() and not is_lane_shim(cand):
                    binary_path = str(cand)
                    break
        if binary_path is None:
            apps_home = paths.home / "Applications"
            if apps_home.is_dir():
                for appimage in sorted(apps_home.glob("OpenCode*.AppImage")):
                    if appimage.is_file() and os.access(appimage, os.X_OK):
                        binary_path = str(appimage)
                        break

        if _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER):
            launcher_path = str(paths.desktop_launcher)
            if user_wrapped_entries:
                wrapped = True
                wrap_kind = "xdg"
            else:
                wrapped = True
                wrap_kind = "launcher"
        installed = bool(binary_path or entries)

    elif plat == "macos":
        if binary_path is None:
            for app in _macos_app_candidates(paths):
                if app.is_dir():
                    entries.append(str(app))
                    exe = _parse_macos_app_binary(app)
                    if exe is not None:
                        binary_path = str(exe)
                        break
        has_launcher = _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER)
        has_bundle = paths.macos_launcher_app.is_dir() and _file_contains_marker(
            paths.macos_launcher_app / "Contents" / "MacOS" / "sethop-desktop-launcher",
            DESKTOP_MARKER,
        )
        if has_launcher:
            launcher_path = str(paths.desktop_launcher)
        if has_bundle:
            wrapped = True
            wrap_kind = "app_bundle"
        elif has_launcher:
            wrapped = True
            wrap_kind = "launcher"
        installed = bool(binary_path or entries)

    elif plat == "windows":
        if binary_path is None:
            for cand in _windows_exe_candidates(paths, env_map):
                if cand.is_file():
                    binary_path = str(cand)
                    break
        if _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER):
            launcher_path = str(paths.desktop_launcher)
            wrapped = True
            wrap_kind = "windows_cmd"
        installed = bool(binary_path)
    else:
        installed = bool(binary_path)

    running = False
    pids: List[int] = []
    if check_running and installed:
        pids = find_desktop_pids(paths, runner=runner, env=env_map, binary_path=binary_path)
        running = bool(pids)

    if not installed:
        detail = "not installed"
    elif wrapped:
        detail = f"routed ({wrap_kind})"
    else:
        detail = "installed (direct / unwrapped)"
    if running:
        detail += f", running ({len(pids)})"

    return DesktopInfo(
        installed=installed,
        platform=plat,
        binary_path=binary_path,
        desktop_entries=entries,
        launcher_path=launcher_path,
        wrapped=wrapped,
        wrap_kind=wrap_kind,
        running=running,
        pids=pids,
        commands_installed=cmds_ok,
        commands_dir=str(cmd_dir),
        detail=detail,
    )


# ---------------------------------------------------------------------------
# Launcher generation & enable / disable
# ---------------------------------------------------------------------------


def _posix_desktop_launcher(paths: Paths, target_bin: Path, proxy_url: str) -> str:
    env_file_q = shlex.quote(str(paths.proxy_env_file))
    bin_q = shlex.quote(str(target_bin))
    url_q = shlex.quote(proxy_url)
    return (
        "#!/usr/bin/env bash\n"
        f"# {DESKTOP_MARKER}: loopback-safe proxy wrapper for OpenCode Desktop\n"
        f"SETHOP_DESKTOP_BIN={bin_q}\n"
        f"SETHOP_PROXY_URL={url_q}\n"
        f'SETHOP_NO_PROXY="{DEFAULT_NO_PROXY}"\n'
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
        f'export NO_PROXY="${{SETHOP_NO_PROXY:-{DEFAULT_NO_PROXY}}}"\n'
        'export no_proxy="$NO_PROXY"\n'
        'exec "$SETHOP_DESKTOP_BIN" "$@"\n'
    )


def _rewrite_desktop_entry(source_text: Optional[str], launcher_path: Path, name_fallback: str = "OpenCode") -> str:
    """Create a managed XDG .desktop override pointing Exec= at launcher_path."""
    exec_line = f"Exec={launcher_path} %u"
    if not source_text:
        return (
            f"# Managed by {DESKTOP_MARKER}\n"
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={name_fallback}\n"
            f"{exec_line}\n"
            "Icon=opencode\n"
            "StartupWMClass=ai.opencode.desktop\n"
            "Categories=Development;\n"
            "Terminal=false\n"
            "MimeType=x-scheme-handler/opencode;\n"
        )
    out_lines: List[str] = [f"# Managed by {DESKTOP_MARKER}"]
    saw_exec = False
    for line in source_text.splitlines():
        if line.strip().startswith(f"# Managed by {DESKTOP_MARKER}"):
            continue
        if line.strip().startswith("Exec="):
            if not saw_exec:
                out_lines.append(exec_line)
                saw_exec = True
            continue
        out_lines.append(line)
    if not saw_exec:
        out_lines.append(exec_line)
    return "\n".join(out_lines) + "\n"


def _macos_find_icon(app_path: Path) -> Optional[Path]:
    """Locate the .icns icon file inside a macOS .app bundle."""
    resources = app_path / "Contents" / "Resources"
    if not resources.is_dir():
        return None
    plist_path = app_path / "Contents" / "Info.plist"
    if plist_path.is_file():
        try:
            with plist_path.open("rb") as fh:
                data = plistlib.load(fh)
            icon_val = data.get("CFBundleIconFile")
            if isinstance(icon_val, str) and icon_val.strip():
                icon_name = icon_val.strip()
                if not icon_name.endswith(".icns"):
                    icon_name = f"{icon_name}.icns"
                cand = resources / icon_name
                if cand.is_file():
                    return cand
        except Exception:
            pass
    icons = sorted(resources.glob("*.icns"))
    return icons[0] if icons else None


def _macos_info_plist(icon_name: Optional[str] = None) -> str:
    icon_xml = ""
    if icon_name:
        icon_xml = f"  <key>CFBundleIconFile</key>\n  <string>{icon_name}</string>\n"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "  <key>CFBundleExecutable</key>\n"
        "  <string>sethop-desktop-launcher</string>\n"
        f"{icon_xml}"
        "  <key>CFBundleIdentifier</key>\n"
        "  <string>cfd.openhop.sethop.desktop</string>\n"
        "  <key>CFBundleName</key>\n"
        "  <string>OpenCode (sethop)</string>\n"
        "  <key>CFBundlePackageType</key>\n"
        "  <string>APPL</string>\n"
        "  <key>CFBundleShortVersionString</key>\n"
        "  <string>1.0</string>\n"
        "</dict>\n"
        "</plist>\n"
    )


def _macos_bundle_launcher(launcher_path: Path) -> str:
    return (
        "#!/usr/bin/env bash\n"
        f"# {DESKTOP_MARKER}: macOS app bundle shim\n"
        f"exec {shlex.quote(str(launcher_path))} \"$@\"\n"
    )


def _windows_desktop_cmd(paths: Paths, target_exe: Path, proxy_url: str) -> str:
    env_file = str(paths.proxy_env_file)
    return (
        "@echo off\r\n"
        f"rem {DESKTOP_MARKER}: loopback-safe proxy wrapper for OpenCode Desktop\r\n"
        "setlocal\r\n"
        f'set "SETHOP_PROXY_URL={proxy_url}"\r\n'
        f'set "SETHOP_NO_PROXY={DEFAULT_NO_PROXY}"\r\n'
        f'if exist "{env_file}" (\r\n'
        f'    for /f "usebackq tokens=1,* delims==" %%A in ("{env_file}") do (\r\n'
        '        if /I "%%A"=="SETHOP_PROXY_URL" set "SETHOP_PROXY_URL=%%~B"\r\n'
        '        if /I "%%A"=="SETHOP_NO_PROXY" set "SETHOP_NO_PROXY=%%~B"\r\n'
        "    )\r\n"
        ")\r\n"
        'if defined SETHOP_PROXY_URL set "SETHOP_PROXY_URL=%SETHOP_PROXY_URL:\'=%"\r\n'
        'if defined SETHOP_NO_PROXY set "SETHOP_NO_PROXY=%SETHOP_NO_PROXY:\'=%"\r\n'
        'if not "%SETHOP_PROXY_URL%"=="" (\r\n'
        '    set "HTTP_PROXY=%SETHOP_PROXY_URL%"\r\n'
        '    set "HTTPS_PROXY=%SETHOP_PROXY_URL%"\r\n'
        '    set "ALL_PROXY=%SETHOP_PROXY_URL%"\r\n'
        '    set "http_proxy=%SETHOP_PROXY_URL%"\r\n'
        '    set "https_proxy=%SETHOP_PROXY_URL%"\r\n'
        '    set "all_proxy=%SETHOP_PROXY_URL%"\r\n'
        ")\r\n"
        'set "NO_PROXY=%SETHOP_NO_PROXY%"\r\n'
        'set "no_proxy=%SETHOP_NO_PROXY%"\r\n'
        f'start "" "{target_exe}" %*\r\n'
    )


def _windows_desktop_vbs(cmd_path: Path) -> str:
    escaped = str(cmd_path).replace('"', '""')
    return (
        f"' {DESKTOP_MARKER}: windowless launcher for sethop-desktop.cmd\r\n"
        'Set WshShell = CreateObject("WScript.Shell")\r\n'
        f'cmd = """{escaped}"""\r\n'
        "For Each arg In WScript.Arguments\r\n"
        '    cmd = cmd & " """ & Replace(arg, """", """""") & """"\r\n'
        "Next\r\n"
        "WshShell.Run cmd, 0, False\r\n"
    )


def enable_desktop(
    paths: Paths,
    manifest: Optional[Dict[str, Any]] = None,
    *,
    proxy_url: Optional[str] = None,
    install_commands: bool = True,
    dry_run: bool = False,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[Callable[..., Any]] = None,
    config: Any = None,
    system_apps_dirs: Optional[Sequence[Path]] = None,
    system_bin_candidates: Optional[Sequence[Path]] = None,
) -> Tuple[bool, str]:
    """Wrap OpenCode Desktop with loopback-safe proxy injection and slash commands."""
    env_map = os.environ if env is None else env
    info = detect_desktop(
        paths,
        env=env_map,
        config=config,
        system_apps_dirs=system_apps_dirs,
        system_bin_candidates=system_bin_candidates,
    )
    if not info.installed or not info.binary_path:
        return False, "OpenCode Desktop not found"

    effective_proxy = _default_shim_proxy_url(paths, proxy_url)
    target_bin = Path(info.binary_path)

    if dry_run:
        return True, f"Would enable OpenCode Desktop wrapper at {paths.desktop_launcher} -> {target_bin}"

    if proxy_url or not paths.proxy_env_file.exists():
        write_proxy_env(paths, effective_proxy, no_proxy=DEFAULT_NO_PROXY)

    if paths.platform == "linux":
        paths.bin_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            paths.desktop_launcher,
            _posix_desktop_launcher(paths, target_bin, effective_proxy),
            mode=0o755,
        )
        user_apps = paths.xdg_applications_dir
        user_apps.mkdir(parents=True, exist_ok=True)
        sys_dirs = _linux_system_apps_dirs(paths, env_map, system_apps_dirs)
        written_names: List[str] = []
        for fname in LINUX_DESKTOP_NAMES:
            src_entry: Optional[Path] = None
            for d in sys_dirs:
                cand = d / fname
                if cand.is_file():
                    src_entry = cand
                    break
            dest_entry = user_apps / fname
            if dest_entry.is_file() and not _file_contains_marker(dest_entry, DESKTOP_MARKER):
                # Back up pre-existing unmanaged user .desktop override once.
                backup_path = paths.desktop_backups_dir / fname
                if not backup_path.exists():
                    backup_path.parent.mkdir(parents=True, exist_ok=True)
                    copy_file_atomic(dest_entry, backup_path, mode=0o644)
                    if manifest is not None:
                        record_backup(manifest, dest_entry, backup_path)
                src_text = dest_entry.read_text(encoding="utf-8", errors="ignore")
            elif src_entry is not None:
                src_text = src_entry.read_text(encoding="utf-8", errors="ignore")
            elif fname == LINUX_DESKTOP_NAMES[0]:
                src_text = None
            else:
                continue
            atomic_write_text(
                dest_entry,
                _rewrite_desktop_entry(src_text, paths.desktop_launcher),
                mode=0o644,
            )
            written_names.append(fname)

        # Best-effort desktop database refresh.
        if shutil.which("update-desktop-database", path=env_map.get("PATH")):
            _call_runner(runner, ["update-desktop-database", str(user_apps)], timeout=5.0, env=env_map)

        msg = f"OpenCode Desktop routed via {paths.desktop_launcher} ({len(written_names)} .desktop override(s))"

    elif paths.platform == "macos":
        paths.bin_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            paths.desktop_launcher,
            _posix_desktop_launcher(paths, target_bin, effective_proxy),
            mode=0o755,
        )
        contents = paths.macos_launcher_app / "Contents"
        macos_dir = contents / "MacOS"
        macos_dir.mkdir(parents=True, exist_ok=True)
        icon_name: Optional[str] = None
        if info.desktop_entries:
            icon_src = _macos_find_icon(Path(info.desktop_entries[0]))
            if icon_src is not None:
                res_dir = contents / "Resources"
                res_dir.mkdir(parents=True, exist_ok=True)
                dest_icon = res_dir / icon_src.name
                try:
                    copy_file_atomic(icon_src, dest_icon, mode=0o644)
                    icon_name = icon_src.name
                except OSError:
                    icon_name = None
        atomic_write_text(contents / "Info.plist", _macos_info_plist(icon_name=icon_name), mode=0o644)
        atomic_write_text(
            macos_dir / "sethop-desktop-launcher",
            _macos_bundle_launcher(paths.desktop_launcher),
            mode=0o755,
        )
        msg = f"OpenCode Desktop routed via {paths.macos_launcher_app}"

    elif paths.platform == "windows":
        paths.share_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            paths.desktop_launcher,
            _windows_desktop_cmd(paths, target_bin, effective_proxy),
            mode=0o644,
        )
        atomic_write_text(
            paths.desktop_vbs_launcher,
            _windows_desktop_vbs(paths.desktop_launcher),
            mode=0o644,
        )
        shortcut = _windows_start_menu_shortcut(paths, env_map)
        try:
            shortcut.parent.mkdir(parents=True, exist_ok=True)
            ps_script = (
                "$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
                f"'{str(shortcut).replace(chr(39), chr(39)*2)}'); "
                f"$s.TargetPath = 'wscript.exe'; "
                f"$s.Arguments = '\"{str(paths.desktop_vbs_launcher)}\"'; "
                f"$s.IconLocation = '{str(target_bin)},0'; "
                "$s.Save()"
            )
            _call_runner(runner, ["powershell", "-NoProfile", "-Command", ps_script], timeout=10.0, env=env_map)
        except OSError:
            pass
        msg = f"OpenCode Desktop routed via {paths.desktop_launcher}"
    else:
        return False, f"unsupported platform: {paths.platform}"

    if install_commands:
        count, _ = install_opencode_commands(paths, dry_run=dry_run)
        if count:
            msg += f" + {count} slash command(s)"
    return True, msg


def disable_desktop(
    paths: Paths,
    manifest: Optional[Dict[str, Any]] = None,
    *,
    keep_commands: bool = False,
    dry_run: bool = False,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> Tuple[bool, str]:
    """Remove sethop-managed OpenCode Desktop wrappers and restore user backups."""
    env_map = os.environ if env is None else env
    removed: List[str] = []

    if paths.platform == "linux":
        if _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER):
            if not dry_run:
                paths.desktop_launcher.unlink(missing_ok=True)
            removed.append(str(paths.desktop_launcher))

        user_apps = paths.xdg_applications_dir
        for fname in LINUX_DESKTOP_NAMES:
            dest_entry = user_apps / fname
            if dest_entry.is_file() and _file_contains_marker(dest_entry, DESKTOP_MARKER):
                backup_path = paths.desktop_backups_dir / fname
                if backup_path.is_file():
                    rec = find_backup(manifest, dest_entry)
                    if rec and rec.get("sha256"):
                        try:
                            actual = sha256_file(backup_path)
                        except OSError as exc:
                            return False, f"Cannot read desktop backup {backup_path}: {exc}"
                        if actual != rec["sha256"]:
                            return False, (
                                f"Refusing to restore {backup_path}: SHA-256 mismatch"
                            )
                    if not dry_run:
                        copy_file_atomic(backup_path, dest_entry, mode=0o644)
                        backup_path.unlink(missing_ok=True)
                    removed.append(f"restored {dest_entry}")
                else:
                    if not dry_run:
                        dest_entry.unlink(missing_ok=True)
                    removed.append(str(dest_entry))

        if not dry_run and user_apps.is_dir() and shutil.which("update-desktop-database", path=env_map.get("PATH")):
            _call_runner(runner, ["update-desktop-database", str(user_apps)], timeout=5.0, env=env_map)

    elif paths.platform == "macos":
        if _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER):
            if not dry_run:
                paths.desktop_launcher.unlink(missing_ok=True)
            removed.append(str(paths.desktop_launcher))
        if paths.macos_launcher_app.is_dir():
            inner = paths.macos_launcher_app / "Contents" / "MacOS" / "sethop-desktop-launcher"
            if _file_contains_marker(inner, DESKTOP_MARKER):
                if not dry_run:
                    shutil.rmtree(paths.macos_launcher_app, ignore_errors=True)
                removed.append(str(paths.macos_launcher_app))

    elif paths.platform == "windows":
        if _file_contains_marker(paths.desktop_launcher, DESKTOP_MARKER):
            if not dry_run:
                paths.desktop_launcher.unlink(missing_ok=True)
            removed.append(str(paths.desktop_launcher))
        if _file_contains_marker(paths.desktop_vbs_launcher, DESKTOP_MARKER):
            if not dry_run:
                paths.desktop_vbs_launcher.unlink(missing_ok=True)
            removed.append(str(paths.desktop_vbs_launcher))
        shortcut = _windows_start_menu_shortcut(paths, env_map)
        if shortcut.is_file():
            if not dry_run:
                shortcut.unlink(missing_ok=True)
            removed.append(str(shortcut))

    if not keep_commands:
        count, _ = remove_opencode_commands(paths, dry_run=dry_run)
        if count:
            removed.append(f"{count} slash command(s)")

    if not removed:
        return True, "No OpenCode Desktop wrapper present"
    prefix = "Would remove" if dry_run else "Removed"
    return True, f"{prefix} OpenCode Desktop integration ({', '.join(removed)})"


# ---------------------------------------------------------------------------
# Process lifecycle
# ---------------------------------------------------------------------------


def find_desktop_pids(
    paths: Paths,
    *,
    runner: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    binary_path: Optional[str] = None,
) -> List[int]:
    """Find running OpenCode Desktop GUI PIDs, excluding CLI and sidecar service."""
    env_map = os.environ if env is None else env
    my_pid = os.getpid()
    pids: List[int] = []

    if paths.platform == "windows":
        ps_cmd = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.Name -ieq 'OpenCode.exe' -and ($_.CommandLine -notmatch '--service') } | "
            "Select-Object -ExpandProperty ProcessId"
        )
        rc, out, _, run_err = _call_runner(
            runner, ["powershell", "-NoProfile", "-Command", ps_cmd], timeout=8.0, env=env_map
        )
        if run_err or rc != 0:
            return []
        for line in (out or "").splitlines():
            tok = line.strip()
            if tok.isdigit() and int(tok) != my_pid:
                pids.append(int(tok))
        return pids

    rc, out, _, run_err = _call_runner(runner, ["ps", "-eo", "pid=,args="], timeout=8.0, env=env_map)
    if run_err or rc != 0:
        return []

    target_resolved = ""
    if binary_path:
        try:
            target_resolved = str(Path(binary_path).resolve()) if Path(binary_path).exists() else str(binary_path)
        except OSError:
            target_resolved = str(binary_path)
    real_cli = str(paths.real_opencode)

    for line in (out or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        if pid == my_pid:
            continue
        args = parts[1]
        tokens = args.split()
        if not tokens:
            continue
        exe = tokens[0]
        # Skip CLI sidecar service and headless CLI invocations.
        if "serve" in tokens[1:] and "--service" in tokens[1:]:
            continue
        if exe == real_cli or exe.endswith("/.opencode/bin/opencode"):
            continue
        exe_name = Path(exe).name.lower()
        if target_resolved and (exe == binary_path or exe == target_resolved):
            pids.append(pid)
        elif exe_name in ("opencode-desktop", "ai.opencode", "ai.opencode.desktop"):
            pids.append(pid)
        elif paths.platform == "macos" and "OpenCode.app/Contents/MacOS/" in exe:
            pids.append(pid)
        elif paths.platform == "linux" and exe == "/usr/bin/opencode" and _allow_system_paths(paths):
            pids.append(pid)
    return sorted(set(pids))


def stop_desktop(
    paths: Paths,
    *,
    runner: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    dry_run: bool = False,
    binary_path: Optional[str] = None,
) -> Tuple[int, str]:
    """Stop running OpenCode Desktop GUI processes and stale background service."""
    env_map = os.environ if env is None else env
    pids = find_desktop_pids(paths, runner=runner, env=env_map, binary_path=binary_path)
    stopped = 0
    if dry_run:
        svc_count, _ = stop_opencode_service(paths, runner=runner or run_cmd, env=env_map, dry_run=True)
        return len(pids) + svc_count, f"Would stop {len(pids)} desktop process(es) and {svc_count} service(s)"

    for pid in pids:
        if paths.platform == "windows":
            rc, _, _, err = _call_runner(runner, ["taskkill", "/PID", str(pid), "/F"], timeout=10.0, env=env_map)
            if rc == 0 and not err:
                stopped += 1
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped += 1
            except (ProcessLookupError, OSError):
                continue

    svc_count, _ = stop_opencode_service(paths, runner=runner or run_cmd, env=env_map, dry_run=False)
    total = stopped + svc_count
    if total == 0:
        return 0, "OpenCode Desktop is not running"
    return total, f"Stopped {stopped} desktop process(es) and {svc_count} background service(s)"


def launch_desktop(
    paths: Paths,
    *,
    routed: Optional[bool] = None,
    runner: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    popen_fn: Optional[Callable[..., Any]] = None,
    dry_run: bool = False,
    config: Any = None,
    system_apps_dirs: Optional[Sequence[Path]] = None,
    system_bin_candidates: Optional[Sequence[Path]] = None,
) -> Tuple[bool, str]:
    """Launch OpenCode Desktop either routed through sethop or direct."""
    env_map = dict(os.environ if env is None else env)
    info = detect_desktop(
        paths,
        env=env_map,
        config=config,
        system_apps_dirs=system_apps_dirs,
        system_bin_candidates=system_bin_candidates,
    )
    if not info.installed or not info.binary_path:
        return False, "OpenCode Desktop not found"

    use_routed = info.wrapped if routed is None else bool(routed)
    spawn = popen_fn or subprocess.Popen

    if use_routed:
        if not info.wrapped or not paths.desktop_launcher.exists():
            return False, "OpenCode Desktop wrapper is not enabled — run `sethop desktop enable` first"
        if paths.platform == "windows":
            argv = ["cmd.exe", "/c", str(paths.desktop_launcher)]
        else:
            argv = [str(paths.desktop_launcher)]
        mode_label = "routed"
    else:
        for k in _PROXY_ENV_KEYS:
            env_map.pop(k, None)
        argv = [info.binary_path]
        mode_label = "direct"

    if dry_run:
        return True, f"Would launch OpenCode Desktop ({mode_label}): {' '.join(argv)}"

    kwargs: Dict[str, Any] = {
        "env": env_map,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    else:
        kwargs["start_new_session"] = True
    try:
        spawn(argv, **kwargs)
    except OSError as exc:
        return False, f"Failed to launch OpenCode Desktop: {exc}"
    return True, f"Launched OpenCode Desktop ({mode_label})"


def restart_desktop(
    paths: Paths,
    *,
    routed: Optional[bool] = None,
    runner: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    popen_fn: Optional[Callable[..., Any]] = None,
    dry_run: bool = False,
    config: Any = None,
    system_apps_dirs: Optional[Sequence[Path]] = None,
    system_bin_candidates: Optional[Sequence[Path]] = None,
) -> Tuple[bool, str]:
    """Stop OpenCode Desktop (and stale sidecar service) then relaunch it."""
    env_map = os.environ if env is None else env
    info = detect_desktop(
        paths,
        env=env_map,
        config=config,
        system_apps_dirs=system_apps_dirs,
        system_bin_candidates=system_bin_candidates,
    )
    if not info.installed or not info.binary_path:
        return False, "OpenCode Desktop not found"
    _, stop_msg = stop_desktop(paths, runner=runner, env=env_map, dry_run=dry_run, binary_path=info.binary_path)
    ok_launch, launch_msg = launch_desktop(
        paths,
        routed=routed,
        runner=runner,
        env=env_map,
        popen_fn=popen_fn,
        dry_run=dry_run,
        config=config,
        system_apps_dirs=system_apps_dirs,
        system_bin_candidates=system_bin_candidates,
    )
    if not ok_launch:
        return False, f"{stop_msg}; {launch_msg}"
    return True, f"{stop_msg}; {launch_msg}"


__all__ = [
    "COMMAND_MARKER",
    "DESKTOP_MARKER",
    "DesktopInfo",
    "LINUX_DESKTOP_NAMES",
    "MANAGED_COMMANDS",
    "detect_desktop",
    "disable_desktop",
    "enable_desktop",
    "find_desktop_pids",
    "install_opencode_commands",
    "is_desktop_gui_binary",
    "launch_desktop",
    "remove_opencode_commands",
    "restart_desktop",
    "stop_desktop",
]
