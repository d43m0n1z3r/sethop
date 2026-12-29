"""Local pure-stdlib proxy daemon with CONNECT failover and optional inline retry.

Two loopback listeners (zero TLS MITM, zero third-party dependencies):
1. **Forward proxy** (``listen_host:listen_port``, default ``127.0.0.1:41987``):
   Handles ``CONNECT`` tunnels (opaque end-to-end TLS) and plain HTTP requests.
   On upstream dial failure, fails over immediately to the next healthy backend
   in ``BackendPool``. It intentionally does NOT decrypt or MITM HTTPS traffic.
2. **Optional loopback HTTP reverse-proxy** (``reverse_port > 0``):
   For providers/clients whose ``baseURL`` points at ``http://127.0.0.1:<port>``.
   Buffers request bodies up to ``max_body_bytes``, dials ``reverse_upstream``
   over HTTPS through the active ``BackendPool`` member, and transparently retries
   on ``429``/``403`` (or quota error responses) across pool backends *before*
   sending response headers to the client. ``200 OK`` responses stream pass-through
   (including SSE).
"""

from __future__ import annotations

import http.client
import http.server
import os
import re
import selectors
import signal
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit

from .backends import BackendPool, EgressBackend
from .config import ConfigResult, load_config
from .errors import is_client_disconnect, translate_os_error
from .paths import Paths
from .util import (
    is_pid_alive,
    read_pid_state,
    remove_pid_state,
    run_cmd,
    spawn_detached_python,
    write_pid_state,
)

DEFAULT_PROXY_HOST = "127.0.0.1"
DEFAULT_PROXY_PORT = 41987
_QUOTA_BODY_RE = re.compile(r"(free usage limit|quota\s*(exceeded|limit|reached)|rate.?limit)", re.IGNORECASE)
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)


def _relay_bidirectional(client: socket.socket, upstream: socket.socket, idle_timeout: float = 120.0) -> None:
    """Relay bytes between two sockets until either closes or times out."""
    sel = selectors.DefaultSelector()
    try:
        client.setblocking(False)
        upstream.setblocking(False)
        sel.register(client, selectors.EVENT_READ, data=upstream)
        sel.register(upstream, selectors.EVENT_READ, data=client)
        last_activity = time.monotonic()
        while True:
            events = sel.select(timeout=5.0)
            if not events:
                if time.monotonic() - last_activity > idle_timeout:
                    break
                continue
            last_activity = time.monotonic()
            for key, _ in events:
                src: socket.socket = key.fileobj  # type: ignore[assignment]
                dst: socket.socket = key.data
                try:
                    data = src.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    return
                if not data:
                    return
                try:
                    dst.setblocking(True)
                    dst.sendall(data)
                    dst.setblocking(False)
                except OSError:
                    return
    finally:
        sel.close()


def _parse_host_port(authority: str, default_port: int) -> Tuple[str, int]:
    raw = authority.strip()
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            raise ValueError(f"invalid IPv6 authority: {authority!r}")
        host = raw[1:end]
        rest = raw[end + 1 :]
        if rest.startswith(":"):
            return host, int(rest[1:])
        return host, default_port
    if ":" in raw:
        host, port_s = raw.rsplit(":", 1)
        return host, int(port_s)
    return raw, default_port


def _dial_with_failover(
    pool: BackendPool,
    target_host: str,
    target_port: int,
    timeout: float = 10.0,
) -> Tuple[socket.socket, EgressBackend]:
    tried: List[str] = []
    last_err: Optional[Exception] = None
    total = max(1, len(pool.backends))
    for _ in range(total):
        backend = pool.select(exclude=tried)
        if backend is None:
            break
        tried.append(backend.name)
        t0 = time.monotonic()
        try:
            sock = backend.dial(target_host, target_port, timeout=timeout)
            pool.mark_ok(backend.name, latency_ms=int((time.monotonic() - t0) * 1000))
            return sock, backend
        except (OSError, ValueError) as exc:
            last_err = exc
            pool.mark_failed(backend.name, str(exc))
            if backend.kind == "warp" and len(pool.backends) > 1:
                threading.Thread(target=backend.rotate, daemon=True).start()
    raise OSError(f"all backends failed dialing {target_host}:{target_port}: {last_err}")


class _ThreadedHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        import sys

        exc = sys.exc_info()[1]
        if exc is not None and is_client_disconnect(exc):
            return
        super().handle_error(request, client_address)


def _parse_content_length(headers: Any) -> Tuple[Optional[int], Optional[str]]:
    raw = headers.get("Content-Length")
    if raw is None or not str(raw).strip():
        return 0, None
    try:
        val = int(str(raw).strip())
    except ValueError:
        return None, "invalid Content-Length header"
    if val < 0:
        return None, "negative Content-Length header"
    return val, None


def _make_forward_handler(pool: BackendPool, dial_timeout: float = 10.0):
    class ForwardConnectHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_CONNECT(self) -> None:
            try:
                host, port = _parse_host_port(self.path, 443)
            except ValueError as exc:
                self.send_error(400, str(exc))
                return
            try:
                upstream, _backend = _dial_with_failover(pool, host, port, timeout=dial_timeout)
            except OSError as exc:
                self.send_error(502, str(exc))
                return
            try:
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                _relay_bidirectional(self.connection, upstream)
            finally:
                try:
                    upstream.close()
                except OSError:
                    pass
                self.close_connection = True

        def _forward_plain(self) -> None:
            parsed = urlsplit(self.path)
            host = parsed.hostname
            if not host:
                host_hdr = self.headers.get("Host", "")
                if not host_hdr:
                    self.send_error(400, "missing target host")
                    return
                host, port = _parse_host_port(host_hdr, 80)
                req_path = self.path
            else:
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                req_path = parsed.path or "/"
                if parsed.query:
                    req_path += f"?{parsed.query}"

            length, len_err = _parse_content_length(self.headers)
            if len_err is not None or length is None:
                self.send_error(400, len_err or "invalid Content-Length")
                return
            body = self.rfile.read(length) if length > 0 else b""
            try:
                upstream, _backend = _dial_with_failover(pool, host, port, timeout=dial_timeout)
            except OSError as exc:
                self.send_error(502, str(exc))
                return
            conn = http.client.HTTPConnection(host, port, timeout=30.0)
            conn.sock = upstream
            try:
                out_headers = {
                    k: v for k, v in self.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS
                }
                conn.request(self.command, req_path, body=body, headers=out_headers)
                resp = conn.getresponse()
                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in _HOP_BY_HOP_HEADERS:
                        self.send_header(k, v)
                self.end_headers()
                while True:
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException) as exc:
                try:
                    self.send_error(502, str(exc))
                except OSError:
                    pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

        do_GET = _forward_plain
        do_POST = _forward_plain
        do_PUT = _forward_plain
        do_DELETE = _forward_plain
        do_PATCH = _forward_plain
        do_HEAD = _forward_plain
        do_OPTIONS = _forward_plain

    return ForwardConnectHandler


def _make_reverse_handler(
    pool: BackendPool,
    upstream_url: str,
    *,
    retry_statuses: Sequence[int] = (429, 403),
    max_retries: int = 2,
    max_body_bytes: int = 10 * 1024 * 1024,
    dial_timeout: float = 10.0,
):
    parsed_up = urlsplit(upstream_url.rstrip("/"))
    up_scheme = (parsed_up.scheme or "https").lower()
    up_host = parsed_up.hostname or "opencode.ai"
    up_port = parsed_up.port or (443 if up_scheme == "https" else 80)
    up_base_path = parsed_up.path.rstrip("/")
    retry_set: Set[int] = set(int(s) for s in retry_statuses)

    class ReverseRetryHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _handle(self) -> None:
            content_len, len_err = _parse_content_length(self.headers)
            if len_err is not None or content_len is None:
                self.send_error(400, len_err or "invalid Content-Length")
                return
            can_retry = content_len <= max_body_bytes
            body = self.rfile.read(content_len) if (content_len > 0 and can_retry) else None
            if not can_retry and content_len > 0:
                body = self.rfile.read(content_len)

            target_path = f"{up_base_path}{self.path}" if up_base_path else self.path
            out_headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower() not in _HOP_BY_HOP_HEADERS and k.lower() != "host"
            }
            out_headers["Host"] = f"{up_host}:{up_port}" if up_port not in (80, 443) else up_host

            attempts = (max_retries + 1) if can_retry else 1
            tried_backends: List[str] = []
            last_error = ""
            last_status = 502
            last_reason = "Bad Gateway"
            last_headers: List[Tuple[str, str]] = []
            last_body: bytes = b""

            for attempt in range(attempts):
                backend = pool.select(exclude=tried_backends) or pool.select()
                if backend is None:
                    last_error = "no egress backends configured"
                    break
                tried_backends.append(backend.name)
                t0 = time.monotonic()
                conn: Optional[http.client.HTTPConnection] = None
                try:
                    raw_sock = backend.dial(up_host, up_port, timeout=dial_timeout)
                    if up_scheme == "https":
                        ctx = ssl.create_default_context()
                        tls_sock = ctx.wrap_socket(raw_sock, server_hostname=up_host)
                        conn = http.client.HTTPSConnection(up_host, up_port, timeout=60.0)
                        conn.sock = tls_sock
                    else:
                        conn = http.client.HTTPConnection(up_host, up_port, timeout=60.0)
                        conn.sock = raw_sock
                    conn.request(self.command, target_path, body=body, headers=out_headers)
                    resp = conn.getresponse()
                    pool.mark_ok(backend.name, latency_ms=int((time.monotonic() - t0) * 1000))

                    if resp.status in retry_set and attempt < attempts - 1:
                        err_body = resp.read(65536)
                        pool.mark_burnt(backend.name)
                        if backend.kind == "warp" and len(pool.backends) > 1:
                            threading.Thread(target=backend.rotate, daemon=True).start()
                        last_status, last_reason = resp.status, resp.reason
                        last_headers = resp.getheaders()
                        last_body = err_body
                        continue

                    if resp.status in retry_set:
                        err_body = resp.read(65536)
                        if resp.status == 429 or _QUOTA_BODY_RE.search(err_body.decode("utf-8", errors="ignore")):
                            pool.mark_burnt(backend.name)
                        self._send_buffered(resp.status, resp.reason, resp.getheaders(), err_body)
                        return

                    # Stream response pass-through (SSE-friendly).
                    self.send_response(resp.status, resp.reason)
                    has_len = False
                    for k, v in resp.getheaders():
                        low = k.lower()
                        if low in _HOP_BY_HOP_HEADERS:
                            continue
                        if low == "content-length":
                            has_len = True
                        self.send_header(k, v)
                    if not has_len:
                        self.send_header("Connection", "close")
                        self.close_connection = True
                    self.end_headers()
                    is_sse = "text/event-stream" in (resp.getheader("Content-Type") or "").lower()
                    while True:
                        chunk = resp.read(4096 if is_sse else 16384)
                        if not chunk:
                            break
                        if is_sse and _QUOTA_BODY_RE.search(chunk.decode("utf-8", errors="ignore")):
                            pool.mark_burnt(backend.name)
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    return
                except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
                    last_error = str(exc)
                    pool.mark_failed(backend.name, last_error)
                    if attempt < attempts - 1:
                        continue
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except OSError:
                            pass

            if last_body or last_headers:
                self._send_buffered(last_status, last_reason, last_headers, last_body)
            else:
                self.send_error(502, last_error or "upstream request failed")

        def _send_buffered(
            self,
            status: int,
            reason: str,
            headers: List[Tuple[str, str]],
            payload: bytes,
        ) -> None:
            self.send_response(status, reason)
            for k, v in headers:
                low = k.lower()
                if low in _HOP_BY_HOP_HEADERS or low == "content-length":
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)
            self.wfile.flush()

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_DELETE = _handle
        do_PATCH = _handle
        do_HEAD = _handle
        do_OPTIONS = _handle

    return ReverseRetryHandler


class LocalProxyServer:
    """Hosts the local forward CONNECT proxy and optional reverse-proxy listener."""

    def __init__(
        self,
        pool: BackendPool,
        *,
        host: str = DEFAULT_PROXY_HOST,
        port: int = DEFAULT_PROXY_PORT,
        reverse_port: int = 0,
        reverse_upstream: str = "https://opencode.ai",
        retry_statuses: Sequence[int] = (429, 403),
        max_retries: int = 2,
        max_body_bytes: int = 10 * 1024 * 1024,
        dial_timeout: float = 10.0,
    ) -> None:
        self.pool = pool
        self.host = host
        self.port = int(port)
        self.reverse_port = int(reverse_port)
        self.reverse_upstream = reverse_upstream
        self.retry_statuses = tuple(retry_statuses)
        self.max_retries = int(max_retries)
        self.max_body_bytes = int(max_body_bytes)
        self.dial_timeout = float(dial_timeout)
        self._forward_server: Optional[_ThreadedHTTPServer] = None
        self._reverse_server: Optional[_ThreadedHTTPServer] = None
        self._threads: List[threading.Thread] = []
        self._stop_event = threading.Event()

    @property
    def forward_address(self) -> Optional[Tuple[str, int]]:
        if self._forward_server is None:
            return None
        addr = self._forward_server.server_address
        return str(addr[0]), int(addr[1])

    @property
    def reverse_address(self) -> Optional[Tuple[str, int]]:
        if self._reverse_server is None:
            return None
        addr = self._reverse_server.server_address
        return str(addr[0]), int(addr[1])

    def start(self) -> None:
        fwd_handler = _make_forward_handler(self.pool, dial_timeout=self.dial_timeout)
        try:
            self._forward_server = _ThreadedHTTPServer((self.host, self.port), fwd_handler)
        except OSError as exc:
            raise translate_os_error(exc, f"forward proxy bind {self.host}:{self.port}") from exc
        t_fwd = threading.Thread(target=self._forward_server.serve_forever, daemon=True)
        t_fwd.start()
        self._threads.append(t_fwd)

        if self.reverse_port > 0 or self.reverse_port == -1:
            bind_port = 0 if self.reverse_port == -1 else self.reverse_port
            rev_handler = _make_reverse_handler(
                self.pool,
                self.reverse_upstream,
                retry_statuses=self.retry_statuses,
                max_retries=self.max_retries,
                max_body_bytes=self.max_body_bytes,
                dial_timeout=self.dial_timeout,
            )
            try:
                self._reverse_server = _ThreadedHTTPServer((self.host, bind_port), rev_handler)
            except OSError as exc:
                self.stop()
                raise translate_os_error(exc, f"reverse proxy bind {self.host}:{bind_port}") from exc
            t_rev = threading.Thread(target=self._reverse_server.serve_forever, daemon=True)
            t_rev.start()
            self._threads.append(t_rev)

    def stop(self) -> None:
        self._stop_event.set()
        for srv in (self._forward_server, self._reverse_server):
            if srv is not None:
                try:
                    srv.shutdown()
                    srv.server_close()
                except OSError:
                    pass
        self._forward_server = None
        self._reverse_server = None


# ---------------------------------------------------------------------------
# Daemon lifecycle (reuses shared sethop.util PID helpers)
# ---------------------------------------------------------------------------


def proxy_daemon_status(paths: Paths) -> Dict[str, Any]:
    meta = read_pid_state(paths.proxy_daemon_file)
    if not meta:
        return {"running": False, "pid": None, "host": None, "port": None, "reverse_port": 0}
    try:
        pid = int(meta.get("pid") or 0)
    except (ValueError, TypeError):
        pid = 0
    if not is_pid_alive(pid):
        remove_pid_state(paths.proxy_daemon_file, expected_pid=pid if pid > 0 else None)
        return {"running": False, "pid": None, "host": None, "port": None, "reverse_port": 0}
    return {
        "running": True,
        "pid": pid,
        "host": meta.get("host"),
        "port": meta.get("port"),
        "reverse_port": int(meta.get("reverse_port") or 0),
        "started_at": meta.get("started_at"),
        "log_file": str(paths.proxy_log_file),
    }


def start_proxy_daemon(
    paths: Paths,
    *,
    config_path: Optional[Path] = None,
    profile: Optional[str] = None,
) -> Tuple[int, Dict[str, Any]]:
    st = proxy_daemon_status(paths)
    if st["running"]:
        return 0, st
    args = ["-m", "sethop", "proxy", "start", "--foreground"]
    if config_path is not None:
        args.extend(["--config", str(config_path)])
    if profile:
        args.extend(["--profile", profile])
    try:
        proc = spawn_detached_python(args, paths.proxy_log_file, add_pkg_root=Path(__file__).resolve().parent.parent)
    except OSError as exc:
        return 1, {"running": False, "error": str(exc)}

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        st = proxy_daemon_status(paths)
        if st["running"]:
            return 0, st
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    return 1, {"running": False, "error": "proxy daemon failed to start", "log_file": str(paths.proxy_log_file)}


def stop_proxy_daemon(paths: Paths) -> Tuple[int, str]:
    st = proxy_daemon_status(paths)
    if not st["running"]:
        return 0, "Proxy daemon is not running"
    pid = int(st["pid"])
    if os.name == "nt":
        run_cmd(["taskkill", "/PID", str(pid), "/F"], timeout=10.0)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and is_pid_alive(pid):
        time.sleep(0.1)
    remove_pid_state(paths.proxy_daemon_file, expected_pid=pid)
    return 0, f"Stopped proxy daemon (PID {pid})"


def serve_proxy(paths: Paths, cfg: Optional[ConfigResult] = None) -> int:
    config = cfg or load_config(paths=paths)
    from .router import BurntPool

    burnt = BurntPool(paths.guard_state_file, reset_time_utc=str(config.get("quota", "reset_time_utc", "01:05")))
    pool = BackendPool.from_config(
        config,
        burnt_checker=burnt.is_burnt,
        burn_fn=burnt.burn,
        recycle_fn=burnt.recycle_oldest,
    )
    server = LocalProxyServer(
        pool,
        host=str(config.get("proxy", "listen_host", DEFAULT_PROXY_HOST)),
        port=int(config.get("proxy", "listen_port", DEFAULT_PROXY_PORT)),
        reverse_port=int(config.get("proxy", "reverse_port", 0)),
        reverse_upstream=str(config.get("proxy", "reverse_upstream", "https://opencode.ai")),
        retry_statuses=list(config.get("proxy", "retry_statuses", [429, 403])),
        max_retries=int(config.get("proxy", "max_retries", 2)),
        max_body_bytes=int(config.get("proxy", "max_body_bytes", 10 * 1024 * 1024)),
    )

    def _handle_sig(signum: int, frame: object) -> None:
        server._stop_event.set()

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except ValueError:
        pass

    my_pid = os.getpid()
    try:
        server.start()
        fwd_addr = server.forward_address or (server.host, server.port)
        rev_addr = server.reverse_address
        write_pid_state(
            paths.proxy_daemon_file,
            {
                "pid": my_pid,
                "host": fwd_addr[0],
                "port": fwd_addr[1],
                "reverse_port": rev_addr[1] if rev_addr else 0,
                "started_at": datetime.now(tz=timezone.utc).replace(microsecond=0).isoformat(),
                "log_file": str(paths.proxy_log_file),
            },
        )
        while not server._stop_event.wait(0.25):
            pass
    finally:
        server.stop()
        remove_pid_state(paths.proxy_daemon_file, expected_pid=my_pid)
        try:
            signal.signal(signal.SIGINT, prev_int)
            if prev_term is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_term)
        except ValueError:
            pass
    return 0


__all__ = [
    "DEFAULT_PROXY_HOST",
    "DEFAULT_PROXY_PORT",
    "LocalProxyServer",
    "proxy_daemon_status",
    "serve_proxy",
    "start_proxy_daemon",
    "stop_proxy_daemon",
]
