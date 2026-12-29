"""Pluggable egress backends and pure-stdlib proxy pool for sethop.

Supports Cloudflare WARP (:40000), HTTP CONNECT proxies, and RFC 1928/1929
SOCKS5 proxies (including ``socks5h://`` remote DNS resolution) with zero
third-party dependencies on Linux, macOS, and Windows.
"""

from __future__ import annotations

import base64
import http.client
import ipaddress
import socket
import ssl
import struct
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

from .config import ConfigResult
from .probes import EgressResult, parse_trace_body


# ---------------------------------------------------------------------------
# Pure-stdlib dialers: HTTP CONNECT & SOCKS5 (RFC 1928 / RFC 1929)
# ---------------------------------------------------------------------------


def _read_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError(f"unexpected EOF while reading {n} byte(s) from proxy")
        buf.extend(chunk)
    return bytes(buf)


def http_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    *,
    auth: Optional[Tuple[str, str]] = None,
    timeout: float = 10.0,
) -> socket.socket:
    """Establish a raw TCP tunnel to ``target_host:target_port`` via HTTP CONNECT."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        host_hdr = f"[{target_host}]" if ":" in target_host and not target_host.startswith("[") else target_host
        lines = [
            f"CONNECT {host_hdr}:{int(target_port)} HTTP/1.1",
            f"Host: {host_hdr}:{int(target_port)}",
            "Proxy-Connection: keep-alive",
        ]
        if auth is not None:
            user, pwd = auth
            token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
            lines.append(f"Proxy-Authorization: Basic {token}")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        sock.sendall(req)

        # Read headers until \r\n\r\n (bounded to avoid unbounded memory use).
        resp = bytearray()
        while b"\r\n\r\n" not in resp:
            if len(resp) > 65536:
                raise OSError("HTTP proxy response headers exceeded 64 KiB")
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("HTTP proxy closed connection before CONNECT response")
            resp.extend(chunk)
        header_end = resp.index(b"\r\n\r\n")
        status_line = resp[:header_end].split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        parts = status_line.split(" ", 2)
        if len(parts) < 2:
            raise OSError(f"malformed HTTP proxy response: {status_line!r}")
        try:
            code = int(parts[1])
        except ValueError as exc:
            raise OSError(f"invalid HTTP proxy status code: {status_line!r}") from exc
        if code != 200:
            raise OSError(f"HTTP CONNECT rejected with status {code}: {status_line}")
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def socks5_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
    timeout: float = 10.0,
) -> socket.socket:
    """Establish a TCP tunnel to ``target_host:target_port`` via SOCKS5 (RFC 1928/1929).

    Supports no-auth (0x00), username/password (0x02), IPv4 (0x01), domain
    name (0x03, remote DNS as in ``socks5h://``), and IPv6 (0x04).
    """
    sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        use_auth = username is not None and password is not None
        if use_auth:
            sock.sendall(b"\x05\x02\x00\x02")
        else:
            sock.sendall(b"\x05\x01\x00")
        ver, method = _read_exact(sock, 2)
        if ver != 0x05:
            raise OSError(f"invalid SOCKS5 greeting version: {ver}")
        if method == 0x02:
            if not use_auth:
                raise OSError("SOCKS5 proxy requires username/password authentication")
            u_bytes = (username or "").encode("utf-8")
            p_bytes = (password or "").encode("utf-8")
            if len(u_bytes) > 255 or len(p_bytes) > 255:
                raise ValueError("SOCKS5 username/password exceeds 255 bytes")
            sock.sendall(b"\x01" + bytes([len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
            auth_ver, auth_status = _read_exact(sock, 2)
            if auth_ver != 0x01 or auth_status != 0x00:
                raise OSError(f"SOCKS5 authentication failed (status={auth_status})")
        elif method != 0x00:
            raise OSError(f"SOCKS5 proxy rejected auth methods (method={method:#x})")

        # Encode target address.
        clean_host = target_host.strip("[]")
        try:
            addr = ipaddress.ip_address(clean_host)
            if isinstance(addr, ipaddress.IPv4Address):
                atyp_payload = b"\x01" + addr.packed
            else:
                atyp_payload = b"\x04" + addr.packed
        except ValueError:
            try:
                host_bytes = clean_host.encode("idna")
            except UnicodeError as exc:
                raise ValueError(f"invalid SOCKS5 domain name {clean_host!r}: {exc}") from exc
            if len(host_bytes) > 255:
                raise ValueError(f"SOCKS5 domain name too long: {clean_host!r}")
            atyp_payload = b"\x03" + bytes([len(host_bytes)]) + host_bytes

        if not (0 <= int(target_port) <= 65535):
            raise ValueError(f"SOCKS5 target port out of range: {target_port!r}")
        sock.sendall(b"\x05\x01\x00" + atyp_payload + struct.pack("!H", int(target_port)))
        rep_ver, rep_code, _rsv, rep_atyp = _read_exact(sock, 4)
        if rep_ver != 0x05:
            raise OSError(f"invalid SOCKS5 reply version: {rep_ver}")
        if rep_code != 0x00:
            raise OSError(f"SOCKS5 CONNECT failed with code {rep_code:#x}")

        if rep_atyp == 0x01:
            _read_exact(sock, 4 + 2)
        elif rep_atyp == 0x04:
            _read_exact(sock, 16 + 2)
        elif rep_atyp == 0x03:
            name_len = _read_exact(sock, 1)[0]
            _read_exact(sock, name_len + 2)
        else:
            raise OSError(f"unsupported SOCKS5 reply ATYP: {rep_atyp:#x}")
        return sock
    except BaseException:
        try:
            sock.close()
        except OSError:
            pass
        raise


def _parse_proxy_url(url: str) -> Tuple[str, str, int, Optional[str], Optional[str]]:
    parsed = urlsplit(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError(f"unsupported proxy scheme: {scheme!r} (in {url!r})")
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"missing proxy host in URL: {url!r}")
    if parsed.port is not None:
        port = parsed.port
    elif scheme == "https":
        port = 443
    elif scheme in ("socks5", "socks5h"):
        port = 1080
    else:
        port = 80
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else None
    return scheme, host, int(port), username, password


def redact_proxy_url(url: str) -> str:
    """Mask user/password in a proxy URL for safe display/logging."""
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    if "@" not in parsed.netloc:
        return url
    _, host_port = parsed.netloc.rsplit("@", 1)
    return f"{parsed.scheme}://***@{host_port}{parsed.path}"


# ---------------------------------------------------------------------------
# Backend abstractions
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BackendConfig:
    name: str
    kind: str  # "warp" | "http" | "socks5"
    url: str
    weight: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "url": redact_proxy_url(self.url),
            "weight": self.weight,
        }


@dataclass
class BackendHealth:
    healthy: bool = True
    egress_ip: str = ""
    colo: str = ""
    warp_flag: str = ""
    latency_ms: Optional[int] = None
    last_checked: float = 0.0
    last_error: str = ""
    burnt: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "healthy": self.healthy,
            "egress_ip": self.egress_ip,
            "colo": self.colo,
            "warp_flag": self.warp_flag,
            "latency_ms": self.latency_ms,
            "last_checked": self.last_checked,
            "last_error": self.last_error,
            "burnt": self.burnt,
        }


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection running over an already-connected proxy tunnel socket."""

    def __init__(
        self,
        host: str,
        port: int,
        sock: socket.socket,
        *,
        timeout: float = 5.0,
        context: Optional[ssl.SSLContext] = None,
    ) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._tunnel_sock = sock

    def connect(self) -> None:
        ctx = self._context if self._context is not None else ssl.create_default_context()
        self.sock = ctx.wrap_socket(self._tunnel_sock, server_hostname=self.host)


def probe_via_dialer(
    dial_fn: Callable[[str, int, float], socket.socket],
    *,
    timeout: float = 4.0,
    proxy_port: int = 0,
) -> EgressResult:
    """Fetch ``https://1.1.1.1/cdn-cgi/trace`` over any raw TCP dialer."""
    t0 = time.monotonic()
    raw_sock = dial_fn("1.1.1.1", 443, timeout)
    conn = _TunnelHTTPSConnection("1.1.1.1", 443, raw_sock, timeout=timeout)
    try:
        conn.request("GET", "/cdn-cgi/trace", headers={"User-Agent": "sethop/1.0", "Host": "1.1.1.1"})
        resp = conn.getresponse()
        body = resp.read(4096).decode("utf-8", errors="ignore")
        latency = int((time.monotonic() - t0) * 1000)
        return parse_trace_body(body, via_proxy=True, port=proxy_port, latency_ms=latency)
    finally:
        try:
            conn.close()
        except OSError:
            pass


class EgressBackend(ABC):
    """Common interface for pluggable egress backends."""

    def __init__(self, config: BackendConfig) -> None:
        self.config = config
        self.health = BackendHealth()

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def kind(self) -> str:
        return self.config.kind

    @abstractmethod
    def dial(self, target_host: str, target_port: int, timeout: float = 10.0) -> socket.socket:
        """Open a tunneled TCP socket to ``target_host:target_port``."""

    def probe_egress(self, timeout: float = 4.0) -> EgressResult:
        try:
            _, _, port, _, _ = _parse_proxy_url(self.config.url)
        except ValueError:
            port = 0
        try:
            res = probe_via_dialer(self.dial, timeout=timeout, proxy_port=port)
            self.health.last_checked = time.time()
            if res.ip:
                self.health.healthy = True
                self.health.egress_ip = res.ip
                self.health.colo = res.colo
                self.health.warp_flag = res.warp_flag
                self.health.latency_ms = res.latency_ms
                self.health.last_error = ""
            else:
                self.health.healthy = False
                self.health.last_error = "empty egress trace"
            return res
        except (OSError, ssl.SSLError, http.client.HTTPException, ValueError) as exc:
            self.health.last_checked = time.time()
            self.health.healthy = False
            self.health.last_error = str(exc)
            return EgressResult()

    def rotate(self) -> Tuple[bool, str]:
        return False, f"backend {self.name!r} ({self.kind}) does not support in-place rotation"

    def to_dict(self) -> Dict[str, Any]:
        return {
            **self.config.to_dict(),
            "health": self.health.to_dict(),
        }


class HttpProxyBackend(EgressBackend):
    def __init__(self, config: BackendConfig) -> None:
        super().__init__(config)
        scheme, host, port, user, pwd = _parse_proxy_url(config.url)
        self._scheme = scheme
        self._host = host
        self._port = port
        self._auth = (user, pwd or "") if user is not None else None

    def dial(self, target_host: str, target_port: int, timeout: float = 10.0) -> socket.socket:
        return http_connect(
            self._host,
            self._port,
            target_host,
            target_port,
            auth=self._auth,
            timeout=timeout,
        )


class Socks5Backend(EgressBackend):
    def __init__(self, config: BackendConfig) -> None:
        super().__init__(config)
        _, host, port, user, pwd = _parse_proxy_url(config.url)
        self._host = host
        self._port = port
        self._username = user
        self._password = pwd if user is not None else None

    def dial(self, target_host: str, target_port: int, timeout: float = 10.0) -> socket.socket:
        return socks5_connect(
            self._host,
            self._port,
            target_host,
            target_port,
            username=self._username,
            password=self._password,
            timeout=timeout,
        )


class WarpBackend(EgressBackend):
    def __init__(
        self,
        config: BackendConfig,
        *,
        rotate_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
    ) -> None:
        super().__init__(config)
        _, host, port, _, _ = _parse_proxy_url(config.url)
        self._host = host
        self._port = port
        self._rotate_fn = rotate_fn

    def dial(self, target_host: str, target_port: int, timeout: float = 10.0) -> socket.socket:
        return http_connect(self._host, self._port, target_host, target_port, timeout=timeout)

    def rotate(self) -> Tuple[bool, str]:
        if self._rotate_fn is None:
            return False, "WARP rotate callback not configured"
        return self._rotate_fn()


def build_backend(
    name: str,
    url: str,
    *,
    kind: Optional[str] = None,
    weight: int = 1,
    rotate_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
) -> EgressBackend:
    """Instantiate the appropriate ``EgressBackend`` for a proxy URL."""
    resolved_kind = (kind or "").lower()
    if not resolved_kind:
        scheme = urlsplit(url.strip()).scheme.lower()
        resolved_kind = "socks5" if scheme in ("socks5", "socks5h") else "http"
    cfg = BackendConfig(name=name, kind=resolved_kind, url=url, weight=max(1, int(weight)))
    if resolved_kind == "warp":
        return WarpBackend(cfg, rotate_fn=rotate_fn)
    if resolved_kind == "socks5":
        return Socks5Backend(cfg)
    return HttpProxyBackend(cfg)


# ---------------------------------------------------------------------------
# BackendPool
# ---------------------------------------------------------------------------


class BackendPool:
    """Manages an ordered pool of egress backends with failover & burnt tracking."""

    def __init__(
        self,
        backends: Sequence[EgressBackend],
        *,
        strategy: str = "priority",
        burnt_checker: Optional[Callable[[str], bool]] = None,
        burn_fn: Optional[Callable[[str], Optional[str]]] = None,
        recycle_fn: Optional[Callable[[], Optional[str]]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._backends: List[EgressBackend] = list(backends)
        self.strategy = strategy if strategy in ("priority", "round_robin", "least_latency") else "priority"
        self._active_idx = 0
        self._rr_cursor = 0
        self._burnt_checker = burnt_checker
        self._burn_fn = burn_fn
        self._recycle_fn = recycle_fn
        self._local_burnt: Dict[str, float] = {}

    @classmethod
    def from_config(
        cls,
        cfg: ConfigResult,
        *,
        warp_rotate_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
        burnt_checker: Optional[Callable[[str], bool]] = None,
        burn_fn: Optional[Callable[[str], Optional[str]]] = None,
        recycle_fn: Optional[Callable[[], Optional[str]]] = None,
    ) -> "BackendPool":
        backend_mode = str(cfg.get("router", "backend", "warp") or "warp").lower()
        proxy_url = str(cfg.get("router", "proxy_url", "") or "").strip()
        proxy_host = str(cfg.get("collector", "proxy_host", "127.0.0.1") or "127.0.0.1")
        proxy_port = int(cfg.get("collector", "proxy_port", 40000) or 40000)
        strategy = str(cfg.get("pool", "strategy", "priority") or "priority").lower()
        include_warp = bool(cfg.get("pool", "include_warp", True))
        ep_names = list(cfg.get("pool", "endpoints", []) or [])
        nodes = cfg.get("pool", "nodes", {}) or {}

        backends: List[EgressBackend] = []
        if backend_mode == "proxy" and proxy_url:
            backends.append(build_backend("proxy", proxy_url))
        elif backend_mode == "pool":
            for name in ep_names:
                key = str(name).strip()
                if not key:
                    continue
                if key == "warp":
                    if include_warp:
                        backends.append(
                            build_backend(
                                "warp",
                                f"http://{proxy_host}:{proxy_port}",
                                kind="warp",
                                rotate_fn=warp_rotate_fn,
                            )
                        )
                    continue
                node = nodes.get(key) if isinstance(nodes, Mapping) else None
                if isinstance(node, Mapping) and str(node.get("url") or "").strip():
                    backends.append(
                        build_backend(
                            key,
                            str(node["url"]).strip(),
                            weight=int(node.get("weight", 1) or 1),
                        )
                    )
            if not backends and proxy_url:
                backends.append(build_backend("proxy", proxy_url))
            if not backends and include_warp:
                backends.append(
                    build_backend(
                        "warp",
                        f"http://{proxy_host}:{proxy_port}",
                        kind="warp",
                        rotate_fn=warp_rotate_fn,
                    )
                )
        else:
            backends.append(
                build_backend(
                    "warp",
                    f"http://{proxy_host}:{proxy_port}",
                    kind="warp",
                    rotate_fn=warp_rotate_fn,
                )
            )
        return cls(
            backends,
            strategy=strategy,
            burnt_checker=burnt_checker,
            burn_fn=burn_fn,
            recycle_fn=recycle_fn,
        )

    @property
    def backends(self) -> List[EgressBackend]:
        with self._lock:
            return list(self._backends)

    def _is_ip_burnt(self, ip_str: str) -> bool:
        if not ip_str:
            return False
        if self._burnt_checker is not None and self._burnt_checker(ip_str):
            return True
        from .router import prefix_key

        key = prefix_key(ip_str)
        return key in self._local_burnt or ip_str in self._local_burnt

    def get(self, name: str) -> Optional[EgressBackend]:
        with self._lock:
            for b in self._backends:
                if b.name == name:
                    return b
            return None

    def active(self) -> Optional[EgressBackend]:
        with self._lock:
            if not self._backends:
                return None
            return self._backends[self._active_idx % len(self._backends)]

    def _eligible_locked(self) -> List[Tuple[int, EgressBackend]]:
        out: List[Tuple[int, EgressBackend]] = []
        for idx, b in enumerate(self._backends):
            is_burnt = b.health.burnt or self._is_ip_burnt(b.health.egress_ip)
            if b.health.healthy and not is_burnt:
                out.append((idx, b))
        return out

    def select(self, *, exclude: Optional[Sequence[str]] = None) -> Optional[EgressBackend]:
        """Select the next best healthy, non-burnt backend according to strategy."""
        with self._lock:
            if not self._backends:
                return None
            skip = set(exclude or ())
            candidates = [(i, b) for i, b in self._eligible_locked() if b.name not in skip]
            if not candidates:
                # Fall back to any healthy backend (even if burnt), recycling oldest if needed.
                candidates = [(i, b) for i, b in enumerate(self._backends) if b.health.healthy and b.name not in skip]
                if candidates and self._recycle_fn is not None:
                    self._recycle_fn()
            if not candidates:
                # Final fallback: try any non-excluded backend.
                candidates = [(i, b) for i, b in enumerate(self._backends) if b.name not in skip]
            if not candidates:
                return None

            if self.strategy == "round_robin":
                chosen_pos = self._rr_cursor % len(candidates)
                self._rr_cursor += 1
                idx, backend = candidates[chosen_pos]
            elif self.strategy == "least_latency":
                idx, backend = min(
                    candidates,
                    key=lambda item: (
                        item[1].health.latency_ms if item[1].health.latency_ms is not None else 10_000_000,
                        item[0],
                    ),
                )
            else:
                idx, backend = candidates[0]
            self._active_idx = idx
            return backend

    def switch_next(self, *, prefer_name: Optional[str] = None) -> Optional[EgressBackend]:
        with self._lock:
            if not self._backends:
                return None
            if prefer_name:
                for idx, b in enumerate(self._backends):
                    if b.name == prefer_name:
                        self._active_idx = idx
                        return b
            cur_name = self._backends[self._active_idx % len(self._backends)].name
            nxt = self.select(exclude=[cur_name])
            if nxt is not None:
                return nxt
            return self._backends[self._active_idx % len(self._backends)]

    def mark_burnt(self, name: str, egress_ip: str = "") -> Optional[str]:
        with self._lock:
            backend = self.get(name)
            ip_to_burn = egress_ip
            if backend is not None:
                backend.health.burnt = True
                if not ip_to_burn:
                    ip_to_burn = backend.health.egress_ip
            burned_key: Optional[str] = None
            if ip_to_burn:
                from .router import prefix_key

                key = prefix_key(ip_to_burn)
                if key:
                    self._local_burnt[key] = time.time()
                    burned_key = key
                if self._burn_fn is not None:
                    self._burn_fn(ip_to_burn)
            return burned_key

    def mark_failed(self, name: str, error: str) -> None:
        with self._lock:
            backend = self.get(name)
            if backend is not None:
                backend.health.healthy = False
                backend.health.last_error = error
                backend.health.last_checked = time.time()

    def mark_ok(self, name: str, latency_ms: Optional[int] = None) -> None:
        with self._lock:
            backend = self.get(name)
            if backend is not None:
                backend.health.healthy = True
                backend.health.last_error = ""
                if latency_ms is not None:
                    backend.health.latency_ms = latency_ms
                backend.health.last_checked = time.time()

    def probe_all(self, timeout: float = 4.0) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for b in self.backends:
            res = b.probe_egress(timeout=timeout)
            with self._lock:
                b.health.burnt = self._is_ip_burnt(res.ip) if res.ip else b.health.burnt
            results.append(b.to_dict())
        return results

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            total = len(self._backends)
            healthy = sum(1 for b in self._backends if b.health.healthy)
            active = self._backends[self._active_idx % total].name if total else ""
            return {
                "strategy": self.strategy,
                "total": total,
                "healthy": healthy,
                "active": active,
                "endpoints": [b.to_dict() for b in self._backends],
            }


__all__ = [
    "BackendConfig",
    "BackendHealth",
    "BackendPool",
    "EgressBackend",
    "HttpProxyBackend",
    "Socks5Backend",
    "WarpBackend",
    "build_backend",
    "http_connect",
    "probe_via_dialer",
    "redact_proxy_url",
    "socks5_connect",
]
