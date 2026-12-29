from __future__ import annotations

import http.server
import ssl
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.core import build_sudoers_rule  # noqa: E402
from sethop.diagnostics import (  # noqa: E402
    apply_endpoint_interactive,
    benchmark_endpoints,
    check_dns_ipv6_leak,
    check_firewall,
    check_tls_reachability,
    run_diagnostics,
    split_endpoint,
)
from tests.support import MockRunner, make_paths  # noqa: E402


class DiagnosticsTests(unittest.TestCase):
    def test_firewall_uses_exact_readonly_commands_and_detects_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            ok_out = (
                "Chain OUC_LEAKGUARD (1 references)\n"
                "target     prot opt source               destination\n"
                "ACCEPT     all  --  0.0.0.0/0            127.0.0.0/8\n"
                "DROP       all  --  0.0.0.0/0            0.0.0.0/0\n"
            )
            runner = MockRunner(handler=lambda argv: (0, ok_out, "", None))
            res = check_firewall(paths, runner=runner, env={"PATH": ""}, warp_mode="warp")
            self.assertEqual(res.status, "ok")
            self.assertEqual(res.data["ipv4"]["rules"], 2)
            self.assertEqual(res.data["ipv6"]["rules"], 2)
            self.assertEqual(len(runner.calls), 2)
            for call in runner.calls:
                self.assertEqual(call[-2:], ["-nL", "OUC_LEAKGUARD"])
                self.assertEqual(call[1], "-n")

            # Missing chain reported as fail when keeper is active and no nftables detected.
            def _missing_handler(argv):
                if argv[-2:] == ["-nL", "OUC_LEAKGUARD"]:
                    return 1, "", "iptables: No chain/target/match by that name.", None
                if argv[:2] == ["systemctl", "is-active"]:
                    return 0, "active\n", "", None
                return 1, "", "not found", None

            res_missing = check_firewall(paths, runner=MockRunner(handler=_missing_handler), env={"PATH": ""})
            self.assertEqual(res_missing.status, "fail")
            self.assertEqual(res_missing.data["ipv4"]["state"], "missing")

            # Missing chain with nftables active downgrades to warn with clear context.
            def _nft_handler(argv):
                if argv[-2:] == ["-nL", "OUC_LEAKGUARD"]:
                    return 1, "", "iptables: No chain/target/match by that name.", None
                if argv[:2] == ["systemctl", "is-active"]:
                    return 0, "active\n", "", None
                if argv[:3] == ["nft", "list", "tables"]:
                    return 0, "table inet filter\n", "", None
                return 1, "", "", None

            res_nft = check_firewall(paths, runner=MockRunner(handler=_nft_handler), env={"PATH": ""})
            self.assertEqual(res_nft.status, "warn")
            self.assertTrue(res_nft.data["nftables_detected"])
            self.assertIn("nftables", res_nft.detail)

            # Missing chain with keeper inactive downgrades to warn.
            def _inactive_handler(argv):
                if argv[-2:] == ["-nL", "OUC_LEAKGUARD"]:
                    return 1, "", "iptables: No chain/target/match by that name.", None
                if argv[:2] == ["systemctl", "is-active"]:
                    return 3, "inactive\n", "", None
                return 1, "", "", None

            res_inactive = check_firewall(paths, runner=MockRunner(handler=_inactive_handler), env={"PATH": ""})
            self.assertEqual(res_inactive.status, "warn")
            self.assertIn("keeper: inactive", res_inactive.detail)

            # WarpProxy mode intentionally skips OUC_LEAKGUARD (matches upstream warp-keeper.sh).
            res_proxy = check_firewall(paths, runner=runner, env={"PATH": ""}, warp_mode="warpproxy")
            self.assertEqual(res_proxy.status, "skip")
            self.assertIn("WarpProxy", res_proxy.detail)

            # VPS flag intentionally skips OUC_LEAKGUARD.
            paths.vps_flag.parent.mkdir(parents=True, exist_ok=True)
            paths.vps_flag.write_text("1\n", encoding="utf-8")
            res_vps = check_firewall(paths, runner=runner, env={"PATH": ""})
            self.assertEqual(res_vps.status, "skip")
            self.assertIn("VPS", res_vps.detail)
            paths.vps_flag.unlink()

            # Empty chain reported as fail.
            empty_out = (
                "Chain OUC_LEAKGUARD (0 references)\n"
                "target     prot opt source               destination\n"
            )
            empty_runner = MockRunner(handler=lambda argv: (0, empty_out, "", None))
            res_empty = check_firewall(paths, runner=empty_runner, env={"PATH": ""})
            self.assertEqual(res_empty.status, "fail")
            self.assertEqual(res_empty.data["ipv4"]["state"], "empty")

            # Non-Linux platforms run their native read-only firewall checks.
            mac_paths = make_paths(Path(td), platform="macos")
            mac_ok = check_firewall(
                mac_paths,
                runner=MockRunner(handler=lambda argv: (0, "Status: Enabled\n", "", None)),
            )
            self.assertEqual(mac_ok.status, "ok")
            mac_denied = check_firewall(
                mac_paths,
                runner=MockRunner(handler=lambda argv: (1, "", "pfctl: /dev/pf: Permission denied\n", None)),
            )
            self.assertEqual(mac_denied.status, "warn")
            self.assertEqual(mac_denied.data["pf"]["state"], "permission_denied")

            win_paths = make_paths(Path(td), platform="windows")
            win_ok = check_firewall(
                win_paths,
                runner=MockRunner(
                    handler=lambda argv: (
                        0,
                        "Domain Profile Settings:\nState ON\nPrivate Profile Settings:\nState ON\n",
                        "",
                        None,
                    )
                ),
            )
            self.assertEqual(win_ok.status, "ok")
            win_warn = check_firewall(
                win_paths,
                runner=MockRunner(
                    handler=lambda argv: (0, "State ON\nState OFF\n", "", None)
                ),
            )
            self.assertEqual(win_warn.status, "warn")

    def test_dns_ipv6_leak_compares_direct_and_proxied_samples(self) -> None:
        def healthy_fetcher(proxy_url, via_proxy, timeout):
            if via_proxy:
                return "ip=2001:db8:abcd::1\nwarp=on\ncolo=SIN\n", 21
            return "ip=198.51.100.20\nwarp=off\ncolo=SJC\n", 14

        res = check_dns_ipv6_leak(fetcher=healthy_fetcher)
        self.assertEqual(res.status, "ok")
        self.assertTrue(res.data["proxied"]["is_ipv6"])
        self.assertFalse(res.data["direct"]["is_ipv6"])
        self.assertIn("direct=IPv4, proxy=IPv6", res.detail)

        # Leak warning when direct and proxied match without WARP on direct.
        def leak_fetcher(proxy_url, via_proxy, timeout):
            if via_proxy:
                return "ip=198.51.100.20\nwarp=on\ncolo=SJC\n", 20
            return "ip=198.51.100.20\nwarp=off\ncolo=SJC\n", 15

        res_leak = check_dns_ipv6_leak(fetcher=leak_fetcher)
        self.assertEqual(res_leak.status, "warn")

        # Proxied not using WARP warns.
        def off_fetcher(proxy_url, via_proxy, timeout):
            return "ip=198.51.100.20\nwarp=off\ncolo=SJC\n", 10

        res_off = check_dns_ipv6_leak(fetcher=off_fetcher)
        self.assertEqual(res_off.status, "warn")

    def test_tls_reachability_handles_ok_cert_err_and_failure(self) -> None:
        res_ok = check_tls_reachability(
            tls_prober=lambda ph, pp, th, tp, t: {
                "ok": True,
                "tls_version": "TLSv1.3",
                "handshake_ms": 42,
                "total_ms": 75,
                "common_name": "opencode.ai",
                "not_after": "Jan 01 00:00:00 2027 GMT",
            }
        )
        self.assertEqual(res_ok.status, "ok")
        self.assertEqual(res_ok.latency_ms, 75)
        self.assertIn("TLSv1.3", res_ok.detail)

        def cert_fail(*args):
            raise ssl.SSLCertVerificationError("expired")

        res_cert = check_tls_reachability(tls_prober=cert_fail)
        self.assertEqual(res_cert.status, "fail")
        self.assertIn("certificate verification failed", res_cert.detail)

        def conn_fail(*args):
            raise OSError("connection refused")

        res_conn = check_tls_reachability(tls_prober=conn_fail)
        self.assertEqual(res_conn.status, "fail")

    def test_endpoint_benchmark_validation_and_interactive_apply(self) -> None:
        self.assertEqual(split_endpoint("162.159.192.1:2408"), ("162.159.192.1", 2408))
        self.assertEqual(split_endpoint("[2606:4700:d0::1]:2408"), ("2606:4700:d0::1", 2408))
        for bad in ("162.159.192.1;rm -rf /", "example.com:2408", "1.2.3.4:99999", "not-an-ip"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    split_endpoint(bad)

        latencies = {
            "162.159.192.1:2408": 35.0,
            "162.159.193.10:2408": 14.0,
            "162.159.195.1:2408": None,
        }
        res = benchmark_endpoints(
            candidates=list(latencies.keys()),
            samples=2,
            prober=lambda ep, timeout: latencies[ep],
        )
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.data["recommended"], "162.159.193.10:2408")
        self.assertEqual(
            res.data["apply_command"],
            "sudo warp-cli tunnel endpoint set 162.159.193.10:2408",
        )

        # Unreachable candidate list skips cleanly instead of noisy warn.
        res_none = benchmark_endpoints(
            candidates=["162.159.192.1:2408"],
            samples=1,
            prober=lambda ep, timeout: None,
        )
        self.assertEqual(res_none.status, "skip")

        # Ensure sudoers rule NEVER includes `endpoint set` or wildcards.
        rule = build_sudoers_rule("alice", "/bin/systemctl", "/usr/bin/warp-cli", "/sbin/iptables", "/sbin/ip6tables")
        self.assertNotIn("endpoint set", rule)
        self.assertNotIn("*", rule)

        # Interactive apply respects refusal and invokes exact argv on consent.
        with tempfile.TemporaryDirectory() as td:
            fakebin = Path(td) / "bin"
            fakebin.mkdir()
            warp = fakebin / "warp-cli"
            warp.write_text("#!/bin/sh\n", encoding="utf-8")
            warp.chmod(0o755)
            sudo = fakebin / "sudo"
            sudo.write_text("#!/bin/sh\n", encoding="utf-8")
            sudo.chmod(0o755)

            called = []

            def fake_tty(argv, timeout=60.0, env=None):
                called.append(list(argv))
                return 0, "", "", None

            ok_no, msg_no = apply_endpoint_interactive(
                "162.159.193.10:2408",
                env={"PATH": str(fakebin)},
                interactive_runner=fake_tty,
                confirm_fn=lambda p: False,
            )
            self.assertFalse(ok_no)
            self.assertEqual(called, [])

            ok_yes, _ = apply_endpoint_interactive(
                "162.159.193.10:2408",
                env={"PATH": str(fakebin)},
                interactive_runner=fake_tty,
                confirm_fn=lambda p: True,
            )
            self.assertTrue(ok_yes)
            self.assertEqual(
                called,
                [[str(sudo), str(warp), "tunnel", "endpoint", "set", "162.159.193.10:2408"]],
            )

            # Windows applies endpoint directly without sudo.
            called.clear()
            ok_win, _ = apply_endpoint_interactive(
                "162.159.193.10:2408",
                env={"PATH": str(fakebin)},
                interactive_runner=fake_tty,
                confirm_fn=lambda p: True,
                platform="windows",
            )
            self.assertTrue(ok_win)
            self.assertEqual(
                called,
                [[str(warp), "tunnel", "endpoint", "set", "162.159.193.10:2408"]],
            )

    def test_run_diagnostics_with_loopback_http_server(self) -> None:
        class TraceHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                body = b"ip=192.0.2.5\nwarp=on\ncolo=LAX\n"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TraceHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            host, port = srv.server_address
            with tempfile.TemporaryDirectory() as td:
                paths = make_paths(Path(td), platform="linux")
                import urllib.request

                def local_fetch(proxy_url, via_proxy, timeout):
                    with urllib.request.urlopen(f"http://{host}:{port}/cdn-cgi/trace", timeout=3) as resp:
                        return resp.read().decode("utf-8"), 5

                report = run_diagnostics(
                    paths,
                    runner=lambda argv, timeout=5.0: (
                        0,
                        "Chain OUC_LEAKGUARD (1 references)\ntarget prot opt source destination\nACCEPT all -- 0.0.0.0/0 0.0.0.0/0\n",
                        "",
                        None,
                    ),
                    fetcher=local_fetch,
                    tls_prober=lambda *a: {"ok": True, "tls_version": "TLSv1.3", "handshake_ms": 10, "total_ms": 20},
                    endpoint_prober=lambda ep, to: 18.0,
                    env={"PATH": ""},
                )
                self.assertEqual(report["overall"], "ok")
                self.assertEqual(len(report["checks"]), 4)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
