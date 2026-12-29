from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Snapshot  # noqa: E402
from sethop.heal import (  # noqa: E402
    EXACT_LINUX_RESTART_CMDS,
    HealConfig,
    HealEngine,
    HealPolicy,
    is_ip_burnt,
    run_verified_hop,
)
from sethop.probes import ServiceInfo  # noqa: E402
from tests.support import FakeClock, MockRunner  # noqa: E402


class HealTests(unittest.TestCase):
    def test_enabled_by_default_and_never_acts_in_account_mode(self) -> None:
        clock = FakeClock(100.0)
        disabled_policy = HealPolicy(HealConfig(enabled=False), clock=clock)
        snap = Snapshot(mode="unlimited", proxy_open=False)
        for _ in range(3):
            decisions = disabled_policy.evaluate(snap)
        self.assertEqual(len(decisions), 1)
        self.assertTrue(decisions[0].suppressed)
        self.assertEqual(decisions[0].suppression_reason, "disabled")

        enabled_policy = HealPolicy(HealConfig(proxy_down_samples=2), clock=clock)
        self.assertTrue(enabled_policy.config.enabled)
        acc_snap = Snapshot(mode="account", proxy_open=False)
        enabled_policy.evaluate(acc_snap)
        d_acc = enabled_policy.evaluate(acc_snap)
        self.assertEqual(d_acc, [])

    def test_masque_drift_triggers_fix_proxy(self) -> None:
        clock = FakeClock(200.0)
        policy = HealPolicy(HealConfig(enabled=True, proxy_down_samples=2), clock=clock)
        drift_snap = Snapshot(
            mode="unlimited",
            proxy_open=True,
            warp_status="connected",
            warp_mode="warp",
            warp_protocol="wireguard",
        )
        self.assertEqual(policy.evaluate(drift_snap), [])
        decs = policy.evaluate(drift_snap)
        self.assertEqual(len(decs), 1)
        self.assertEqual(decs[0].rule, "masque_drift")
        self.assertEqual(decs[0].action, "fix_proxy")
        self.assertFalse(decs[0].suppressed)

    def test_cooldown_cap_and_circuit_breaker(self) -> None:
        clock = FakeClock(1000.0)
        cfg = HealConfig(
            enabled=True,
            proxy_down_samples=1,
            cooldown_seconds=60.0,
            max_attempts_per_hour=3,
            circuit_breaker_failures=2,
            circuit_breaker_reset_seconds=300.0,
        )
        policy = HealPolicy(cfg, clock=clock)
        snap = Snapshot(mode="unlimited", proxy_open=False)

        d1 = policy.evaluate(snap)[0]
        self.assertFalse(d1.suppressed)
        policy.record_outcome("proxy_down", ok=False)

        # Immediately suppressed by cooldown.
        d2 = policy.evaluate(snap)[0]
        self.assertTrue(d2.suppressed)
        self.assertIn("cooldown", d2.suppression_reason)

        # Advance past exponential backoff (60 * 2^1 = 120s).
        clock.advance(125.0)
        d3 = policy.evaluate(snap)[0]
        self.assertFalse(d3.suppressed)
        policy.record_outcome("proxy_down", ok=False)

        # Circuit breaker trips after 2 consecutive failures.
        clock.advance(250.0)
        d4 = policy.evaluate(snap)[0]
        self.assertTrue(d4.suppressed)
        self.assertIn("circuit_open", d4.suppression_reason)

        # Manual reset clears breaker, then max_attempts_per_hour caps after 3rd attempt.
        policy.reset_circuit("proxy_down")
        clock.advance(250.0)
        d5 = policy.evaluate(snap)[0]
        self.assertFalse(d5.suppressed)
        policy.record_outcome("proxy_down", ok=True)

        clock.advance(120.0)
        d6 = policy.evaluate(snap)[0]
        self.assertTrue(d6.suppressed)
        self.assertIn("max_attempts_per_hour", d6.suppression_reason)

    def test_flap_detection_and_service_restart_uses_exact_cmds(self) -> None:
        clock = FakeClock(500.0)
        cfg = HealConfig(
            enabled=True,
            service_down_samples=2,
            flap_threshold=3,
            flap_window_seconds=120.0,
        )
        policy = HealPolicy(cfg, clock=clock)
        for status in ("connected", "disconnected", "connected", "disconnected"):
            clock.advance(10.0)
            decs = policy.evaluate(
                Snapshot(
                    mode="unlimited",
                    proxy_open=True,
                    warp_status=status,
                    services=[ServiceInfo("guard", "guard", "failed", "exit-code")],
                )
            )
        rules = {d.rule for d in decs}
        self.assertIn("service_guard", rules)
        self.assertIn("warp_flap", rules)

        # Assert no wildcard in exact restart commands.
        for cmd in EXACT_LINUX_RESTART_CMDS.values():
            self.assertNotIn("*", " ".join(cmd))

        # Execute decision with mocked runner.
        audits = []
        notifies = []
        runner = MockRunner()
        engine = HealEngine(
            policy,
            warp_cli=Path("/usr/bin/warp-cli"),
            runner=runner,
            audit_fn=lambda a, r, d: audits.append((a, r, d)),
            notify_fn=lambda e, t, m: notifies.append((e, t, m)),
        )
        guard_dec = [d for d in decs if d.rule == "service_guard"][0]
        ok, _ = engine.execute_decision(guard_dec)
        self.assertTrue(ok)
        self.assertEqual(runner.calls[0], list(EXACT_LINUX_RESTART_CMDS["guard"]))
        self.assertEqual(audits[0][1], "ok")
        self.assertEqual(notifies[0][0], "heal_recovered")

    def test_macos_and_windows_service_heal_parity(self) -> None:
        clock = FakeClock(200.0)
        cfg = HealConfig(enabled=True, service_down_samples=1)

        # macOS launchd restart
        mac_policy = HealPolicy(cfg, clock=clock)
        mac_decs = mac_policy.evaluate(
            Snapshot(
                platform="macos",
                mode="unlimited",
                proxy_open=True,
                warp_status="connected",
                services=[ServiceInfo("launchd", "launchd", "inactive", "plist not loaded")],
            )
        )
        self.assertEqual([d.action for d in mac_decs], ["restart_launchd"])
        mac_runner = MockRunner()
        mac_engine = HealEngine(mac_policy, platform="macos", runner=mac_runner)
        ok_mac, _ = mac_engine.execute_decision(mac_decs[0])
        self.assertTrue(ok_mac)
        self.assertEqual(mac_runner.calls[0][:3], ["launchctl", "kickstart", "-k"])

        # Windows warp-svc restart
        win_policy = HealPolicy(cfg, clock=clock)
        win_decs = win_policy.evaluate(
            Snapshot(
                platform="windows",
                mode="unlimited",
                proxy_open=True,
                warp_status="connected",
                services=[ServiceInfo("warp-svc", "warp-svc", "inactive", "stopped")],
            )
        )
        self.assertEqual([d.action for d in win_decs], ["restart_warp-svc"])
        win_runner = MockRunner()
        win_engine = HealEngine(win_policy, platform="windows", runner=win_runner)
        ok_win, _ = win_engine.execute_decision(win_decs[0])
        self.assertTrue(ok_win)
        self.assertEqual(win_runner.calls[0], ["sc", "start", "warp-svc"])

    def test_is_ip_burnt_matches_exact_and_ipv6_prefix(self) -> None:
        burnt = ["2001:db8:abcd:0001::/64", "198.51.100.7"]
        self.assertTrue(is_ip_burnt("2001:db8:abcd:1::99", burnt))
        self.assertFalse(is_ip_burnt("2001:db8:abcd:2::1", burnt))
        self.assertTrue(is_ip_burnt("198.51.100.7", burnt))
        self.assertFalse(is_ip_burnt("198.51.100.8", burnt))

    def test_verified_hop_retries_burnt_and_unchanged_and_counts_only_on_success(self) -> None:
        clock = FakeClock(0.0)
        sleeps = []
        # Sequence: pre-hop -> unchanged -> burnt /64 -> fresh!
        ip_seq = iter(
            [
                "ip=2001:db8:1::10\nwarp=on\ncolo=SIN\n",
                "ip=2001:db8:1::10\nwarp=on\ncolo=SIN\n",
                "ip=2001:db8:9::42\nwarp=on\ncolo=SIN\n",
                "ip=2001:db8:2::77\nwarp=on\ncolo=SIN\n",
            ]
        )
        verified_calls = []

        def fake_runner(argv, timeout=60.0):
            clock.advance(1.5)
            return 0, "ok", "", None

        res = run_verified_hop(
            platform="linux",
            hop_bin=Path("/bin/true"),
            max_retries=3,
            backoff_base=2.0,
            backoff_cap=10.0,
            runner=fake_runner,
            egress_fetcher=lambda *a: (next(ip_seq), 10),
            sleep_fn=lambda d: (sleeps.append(d), clock.advance(d)),
            clock=clock,
            burnt_override=["2001:db8:9::/64"],
            on_verified_success=lambda r: verified_calls.append(r),
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.attempts, 3)
        self.assertEqual(res.pre_ip, "2001:db8:1::10")
        self.assertEqual(res.post_ip, "2001:db8:2::77")
        self.assertEqual(sleeps, [2.0, 4.0])
        self.assertEqual(len(verified_calls), 1)

        # When every attempt stays burnt, ok is False and counter callback is NOT called.
        burnt_seq = iter(
            [
                "ip=2001:db8:1::1\nwarp=on\n",
                "ip=2001:db8:9::1\nwarp=on\n",
                "ip=2001:db8:9::2\nwarp=on\n",
            ]
        )
        fail_callbacks = []
        res_fail = run_verified_hop(
            platform="windows",
            hop_bin=Path("openhop.exe"),
            max_retries=2,
            runner=fake_runner,
            egress_fetcher=lambda *a: (next(burnt_seq), 10),
            sleep_fn=lambda d: None,
            clock=clock,
            burnt_override=["2001:db8:9::/64"],
            on_verified_success=lambda r: fail_callbacks.append(r),
        )
        self.assertFalse(res_fail.ok)
        self.assertTrue(res_fail.burnt)
        self.assertEqual(fail_callbacks, [])


if __name__ == "__main__":
    unittest.main()
