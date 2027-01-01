"""Configuration loading, profile merging, validation, and secret redaction."""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from .paths import Paths
from .toml_compat import TOMLDecodeError, load_file

VALID_THEMES = ("dark", "light", "high-contrast", "mono")
VALID_REDACT_MODES = ("none", "partial", "full")
VALID_ROUTER_BACKENDS = ("warp", "proxy", "pool")
VALID_POOL_STRATEGIES = ("priority", "round_robin", "least_latency")
VALID_NOTIFY_EVENTS = (
    "quota_hit",
    "hop_failed",
    "service_down",
    "heal_failed",
    "heal_recovered",
)
RESET_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

DEFAULT_KEYMAP: Dict[str, str] = {
    "hop": "h",
    "doctor": "d",
    "diagnostics": "D",
    "report": "E",
    "toggle": "t",
    "connect": "c",
    "disconnect": "s",
    "fix_proxy": "f",
    "start_services": "1",
    "stop_services": "0",
    "refresh": "r",
    "logs": "l",
    "output": "o",
    "help": "?",
    "pause": "p",
    "quit": "q",
    "follow": "F",
    "search": "/",
    "copy": "y",
    "analytics": "a",
}

DEFAULT_QUOTA_PATTERNS: List[str] = [
    r"free usage limit",
    r"quota\s*(exceeded|limit|hit|reached)",
    r"\bquota\b",
]

DEFAULT_CONFIG: Dict[str, Any] = {
    "ui": {
        "theme": "dark",
        "color": True,
        "compact": False,
        "panel_focus": "warp",
    },
    "keys": dict(DEFAULT_KEYMAP),
    "collector": {
        "refresh_interval": 2.0,
        "egress_ttl": 30.0,
        "proxy_host": "127.0.0.1",
        "proxy_port": 40000,
        "probe_timeout": 4.0,
        "egress_timeout": 3.0,
        "max_workers": 6,
    },
    "history": {
        "enabled": True,
        "max_bytes": 10 * 1024 * 1024,
        "max_files": 5,
        "retention_days": 30,
        "log_seed_bytes": 524288,
    },
    "quota": {
        "reset_time_utc": "01:05",
        "patterns": list(DEFAULT_QUOTA_PATTERNS),
    },
    "heal": {
        "enabled": True,
        "cooldown_seconds": 120,
        "max_attempts_per_hour": 3,
        "proxy_down_samples": 3,
        "service_down_samples": 3,
        "flap_threshold": 4,
        "flap_window_seconds": 300,
        "hop_max_retries": 5,
        "hop_backoff_base": 1.0,
        "hop_backoff_cap": 10.0,
        "skip_while_paused": True,
    },
    "router": {
        "backend": "warp",
        "proxy_url": "",
        "rootless": False,
        "native_hop": True,
        "verify_opencode": True,
        "auto_resume": True,
        "connect_timeout": 18.0,
        "poll_interval": 1.5,
        "cooldown_seconds": 45,
        "hunt_gap_seconds": 5,
    },
    "proxy": {
        "enabled": False,
        "listen_host": "127.0.0.1",
        "listen_port": 41987,
        "reverse_port": 0,
        "reverse_upstream": "https://opencode.ai",
        "retry_statuses": [429, 403],
        "max_retries": 2,
        "max_body_bytes": 10485760,
    },
    "pool": {
        "strategy": "priority",
        "health_interval": 30.0,
        "include_warp": True,
        "endpoints": ["warp"],
        "nodes": {},
    },
    "notifications": {
        "enabled": False,
        "desktop": False,
        "cooldown_seconds": 60,
        "events": list(VALID_NOTIFY_EVENTS),
        "ntfy_url_env": "",
        "discord_webhook_env": "",
        "slack_webhook_env": "",
    },
    "diagnostics": {
        "timeout": 10.0,
        "endpoint_samples": 3,
        "redact_ips": "partial",
    },
    "updates": {
        "release_base_url": "",
        "check_on_start": False,
    },
    "desktop": {
        "enabled": True,
        "binary_path": "",
        "install_commands": True,
        "auto_restart_on_toggle": False,
    },
}

KNOWN_SECTIONS = frozenset(DEFAULT_CONFIG.keys()) | frozenset({"profiles"})

_SECRET_KEY_RE = re.compile(
    r"(secret|token|password|passwd|api_?key|authorization|bearer|credential|webhook_url)",
    re.IGNORECASE,
)


@dataclass
class ConfigResult:
    data: Dict[str, Any]
    source_path: Path
    source_exists: bool
    profile: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def get(self, section: str, key: str, default: Any = None) -> Any:
        sec = self.data.get(section)
        if isinstance(sec, dict) and key in sec:
            return sec[key]
        return default

    def effective(self, redact: bool = True) -> Dict[str, Any]:
        out = copy.deepcopy(self.data)
        return redact_mapping(out) if redact else out


def default_config() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_CONFIG)


def deep_merge(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


_PROXY_URL_PREFIXES = ("http://", "https://", "socks5://", "socks5h://")


def _redact_url(value: str) -> str:
    if not value.startswith(_PROXY_URL_PREFIXES):
        return value
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "<redacted-url>"
    netloc = parsed.netloc
    if "@" in netloc:
        _, host = netloc.rsplit("@", 1)
        netloc = f"***@{host}"
    query = "<redacted>" if parsed.query else ""
    path = parsed.path
    if any(tok in path.lower() for tok in ("webhook", "hooks/", "token")):
        parts = path.split("/")
        if len(parts) > 2:
            path = "/".join(parts[:2] + ["<redacted>"])
    return urlunsplit((parsed.scheme, netloc, path, query, ""))


def redact_value(key: str, value: Any) -> Any:
    if _SECRET_KEY_RE.search(key):
        if isinstance(value, str) and not value:
            return ""
        return "<redacted>"
    if isinstance(value, str) and value.startswith(_PROXY_URL_PREFIXES):
        return _redact_url(value)
    if isinstance(value, dict):
        return redact_mapping(value)
    if isinstance(value, list):
        return [redact_value(key, item) for item in value]
    return value


def redact_mapping(data: Mapping[str, Any]) -> Dict[str, Any]:
    return {str(k): redact_value(str(k), v) for k, v in data.items()}


def _find_key_line(raw_lines: List[str], section: str, key: str) -> Optional[int]:
    """Best-effort line lookup for validation diagnostics."""
    cur_section = ""
    key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
    header_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    for idx, line in enumerate(raw_lines, start=1):
        hm = header_re.match(line)
        if hm:
            cur_section = hm.group(1).strip()
            continue
        if cur_section == section and key_re.match(line):
            return idx
    return None


def _fmt_err(source: Path, section: str, key: Optional[str], message: str, raw_lines: List[str]) -> str:
    loc = str(source)
    line = _find_key_line(raw_lines, section, key) if key else None
    if line is not None:
        loc = f"{loc}:{line}"
    if key:
        return f"{loc} [{section}].{key}: {message}"
    return f"{loc} [{section}]: {message}"


def _coerce_bool_env(raw: str) -> Optional[bool]:
    low = raw.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return None


def _apply_env_overrides(
    data: Dict[str, Any],
    env: Mapping[str, str],
    warnings: List[str],
) -> None:
    if env.get("NO_COLOR") is not None:
        data["ui"]["color"] = False
    if "SETHOP_NO_COLOR" in env:
        b = _coerce_bool_env(env["SETHOP_NO_COLOR"])
        if b is not None:
            data["ui"]["color"] = not b
    if env.get("SETHOP_THEME"):
        data["ui"]["theme"] = env["SETHOP_THEME"].strip().lower()
    if "SETHOP_REFRESH_INTERVAL" in env and env["SETHOP_REFRESH_INTERVAL"].strip():
        try:
            data["collector"]["refresh_interval"] = float(env["SETHOP_REFRESH_INTERVAL"])
        except ValueError:
            warnings.append(
                f"invalid SETHOP_REFRESH_INTERVAL={env['SETHOP_REFRESH_INTERVAL']!r}; ignored"
            )
    if "SETHOP_HISTORY_ENABLED" in env:
        b = _coerce_bool_env(env["SETHOP_HISTORY_ENABLED"])
        if b is not None:
            data["history"]["enabled"] = b
        else:
            warnings.append(f"invalid SETHOP_HISTORY_ENABLED={env['SETHOP_HISTORY_ENABLED']!r}; ignored")
    if env.get("SETHOP_QUOTA_RESET_UTC"):
        data["quota"]["reset_time_utc"] = env["SETHOP_QUOTA_RESET_UTC"].strip()
    if "SETHOP_HEAL_ENABLED" in env:
        b = _coerce_bool_env(env["SETHOP_HEAL_ENABLED"])
        if b is not None:
            data["heal"]["enabled"] = b
        else:
            warnings.append(f"invalid SETHOP_HEAL_ENABLED={env['SETHOP_HEAL_ENABLED']!r}; ignored")
    if "SETHOP_NOTIFY_ENABLED" in env:
        b = _coerce_bool_env(env["SETHOP_NOTIFY_ENABLED"])
        if b is not None:
            data["notifications"]["enabled"] = b
        else:
            warnings.append(f"invalid SETHOP_NOTIFY_ENABLED={env['SETHOP_NOTIFY_ENABLED']!r}; ignored")
    if env.get("SETHOP_RELEASE_BASE"):
        data["updates"]["release_base_url"] = env["SETHOP_RELEASE_BASE"].strip()
    if env.get("SETHOP_BACKEND"):
        data["router"]["backend"] = env["SETHOP_BACKEND"].strip().lower()
    if "SETHOP_PROXY_URL" in env and env["SETHOP_PROXY_URL"].strip():
        data["router"]["proxy_url"] = env["SETHOP_PROXY_URL"].strip()
    if "SETHOP_ROOTLESS" in env:
        b = _coerce_bool_env(env["SETHOP_ROOTLESS"])
        if b is not None:
            data["router"]["rootless"] = b
        else:
            warnings.append(f"invalid SETHOP_ROOTLESS={env['SETHOP_ROOTLESS']!r}; ignored")


def _apply_cli_overrides(data: Dict[str, Any], cli_overrides: Optional[Mapping[str, Any]]) -> None:
    if not cli_overrides:
        return
    for section, values in cli_overrides.items():
        if isinstance(values, Mapping) and isinstance(data.get(section), dict):
            for k, v in values.items():
                if v is not None:
                    data[section][k] = copy.deepcopy(v)


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _validate_section_types(
    data: Dict[str, Any],
    source: Path,
    raw_lines: List[str],
    errors: List[str],
    warnings: List[str],
) -> None:
    def check_bool(sec: str, key: str) -> None:
        v = data[sec][key]
        if not isinstance(v, bool):
            errors.append(_fmt_err(source, sec, key, f"expected boolean, got {type(v).__name__}", raw_lines))
            data[sec][key] = copy.deepcopy(DEFAULT_CONFIG[sec][key])

    def check_num_range(sec: str, key: str, lo: float, hi: Optional[float] = None, integer: bool = False) -> None:
        v = data[sec][key]
        ok_type = _is_int(v) if integer else _is_number(v)
        if not ok_type:
            expected = "integer" if integer else "number"
            errors.append(_fmt_err(source, sec, key, f"expected {expected}, got {type(v).__name__}", raw_lines))
            data[sec][key] = copy.deepcopy(DEFAULT_CONFIG[sec][key])
            return
        if v < lo or (hi is not None and v > hi):
            bound = f"{lo}..{hi}" if hi is not None else f">= {lo}"
            errors.append(_fmt_err(source, sec, key, f"value {v!r} out of range ({bound})", raw_lines))
            data[sec][key] = copy.deepcopy(DEFAULT_CONFIG[sec][key])

    def check_str(sec: str, key: str) -> None:
        v = data[sec][key]
        if not isinstance(v, str):
            errors.append(_fmt_err(source, sec, key, f"expected string, got {type(v).__name__}", raw_lines))
            data[sec][key] = copy.deepcopy(DEFAULT_CONFIG[sec][key])

    # ui
    check_str("ui", "theme")
    if data["ui"]["theme"] not in VALID_THEMES:
        errors.append(
            _fmt_err(source, "ui", "theme", f"must be one of {', '.join(VALID_THEMES)}", raw_lines)
        )
        data["ui"]["theme"] = DEFAULT_CONFIG["ui"]["theme"]
    check_bool("ui", "color")
    check_bool("ui", "compact")
    check_str("ui", "panel_focus")

    # keys
    keys = data.get("keys")
    if not isinstance(keys, dict):
        errors.append(_fmt_err(source, "keys", None, "expected table", raw_lines))
        data["keys"] = dict(DEFAULT_KEYMAP)
    else:
        seen: Dict[str, str] = {}
        for action, key_val in list(keys.items()):
            if not isinstance(key_val, str) or not key_val:
                errors.append(_fmt_err(source, "keys", action, "key binding must be a non-empty string", raw_lines))
                if action in DEFAULT_KEYMAP:
                    keys[action] = DEFAULT_KEYMAP[action]
                continue
            if action not in DEFAULT_KEYMAP:
                warnings.append(f"{source} [keys].{action}: unknown action key (ignored)")
                continue
            if key_val in seen:
                errors.append(
                    _fmt_err(
                        source,
                        "keys",
                        action,
                        f"key {key_val!r} collides with action {seen[key_val]!r}",
                        raw_lines,
                    )
                )
            else:
                seen[key_val] = action

    # collector
    check_num_range("collector", "refresh_interval", 1.0, 30.0)
    check_num_range("collector", "egress_ttl", 5.0, 3600.0)
    check_str("collector", "proxy_host")
    check_num_range("collector", "proxy_port", 1, 65535, integer=True)
    check_num_range("collector", "probe_timeout", 0.5, 30.0)
    check_num_range("collector", "egress_timeout", 0.5, 30.0)
    check_num_range("collector", "max_workers", 1, 16, integer=True)

    # history
    check_bool("history", "enabled")
    check_num_range("history", "max_bytes", 1024, None, integer=True)
    check_num_range("history", "max_files", 1, 100, integer=True)
    check_num_range("history", "retention_days", 1, 3650, integer=True)
    check_num_range("history", "log_seed_bytes", 0, 64 * 1024 * 1024, integer=True)

    # quota
    check_str("quota", "reset_time_utc")
    if not RESET_TIME_RE.match(data["quota"]["reset_time_utc"]):
        errors.append(
            _fmt_err(source, "quota", "reset_time_utc", "expected HH:MM in 24-hour UTC format", raw_lines)
        )
        data["quota"]["reset_time_utc"] = DEFAULT_CONFIG["quota"]["reset_time_utc"]
    pats = data["quota"]["patterns"]
    if not isinstance(pats, list) or not all(isinstance(p, str) for p in pats):
        errors.append(_fmt_err(source, "quota", "patterns", "expected array of regex strings", raw_lines))
        data["quota"]["patterns"] = list(DEFAULT_QUOTA_PATTERNS)
    else:
        for pat in pats:
            try:
                re.compile(pat)
            except re.error as exc:
                errors.append(_fmt_err(source, "quota", "patterns", f"invalid regex {pat!r}: {exc}", raw_lines))
                data["quota"]["patterns"] = list(DEFAULT_QUOTA_PATTERNS)
                break

    # heal
    check_bool("heal", "enabled")
    check_num_range("heal", "cooldown_seconds", 10, None, integer=True)
    check_num_range("heal", "max_attempts_per_hour", 1, None, integer=True)
    check_num_range("heal", "proxy_down_samples", 1, None, integer=True)
    check_num_range("heal", "service_down_samples", 1, None, integer=True)
    check_num_range("heal", "flap_threshold", 2, None, integer=True)
    check_num_range("heal", "flap_window_seconds", 30, None, integer=True)
    check_num_range("heal", "hop_max_retries", 1, 20, integer=True)
    check_num_range("heal", "hop_backoff_base", 0.5, 60.0)
    check_num_range("heal", "hop_backoff_cap", 1.0, 600.0)
    check_bool("heal", "skip_while_paused")

    # router
    check_str("router", "backend")
    if data["router"]["backend"] not in VALID_ROUTER_BACKENDS:
        errors.append(
            _fmt_err(
                source,
                "router",
                "backend",
                f"must be one of {', '.join(VALID_ROUTER_BACKENDS)}",
                raw_lines,
            )
        )
        data["router"]["backend"] = DEFAULT_CONFIG["router"]["backend"]
    check_str("router", "proxy_url")
    if data["router"]["proxy_url"] and not data["router"]["proxy_url"].startswith(_PROXY_URL_PREFIXES):
        errors.append(
            _fmt_err(
                source,
                "router",
                "proxy_url",
                "must start with http://, https://, socks5://, or socks5h://",
                raw_lines,
            )
        )
        data["router"]["proxy_url"] = ""
    check_bool("router", "rootless")
    check_bool("router", "native_hop")
    check_bool("router", "verify_opencode")
    check_bool("router", "auto_resume")
    check_num_range("router", "connect_timeout", 3.0, 120.0)
    check_num_range("router", "poll_interval", 0.5, 30.0)
    check_num_range("router", "cooldown_seconds", 5, 600, integer=True)
    check_num_range("router", "hunt_gap_seconds", 1, 120, integer=True)

    # proxy
    check_bool("proxy", "enabled")
    check_str("proxy", "listen_host")
    check_num_range("proxy", "listen_port", 0, 65535, integer=True)
    check_num_range("proxy", "reverse_port", 0, 65535, integer=True)
    check_str("proxy", "reverse_upstream")
    if data["proxy"]["reverse_upstream"] and not (
        data["proxy"]["reverse_upstream"].startswith("http://")
        or data["proxy"]["reverse_upstream"].startswith("https://")
    ):
        errors.append(
            _fmt_err(source, "proxy", "reverse_upstream", "must start with http:// or https://", raw_lines)
        )
        data["proxy"]["reverse_upstream"] = DEFAULT_CONFIG["proxy"]["reverse_upstream"]
    rs = data["proxy"]["retry_statuses"]
    if not isinstance(rs, list) or not all(_is_int(s) and 100 <= s <= 599 for s in rs):
        errors.append(
            _fmt_err(source, "proxy", "retry_statuses", "expected array of HTTP status integers", raw_lines)
        )
        data["proxy"]["retry_statuses"] = list(DEFAULT_CONFIG["proxy"]["retry_statuses"])
    check_num_range("proxy", "max_retries", 0, 10, integer=True)
    check_num_range("proxy", "max_body_bytes", 1024, 128 * 1024 * 1024, integer=True)

    # pool
    check_str("pool", "strategy")
    if data["pool"]["strategy"] not in VALID_POOL_STRATEGIES:
        errors.append(
            _fmt_err(
                source,
                "pool",
                "strategy",
                f"must be one of {', '.join(VALID_POOL_STRATEGIES)}",
                raw_lines,
            )
        )
        data["pool"]["strategy"] = DEFAULT_CONFIG["pool"]["strategy"]
    check_num_range("pool", "health_interval", 5.0, 3600.0)
    check_bool("pool", "include_warp")
    eps = data["pool"]["endpoints"]
    if not isinstance(eps, list) or not all(isinstance(x, str) and x.strip() for x in eps):
        errors.append(_fmt_err(source, "pool", "endpoints", "expected array of endpoint names", raw_lines))
        data["pool"]["endpoints"] = list(DEFAULT_CONFIG["pool"]["endpoints"])
    ep_tables = data["pool"].get("nodes")
    if not isinstance(ep_tables, dict):
        errors.append(_fmt_err(source, "pool", "nodes", "expected table", raw_lines))
        data["pool"]["nodes"] = {}
    else:
        for ep_name, ep_cfg in list(ep_tables.items()):
            if not isinstance(ep_cfg, dict):
                errors.append(
                    _fmt_err(source, "pool", f"nodes.{ep_name}", "expected table", raw_lines)
                )
                continue
            ep_url = ep_cfg.get("url", "")
            if not isinstance(ep_url, str) or (ep_url and not ep_url.startswith(_PROXY_URL_PREFIXES)):
                errors.append(
                    _fmt_err(
                        source,
                        "pool",
                        f"nodes.{ep_name}.url",
                        "must start with http://, https://, socks5://, or socks5h://",
                        raw_lines,
                    )
                )
            weight = ep_cfg.get("weight", 1)
            if not _is_int(weight) or weight < 1:
                errors.append(
                    _fmt_err(source, "pool", f"nodes.{ep_name}.weight", "expected integer >= 1", raw_lines)
                )

    # notifications
    check_bool("notifications", "enabled")
    check_bool("notifications", "desktop")
    check_num_range("notifications", "cooldown_seconds", 0, None, integer=True)
    ev = data["notifications"]["events"]
    if not isinstance(ev, list) or not all(isinstance(x, str) for x in ev):
        errors.append(_fmt_err(source, "notifications", "events", "expected array of strings", raw_lines))
        data["notifications"]["events"] = list(VALID_NOTIFY_EVENTS)
    else:
        for name in ev:
            if name not in VALID_NOTIFY_EVENTS:
                warnings.append(f"{source} [notifications].events: unknown event {name!r}")
    for env_key in ("ntfy_url_env", "discord_webhook_env", "slack_webhook_env"):
        check_str("notifications", env_key)

    # diagnostics
    check_num_range("diagnostics", "timeout", 1.0, 120.0)
    check_num_range("diagnostics", "endpoint_samples", 1, 20, integer=True)
    check_str("diagnostics", "redact_ips")
    if data["diagnostics"]["redact_ips"] not in VALID_REDACT_MODES:
        errors.append(
            _fmt_err(
                source,
                "diagnostics",
                "redact_ips",
                f"must be one of {', '.join(VALID_REDACT_MODES)}",
                raw_lines,
            )
        )
        data["diagnostics"]["redact_ips"] = DEFAULT_CONFIG["diagnostics"]["redact_ips"]

    # updates
    check_str("updates", "release_base_url")
    check_bool("updates", "check_on_start")

    # desktop
    check_bool("desktop", "enabled")
    check_str("desktop", "binary_path")
    check_bool("desktop", "install_commands")
    check_bool("desktop", "auto_restart_on_toggle")


def _warn_unknown_keys(
    raw: Mapping[str, Any],
    source: Path,
    warnings: List[str],
    prefix: str = "",
) -> None:
    for key, val in raw.items():
        if not prefix and key == "profiles":
            if not isinstance(val, Mapping):
                warnings.append(f"{source} [profiles]: expected table of named profiles")
                continue
            for prof_name, prof_val in val.items():
                if not isinstance(prof_val, Mapping):
                    warnings.append(f"{source} [profiles.{prof_name}]: expected table")
                    continue
                _warn_unknown_keys(prof_val, source, warnings, prefix=f"profiles.{prof_name}.")
            continue

        if key not in DEFAULT_CONFIG:
            warnings.append(f"{source} [{prefix}{key}]: unknown section (ignored)")
            continue
        if not isinstance(val, Mapping):
            continue
        if key == "keys":
            continue  # validated in _validate_section_types
        known_keys = set(DEFAULT_CONFIG[key].keys())
        for sub_key, sub_val in val.items():
            if key == "pool" and sub_key == "nodes" and isinstance(sub_val, Mapping):
                # Allow [pool.nodes.<name>] sub-tables.
                continue
            if sub_key not in known_keys:
                warnings.append(f"{source} [{prefix}{key}].{sub_key}: unknown key (ignored)")


def load_config(
    paths: Optional[Paths] = None,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    cli_overrides: Optional[Mapping[str, Any]] = None,
) -> ConfigResult:
    """Load effective configuration with precedence:

    CLI overrides > environment > profile > file > defaults.

    Never raises on malformed config files; errors and warnings are returned
    in the ``ConfigResult`` so callers (especially the TUI) can degrade safely.
    """
    env_map = dict(os.environ if env is None else env)
    resolved_paths = paths or Paths.resolve(env=env_map, config_path=config_path)
    source = Path(config_path) if config_path is not None else resolved_paths.config_file
    selected_profile = profile if profile is not None else (env_map.get("SETHOP_PROFILE") or None)
    if selected_profile is not None:
        selected_profile = selected_profile.strip() or None

    data = default_config()
    warnings: List[str] = []
    errors: List[str] = []
    raw_lines: List[str] = []
    source_exists = False

    if source.is_file():
        source_exists = True
        try:
            raw_text = source.read_text(encoding="utf-8")
            raw_lines = raw_text.splitlines()
            parsed = load_file(source)
        except TOMLDecodeError as exc:
            loc = f"{source}:{exc.lineno}" if exc.lineno is not None else str(source)
            errors.append(f"{loc}: {exc.raw_msg}")
            parsed = {}
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{source}: could not read config file: {exc}")
            parsed = {}

        if parsed:
            _warn_unknown_keys(parsed, source, warnings)
            base_overlay = {k: v for k, v in parsed.items() if k in DEFAULT_CONFIG and isinstance(v, Mapping)}
            data = deep_merge(data, base_overlay)

            profiles_table = parsed.get("profiles")
            if selected_profile:
                if isinstance(profiles_table, Mapping) and isinstance(profiles_table.get(selected_profile), Mapping):
                    prof_overlay = {
                        k: v
                        for k, v in profiles_table[selected_profile].items()
                        if k in DEFAULT_CONFIG and isinstance(v, Mapping)
                    }
                    data = deep_merge(data, prof_overlay)
                else:
                    warnings.append(f"{source}: profile {selected_profile!r} not found")
    elif config_path is not None:
        errors.append(f"{source}: config file not found")
    elif selected_profile:
        warnings.append(f"profile {selected_profile!r} requested, but no config file found at {source}")

    _apply_env_overrides(data, env_map, warnings)
    _apply_cli_overrides(data, cli_overrides)
    _validate_section_types(data, source, raw_lines, errors, warnings)

    return ConfigResult(
        data=data,
        source_path=source,
        source_exists=source_exists,
        profile=selected_profile,
        warnings=warnings,
        errors=errors,
    )


__all__ = [
    "ConfigResult",
    "DEFAULT_CONFIG",
    "DEFAULT_KEYMAP",
    "DEFAULT_QUOTA_PATTERNS",
    "KNOWN_SECTIONS",
    "VALID_NOTIFY_EVENTS",
    "VALID_POOL_STRATEGIES",
    "VALID_REDACT_MODES",
    "VALID_ROUTER_BACKENDS",
    "VALID_THEMES",
    "deep_merge",
    "default_config",
    "load_config",
    "redact_mapping",
    "redact_value",
]
