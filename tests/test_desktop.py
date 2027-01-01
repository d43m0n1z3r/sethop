"""Tests for OpenCode Desktop integration (Linux, macOS, Windows, CLI, slash commands)."""

from __future__ import annotations

import io
import json
import os
import plistlib
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from sethop.cli import cmd_desktop, cmd_toggle, main as cli_main, status_data
from sethop.collector import Collector
from sethop.config import load_config
from sethop.desktop import (
    COMMAND_MARKER,
    DESKTOP_MARKER,
    MANAGED_COMMANDS,
    detect_desktop,
    disable_desktop,
    enable_desktop,
    find_desktop_pids,
    install_opencode_commands,
    is_desktop_gui_binary,
    launch_desktop,
    remove_opencode_commands,
    restart_desktop,
)
from sethop.diagnostics import check_desktop, run_diagnostics
from sethop.logscan import LogScanner
from sethop.manifest import load_manifest, save_manifest
from sethop.paths import Paths
from sethop.router import find_real_opencode_binary
from sethop.uninstall import uninstall
from sethop.web_server import WebDashboardState


def _make_paths(tmp: Path, platform: str = "linux") -> Paths:
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    etc = tmp / "etc"
    etc.mkdir(parents=True, exist_ok=True)
    if platform == "windows":
        local = tmp / "LocalAppData"
        roaming = tmp / "AppData"
        local.mkdir(parents=True, exist_ok=True)
        roaming.mkdir(parents=True, exist_ok=True)
        return Paths.resolve(
            platform="windows",
            env={
                "USERPROFILE": str(home),
                "HOME": str(home),
                "LOCALAPPDATA": str(local),
                "APPDATA": str(roaming),
                "SETHOP_ETC_DIR": str(etc),
            },
            home=home,
            etc_dir=etc,
        )
    return Paths.resolve(
        platform=platform,
        env={
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "XDG_STATE_HOME": str(home / ".local" / "state"),
            "SETHOP_ETC_DIR": str(etc),
        },
        home=home,
        etc_dir=etc,
    )


class TestDesktopIsolation(unittest.TestCase):
    def test_isolated_paths_do_not_leak_host_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="linux")
            info = detect_desktop(paths, check_running=False)
            self.assertFalse(info.installed)
            self.assertIsNone(info.binary_path)
            self.assertFalse(info.wrapped)


class TestDesktopLinux(unittest.TestCase):
    def _setup_linux_desktop(self, tmp: Path):
        paths = _make_paths(tmp, platform="linux")
        sys_apps = tmp / "sys_apps"
        sys_apps.mkdir(parents=True)
        fake_bin = tmp / "fake_opencode_desktop"
        fake_bin.write_text("#!/bin/sh\necho desktop\n", encoding="utf-8")
        os.chmod(fake_bin, 0o755)
        entry_text = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=OpenCode\n"
            f"Exec={fake_bin} %u\n"
            "Icon=opencode\n"
            "StartupWMClass=ai.opencode.desktop\n"
            "Categories=Development;\n"
            "Terminal=false\n"
            "MimeType=x-scheme-handler/opencode;\n"
        )
        (sys_apps / "ai.opencode.desktop.desktop").write_text(entry_text, encoding="utf-8")
        return paths, sys_apps, fake_bin

    def test_detect_enable_disable_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, fake_bin = self._setup_linux_desktop(Path(td))
            info = detect_desktop(paths, system_apps_dirs=[sys_apps])
            self.assertTrue(info.installed)
            self.assertEqual(info.binary_path, str(fake_bin))
            self.assertFalse(info.wrapped)

            manifest = load_manifest(paths)
            ok, msg = enable_desktop(
                paths,
                manifest,
                proxy_url="http://127.0.0.1:40000",
                install_commands=True,
                system_apps_dirs=[sys_apps],
                runner=lambda argv, **kw: (0, "", "", None),
            )
            self.assertTrue(ok, msg)
            save_manifest(paths, manifest)

            launcher = paths.desktop_launcher
            self.assertTrue(launcher.is_file())
            launcher_txt = launcher.read_text(encoding="utf-8")
            self.assertIn(DESKTOP_MARKER, launcher_txt)
            self.assertIn("NO_PROXY=", launcher_txt)
            self.assertIn("127.0.0.1,localhost,::1", launcher_txt)
            self.assertIn("HTTP_PROXY=", launcher_txt)
            self.assertIn("HTTPS_PROXY=", launcher_txt)
            self.assertIn(str(paths.proxy_env_file), launcher_txt)

            override = paths.xdg_applications_dir / "ai.opencode.desktop.desktop"
            self.assertTrue(override.is_file())
            ov_txt = override.read_text(encoding="utf-8")
            self.assertIn(f"# Managed by {DESKTOP_MARKER}", ov_txt)
            self.assertIn(f"Exec={launcher} %u", ov_txt)
            self.assertIn("Icon=opencode", ov_txt)
            self.assertIn("StartupWMClass=ai.opencode.desktop", ov_txt)
            self.assertIn("MimeType=x-scheme-handler/opencode;", ov_txt)

            info2 = detect_desktop(paths, system_apps_dirs=[sys_apps])
            self.assertTrue(info2.wrapped)
            self.assertEqual(info2.wrap_kind, "xdg")
            self.assertTrue(info2.commands_installed)

            ok_d, msg_d = disable_desktop(
                paths,
                manifest,
                keep_commands=False,
                runner=lambda argv, **kw: (0, "", "", None),
            )
            self.assertTrue(ok_d, msg_d)
            self.assertFalse(launcher.exists())
            self.assertFalse(override.exists())
            self.assertFalse(detect_desktop(paths, system_apps_dirs=[sys_apps]).commands_installed)

    def test_backs_up_and_restores_user_desktop_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, fake_bin = self._setup_linux_desktop(Path(td))
            paths.xdg_applications_dir.mkdir(parents=True, exist_ok=True)
            user_entry = paths.xdg_applications_dir / "ai.opencode.desktop.desktop"
            orig_content = f"[Desktop Entry]\nName=Custom OpenCode\nExec={fake_bin} --custom %u\nIcon=custom\n"
            user_entry.write_text(orig_content, encoding="utf-8")

            manifest = load_manifest(paths)
            ok, _ = enable_desktop(
                paths,
                manifest,
                proxy_url="http://127.0.0.1:41987",
                system_apps_dirs=[sys_apps],
                runner=lambda argv, **kw: (0, "", "", None),
            )
            self.assertTrue(ok)
            self.assertIn(DESKTOP_MARKER, user_entry.read_text(encoding="utf-8"))
            self.assertTrue((paths.desktop_backups_dir / "ai.opencode.desktop.desktop").is_file())

            ok_d, _ = disable_desktop(
                paths,
                manifest,
                keep_commands=True,
                runner=lambda argv, **kw: (0, "", "", None),
            )
            self.assertTrue(ok_d)
            self.assertEqual(user_entry.read_text(encoding="utf-8"), orig_content)

    def test_find_desktop_pids_excludes_cli_and_service(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="linux")
            fake_gui = str(Path(td) / "bin" / "opencode-desktop")
            ps_out = (
                f"101 {paths.real_opencode}\n"
                f"102 {paths.real_opencode} serve --service\n"
                f"103 {fake_gui} --arg\n"
                "104 /usr/bin/opencode-desktop\n"
            )
            pids = find_desktop_pids(
                paths,
                binary_path=fake_gui,
                runner=lambda argv, **kw: (0, ps_out, "", None),
            )
            self.assertEqual(pids, [103, 104])

    def test_launch_and_restart_routed_vs_direct(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, fake_bin = self._setup_linux_desktop(Path(td))
            enable_desktop(
                paths,
                proxy_url="http://127.0.0.1:40000",
                system_apps_dirs=[sys_apps],
                runner=lambda argv, **kw: (0, "", "", None),
            )
            spawned = []

            def fake_popen(argv, **kwargs):
                spawned.append((argv, kwargs.get("env", {})))
                return mock.MagicMock()

            ok_r, _ = launch_desktop(
                paths,
                routed=True,
                popen_fn=fake_popen,
                system_apps_dirs=[sys_apps],
            )
            self.assertTrue(ok_r)
            self.assertEqual(spawned[-1][0], [str(paths.desktop_launcher)])

            ok_d, _ = launch_desktop(
                paths,
                routed=False,
                env={"HTTP_PROXY": "http://127.0.0.1:40000", "HTTPS_PROXY": "http://127.0.0.1:40000"},
                popen_fn=fake_popen,
                system_apps_dirs=[sys_apps],
            )
            self.assertTrue(ok_d)
            self.assertEqual(spawned[-1][0], [str(fake_bin)])
            self.assertNotIn("HTTP_PROXY", spawned[-1][1])
            self.assertNotIn("HTTPS_PROXY", spawned[-1][1])

            ok_rs, msg_rs = restart_desktop(
                paths,
                routed=True,
                popen_fn=fake_popen,
                runner=lambda argv, **kw: (0, "", "", None),
                system_apps_dirs=[sys_apps],
            )
            self.assertTrue(ok_rs, msg_rs)

    def test_detects_flatpak_and_appimage(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="linux")
            appimage = paths.home / "Applications" / "OpenCode-1.0.AppImage"
            appimage.parent.mkdir(parents=True)
            appimage.write_text("#!/bin/sh\necho appimage\n", encoding="utf-8")
            os.chmod(appimage, 0o755)
            info_ai = detect_desktop(paths)
            self.assertTrue(info_ai.installed)
            self.assertEqual(info_ai.binary_path, str(appimage))

            fp_dir = paths.home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications"
            fp_dir.mkdir(parents=True)
            fp_entry = fp_dir / "ai.opencode.desktop.desktop"
            fp_entry.write_text(f"[Desktop Entry]\nName=OpenCode\nExec={appimage} %u\n", encoding="utf-8")
            info_fp = detect_desktop(paths)
            self.assertTrue(info_fp.installed)
            self.assertIn(str(fp_entry), info_fp.desktop_entries)


class TestDesktopMacOS(unittest.TestCase):
    def test_macos_app_bundle_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="macos")
            app = paths.home / "Applications" / "OpenCode.app"
            macos_dir = app / "Contents" / "MacOS"
            macos_dir.mkdir(parents=True)
            exe = macos_dir / "OpenCodeBin"
            exe.write_text("#!/bin/sh\necho mac\n", encoding="utf-8")
            os.chmod(exe, 0o755)
            with (app / "Contents" / "Info.plist").open("wb") as fh:
                plistlib.dump({"CFBundleExecutable": "OpenCodeBin"}, fh)

            info = detect_desktop(paths)
            self.assertTrue(info.installed)
            self.assertEqual(info.binary_path, str(exe))

            ok, msg = enable_desktop(paths, proxy_url="http://127.0.0.1:40000")
            self.assertTrue(ok, msg)
            self.assertTrue(paths.desktop_launcher.is_file())
            self.assertTrue((paths.macos_launcher_app / "Contents" / "Info.plist").is_file())
            inner = paths.macos_launcher_app / "Contents" / "MacOS" / "sethop-desktop-launcher"
            self.assertTrue(inner.is_file())

            info2 = detect_desktop(paths)
            self.assertTrue(info2.wrapped)
            self.assertEqual(info2.wrap_kind, "app_bundle")

            ok_d, _ = disable_desktop(paths, keep_commands=False)
            self.assertTrue(ok_d)
            self.assertFalse(paths.macos_launcher_app.exists())
            self.assertFalse(paths.desktop_launcher.exists())

    def test_macos_copies_icon_into_launcher_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="macos")
            app = paths.home / "Applications" / "OpenCode.app"
            macos_dir = app / "Contents" / "MacOS"
            res_dir = app / "Contents" / "Resources"
            macos_dir.mkdir(parents=True)
            res_dir.mkdir(parents=True)
            exe = macos_dir / "OpenCodeBin"
            exe.write_text("#!/bin/sh\necho mac\n", encoding="utf-8")
            os.chmod(exe, 0o755)
            (res_dir / "icon.icns").write_bytes(b"icnsdata")
            with (app / "Contents" / "Info.plist").open("wb") as fh:
                plistlib.dump({"CFBundleExecutable": "OpenCodeBin", "CFBundleIconFile": "icon"}, fh)

            ok, msg = enable_desktop(paths, proxy_url="http://127.0.0.1:40000")
            self.assertTrue(ok, msg)
            copied_icon = paths.macos_launcher_app / "Contents" / "Resources" / "icon.icns"
            self.assertTrue(copied_icon.is_file())
            self.assertEqual(copied_icon.read_bytes(), b"icnsdata")
            plist_txt = (paths.macos_launcher_app / "Contents" / "Info.plist").read_text(encoding="utf-8")
            self.assertIn("<key>CFBundleIconFile</key>", plist_txt)
            self.assertIn("<string>icon.icns</string>", plist_txt)


class TestDesktopWindows(unittest.TestCase):
    def test_windows_cmd_and_vbs_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="windows")
            assert paths.local_appdata is not None
            exe = paths.local_appdata / "Programs" / "OpenCode" / "OpenCode.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")

            info = detect_desktop(paths)
            self.assertTrue(info.installed)
            self.assertEqual(info.binary_path, str(exe))

            ok, msg = enable_desktop(
                paths,
                proxy_url="http://127.0.0.1:40000",
                runner=lambda argv, **kw: (0, "", "", None),
            )
            self.assertTrue(ok, msg)
            self.assertTrue(paths.desktop_launcher.is_file())
            self.assertTrue(paths.desktop_vbs_launcher.is_file())
            cmd_txt = paths.desktop_launcher.read_text(encoding="utf-8")
            self.assertIn("NO_PROXY", cmd_txt)
            self.assertIn(str(exe), cmd_txt)
            self.assertIn("SETHOP_PROXY_URL:'=", cmd_txt)

            # proxy.env on Windows must be unquoted for cmd.exe parsing.
            proxy_env_txt = paths.proxy_env_file.read_text(encoding="utf-8")
            self.assertIn("SETHOP_PROXY_URL=http://127.0.0.1:40000", proxy_env_txt)
            self.assertNotIn("'http://127.0.0.1:40000'", proxy_env_txt)

            # VBS forwards arguments windowlessly.
            vbs_txt = paths.desktop_vbs_launcher.read_text(encoding="utf-8")
            self.assertIn("WScript.Arguments", vbs_txt)

            info2 = detect_desktop(paths)
            self.assertTrue(info2.wrapped)
            self.assertEqual(info2.wrap_kind, "windows_cmd")

            ok_d, _ = disable_desktop(paths, keep_commands=False, runner=lambda argv, **kw: (0, "", "", None))
            self.assertTrue(ok_d)
            self.assertFalse(paths.desktop_launcher.exists())
            self.assertFalse(paths.desktop_vbs_launcher.exists())


class TestManagedCommands(unittest.TestCase):
    def test_install_and_remove_preserves_user_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="linux")
            cmd_dir = paths.opencode_commands_dir
            cmd_dir.mkdir(parents=True)
            user_cmd = cmd_dir / "my-custom.md"
            user_cmd.write_text("---\ndescription: user\n---\ncustom body\n", encoding="utf-8")
            # Also simulate user overriding a managed name without marker.
            user_override = cmd_dir / "sethop.md"
            user_override.write_text("user owns this\n", encoding="utf-8")

            count, _ = install_opencode_commands(paths)
            self.assertEqual(count, len(MANAGED_COMMANDS) - 1)
            self.assertEqual(user_override.read_text(encoding="utf-8"), "user owns this\n")
            self.assertIn(COMMAND_MARKER, (cmd_dir / "sethop-hop.md").read_text(encoding="utf-8"))

            removed, _ = remove_opencode_commands(paths)
            self.assertEqual(removed, len(MANAGED_COMMANDS) - 1)
            self.assertTrue(user_cmd.is_file())
            self.assertTrue(user_override.is_file())
            self.assertFalse((cmd_dir / "sethop-hop.md").exists())


class TestRouterAndLogscan(unittest.TestCase):
    def test_find_real_opencode_binary_skips_linux_gui(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            paths = _make_paths(tmp, platform="linux")
            gui_bin = tmp / "gui_opencode"
            gui_bin.write_text("#!/bin/sh\necho gui\n", encoding="utf-8")
            os.chmod(gui_bin, 0o755)
            paths.xdg_applications_dir.mkdir(parents=True, exist_ok=True)
            (paths.xdg_applications_dir / "ai.opencode.desktop.desktop").write_text(
                f"[Desktop Entry]\nExec={gui_bin} %u\n", encoding="utf-8"
            )
            self.assertTrue(is_desktop_gui_binary(str(gui_bin), paths))

            cli_bin = paths.real_opencode
            cli_bin.parent.mkdir(parents=True, exist_ok=True)
            cli_bin.write_text("#!/bin/sh\necho cli\n", encoding="utf-8")
            os.chmod(cli_bin, 0o755)
            found = find_real_opencode_binary(paths, env={"PATH": str(tmp)})
            self.assertEqual(found, str(cli_bin))

    def test_logscanner_multiple_dirs_picks_newest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            d1 = tmp / "d1"
            d2 = tmp / "d2"
            d1.mkdir()
            d2.mkdir()
            old_log = d1 / "opencode.log"
            new_log = d2 / "opencode.log"
            old_log.write_text("old line\n", encoding="utf-8")
            new_log.write_text("new line\n", encoding="utf-8")
            now = time.time()
            os.utime(old_log, (now - 60, now - 60))
            os.utime(new_log, (now, now))

            scanner = LogScanner(seed_bytes=0)
            res = scanner.scan([d1, d2])
            self.assertEqual(res.log_file, new_log)


class TestCLIToggleUninstallDiagWeb(unittest.TestCase):
    def _setup(self, tmp: Path):
        paths = _make_paths(tmp, platform="linux")
        sys_apps = tmp / "sys_apps"
        sys_apps.mkdir()
        fake_bin = tmp / "opencode-desktop"
        fake_bin.write_text("#!/bin/sh\necho desktop\n", encoding="utf-8")
        os.chmod(fake_bin, 0o755)
        (sys_apps / "ai.opencode.desktop.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName=OpenCode\nExec={fake_bin} %u\n",
            encoding="utf-8",
        )
        return paths, sys_apps, fake_bin

    def test_cli_desktop_subcommands_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, _ = self._setup(Path(td))
            env = {"SETHOP_DESKTOP_SYSTEM_APPS": str(sys_apps)}

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cmd_desktop(paths, "status", as_json=True, env=env, runner=lambda *a, **k: (0, "", "", None))
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertTrue(data["installed"])
            self.assertFalse(data["wrapped"])

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cmd_desktop(paths, "enable", as_json=True, env=env, runner=lambda *a, **k: (0, "", "", None))
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(buf2.getvalue())["ok"])

            with mock.patch.dict(os.environ, env):
                sdata = status_data(paths)
            self.assertIn("desktop", sdata)
            self.assertTrue(sdata["desktop"]["wrapped"])

            buf3 = io.StringIO()
            with redirect_stdout(buf3):
                rc3 = cmd_desktop(paths, "disable", remove_commands=True, as_json=True, env=env, runner=lambda *a, **k: (0, "", "", None))
            self.assertEqual(rc3, 0)
            self.assertTrue(json.loads(buf3.getvalue())["ok"])

    def test_diagnostics_check_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, _ = self._setup(Path(td))
            env = {"SETHOP_DESKTOP_SYSTEM_APPS": str(sys_apps)}
            res_warn = check_desktop(paths, mode="unlimited", env=env)
            self.assertEqual(res_warn.status, "warn")

            enable_desktop(paths, system_apps_dirs=[sys_apps], runner=lambda *a, **k: (0, "", "", None))
            res_ok = check_desktop(paths, mode="unlimited", env=env)
            self.assertEqual(res_ok.status, "ok")

            report = run_diagnostics(
                paths,
                include_endpoints=False,
                env=env,
                mode="unlimited",
                runner=lambda *a, **k: (0, "", "", None),
                fetcher=lambda *a, **k: ("ip=1.2.3.4\nwarp=on\n", 10),
                tls_prober=lambda *a, **k: {"ok": True, "latency_ms": 10},
            )
            names = [c["name"] for c in report["checks"]]
            self.assertIn("desktop", names)

    def test_uninstall_removes_desktop_wrapper_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, _ = self._setup(Path(td))
            enable_desktop(
                paths,
                proxy_url="http://127.0.0.1:40000",
                install_commands=True,
                system_apps_dirs=[sys_apps],
                runner=lambda *a, **k: (0, "", "", None),
            )
            self.assertTrue(paths.desktop_launcher.is_file())
            self.assertTrue((paths.opencode_commands_dir / "sethop.md").is_file())

            rc = uninstall(
                paths,
                dry_run=False,
                yes=True,
                keep_config=False,
                purge=False,
                runner=lambda *a, **k: (0, "", "", None),
                priv_runner=lambda *a, **k: (0, "", "", None),
            )
            self.assertEqual(rc, 0)
            self.assertFalse(paths.desktop_launcher.exists())
            self.assertFalse((paths.opencode_commands_dir / "sethop.md").exists())

    def test_toggle_rootless_syncs_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, _ = self._setup(Path(td))
            paths.config_dir.mkdir(parents=True, exist_ok=True)
            paths.config_file.write_text('[router]\nrootless = true\nbackend = "proxy"\nproxy_url = "http://127.0.0.1:8080"\n', encoding="utf-8")
            env = {
                "HOME": str(paths.home),
                "XDG_CONFIG_HOME": str(paths.home / ".config"),
                "XDG_DATA_HOME": str(paths.home / ".local" / "share"),
                "XDG_STATE_HOME": str(paths.home / ".local" / "state"),
                "SETHOP_ETC_DIR": str(paths.etc_dir),
                "SETHOP_DESKTOP_SYSTEM_APPS": str(sys_apps),
            }
            rc = cmd_toggle(paths, "unlimited", runner=lambda *a, **k: (0, "", "", None), env=env)
            self.assertEqual(rc, 0)
            self.assertTrue(paths.desktop_launcher.is_file())

            rc2 = cmd_toggle(paths, "account", runner=lambda *a, **k: (0, "", "", None), env=env)
            self.assertEqual(rc2, 0)
            self.assertFalse(paths.desktop_launcher.exists())
            # keep_commands=True on toggle account
            self.assertTrue((paths.opencode_commands_dir / "sethop.md").is_file())

    def test_web_action_desktop_enable_and_disable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths, sys_apps, _ = self._setup(Path(td))
            env = {
                "HOME": str(paths.home),
                "XDG_CONFIG_HOME": str(paths.home / ".config"),
                "XDG_DATA_HOME": str(paths.home / ".local" / "share"),
                "XDG_STATE_HOME": str(paths.home / ".local" / "state"),
                "SETHOP_ETC_DIR": str(paths.etc_dir),
                "SETHOP_DESKTOP_SYSTEM_APPS": str(sys_apps),
            }
            cfg = load_config(paths=paths, env=env)
            with Collector(paths=paths, config=cfg, env=env, acquire_lock=False, runner=lambda *a, **k: (0, "", "", None)) as col:
                state = WebDashboardState(col, config=cfg, token="test-token-1234567890")
                with mock.patch.dict(os.environ, env):
                    ok, _ = state.trigger_action("desktop_enable")
                    self.assertTrue(ok)
                    deadline = time.monotonic() + 3.0
                    while state.busy_action and time.monotonic() < deadline:
                        time.sleep(0.05)
                self.assertTrue(paths.desktop_launcher.is_file())
                state.close()

    def test_cli_parser_accepts_desktop_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = _make_paths(Path(td), platform="linux")
            buf = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {
                    "HOME": str(paths.home),
                    "XDG_CONFIG_HOME": str(paths.home / ".config"),
                    "XDG_DATA_HOME": str(paths.home / ".local" / "share"),
                    "XDG_STATE_HOME": str(paths.home / ".local" / "state"),
                    "SETHOP_ETC_DIR": str(paths.etc_dir),
                },
            ):
                with redirect_stdout(buf):
                    rc = cli_main(["desktop", "status", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertIn("installed", payload)


if __name__ == "__main__":
    unittest.main()
