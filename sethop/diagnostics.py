"""Deepened read-only diagnostics and WARP endpoint latency benchmark."""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .core import find_ip6tables, find_iptables, find_sudo, find_warp_cli
from .paths import Paths
from .probes import EgressFetcherFn, EgressResult, RunnerFn, parse_trace_body, probe_egress_ip
from .util import run_cmd, run_tty

DEFAULT_TLS_HOST = "opencode.ai"
DEFAULT_TLS_PORT = 443
DEFAULT_ENDPOINT_CANDIDATES: Tuple[str, ...] = (
    "162.159.192.1:2408",
    "162.159.193.10:2408",
    "162.159.195.1:2408",
    "188.114.96.1:2408",
    "188.114.97.1:2408",
)


@dataclass
class DiagnosticResult:
    name: str
    status: str  # "ok", "warn", "fail", "skip"
    detail: str
    latency_ms: Optional[int] = None
    hint: str = ""
    data: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "latency_ms": self.latency_ms,
            "hint": self.hint,
        }
        if self.data is not None:
            out["data"] = self.data
        return out


def _call_runner(runner: RunnerFn, argv: Sequence[str], timeout: float) -> Tuple[Optional[int], str, str, Optional[str]]:
    try:
        return runner(list(argv), timeout=timeout)
    except TypeError:
        return runner(list(argv))


def _count_iptables_rules(output: str) -> Tuple[bool, int]:
    """Parse `iptables -nL OUC_LEAKGUARD` output -> (exists, rule_count)."""
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    if not lines:
        return False, 0
    # Typical header:
    #   Chain OUC_LEAKGUARD (1 references)
    #   target     prot opt source               destination
    #   ...rules...
    found_chain = False
    rules = 0
    in_rules = False
    for line in lines:
        if line.startswith("Chain OUC_LEAKGUARD"):
            found_chain = True
            continue
        if line.startswith("target"):
            in_rules = True
            continue
        if in_rules and found_chain:
            rules += 1
    return found_chain, rules


def check_firewall(
    paths: Paths,
    runner: RunnerFn = run_cmd,
    env: Optional[Mapping[str, str]] = None,
    timeout: float = 5.0,
    warp_mode: str = "",
) -> DiagnosticResult:
    """Inspect firewall state across Linux, macOS, and Windows.

    On Linux, upstream openhop's ``warp-keeper.sh`` intentionally installs the
    ``OUC_LEAKGUARD`` iptables chain ONLY in full TUN (``warp``) mode and when
    not running on a VPS (``/etc/opencode-unlimited-vps.flag``). In ``WarpProxy``
    or VPS mode the chain is intentionally absent.
    """
    if paths.platform == "macos":
        rc, out, err, run_err = _call_runner(runner, ["pfctl", "-s", "info"], timeout)
        if run_err:
            return DiagnosticResult(name="firewall", status="skip", detail=f"pfctl unavailable: {run_err}")
        combined = f"{out}\n{err}".lower()
        if "permission denied" in combined or "operation not permitted" in combined:
            return DiagnosticResult(
                name="firewall",
                status="warn",
                detail="macOS pf status requires elevated privileges",
                hint="Inspect manually with: sudo pfctl -s info",
                data={"pf": {"state": "permission_denied"}},
            )
        if "status: enabled" in combined:
            return DiagnosticResult(name="firewall", status="ok", detail="macOS pf firewall enabled", data={"pf": {"state": "enabled"}})
        if "status: disabled" in combined:
            return DiagnosticResult(name="firewall", status="warn", detail="macOS pf firewall disabled", data={"pf": {"state": "disabled"}})
        return DiagnosticResult(name="firewall", status="skip", detail="macOS pf status unknown")

    if paths.platform == "windows":
        rc, out, err, run_err = _call_runner(
            runner,
            ["netsh", "advfirewall", "show", "allprofiles", "state"],
            timeout,
        )
        if run_err:
            return DiagnosticResult(name="firewall", status="skip", detail=f"netsh unavailable: {run_err}")
        if rc != 0:
            first = (err or out).strip().splitlines()[:1]
            return DiagnosticResult(name="firewall", status="warn", detail=first[0] if first else f"netsh exit {rc}")
        on_count = len(re.findall(r"\bstate\s+on\b", out, re.IGNORECASE))
        off_count = len(re.findall(r"\bstate\s+off\b", out, re.IGNORECASE))
        if on_count > 0 and off_count == 0:
            return DiagnosticResult(
                name="firewall",
                status="ok",
                detail=f"Windows Firewall active ({on_count} profile(s) ON)",
                data={"windows_firewall": {"on": on_count, "off": off_count}},
            )
        return DiagnosticResult(
            name="firewall",
            status="warn",
            detail=f"Windows Firewall profiles ON={on_count}, OFF={off_count}",
            hint="Verify Windows Defender Firewall settings if leak protection is expected",
            data={"windows_firewall": {"on": on_count, "off": off_count}},
        )

    if paths.platform != "linux":
        return DiagnosticResult(
            name="firewall",
            status="skip",
            detail=f"not applicable on {paths.platform}",
        )

    # Check if running in VPS or WarpProxy mode where openhop intentionally skips OUC_LEAKGUARD.
    if paths.vps_flag.exists():
        return DiagnosticResult(
            name="firewall",
            status="skip",
            detail="OUC_LEAKGUARD intentionally disabled on VPS mode",
            data={"mode": "vps"},
        )

    detected_mode = (warp_mode or "").strip().lower()
    if not detected_mode:
        warp_bin = find_warp_cli(env)
        if warp_bin:
            s_rc, s_out, _, s_err = _call_runner(runner, [warp_bin, "--accept-tos", "settings"], min(timeout, 3.0))
            if not s_err and s_rc == 0 and s_out:
                m_mode = re.search(r"Mode:\s*(\S+)", s_out, re.IGNORECASE)
                if m_mode:
                    detected_mode = m_mode.group(1).strip().lower()

    if "proxy" in detected_mode:
        return DiagnosticResult(
            name="firewall",
            status="skip",
            detail="not used in WarpProxy mode (OUC_LEAKGUARD is only installed in TUN/warp mode)",
            data={"warp_mode": detected_mode},
        )

    iptables_bin = find_iptables(env)
    ip6tables_bin = find_ip6tables(env)
    sudo_bin = find_sudo(env)
    chain_info: Dict[str, Any] = {}
    problems: List[str] = []
    parts: List[str] = []

    for label, binary in (("ipv4", iptables_bin), ("ipv6", ip6tables_bin)):
        # Exact allow-listed invocation (no wildcards, no mutations).
        rc, out, err, run_err = _call_runner(
            runner,
            [sudo_bin, "-n", binary, "-nL", "OUC_LEAKGUARD"],
            timeout,
        )
        if run_err:
            chain_info[label] = {"state": "unavailable", "rules": 0, "error": run_err}
            parts.append(f"{label}: unavailable")
            continue
        if rc != 0:
            msg = (err or out).strip().lower()
            if "no chain/target/match" in msg or "does not exist" in msg:
                chain_info[label] = {"state": "missing", "rules": 0}
                parts.append(f"{label}: missing")
                problems.append(f"{label} OUC_LEAKGUARD chain missing")
            elif "password is required" in msg or "a password is required" in msg:
                chain_info[label] = {"state": "permission_denied", "rules": 0}
                parts.append(f"{label}: sudo required")
                problems.append(f"{label} check requires passwordless sudo")
            else:
                first = (err or out).strip().splitlines()[:1]
                chain_info[label] = {"state": "error", "rules": 0, "error": first[0] if first else f"exit {rc}"}
                parts.append(f"{label}: error")
                problems.append(f"{label} iptables failed (exit {rc})")
            continue
        exists, count = _count_iptables_rules(out)
        if not exists:
            chain_info[label] = {"state": "missing", "rules": 0}
            parts.append(f"{label}: missing")
            problems.append(f"{label} OUC_LEAKGUARD chain missing")
        elif count == 0:
            chain_info[label] = {"state": "empty", "rules": 0}
            parts.append(f"{label}: empty (0 rules)")
            problems.append(f"{label} OUC_LEAKGUARD chain is empty")
        else:
            chain_info[label] = {"state": "ok", "rules": count}
            parts.append(f"{label}: {count} rules")

    if all(v.get("state") == "ok" for v in chain_info.values()):
        status = "ok"
        hint = ""
    elif any(v.get("state") == "permission_denied" for v in chain_info.values()):
        status = "warn"
        hint = "Configure exact allow-list entries with: sethop sudoers --write"
    elif all(v.get("state") == "missing" for v in chain_info.values()):
        # Check non-privileged keeper status and nftables presence before calling it a hard fail.
        k_rc, k_out, _, k_err = _call_runner(
            runner,
            ["systemctl", "is-active", "opencode-unlimited-keeper.service"],
            min(timeout, 3.0),
        )
        keeper_state = k_out.strip() if (not k_err and k_out.strip()) else ""
        n_rc, n_out, _, n_err = _call_runner(runner, ["nft", "list", "tables"], min(timeout, 3.0))
        has_nft = (not n_err and n_rc == 0 and bool(n_out.strip()))
        chain_info["keeper_state"] = keeper_state or "unknown"
        chain_info["nftables_detected"] = has_nft
        if keeper_state and keeper_state != "active":
            status = "warn"
            parts.append(f"keeper: {keeper_state}")
            hint = "Start services ([1]) if you expect leakguard rules in unlimited mode"
        elif has_nft:
            status = "warn"
            parts.append("nftables active")
            hint = "No OUC_LEAKGUARD iptables chain found; host uses nftables or proxy-only lane routing"
        else:
            status = "fail"
            hint = "Verify leakguard rules are installed (restart opencode-unlimited-keeper if in unlimited mode)"
    elif any(v.get("state") in ("missing", "empty", "error") for v in chain_info.values()):
        status = "warn" if any(v.get("state") == "ok" for v in chain_info.values()) else "fail"
        hint = "Verify leakguard rules are installed (restart opencode-unlimited-keeper if in unlimited mode)"
    else:
        status = "skip"
        hint = "iptables/ip6tables unavailable"

    return DiagnosticResult(
        name="firewall",
        status=status,
        detail=", ".join(parts),
        hint=hint,
        data=chain_info,
    )


def _is_ipv6(ip_str: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(ip_str), ipaddress.IPv6Address)
    except ValueError:
        return False


def check_dns_ipv6_leak(
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    timeout: float = 5.0,
    fetcher: Optional[EgressFetcherFn] = None,
) -> DiagnosticResult:
    """Compare direct (env-proxy-bypassed) vs proxied cdn-cgi/trace responses."""
    t0 = time.monotonic()
    direct: EgressResult = probe_egress_ip(
        proxy_host, proxy_port, via_proxy=False, timeout=timeout, fetcher=fetcher
    )
    proxied: EgressResult = probe_egress_ip(
        proxy_host, proxy_port, via_proxy=True, timeout=timeout, fetcher=fetcher
    )
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    data = {
        "direct": {
            "ip": direct.ip,
            "warp": direct.warp_flag,
            "colo": direct.colo,
            "is_ipv6": _is_ipv6(direct.ip) if direct.ip else False,
            "latency_ms": direct.latency_ms,
        },
        "proxied": {
            "ip": proxied.ip,
            "warp": proxied.warp_flag,
            "colo": proxied.colo,
            "is_ipv6": _is_ipv6(proxied.ip) if proxied.ip else False,
            "latency_ms": proxied.latency_ms,
        },
    }

    if not proxied.ip and not direct.ip:
        return DiagnosticResult(
            name="dns_ipv6_leak",
            status="fail",
            detail="both direct and proxied trace probes failed",
            latency_ms=elapsed_ms,
            hint="Check internet connectivity and whether WARP proxy is listening",
            data=data,
        )
    if not proxied.ip:
        return DiagnosticResult(
            name="dns_ipv6_leak",
            status="fail",
            detail=f"direct={direct.ip or 'none'} (warp={direct.warp_flag or 'off'}), proxy trace failed",
            latency_ms=elapsed_ms,
            hint=f"Ensure WARP proxy is listening on {proxy_host}:{proxy_port}",
            data=data,
        )
    if proxied.warp_flag not in ("on", "plus"):
        return DiagnosticResult(
            name="dns_ipv6_leak",
            status="warn",
            detail=f"proxied egress is not flagged warp=on (warp={proxied.warp_flag or 'off'}, ip={proxied.ip})",
            latency_ms=elapsed_ms,
            hint="Check WARP mode and reconnect with: warp-cli --accept-tos mode proxy",
            data=data,
        )
    if direct.ip and direct.ip == proxied.ip and direct.warp_flag not in ("on", "plus"):
        return DiagnosticResult(
            name="dns_ipv6_leak",
            status="warn",
            detail=f"direct and proxied egress match ({proxied.ip}) without WARP on direct path",
            latency_ms=elapsed_ms,
            hint="Verify lane routing and leakguard rules",
            data=data,
        )

    ipv6_note = ""
    if direct.ip and proxied.ip:
        d_v6 = _is_ipv6(direct.ip)
        p_v6 = _is_ipv6(proxied.ip)
        if d_v6 and not p_v6:
            ipv6_note = " (direct=IPv6, proxy=IPv4)"
        elif p_v6 and not d_v6:
            ipv6_note = " (direct=IPv4, proxy=IPv6)"

    detail = (
        f"direct={direct.ip or 'unreachable'} (warp={direct.warp_flag or 'none'}) · "
        f"proxied={proxied.ip} (warp={proxied.warp_flag}, {proxied.colo or '?'}){ipv6_note}"
    )
    return DiagnosticResult(
        name="dns_ipv6_leak",
        status="ok",
        detail=detail,
        latency_ms=elapsed_ms,
        data=data,
    )


def _default_tls_probe(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    timeout: float,
) -> Dict[str, Any]:
    """Open an HTTP CONNECT tunnel through the local proxy and perform TLS handshake."""
    t0 = time.monotonic()
    with socket.create_connection((proxy_host, proxy_port), timeout=timeout) as sock:
        connect_req = (
            f"CONNECT {target_host}:{target_port} HTTP/1.1\r\n"
            f"Host: {target_host}:{target_port}\r\n"
            "Proxy-Connection: keep-alive\r\n\r\n"
        ).encode("ascii")
        sock.sendall(connect_req)
        resp = b""
        while b"\r\n\r\n" not in resp and len(resp) < 8192:
            chunk = sock.recv(1024)
            if not chunk:
                break
            resp += chunk
        header = resp.decode("latin-1", errors="replace").splitlines()
        status_line = header[0] if header else ""
        if " 200 " not in status_line and not status_line.endswith(" 200"):
            raise OSError(f"proxy CONNECT failed: {status_line or 'empty response'}")

        ctx = ssl.create_default_context()
        t_tls = time.monotonic()
        with ctx.wrap_socket(sock, server_hostname=target_host) as ssock:
            handshake_ms = int((time.monotonic() - t_tls) * 1000)
            total_ms = int((time.monotonic() - t0) * 1000)
            cert = ssock.getpeercert() or {}
            not_after = cert.get("notAfter", "")
            subject = dict(x[0] for x in cert.get("subject", ()))
            return {
                "ok": True,
                "tls_version": ssock.version() or "",
                "handshake_ms": handshake_ms,
                "total_ms": total_ms,
                "not_after": not_after,
                "common_name": subject.get("commonName", ""),
            }


def check_tls_reachability(
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    target_host: str = DEFAULT_TLS_HOST,
    target_port: int = DEFAULT_TLS_PORT,
    timeout: float = 8.0,
    tls_prober: Optional[Callable[[str, int, str, int, float], Dict[str, Any]]] = None,
) -> DiagnosticResult:
    """Verify TLS handshake & certificate validity to target_host via local proxy."""
    prober = tls_prober or _default_tls_probe
    t0 = time.monotonic()
    try:
        info = prober(proxy_host, proxy_port, target_host, target_port, timeout)
    except ssl.SSLCertVerificationError as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        return DiagnosticResult(
            name="tls_reachability",
            status="fail",
            detail=f"certificate verification failed for {target_host}:{target_port}: {exc}",
            latency_ms=elapsed,
            hint="Check system clock and CA certificates",
        )
    except (ssl.SSLError, OSError, TimeoutError) as exc:
        elapsed = int((time.monotonic() - t0) * 1000)
        return DiagnosticResult(
            name="tls_reachability",
            status="fail",
            detail=f"TLS check to {target_host}:{target_port} via {proxy_host}:{proxy_port} failed: {exc}",
            latency_ms=elapsed,
            hint="Check that WARP proxy is running and able to reach opencode.ai",
        )

    hs = info.get("handshake_ms")
    tls_ver = info.get("tls_version") or "TLS"
    not_after = info.get("not_after") or ""
    cn = info.get("common_name") or target_host
    detail = f"{target_host}:{target_port} ok ({tls_ver}, handshake {hs}ms, cn={cn}"
    if not_after:
        detail += f", expires {not_after}"
    detail += ")"
    return DiagnosticResult(
        name="tls_reachability",
        status="ok",
        detail=detail,
        latency_ms=info.get("total_ms", hs),
        data=info,
    )


def _default_endpoint_probe(endpoint: str, timeout: float) -> Optional[float]:
    """Measure RTT (ms) to a candidate WARP endpoint IP.

    WARP's port 2408 speaks UDP (WireGuard/MASQUE) and does not respond to TCP
    SYN. When probing default port 2408, measure TCP :443 RTT to the exact same
    Cloudflare edge IP so latency benchmarking works cross-platform without raw
    sockets or false 0/N warnings.
    """
    host, port = split_endpoint(endpoint)
    probe_port = 443 if port == 2408 else port
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, probe_port), timeout=timeout):
            return (time.monotonic() - t0) * 1000.0
    except OSError:
        return None


def split_endpoint(endpoint: str) -> Tuple[str, int]:
    """Strictly validate and split an IPv4/IPv6 endpoint string (<ip>:<port>)."""
    raw = endpoint.strip()
    if raw.startswith("["):
        m = re.fullmatch(r"\[([0-9a-fA-F:]+)\]:(\d{1,5})", raw)
        if not m:
            raise ValueError(f"invalid endpoint: {endpoint!r}")
        host, port_s = m.group(1), m.group(2)
    else:
        if raw.count(":") != 1:
            raise ValueError(f"invalid endpoint: {endpoint!r}")
        host, port_s = raw.split(":", 1)
    # Validate IP strictly (prevents arbitrary flag/command injection).
    ipaddress.ip_address(host)
    port = int(port_s)
    if not (1 <= port <= 65535):
        raise ValueError(f"endpoint port out of range: {port}")
    return host, port


def format_endpoint_command(endpoint: str, platform: Optional[str] = None) -> str:
    """Return a copyable exact command to apply an endpoint manually."""
    split_endpoint(endpoint)  # validate before rendering
    if platform == "windows":
        return f"warp-cli.exe tunnel endpoint set {endpoint}"
    return f"sudo warp-cli tunnel endpoint set {endpoint}"


def benchmark_endpoints(
    candidates: Optional[Sequence[str]] = None,
    samples: int = 3,
    timeout: float = 2.0,
    prober: Optional[Callable[[str, float], Optional[float]]] = None,
    platform: Optional[str] = None,
) -> DiagnosticResult:
    """Read-only latency benchmark across WARP endpoint candidates."""
    ep_list = list(candidates) if candidates else list(DEFAULT_ENDPOINT_CANDIDATES)
    sample_count = max(1, int(samples))
    fn = prober or _default_endpoint_probe

    results: List[Dict[str, Any]] = []
    for ep in ep_list:
        try:
            split_endpoint(ep)
        except ValueError:
            continue
        rtts: List[float] = []
        for _ in range(sample_count):
            rtt = fn(ep, timeout)
            if rtt is not None and rtt >= 0:
                rtts.append(float(rtt))
        if rtts:
            avg = round(sum(rtts) / len(rtts), 1)
            results.append(
                {
                    "endpoint": ep,
                    "avg_ms": avg,
                    "min_ms": round(min(rtts), 1),
                    "samples_ok": len(rtts),
                    "samples_total": sample_count,
                }
            )
        else:
            results.append(
                {
                    "endpoint": ep,
                    "avg_ms": None,
                    "min_ms": None,
                    "samples_ok": 0,
                    "samples_total": sample_count,
                }
            )

    reachable = [r for r in results if r["avg_ms"] is not None]
    reachable.sort(key=lambda r: (r["avg_ms"], -r["samples_ok"]))

    if not reachable:
        return DiagnosticResult(
            name="endpoint_benchmark",
            status="skip",
            detail=f"0/{len(results)} candidate endpoint IPs answered TCP probe",
            hint="WARP uses UDP/QUIC primarily; keep the default endpoint if the tunnel is healthy",
            data={"candidates": results, "recommended": None, "apply_command": None},
        )

    best = reachable[0]
    cmd = format_endpoint_command(best["endpoint"], platform=platform)
    return DiagnosticResult(
        name="endpoint_benchmark",
        status="ok",
        detail=f"best endpoint {best['endpoint']} ({best['avg_ms']}ms avg, {best['samples_ok']}/{best['samples_total']} ok)",
        latency_ms=int(round(best["avg_ms"])),
        hint=f"Apply manually if desired: {cmd}",
        data={
            "candidates": results,
            "recommended": best["endpoint"],
            "apply_command": cmd,
        },
    )


def apply_endpoint_interactive(
    endpoint: str,
    env: Optional[Mapping[str, str]] = None,
    interactive_runner: Callable[..., Tuple[Optional[int], str, str, Optional[str]]] = run_tty,
    confirm_fn: Optional[Callable[[str], bool]] = None,
    platform: Optional[str] = None,
) -> Tuple[bool, str]:
    """Foreground CLI-only interactive endpoint application.

    Never invoked from TUI, watchdog, heal, or background refresh.
    Uses interactive sudo on POSIX (never passwordless sudoers allow-list) and
    direct warp-cli invocation on Windows.
    """
    try:
        split_endpoint(endpoint)
    except ValueError as exc:
        return False, str(exc)

    warp_bin = find_warp_cli(env)
    if not warp_bin:
        return False, "warp-cli not found"
    plat = platform or ("windows" if __import__("os").name == "nt" else "linux")
    if plat == "windows":
        argv = [warp_bin, "tunnel", "endpoint", "set", endpoint]
    else:
        sudo_bin = find_sudo(env)
        argv = [sudo_bin, warp_bin, "tunnel", "endpoint", "set", endpoint]
    prompt = f"Run `{' '.join(argv)}`? [y/N] "
    if confirm_fn is not None:
        accepted = confirm_fn(prompt)
    else:
        try:
            ans = input(prompt).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False, "cancelled"
        accepted = ans in ("y", "yes")
    if not accepted:
        return False, "cancelled by user"

    rc, _, err, run_err = interactive_runner(
        argv,
        timeout=60.0,
        env=env,
    )
    if run_err:
        return False, f"failed to apply endpoint: {run_err}"
    if rc != 0:
        detail = err.strip().splitlines()[0] if err.strip() else f"exit {rc}"
        return False, f"failed to apply endpoint: {detail}"
    return True, f"WARP endpoint set to {endpoint}"


def check_desktop(
    paths: Paths,
    *,
    mode: str = "",
    env: Optional[Mapping[str, str]] = None,
    config: Any = None,
    runner: RunnerFn = run_cmd,
) -> DiagnosticResult:
    """Inspect OpenCode Desktop installation, proxy wrapper, and slash commands."""
    from .desktop import detect_desktop

    info = detect_desktop(paths, env=env, runner=runner, check_running=False, config=config)
    if not info.installed:
        return DiagnosticResult(
            name="desktop",
            status="skip",
            detail="OpenCode Desktop not installed",
            data=info.to_dict(),
        )
    if mode == "unlimited" and not info.wrapped:
        return DiagnosticResult(
            name="desktop",
            status="warn",
            detail=f"OpenCode Desktop installed but not routed ({info.binary_path or 'unknown'})",
            hint="Run `sethop desktop enable` to route OpenCode Desktop through sethop",
            data=info.to_dict(),
        )
    cmds_note = "slash commands installed" if info.commands_installed else "no slash commands"
    return DiagnosticResult(
        name="desktop",
        status="ok",
        detail=f"{info.detail} ({cmds_note})",
        data=info.to_dict(),
    )


def run_diagnostics(
    paths: Paths,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = 40000,
    timeout: float = 8.0,
    endpoint_samples: int = 3,
    include_endpoints: bool = True,
    runner: RunnerFn = run_cmd,
    fetcher: Optional[EgressFetcherFn] = None,
    tls_prober: Optional[Callable[[str, int, str, int, float], Dict[str, Any]]] = None,
    endpoint_prober: Optional[Callable[[str, float], Optional[float]]] = None,
    env: Optional[Mapping[str, str]] = None,
    warp_mode: str = "",
    mode: str = "",
    config: Any = None,
) -> Dict[str, Any]:
    """Run all read-only diagnostic checks and return a structured report dict."""
    checks: List[DiagnosticResult] = [
        check_firewall(paths, runner=runner, env=env, timeout=min(timeout, 6.0), warp_mode=warp_mode),
        check_dns_ipv6_leak(
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            timeout=min(timeout, 6.0),
            fetcher=fetcher,
        ),
        check_tls_reachability(
            proxy_host=proxy_host,
            proxy_port=proxy_port,
            timeout=timeout,
            tls_prober=tls_prober,
        ),
        check_desktop(paths, mode=mode, env=env, config=config, runner=runner),
    ]
    if include_endpoints:
        checks.append(
            benchmark_endpoints(
                samples=endpoint_samples,
                timeout=min(timeout, 3.0),
                prober=endpoint_prober,
                platform=paths.platform,
            )
        )

    statuses = {c.status for c in checks}
    if "fail" in statuses:
        overall = "fail"
    elif "warn" in statuses:
        overall = "warn"
    else:
        overall = "ok"

    return {
        "timestamp": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "platform": paths.platform,
        "overall": overall,
        "checks": [c.to_dict() for c in checks],
    }


__all__ = [
    "DEFAULT_ENDPOINT_CANDIDATES",
    "DEFAULT_TLS_HOST",
    "DEFAULT_TLS_PORT",
    "DiagnosticResult",
    "apply_endpoint_interactive",
    "benchmark_endpoints",
    "check_desktop",
    "check_dns_ipv6_leak",
    "check_firewall",
    "check_tls_reachability",
    "format_endpoint_command",
    "run_diagnostics",
    "split_endpoint",
]
