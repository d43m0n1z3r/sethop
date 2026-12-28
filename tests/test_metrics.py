from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Collector, Snapshot  # noqa: E402
from sethop.config import load_config  # noqa: E402
from sethop.metrics import MetricsServer, format_prometheus, parse_bind_address  # noqa: E402
from sethop.probes import ServiceInfo  # noqa: E402
from tests.support import make_paths  # noqa: E402


class MetricsTests(unittest.TestCase):
    def test_parse_bind_address(self) -> None:
        self.assertEqual(parse_bind_address(None), ("127.0.0.1", 9100))
        self.assertEqual(parse_bind_address("127.0.0.1:9200"), ("127.0.0.1", 9200))
        self.assertEqual(parse_bind_address(":9300"), ("127.0.0.1", 9300))
        self.assertEqual(parse_bind_address("9400"), ("127.0.0.1", 9400))
        with self.assertRaises(ValueError):
            parse_bind_address("127.0.0.1:70000")

    def test_format_prometheus_contains_all_required_metrics(self) -> None:
        snap = Snapshot(
            timestamp_epoch=1767000000.0,
            proxy_open=True,
            warp_status="connected",
            egress_latency_ms=24,
            services=[
                ServiceInfo("guard", "guard", "active", "running"),
                ServiceInfo("keeper", "keeper", "inactive", "stopped"),
            ],
            rotation_count=3,
            guard_hops=5,
            guard_burnt_count=2,
            last_hop_duration_s=4.25,
            quota_hit_count=7,
            heal_actions_total={"fix_proxy:ok": 1, "restart_guard:failed": 2},
        )
        text = format_prometheus(snap)
        expected = [
            "sethop_up 1",
            "sethop_proxy_open 1",
            "sethop_warp_connected 1",
            "sethop_egress_latency_ms 24",
            'sethop_service_up{service="guard"} 1',
            'sethop_service_up{service="keeper"} 0',
            "sethop_quota_hits_total 7",
            "sethop_hops_total 5",
            "sethop_burnt_blocks 2",
            "sethop_hop_duration_seconds 4.250",
            'sethop_heal_actions_total{action="fix_proxy",result="ok"} 1',
            'sethop_heal_actions_total{action="restart_guard",result="failed"} 2',
            "sethop_last_refresh_timestamp_seconds 1767000000.000",
        ]
        for line in expected:
            self.assertIn(line, text)

    def test_metrics_http_server_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            cfg = load_config(paths=paths, env={})
            with Collector(
                paths=paths,
                config=cfg,
                env={"PATH": ""},
                runner=lambda argv, timeout=4.0: (1, "", "unavailable", None),
                connector=lambda addr, timeout: (_ for _ in ()).throw(OSError("closed")),
                egress_fetcher=lambda proxy_url, via_proxy, timeout: ("", None),
            ) as collector:
                server = MetricsServer(collector, host="127.0.0.1", port=0, refresh_interval=60.0)
                server.start(background=True)
                try:
                    host, port = server.bound_address
                    with urllib.request.urlopen(f"http://{host}:{port}/metrics", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = resp.read().decode("utf-8")
                        self.assertIn("sethop_up 1", body)
                        self.assertIn("sethop_proxy_open 0", body)

                    with urllib.request.urlopen(f"http://{host}:{port}/healthz", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertTrue(data["ok"])
                        self.assertEqual(data["schema_version"], 1)
                finally:
                    server.stop()

    def test_dashboard_json_mode_works_without_blessed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            fakebin = root / "bin"
            fakebin.mkdir()
            env = {
                "HOME": str(root / "home"),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_STATE_HOME": str(root / "state"),
                "PATH": str(fakebin),
                "NO_COLOR": "1",
                "SETHOP_ETC_DIR": str(root / "etc"),
            }
            # Block blessed import explicitly to prove headless mode never imports it.
            script = (
                "import sys; sys.modules['blessed'] = None; "
                "sys.path.insert(0, %r); "
                "import dashboard.dashboard as d; "
                "raise SystemExit(d.main(['--json']))"
            ) % str(ROOT)
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            snap = json.loads(proc.stdout)
            self.assertEqual(snap["schema_version"], 1)
            self.assertIn("proxy", snap)
            self.assertIn("warp", snap)
            self.assertIn("services", snap)
            self.assertIn("telemetry", snap)


if __name__ == "__main__":
    unittest.main()
