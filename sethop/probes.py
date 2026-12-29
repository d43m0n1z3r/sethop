"""Injectable, timeout-bounded probes for WARP, proxy, services, mode, and guard state."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .paths import Paths
from .util import CommandResult, run_cmd

IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,}[0-9a-fA-F:]{0,6}\b")

RunnerFn = Callable[..., CommandResult]
ConnectorFn = Callable[[Tuple[str, int], float], object]
EgressFetcherFn = Callable[[str, bool, float], Tuple[str, Optional[int]]]


@dataclass
class ServiceInfo:
    key: str
    label: str
    state: str  # active, inactive, failed, activating, not_found, unavailable, unknown
    note: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "key": self.key,
            "label": self.label,
            "state": self.state,
            "note": self.note,
        }


@dataclass
class ResolvedPaths:
    warp_cli: Optional[Path] = None
    hop_bin: Optional[Path] = None
    doctor_bin: Optional[Path] = None
    toggle_script: Optional[Path] = None
    openhop_shim: Optional[Path] = None
    openhop_exe: Optional[Path] = None
    opencode_log_dir: Optional[Path] = None
    launchd_plist: Optional[Path] = None
    guard_state_file: Optional[Path] = None


@dataclass
class WarpStatusResult:
    status: str
    detail: str
    parsed_ip: str = ""


@dataclass
class EgressResult:
    ip: str = ""
    meta: str = ""
    latency_ms: Optional[int] = None
    warp_flag: str = ""
    colo: str = ""


@dataclass
class GuardStateResult:
    hops: Optional[int] = None
    burnt_count: Optional[int] = None
    burnt_entries: Tuple[str, ...] = ()


def _find_binary(
    name: str,
    fallbacks: Sequence[Path],
    search_path: Optional[str] = None,
) -> Optional[Path]:
    found = shutil.which(name, path=search_path)
    if found:
        return Path(found)
    for cand in fallbacks:
        if cand.exists():
            return cand
    return None


def resolve_runtime_paths(
    paths: Paths,
    script_dir: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> ResolvedPaths:
    env_map = os.environ if env is None else env
    search_path = env_map.get("PATH")
    home = paths.home
    sdir = Path(script_dir) if script_dir is not None else Path.cwd()

    if paths.platform == "windows":
        local = paths.local_appdata or (home / "AppData" / "Local")
        prog = Path(env_map.get("ProgramFiles", r"C:\Program Files"))
        exe_candidates = [
            local / "sethop" / "openhop.exe",
            local / "openhop-setup" / "openhop.exe",
        ]
        openhop_exe = next((p for p in exe_candidates if p.exists()), exe_candidates[0])
        warp_cli = _find_binary(
            "warp-cli.exe",
            [
                local / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
                prog / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe",
            ],
            search_path=search_path,
        )
        hop_bin = openhop_exe if openhop_exe.exists() else None
        doctor_bin = openhop_exe if openhop_exe.exists() else None
        toggle_candidates = [
            sdir.parent / "installers" / "toggle.ps1",
            sdir / "toggle.ps1",
            local / "sethop" / "toggle.ps1",
            local / "openhop-setup" / "toggle.ps1",
        ]
        return ResolvedPaths(
            warp_cli=warp_cli,
            hop_bin=hop_bin,
            doctor_bin=doctor_bin,
            toggle_script=next((c for c in toggle_candidates if c.exists()), None),
            openhop_shim=None,
            openhop_exe=openhop_exe,
            opencode_log_dir=paths.opencode_log_dir,
            launchd_plist=paths.launchd_plist,
            guard_state_file=paths.guard_state_file,
        )

    warp_cli = _find_binary(
        "warp-cli",
        [
            Path("/usr/bin/warp-cli"),
            Path("/usr/local/bin/warp-cli"),
            Path("/opt/homebrew/bin/warp-cli"),
        ],
        search_path=search_path,
    )
    hop_bin = _find_binary(
        "opencode-unlimited-hop",
        [home / ".local" / "bin" / "opencode-unlimited-hop"],
        search_path=search_path,
    )
    doctor_bin = _find_binary(
        "opencode-unlimited-doctor",
        [home / ".local" / "bin" / "opencode-unlimited-doctor"],
        search_path=search_path,
    )
    toggle_candidates = [
        sdir.parent / "installers" / "toggle.sh",
        sdir / "toggle.sh",
        paths.share_dir / "toggle.sh",
        paths.share_dir / "installers" / "toggle.sh",
        paths.legacy_setup_dir / "installers" / "toggle.sh",
        paths.openhop_data_dir / "toggle.sh",
    ]
    return ResolvedPaths(
        warp_cli=warp_cli,
        hop_bin=hop_bin,
        doctor_bin=doctor_bin,
        toggle_script=next((c for c in toggle_candidates if c.exists()), None),
        openhop_shim=paths.opencode_shim,
        openhop_exe=None,
        opencode_log_dir=paths.opencode_log_dir,
        launchd_plist=paths.launchd_plist,
        guard_state_file=paths.guard_state_file,
    )


def _call_runner(runner: RunnerFn, argv: Sequence[str], timeout: float) -> CommandResult:
    try:
        return runner(list(argv), timeout=timeout)
    except TypeError:
        return runner(list(argv))


def check_mode(
    paths: Paths,
    resolved: ResolvedPaths,
    runner: RunnerFn = run_cmd,
    timeout: float = 4.0,
) -> Tuple[str, str]:
    if paths.platform == "windows":
        exe = resolved.openhop_exe
        rc, out, _, err = _call_runner(
            runner,
            ["tasklist", "/FI", "IMAGENAME eq openhop.exe", "/NH"],
            timeout,
        )
        if err:
            return "unknown", err
        if rc == 0 and "openhop.exe" in out.lower():
            return "unlimited", "openhop.exe running"
        if exe and exe.exists():
            return "account", "openhop.exe stopped"
        return "uninstalled", "openhop.exe not found"

    shim = resolved.openhop_shim or paths.opencode_shim
    real_bin = paths.real_opencode
    if shim and (shim.exists() or shim.is_symlink()):
        try:
            if shim.is_symlink():
                target = os.readlink(shim).lower()
                if any(k in target for k in ("openhop", "zen-lane", "opencode-unlimited")):
                    return "unlimited", f"shim -> {Path(target).name}"
                return "account", "direct link"
            data = shim.read_bytes()[:4096]
            if data.startswith(b"#!"):
                text = data.decode("utf-8", errors="ignore").lower()
                if any(k in text for k in ("sethop-lane", "zen-lane", "opencode-unlimited", "openhop")):
                    return "unlimited", "lane shim"
                return "account", "direct script"
            return "account", "native binary"
        except OSError as exc:
            return "unknown", f"cannot read shim: {exc}"
    if real_bin.exists():
        return "account", "direct opencode binary"
    return "uninstalled", "opencode shim not found"


def check_proxy_port(
    host: str = "127.0.0.1",
    port: int = 40000,
    timeout: float = 0.35,
    connector: Optional[ConnectorFn] = None,
) -> bool:
    try:
        if connector is not None:
            conn = connector((host, port), timeout)
            close = getattr(conn, "close", None)
            if callable(close):
                close()
            return True
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _default_egress_fetch(
    proxy_url: str,
    via_proxy: bool,
    timeout: float,
) -> Tuple[str, Optional[int]]:
    start = time.monotonic()
    handlers = []
    if via_proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        "https://1.1.1.1/cdn-cgi/trace",
        headers={"User-Agent": "sethop-dash/1.0"},
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(2048).decode("utf-8", errors="ignore")
    latency = int((time.monotonic() - start) * 1000)
    return raw, latency


def parse_trace_body(raw: str, via_proxy: bool = False, port: int = 40000, latency_ms: Optional[int] = None) -> EgressResult:
    fields: Dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            fields[k.strip()] = v.strip()
    ip = fields.get("ip", "")
    warp = fields.get("warp", "")
    colo = fields.get("colo", "")
    meta_parts: List[str] = []
    if colo:
        meta_parts.append(colo)
    if warp in ("on", "plus"):
        meta_parts.append(f"warp={warp}")
    if via_proxy:
        meta_parts.append(f"via :{port}")
    return EgressResult(
        ip=ip,
        meta=" · ".join(meta_parts),
        latency_ms=latency_ms,
        warp_flag=warp,
        colo=colo,
    )


def probe_backend_egress(backend: Any, timeout: float = 4.0) -> EgressResult:
    """Probe egress IP/colo/latency through any EgressBackend instance."""
    try:
        return backend.probe_egress(timeout=timeout)
    except Exception:
        return EgressResult()


def probe_egress_ip(
    host: str = "127.0.0.1",
    port: int = 40000,
    via_proxy: bool = False,
    timeout: float = 3.0,
    fetcher: Optional[EgressFetcherFn] = None,
) -> EgressResult:
    proxy_url = f"http://{host}:{port}"
    fn = fetcher or _default_egress_fetch
    try:
        raw, latency = fn(proxy_url, via_proxy, timeout)
        return parse_trace_body(raw, via_proxy=via_proxy, port=port, latency_ms=latency)
    except (urllib.error.URLError, TimeoutError, OSError):
        return EgressResult()


def warp_cmd(
    warp_cli: Optional[Path],
    args: Sequence[str],
    timeout: float = 4.0,
    runner: RunnerFn = run_cmd,
) -> CommandResult:
    if not warp_cli:
        return None, "", "", "warp-cli not found"
    rc, out, err_out, run_err = _call_runner(
        runner, [str(warp_cli), "--accept-tos", *args], timeout
    )
    if rc not in (0, None) and any(
        tok in (err_out or "").lower() for tok in ("unexpected argument", "unrecognized")
    ):
        return _call_runner(runner, [str(warp_cli), *args], timeout)
    return rc, out, err_out, run_err


def parse_warp_status(
    rc: Optional[int],
    out: str,
    err_out: str,
    run_err: Optional[str],
) -> WarpStatusResult:
    if run_err:
        return WarpStatusResult("error", run_err)
    combined = f"{out}\n{err_out}".strip()
    lower = combined.lower()
    first_line = next((ln.strip() for ln in combined.splitlines() if ln.strip()), "")

    if (
        "terms of service" in lower
        or "accept the warp" in lower
        or "privacy policy?" in lower
    ):
        return WarpStatusResult("tos_required", "run warp-cli --accept-tos status")
    if "unable to connect" in lower or "daemon is not running" in lower or "os error 2" in lower:
        return WarpStatusResult("daemon_down", "daemon not running")
    if "registration missing" in lower:
        return WarpStatusResult("unregistered", "run: warp-cli registration new")
    if "disconnecting" in lower:
        return WarpStatusResult("connecting", "disconnecting")
    if "disconnected" in lower:
        return WarpStatusResult("disconnected", "ready to connect")
    if "connecting" in lower:
        return WarpStatusResult("connecting", "establishing tunnel")
    if "connected" in lower:
        detail = "healthy" if "healthy" in lower else "tunnel active"
        m4 = IPV4_RE.search(combined)
        m6 = IPV6_RE.search(combined)
        parsed_ip = m4.group(0) if m4 else (m6.group(0) if m6 else "")
        return WarpStatusResult("connected", detail, parsed_ip)
    if rc != 0:
        return WarpStatusResult("error", first_line or f"exit code {rc}")
    return WarpStatusResult("unknown", first_line or "unrecognized status")


def parse_warp_settings(output: str) -> Tuple[str, str]:
    warp_mode = ""
    warp_protocol = ""
    m_mode = re.search(r"Mode:\s*(\S+)", output, re.IGNORECASE)
    if m_mode:
        warp_mode = m_mode.group(1).strip().lower()
    m_proto = re.search(r"WARP tunnel protocol:\s*(\S+)", output, re.IGNORECASE)
    if m_proto:
        warp_protocol = m_proto.group(1).strip().lower()
    return warp_mode, warp_protocol


def query_systemd_unit(
    label: str,
    key: str,
    unit: str,
    user: bool = False,
    runner: RunnerFn = run_cmd,
    timeout: float = 4.0,
) -> ServiceInfo:
    cmd = ["systemctl"]
    if user:
        cmd.append("--user")
    cmd.extend(["show", unit, "--property=ActiveState,LoadState,SubState"])
    rc, out, err_out, run_err = _call_runner(runner, cmd, timeout)
    if run_err:
        return ServiceInfo(key, label, "unavailable", run_err)
    err_l = (err_out or "").lower()
    if (
        "not been booted with systemd" in err_l
        or "failed to connect to user scope bus" in err_l
        or "failed to connect to system scope bus" in err_l
        or "failed to connect to bus" in err_l
    ):
        note = "no user bus" if user else "no systemd bus"
        return ServiceInfo(key, label, "unavailable", note)
    props: Dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    load = props.get("LoadState", "")
    active = props.get("ActiveState", "")
    sub = props.get("SubState", "")
    if load == "not-found":
        return ServiceInfo(key, label, "not_found", "unit not installed")
    if active == "active":
        return ServiceInfo(key, label, "active", sub or "running")
    if active == "activating":
        return ServiceInfo(key, label, "activating", sub or "starting")
    if active == "failed":
        return ServiceInfo(key, label, "failed", sub or "failed")
    if active in ("inactive", "deactivating"):
        return ServiceInfo(key, label, "inactive", sub or "stopped")
    if rc != 0:
        first_err = next((ln.strip() for ln in err_out.splitlines() if ln.strip()), "")
        return ServiceInfo(key, label, "unknown", first_err or f"exit {rc}")
    return ServiceInfo(key, label, "unknown", active or "unknown")


def check_services_specs(platform: str) -> List[Tuple[str, str, str, bool]]:
    """Return Linux systemd unit specs: (label, key, unit, is_user)."""
    if platform == "linux":
        return [
            ("guard", "guard", "opencode-unlimited-guard.service", True),
            ("keeper", "keeper", "opencode-unlimited-keeper.service", False),
            ("warp-svc", "warp-svc", "warp-svc.service", False),
        ]
    return []


def check_services(
    platform: str,
    launchd_plist: Optional[Path] = None,
    runner: RunnerFn = run_cmd,
    timeout: float = 4.0,
) -> List[ServiceInfo]:
    if platform == "linux":
        return [
            query_systemd_unit(label, key, unit, user=user, runner=runner, timeout=timeout)
            for label, key, unit, user in check_services_specs(platform)
        ]
    if platform == "macos":
        rc, out, _, run_err = _call_runner(runner, ["launchctl", "list"], timeout)
        if run_err:
            return [ServiceInfo("launchd", "launchd", "unavailable", run_err)]
        matched = False
        for line in out.splitlines():
            parts = line.split()
            if parts and parts[-1] in ("opencode-unlimited", "com.openhop.agent", "cfd.openhop.agent"):
                matched = True
                break
        if matched:
            return [ServiceInfo("launchd", "launchd", "active", "agent loaded")]
        if launchd_plist and launchd_plist.exists():
            return [ServiceInfo("launchd", "launchd", "inactive", "plist not loaded")]
        return [ServiceInfo("launchd", "launchd", "not_found", "plist missing")]

    # Windows
    svcs: List[ServiceInfo] = []
    rc, out, _, run_err = _call_runner(
        runner,
        ["tasklist", "/FI", "IMAGENAME eq openhop.exe", "/NH"],
        timeout,
    )
    if run_err:
        svcs.append(ServiceInfo("openhop", "openhop.exe", "unknown", run_err))
    elif rc == 0 and "openhop.exe" in out.lower():
        svcs.append(ServiceInfo("openhop", "openhop.exe", "active", "running"))
    else:
        svcs.append(ServiceInfo("openhop", "openhop.exe", "inactive", "stopped"))

    _, out2, _, run_err2 = _call_runner(runner, ["sc", "query", "warp-svc"], timeout)
    if run_err2:
        svcs.append(ServiceInfo("warp-svc", "warp-svc", "unknown", run_err2))
    elif "RUNNING" in out2:
        svcs.append(ServiceInfo("warp-svc", "warp-svc", "active", "running"))
    elif "STOPPED" in out2:
        svcs.append(ServiceInfo("warp-svc", "warp-svc", "inactive", "stopped"))
    else:
        svcs.append(ServiceInfo("warp-svc", "warp-svc", "not_found", "not installed"))
    return svcs


def check_guard_state(platform: str, guard_state_file: Optional[Path]) -> GuardStateResult:
    if platform == "windows" or guard_state_file is None:
        return GuardStateResult()
    try:
        if not guard_state_file.exists():
            return GuardStateResult()
        data = json.loads(guard_state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return GuardStateResult()
        hops = data.get("hops")
        blacklist = data.get("blacklist")
        hops_val = hops if isinstance(hops, int) and not isinstance(hops, bool) and hops >= 0 else None
        burnt_items: Tuple[str, ...] = ()
        burnt_count: Optional[int] = None
        if isinstance(blacklist, list):
            cleaned = [str(x) for x in blacklist if x]
            burnt_items = tuple(cleaned)
            burnt_count = len(cleaned)
        return GuardStateResult(hops=hops_val, burnt_count=burnt_count, burnt_entries=burnt_items)
    except (OSError, ValueError, TypeError):
        return GuardStateResult()


__all__ = [
    "ConnectorFn",
    "EgressFetcherFn",
    "EgressResult",
    "GuardStateResult",
    "IPV4_RE",
    "IPV6_RE",
    "ResolvedPaths",
    "RunnerFn",
    "ServiceInfo",
    "WarpStatusResult",
    "check_guard_state",
    "check_mode",
    "check_proxy_port",
    "check_services",
    "check_services_specs",
    "parse_trace_body",
    "parse_warp_settings",
    "parse_warp_status",
    "probe_egress_ip",
    "query_systemd_unit",
    "resolve_runtime_paths",
    "warp_cmd",
]
