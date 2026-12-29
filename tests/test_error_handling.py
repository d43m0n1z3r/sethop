from __future__ import annotations

import errno
import io
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import cli  # noqa: E402
from sethop.backends import BackendConfig, BackendPool, HttpProxyBackend, socks5_connect  # noqa: E402
from sethop.collector import Collector  # noqa: E402
from sethop.config import load_config  # noqa: E402
from sethop.errors import (  # noqa: E402
    BindError,
    NetworkError,
    NotFoundError,
    OperationTimeoutError,
    PermissionDeniedError,
    SethopError,
    format_exception_payload,
    is_client_disconnect,
    translate_os_error,
)
from sethop.metrics import MetricsServer  # noqa: E402
from sethop.paths import Paths  # noqa: E402
from sethop.proxy import LocalProxyServer  # noqa: E402
from sethop.util import run_cmd, safe_print  # noqa: E402
from sethop.web_server import MAX_POST_BODY_BYTES, WebDashboardServer, WebDashboardState  # noqa: E402
from tests.support import MockRunner  # noqa: E402


class ErrorHierarchyTests(unittest.TestCase):
    def test_translate_os_error_posix_and_windows_codes(self) -> None:
        self.assertIsInstance(translate_os_error(OSError(errno.EADDRINUSE, "in use"), "bind"), BindError)
        self.assertIsInstance(translate_os_error(OSError(errno.EACCES, "denied"), "open"), PermissionDeniedError)
        self.assertIsInstance(translate_os_error(OSError(errno.ENOENT, "missing"), "read"), NotFoundError)
        self.assertIsInstance(translate_os_error(OSError(errno.ECONNREFUSED, "refused"), "dial"), NetworkError)
        self.assertIsInstance(translate_os_error(OSError(errno.ETIMEDOUT, "timeout"), "dial"), OperationTimeoutError)

        # Simulate Windows winerror codes (works on Linux too).
        for winerr, expected_cls in (
            (10048, BindError),
            (10013, PermissionDeniedError),
            (10061, NetworkError),
            (10060, OperationTimeoutError),
        ):
            exc = OSError(0, "winerr")
            exc.winerror = winerr  # type: ignore[attr-defined]
            self.assertIsInstance(translate_os_error(exc, "win"), expected_cls)

    def test_is_client_disconnect_cross_platform(self) -> None:
        self.assertTrue(is_client_disconnect(BrokenPipeError()))
        self.assertTrue(is_client_disconnect(ConnectionResetError()))
        self.assertTrue(is_client_disconnect(ConnectionAbortedError()))
        w = OSError(0, "reset")
        w.winerror = 10054  # type: ignore[attr-defined]
        self.assertTrue(is_client_disconnect(w))
        self.assertFalse(is_client_disconnect(ValueError("nope")))

    def test_format_exception_payload(self) -> None:
        rc_ki, p_ki = format_exception_payload(KeyboardInterrupt())
        self.assertEqual(rc_ki, 130)
        self.assertEqual(p_ki["code"], "E_CANCELLED")

        rc_bp, _ = format_exception_payload(BrokenPipeError())
        self.assertEqual(rc_bp, 0)

        rc_se, p_se = format_exception_payload(SethopError("boom", code="E_BOOM", hint="retry"))
        self.assertEqual(rc_se, 1)
        self.assertEqual(p_se, {"ok": False, "code": "E_BOOM", "error": "boom", "hint": "retry"})


class ConsoleAndSubprocessSafetyTests(unittest.TestCase):
    def test_safe_print_on_cp1252_and_broken_pipe(self) -> None:
        raw = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
        safe_print("● ok ◐ warn ✕ err • dot ─ bar · sep", stream=cp1252_stream)
        cp1252_stream.flush()
        out = raw.getvalue().decode("cp1252")
        self.assertIn("+ ok", out)
        self.assertIn("! warn", out)
        self.assertIn("x err", out)

        class BrokenStream:
            def write(self, _s: str) -> int:
                raise BrokenPipeError()

        # Must not raise.
        safe_print("hello", stream=BrokenStream())

    def test_run_cmd_handles_nul_byte_value_error(self) -> None:
        rc, out, err, run_err = run_cmd(["echo", "bad\x00arg"])
        self.assertIsNone(rc)
        self.assertIsNotNone(run_err)


class CliErrorBoundaryTests(unittest.TestCase):
    def test_cli_main_catches_errors_and_emits_json(self) -> None:
        buf = io.StringIO()
        with mock.patch.object(cli, "_dispatch", side_effect=SethopError("bad state", code="E_TEST", hint="fix it")):
            with redirect_stdout(buf):
                rc = cli.main(["status", "--json"])
        self.assertEqual(rc, 1)
        data = json.loads(buf.getvalue())
        self.assertEqual(data, {"ok": False, "code": "E_TEST", "error": "bad state", "hint": "fix it"})

    def test_cli_main_keyboard_interrupt_and_broken_pipe(self) -> None:
        buf = io.StringIO()
        with mock.patch.object(cli, "_dispatch", side_effect=KeyboardInterrupt()):
            with redirect_stdout(buf):
                rc = cli.main(["status", "--json"])
        self.assertEqual(rc, 130)
        self.assertEqual(json.loads(buf.getvalue())["code"], "E_CANCELLED")

        with mock.patch.object(cli, "_dispatch", side_effect=BrokenPipeError()):
            self.assertEqual(cli.main(["status"]), 0)


class WebErrorHandlingTests(unittest.TestCase):
    def _make_server(self, home: Path):
        paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
        cfg = load_config(paths=paths)
        col = Collector(
            paths=paths,
            config=cfg,
            runner=MockRunner(),
            connector=lambda *a: type("S", (), {"close": lambda self: None})(),
            egress_fetcher=lambda *a: ("ip=198.51.100.1\ncolo=SIN\n", 5),
            acquire_lock=False,
        )
        state = WebDashboardState(col, refresh_interval=60.0)
        srv = WebDashboardServer(state, host="127.0.0.1", port=0)
        srv.start(background=True)
        return srv, state, col

    def test_web_post_validation_and_internal_500_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            srv, state, col = self._make_server(Path(td))
            try:
                host, port = srv.bound_address
                base = f"http://{host}:{port}"
                hdrs = {"X-Sethop-Token": state.token, "Content-Type": "application/json"}

                # Malformed JSON -> 400 E_INVALID_JSON
                req1 = urllib.request.Request(f"{base}/api/action/pause", data=b"{bad", headers=hdrs, method="POST")
                with self.assertRaises(urllib.error.HTTPError) as c1:
                    urllib.request.urlopen(req1, timeout=5.0)
                self.assertEqual(c1.exception.code, 400)
                self.assertEqual(json.loads(c1.exception.read())["code"], "E_INVALID_JSON")

                # Non-object JSON -> 400 E_INVALID_JSON
                req2 = urllib.request.Request(f"{base}/api/action/pause", data=b"[1,2]", headers=hdrs, method="POST")
                with self.assertRaises(urllib.error.HTTPError) as c2:
                    urllib.request.urlopen(req2, timeout=5.0)
                self.assertEqual(c2.exception.code, 400)

                # Oversized body -> 413 E_PAYLOAD_TOO_LARGE (send raw HTTP header)
                raw = socket.create_connection((host, port), timeout=5.0)
                try:
                    raw.sendall(
                        (
                            f"POST /api/action/pause HTTP/1.1\r\n"
                            f"Host: {host}:{port}\r\n"
                            f"X-Sethop-Token: {state.token}\r\n"
                            f"Content-Length: {MAX_POST_BODY_BYTES + 10}\r\n"
                            f"Connection: close\r\n\r\n"
                        ).encode("ascii")
                    )
                    resp_raw = raw.recv(4096)
                    self.assertIn(b"413", resp_raw.split(b"\r\n", 1)[0])
                finally:
                    raw.close()

                # Internal exception -> clean 500 JSON without traceback leak
                with mock.patch.object(state, "trigger_action", side_effect=RuntimeError("secret-db-path")):
                    req3 = urllib.request.Request(f"{base}/api/action/pause", data=b"{}", headers=hdrs, method="POST")
                    with self.assertRaises(urllib.error.HTTPError) as c3:
                        urllib.request.urlopen(req3, timeout=5.0)
                    self.assertEqual(c3.exception.code, 500)
                    body3 = json.loads(c3.exception.read())
                    self.assertEqual(body3["code"], "E_INTERNAL")
                    self.assertNotIn("secret-db-path", json.dumps(body3))

                # Bind conflict raises BindError
                srv2 = WebDashboardServer(state, host=host, port=port)
                with self.assertRaises(BindError):
                    srv2.start(background=True)
            finally:
                srv.stop()
                state.close()
                col.close()

    def test_web_app_js_has_api_fetch_and_global_error_handlers(self) -> None:
        js = (ROOT / "sethop" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("apiFetch", js)
        self.assertIn("AbortController", js)
        self.assertIn('addEventListener("unhandledrejection"', js)
        self.assertIn('addEventListener("error"', js)


class BackendErrorHardeningTests(unittest.TestCase):
    def test_collector_isolates_failing_probe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
            cfg = load_config(paths=paths)
            col = Collector(
                paths=paths,
                config=cfg,
                runner=MockRunner(),
                connector=lambda *a: (_ for _ in ()).throw(RuntimeError("boom-connect")),
                egress_fetcher=lambda *a: ("ip=198.51.100.2\n", 5),
                acquire_lock=False,
            )
            try:
                snap = col.refresh()
                d = snap.to_dict()
                self.assertIn("probe_errors", d["collector"])
            finally:
                col.close()

    def test_collector_records_probe_exception_in_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
            cfg = load_config(paths=paths)
            col = Collector(
                paths=paths,
                config=cfg,
                runner=MockRunner(),
                egress_fetcher=lambda *a: ("ip=198.51.100.2\n", 5),
                acquire_lock=False,
            )
            try:
                with mock.patch("sethop.collector.check_guard_state", side_effect=RuntimeError("guard-corrupt")):
                    snap = col.refresh()
                self.assertTrue(any("guard_state" in e for e in snap.probe_errors))
            finally:
                col.close()

    def test_metrics_server_500_and_bind_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
            cfg = load_config(paths=paths)
            col = Collector(paths=paths, config=cfg, runner=MockRunner(), acquire_lock=False)
            srv = MetricsServer(col, host="127.0.0.1", port=0)
            srv.start(background=True)
            try:
                host, port = srv.bound_address
                with mock.patch.object(srv, "_get_snapshot", side_effect=RuntimeError("boom")):
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"http://{host}:{port}/metrics", timeout=5.0)
                    self.assertEqual(ctx.exception.code, 500)

                srv2 = MetricsServer(col, host=host, port=port)
                with self.assertRaises(BindError):
                    srv2.start(background=True)
            finally:
                srv.stop()
                col.close()

    def test_proxy_invalid_content_length_and_bind_error(self) -> None:
        pool = BackendPool([HttpProxyBackend(BackendConfig("a", "http", "http://127.0.0.1:9999"))])
        proxy = LocalProxyServer(pool, host="127.0.0.1", port=0)
        proxy.start()
        try:
            host, port = proxy.forward_address
            raw = socket.create_connection((host, port), timeout=5.0)
            try:
                raw.sendall(b"POST http://127.0.0.1:9999/x HTTP/1.1\r\nHost: 127.0.0.1:9999\r\nContent-Length: nope\r\nConnection: close\r\n\r\n")
                resp = raw.recv(4096)
                self.assertIn(b"400", resp.split(b"\r\n", 1)[0])
            finally:
                raw.close()

            proxy2 = LocalProxyServer(pool, host=host, port=port)
            with self.assertRaises(BindError):
                proxy2.start()
        finally:
            proxy.stop()

    def test_socks5_rejects_out_of_range_port(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        import threading

        def _accept() -> None:
            try:
                c, _ = srv.accept()
                c.recv(16)
                c.sendall(b"\x05\x00")
                c.close()
            except OSError:
                pass

        threading.Thread(target=_accept, daemon=True).start()
        try:
            with self.assertRaises(ValueError):
                socks5_connect("127.0.0.1", port, "127.0.0.1", 70000, timeout=3.0)
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()
