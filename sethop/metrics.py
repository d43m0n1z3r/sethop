"""Prometheus exposition formatter and local HTTP metrics server."""

from __future__ import annotations

import http.server
import json
import signal
import threading
import time
from typing import Callable, List, Optional, Tuple

from .collector import Collector, Snapshot
from .errors import is_client_disconnect, translate_os_error

DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 9100


def _esc_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def parse_bind_address(spec: Optional[str]) -> Tuple[str, int]:
    """Parse HOST:PORT (or :PORT or PORT) with safe loopback default."""
    if not spec:
        return DEFAULT_BIND_HOST, DEFAULT_BIND_PORT
    raw = spec.strip()
    if raw.startswith("[") and "]:" in raw:
        host, port_s = raw[1:].rsplit("]:", 1)
    elif raw.count(":") == 1:
        host, port_s = raw.split(":", 1)
        host = host or DEFAULT_BIND_HOST
    elif raw.isdigit():
        return DEFAULT_BIND_HOST, int(raw)
    else:
        return raw, DEFAULT_BIND_PORT
    port = int(port_s)
    if not (1 <= port <= 65535):
        raise ValueError(f"port out of range: {port}")
    return host, port


def format_prometheus(snapshot: Snapshot, usage: Optional[dict] = None) -> str:
    """Render a Snapshot in Prometheus text exposition format 0.0.4."""
    lines: List[str] = [
        "# HELP sethop_up Whether the sethop collector is up.",
        "# TYPE sethop_up gauge",
        "sethop_up 1",
        "",
        "# HELP sethop_proxy_open Whether the local WARP proxy port is accepting connections.",
        "# TYPE sethop_proxy_open gauge",
        f"sethop_proxy_open {1 if snapshot.proxy_open else 0}",
        "",
        "# HELP sethop_warp_connected Whether Cloudflare WARP reports connected.",
        "# TYPE sethop_warp_connected gauge",
        f"sethop_warp_connected {1 if snapshot.warp_status == 'connected' else 0}",
        "",
        "# HELP sethop_egress_latency_ms Measured egress trace latency in milliseconds.",
        "# TYPE sethop_egress_latency_ms gauge",
    ]
    if snapshot.egress_latency_ms is not None:
        lines.append(f"sethop_egress_latency_ms {snapshot.egress_latency_ms}")
    else:
        lines.append("sethop_egress_latency_ms NaN")

    lines.extend([
        "",
        "# HELP sethop_service_up Whether each monitored service is active (1) or not (0).",
        "# TYPE sethop_service_up gauge",
    ])
    for svc in snapshot.services:
        val = 1 if svc.state == "active" else 0
        lines.append(f'sethop_service_up{{service="{_esc_label(svc.key)}"}} {val}')

    hops_total = max(snapshot.rotation_count, snapshot.guard_hops or 0)
    lines.extend([
        "",
        "# HELP sethop_quota_hits_total Cumulative quota hits observed in logs.",
        "# TYPE sethop_quota_hits_total counter",
        f"sethop_quota_hits_total {snapshot.quota_hit_count}",
        "",
        "# HELP sethop_hops_total Cumulative IP rotations/hops completed.",
        "# TYPE sethop_hops_total counter",
        f"sethop_hops_total {hops_total}",
        "",
        "# HELP sethop_burnt_blocks Number of burnt IP blocks recorded by the guard.",
        "# TYPE sethop_burnt_blocks gauge",
        f"sethop_burnt_blocks {snapshot.guard_burnt_count}",
        "",
        "# HELP sethop_hop_duration_seconds Duration of the most recent hop in seconds.",
        "# TYPE sethop_hop_duration_seconds gauge",
    ])
    if snapshot.last_hop_duration_s is not None:
        lines.append(f"sethop_hop_duration_seconds {snapshot.last_hop_duration_s:.3f}")
    else:
        lines.append("sethop_hop_duration_seconds NaN")

    lines.extend([
        "",
        "# HELP sethop_heal_actions_total Cumulative self-heal actions by action and result.",
        "# TYPE sethop_heal_actions_total counter",
    ])
    for key, count in sorted(snapshot.heal_actions_total.items()):
        if ":" in key:
            action, result = key.split(":", 1)
        else:
            action, result = key, "unknown"
        lines.append(
            f'sethop_heal_actions_total{{action="{_esc_label(action)}",result="{_esc_label(result)}"}} {count}'
        )

    lines.extend([
        "",
        "# HELP sethop_last_refresh_timestamp_seconds Unix timestamp of the last collector refresh.",
        "# TYPE sethop_last_refresh_timestamp_seconds gauge",
        f"sethop_last_refresh_timestamp_seconds {snapshot.timestamp_epoch:.3f}",
        "",
        "# HELP sethop_backend_info Active router backend metadata (value is always 1).",
        "# TYPE sethop_backend_info gauge",
        (
            f'sethop_backend_info{{backend="{_esc_label(getattr(snapshot, "backend", "warp"))}",'
            f'rootless="{"1" if getattr(snapshot, "rootless", False) else "0"}",'
            f'shim="{_esc_label(getattr(snapshot, "shim_kind", "none"))}"}} 1'
        ),
        "",
        "# HELP sethop_pool_endpoints_healthy Number of healthy egress pool endpoints.",
        "# TYPE sethop_pool_endpoints_healthy gauge",
        f"sethop_pool_endpoints_healthy {int(getattr(snapshot, 'pool_healthy', 0) or 0)}",
        "",
        "# HELP sethop_pool_endpoints_total Total configured egress pool endpoints.",
        "# TYPE sethop_pool_endpoints_total gauge",
        f"sethop_pool_endpoints_total {int(getattr(snapshot, 'pool_total', 0) or 0)}",
    ])

    if isinstance(usage, dict):
        oc = usage.get("opencode") if isinstance(usage.get("opencode"), dict) else {}
        win = oc.get("window") if isinstance(oc.get("window"), dict) else {}
        rt = usage.get("routing") if isinstance(usage.get("routing"), dict) else {}
        lines.extend([
            "",
            "# HELP sethop_usage_tokens_total OpenCode token usage in the tracked window by type.",
            "# TYPE sethop_usage_tokens_total gauge",
            f'sethop_usage_tokens_total{{type="input"}} {int(win.get("tokens_input", 0) or 0)}',
            f'sethop_usage_tokens_total{{type="output"}} {int(win.get("tokens_output", 0) or 0)}',
            f'sethop_usage_tokens_total{{type="reasoning"}} {int(win.get("tokens_reasoning", 0) or 0)}',
            f'sethop_usage_tokens_total{{type="cache_read"}} {int(win.get("tokens_cache_read", 0) or 0)}',
            f'sethop_usage_tokens_total{{type="cache_write"}} {int(win.get("tokens_cache_write", 0) or 0)}',
            "",
            "# HELP sethop_usage_sessions_total OpenCode sessions in the tracked window.",
            "# TYPE sethop_usage_sessions_total gauge",
            f'sethop_usage_sessions_total {int(win.get("sessions", 0) or 0)}',
            "",
            "# HELP sethop_usage_messages_total OpenCode assistant messages in the tracked window.",
            "# TYPE sethop_usage_messages_total gauge",
            f'sethop_usage_messages_total {int(win.get("messages", 0) or 0)}',
            "",
            "# HELP sethop_usage_cost_usd Estimated OpenCode cost (USD) in the tracked window.",
            "# TYPE sethop_usage_cost_usd gauge",
            f'sethop_usage_cost_usd {float(win.get("cost_usd", 0.0) or 0.0):.4f}',
            "",
            "# HELP sethop_usage_unique_egress_ips Unique post-hop egress IPs observed in the tracked window.",
            "# TYPE sethop_usage_unique_egress_ips gauge",
            f'sethop_usage_unique_egress_ips {int(rt.get("unique_egress_ips", 0) or 0)}',
        ])

    lines.append("")
    return "\n".join(lines)


class _ReusableMetricsServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        import sys

        exc = sys.exc_info()[1]
        if exc is not None and is_client_disconnect(exc):
            return
        super().handle_error(request, client_address)


class MetricsServer:
    """Lightweight loopback-first HTTP server exposing /metrics and /healthz."""

    def __init__(
        self,
        collector: Collector,
        host: str = DEFAULT_BIND_HOST,
        port: int = DEFAULT_BIND_PORT,
        refresh_interval: float = 5.0,
        refresh_on_scrape: bool = False,
    ) -> None:
        self.collector = collector
        self.host = host
        self.port = port
        self.refresh_interval = max(1.0, float(refresh_interval))
        self.refresh_on_scrape = refresh_on_scrape
        self._usage_tracker = None
        try:
            from .usage import UsageTracker

            self._usage_tracker = UsageTracker(collector.paths, history_store=collector.history, config=collector.config, ttl_seconds=30.0)
        except Exception:
            self._usage_tracker = None
        self._stop_event = threading.Event()
        self._server: Optional[http.server.ThreadingHTTPServer] = None
        self._refresh_thread: Optional[threading.Thread] = None
        self._server_thread: Optional[threading.Thread] = None

    def _get_snapshot(self) -> Snapshot:
        if self.refresh_on_scrape or self.collector.last_snapshot is None:
            return self.collector.refresh(force_egress=False)
        return self.collector.last_snapshot

    def _make_handler(self):
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                try:
                    path = self.path.split("?", 1)[0]
                    if path == "/metrics":
                        snap = parent._get_snapshot()
                        usage_data = parent._usage_tracker.get(days=7) if parent._usage_tracker is not None else None
                        body = format_prometheus(snap, usage=usage_data).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif path == "/healthz":
                        snap = parent._get_snapshot()
                        payload = {
                            "ok": True,
                            "schema_version": snap.schema_version,
                            "timestamp": snap.timestamp,
                            "read_only": snap.read_only,
                        }
                        body = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        body = b"not found\n"
                        self.send_response(404)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                except OSError as exc:
                    if is_client_disconnect(exc):
                        return
                    try:
                        body = b"internal server error\n"
                        self.send_response(500)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except OSError:
                        pass
                except Exception:
                    try:
                        body = b"internal server error\n"
                        self.send_response(500)
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except OSError:
                        pass

            def log_message(self, format: str, *args: object) -> None:
                return  # keep stdout/stderr quiet

        return Handler

    @property
    def bound_address(self) -> Tuple[str, int]:
        if self._server is not None:
            addr = self._server.server_address
            return str(addr[0]), int(addr[1])
        return self.host, self.port

    def start(self, background: bool = False) -> None:
        self._stop_event.clear()
        self.collector.refresh(force_egress=True)
        try:
            self._server = _ReusableMetricsServer(
                (self.host, self.port),
                self._make_handler(),
            )
        except OSError as exc:
            raise translate_os_error(exc, f"metrics server bind {self.host}:{self.port}") from exc

        def _bg_refresh() -> None:
            while not self._stop_event.wait(self.refresh_interval):
                try:
                    self.collector.refresh(force_egress=False)
                except Exception:
                    pass

        self._refresh_thread = threading.Thread(target=_bg_refresh, daemon=True)
        self._refresh_thread.start()

        if background:
            self._server_thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._server_thread.start()
            return

        try:
            self._server.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop_event.set()
        srv = self._server
        self._server = None
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass


def serve_metrics(
    collector: Collector,
    bind: Optional[str] = None,
    refresh_interval: float = 5.0,
    on_started: Optional[Callable[[str, int], None]] = None,
) -> int:
    """Run the metrics HTTP server until SIGINT/SIGTERM."""
    host, port = parse_bind_address(bind)
    server = MetricsServer(collector, host=host, port=port, refresh_interval=refresh_interval)

    def _handle_sig(signum: int, frame: object) -> None:
        threading.Thread(target=server.stop, daemon=True).start()

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM) if hasattr(signal, "SIGTERM") else None
    try:
        signal.signal(signal.SIGINT, _handle_sig)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_sig)
    except ValueError:
        pass  # non-main thread

    try:
        server.start(background=True)
        bound_host, bound_port = server.bound_address
        if on_started is not None:
            on_started(bound_host, bound_port)
        while not server._stop_event.wait(0.25):
            pass
    finally:
        server.stop()
        try:
            signal.signal(signal.SIGINT, prev_int)
            if prev_term is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_term)
        except ValueError:
            pass
    return 0


__all__ = [
    "DEFAULT_BIND_HOST",
    "DEFAULT_BIND_PORT",
    "MetricsServer",
    "format_prometheus",
    "parse_bind_address",
    "serve_metrics",
]
