from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Collector, SNAPSHOT_SCHEMA_VERSION  # noqa: E402
from sethop.config import load_config  # noqa: E402
from tests.support import FakeClock, make_paths  # noqa: E402


class CollectorTests(unittest.TestCase):
    def _setup_fake_install(self, root: Path):
        paths = make_paths(root)
        fakebin = root / "bin"
        fakebin.mkdir(parents=True, exist_ok=True)
        warp = fakebin / "warp-cli"
        warp.write_text("#!/bin/sh\n", encoding="utf-8")
        warp.chmod(0o755)
        paths.opencode_shim.parent.mkdir(parents=True, exist_ok=True)
        paths.opencode_shim.write_text("#!/usr/bin/env bash\n# openhop lane\n", encoding="utf-8")
        paths.opencode_shim.chmod(0o755)
        paths.guard_state_file.parent.mkdir(parents=True, exist_ok=True)
        paths.guard_state_file.write_text(
            json.dumps({"hops": 4, "blacklist": ["2001:db8::/64", "2001:db8:1::/64"]}),
            encoding="utf-8",
        )
        paths.opencode_log_dir.mkdir(parents=True, exist_ok=True)
        log_file = paths.opencode_log_dir / "opencode.log"
        log_file.write_text(
            'timestamp=2026-12-28T10:00:00Z message="free usage limit"\n',
            encoding="utf-8",
        )
        env = {"PATH": str(fakebin), "HOME": str(paths.home)}
        return paths, env, log_file

    def test_parallel_refresh_runs_slow_probes_concurrently(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths, env, _ = self._setup_fake_install(root)
            calls_lock = threading.Lock()
            settings_calls = 0

            def slow_runner(argv, timeout=4.0):
                nonlocal settings_calls
                cmd = list(argv)
                if "show" in cmd:
                    time.sleep(0.15)
                    return 0, "LoadState=loaded\nActiveState=active\nSubState=running\n", "", None
                if "status" in cmd:
                    time.sleep(0.15)
                    return 0, "Status update: Connected\n", "", None
                if "settings" in cmd:
                    with calls_lock:
                        settings_calls += 1
                    return 0, "Mode: Proxy\nWARP tunnel protocol: MASQUE\n", "", None
                return 0, "", "", None

            def fake_connector(addr, timeout):
                time.sleep(0.05)
                return None

            def fake_egress(proxy_url, via_proxy, timeout):
                return "ip=198.51.100.7\nwarp=on\ncolo=SIN\n", 18

            cfg = load_config(paths=paths, env=env)
            with Collector(
                paths=paths,
                config=cfg,
                env=env,
                runner=slow_runner,
                connector=fake_connector,
                egress_fetcher=fake_egress,
            ) as collector:
                t0 = time.monotonic()
                snap = collector.refresh(force_egress=True)
                elapsed = time.monotonic() - t0
                # 4 probes sleeping 0.15s sequentially would take >= 0.60s.
                self.assertLess(elapsed, 0.45, f"expected parallel refresh, took {elapsed:.3f}s")
                self.assertEqual(snap.schema_version, SNAPSHOT_SCHEMA_VERSION)
                self.assertEqual(snap.mode, "unlimited")
                self.assertTrue(snap.proxy_open)
                self.assertEqual(snap.warp_status, "connected")
                self.assertEqual(snap.warp_mode, "proxy")
                self.assertEqual(snap.warp_protocol, "masque")
                self.assertEqual(snap.egress_ip, "198.51.100.7")
                self.assertEqual(snap.guard_hops, 4)
                self.assertEqual(snap.guard_burnt_count, 2)
                self.assertEqual(snap.quota_hit_count, 1)
                self.assertEqual(settings_calls, 1)

                # Second refresh reuses cached warp-cli settings.
                snap2 = collector.refresh(force_egress=False)
                self.assertEqual(settings_calls, 1)
                self.assertEqual(snap2.quota_hit_count, 1)

                # Invalidating settings forces one re-query.
                collector.invalidate_settings_cache()
                collector.refresh(force_egress=False)
                self.assertEqual(settings_calls, 2)

                # Snapshot is JSON-serializable.
                encoded = json.dumps(snap2.to_dict())
                self.assertIn('"schema_version": 1', encoded)

    def test_single_writer_lock_prevents_duplicate_events(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths, env, log_file = self._setup_fake_install(root)
            clock = FakeClock(1767000000.0)

            def runner(argv, timeout=4.0):
                if "status" in argv:
                    return 0, "Status update: Connected\n", "", None
                if "settings" in argv:
                    return 0, "Mode: Proxy\nWARP tunnel protocol: MASQUE\n", "", None
                return 0, "LoadState=loaded\nActiveState=active\nSubState=running\n", "", None

            def fake_connector(addr, timeout):
                return None

            def fake_egress(proxy_url, via_proxy, timeout):
                return "ip=203.0.113.9\nwarp=on\ncolo=SJC\n", 12

            cfg = load_config(paths=paths, env=env)
            with Collector(
                paths=paths,
                config=cfg,
                env=env,
                runner=runner,
                connector=fake_connector,
                egress_fetcher=fake_egress,
                wall_clock=clock,
                acquire_lock=True,
            ) as owner:
                self.assertFalse(owner.read_only)
                with Collector(
                    paths=paths,
                    config=cfg,
                    env=env,
                    runner=runner,
                    connector=fake_connector,
                    egress_fetcher=fake_egress,
                    wall_clock=clock,
                    acquire_lock=True,
                ) as reader:
                    self.assertTrue(reader.read_only)
                    self.assertIn("read-only", reader.writer_status)
                    s_owner = owner.refresh(force_egress=True)
                    s_reader = reader.refresh(force_egress=True)
                    self.assertFalse(s_owner.read_only)
                    self.assertTrue(s_reader.read_only)

                    # Append another quota hit; only owner may write it to history.
                    with log_file.open("a", encoding="utf-8") as fh:
                        fh.write('timestamp=2026-12-28T10:05:00Z message="quota exceeded"\n')
                    owner.refresh()
                    reader.refresh()

                    events = owner.history.read_events(event_type="quota_hit")
                    self.assertEqual(len(events), 2)

    def test_record_hop_updates_counter_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths, env, _ = self._setup_fake_install(root)
            cfg = load_config(paths=paths, env=env)
            with Collector(paths=paths, config=cfg, env=env) as collector:
                collector.record_hop(ok=False, duration_s=5.0, error="burnt")
                self.assertEqual(collector.rotation_count, 0)
                collector.record_hop(ok=True, duration_s=3.5, pre_ip="1.1.1.1", post_ip="2.2.2.2")
                self.assertEqual(collector.rotation_count, 1)
                hops = collector.history.read_events(event_type="hop")
                self.assertEqual(len(hops), 2)
                self.assertFalse(hops[0]["data"]["ok"])
                self.assertTrue(hops[1]["data"]["ok"])

    def test_legacy_dashboard_state_migration_on_collector_init(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths, env, _ = self._setup_fake_install(root)
            paths.dashboard_state_file.parent.mkdir(parents=True, exist_ok=True)
            paths.dashboard_state_file.write_text(
                json.dumps({"rotation_count": 152, "last_hop_ts": "06:55:51"}),
                encoding="utf-8",
            )
            cfg = load_config(paths=paths, env=env)
            with Collector(paths=paths, config=cfg, env=env) as collector:
                self.assertEqual(collector.rotation_count, 152)
                self.assertEqual(collector.last_hop_ts, "06:55:51")
            saved = json.loads(paths.collector_state_file.read_text(encoding="utf-8"))
            self.assertTrue(saved["migrated_legacy_dashboard"])
            self.assertEqual(saved["rotation_count"], 152)


if __name__ == "__main__":
    unittest.main()
