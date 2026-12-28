"""Test helpers: isolated paths, fake release trees, mocked command runners.

Nothing in this module touches the real HOME, /etc, systemd, or the live
sethop/openhop installation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from sethop.paths import Paths

DEFAULT_SOURCE_FILES: Dict[str, bytes] = {
    "sethop/__init__.py": b'__version__ = "1.0.0"\n',
    "sethop/__main__.py": b'print("stub sethop")\n',
    "sethop/extra.py": b"EXTRA = 1\n",
    "dashboard/dashboard.py": b"#!/usr/bin/env python3\nprint('dashboard v1')\n",
    "installers/toggle.sh": b"#!/usr/bin/env bash\necho toggle\n",
    "installers/uninstall.sh": b"#!/usr/bin/env bash\necho uninstall\n",
    "installers/toggle.ps1": b"# toggle v1\n",
    "installers/uninstall.ps1": b"# uninstall v1\n",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_paths(root: Path, platform: str = "linux") -> Paths:
    home = root / "home"
    env = {
        "HOME": str(home),
        "XDG_STATE_HOME": str(root / "state"),
        "XDG_CONFIG_HOME": str(root / "config"),
    }
    if platform == "windows":
        env["LOCALAPPDATA"] = str(root / "localappdata")
        env["APPDATA"] = str(root / "appdata")
        env["USERPROFILE"] = str(home)
    return Paths.resolve(
        platform=platform,
        env=env,
        home=home,
        etc_dir=root / "etc",
    )


class FakeClock:
    """Deterministic controllable clock for collector/history/heal tests."""

    def __init__(self, start: float = 1700000000.0) -> None:
        self._now = float(start)

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> float:
        self._now += float(seconds)
        return self._now


def write_release(
    source: Path,
    version: str = "1.0.0",
    overrides: Optional[Dict[str, bytes]] = None,
    remove: Tuple[str, ...] = (),
) -> Tuple[Path, Dict[str, Any], bytes]:
    """Create a minimal release tree and matching release.json."""
    files = dict(DEFAULT_SOURCE_FILES)
    if overrides:
        files.update(overrides)
    for rel in remove:
        files.pop(rel, None)
    source.mkdir(parents=True, exist_ok=True)
    file_hashes: Dict[str, str] = {}
    for rel, data in sorted(files.items()):
        path = source / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        file_hashes[rel] = sha256_bytes(data)
    release = {
        "schema": 1,
        "version": version,
        "files": file_hashes,
        "upstream": {
            "openhop": {
                "version": "e796fe9",
                "source": {
                    "version": "e796fe9",
                    "url": "https://example.invalid/openhop.zip",
                    "sha256": "a" * 64,
                },
                "windows_exe": {
                    "version": "4.1.4",
                    "url": "https://example.invalid/openhop.exe",
                    "sha256": "b" * 64,
                },
            }
        },
    }
    release_bytes = (json.dumps(release, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (source / "release.json").write_bytes(release_bytes)
    return source, release, release_bytes


class MockRunner:
    """Records invocations and returns configured results."""

    def __init__(
        self,
        handler: Optional[Callable[[List[str]], Tuple[Any, str, str, Optional[str]]]] = None,
    ) -> None:
        self.calls: List[List[str]] = []
        self.handler = handler

    def __call__(self, argv, timeout=30.0, env=None):
        argv = list(argv)
        self.calls.append(argv)
        if self.handler is not None:
            return self.handler(argv)
        return 0, "", "", None


class SafePrivilegedRunner(MockRunner):
    """Mock root runner that can emulate ``rm -f`` only under a temp root."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

        def handler(argv: List[str]):
            if argv and argv[0] == "rm":
                targets = [a for a in argv[1:] if not a.startswith("-")]
                for target in targets:
                    p = Path(target)
                    resolved = p.resolve() if p.is_absolute() else (self.root / p).resolve()
                    if not (resolved == self.root or self.root in resolved.parents):
                        return 1, "", f"refusing to remove outside test root: {resolved}", None
                    try:
                        if resolved.exists() or resolved.is_symlink():
                            resolved.unlink()
                    except OSError as exc:
                        return 1, "", str(exc), None
                return 0, "", "", None
            return 0, "", "", None

        super().__init__(handler=handler)


def release_url_map(base: str, source: Path, release_bytes: bytes) -> Dict[str, bytes]:
    mapping: Dict[str, bytes] = {f"{base}/release.json": release_bytes}
    for path in source.rglob("*"):
        if path.is_file():
            rel = path.relative_to(source).as_posix()
            if rel == "release.json":
                continue
            mapping[f"{base}/{rel}"] = path.read_bytes()
    return mapping


def url_fetcher(mapping: Dict[str, bytes], calls: Optional[List[str]] = None):
    def fetch(url: str, timeout: float = 30.0) -> bytes:
        if calls is not None:
            calls.append(url)
        if url not in mapping:
            raise AssertionError(f"unexpected URL fetched: {url}")
        return mapping[url]

    return fetch
