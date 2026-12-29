from __future__ import annotations

import base64
import socket
import struct
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.backends import (  # noqa: E402
    BackendConfig,
    BackendPool,
    HttpProxyBackend,
    Socks5Backend,
    http_connect,
    redact_proxy_url,
    socks5_connect,
)


def _start_echo_server() -> tuple[socket.socket, int, threading.Thread]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def _run() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            try:
                data = conn.recv(4096)
                if data:
                    conn.sendall(b"ECHO:" + data)
            except OSError:
                pass
            finally:
                conn.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return srv, port, t


def _start_http_connect_proxy(*, require_auth: str | None = None) -> tuple[socket.socket, int]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def _handle(conn: socket.socket) -> None:
        up = None
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf += chunk
            head = buf.decode("latin-1")
            lines = head.split("\r\n")
            target = lines[0].split()[1]
            if require_auth is not None:
                expected = "Basic " + base64.b64encode(require_auth.encode()).decode()
                auth_ok = any(
                    ln.lower().startswith("proxy-authorization:") and ln.split(":", 1)[1].strip() == expected
                    for ln in lines[1:]
                )
                if not auth_ok:
                    conn.sendall(b"HTTP/1.1 407 Proxy Auth Required\r\n\r\n")
                    return
            host, p_s = target.rsplit(":", 1)
            up = socket.create_connection((host, int(p_s)), timeout=3.0)
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            data = conn.recv(4096)
            if data:
                up.sendall(data)
                resp = up.recv(4096)
                if resp:
                    conn.sendall(resp)
        except OSError:
            pass
        finally:
            if up is not None:
                up.close()
            conn.close()

    def _serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=_handle, args=(c,), daemon=True).start()

    threading.Thread(target=_serve, daemon=True).start()
    return srv, port


def _start_socks5_proxy(*, user: str | None = None, pwd: str | None = None) -> tuple[socket.socket, int]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def _rx(sock: socket.socket, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            c = sock.recv(n - len(out))
            if not c:
                raise OSError("eof")
            out.extend(c)
        return bytes(out)

    def _handle(conn: socket.socket) -> None:
        up = None
        try:
            ver, nmethods = _rx(conn, 2)
            methods = _rx(conn, nmethods)
            if ver != 5:
                return
            if user is not None:
                if 2 not in methods:
                    conn.sendall(b"\x05\xff")
                    return
                conn.sendall(b"\x05\x02")
                _aver = _rx(conn, 1)[0]
                ulen = _rx(conn, 1)[0]
                got_u = _rx(conn, ulen).decode()
                plen = _rx(conn, 1)[0]
                got_p = _rx(conn, plen).decode()
                if got_u != user or got_p != pwd:
                    conn.sendall(b"\x01\x01")
                    return
                conn.sendall(b"\x01\x00")
            else:
                conn.sendall(b"\x05\x00")

            _v, _cmd, _rsv, atyp = _rx(conn, 4)
            if atyp == 1:
                host = socket.inet_ntoa(_rx(conn, 4))
            elif atyp == 3:
                dlen = _rx(conn, 1)[0]
                host = _rx(conn, dlen).decode()
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, _rx(conn, 16))
            else:
                conn.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            dst_port = struct.unpack("!H", _rx(conn, 2))[0]
            up = socket.create_connection((host, dst_port), timeout=3.0)
            conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            data = conn.recv(4096)
            if data:
                up.sendall(data)
                resp = up.recv(4096)
                if resp:
                    conn.sendall(resp)
        except OSError:
            pass
        finally:
            if up is not None:
                up.close()
            conn.close()

    def _serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                break
            threading.Thread(target=_handle, args=(c,), daemon=True).start()

    threading.Thread(target=_serve, daemon=True).start()
    return srv, port


class BackendsTests(unittest.TestCase):
    def test_http_connect_with_and_without_auth(self) -> None:
        echo_srv, echo_port, _ = _start_echo_server()
        proxy_srv, proxy_port = _start_http_connect_proxy(require_auth="alice:s3cr3t")
        try:
            with self.assertRaises(OSError):
                http_connect("127.0.0.1", proxy_port, "127.0.0.1", echo_port, timeout=3.0)
            sock = http_connect(
                "127.0.0.1",
                proxy_port,
                "127.0.0.1",
                echo_port,
                auth=("alice", "s3cr3t"),
                timeout=3.0,
            )
            try:
                sock.sendall(b"ping")
                self.assertEqual(sock.recv(64), b"ECHO:ping")
            finally:
                sock.close()
        finally:
            proxy_srv.close()
            echo_srv.close()

    def test_socks5_no_auth_and_user_pass(self) -> None:
        echo_srv, echo_port, _ = _start_echo_server()
        s5_open, s5_open_port = _start_socks5_proxy()
        s5_auth, s5_auth_port = _start_socks5_proxy(user="bob", pwd="pw1")
        try:
            s1 = socks5_connect("127.0.0.1", s5_open_port, "127.0.0.1", echo_port, timeout=3.0)
            try:
                s1.sendall(b"hi")
                self.assertEqual(s1.recv(64), b"ECHO:hi")
            finally:
                s1.close()

            with self.assertRaises(OSError):
                socks5_connect("127.0.0.1", s5_auth_port, "127.0.0.1", echo_port, timeout=3.0)
            s2 = socks5_connect(
                "127.0.0.1",
                s5_auth_port,
                "localhost",
                echo_port,
                username="bob",
                password="pw1",
                timeout=3.0,
            )
            try:
                s2.sendall(b"ok")
                self.assertEqual(s2.recv(64), b"ECHO:ok")
            finally:
                s2.close()
        finally:
            s5_open.close()
            s5_auth.close()
            echo_srv.close()

    def test_pool_strategies_and_burnt_skip_recycle(self) -> None:
        b1 = HttpProxyBackend(BackendConfig("a", "http", "http://127.0.0.1:1001"))
        b2 = Socks5Backend(BackendConfig("b", "socks5", "socks5h://u:p@127.0.0.1:1002"))
        b3 = HttpProxyBackend(BackendConfig("c", "http", "http://127.0.0.1:1003"))
        b1.health.latency_ms = 200
        b1.health.egress_ip = "2001:db8:1::1"
        b2.health.latency_ms = 50
        b2.health.egress_ip = "2001:db8:2::1"
        b3.health.latency_ms = 120
        b3.health.egress_ip = "2001:db8:3::1"

        recycled = []
        pool = BackendPool(
            [b1, b2, b3],
            strategy="least_latency",
            recycle_fn=lambda: recycled.append(True) or "recycled",
        )
        self.assertEqual(pool.select().name, "b")

        # Mark b burnt by /64 -> least_latency moves to c.
        pool.mark_burnt("b", "2001:db8:2::99")
        self.assertEqual(pool.select().name, "c")

        # Round-robin skips burnt b.
        pool.strategy = "round_robin"
        picks = [pool.select().name for _ in range(4)]
        self.assertNotIn("b", picks)
        self.assertEqual(set(picks), {"a", "c"})

        # Mark all burnt -> triggers recycle fallback instead of returning None.
        pool.mark_burnt("a")
        pool.mark_burnt("c")
        chosen = pool.select()
        self.assertIsNotNone(chosen)
        self.assertTrue(recycled)

    def test_redact_proxy_url_masks_socks5_creds(self) -> None:
        self.assertEqual(
            redact_proxy_url("socks5h://alice:secret@127.0.0.1:1080"),
            "socks5h://***@127.0.0.1:1080",
        )


if __name__ == "__main__":
    unittest.main()
