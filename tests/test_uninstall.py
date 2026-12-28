from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import __version__, core  # noqa: E402
from sethop.install import install_files  # noqa: E402
from sethop.manifest import (  # noqa: E402
    load_manifest,
    record_backup,
    record_extra_dir,
    record_sudoers,
    save_manifest,
    set_manifest_files,
)
from sethop.uninstall import uninstall  # noqa: E402
from tests.support import (  # noqa: E402
    MockRunner,
    SafePrivilegedRunner,
    make_paths,
    sha256_bytes,
    write_release,
)


def _quiet(fn, *args, **kwargs):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = fn(*args, **kwargs)
    return result, out.getvalue(), err.getvalue()


def _write_exec(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)


def _fake_bin_dir(root: Path) -> Path:
    bindir = root / "fakebin"
    bindir.mkdir(parents=True, exist_ok=True)
    for name in ("systemctl", "iptables", "ip6tables", "warp-cli"):
        _write_exec(bindir / name, b"#!/bin/sh\nexit 0\n")
    return bindir


def _make_env(paths, root: Path) -> dict:
    bindir = _fake_bin_dir(root)
    env = {"PATH": str(bindir), "HOME": str(paths.home)}
    if paths.xdg_state_home is not None:
        env["XDG_STATE_HOME"] = str(paths.xdg_state_home)
    if paths.platform == "windows":
        env["LOCALAPPDATA"] = str(paths.local_appdata)
        env["USERPROFILE"] = str(paths.home)
    return env


def _snapshot(root: Path) -> dict:
    snap = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            snap[rel] = ("link", os.readlink(path))
        elif path.is_file():
            snap[rel] = ("file", path.read_bytes())
        elif path.is_dir():
            snap[rel] = ("dir",)
    return snap


def _write_lane_install(paths) -> None:
    _write_exec(paths.real_opencode, b"#!/bin/sh\necho real-opencode\n")
    _write_exec(paths.zen_lane_script, b"#!/usr/bin/env bash\necho lane\n")
    original = b"#!/bin/sh\necho original-opencode\n"
    _write_exec(
        paths.opencode_shim,
        (
            "#!/usr/bin/env bash\n"
            f'export OUC_REAL_BIN="{paths.real_opencode}"\n'
            f'exec bash "{paths.zen_lane_script}" "$@"\n'
        ).encode(),
    )
    _write_exec(paths.opencode_backup, original)


def make_installed(root: Path, platform: str = "linux"):
    paths = make_paths(root, platform)
    source = root / "source"
    write_release(source, version=__version__)
    install_files(source, paths)

    if platform != "windows":
        _write_lane_install(paths)
        guard_dir = paths.openhop_data_dir / "guard"
        guard_dir.mkdir(parents=True, exist_ok=True)
        (guard_dir / "guardlib.py").write_text("# guard lib\n", encoding="utf-8")
        (guard_dir / "state.json").write_text('{"burnt": []}\n', encoding="utf-8")
        (guard_dir / "guard.log").write_text("guard log\n", encoding="utf-8")
        legacy_tool = paths.bin_dir / "opencode-unlimited-hop"
        _write_exec(legacy_tool, b"#!/bin/sh\nexit 0\n")
        (paths.bin_dir / "opencode-unlimited-doctor").write_text(
            "#!/bin/sh\n", encoding="utf-8"
        )
        paths.dashboard_state_file.parent.mkdir(parents=True, exist_ok=True)
        paths.dashboard_state_file.write_text('{"last": 1}\n', encoding="utf-8")
        extra = paths.share_dir / "openhop-e796fe9"
        extra.mkdir(parents=True, exist_ok=True)
        (extra / "install.sh").write_text("#!/bin/sh\necho upstream\n", encoding="utf-8")
        pycache = paths.package_dir / "__pycache__"
        pycache.mkdir(parents=True, exist_ok=True)
        (pycache / "mod.cpython-312.pyc").write_bytes(b"\x00\x01")

        rule = core.sudoers_contents(
            "tester",
            "/usr/bin/systemctl",
            "/usr/bin/warp-cli",
            "/usr/sbin/iptables",
            "/usr/sbin/ip6tables",
            __version__,
        )
        paths.sudoers_file.parent.mkdir(parents=True, exist_ok=True)
        paths.sudoers_file.write_text(rule, encoding="utf-8")

        manifest = load_manifest(paths)
        record_backup(manifest, paths.opencode_shim, paths.opencode_backup)
        record_extra_dir(manifest, extra)
        record_sudoers(manifest, paths.sudoers_file, rule)
        save_manifest(paths, manifest)

    return paths


class UninstallTests(unittest.TestCase):
    def test_dry_run_makes_no_changes_and_runs_no_commands(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            before = _snapshot(root)

            rc, out, err = _quiet(
                uninstall,
                paths,
                dry_run=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Dry run complete", out)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])

    def test_full_uninstall_restores_opencode_and_removes_managed_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            original = paths.opencode_backup.read_bytes()

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Uninstall complete", out)

            # opencode entry point restored to the verified backup bytes.
            self.assertEqual(paths.opencode_shim.read_bytes(), original)
            self.assertFalse(core.is_lane_shim(paths.opencode_shim))
            self.assertFalse(paths.opencode_backup.exists())
            self.assertFalse(paths.opencode_shim.is_symlink())

            # Managed files, sudoers, dashboard state, upstream payload, extras.
            self.assertFalse(paths.sudoers_file.exists())
            self.assertFalse(paths.dashboard_py.exists())
            self.assertFalse(paths.cli_launcher.exists())
            self.assertFalse(paths.dashboard_launcher.exists())
            self.assertFalse(paths.package_dir.exists())
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())
            self.assertFalse(paths.dashboard_state_dir.exists())
            self.assertFalse(paths.openhop_data_dir.exists())
            self.assertFalse((paths.share_dir / "openhop-e796fe9").exists())
            self.assertFalse((paths.bin_dir / "opencode-unlimited-hop").exists())
            self.assertFalse((paths.bin_dir / "opencode-unlimited-doctor").exists())

            # Mocked service commands ran (and only through the injected runners).
            flattened = [" ".join(call) for call in runner.calls + priv.calls]
            self.assertTrue(
                any("opencode-unlimited-guard.service" in c for c in flattened),
                flattened,
            )
            self.assertTrue(
                any("opencode-unlimited-keeper.service" in c for c in flattened),
                flattened,
            )

    def test_tampered_backup_aborts_in_dry_run_and_real_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            paths.opencode_backup.write_bytes(b"#!/bin/sh\necho TAMPERED\n")
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            before = _snapshot(root)
            shim_before = paths.opencode_shim.read_bytes()

            rc, out, err = _quiet(
                uninstall,
                paths,
                dry_run=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 1, out + err)
            self.assertIn("Refusing to restore", out + err)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 1, out + err)
            self.assertIn("Refusing to restore", out + err)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])
            self.assertEqual(paths.opencode_shim.read_bytes(), shim_before)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))
            self.assertEqual(paths.opencode_backup.read_bytes(), b"#!/bin/sh\necho TAMPERED\n")
            self.assertTrue(paths.manifest_file.exists())
            self.assertTrue(paths.sudoers_file.exists())

    def test_keep_config_preserves_state_and_backups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            original = paths.opencode_backup.read_bytes()
            guard_state = (paths.openhop_data_dir / "guard" / "state.json").read_bytes()
            guard_log = (paths.openhop_data_dir / "guard" / "guard.log").read_bytes()
            dash_state = paths.dashboard_state_file.read_bytes()

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                keep_config=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Keeping user configuration/state", out)

            self.assertEqual(paths.opencode_shim.read_bytes(), original)
            self.assertFalse(paths.sudoers_file.exists())
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

            # Config/state and backups survive --keep-config.
            self.assertTrue(paths.opencode_backup.exists())
            self.assertEqual(paths.opencode_backup.read_bytes(), original)
            self.assertTrue((paths.openhop_data_dir / "guard" / "state.json").exists())
            self.assertEqual(
                (paths.openhop_data_dir / "guard" / "state.json").read_bytes(),
                guard_state,
            )
            self.assertEqual(
                (paths.openhop_data_dir / "guard" / "guard.log").read_bytes(),
                guard_log,
            )
            self.assertFalse((paths.openhop_data_dir / "guard" / "guardlib.py").exists())
            self.assertFalse((paths.openhop_data_dir / "scripts").exists())
            self.assertTrue(paths.dashboard_state_dir.exists())
            self.assertEqual(paths.dashboard_state_file.read_bytes(), dash_state)

    def test_purge_removes_everything_including_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            legacy = paths.legacy_setup_dir
            legacy.mkdir(parents=True, exist_ok=True)
            (legacy / "old.txt").write_text("old", encoding="utf-8")
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            original = paths.opencode_backup.read_bytes()

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                purge=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Purging all sethop/openhop data", out)
            self.assertEqual(paths.opencode_shim.read_bytes(), original)
            self.assertFalse(paths.openhop_data_dir.exists())
            self.assertFalse(paths.dashboard_state_dir.exists())
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())
            self.assertFalse(paths.legacy_setup_dir.exists())
            self.assertFalse(paths.sudoers_file.exists())

    def test_keep_config_and_purge_are_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            before = _snapshot(root)
            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                keep_config=True,
                purge=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 1)
            self.assertIn("mutually exclusive", out + err)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])

    def test_non_interactive_without_yes_refuses_and_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            before = _snapshot(root)

            with mock.patch("sys.stdin", io.StringIO("")):
                rc, out, err = _quiet(
                    uninstall,
                    paths,
                    runner=runner,
                    priv_runner=priv,
                    env=env,
                )
            self.assertEqual(rc, 1)
            self.assertIn("Refusing to uninstall", out + err)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])

    def test_interactive_prompt_can_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            before = _snapshot(root)

            class FakeTTY(io.StringIO):
                def isatty(self) -> bool:
                    return True

            with mock.patch("sys.stdin", FakeTTY()), mock.patch(
                "builtins.input", return_value="n"
            ):
                rc, out, err = _quiet(
                    uninstall,
                    paths,
                    runner=runner,
                    priv_runner=priv,
                    env=env,
                )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Cancelled", out)
            self.assertEqual(_snapshot(root), before)
            self.assertEqual(runner.calls, [])
            self.assertEqual(priv.calls, [])

    def test_discovery_fallback_without_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            paths.manifest_file.unlink()
            notes = paths.share_dir / "user-notes.txt"
            notes.write_text("keep this\n", encoding="utf-8")
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            original = paths.opencode_backup.read_bytes()

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("discovery fallback", out)
            self.assertEqual(paths.opencode_shim.read_bytes(), original)
            self.assertFalse(paths.dashboard_py.exists())
            self.assertFalse(paths.installed_release_file.exists())
            self.assertFalse(paths.toggle_script.exists())
            self.assertFalse(paths.uninstall_script.exists())
            self.assertFalse(paths.cli_launcher.exists())
            self.assertFalse(paths.dashboard_launcher.exists())
            self.assertFalse(paths.package_dir.exists())
            self.assertFalse(paths.dashboard_state_dir.exists())
            self.assertFalse(paths.openhop_data_dir.exists())
            self.assertFalse((paths.share_dir / "openhop-e796fe9").exists())
            self.assertFalse(paths.sudoers_file.exists())
            # An unrelated user file in the share dir is left alone.
            self.assertTrue(notes.exists())
            self.assertEqual(notes.read_text(encoding="utf-8"), "keep this\n")

    def test_foreign_sudoers_is_left_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root)
            foreign = b"alice ALL=(ALL) NOPASSWD: /bin/ls\n"
            paths.sudoers_file.write_bytes(foreign)
            env = _make_env(paths, root)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("untouched", out)
            self.assertTrue(paths.sudoers_file.exists())
            self.assertEqual(paths.sudoers_file.read_bytes(), foreign)

    def test_sudoers_removed_when_manifest_hash_matches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            content = b"alice ALL=(ALL) ALL\n"
            paths.sudoers_file.parent.mkdir(parents=True, exist_ok=True)
            paths.sudoers_file.write_bytes(content)
            manifest = load_manifest(paths)
            manifest["sudoers"] = {
                "path": str(paths.sudoers_file),
                "sha256": sha256_bytes(content),
            }
            save_manifest(paths, manifest)

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=MockRunner(),
                priv_runner=SafePrivilegedRunner(root),
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(paths.sudoers_file.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_sudoers_removed_by_legacy_marker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            legacy_rule = (
                b"tester ALL=(root) NOPASSWD: /usr/bin/systemctl stop "
                b"opencode-unlimited-keeper\n"
            )
            paths.sudoers_file.parent.mkdir(parents=True, exist_ok=True)
            paths.sudoers_file.write_bytes(legacy_rule)

            rc, out, err = _quiet(
                uninstall,
                paths,
                yes=True,
                runner=MockRunner(),
                priv_runner=SafePrivilegedRunner(root),
                env=env,
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(paths.sudoers_file.exists())

    def test_windows_uninstall_removes_shortcut_and_share_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_installed(root, platform="windows")
            openhop_exe = paths.openhop_exe_candidates[0]
            openhop_exe.parent.mkdir(parents=True, exist_ok=True)
            openhop_exe.write_bytes(b"MZ-fake-openhop")
            shortcut = paths.home / "Desktop" / "openhop.lnk"
            shortcut.parent.mkdir(parents=True, exist_ok=True)
            shortcut.write_bytes(b"shortcut")

            manifest = load_manifest(paths)
            entries = list(manifest["files"])
            entries.extend(
                [
                    {
                        "path": str(openhop_exe),
                        "sha256": sha256_bytes(openhop_exe.read_bytes()),
                        "kind": "upstream-exe",
                    },
                    {
                        "path": str(shortcut),
                        "sha256": sha256_bytes(shortcut.read_bytes()),
                        "kind": "shortcut",
                    },
                ]
            )
            set_manifest_files(manifest, entries)
            save_manifest(paths, manifest)

            env = _make_env(paths, root)
            runner = MockRunner()
            priv = MockRunner()
            with mock.patch(
                "sethop.uninstall._remove_windows_path_entry", return_value=None
            ):
                rc, out, err = _quiet(
                    uninstall,
                    paths,
                    yes=True,
                    runner=runner,
                    priv_runner=priv,
                    env=env,
                )
            self.assertEqual(rc, 0, out + err)
            self.assertIn("Uninstall complete", out)
            self.assertFalse(openhop_exe.exists())
            self.assertFalse(shortcut.exists())
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())
            self.assertTrue(
                any("taskkill" in " ".join(call) for call in runner.calls),
                runner.calls,
            )


if __name__ == "__main__":
    unittest.main()
