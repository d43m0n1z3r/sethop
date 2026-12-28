from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.manifest import (  # noqa: E402
    empty_manifest,
    file_entry,
    find_backup,
    load_manifest,
    record_backup,
    record_created_dir,
    record_extra_dir,
    record_sudoers,
    save_manifest,
    set_manifest_files,
)
from sethop.paths import Paths  # noqa: E402
from sethop.util import sha256_bytes  # noqa: E402


class ManifestTests(unittest.TestCase):
    def _paths(self, home: Path) -> Paths:
        return Paths.resolve(
            platform="linux",
            env={"HOME": str(home)},
            home=home,
            etc_dir=home / "etc",
        )

    def test_roundtrip_and_corrupt_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = self._paths(home)
            manifest = load_manifest(paths)
            self.assertEqual(manifest["files"], [])
            self.assertEqual(manifest["extra_dirs"], [])
            manifest["version"] = "1.0.0"
            save_manifest(paths, manifest)
            self.assertTrue(paths.manifest_file.is_file())
            loaded = load_manifest(paths)
            self.assertEqual(loaded["version"], "1.0.0")

            paths.manifest_file.write_text("{broken", encoding="utf-8")
            recovered = load_manifest(paths)
            self.assertEqual(recovered["files"], [])

    def test_entries_backups_dirs_sudoers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = self._paths(home)
            manifest = empty_manifest(paths)
            self.assertEqual(manifest["platform"], "linux")

            f1 = home / "a"
            f2 = home / "b"
            f1.write_text("one", encoding="utf-8")
            f2.write_text("two", encoding="utf-8")
            set_manifest_files(
                manifest,
                [file_entry(f1, "file"), file_entry(f1, "file"), file_entry(f2, "file")],
            )
            self.assertEqual(len(manifest["files"]), 2)
            self.assertEqual(manifest["files"][0]["path"], str(f1))
            self.assertEqual(manifest["files"][0]["sha256"], sha256_bytes(b"one"))

            record_created_dir(manifest, home / "d1")
            record_created_dir(manifest, home / "d1")
            self.assertEqual(manifest["created_dirs"], [str(home / "d1")])

            record_extra_dir(manifest, home / "x")
            record_extra_dir(manifest, home / "x")
            self.assertEqual(manifest["extra_dirs"], [str(home / "x")])

            backup = home / "bak"
            backup.write_bytes(b"original")
            record_backup(manifest, home / "shim", backup)
            self.assertEqual(find_backup(manifest, home / "shim")["sha256"], sha256_bytes(b"original"))
            backup.write_bytes(b"changed")
            record_backup(manifest, home / "shim", backup)
            self.assertEqual(find_backup(manifest, home / "shim")["sha256"], sha256_bytes(b"changed"))

            record_sudoers(manifest, home / "etc" / "sudoers.d" / "opencode-unlimited", "rule\n")
            self.assertEqual(
                manifest["sudoers"]["sha256"], sha256_bytes(b"rule\n")
            )
            self.assertEqual(find_backup(manifest, home / "missing"), None)
            self.assertEqual(find_backup(None, home / "shim"), None)

            save_manifest(paths, manifest)
            data = json.loads(paths.manifest_file.read_text(encoding="utf-8"))
            self.assertEqual(data["schema"], 1)


if __name__ == "__main__":
    unittest.main()
