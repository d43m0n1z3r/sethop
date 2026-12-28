from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sethop  # noqa: E402
from sethop import integrity  # noqa: E402
from sethop.integrity import (  # noqa: E402
    IntegrityError,
    download_verified,
    load_json_bytes,
    load_release,
    validate_release_schema,
    verify_bytes,
    verify_file,
)


class IntegrityTests(unittest.TestCase):
    def test_hash_helpers_and_verify(self) -> None:
        data = b"hello sethop\n"
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "f.bin"
            p.write_bytes(data)
            verify_file(p, digest)
            verify_bytes(data, digest, "inline")
            with self.assertRaises(IntegrityError):
                verify_file(p, "0" * 64, "f.bin")
            with self.assertRaises(IntegrityError):
                verify_bytes(data, "0" * 64, "inline")

    def test_download_verified_fetcher(self) -> None:
        payload = b"verified payload"
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "out.bin"

            def ok_fetch(url, timeout=30.0):
                self.assertEqual(url, "https://example.invalid/file")
                return payload

            returned = download_verified(
                "https://example.invalid/file", digest, dest, fetcher=ok_fetch
            )
            self.assertEqual(returned, payload)
            self.assertEqual(dest.read_bytes(), payload)

            bad_dest = Path(td) / "bad.bin"
            with self.assertRaises(IntegrityError):
                download_verified(
                    "https://example.invalid/file", "0" * 64, bad_dest, fetcher=ok_fetch
                )
            self.assertFalse(bad_dest.exists())

            # Existing destination must not be replaced on mismatch.
            dest.write_bytes(b"keep me")
            with self.assertRaises(IntegrityError):
                download_verified(
                    "https://example.invalid/file", "1" * 64, dest, fetcher=ok_fetch
                )
            self.assertEqual(dest.read_bytes(), b"keep me")

    def test_release_schema_validation(self) -> None:
        good = {"version": "1.2.3", "files": {"a.txt": "a" * 64}}
        validate_release_schema(good)
        bad_cases = [
            {},
            {"version": "", "files": {"a": "a" * 64}},
            {"version": "1.0.0"},
            {"version": "1.0.0", "files": {}},
            {"version": "1.0.0", "files": {"a": "short"}},
            {"version": "1.0.0", "files": {"a": 123}},
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                with self.assertRaises(IntegrityError):
                    validate_release_schema(case)  # type: ignore[arg-type]

        with self.assertRaises(IntegrityError):
            load_json_bytes(b"not json")
        with self.assertRaises(IntegrityError):
            load_json_bytes(b"[]")
        self.assertEqual(load_json_bytes(b'{"a": 1}'), {"a": 1})

    def test_load_release_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "release.json"
            path.write_text(
                json.dumps({"version": "1.0.0", "files": {"x": "b" * 64}}),
                encoding="utf-8",
            )
            self.assertEqual(load_release(path)["version"], "1.0.0")
            missing = Path(td) / "nope.json"
            with self.assertRaises(IntegrityError):
                load_release(missing)


class ReleaseMetadataTests(unittest.TestCase):
    """The checked-in release manifest must match package constants and files."""

    def setUp(self) -> None:
        self.release = json.loads((ROOT / "release.json").read_text(encoding="utf-8"))

    def test_release_version_and_files_hashes(self) -> None:
        self.assertEqual(self.release["schema"], 1)
        self.assertEqual(self.release["version"], sethop.__version__)
        for rel, digest in self.release["files"].items():
            path = ROOT / rel
            self.assertTrue(path.is_file(), f"missing release file: {rel}")
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(actual, digest, f"stale hash for {rel}")

    def test_upstream_pins_match_package_constants(self) -> None:
        upstream = self.release["upstream"]["openhop"]
        self.assertEqual(upstream["version"], sethop.OPENHOP_VERSION)
        self.assertEqual(upstream["source"]["url"], sethop.OPENHOP_ZIP_URL)
        self.assertEqual(upstream["source"]["sha256"], sethop.OPENHOP_ZIP_SHA256)
        self.assertEqual(upstream["windows_exe"]["url"], sethop.OPENHOP_EXE_URL)
        self.assertEqual(upstream["windows_exe"]["sha256"], sethop.OPENHOP_EXE_SHA256)
        self.assertEqual(len(sethop.OPENHOP_ZIP_SHA256), 64)
        self.assertEqual(len(sethop.OPENHOP_EXE_SHA256), 64)

    def test_installers_pin_release_manifest_hash(self) -> None:
        digest = hashlib.sha256((ROOT / "release.json").read_bytes()).hexdigest()
        sh = (ROOT / "installers" / "install.sh").read_text(encoding="utf-8")
        ps = (ROOT / "installers" / "install.ps1").read_text(encoding="utf-8")
        m_sh = re.search(r'^SETHOP_RELEASE_JSON_SHA256="([0-9a-f]{64})"$', sh, re.M)
        m_ps = re.search(r'^\$SethopReleaseJsonSha256 = "([0-9a-f]{64})"$', ps, re.M)
        self.assertIsNotNone(m_sh)
        self.assertIsNotNone(m_ps)
        self.assertEqual(m_sh.group(1), digest)  # type: ignore[union-attr]
        self.assertEqual(m_ps.group(1), digest)  # type: ignore[union-attr]

    def test_install_sh_openhop_pin_matches_package(self) -> None:
        sh = (ROOT / "installers" / "install.sh").read_text(encoding="utf-8")
        self.assertIn(f'OPENHOP_ZIP_SHA256="{sethop.OPENHOP_ZIP_SHA256}"', sh)
        self.assertIn(f'OPENHOP_SRC_NAME="{sethop.OPENHOP_SRC_NAME}"', sh)
        self.assertIn(f'OPENHOP_ZIP_URL="{sethop.OPENHOP_ZIP_URL}"', sh)

    def test_generator_check_passes(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "generate_release.py"), "--check"],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)


if __name__ == "__main__":
    unittest.main()
