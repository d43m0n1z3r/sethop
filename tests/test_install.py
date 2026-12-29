from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import __version__  # noqa: E402
from sethop.util import parse_version  # noqa: E402

_MAJ, _MIN, _PAT = parse_version(__version__)
NEXT_V1 = f"{_MAJ}.{_MIN + 1}.{_PAT}"
NEXT_V2 = f"{_MAJ}.{_MIN + 2}.{_PAT}"
from sethop.integrity import IntegrityError  # noqa: E402
from sethop.install import install_files, update, verify_install  # noqa: E402
from sethop.manifest import load_manifest, save_manifest, set_manifest_files  # noqa: E402
from tests.support import (  # noqa: E402
    make_paths,
    release_url_map,
    sha256_bytes,
    url_fetcher,
    write_release,
)


def _quiet(fn, *args, **kwargs):
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = fn(*args, **kwargs)
    return result, out.getvalue(), err.getvalue()


class InstallFilesTests(unittest.TestCase):
    def test_install_files_installs_manifest_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version=__version__)

            manifest = install_files(source, paths, mode="unlimited")
            self.assertTrue(paths.package_dir.is_dir())
            self.assertEqual(
                (paths.package_dir / "__init__.py").read_bytes(),
                b'__version__ = "1.0.0"\n',
            )
            self.assertTrue(paths.dashboard_py.is_file())
            self.assertTrue(paths.toggle_script.is_file())
            self.assertTrue(paths.uninstall_script.is_file())
            self.assertTrue(paths.installed_release_file.is_file())
            self.assertTrue(paths.cli_launcher.is_file())
            self.assertTrue(paths.dashboard_launcher.is_symlink())
            self.assertEqual(
                paths.dashboard_launcher.resolve(), paths.dashboard_py.resolve()
            )
            self.assertTrue(paths.manifest_file.is_file())

            kinds = {entry["kind"] for entry in manifest["files"]}
            self.assertTrue(
                {
                    "package",
                    "dashboard",
                    "release",
                    "launcher",
                    "dashboard-launcher",
                    "toggle",
                    "uninstall",
                }.issubset(kinds)
            )
            self.assertEqual(manifest["version"], __version__)
            self.assertEqual(manifest["mode"], "unlimited")
            self.assertEqual(manifest["upstream"]["openhop_version"], "e796fe9")
            self.assertTrue(manifest["created_dirs"])
            # Every recorded directory is either still present (non-empty) or
            # was nested under this isolated temp root.
            for recorded_dir in manifest["created_dirs"]:
                recorded_path = Path(recorded_dir)
                self.assertTrue(
                    recorded_path.exists()
                    or str(recorded_path).startswith(str(root)),
                    recorded_dir,
                )

            ok_verify, issues = verify_install(paths)
            self.assertTrue(ok_verify, issues)
            self.assertEqual(issues, [])

            # Tampering with an installed file is detected.
            paths.dashboard_py.write_bytes(b"#!/usr/bin/env python3\nprint('tampered')\n")
            ok_verify, issues = verify_install(paths)
            self.assertFalse(ok_verify)
            self.assertTrue(any("dashboard.py" in issue for issue in issues))
            self.assertTrue(any(issue.startswith("modified:") for issue in issues))

            # Missing file is detected too.
            paths.dashboard_py.unlink()
            ok_verify, issues = verify_install(paths)
            self.assertFalse(ok_verify)
            self.assertTrue(any(issue.startswith("missing:") for issue in issues))

    def test_verify_without_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            ok_verify, issues = verify_install(paths)
            self.assertFalse(ok_verify)
            self.assertEqual(issues, ["no install manifest found"])

    def test_install_files_skip_dashboard_preserves_existing_dashboard_and_other_kinds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version=__version__)
            install_files(source, paths)

            extra_file = paths.share_dir / "upstream-extra.bin"
            extra_file.write_bytes(b"keep me")
            manifest = load_manifest(paths)
            entries = list(manifest["files"])
            entries.append(
                {
                    "path": str(extra_file),
                    "sha256": sha256_bytes(b"keep me"),
                    "kind": "upstream-exe",
                }
            )
            set_manifest_files(manifest, entries)
            save_manifest(paths, manifest)
            dashboard_before = paths.dashboard_py.read_bytes()
            toggle_before = paths.toggle_script.read_bytes()

            # Modify the source toggle so we can see managed files refresh.
            (source / "installers" / "toggle.sh").write_bytes(b"#!/usr/bin/env bash\necho toggle2\n")
            data = json.loads((source / "release.json").read_text(encoding="utf-8"))
            data["files"]["installers/toggle.sh"] = sha256_bytes(
                (source / "installers" / "toggle.sh").read_bytes()
            )
            (source / "release.json").write_text(
                json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )

            manifest2, out, _ = _quiet(
                install_files, source, paths, skip_dashboard=True
            )
            self.assertIn("Dashboard installation skipped", out)
            self.assertEqual(paths.dashboard_py.read_bytes(), dashboard_before)
            self.assertTrue(paths.dashboard_launcher.is_symlink())
            self.assertEqual(paths.toggle_script.read_bytes(), b"#!/usr/bin/env bash\necho toggle2\n")
            self.assertNotEqual(paths.toggle_script.read_bytes(), toggle_before)
            entries_by_path = {e["path"]: e for e in manifest2["files"]}
            self.assertIn(str(extra_file), entries_by_path)
            self.assertEqual(
                entries_by_path[str(extra_file)]["kind"], "upstream-exe"
            )
            self.assertEqual(
                entries_by_path[str(paths.dashboard_py)]["kind"], "dashboard"
            )
            self.assertEqual(
                entries_by_path[str(paths.dashboard_launcher)]["kind"],
                "dashboard-launcher",
            )

    def test_install_files_prunes_stale_managed_files_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version=__version__)
            install_files(source, paths)

            stale_pkg = paths.package_dir / "stale.py"
            stale_pkg.write_bytes(b"OLD = 1\n")
            stale_dashboard = paths.share_dir / "old-dashboard.py"
            stale_dashboard.write_bytes(b"old")
            outside = root / "outside.txt"
            outside.write_bytes(b"user data")
            manifest = load_manifest(paths)
            entries = list(manifest["files"])
            entries.extend(
                [
                    {
                        "path": str(stale_pkg),
                        "sha256": sha256_bytes(stale_pkg.read_bytes()),
                        "kind": "package",
                    },
                    {
                        "path": str(stale_dashboard),
                        "sha256": sha256_bytes(stale_dashboard.read_bytes()),
                        "kind": "dashboard",
                    },
                    {
                        "path": str(outside),
                        "sha256": sha256_bytes(outside.read_bytes()),
                        "kind": "upstream-exe",
                    },
                ]
            )
            set_manifest_files(manifest, entries)
            save_manifest(paths, manifest)

            manifest2 = install_files(source, paths)
            self.assertFalse(stale_pkg.exists())
            # A stale managed-kind path outside sethop's own locations is left alone.
            self.assertTrue(stale_dashboard.exists())
            self.assertTrue(outside.exists())
            paths_in_manifest = {e["path"] for e in manifest2["files"]}
            self.assertNotIn(str(stale_pkg), paths_in_manifest)
            self.assertIn(str(outside), paths_in_manifest)

    def test_install_files_dry_run_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version=__version__)
            result, out, _ = _quiet(
                install_files, source, paths, dry_run=True
            )
            self.assertIn("planned", result)
            self.assertTrue(result["planned"])
            self.assertIn("Would install", out)
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_install_files_rejects_tampered_source_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version=__version__)
            (source / "dashboard" / "dashboard.py").write_bytes(b"tampered")

            with self.assertRaises(IntegrityError) as ctx:
                install_files(source, paths)
            self.assertIn("SHA-256 mismatch", str(ctx.exception))
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_install_files_rejects_version_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "source"
            write_release(source, version="2.0.0")
            with self.assertRaises(IntegrityError) as ctx:
                install_files(source, paths)
            self.assertIn("does not match", str(ctx.exception))
            self.assertFalse(paths.share_dir.exists())

    def test_install_files_rejects_missing_or_unsafe_release(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            empty = root / "empty"
            empty.mkdir()
            with self.assertRaises(IntegrityError):
                install_files(empty, paths)

            source = root / "source"
            write_release(source, version=__version__)
            release_path = source / "release.json"
            data = json.loads(release_path.read_text(encoding="utf-8"))
            data["files"]["sethop/../../escape.py"] = "a" * 64
            release_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(IntegrityError) as ctx:
                install_files(source, paths)
            self.assertIn("unsafe path", str(ctx.exception))
            self.assertFalse((root / "escape.py").exists())
            self.assertFalse(paths.share_dir.exists())

            # Missing file listed in release.json fails closed.
            write_release(source, version=__version__)
            (source / "sethop" / "extra.py").unlink()
            with self.assertRaises(IntegrityError) as ctx:
                install_files(source, paths)
            self.assertIn("missing", str(ctx.exception))

    def test_install_files_unified_cli_hints_and_windows_launchers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            source = root / "source"
            write_release(source, version=__version__)

            # POSIX: installs both sethop and sethop-dash alias and prints unified CLI hint
            posix_paths = make_paths(root / "posix", platform="linux")
            _, out, _ = _quiet(install_files, source, posix_paths)
            self.assertIn("run `sethop` or `sethop dash`", out)
            self.assertIn("alias for `sethop dash`", out)
            self.assertTrue(posix_paths.cli_launcher.is_file())
            self.assertTrue(posix_paths.dashboard_launcher.is_symlink())

            # Windows: installs both sethop.cmd and sethop-dash.cmd
            win_paths = make_paths(root / "win", platform="windows")
            _, win_out, _ = _quiet(install_files, source, win_paths)
            self.assertIn("run `sethop` or `sethop dash`", win_out)
            self.assertTrue(win_paths.cli_launcher.is_file())
            self.assertTrue(win_paths.dashboard_launcher.is_file())
            self.assertIn("-m sethop", win_paths.cli_launcher.read_text(encoding="utf-8"))
            self.assertIn("dashboard.py", win_paths.dashboard_launcher.read_text(encoding="utf-8"))


class UpdateTests(unittest.TestCase):
    def _installed(self, root: Path):
        paths = make_paths(root)
        source = root / "v1"
        write_release(source, version=__version__)
        install_files(source, paths)
        return paths, source

    def test_check_up_to_date_and_update_available(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths, source1 = self._installed(root)
            base = "https://example.invalid/releases"
            mapping1 = release_url_map(base, source1, (source1 / "release.json").read_bytes())
            calls: list = []
            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                check_only=True,
                fetcher=url_fetcher(mapping1, calls),
            )
            self.assertEqual(rc, 0)
            self.assertIn("Up to date", out)
            self.assertEqual(calls, [f"{base}/release.json"])

            source2 = root / "v2"
            _, _, release2_bytes = write_release(
                source2,
                version=NEXT_V1,
                overrides={"dashboard/dashboard.py": b"#!/usr/bin/env python3\nprint('v2')\n"},
            )
            mapping2 = release_url_map(base, source2, release2_bytes)
            calls2: list = []
            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                check_only=True,
                fetcher=url_fetcher(mapping2, calls2),
            )
            self.assertEqual(rc, 0)
            self.assertIn("Update available", out)
            self.assertEqual(calls2, [f"{base}/release.json"])
            self.assertEqual(load_manifest(paths)["version"], __version__)

            # Dry run downloads and verifies everything but mutates nothing.
            calls3: list = []
            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                dry_run=True,
                fetcher=url_fetcher(mapping2, calls3),
            )
            self.assertEqual(rc, 0)
            self.assertIn("Would update", out)
            self.assertEqual(load_manifest(paths)["version"], __version__)
            self.assertEqual(
                paths.dashboard_py.read_bytes(),
                b"#!/usr/bin/env python3\nprint('dashboard v1')\n",
            )
            self.assertIn(f"{base}/dashboard/dashboard.py", calls3)

    def test_update_applies_files_refreshes_launcher_and_prunes_stale_package(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths, _ = self._installed(root)
            base = "https://example.invalid/releases"

            source2 = root / "v2"
            new_dashboard = b"#!/usr/bin/env python3\nprint('dashboard v2')\n"
            _, _, release2_bytes = write_release(
                source2,
                version=NEXT_V1,
                overrides={
                    "dashboard/dashboard.py": new_dashboard,
                    "installers/toggle.sh": b"#!/usr/bin/env bash\necho toggle2\n",
                    "sethop/extra.py": b"EXTRA = 2\n",
                },
                remove=(),
            )
            # Remove a package file that existed in v1 to exercise stale cleanup.
            # (write_release's default includes sethop/extra.py, so rebuild v2
            # without it instead of overriding it.)
            source3 = root / "v2b"
            _, _, release3_bytes = write_release(
                source3,
                version=NEXT_V2,
                overrides={
                    "dashboard/dashboard.py": new_dashboard,
                    "installers/toggle.sh": b"#!/usr/bin/env bash\necho toggle2\n",
                },
                remove=("sethop/extra.py",),
            )
            # v2 is only used to keep the fixture files warm; use v2b for update.
            del release2_bytes
            mapping = release_url_map(base, source3, release3_bytes)

            # Remove the launcher symlink: update should recreate it.
            paths.dashboard_launcher.unlink()

            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                fetcher=url_fetcher(mapping),
            )
            self.assertEqual(rc, 0, out)
            self.assertIn("Updated sethop", out)
            self.assertEqual(paths.dashboard_py.read_bytes(), new_dashboard)
            self.assertEqual(
                paths.toggle_script.read_bytes(),
                b"#!/usr/bin/env bash\necho toggle2\n",
            )
            self.assertFalse((paths.package_dir / "extra.py").exists())
            self.assertTrue(paths.dashboard_launcher.is_symlink())
            self.assertEqual(
                paths.dashboard_launcher.resolve(), paths.dashboard_py.resolve()
            )
            manifest = load_manifest(paths)
            self.assertEqual(manifest["version"], NEXT_V2)
            self.assertEqual(manifest["upstream"]["openhop_version"], "e796fe9")
            manifest_paths = {e["path"]: e for e in manifest["files"]}
            self.assertNotIn(str(paths.package_dir / "extra.py"), manifest_paths)
            self.assertEqual(
                manifest_paths[str(paths.dashboard_launcher)]["sha256"],
                sha256_bytes(new_dashboard),
            )
            self.assertEqual(
                paths.installed_release_file.read_bytes(), release3_bytes
            )
            ok_verify, issues = verify_install(paths)
            self.assertTrue(ok_verify, issues)

    def test_update_bad_hash_fails_before_writing_anything(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths, source1 = self._installed(root)
            base = "https://example.invalid/releases"
            source2 = root / "v2"
            _, _, release2_bytes = write_release(
                source2,
                version=NEXT_V1,
                overrides={
                    "dashboard/dashboard.py": b"#!/usr/bin/env python3\nprint('v2')\n",
                    "sethop/extra.py": b"EXTRA = 999\n",
                },
            )
            mapping = release_url_map(base, source2, release2_bytes)
            mapping[f"{base}/dashboard/dashboard.py"] = b"malicious dashboard"

            old_dashboard = paths.dashboard_py.read_bytes()
            old_pkg = (paths.package_dir / "extra.py").read_bytes()
            old_release = paths.installed_release_file.read_bytes()

            rc, out, err = _quiet(
                update,
                paths,
                base_url=base,
                fetcher=url_fetcher(mapping),
            )
            self.assertEqual(rc, 1)
            self.assertIn("Update failed", out + err)
            self.assertIn("SHA-256 mismatch", out + err)
            self.assertEqual(paths.dashboard_py.read_bytes(), old_dashboard)
            self.assertEqual((paths.package_dir / "extra.py").read_bytes(), old_pkg)
            self.assertEqual(paths.installed_release_file.read_bytes(), old_release)
            self.assertEqual(load_manifest(paths)["version"], __version__)
            ok_verify, issues = verify_install(paths)
            self.assertTrue(ok_verify, issues)
            self.assertEqual(source1, root / "v1")

    def test_update_force_reinstalls_same_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths, source = self._installed(root)
            base = "https://example.invalid/releases"
            mapping = release_url_map(base, source, (source / "release.json").read_bytes())
            paths.dashboard_py.write_bytes(b"locally modified")
            # Without --force, same version is left alone.
            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                fetcher=url_fetcher(mapping),
            )
            self.assertEqual(rc, 0)
            self.assertIn("already up to date", out)
            self.assertEqual(paths.dashboard_py.read_bytes(), b"locally modified")

            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                force=True,
                fetcher=url_fetcher(mapping),
            )
            self.assertEqual(rc, 0)
            self.assertIn("Updated sethop", out)
            self.assertEqual(
                paths.dashboard_py.read_bytes(),
                b"#!/usr/bin/env python3\nprint('dashboard v1')\n",
            )
            ok_verify, issues = verify_install(paths)
            self.assertTrue(ok_verify, issues)

    def test_update_error_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            base = "https://example.invalid/releases"

            def fail_fetch(url, timeout=30.0):
                raise AssertionError("must not fetch when not installed")

            rc, out, _ = _quiet(
                update, paths, base_url=base, fetcher=fail_fetch
            )
            self.assertEqual(rc, 1)
            self.assertIn("not installed", out)

            paths, source1 = self._installed(root)
            # Malformed/invalid remote release.json
            def bad_fetch(url, timeout=30.0):
                if url.endswith("release.json"):
                    return b"{not json"
                raise AssertionError("unexpected fetch")

            rc, out, _ = _quiet(update, paths, base_url=base, fetcher=bad_fetch)
            self.assertEqual(rc, 1)
            self.assertIn("Update failed", out)

            # Non-semver remote version
            bad_release = {
                "schema": 1,
                "version": "latest",
                "files": {"sethop/__init__.py": "a" * 64},
            }
            payload = json.dumps(bad_release).encode()

            def bad_version_fetch(url, timeout=30.0):
                if url.endswith("release.json"):
                    return payload
                raise AssertionError("unexpected fetch")

            rc, out, _ = _quiet(
                update, paths, base_url=base, fetcher=bad_version_fetch
            )
            self.assertEqual(rc, 1)
            self.assertIn("Update failed", out)
            self.assertEqual(load_manifest(paths)["version"], __version__)
            self.assertEqual(source1, root / "v1")

            # Hash mismatch in a fetched file.
            source2 = root / "v2"
            _, _, release2_bytes = write_release(source2, version=NEXT_V1)
            mapping = release_url_map(base, source2, release2_bytes)
            key = next(k for k in mapping if k.endswith("sethop/extra.py"))
            mapping[key] = b"bad"
            rc, out, _ = _quiet(
                update,
                paths,
                base_url=base,
                fetcher=url_fetcher(mapping),
            )
            self.assertEqual(rc, 1)
            self.assertIn("SHA-256 mismatch", out)


if __name__ == "__main__":
    unittest.main()
