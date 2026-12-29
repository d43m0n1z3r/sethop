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

                    status, _, body = req("GET", "/api/stats", headers=auth_hdr)
                    self.assertEqual(status, 200)
                    self.assertIn("quota_hits", json.loads(body.decode("utf-8")))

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
        for rel in ("sethop/web/index.html", "sethop/web/style.css", "sethop/web/app.js", "sethop/web_server.py"):
            self.assertIn(rel, release["files"])


if __name__ == "__main__":
    unittest.main()
