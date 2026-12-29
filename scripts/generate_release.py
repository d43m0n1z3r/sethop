#!/usr/bin/env python3
"""Regenerate release.json and the manifest hash pin in the installers.

Usage:
    python3 scripts/generate_release.py          # rewrite files
    python3 scripts/generate_release.py --check  # exit 1 if stale
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sethop import (  # noqa: E402
    OPENHOP_EXE_SHA256,
    OPENHOP_EXE_URL,
    OPENHOP_EXE_VERSION,
    OPENHOP_VERSION,
    OPENHOP_ZIP_SHA256,
    OPENHOP_ZIP_URL,
    __version__,
)

VERSION = __version__

# Files that are installed by sethop / updated by `sethop update`.
TRACKED_GLOBS = (
    "sethop/**/*.py",
    "sethop/web/*.html",
    "sethop/web/*.css",
    "sethop/web/*.js",
)
TRACKED_FILES = (
    "dashboard/dashboard.py",
    "installers/toggle.sh",
    "installers/toggle.ps1",
    "installers/uninstall.sh",
    "installers/uninstall.ps1",
)

SHELL_MARKER = re.compile(
    r'^SETHOP_RELEASE_JSON_SHA256="([0-9a-f]{64})"$', re.MULTILINE
)
PS_MARKER = re.compile(
    r'^\$SethopReleaseJsonSha256 = "([0-9a-f]{64})"$', re.MULTILINE
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def release_files() -> list[Path]:
    paths = []
    for pattern in TRACKED_GLOBS:
        paths.extend(sorted(ROOT.glob(pattern)))
    for rel in TRACKED_FILES:
        paths.append(ROOT / rel)
    return [p for p in paths if p.is_file() and "__pycache__" not in p.parts]


def build_release() -> dict:
    files = {}
    for path in release_files():
        rel = path.relative_to(ROOT).as_posix()
        files[rel] = sha256_bytes(path.read_bytes())
    return {
        "schema": 1,
        "version": VERSION,
        "files": dict(sorted(files.items())),
        "upstream": {
            "openhop": {
                "version": OPENHOP_VERSION,
                "source": {
                    "version": OPENHOP_VERSION,
                    "url": OPENHOP_ZIP_URL,
                    "sha256": OPENHOP_ZIP_SHA256,
                },
                "windows_exe": {
                    "version": OPENHOP_EXE_VERSION,
                    "url": OPENHOP_EXE_URL,
                    "sha256": OPENHOP_EXE_SHA256,
                },
            }
        },
    }


def render_release(release: dict) -> str:
    return json.dumps(release, indent=2, sort_keys=True) + "\n"


def expected_installer_contents(root: Path, digest: str) -> dict[Path, str]:
    """Return expected installer file contents with updated hash pin."""
    out: dict[Path, str] = {}
    sh = root / "installers" / "install.sh"
    if sh.is_file():
        text = sh.read_text(encoding="utf-8")
        new = SHELL_MARKER.sub(f'SETHOP_RELEASE_JSON_SHA256="{digest}"', text, count=1)
        if new == text and digest not in text:
            raise SystemExit(f"marker not found in {sh}")
        out[sh] = new
    ps = root / "installers" / "install.ps1"
    if ps.is_file():
        text = ps.read_text(encoding="utf-8-sig")
        new = PS_MARKER.sub(f'$SethopReleaseJsonSha256 = "{digest}"', text, count=1)
        if new == text and digest not in text:
            raise SystemExit(f"marker not found in {ps}")
        out[ps] = new
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="do not write; fail if stale")
    args = parser.parse_args(argv)

    release = build_release()
    release_text = render_release(release)
    digest = sha256_bytes(release_text.encode("utf-8"))

    stale: list[str] = []
    release_path = ROOT / "release.json"
    if not release_path.is_file() or release_path.read_text(encoding="utf-8") != release_text:
        stale.append("release.json")
    installer_updates = expected_installer_contents(ROOT, digest)
    for path, expected in installer_updates.items():
        if not path.is_file():
            continue
        current = path.read_text(encoding="utf-8-sig")
        if current != expected:
            stale.append(path.relative_to(ROOT).as_posix())

    if args.check:
        if stale:
            print("release metadata is stale:", ", ".join(stale), file=sys.stderr)
            print("run: python3 scripts/generate_release.py", file=sys.stderr)
            return 1
        print(f"release metadata up to date ({digest[:12]}…)")
        return 0

    release_path.write_text(release_text, encoding="utf-8")
    for path, expected in installer_updates.items():
        if not path.is_file():
            continue
        path.write_bytes(expected.encode("utf-8"))
    print(f"wrote release.json (sha256 {digest}) with {len(release['files'])} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
