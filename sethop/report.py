"""Redacted diagnostics bundle exporter (`sethop report`)."""

from __future__ import annotations

import ipaddress
import json
import os
import platform as _platform
import re
import tarfile
import time
import zipfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import OPENHOP_VERSION, __version__
from .collector import Collector
from .config import ConfigResult, load_config
from .diagnostics import run_diagnostics
from .history import HistoryStore, compute_stats
from .install import verify_install
from .logscan import find_latest_log
from .paths import Paths

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie|x-api-key|api-key)\s*[:=]\s*([^\r\n\"']+)"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(bearer|token|api_?key|secret|password|passwd|webhook_url|client_secret)\s*[:=]\s*([^\s,;\"'&]+)"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:]{0,6}\b")
_SECRET_DICT_KEYS = re.compile(
    r"(secret|token|password|passwd|api_?key|authorization|cookie|bearer|credential|webhook_url)",
    re.IGNORECASE,
)


def _mask_ip(raw: str, mode: str) -> str:
    if mode == "none":
        return raw
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return raw
    if isinstance(addr, ipaddress.IPv4Address):
        if mode == "full":
            return "<redacted-ipv4>"
        octets = raw.split(".")
        return f"{octets[0]}.{octets[1]}.x.x"
    if mode == "full":
        return "<redacted-ipv6>"
    # Keep first two hextets for prefix debugging without leaking full host.
    exploded = addr.exploded.split(":")
    return f"{exploded[0]}:{exploded[1]}::/32"


def _scrub_url(match: re.Match) -> str:
    url = match.group(0)
    # Strip query strings and fragments always.
    base = url.split("#", 1)[0]
    if "?" in base:
        base = base.split("?", 1)[0] + "?<redacted>"
    # Strip userinfo if present.
    base = re.sub(r"^(https?://)[^/@]+@", r"\1***@", base)
    # Redact webhook/token paths.
    low = base.lower()
    if any(tok in low for tok in ("webhook", "hooks/", "discord.com/api", "hooks.slack.com", "token")):
        parts = base.split("/")
        if len(parts) > 4:
            base = "/".join(parts[:4] + ["<redacted>"])
    return base


def redact_text(
    text: str,
    home: Optional[Path] = None,
    username: Optional[str] = None,
    redact_ips: str = "partial",
    extra_secrets: Sequence[str] = (),
) -> str:
    """Redact secrets, URLs, query strings, cookies, paths, usernames, and IPs."""
    out = text
    for sec in extra_secrets:
        if sec and len(sec) >= 4:
            out = out.replace(sec, "<redacted>")
    out = _URL_RE.sub(_scrub_url, out)
    out = _AUTH_HEADER_RE.sub(lambda m: f"{m.group(1)}: <redacted>", out)
    out = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}=<redacted>", out)
    if home is not None:
        h_str = str(home)
        if h_str and h_str != "/":
            out = out.replace(h_str, "~")
            out = out.replace(h_str.replace("/", "\\"), "~")
    if username and len(username) >= 2 and username.lower() not in ("root", "user", "home"):
        out = re.sub(rf"\b{re.escape(username)}\b", "<user>", out)
    if redact_ips in ("partial", "full"):
        out = _IPV4_RE.sub(lambda m: _mask_ip(m.group(0), redact_ips), out)
        out = _IPV6_RE.sub(lambda m: _mask_ip(m.group(0), redact_ips), out)
    return out


def redact_obj(
    obj: Any,
    home: Optional[Path] = None,
    username: Optional[str] = None,
    redact_ips: str = "partial",
    extra_secrets: Sequence[str] = (),
    _key: str = "",
) -> Any:
    """Recursively redact a JSON-compatible object."""
    if _key and _SECRET_DICT_KEYS.search(_key):
        if isinstance(obj, str) and not obj:
            return ""
        return "<redacted>"
    if isinstance(obj, dict):
        return {
            str(k): redact_obj(
                v,
                home=home,
                username=username,
                redact_ips=redact_ips,
                extra_secrets=extra_secrets,
                _key=str(k),
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [
            redact_obj(
                item,
                home=home,
                username=username,
                redact_ips=redact_ips,
                extra_secrets=extra_secrets,
                _key=_key,
            )
            for item in obj
        ]
    if isinstance(obj, str):
        return redact_text(
            obj,
            home=home,
            username=username,
            redact_ips=redact_ips,
            extra_secrets=extra_secrets,
        )
    return obj


def _collect_env_secret_values(cfg: ConfigResult, env: Mapping[str, str]) -> List[str]:
    """Gather configured webhook env-var values so they are scrubbed verbatim if they appear."""
    secrets: List[str] = []
    for key in ("ntfy_url_env", "discord_webhook_env", "slack_webhook_env"):
        var_name = str(cfg.get("notifications", key, "") or "").strip()
        if var_name and env.get(var_name):
            secrets.append(env[var_name])
    return secrets


def _read_tail_lines(path: Optional[Path], max_lines: int = 200, max_bytes: int = 65536) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        size = path.stat().st_size
        read_len = min(size, max_bytes)
        with path.open("rb") as fh:
            if size > read_len:
                fh.seek(size - read_len)
            raw = fh.read(read_len)
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if size > read_len and lines:
            lines = lines[1:]
        return "\n".join(lines[-max_lines:])
    except OSError:
        return ""


def _write_archive(output_path: Path, files: Mapping[str, bytes]) -> str:
    """Write bundle files as .tar.gz or .zip based on filename suffix."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    name = output_path.name.lower()
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        with tarfile.open(output_path, "w:gz") as tf:
            for rel, data in sorted(files.items()):
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mtime = int(time.time())
                info.mode = 0o644
                tf.addfile(info, BytesIO(data))
        return "tar.gz"
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(files.items()):
            zf.writestr(rel, data)
    return "zip"


def build_report(
    paths: Paths,
    output_path: Optional[Path] = None,
    config: Optional[ConfigResult] = None,
    snapshot: Optional[Dict[str, Any]] = None,
    diagnostics_data: Optional[Dict[str, Any]] = None,
    include_logs: bool = True,
    redact_ips: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    log_tail_lines: int = 200,
    extra_secrets: Sequence[str] = (),
) -> Dict[str, Any]:
    """Build and write a redacted diagnostics archive (never uploads automatically)."""
    env_map = dict(os.environ if env is None else env)
    cfg = config or load_config(paths=paths, env=env_map)
    ip_mode = redact_ips or str(cfg.get("diagnostics", "redact_ips", "partial"))
    if ip_mode not in ("none", "partial", "full"):
        ip_mode = "partial"

    username = env_map.get("USER") or env_map.get("USERNAME") or paths.home.name
    secrets = list(extra_secrets) + _collect_env_secret_values(cfg, env_map)

    if output_path is None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        output_path = Path.cwd() / f"sethop-report-{stamp}.zip"
    else:
        output_path = Path(output_path)

    # Gather snapshot without stealing writer lock if not provided.
    if snapshot is None:
        with Collector(paths=paths, config=cfg, env=env_map, acquire_lock=True) as collector:
            snapshot = collector.refresh(force_egress=False).to_dict()

    if diagnostics_data is None:
        diagnostics_data = run_diagnostics(
            paths,
            proxy_host=str(cfg.get("collector", "proxy_host", "127.0.0.1")),
            proxy_port=int(cfg.get("collector", "proxy_port", 40000)),
            timeout=float(cfg.get("diagnostics", "timeout", 10.0)),
            endpoint_samples=int(cfg.get("diagnostics", "endpoint_samples", 3)),
            env=env_map,
        )

    verify_ok, verify_issues = verify_install(paths)
    store = HistoryStore(
        path=paths.history_file,
        enabled=True,
        retention_days=int(cfg.get("history", "retention_days", 30)),
        writable=False,
    )
    events = store.read_events()
    stats = compute_stats(events, reset_time_utc=str(cfg.get("quota", "reset_time_utc", "01:05")))

    meta = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "sethop_version": __version__,
        "pinned_openhop_version": OPENHOP_VERSION,
        "platform": paths.platform,
        "os": _platform.platform(),
        "python": _platform.python_version(),
        "manifest_verify": {"ok": verify_ok, "issues": verify_issues},
    }

    def _json_bytes(obj: Any) -> bytes:
        clean = redact_obj(obj, home=paths.home, username=username, redact_ips=ip_mode, extra_secrets=secrets)
        return (json.dumps(clean, indent=2, sort_keys=True) + "\n").encode("utf-8")

    bundle_files: Dict[str, bytes] = {
        "meta.json": _json_bytes(meta),
        "config.json": _json_bytes(cfg.effective(redact=True)),
        "snapshot.json": _json_bytes(snapshot),
        "diagnostics.json": _json_bytes(diagnostics_data),
        "history_stats.json": _json_bytes(stats),
    }

    included_logs: List[str] = []
    if include_logs:
        latest_log = find_latest_log(paths.opencode_log_dir)
        raw_tail = _read_tail_lines(latest_log, max_lines=log_tail_lines)
        if raw_tail:
            scrubbed = redact_text(
                raw_tail,
                home=paths.home,
                username=username,
                redact_ips=ip_mode,
                extra_secrets=secrets,
            )
            bundle_files["logs/opencode-tail.log"] = (scrubbed + "\n").encode("utf-8")
            included_logs.append("logs/opencode-tail.log")
        if paths.install_log_file.is_file():
            raw_inst = _read_tail_lines(paths.install_log_file, max_lines=log_tail_lines)
            if raw_inst:
                scrubbed_inst = redact_text(
                    raw_inst,
                    home=paths.home,
                    username=username,
                    redact_ips=ip_mode,
                    extra_secrets=secrets,
                )
                bundle_files["logs/install-tail.log"] = (scrubbed_inst + "\n").encode("utf-8")
                included_logs.append("logs/install-tail.log")

    privacy = {
        "uploaded": False,
        "ip_redaction": ip_mode,
        "redacted_fields": [
            "webhook URLs and tokens",
            "API keys, bearer tokens, cookies, Authorization headers",
            "URL query strings and credentials",
            "home directory paths and username",
            f"IP addresses ({ip_mode})",
        ],
        "included_files": sorted(bundle_files.keys()),
        "included_logs": included_logs,
    }
    bundle_files["privacy.json"] = (json.dumps(privacy, indent=2, sort_keys=True) + "\n").encode("utf-8")

    fmt = _write_archive(output_path, bundle_files)
    return {
        "path": str(output_path),
        "format": fmt,
        "files": sorted(bundle_files.keys()),
        "privacy": privacy,
    }


__all__ = [
    "build_report",
    "redact_obj",
    "redact_text",
]
