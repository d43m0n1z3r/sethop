from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Snapshot  # noqa: E402
from sethop.history import HistoryStore  # noqa: E402
from sethop.metrics import format_prometheus  # noqa: E402
from sethop.usage import UsageTracker, compute_usage  # noqa: E402
from tests.support import make_paths  # noqa: E402


class UsageTests(unittest.TestCase):
    def _create_opencode_db(self, db_path: Path, now_s: float) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path))
        con.execute(
            """
            CREATE TABLE session_v2 (
                id TEXT, time_created REAL, time_updated REAL,
                tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,
                tokens_cache_read INTEGER, tokens_cache_write INTEGER,
                cost REAL, model TEXT
            )
            """
        )
        con.execute(
            "CREATE TABLE session_message (session_id TEXT, type TEXT, time_created REAL, data TEXT)"
        )
        now_ms = now_s * 1000.0
        old_ms = (now_s - 40 * 86400.0) * 1000.0
        con.execute(
            "INSERT INTO session_v2 VALUES ('s1', ?, ?, 1000, 500, 200, 300, 50, 0.25, ?)",
            (now_ms, now_ms, json.dumps({"providerID": "opencode", "modelID": "big-pickle"})),
        )
        con.execute(
            "INSERT INTO session_v2 VALUES ('s2', ?, ?, 400, 100, 0, 0, 0, 0.05, 'anthropic/claude')",
            (old_ms, old_ms),
        )
        msg_data = json.dumps({"tokens": {"input": 500, "output": 250, "cache": {"read": 100}}, "cost": 0.1})
        con.execute("INSERT INTO session_message VALUES ('s1', 'assistant', ?, ?)", (now_ms, msg_data))
        con.execute("INSERT INTO session_message VALUES ('s1', 'assistant', ?, ?)", (now_ms - 1000, msg_data))
        con.commit()
        con.close()

    def test_unified_usage_and_prometheus_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            now_s = 1767000000.0
            self._create_opencode_db(paths.opencode_db_file, now_s)

            store = HistoryStore(paths.history_file, writable=True, clock=lambda: now_s)
            store.append("hop", {"ok": True, "duration_s": 4.0, "post_ip": "2606:4700:1::1", "colo": "SIN"}, ts=now_s - 3600)
            store.append("hop", {"ok": True, "duration_s": 6.0, "post_ip": "2606:4700:2::1", "colo": "NRT"}, ts=now_s - 1800)
            store.append("quota_hit", {"summary": "free usage limit"}, ts=now_s - 1900)
            store.append("warp_transition", {"from": "disconnected", "to": "connected"}, ts=now_s - 1000)

            usage = compute_usage(paths, history_store=store, days=7, now=now_s)
            oc = usage["opencode"]
            self.assertTrue(oc["available"])
            self.assertEqual(oc["all_time"]["sessions"], 2)
            self.assertEqual(oc["window"]["sessions"], 1)
            self.assertEqual(oc["window"]["tokens_total"], 2050)
            self.assertEqual(oc["window"]["messages"], 2)
            self.assertEqual(oc["models"][0]["model"], "opencode/big-pickle")

            rt = usage["routing"]
            self.assertEqual(rt["hops_window"], 2)
            self.assertEqual(rt["unique_egress_ips"], 2)
            self.assertEqual(rt["unique_prefixes"], 2)
            self.assertEqual(rt["colos"], {"SIN": 1, "NRT": 1})
            self.assertEqual(rt["avg_minutes_between_hops"], 30.0)
            self.assertEqual(rt["tunnel_connected_seconds"], 1000)

            eff = usage["efficiency"]
            self.assertEqual(eff["tokens_per_hop"], 1025)
            self.assertEqual(eff["messages_per_hop"], 1.0)

            # Prometheus exposition includes usage gauges.
            prom = format_prometheus(Snapshot(timestamp_epoch=now_s), usage=usage)
            self.assertIn('sethop_usage_tokens_total{type="input"} 1000', prom)
            self.assertIn("sethop_usage_sessions_total 1", prom)
            self.assertIn("sethop_usage_unique_egress_ips 2", prom)

            # UsageTracker caches repeat calls.
            tracker = UsageTracker(paths, history_store=store, ttl_seconds=60.0)
            u1 = tracker.get(days=7)
            u2 = tracker.get(days=7)
            self.assertIs(u1, u2)

    def test_missing_opencode_db_returns_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            usage = compute_usage(paths, days=7)
            self.assertFalse(usage["opencode"]["available"])
            self.assertEqual(usage["opencode"]["window"]["tokens_total"], 0)
            self.assertIsNone(usage["efficiency"]["tokens_per_hop"])


if __name__ == "__main__":
    unittest.main()
