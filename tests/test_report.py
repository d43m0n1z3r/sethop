from __future__ import annotations

import json
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.config import load_config  # noqa: E402
from sethop.report import build_report, redact_text  # noqa: E402
from tests.support import make_paths  # noqa: E402


class ReportTests(unittest.TestCase):
    def test_redact_text_removes_secrets_paths_users_and_masks_ips(self) -> None:
        fake_home = Path("/tmp/fake-alice-home")
        sample = (
            "home=/tmp/fake-alice-home/.local/share/opencode user=alice123\n"
            "POST https://discord.com/api/webhooks/999999/SUPERSECRETTOKEN?wait=true&key=abc\n"
            "Authorization: Bearer top-secret-bearer-token\n"
            "Cookie: session=my-secret-cookie-value\n"
            "api_key=sk-test-secret-987654\n"
            "egress=198.51.100.42 ipv6=2001:0db8:85a3:0000:0000:8a2e:0370:7334\n"
        )
        partial = redact_text(sample, home=fake_home, username="alice123", redact_ips="partial")
        for forbidden in (
            "/tmp/fake-alice-home",
            "alice123",
            "SUPERSECRETTOKEN",
            "wait=true",
            "key=abc",
            "top-secret-bearer-token",
            "my-secret-cookie-value",
            "sk-test-secret-987654",
            "198.51.100.42",
            "7334",
        ):
            self.assertNotIn(forbidden, partial)
        self.assertIn("198.51.x.x", partial)
        self.assertIn("2001:0db8::/32", partial)

        full = redact_text(sample, home=fake_home, username="alice123", redact_ips="full")
        self.assertIn("<redacted-ipv4>", full)
        self.assertIn("<redacted-ipv6>", full)

    def test_build_report_zip_and_targz_contain_no_fixture_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            paths.opencode_log_dir.mkdir(parents=True, exist_ok=True)
            log_file = paths.opencode_log_dir / "opencode.log"
            secret_webhook = "https://hooks.slack.com/services/T111/B222/VERBATIMSECRET99"
            secret_apikey = "sk-fixture-key-555555"
            secret_cookie = "sid=fixture-cookie-777777"
            log_file.write_text(
                f"path={paths.home}/.local/share/opencode\n"
                f"hook={secret_webhook}\n"
                f"api_key={secret_apikey}\n"
                f"Cookie: {secret_cookie}\n"
                "ip=203.0.113.88\n",
                encoding="utf-8",
            )
            env = {
                "HOME": str(paths.home),
                "USER": "fixtureser",
                "MY_SLACK_HOOK": secret_webhook,
            }
            paths.config_file.parent.mkdir(parents=True, exist_ok=True)
            paths.config_file.write_text(
                '[notifications]\nslack_webhook_env = "MY_SLACK_HOOK"\n',
                encoding="utf-8",
            )
            cfg = load_config(paths=paths, env=env)
            snap = {
                "schema_version": 1,
                "warp": {"egress_ip": "203.0.113.88", "status": "connected"},
                "api_key": secret_apikey,
            }
            diag = {
                "overall": "ok",
                "checks": [
                    {
                        "name": "dns_ipv6_leak",
                        "status": "ok",
                        "detail": f"proxied=203.0.113.88 hook={secret_webhook}",
                        "latency_ms": 12,
                        "hint": "",
                    }
                ],
            }

            zip_out = root / "report.zip"
            res_zip = build_report(
                paths,
                output_path=zip_out,
                config=cfg,
                snapshot=snap,
                diagnostics_data=diag,
                env=env,
            )
            self.assertTrue(zip_out.is_file())
            self.assertEqual(res_zip["format"], "zip")
            self.assertFalse(res_zip["privacy"]["uploaded"])

            with zipfile.ZipFile(zip_out, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("meta.json", names)
                self.assertIn("config.json", names)
                self.assertIn("snapshot.json", names)
                self.assertIn("diagnostics.json", names)
                self.assertIn("history_stats.json", names)
                self.assertIn("privacy.json", names)
                self.assertIn("logs/opencode-tail.log", names)
                for name in names:
                    text = zf.read(name).decode("utf-8")
                    for forbidden in (
                        secret_webhook,
                        "VERBATIMSECRET99",
                        secret_apikey,
                        "fixture-cookie-777777",
                        "fixtureser",
                        "203.0.113.88",
                        str(paths.home),
                    ):
                        self.assertNotIn(forbidden, text, f"{forbidden} leaked in {name}")

            # Verify .tar.gz bundle too.
            tgz_out = root / "report.tar.gz"
            res_tgz = build_report(
                paths,
                output_path=tgz_out,
                config=cfg,
                snapshot=snap,
                diagnostics_data=diag,
                include_logs=False,
                env=env,
            )
            self.assertEqual(res_tgz["format"], "tar.gz")
            with tarfile.open(tgz_out, "r:gz") as tf:
                names = set(tf.getnames())
                self.assertNotIn("logs/opencode-tail.log", names)
                privacy = json.loads(tf.extractfile("privacy.json").read().decode("utf-8"))
                self.assertFalse(privacy["uploaded"])


if __name__ == "__main__":
    unittest.main()
