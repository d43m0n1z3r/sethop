from __future__ import annotations

import http.server
import json
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.notify import (  # noqa: E402
    Notifier,
    NotifyConfig,
    send_desktop,
    send_discord,
    send_ntfy,
    send_slack,
)
from tests.support import FakeClock, MockRunner  # noqa: E402


class NotifyTests(unittest.TestCase):
    def test_desktop_adapters_are_argv_safe_and_skip_without_session(self) -> None:
        runner = MockRunner()
        ok_skip, reason = send_desktop("linux", "title", "msg", env={"PATH": ""}, runner=runner)
        self.assertFalse(ok_skip)
        self.assertIn("session", reason)
        self.assertEqual(runner.calls, [])

        # macOS uses `on run argv` instead of interpolating title/message into AppleScript.
        import shutil
        fake_osascript_dir = None
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fakebin = Path(td)
            osa = fakebin / "osascript"
            osa.write_text("#!/bin/sh\n", encoding="utf-8")
            osa.chmod(0o755)
            send_desktop(
                "macos",
                'bad"quote',
                "msg;rm -rf /",
                env={"PATH": str(fakebin)},
                runner=runner,
            )
            self.assertEqual(len(runner.calls), 1)
            argv = runner.calls[0]
            self.assertIn("on run argv", argv[2])
            self.assertEqual(argv[-2:], ['bad"quote', "msg;rm -rf /"])

    def test_webhooks_over_loopback_http_server_and_redaction(self) -> None:
        received = []

        class HookHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                received.append((self.path, dict(self.headers), body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HookHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            host, port = srv.server_address
            base = f"http://{host}:{port}"

            ok_n, _ = send_ntfy(f"{base}/ntfy-topic", "sethop alert", "quota hit")
            self.assertTrue(ok_n)

            ok_d, _ = send_discord(f"{base}/discord-hook", "sethop alert", "@everyone hi")
            self.assertTrue(ok_d)

            ok_s, _ = send_slack(f"{base}/slack-hook", "sethop alert", "service down")
            self.assertTrue(ok_s)

            # Discord must disable allowed_mentions.
            discord_payload = json.loads(received[1][2].decode("utf-8"))
            self.assertEqual(discord_payload["allowed_mentions"], {"parse": []})

            # Slack payload contains text.
            slack_payload = json.loads(received[2][2].decode("utf-8"))
            self.assertIn("service down", slack_payload["text"])

            # Error path redacts webhook URL.
            ok_bad, err_bad = send_ntfy(
                "http://127.0.0.1:1/secret-webhook-token",
                "t",
                "m",
                timeout=0.5,
                max_retries=0,
            )
            self.assertFalse(ok_bad)
            self.assertNotIn("secret-webhook-token", err_bad)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_notifier_async_cooldown_and_event_filtering(self) -> None:
        clock = FakeClock(100.0)
        posts = []
        audits = []

        def fake_poster(url, body, headers, timeout):
            posts.append((url, body))
            return 200, ""

        cfg = NotifyConfig(
            enabled=True,
            desktop=False,
            cooldown_seconds=60.0,
            events=("quota_hit", "heal_failed"),
            ntfy_url_env="TEST_NTFY",
        )
        notifier = Notifier(
            cfg,
            env={"TEST_NTFY": "https://ntfy.example.invalid/secret-chan"},
            poster=fake_poster,
            clock=clock,
            audit_fn=lambda e, c, d: audits.append((e, c, d)),
        )
        try:
            self.assertFalse(notifier.enqueue("service_down", "ignored", "not in list"))
            self.assertTrue(notifier.enqueue("quota_hit", "Quota", "hit 1"))
            self.assertFalse(notifier.enqueue("quota_hit", "Quota", "hit 2 suppressed"))
            clock.advance(65.0)
            self.assertTrue(notifier.enqueue("quota_hit", "Quota", "hit 3 allowed"))
            notifier.flush(timeout=3.0)
            self.assertEqual(len(posts), 2)
            self.assertEqual(len(audits), 2)
        finally:
            notifier.close()


if __name__ == "__main__":
    unittest.main()
