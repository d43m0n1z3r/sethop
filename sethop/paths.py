"""Resolved filesystem locations for sethop and openhop.

Everything is derived from an explicit environment mapping so tests can point
HOME / LOCALAPPDATA / XDG_* at a temporary directory and never touch a live
installation.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional


def detect_platform() -> str:
    if os.name == "nt":
        return "windows"
    import sys

    if sys.platform == "darwin":
        return "macos"
    return "linux"


@dataclass(frozen=True)
class Paths:
    home: Path
    platform: str
    etc_dir: Path
    local_appdata: Optional[Path] = None
    appdata: Optional[Path] = None
    xdg_state_home: Optional[Path] = None
    xdg_config_home: Optional[Path] = None
    xdg_data_home: Optional[Path] = None
    config_override: Optional[Path] = None

    # ---------------------------------------------------------------- factories
    @classmethod
    def resolve(
        cls,
        platform: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        home: Optional[Path] = None,
        etc_dir: Optional[Path] = None,
        config_path: Optional[Path] = None,
    ) -> "Paths":
        env = dict(os.environ if env is None else env)
        plat = platform or detect_platform()
        if home is None:
            if plat == "windows":
                home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
            else:
                home = Path(env.get("HOME") or Path.home())
        local = None
        appdata = None
        if plat == "windows":
            local = Path(env.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
            appdata = Path(env.get("APPDATA") or (home / "AppData" / "Roaming"))
        xdg_state = env.get("XDG_STATE_HOME")
        xdg_config = env.get("XDG_CONFIG_HOME")
        xdg_data = env.get("XDG_DATA_HOME")
        cfg_override: Optional[Path] = Path(config_path) if config_path is not None else None
        if cfg_override is None and env.get("SETHOP_CONFIG"):
            cfg_override = Path(env["SETHOP_CONFIG"])
        if etc_dir is None:
            # SETHOP_ETC_DIR exists for test isolation and custom prefixes;
            # production always uses /etc.
            override = env.get("SETHOP_ETC_DIR")
            etc_dir = Path(override) if override else Path("/etc")
        return cls(
            home=Path(home),
            platform=plat,
            etc_dir=Path(etc_dir),
            local_appdata=local,
            appdata=appdata,
            xdg_state_home=Path(xdg_state) if xdg_state else None,
            xdg_config_home=Path(xdg_config) if xdg_config else None,
            xdg_data_home=Path(xdg_data) if xdg_data else None,
            config_override=cfg_override,
        )

    # ---------------------------------------------------------------- locations
    @property
    def share_dir(self) -> Path:
        if self.platform == "windows":
            assert self.local_appdata is not None
            return self.local_appdata / "sethop"
        return self.home / ".local" / "share" / "sethop"

    @property
    def bin_dir(self) -> Path:
        if self.platform == "windows":
            return self.share_dir
        return self.home / ".local" / "bin"

    @property
    def state_root(self) -> Path:
        if self.platform == "windows":
            assert self.local_appdata is not None
            return self.local_appdata / "sethop"
        if self.xdg_state_home is not None:
            return self.xdg_state_home
        return self.home / ".local" / "state"

    @property
    def state_dir(self) -> Path:
        """sethop's own state (install manifest, config/history)."""
        if self.platform == "windows":
            return self.share_dir
        return self.state_root / "sethop"

    @property
    def config_dir(self) -> Path:
        if self.platform == "windows":
            base = self.appdata or (self.home / "AppData" / "Roaming")
            return base / "sethop"
        if self.xdg_config_home is not None:
            return self.xdg_config_home / "sethop"
        return self.home / ".config" / "sethop"

    @property
    def config_file(self) -> Path:
        if self.config_override is not None:
            return self.config_override
        return self.config_dir / "config.toml"

    @property
    def history_file(self) -> Path:
        return self.state_dir / "history.jsonl"

    @property
    def collector_state_file(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def writer_lock_file(self) -> Path:
        return self.state_dir / "writer.lock"

    @property
    def web_state_file(self) -> Path:
        return self.state_dir / "web.json"

    @property
    def web_log_file(self) -> Path:
        return self.state_dir / "web.log"

    @property
    def guard_daemon_file(self) -> Path:
        return self.state_dir / "guard.json"

    @property
    def proxy_env_file(self) -> Path:
        return self.state_dir / "proxy.env"

    @property
    def proxy_daemon_file(self) -> Path:
        return self.state_dir / "proxy.json"

    @property
    def proxy_log_file(self) -> Path:
        return self.state_dir / "proxy.log"

    @property
    def sethop_opencode_backup(self) -> Path:
        return self.state_dir / "opencode.bak"

    @property
    def install_log_file(self) -> Path:
        return self.state_dir / "install.log"

    @property
    def opencode_log_dir(self) -> Path:
        if self.platform == "windows":
            assert self.local_appdata is not None
            return self.local_appdata / "openhop" / "logs"
        return self.home / ".local" / "share" / "opencode" / "log"

    @property
    def opencode_log_dirs(self) -> List[Path]:
        if self.platform == "windows":
            dirs: List[Path] = []
            if self.local_appdata is not None:
                dirs.append(self.local_appdata / "opencode" / "log")
            if self.appdata is not None:
                dirs.append(self.appdata / "ai.opencode.desktop" / "logs")
            if self.local_appdata is not None:
                dirs.append(self.local_appdata / "openhop" / "logs")
            return dirs
        if self.platform == "macos":
            return [
                self.home / ".local" / "share" / "opencode" / "log",
                self.home / "Library" / "Logs" / "ai.opencode.desktop",
            ]
        cfg_base = self.xdg_config_home or (self.home / ".config")
        return [
            self.home / ".local" / "share" / "opencode" / "log",
            cfg_base / "ai.opencode.desktop" / "logs",
        ]

    @property
    def desktop_launcher(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "sethop-desktop.cmd"
        return self.bin_dir / "sethop-desktop"

    @property
    def desktop_vbs_launcher(self) -> Path:
        return self.share_dir / "sethop-desktop.vbs"

    @property
    def xdg_applications_dir(self) -> Path:
        base = self.xdg_data_home or (self.home / ".local" / "share")
        return base / "applications"

    @property
    def desktop_backups_dir(self) -> Path:
        return self.state_dir / "desktop-backups"

    @property
    def macos_launcher_app(self) -> Path:
        return self.home / "Applications" / "OpenCode (sethop).app"

    @property
    def opencode_commands_dir(self) -> Path:
        if self.platform == "windows":
            return self.home / ".config" / "opencode" / "commands"
        base = self.xdg_config_home or (self.home / ".config")
        return base / "opencode" / "commands"

    @property
    def opencode_db_file(self) -> Path:
        if self.platform == "windows":
            assert self.local_appdata is not None
            return self.local_appdata / "opencode" / "opencode.db"
        return self.home / ".local" / "share" / "opencode" / "opencode.db"

    @property
    def dashboard_state_dir(self) -> Path:
        if self.platform == "windows":
            return self.share_dir
        return self.state_root / "sethop-dash"

    @property
    def dashboard_state_file(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "dashboard-state.json"
        return self.dashboard_state_dir / "state.json"

    @property
    def manifest_file(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "install-manifest.json"
        return self.state_dir / "install-manifest.json"

    @property
    def installed_release_file(self) -> Path:
        return self.share_dir / "release.json"

    @property
    def dashboard_py(self) -> Path:
        return self.share_dir / "dashboard.py"

    @property
    def package_dir(self) -> Path:
        return self.share_dir / "sethop"

    @property
    def dashboard_launcher(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "sethop-dash.cmd"
        return self.bin_dir / "sethop-dash"

    @property
    def cli_launcher(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "sethop.cmd"
        return self.bin_dir / "sethop"

    @property
    def toggle_script(self) -> Path:
        suffix = ".ps1" if self.platform == "windows" else ".sh"
        return self.share_dir / f"toggle{suffix}"

    @property
    def uninstall_script(self) -> Path:
        suffix = ".ps1" if self.platform == "windows" else ".sh"
        return self.share_dir / f"uninstall{suffix}"

    # ------------------------------------------------------- upstream openhop
    @property
    def openhop_data_dir(self) -> Path:
        return self.home / ".local" / "share" / "opencode-unlimited"

    @property
    def openhop_scripts_dir(self) -> Path:
        return self.openhop_data_dir / "scripts"

    @property
    def zen_lane_script(self) -> Path:
        return self.openhop_scripts_dir / "zen-lane.sh"

    @property
    def guard_state_file(self) -> Path:
        return self.openhop_data_dir / "guard" / "state.json"

    @property
    def opencode_backup(self) -> Path:
        return self.openhop_data_dir / "opencode.bak"

    @property
    def opencode_shim(self) -> Path:
        if self.platform == "windows":
            return self.share_dir / "opencode.cmd"
        return self.bin_dir / "opencode"

    @property
    def real_opencode(self) -> Path:
        return self.home / ".opencode" / "bin" / "opencode"

    @property
    def legacy_setup_dir(self) -> Path:
        return self.home / ".local" / "share" / "openhop-setup"

    @property
    def sudoers_file(self) -> Path:
        return self.etc_dir / "sudoers.d" / "opencode-unlimited"

    @property
    def launchd_plist(self) -> Path:
        return self.home / "Library" / "LaunchAgents" / "opencode-unlimited.plist"

    @property
    def vps_flag(self) -> Path:
        return self.etc_dir / "opencode-unlimited-vps.flag"

    @property
    def keeper_unit_file(self) -> Path:
        return self.etc_dir / "systemd" / "system" / "opencode-unlimited-keeper.service"

    @property
    def guard_unit_file(self) -> Path:
        return self.home / ".config" / "systemd" / "user" / "opencode-unlimited-guard.service"

    @property
    def keeper_path_bin(self) -> Path:
        return Path("/usr/local/bin/opencode-unlimited-keeper")

    @property
    def openhop_exe_candidates(self):
        assert self.local_appdata is not None
        return [
            self.local_appdata / "sethop" / "openhop.exe",
            self.local_appdata / "openhop-setup" / "openhop.exe",
        ]

    @property
    def openhop_exe(self) -> Optional[Path]:
        for p in self.openhop_exe_candidates:
            if p.exists():
                return p
        return None
