from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Collector  # noqa: E402
from sethop.config import load_config  # noqa: E402
from sethop.web_server import WebDashboardServer, WebDashboardState  # noqa: E402
from tests.support import make_paths  # noqa: E402


class WebDashboardTests(unittest.TestCase):
    def test_auth_csrf_static_api_and_report_download(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            cfg = load_config(paths=paths, env={"PATH": ""})
            with Collector(
                paths=paths,
                config=cfg,
                env={"PATH": ""},
                runner=lambda argv, timeout=4.0: (1, "", "unavailable", None),
                connector=lambda addr, timeout: (_ for _ in ()).throw(OSError("closed")),
                egress_fetcher=lambda proxy_url, via_proxy, timeout: ("", None),
            ) as collector:
                state = WebDashboardState(collector, config=cfg, token="test-secret-tok")
                server = WebDashboardServer(state, host="127.0.0.1", port=0)
                server.start(background=True)
                try:
                    host, port = server.bound_address

                    def req(method, path, body=None, headers=None):
                        conn = http.client.HTTPConnection(host, port, timeout=5)
                        conn.request(method, path, body=body, headers=headers or {})
                        resp = conn.getresponse()
                        data = resp.read()
                        hdrs = dict(resp.getheaders())
                        conn.close()
                        return resp.status, hdrs, data

                    # Static assets served cleanly without auth and with security headers.
                    for asset, ctype in (
                        ("/", "text/html"),
                        ("/style.css", "text/css"),
                        ("/app.js", "application/javascript"),
                    ):
                        status, hdrs, data = req("GET", asset)
                        self.assertEqual(status, 200, asset)
                        self.assertIn(ctype, hdrs.get("Content-Type", ""))
                        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
                        self.assertTrue(len(data) > 50)

                    # Unauthenticated API must return 401.
                    status, _, _ = req("GET", "/api/snapshot")
                    self.assertEqual(status, 401)

                    # Token exchange sets HttpOnly SameSite=Strict cookie and redirects.
                    status, hdrs, _ = req("GET", "/?token=test-secret-tok")
                    self.assertEqual(status, 302)
                    set_cookie = hdrs.get("Set-Cookie", "")
                    self.assertIn("HttpOnly", set_cookie)
                    self.assertIn("SameSite=Strict", set_cookie)
                    self.assertEqual(hdrs.get("Location"), "/")

                    # Cross-origin POST must be blocked (403).
                    status, _, _ = req(
                        "POST",
                        "/api/action/pause",
                        body=b"{}",
                        headers={
                            "X-Sethop-Token": "test-secret-tok",
                            "Origin": "https://evil.example",
                        },
                    )
                    self.assertEqual(status, 403)

                    # Authenticated API endpoints.
                    auth_hdr = {"X-Sethop-Token": "test-secret-tok"}
                    status, _, body = req("GET", "/api/snapshot", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    snap_payload = json.loads(body.decode("utf-8"))
                    self.assertEqual(snap_payload["snapshot"]["schema_version"], 1)
                    self.assertIn("guard_daemon", snap_payload)
                    self.assertFalse(snap_payload["guard_daemon"]["running"])

                    status, _, body = req("GET", "/api/stats", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    self.assertIn("quota_hits", json.loads(body.decode("utf-8")))

                    status, _, body = req("GET", "/api/usage?days=7", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    usage_payload = json.loads(body.decode("utf-8"))
                    self.assertIn("opencode", usage_payload)
                    self.assertIn("routing", usage_payload)

                    status, _, body = req("GET", "/api/health")
                    self.assertEqual(status, 200)
                    self.assertTrue(json.loads(body.decode("utf-8"))["ok"])

                    status, _, body = req("GET", "/api/logs?tab=activity", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    self.assertIn("entries", json.loads(body.decode("utf-8")))

                    status, _, body = req("POST", "/api/action/pause", body=b"{}", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    self.assertTrue(json.loads(body.decode("utf-8"))["paused"])

                    status, _, body = req(
                        "POST",
                        "/api/action/theme",
                        body=json.dumps({"theme": "high-contrast"}).encode("utf-8"),
                        headers={**auth_hdr, "Content-Type": "application/json"},
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(state.theme, "high-contrast")

                    # Report download streams a valid zip archive.
                    status, hdrs, zbytes = req("GET", "/api/report/download?redact_ips=full", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    self.assertEqual(hdrs.get("Content-Type"), "application/zip")
                    with zipfile.ZipFile(BytesIO(zbytes), "r") as zf:
                        names = set(zf.namelist())
                        self.assertIn("privacy.json", names)
                        self.assertIn("snapshot.json", names)
                finally:
                    server.stop()
                    state.close()

    def test_web_sudo_prompt_retry_never_leaks_password(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            authed = {"ok": False}

            def fake_runner(argv, timeout=15.0, env=None):
                if argv[:2] == ["sudo", "-n"] and not authed["ok"]:
                    return 1, "", "sudo: a password is required\n", None
                return 0, "", "", None

            def fake_stdin(argv, stdin_text, timeout=15.0):
                if stdin_text == "badpw\n":
                    return 1, "", "Sorry, try again.\n", None
                authed["ok"] = True
                return 0, "", "", None

            cfg = load_config(paths=paths, env={"PATH": ""})
            with Collector(paths=paths, config=cfg, env={"PATH": ""}, runner=fake_runner, acquire_lock=True) as col:
                state = WebDashboardState(col, config=cfg, stdin_runner=fake_stdin)
                try:
                    ok, _ = state.trigger_action("start_services")
                    self.assertTrue(ok)
                    deadline = time.monotonic() + 3.0
                    while state.busy_action and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertIsNotNone(state._sudo_prompt)

                    res_bad = state.submit_sudo("badpw")
                    self.assertFalse(res_bad["ok"])
                    self.assertEqual(state._sudo_prompt["attempts_left"], 2)

                    res_ok = state.submit_sudo("goodpw")
                    self.assertTrue(res_ok["ok"])
                    deadline = time.monotonic() + 3.0
                    while (state.busy_action or not authed["ok"]) and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(authed["ok"])
                    self.assertIsNone(state._sudo_prompt)

                    dump = json.dumps(state.snapshot_payload())
                    self.assertNotIn("badpw", dump)
                    self.assertNotIn("goodpw", dump)
                finally:
                    state.close()

    def test_web_module_imports_without_blessed_and_tracked_in_release(self) -> None:
        script = (
            "import sys; sys.modules['blessed'] = None; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "import sethop.web_server; print('ok')"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

        release = json.loads((ROOT / "release.json").read_text(encoding="utf-8"))
        for rel in (
            "sethop/web/index.html",
            "sethop/web/style.css",
            "sethop/web/app.js",
            "sethop/web_server.py",
            "sethop/router.py",
            "sethop/usage.py",
        ):
            self.assertIn(rel, release["files"])

    def test_web_daemon_status_shutdown_and_stale_cleanup(self) -> None:
        from sethop.web_server import stop_web_daemon, web_daemon_status

        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            # Stale PID should be cleaned up automatically.
            paths.web_state_file.parent.mkdir(parents=True, exist_ok=True)
            paths.web_state_file.write_text(
                json.dumps({"pid": 99999999, "host": "127.0.0.1", "port": 19199, "url": "http://127.0.0.1:19199/?token=x"}),
                encoding="utf-8",
            )
            st = web_daemon_status(paths)
            self.assertFalse(st["running"])
            self.assertFalse(paths.web_state_file.exists())

            rc, msg = stop_web_daemon(paths)
            self.assertEqual(rc, 0)
            self.assertIn("not running", msg.lower())

            # Shutdown endpoint triggers server stop.
            cfg = load_config(paths=paths, env={"PATH": ""})
            with Collector(
                paths=paths,
                config=cfg,
                env={"PATH": ""},
                runner=lambda argv, timeout=4.0: (1, "", "unavailable", None),
                connector=lambda addr, timeout: (_ for _ in ()).throw(OSError("closed")),
                egress_fetcher=lambda proxy_url, via_proxy, timeout: ("", None),
            ) as collector:
                state = WebDashboardState(collector, config=cfg, token="shut-tok")
                server = WebDashboardServer(state, host="127.0.0.1", port=0)
                server.start(background=True)
                try:
                    host, port = server.bound_address
                    conn = http.client.HTTPConnection(host, port, timeout=5)
                    conn.request(
                        "POST",
                        "/api/action/shutdown",
                        body=b"{}",
                        headers={"X-Sethop-Token": "shut-tok"},
                    )
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(data["stopping"])
                    deadline = time.monotonic() + 2.0
                    while not server._stop_event.is_set() and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(server._stop_event.is_set())
                finally:
                    server.stop()
                    state.close()

    def test_web_guard_actions_and_snapshot_field(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            cfg = load_config(paths=paths, env={"PATH": ""})
            guard_state = {"running": False, "pid": None, "started_at": None}

            def fake_status(_paths):
                return dict(guard_state)

            def fake_start(_paths, config_path=None, profile=None):
                guard_state["running"] = True
                guard_state["pid"] = 42424
                guard_state["started_at"] = "2026-01-01T00:00:00+00:00"
                return 0, dict(guard_state)

            def fake_stop(_paths):
                guard_state["running"] = False
                guard_state["pid"] = None
                guard_state["started_at"] = None
                return 0, "Stopped native guard (PID 42424)"

            with mock.patch("sethop.web_server.guard_daemon_status", side_effect=fake_status), \
                mock.patch("sethop.web_server.start_guard_daemon", side_effect=fake_start), \
                mock.patch("sethop.web_server.stop_guard_daemon", side_effect=fake_stop), \
                Collector(
                    paths=paths,
                    config=cfg,
                    env={"PATH": ""},
                    runner=lambda argv, timeout=4.0: (1, "", "unavailable", None),
                    connector=lambda addr, timeout: (_ for _ in ()).throw(OSError("closed")),
                    egress_fetcher=lambda proxy_url, via_proxy, timeout: ("", None),
                ) as collector:
                state = WebDashboardState(collector, config=cfg, token="guard-tok")
                server = WebDashboardServer(state, host="127.0.0.1", port=0)
                server.start(background=True)
                try:
                    host, port = server.bound_address
                    auth_hdr = {"X-Sethop-Token": "guard-tok"}

                    def req(method, path):
                        conn = http.client.HTTPConnection(host, port, timeout=5)
                        conn.request(method, path, body=b"{}" if method == "POST" else None, headers=auth_hdr)
                        resp = conn.getresponse()
                        data = json.loads(resp.read().decode("utf-8"))
                        conn.close()
                        return resp.status, data

                    st_code, snap = req("GET", "/api/snapshot")
                    self.assertEqual(st_code, 200)
                    self.assertFalse(snap["guard_daemon"]["running"])

                    st_code, res = req("POST", "/api/action/guard_start")
                    self.assertEqual(st_code, 200)
                    self.assertTrue(res["ok"])
                    deadline = time.monotonic() + 3.0
                    while state.busy_action and time.monotonic() < deadline:
                        time.sleep(0.02)

                    st_code, snap = req("GET", "/api/snapshot")
                    self.assertEqual(st_code, 200)
                    self.assertTrue(snap["guard_daemon"]["running"])
                    self.assertEqual(snap["guard_daemon"]["pid"], 42424)

                    st_code, res = req("POST", "/api/action/guard_stop")
                    self.assertEqual(st_code, 200)
                    self.assertTrue(res["ok"])
                    deadline = time.monotonic() + 3.0
                    while state.busy_action and time.monotonic() < deadline:
                        time.sleep(0.02)

                    st_code, snap = req("GET", "/api/snapshot")
                    self.assertEqual(st_code, 200)
                    self.assertFalse(snap["guard_daemon"]["running"])
                finally:
                    server.stop()
                    state.close()

    def test_start_web_daemon_reuses_different_port_with_warning_and_sets_pythonpath(self) -> None:
        from unittest import mock
        from sethop.web_server import start_web_daemon

        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            running_meta = {
                "running": True,
                "pid": 12345,
                "host": "127.0.0.1",
                "port": 9190,
                "url": "http://127.0.0.1:9190/?token=abc",
            }
            with mock.patch("sethop.web_server.web_daemon_status", return_value=dict(running_meta)):
                rc, st = start_web_daemon(paths, bind="127.0.0.1:9999")
                self.assertEqual(rc, 0)
                self.assertTrue(st["reused"])
                self.assertIn("warning", st)
                self.assertIn("9190", st["warning"])
                self.assertIn("9999", st["warning"])

            # Verify child env includes package root in PYTHONPATH when spawning fresh.
            captured_env = {}

            class DummyProc:
                returncode = 1

                def poll(self):
                    return 1

            def fake_popen(argv, **kwargs):
                captured_env.update(kwargs.get("env") or {})
                return DummyProc()

            with mock.patch("sethop.web_server.web_daemon_status", return_value={"running": False}), \
                mock.patch("sethop.web_server.subprocess.Popen", side_effect=fake_popen):
                rc, _ = start_web_daemon(paths, bind="127.0.0.1:9199")
                self.assertEqual(rc, 1)
                self.assertIn(str(ROOT), captured_env.get("PYTHONPATH", ""))

    def test_persistent_web_token_and_hidden_css_rule(self) -> None:
        import os
        import stat
        from sethop.web_server import WEB_DIR, _load_or_create_web_token

        css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
        self.assertIn("[hidden] {\n  display: none !important;\n}", css)

        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            tok1 = _load_or_create_web_token(paths)
            tok2 = _load_or_create_web_token(paths)
            self.assertEqual(tok1, tok2)
            self.assertGreaterEqual(len(tok1), 16)
            if os.name != "nt":
                mode = stat.S_IMODE((paths.state_dir / "web.token").stat().st_mode)
                self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
