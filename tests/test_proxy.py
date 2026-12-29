from __future__ import annotations

import http.server
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.backends import BackendConfig, BackendPool, EgressBackend, HttpProxyBackend  # noqa: E402
from sethop.proxy import LocalProxyServer  # noqa: E402


class _DirectBackend(EgressBackend):
    """Test backend dialing a local loopback target port directly."""

    def __init__(self, name: str, target_port: int, *, fail: bool = False) -> None:
        super().__init__(BackendConfig(name, "http", f"http://127.0.0.1:{target_port}"))
        self._target_port = target_port
        self._fail = fail

    def dial(self, target_host: str, target_port: int, timeout: float = 10.0) -> socket.socket:
        if self._fail:
            raise OSError(f"backend {self.name} down")
        return socket.create_connection(("127.0.0.1", self._target_port), timeout=timeout)


def _start_http_upstream(status: int, body: bytes, content_type: str = "application/json"):
    hits: List[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0") or "0")
            payload = self.rfile.read(n).decode("utf-8", errors="ignore")
            hits.append(payload)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            hits.append("GET:" + self.path)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1], hits


class ProxyTests(unittest.TestCase):
    def test_reverse_proxy_retries_429_across_pool_and_streams_sse(self) -> None:
        up1, port1, hits1 = _start_http_upstream(429, b'{"error":"Free usage limit reached"}')
        up2, port2, hits2 = _start_http_upstream(200, b'data: {"ok":true}\n\n', content_type="text/event-stream")
        b1 = _DirectBackend("first", port1)
        b1.health.egress_ip = "2001:db8:aa::1"
        b2 = _DirectBackend("second", port2)
        b2.health.egress_ip = "2001:db8:bb::1"
        pool = BackendPool([b1, b2], strategy="priority")

        proxy = LocalProxyServer(
            pool,
            host="127.0.0.1",
            port=0,
            reverse_port=-1,
            reverse_upstream="http://127.0.0.1:1",
            retry_statuses=(429, 403),
            max_retries=2,
        )
        proxy.start()
        try:
            _, rev_port = proxy.reverse_address
            req = urllib.request.Request(
                f"http://127.0.0.1:{rev_port}/v1/chat",
                data=b'{"msg":"hello"}',
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read()
            self.assertIn(b'data: {"ok":true}', body)
            self.assertEqual(hits1, ['{"msg":"hello"}'])
            self.assertEqual(hits2, ['{"msg":"hello"}'])
            self.assertTrue(b1.health.burnt)
            self.assertFalse(b2.health.burnt)
        finally:
            proxy.stop()
            up1.shutdown()
            up1.server_close()
            up2.shutdown()
            up2.server_close()

    def test_forward_proxy_connect_failover(self) -> None:
        up, up_port, _ = _start_http_upstream(200, b"ok-plain")
        dead = _DirectBackend("dead", up_port, fail=True)
        alive = _DirectBackend("alive", up_port, fail=False)
        pool = BackendPool([dead, alive], strategy="priority")

        proxy = LocalProxyServer(pool, host="127.0.0.1", port=0)
        proxy.start()
        try:
            _, fwd_port = proxy.forward_address
            s = socket.create_connection(("127.0.0.1", fwd_port), timeout=5.0)
            try:
                s.sendall(f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\nHost: 127.0.0.1:{up_port}\r\n\r\n".encode())
                reply = s.recv(4096)
                self.assertIn(b"200 Connection Established", reply)
                s.sendall(b"GET /ping HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
                resp = b""
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    resp += chunk
                self.assertIn(b"ok-plain", resp)
                self.assertFalse(dead.health.healthy)
                self.assertTrue(alive.health.healthy)
            finally:
                s.close()
        finally:
            proxy.stop()
            up.shutdown()
            up.server_close()

    def test_reverse_proxy_returns_429_when_retries_exhausted(self) -> None:
        up1, port1, _ = _start_http_upstream(429, b'{"error":"limit"}')
        pool = BackendPool([_DirectBackend("only", port1)])
        proxy = LocalProxyServer(
            pool,
            host="127.0.0.1",
            port=0,
            reverse_port=-1,
            reverse_upstream="http://127.0.0.1:1",
            retry_statuses=(429,),
            max_retries=1,
        )
        proxy.start()
        try:
            _, rev_port = proxy.reverse_address
            req = urllib.request.Request(f"http://127.0.0.1:{rev_port}/v1/chat", data=b"{}", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5.0)
            self.assertEqual(ctx.exception.code, 429)
        finally:
            proxy.stop()
            up1.shutdown()
            up1.server_close()


if __name__ == "__main__":
    unittest.main()
