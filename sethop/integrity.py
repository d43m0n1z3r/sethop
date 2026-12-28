"""SHA-256 verification, release manifest loading and signed-off downloads."""

from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Optional

from .util import sha256_bytes, sha256_file


class IntegrityError(RuntimeError):
    """Raised when a file fails hash/schema validation."""


RELEASE_RAW_FILES = ("release.json",)


def load_json_bytes(data: bytes, label: str = "manifest") -> Dict[str, Any]:
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise IntegrityError(f"{label} is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise IntegrityError(f"{label} must be a JSON object")
    return obj


def load_release(path: Path) -> Dict[str, Any]:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise IntegrityError(f"cannot read release manifest {path}: {exc}") from exc
    release = load_json_bytes(data, f"release manifest {path}")
    validate_release_schema(release)
    return release


def _validate_release_path(rel: str) -> None:
    if not rel or rel.startswith("/") or "\\" in rel or re.match(r"^[A-Za-z]:", rel):
        raise IntegrityError(f"unsafe path in release manifest: {rel!r}")
    posix = PurePosixPath(rel)
    if ".." in posix.parts or posix.is_absolute() or posix.as_posix() != rel:
        raise IntegrityError(f"unsafe path in release manifest: {rel!r}")


def validate_release_schema(release: Dict[str, Any]) -> None:
    version = release.get("version")
    if not isinstance(version, str) or not version:
        raise IntegrityError("release manifest is missing a version string")
    files = release.get("files")
    if not isinstance(files, dict) or not files:
        raise IntegrityError("release manifest has no files map")
    for rel, digest in files.items():
        if (
            not isinstance(rel, str)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        ):
            raise IntegrityError(f"invalid checksum entry for {rel!r}")
        _validate_release_path(rel)


def verify_file(path: Path, expected_sha256: str, label: Optional[str] = None) -> None:
    label = label or str(path)
    actual = sha256_file(path)
    expected = expected_sha256.strip().lower()
    if actual != expected:
        raise IntegrityError(
            f"SHA-256 mismatch for {label}: expected {expected}, got {actual}"
        )


def verify_bytes(data: bytes, expected_sha256: str, label: str) -> None:
    actual = sha256_bytes(data)
    expected = expected_sha256.strip().lower()
    if actual != expected:
        raise IntegrityError(
            f"SHA-256 mismatch for {label}: expected {expected}, got {actual}"
        )


def fetch_bytes(
    url: str,
    timeout: float = 30.0,
    headers: Optional[Dict[str, str]] = None,
) -> bytes:
    req_headers = {"User-Agent": "sethop/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise IntegrityError(f"download failed for {url}: {exc}") from exc


def download_verified(
    url: str,
    expected_sha256: str,
    dest: Path,
    timeout: float = 60.0,
    fetcher=None,
) -> bytes:
    """Download a URL, verify its SHA-256, then atomically write it to dest."""
    data = (fetcher or fetch_bytes)(url, timeout=timeout)
    verify_bytes(data, expected_sha256, url)
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return data


__all__ = [
    "IntegrityError",
    "download_verified",
    "fetch_bytes",
    "load_json_bytes",
    "load_release",
    "validate_release_schema",
    "verify_bytes",
    "verify_file",
]
