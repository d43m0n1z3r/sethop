from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sethop.history as history_mod  # noqa: E402
from sethop.history import (  # noqa: E402
    HistoryStore,
    compute_stats,
    load_state,
    next_quota_reset,
    save_state,
)
from tests.support import FakeClock, make_paths  # noqa: E402


class HistoryTests(unittest.TestCase):
    def test_append_rotation_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clock = FakeClock(1700000000.0)
            path = Path(td) / "history.jsonl"
            store = HistoryStore(
                path=path,
                enabled=True,
                max_bytes=1024,
                max_files=2,
                retention_days=30,
                clock=clock,
            )
            for i in range(15):
                ok = store.append(
                    "notification",
                    {
                        "msg": f"event-{i}-" + ("x" * 120),
                        "webhook_url": "https://hooks.slack.com/services/T/B/SECRET",
                    },
                    ts=clock.advance(10),
                )
                self.assertTrue(ok)

            # Rotation created backup files and capped count at max_files.
            self.assertTrue(path.exists())
            self.assertTrue(path.with_name("history.jsonl.1").exists())
            self.assertFalse(path.with_name("history.jsonl.3").exists())

            events = store.read_events()
            self.assertTrue(events)
            for ev in events:
                self.assertEqual(ev["data"]["webhook_url"], "<redacted>")

    def test_legacy_dashboard_state_migration_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            paths.dashboard_state_file.parent.mkdir(parents=True, exist_ok=True)
            paths.dashboard_state_file.write_text(
                json.dumps({"rotation_count": 7, "last_hop_ts": "12:34:56"}),
                encoding="utf-8",
            )
            state, migrated = load_state(paths)
            self.assertTrue(migrated)
            self.assertEqual(state["rotation_count"], 7)
            self.assertEqual(state["last_hop_ts"], "12:34:56")
            self.assertTrue(state["migrated_legacy_dashboard"])

            save_state(paths, state)
            state2, migrated2 = load_state(paths)
            self.assertFalse(migrated2)
            self.assertEqual(state2["rotation_count"], 7)

    def test_compute_stats_and_reset_countdown(self) -> None:
        now = 1767000000.0
        events = [
            {"type": "hop", "ts_epoch": now - 300, "data": {"ok": True, "duration_s": 4.0}},
            {"type": "hop", "ts_epoch": now - 200, "data": {"ok": True, "duration_s": 6.0}},
            {"type": "hop", "ts_epoch": now - 100, "data": {"ok": False, "duration_s": 10.0}},
            {"type": "quota_hit", "ts_epoch": now - 7200, "data": {"summary": "hit 1"}},
            {"type": "quota_hit", "ts_epoch": now - 1800, "data": {"summary": "hit 2"}},
            {"type": "quota_hit", "ts_epoch": now - 90000, "data": {"summary": "prev day"}},
            {"type": "guard_update", "ts_epoch": now - 5000, "data": {"burnt_count": 2}},
            {"type": "guard_update", "ts_epoch": now - 500, "data": {"burnt_count": 5}},
        ]
        stats = compute_stats(events, reset_time_utc="01:05", now=now)
        self.assertEqual(stats["hops"]["total"], 3)
        self.assertEqual(stats["hops"]["succeeded"], 2)
        self.assertEqual(stats["hops"]["failed"], 1)
        self.assertAlmostEqual(stats["hops"]["success_rate_pct"], 66.7, places=1)
        self.assertEqual(stats["hops"]["duration_median_s"], 6.0)
        self.assertGreater(stats["hops"]["duration_p95_s"], 6.0)
        self.assertEqual(stats["quota_hits"]["last_24h"], 2)
        self.assertEqual(stats["quota_hits"]["prev_24h"], 1)
        self.assertEqual(stats["quota_hits"]["trend"], "rising")
        self.assertEqual(len(stats["quota_hits"]["sparkline_24h"]), 24)
        self.assertEqual(stats["burnt_blocks"]["current"], 5)
        self.assertEqual(stats["burnt_blocks"]["delta_24h"], 3)

        rc = next_quota_reset("01:05", now=now)
        self.assertGreater(rc["seconds_remaining"], 0)
        self.assertLessEqual(rc["seconds_remaining"], 86400)

    def test_cli_history_and_stats(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            store = HistoryStore(paths.history_file)
            store.append("hop", {"ok": True, "duration_s": 3.2})
            store.append("quota_hit", {"summary": "free usage limit"})
            env = {
                "HOME": str(paths.home),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_STATE_HOME": str(root / "state"),
                "NO_COLOR": "1",
                "PYTHONPATH": str(ROOT),
                "SETHOP_ETC_DIR": str(paths.etc_dir),
            }
            p_hist = subprocess.run(
                [sys.executable, "-m", "sethop", "history", "--json"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p_hist.returncode, 0, p_hist.stderr)
            h_data = json.loads(p_hist.stdout)
            self.assertEqual(len(h_data["events"]), 2)

            p_stats = subprocess.run(
                [sys.executable, "-m", "sethop", "stats", "--json"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p_stats.returncode, 0, p_stats.stderr)
            s_data = json.loads(p_stats.stdout)
            self.assertEqual(s_data["hops"]["succeeded"], 1)
            self.assertEqual(s_data["quota_hits"]["total"], 1)

    def test_concurrent_history_appends_under_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "history.jsonl"
            store = HistoryStore(path=path, enabled=True, max_bytes=10 * 1024 * 1024, max_files=3)
            threads_n = 8
            per_thread = 25
            errors = []

            def worker(tid: int) -> None:
                try:
                    for i in range(per_thread):
                        ok = store.append("hop", {"worker": tid, "seq": i, "ok": True})
                        if not ok:
                            errors.append(f"append failed for {tid}:{i}")
                except Exception as exc:
                    errors.append(str(exc))

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(threads_n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            lock_file = path.with_name(f".{path.name}.lock")
            self.assertTrue(lock_file.exists())
            events = store.read_events(since=0)
            self.assertEqual(len(events), threads_n * per_thread)
            seen = {(ev["data"]["worker"], ev["data"]["seq"]) for ev in events}
            self.assertEqual(len(seen), threads_n * per_thread)

    def test_windows_msvcrt_locking_on_append(self) -> None:
        class FakeMsvcrt:
            LK_LOCK = 1
            LK_UNLCK = 0

            def __init__(self) -> None:
                self.calls = []
                self.fail_lock = False

            def locking(self, fd: int, mode: int, nbytes: int) -> None:
                if self.fail_lock and mode == self.LK_LOCK:
                    raise OSError("lock contention")
                self.calls.append((fd, mode, nbytes))

        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "history.jsonl"
            store = HistoryStore(path=path, enabled=True)
            fake_msvcrt = FakeMsvcrt()

            with mock.patch.object(history_mod, "_fcntl", None), mock.patch.object(
                history_mod, "_msvcrt", fake_msvcrt
            ):
                ok = store.append("hop", {"ok": True, "platform": "windows"})
                self.assertTrue(ok)
                self.assertEqual(len(fake_msvcrt.calls), 2)
                self.assertEqual(fake_msvcrt.calls[0][1:], (FakeMsvcrt.LK_LOCK, 1))
                self.assertEqual(fake_msvcrt.calls[1][1:], (FakeMsvcrt.LK_UNLCK, 1))

                # Lock failure must return False and must not attempt unlock.
                fake_msvcrt.calls.clear()
                fake_msvcrt.fail_lock = True
                ok_fail = store.append("hop", {"ok": False})
                self.assertFalse(ok_fail)
                self.assertEqual(fake_msvcrt.calls, [])

            events = store.read_events(since=0)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["data"]["platform"], "windows")


if __name__ == "__main__":
    unittest.main()
