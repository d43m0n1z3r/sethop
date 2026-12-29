from __future__ import annotations

import json
import os
import sqlite3
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.config import load_config  # noqa: E402
from sethop.router import (  # noqa: E402
    BurntPool,
    NativeGuard,
    _kill_stale_continue_procs,
    burn_ip,
    clear_opencode_drafts,
    find_real_opencode_binary,
    find_stuck_sessions,
    guard_daemon_status,
    is_burnt,
    load_guard_state,
    prefix_key,
    probe_opencode_ready,
    recycle_oldest,
    run_native_hop,
)
from tests.support import FakeClock, make_paths  # noqa: E402


class RouterTests(unittest.TestCase):
    def test_burnt_pool_normalizes_ipv6_prefix_expiry_and_recycle(self) -> None:
        state = {}
        now = 1700000000.0
        key = burn_ip(state, "2606:4700:1111:2222::abcd", now=now)
        self.assertEqual(key, "2606:4700:1111:2222::/64")
        self.assertEqual(prefix_key("2606:4700:1111:2222::9999"), "2606:4700:1111:2222::/64")
        self.assertTrue(is_burnt(state, "2606:4700:1111:2222::1", now=now))
        self.assertFalse(is_burnt(state, "2606:4700:1111:3333::1", now=now))
        # Expired entry should no longer count as burnt.
        self.assertFalse(is_burnt(state, "2606:4700:1111:2222::1", now=now + 200000))

        # Legacy 4-hextet key compatibility.
        legacy_state = {"burnt_until": {"2606:4700:aaaa:bbbb": int(now + 3600)}}
        self.assertTrue(is_burnt(legacy_state, "2606:4700:aaaa:bbbb::42", now=now))

        # Recycle oldest pops soonest expiring key.
        state["burnt_until"]["2606:4700:0000:0001::/64"] = int(now + 100)
        popped = recycle_oldest(state)
        self.assertEqual(popped, "2606:4700:0000:0001::/64")
        self.assertNotIn("2606:4700:0000:0001::/64", state["blacklist"])

    def test_probe_opencode_ready(self) -> None:
        ok, code, lat, err = probe_opencode_ready(
            opencode_fetcher=lambda proxy_url, timeout: (200, 42, "")
        )
        self.assertTrue(ok)
        self.assertEqual(code, 200)
        self.assertEqual(lat, 42)
        self.assertEqual(err, "")

        ok_err, _, _, _ = probe_opencode_ready(
            opencode_fetcher=lambda proxy_url, timeout: (503, 100, "")
        )
        self.assertFalse(ok_err)

    def test_run_native_hop_enforces_masque_pauses_keeper_and_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            warp = Path(td) / "warp-cli"
            warp.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

            calls = []

            def fake_runner(argv, timeout=15.0):
                calls.append(list(argv))
                return 0, "", "", None

            trace_seq = iter([
                "ip=2606:4700:1::1\nwarp=on\ncolo=SIN\n",  # pre_ip
                "ip=2606:4700:2::1\nwarp=on\ncolo=NRT\n",  # post_ip
            ])

            def fake_egress(proxy_url, via_proxy, timeout):
                return next(trace_seq), 55

            clock = FakeClock(100.0)
            res = run_native_hop(
                paths=paths,
                warp_cli=warp,
                proxy_port=40000,
                max_retries=3,
                burn_pre_ip=True,
                auto_resume=False,
                verify_opencode=True,
                runner=fake_runner,
                connector=lambda addr, timeout: object(),
                egress_fetcher=fake_egress,
                opencode_fetcher=lambda url, timeout: (200, 30, ""),
                sleep_fn=lambda s: clock.advance(s),
                clock=clock,
                wall_clock=lambda: 1700000000.0,
                jitter_fn=lambda _: 0.0,
            )
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.pre_ip, "2606:4700:1::1")
            self.assertEqual(res.post_ip, "2606:4700:2::1")
            self.assertEqual(res.colo, "NRT")
            self.assertTrue(res.opencode_ok)

            # Keeper must be stopped and ALWAYS restarted.
            flat = [" ".join(c) for c in calls]
            self.assertTrue(any("stop opencode-unlimited-keeper.service" in c for c in flat))
            self.assertTrue(any("start opencode-unlimited-keeper.service" in c for c in flat))
            self.assertTrue(any("tunnel protocol set MASQUE" in c for c in flat))
            self.assertTrue(any("mode proxy" in c for c in flat))

            # Old /64 was burned and hop count incremented.
            gs = load_guard_state(paths.guard_state_file)
            self.assertEqual(gs["hops"], 1)
            self.assertTrue(is_burnt(gs, "2606:4700:1::99", now=1700000000.0))

    def test_run_native_hop_rejects_burnt_then_recycles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            warp = Path(td) / "warp-cli"
            warp.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

            pool = BurntPool(paths.guard_state_file)
            pool.burn("2606:4700:9::1", now=1700000000.0)
            pool.save()

            trace_seq = iter([
                "ip=2606:4700:1::1\nwarp=on\ncolo=SIN\n",  # pre_ip
                "ip=2606:4700:9::5\nwarp=on\ncolo=SIN\n",  # attempt 1 (burnt)
                "ip=2606:4700:9::6\nwarp=on\ncolo=SIN\n",  # attempt 2 (burnt)
                "ip=2606:4700:9::7\nwarp=on\ncolo=SIN\n",  # recycled attempt
            ])

            def fake_egress(proxy_url, via_proxy, timeout):
                return next(trace_seq), 40

            res = run_native_hop(
                paths=paths,
                warp_cli=warp,
                max_retries=2,
                auto_resume=False,
                verify_opencode=False,
                runner=lambda argv, timeout=15.0: (0, "", "", None),
                connector=lambda addr, timeout: object(),
                egress_fetcher=fake_egress,
                sleep_fn=lambda _: None,
                wall_clock=lambda: 1700000000.0,
                jitter_fn=lambda _: 0.0,
            )
            self.assertTrue(res.ok, res.error)
            self.assertTrue(res.recycled_burnt)
            self.assertEqual(res.attempts, 3)

    def test_clear_drafts_and_find_stuck_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            drafts = home / ".local" / "share" / "opencode" / "drafts.sqlite"
            drafts.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(drafts))
            con.execute("CREATE TABLE IF NOT EXISTS state (key TEXT, value TEXT)")
            con.execute("INSERT INTO state VALUES ('free-limit', '1')")
            con.execute("INSERT INTO state VALUES ('keep-me', 'ok')")
            con.commit()
            con.close()

            removed = clear_opencode_drafts(home)
            self.assertEqual(removed, 1)

            oc_db = home / ".local" / "share" / "opencode" / "opencode.db"
            con = sqlite3.connect(str(oc_db))
            con.execute("CREATE TABLE session_v2 (id TEXT, directory TEXT)")
            con.execute("CREATE TABLE session_message (session_id TEXT, type TEXT, seq INTEGER, time_created REAL, data TEXT)")
            now_ms = time.time() * 1000.0
            con.execute("INSERT INTO session_v2 VALUES ('sess-1', ?)", (str(home),))
            con.execute(
                "INSERT INTO session_message VALUES ('sess-1', 'idle', 2, ?, ?)",
                (now_ms, json.dumps({"outcome": "provider.free-limit"})),
            )
            con.commit()
            con.close()

            stuck = find_stuck_sessions(oc_db)
            self.assertEqual(stuck, [("sess-1", str(home))])

    def test_native_guard_skips_seed_and_hops_on_new_quota_line(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            log_dir = paths.opencode_log_dir
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "opencode.log"
            log_file.write_text("level=ERROR message=\"Free usage limit reached\"\n", encoding="utf-8")

            # Seed tick should not hop on pre-existing line.
            cfg = load_config(paths=paths, env={"PATH": ""})
            guard = NativeGuard(
                paths,
                config=cfg,
                runner=lambda argv, timeout=15.0: (0, "", "", None),
                connector=lambda addr, timeout: object(),
                egress_fetcher=lambda url, via, timeout: ("ip=2606:4700:5::1\nwarp=on\ncolo=SIN\n", 20),
                opencode_fetcher=lambda url, timeout: (200, 20, ""),
                sleep_fn=lambda _: None,
            )
            r0 = guard.tick()
            self.assertEqual(r0["action"], "idle")

            # Appending a new quota hit triggers native hop via hop_bin fallback if warp_cli missing.
            hop_bin = paths.bin_dir / "opencode-unlimited-hop"
            hop_bin.parent.mkdir(parents=True, exist_ok=True)
            hop_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write("level=ERROR message=\"Free usage limit reached\"\n")
            r1 = guard.tick()
            self.assertIn(r1["action"], ("hopped", "hop_failed"))
            events = guard.history.read_events(event_type="quota_hit")
            self.assertEqual(len(events), 1)

    def _seed_drafts_db(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE IF NOT EXISTS state (key TEXT, value TEXT)")
        con.execute("INSERT INTO state VALUES ('free-limit', '1')")
        con.execute("INSERT INTO state VALUES ('go-upsell', '1')")
        con.execute("INSERT INTO state VALUES ('keep-me', 'ok')")
        con.commit()
        con.close()

    def test_clear_opencode_drafts_windows_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="windows")
            assert paths.appdata is not None
            assert paths.local_appdata is not None
            roaming_db = paths.appdata / "ai.opencode.desktop" / "drafts.sqlite"
            local_db = paths.local_appdata / "opencode" / "drafts.sqlite"
            self._seed_drafts_db(roaming_db)
            self._seed_drafts_db(local_db)

            removed = clear_opencode_drafts(paths.home, paths=paths)
            self.assertEqual(removed, 4)

            # Also verify env fallback when paths=None.
            self._seed_drafts_db(roaming_db)
            self._seed_drafts_db(local_db)
            with mock.patch.dict(
                os.environ,
                {"APPDATA": str(paths.appdata), "LOCALAPPDATA": str(paths.local_appdata)},
                clear=False,
            ):
                removed_env = clear_opencode_drafts(paths.home)
            self.assertEqual(removed_env, 4)

    def test_find_real_opencode_binary_windows_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = make_paths(root, platform="windows")
            assert paths.local_appdata is not None
            assert paths.appdata is not None
            base_env = {
                "PATH": "",
                "LOCALAPPDATA": str(paths.local_appdata),
                "APPDATA": str(paths.appdata),
                "USERPROFILE": str(paths.home),
            }

            # 1) %APPDATA%\npm\opencode.cmd
            npm_cmd = paths.appdata / "npm" / "opencode.cmd"
            npm_cmd.parent.mkdir(parents=True, exist_ok=True)
            npm_cmd.write_text("@echo off\r\nnode opencode.js %*\r\n", encoding="utf-8")
            self.assertEqual(find_real_opencode_binary(paths, env=base_env), str(npm_cmd))

            # 2) %USERPROFILE%\.opencode\bin\opencode.exe takes precedence over npm cmd
            user_exe = paths.home / ".opencode" / "bin" / "opencode.exe"
            user_exe.parent.mkdir(parents=True, exist_ok=True)
            user_exe.write_bytes(b"MZfake-pe")
            self.assertEqual(find_real_opencode_binary(paths, env=base_env), str(user_exe))

            # 3) %LOCALAPPDATA%\opencode\opencode.exe takes precedence over userprofile
            local_exe = paths.local_appdata / "opencode" / "opencode.exe"
            local_exe.parent.mkdir(parents=True, exist_ok=True)
            local_exe.write_bytes(b"MZfake-pe")
            self.assertEqual(find_real_opencode_binary(paths, env=base_env), str(local_exe))

            # 4) shutil.which("opencode.exe") takes precedence over localappdata
            which_dir = root / "pathbin"
            which_dir.mkdir(parents=True, exist_ok=True)
            which_exe = which_dir / "opencode.exe"
            which_exe.write_bytes(b"MZfake-pe")
            which_exe.chmod(which_exe.stat().st_mode | stat.S_IXUSR)
            env_with_path = dict(base_env, PATH=str(which_dir))
            self.assertEqual(find_real_opencode_binary(paths, env=env_with_path), str(which_exe))

    def test_find_real_opencode_binary_posix_skips_shim(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = make_paths(root, platform="linux")
            shim = paths.real_opencode
            shim.parent.mkdir(parents=True, exist_ok=True)
            shim.write_text("#!/bin/sh\nexec ~/.local/share/opencode-unlimited/scripts/zen-lane.sh \"$@\"\n", encoding="utf-8")
            shim.chmod(0o755)

            real_bin = paths.openhop_data_dir / "real-opencode"
            real_bin.parent.mkdir(parents=True, exist_ok=True)
            real_bin.write_bytes(b"\x7fELFfake-binary")
            real_bin.chmod(0o755)

            found = find_real_opencode_binary(paths, env={"PATH": ""})
            self.assertEqual(found, str(real_bin))

    def test_kill_stale_continue_procs_windows_and_bsd_fallback(self) -> None:
        calls = []

        def win_runner(argv, timeout=5.0):
            calls.append(list(argv))
            if argv[0] == "powershell":
                return (
                    0,
                    "4242\t10\tC:\\opencode\\opencode.exe run --session sess-1 continue\n"
                    "5353\t2400\tC:\\opencode\\opencode.exe run --session sess-old continue\n"
                    "6464\t10\tC:\\opencode\\opencode.exe run --session other continue\n",
                    "",
                    None,
                )
            return 0, "", "", None

        _kill_stale_continue_procs(
            r"C:\opencode\opencode.exe",
            ["sess-1"],
            runner=win_runner,
            platform="windows",
        )
        taskkills = [c for c in calls if c[0] == "taskkill"]
        self.assertEqual(taskkills, [["taskkill", "/PID", "4242", "/F"], ["taskkill", "/PID", "5353", "/F"]])

        # Guarded fallback: runner raising must not propagate.
        def failing_runner(argv, timeout=5.0):
            raise OSError("powershell unavailable")

        _kill_stale_continue_procs(
            r"C:\opencode\opencode.exe",
            ["sess-1"],
            runner=failing_runner,
            platform="windows",
        )

        # macOS BSD ps fallback when `etimes` fails.
        ps_calls = []

        def bsd_ps_runner(argv, timeout=5.0):
            ps_calls.append(list(argv))
            if "etimes=" in " ".join(argv):
                return 1, "", "ps: etimes: keyword not found", None
            return 0, "999999 45:00 /usr/local/bin/opencode run --session sess-x continue\n", "", None

        with mock.patch("sethop.router.os.kill") as mock_kill:
            _kill_stale_continue_procs("/usr/local/bin/opencode", [], runner=bsd_ps_runner, platform="macos")
            self.assertEqual(len(ps_calls), 2)
            mock_kill.assert_called_once()
            self.assertEqual(mock_kill.call_args[0][0], 999999)

    def test_guard_daemon_status_handles_corrupt_and_stale_meta(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            self.assertEqual(guard_daemon_status(paths)["running"], False)

            paths.guard_daemon_file.parent.mkdir(parents=True, exist_ok=True)
            paths.guard_daemon_file.write_text(json.dumps({"pid": "bad"}), encoding="utf-8")
            st = guard_daemon_status(paths)
            self.assertFalse(st["running"])
            self.assertFalse(paths.guard_daemon_file.exists())

            paths.guard_daemon_file.write_text(
                json.dumps({"pid": os.getpid(), "started_at": "2026-01-01T00:00:00+00:00"}),
                encoding="utf-8",
            )
            st_live = guard_daemon_status(paths)
            self.assertTrue(st_live["running"])
            self.assertEqual(st_live["pid"], os.getpid())


if __name__ == "__main__":
    unittest.main()
