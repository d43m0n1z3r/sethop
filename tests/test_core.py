from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import core  # noqa: E402
from sethop.manifest import empty_manifest, load_manifest, save_manifest  # noqa: E402
from sethop.util import sha256_bytes  # noqa: E402
from tests.support import MockRunner, make_paths  # noqa: E402


def _write_exe(path: Path, content: bytes = b"#!/bin/sh\necho real\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    path.chmod(0o755)


class CoreShimTests(unittest.TestCase):
    def test_detect_mode_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            self.assertEqual(core.detect_mode(paths)[0], "uninstalled")
            _write_exe(paths.real_opencode)
            self.assertEqual(core.detect_mode(paths)[0], "account")

            _write_exe(paths.opencode_shim)
            self.assertEqual(core.detect_mode(paths)[0], "account")

            paths.opencode_shim.unlink()
            os.symlink(paths.real_opencode, paths.opencode_shim)
            self.assertEqual(core.detect_mode(paths)[0], "account")

            paths.opencode_shim.unlink()
            _write_exe(
                paths.opencode_shim,
                (
                    "#!/usr/bin/env bash\n"
                    f"exec bash {paths.zen_lane_script} \"$@\"\n"
                ).encode(),
            )
            self.assertEqual(core.detect_mode(paths)[0], "unlimited")

    def test_shim_backs_up_original_and_restores_verified(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            _write_exe(paths.real_opencode, b"#!/bin/sh\necho real\n")
            _write_exe(paths.zen_lane_script, b"#!/bin/bash\nexit 0\n")
            # Existing user opencode entry point (a real file)
            _write_exe(paths.opencode_shim, b"#!/bin/sh\necho original\n")
            manifest = empty_manifest(paths)

            ok_install, msg = core.ensure_lane_shim(paths, manifest)
            self.assertTrue(ok_install, msg)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))
            self.assertTrue(paths.opencode_backup.is_file())
            self.assertEqual(
                paths.opencode_backup.read_bytes(), b"#!/bin/sh\necho original\n"
            )
            recorded = manifest["backups"][0]
            self.assertEqual(recorded["backup"], str(paths.opencode_backup))
            self.assertEqual(
                recorded["sha256"], sha256_bytes(b"#!/bin/sh\necho original\n")
            )
            # A second ensure is a no-op and must not rewrite the backup hash.
            before = paths.opencode_backup.read_bytes()
            ok_again, _ = core.ensure_lane_shim(paths, manifest)
            self.assertTrue(ok_again)
            self.assertEqual(paths.opencode_backup.read_bytes(), before)

            # Dry-run restore does not mutate the shim.
            ok_dry, msg_dry = core.restore_opencode(paths, manifest, dry_run=True)
            self.assertTrue(ok_dry)
            self.assertIn("Would restore", msg_dry)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))

            ok_restore, msg = core.restore_opencode(paths, manifest)
            self.assertTrue(ok_restore, msg)
            self.assertEqual(
                paths.opencode_shim.read_bytes(), b"#!/bin/sh\necho original\n"
            )
            self.assertFalse(core.is_lane_shim(paths.opencode_shim))

    def test_tampered_backup_is_refused_and_hash_not_laundered(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            _write_exe(paths.real_opencode)
            _write_exe(paths.zen_lane_script, b"#!/bin/bash\nexit 0\n")
            _write_exe(paths.opencode_shim, b"original-binary")
            manifest = empty_manifest(paths)
            core.ensure_lane_shim(paths, manifest)
            original_hash = manifest["backups"][0]["sha256"]

            paths.opencode_backup.write_bytes(b"tampered-binary")
            ok_restore, msg = core.restore_opencode(paths, manifest)
            self.assertFalse(ok_restore)
            self.assertIn("Refusing to restore", msg)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))

            # Toggling unlimited again after restoring the shim file must not
            # replace the recorded original hash with the tampered backup's.
            _write_exe(paths.opencode_shim, b"restored-binary")
            core.ensure_lane_shim(paths, manifest)
            self.assertEqual(manifest["backups"][0]["sha256"], original_hash)
            self.assertEqual(
                manifest["backups"][0]["backup"], str(paths.opencode_backup)
            )

    def test_restore_falls_back_to_candidate_and_verifies_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            _write_exe(paths.real_opencode)
            _write_exe(paths.zen_lane_script, b"#!/bin/bash\nexit 0\n")
            _write_exe(paths.opencode_shim, b"original-binary")
            manifest = empty_manifest(paths)
            core.ensure_lane_shim(paths, manifest)
            original_hash = manifest["backups"][0]["sha256"]

            # The recorded backup path disappears; the upstream fallback copy
            # at real-opencode has the same bytes and is accepted.
            paths.opencode_backup.unlink()
            fallback = paths.openhop_data_dir / "real-opencode"
            _write_exe(fallback, b"original-binary")
            # Recorded path missing and no manifest entry for fallback: the
            # original shim record still verifies the fallback bytes.
            ok_restore, msg = core.restore_opencode(paths, manifest)
            self.assertTrue(ok_restore, msg)
            self.assertEqual(paths.opencode_shim.read_bytes(), b"original-binary")

            # Tampering with the fallback is refused.
            _write_exe(
                paths.opencode_shim,
                (
                    "#!/usr/bin/env bash\n"
                    f'export OUC_REAL_BIN="{paths.real_opencode}"\n'
                    f'exec bash "{paths.zen_lane_script}" "$@"\n'
                ).encode(),
            )
            self.assertFalse(paths.opencode_backup.exists())
            _write_exe(fallback, b"tampered-fallback")
            ok_restore, msg = core.restore_opencode(paths, manifest)
            self.assertFalse(ok_restore)
            self.assertIn("Refusing to restore", msg)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))

            # If the manifest explicitly records the fallback path, its own
            # record is used when the stale entry's path is gone.
            fallback_bytes = b"another-original"
            _write_exe(fallback, fallback_bytes)
            manifest = empty_manifest(paths)
            manifest["backups"] = [
                {
                    "original": str(paths.opencode_shim),
                    "backup": str(paths.opencode_backup),
                    "sha256": original_hash,
                },
                {
                    "original": str(fallback),
                    "backup": str(fallback),
                    "sha256": sha256_bytes(fallback_bytes),
                },
            ]
            ok_restore, msg = core.restore_opencode(paths, manifest)
            self.assertTrue(ok_restore, msg)
            self.assertEqual(paths.opencode_shim.read_bytes(), fallback_bytes)

    def test_restore_without_backup_links_real_binary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            custom_real = Path(td) / "custom-opencode"
            _write_exe(custom_real, b"#!/bin/sh\necho custom\n")
            _write_exe(paths.zen_lane_script, b"#!/bin/bash\nexit 0\n")
            paths.opencode_shim.parent.mkdir(parents=True, exist_ok=True)
            paths.opencode_shim.write_text(
                "#!/usr/bin/env bash\n"
                f'export OUC_REAL_BIN="{custom_real}"\n'
                f'exec bash "{paths.zen_lane_script}" "$@"\n',
                encoding="utf-8",
            )
            paths.opencode_shim.chmod(0o755)

            ok_restore, msg = core.restore_opencode(paths)
            self.assertTrue(ok_restore, msg)
            self.assertTrue(paths.opencode_shim.is_symlink())
            self.assertEqual(paths.opencode_shim.resolve(), custom_real.resolve())

            # ensure_lane_shim on that symlink preserves the custom target.
            manifest = empty_manifest(paths)
            ok_install, msg = core.ensure_lane_shim(paths, manifest)
            self.assertTrue(ok_install, msg)
            self.assertTrue(core.is_lane_shim(paths.opencode_shim))
            self.assertIn(str(custom_real), paths.opencode_shim.read_text())

    def test_ensure_shim_dry_run_no_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            _write_exe(paths.real_opencode)
            _write_exe(paths.zen_lane_script, b"#!/bin/bash\nexit 0\n")
            ok_install, msg = core.ensure_lane_shim(paths, None, dry_run=True)
            self.assertTrue(ok_install)
            self.assertIn("Would install", msg)
            self.assertFalse(paths.opencode_shim.exists())


class SudoersTests(unittest.TestCase):
    def test_rule_is_an_exact_allowlist_without_wildcards(self) -> None:
        rule = core.build_sudoers_rule(
            "alice",
            "/usr/bin/systemctl",
            "/usr/bin/warp-cli",
            "/usr/sbin/iptables",
            "/usr/sbin/ip6tables",
        )
        self.assertTrue(rule.startswith("alice ALL=(root) NOPASSWD: "))
        self.assertNotIn("*", rule)
        commands = [part.strip() for part in rule.split("NOPASSWD:", 1)[1].split(",")]
        expected_subset = [
            "/usr/bin/systemctl stop opencode-unlimited-keeper",
            "/usr/bin/systemctl stop opencode-unlimited-keeper.service",
            "/usr/bin/systemctl start opencode-unlimited-keeper",
            "/usr/bin/systemctl start opencode-unlimited-keeper.service",
            "/usr/bin/systemctl restart opencode-unlimited-keeper",
            "/usr/bin/systemctl restart opencode-unlimited-keeper.service",
            "/usr/bin/warp-cli --accept-tos status",
            "/usr/bin/warp-cli --accept-tos settings",
            "/usr/bin/warp-cli --accept-tos connect",
            "/usr/bin/warp-cli --accept-tos disconnect",
            "/usr/bin/warp-cli --accept-tos mode proxy",
            "/usr/bin/warp-cli --accept-tos proxy port 40000",
            "/usr/bin/warp-cli --accept-tos registration new",
            "/usr/bin/warp-cli --accept-tos registration delete",
            "/usr/bin/warp-cli --accept-tos tunnel protocol set MASQUE",
            "/usr/bin/warp-cli --accept-tos tunnel endpoint reset",
            "/usr/bin/warp-cli --accept-tos tunnel rotate-keys",
            "/usr/bin/warp-cli status",
            "/usr/bin/warp-cli mode proxy",
            "/usr/bin/warp-cli disconnect",
            "/usr/sbin/iptables -nL OUC_LEAKGUARD",
            "/usr/sbin/ip6tables -nL OUC_LEAKGUARD",
        ]
        for cmd in expected_subset:
            self.assertIn(cmd, commands)
        # No bare wildcard warp-cli command.
        self.assertNotIn("/usr/bin/warp-cli", commands)
        self.assertEqual(len(commands), len(set(commands)))

    def test_contents_header_and_validation(self) -> None:
        text = core.sudoers_contents(
            "bob",
            "/usr/bin/systemctl",
            "/usr/bin/warp-cli",
            "/usr/sbin/iptables",
            "/usr/sbin/ip6tables",
            "9.9.9",
        )
        self.assertTrue(text.startswith("# Managed by sethop 9.9.9"))
        self.assertIn("\nbob ALL=(root) NOPASSWD: ", text)
        self.assertTrue(text.endswith("\n"))

    def _fake_bins(self, root: Path) -> Path:
        bindir = root / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        for name, body in {
            "visudo": "#!/bin/sh\nexit 0\n",
            "systemctl": "#!/bin/sh\nexit 0\n",
            "warp-cli": "#!/bin/sh\nexit 0\n",
            "iptables": "#!/bin/sh\nexit 0\n",
            "ip6tables": "#!/bin/sh\nexit 0\n",
        }.items():
            p = bindir / name
            p.write_text(body, encoding="utf-8")
            p.chmod(0o755)
        return bindir

    def test_install_sudoers_dry_run_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = make_paths(root)
            bindir = self._fake_bins(root)
            env = {
                "PATH": str(bindir),
                "HOME": str(paths.home),
                "XDG_STATE_HOME": str(root / "state"),
            }
            runner = MockRunner()
            ok, msg = core.install_sudoers(
                paths,
                runner=runner,
                env=env,
                dry_run=True,
                user="alice",
            )
            self.assertTrue(ok, msg)
            self.assertEqual(runner.calls, [])
            self.assertFalse(paths.manifest_file.exists())

            ok, msg = core.install_sudoers(
                paths,
                runner=runner,
                env=env,
                user="alice",
            )
            self.assertTrue(ok, msg)
            self.assertEqual(len(runner.calls), 1)
            argv = runner.calls[0]
            self.assertEqual(argv[0], str(bindir / "sudo") if (bindir / "sudo").exists() else argv[0])
            self.assertIn("install", argv)
            self.assertIn("0440", argv)
            self.assertIn(str(paths.sudoers_file), argv)
            manifest = load_manifest(paths)
            self.assertIn("sudoers", manifest)
            self.assertEqual(
                manifest["sudoers"]["path"], str(paths.sudoers_file)
            )
            self.assertEqual(len(manifest["sudoers"]["sha256"]), 64)

    def test_install_sudoers_validation_failure_does_not_record(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = make_paths(root)
            bindir = self._fake_bins(root)
            (bindir / "visudo").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            (bindir / "visudo").chmod(0o755)
            env = {"PATH": str(bindir), "HOME": str(paths.home)}
            runner = MockRunner()
            ok, msg = core.install_sudoers(
                paths, runner=runner, env=env, user="alice"
            )
            self.assertFalse(ok)
            self.assertIn("validation failed", msg)
            self.assertEqual(runner.calls, [])
            self.assertFalse(paths.manifest_file.exists())

    def test_install_sudoers_rejects_unsafe_user(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            ok, msg = core.install_sudoers(paths, runner=MockRunner(), user="bad,user")
            self.assertFalse(ok)
            self.assertIn("unsafe", msg)


class LaunchdTests(unittest.TestCase):
    def test_load_and_unload_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            paths.launchd_plist.parent.mkdir(parents=True, exist_ok=True)
            paths.launchd_plist.write_text("<plist/>", encoding="utf-8")

            calls = []

            def handler(argv):
                calls.append(argv)
                if argv[:2] == ["launchctl", "print"]:
                    return 1, "", "not loaded", None
                if argv[:2] == ["launchctl", "bootstrap"]:
                    return 0, "", "", None
                if argv[:2] == ["launchctl", "bootout"]:
                    return 1, "", "unsupported", None
                if argv[:2] == ["launchctl", "unload"]:
                    return 0, "", "", None
                return 1, "", "unexpected", None

            runner = MockRunner(handler)
            ok, msg = core.launchd_load(paths, runner=runner)
            self.assertTrue(ok, msg)
            self.assertIn("bootstrap", msg)

            ok, msg = core.launchd_unload(paths, runner=runner)
            self.assertTrue(ok, msg)
            self.assertIn("legacy unload", msg)
            self.assertGreaterEqual(len(calls), 4)

            ok, msg = core.launchd_load(paths, runner=runner, dry_run=True)
            self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
