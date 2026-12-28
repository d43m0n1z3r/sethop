"""Install manifest: what sethop created, where backups are, which sudoers."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .paths import Paths
from .util import atomic_write_text, sha256_bytes, sha256_file

SCHEMA = 1


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def empty_manifest(paths: Optional[Paths] = None) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "schema": SCHEMA,
        "files": [],
        "backups": [],
        "created_dirs": [],
        "extra_dirs": [],
    }
    if paths is not None:
        data["platform"] = paths.platform
    return data


def load_manifest(paths: Paths) -> Dict[str, Any]:
    path = paths.manifest_file
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return empty_manifest(paths)
    if not isinstance(data, dict):
        return empty_manifest(paths)
    data.setdefault("schema", SCHEMA)
    if not isinstance(data.get("files"), list):
        data["files"] = []
    if not isinstance(data.get("backups"), list):
        data["backups"] = []
    if not isinstance(data.get("created_dirs"), list):
        data["created_dirs"] = []
    if not isinstance(data.get("extra_dirs"), list):
        data["extra_dirs"] = []
    return data


def save_manifest(paths: Paths, data: Dict[str, Any]) -> None:
    atomic_write_text(
        paths.manifest_file,
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        mode=0o644,
    )


def file_entry(path: Path, kind: str) -> Dict[str, str]:
    try:
        digest = sha256_file(path)
    except OSError:
        digest = ""
    return {"path": str(path), "sha256": digest, "kind": kind}


def set_manifest_files(manifest: Dict[str, Any], entries: List[Dict[str, str]]) -> None:
    dedup: Dict[str, Dict[str, str]] = {}
    for entry in entries:
        dedup[entry["path"]] = entry
    manifest["files"] = sorted(dedup.values(), key=lambda e: e["path"])


def record_created_dir(manifest: Dict[str, Any], directory: Path) -> None:
    dirs = manifest.setdefault("created_dirs", [])
    s = str(directory)
    if s not in dirs:
        dirs.append(s)


def record_extra_dir(manifest: Dict[str, Any], directory: Path) -> None:
    """Record an extracted/downloaded directory created by the installer."""
    dirs = manifest.setdefault("extra_dirs", [])
    s = str(directory)
    if s not in dirs:
        dirs.append(s)


def record_backup(
    manifest: Dict[str, Any],
    original: Path,
    backup: Path,
    digest: Optional[str] = None,
) -> None:
    if digest is None:
        digest = sha256_file(backup)
    backups = manifest.setdefault("backups", [])
    for entry in backups:
        if entry.get("original") == str(original):
            entry["backup"] = str(backup)
            entry["sha256"] = digest
            return
    backups.append({"original": str(original), "backup": str(backup), "sha256": digest})


def find_backup(manifest: Optional[Dict[str, Any]], original: Path) -> Optional[Dict[str, Any]]:
    if not manifest:
        return None
    for entry in manifest.get("backups", []):
        if entry.get("original") == str(original):
            return entry
    return None


def record_sudoers(manifest: Dict[str, Any], path: Path, content: str) -> None:
    manifest["sudoers"] = {
        "path": str(path),
        "sha256": sha256_bytes(content.encode("utf-8")),
    }


__all__ = [
    "SCHEMA",
    "empty_manifest",
    "file_entry",
    "find_backup",
    "load_manifest",
    "record_backup",
    "record_created_dir",
    "record_extra_dir",
    "record_sudoers",
    "save_manifest",
    "set_manifest_files",
    "utc_now",
]
