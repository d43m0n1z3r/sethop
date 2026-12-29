from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import cli  # noqa: E402
from sethop.collector import Collector, Snapshot  # noqa: E402
from sethop.config import load_config, redact_mapping  # noqa: E402
from sethop.core import (  # noqa: E402
    detect_mode,
    detect_shim_kind,
    ensure_lane_shim,
    ensure_windows_shim,
    restore_opencode,
)
from sethop.heal import HealConfig, HealPolicy  # noqa: E402
from sethop.manifest import empty_manifest, load_manifest, save_manifest  # noqa: E402
from sethop.metrics import format_prometheus  # noqa: E402
from sethop.paths import Paths  # noqa: E402
from sethop.probes import ServiceInfo  # noqa: E402
from sethop.toml_compat import loads_subset  # noqa: E402
from sethop.uninstall import uninstall  # noqa: E402
from tests.support import FakeClock, MockRunner  # noqa: E402


class RootlessAndDecoupleTests(unittest.TestCase):
    def test_config_router_proxy_pool_and_subset_parser(self) -> None:
        raw = """
[router]
backend = "pool"
rootless = true
proxy_url = "socks5h://alice:secret@127.0.0.1:1080"

[proxy]
enabled = true
listen_port = 41987
reverse_port = 41988
retry_statuses = [429, 403]

[pool]
strategy = "least_latency"
include_warp = false
endpoints = ["p1"]

[pool.nodes.p1]
url = "socks5h://bob:pw@127.0.0.1:1081"
weight = 2
"""
        parsed = loads_subset(raw)
        self.assertEqual(parsed["pool"]["nodes"]["p1"]["weight"], 2)

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg_path = home / "config.toml"
            cfg_path.write_text(raw, encoding="utf-8")
            cfg = load_config(paths=Paths.resolve(platform="linux", home=home, env={}), config_path=cfg_path)
            self.assertTrue(cfg.ok, cfg.errors)
            self.assertEqual(cfg.warnings, [])
            self.assertEqual(cfg.get("router", "backend"), "pool")
            self.assertTrue(cfg.get("router", "rootless"))
            eff = cfg.effective(redact=True)
            self.assertIn("***@", eff["router"]["proxy_url"])
            self.assertNotIn("secret", eff["router"]["proxy_url"])
            self.assertNotIn("pw@", eff["pool"]["nodes"]["p1"]["url"])

    def test_native_posix_and_windows_shim_without_openhop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(platform="linux", home=home, env={})
            paths.bin_dir.mkdir(parents=True, exist_ok=True)
            orig = paths.opencode_shim
            orig.write_bytes(b"\x7fELF-fake-opencode")
            os.chmod(orig, 0o755)
            manifest = empty_manifest(paths)

            ok_s, _ = ensure_lane_shim(paths, manifest, native=True, proxy_url="http://127.0.0.1:41987")
            self.assertTrue(ok_s)
            self.assertEqual(detect_shim_kind(orig), "native")
            self.assertEqual(detect_mode(paths)[0], "unlimited")
            self.assertTrue(paths.sethop_opencode_backup.is_file())
            self.assertIn("sethop-lane", orig.read_text(encoding="utf-8"))

            # Tampered backup must be refused!
            paths.sethop_opencode_backup.write_bytes(b"TAMPERED")
            ok_bad, msg_bad = restore_opencode(paths, manifest)
            self.assertFalse(ok_bad)
            self.assertIn("SHA-256", msg_bad)

            # Valid backup restores cleanly.
            paths.sethop_opencode_backup.write_bytes(b"\x7fELF-fake-opencode")
            ok_rest, _ = restore_opencode(paths, manifest)
            self.assertTrue(ok_rest)
            self.assertEqual(orig.read_bytes(), b"\x7fELF-fake-opencode")

            # Windows native shim
            win_paths = Paths.resolve(
                platform="windows",
                home=home,
                env={"LOCALAPPDATA": str(home / "Local"), "APPDATA": str(home / "Roaming")},
            )
            ok_w, _ = ensure_windows_shim(win_paths, proxy_url="http://127.0.0.1:1080")
            self.assertTrue(ok_w)
            self.assertEqual(detect_shim_kind(win_paths.opencode_shim), "native")
            self.assertIn("127.0.0.1:1080", win_paths.opencode_shim.read_text(encoding="utf-8"))

    def test_rootless_toggle_and_uninstall_never_use_sudo_or_warp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(
                platform="linux",
                home=home,
                etc_dir=home / "etc",
                env={"XDG_STATE_HOME": str(home / "state"), "XDG_CONFIG_HOME": str(home / "config")},
            )
            env = {
                "HOME": str(home),
                "PATH": str(home / "empty-bin"),
                "SETHOP_BACKEND": "proxy",
                "SETHOP_ROOTLESS": "1",
                "SETHOP_PROXY_URL": "http://127.0.0.1:8080",
            }
            priv_calls = []

            def fail_priv(argv, **kwargs):
                priv_calls.append(list(argv))
                raise AssertionError(f"privileged command called in rootless mode: {argv}")

            rc = cli.cmd_toggle(paths, "unlimited", runner=MockRunner(), priv_runner=fail_priv, env=env)
            self.assertEqual(rc, 0)
            self.assertEqual(detect_shim_kind(paths.opencode_shim), "native")
            self.assertTrue(paths.proxy_env_file.is_file())
            self.assertEqual(priv_calls, [])

            rc_acc = cli.cmd_toggle(paths, "account", runner=MockRunner(), priv_runner=fail_priv, env=env)
            self.assertEqual(rc_acc, 0)
            self.assertEqual(priv_calls, [])

            manifest = load_manifest(paths)
            manifest["backend"] = "proxy"
            manifest["rootless"] = True
            save_manifest(paths, manifest)
            rc_un = uninstall(paths, yes=True, runner=MockRunner(), priv_runner=fail_priv, env=env)
            self.assertEqual(rc_un, 0)
            self.assertEqual(priv_calls, [])

    def test_collector_heal_and_metrics_rootless_proxy_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg_file = home / "config.toml"
            cfg_file.write_text(
                '[router]\nbackend = "pool"\nrootless = true\n[pool]\ninclude_warp = false\nendpoints = ["p1", "p2"]\n',
                encoding="utf-8",
            )
            paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
            cfg = load_config(paths=paths, config_path=cfg_file)
            runner = MockRunner()
            col = Collector(
                paths=paths,
                config=cfg,
                runner=runner,
                connector=lambda addr, timeout: type("S", (), {"close": lambda self: None})(),
                egress_fetcher=lambda *a: ("ip=198.51.100.5\ncolo=SGP\n", 12),
                acquire_lock=False,
            )
            try:
                snap = col.refresh(force_egress=True)
            finally:
                col.close()
            self.assertEqual(snap.backend, "pool")
            self.assertTrue(snap.rootless)
            self.assertEqual(snap.pool_total, 2)
            self.assertEqual(snap.pool_healthy, 2)
            # Never invokes warp-cli or sudo/systemctl in rootless pool mode.
            for call in runner.calls:
                self.assertNotIn("warp-cli", " ".join(call))
                self.assertNotIn("systemctl", " ".join(call))

            # HealPolicy gates WARP rules and sudo restarts in rootless non-WARP mode.
            clock = FakeClock(100.0)
            policy = HealPolicy(HealConfig(enabled=True, proxy_down_samples=1, service_down_samples=1), clock=clock)
            non_warp = Snapshot(
                platform="linux",
                mode="unlimited",
                backend="proxy",
                rootless=True,
                proxy_open=False,
                warp_status="connected",
                warp_mode="warp",
                warp_protocol="wireguard",
                services=[ServiceInfo("keeper", "keeper", "failed", "down")],
            )
            self.assertEqual(policy.evaluate(non_warp), [])

            prom = format_prometheus(snap)
            self.assertIn('sethop_backend_info{backend="pool",rootless="1",shim="none"} 1', prom)
            self.assertIn("sethop_pool_endpoints_healthy 2", prom)
            self.assertIn("sethop_pool_endpoints_total 2", prom)

    def test_cli_pool_and_proxy_status_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            cfg_file = home / "config.toml"
            cfg_file.write_text(
                '[router]\nbackend = "pool"\n[pool]\ninclude_warp = false\nendpoints = ["n1"]\n[pool.nodes.n1]\nurl = "socks5h://u:p@127.0.0.1:1080"\n',
                encoding="utf-8",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["pool", "list", "--config", str(cfg_file), "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["total"], 1)
            self.assertIn("***@", data["endpoints"][0]["url"])

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli.main(["proxy", "status", "--config", str(cfg_file), "--json"])
            self.assertIn(rc2, (0, 1))
            st = json.loads(buf2.getvalue())
            self.assertIn("running", st)

    def test_service_cmd_includes_unit_and_toggle_stops_stale_opencode_service(self) -> None:
        from unittest import mock
        from sethop.core import stop_opencode_service

        calls = []

        def fake_runner(argv, timeout=30.0, env=None):
            calls.append(list(argv))
            if argv[0] == "ps":
                return (
                    0,
                    "101 /home/u/.opencode/bin/opencode\n"
                    "202 /home/u/.opencode/bin/opencode serve --service\n"
                    "303 grep opencode serve --service\n",
                    "",
                    None,
                )
            return 0, "", "", None

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            paths = Paths.resolve(platform="linux", home=home, etc_dir=home / "etc", env={})
            killed = []
            with mock.patch("os.kill", side_effect=lambda pid, sig: killed.append((pid, sig))):
                cnt, msg = stop_opencode_service(paths, runner=fake_runner)
            self.assertEqual(cnt, 1)
            self.assertEqual([p for p, _ in killed], [202])
            self.assertIn("1 stale opencode service", msg)

            # Windows path
            win_paths = Paths.resolve(
                platform="windows",
                home=home,
                env={"LOCALAPPDATA": str(home / "Local"), "APPDATA": str(home / "Roaming")},
            )
            win_calls = []

            def fake_win_runner(argv, timeout=30.0, env=None):
                win_calls.append(list(argv))
                if argv[0] == "powershell":
                    return 0, "444\n", "", None
                return 0, "", "", None

            wcnt, _ = stop_opencode_service(win_paths, runner=fake_win_runner)
            self.assertEqual(wcnt, 1)
            self.assertIn(["taskkill", "/PID", "444", "/F"], win_calls)

            # _service_cmd appends unit argument
            cli._service_cmd(
                "stop",
                True,
                "opencode-unlimited-guard.service",
                {},
                fake_runner,
                fake_runner,
                privileged=False,
            )
            self.assertEqual(calls[-1], ["systemctl", "--user", "stop", "opencode-unlimited-guard.service"])
            cli._service_cmd(
                "stop",
                False,
                "opencode-unlimited-keeper.service",
                {},
                fake_runner,
                fake_runner,
                privileged=True,
            )
            self.assertEqual(calls[-1], ["systemctl", "stop", "opencode-unlimited-keeper.service"])

            # toggle account in WARP mode invokes stop on guard, keeper, native daemons & stale opencode serve --service
            t_calls = []
            p_calls = []

            def t_run(argv, timeout=30.0, env=None):
                t_calls.append(list(argv))
                if argv[0] == "ps":
                    return 0, "555 /home/u/.opencode/bin/opencode serve --service\n", "", None
                return 0, "", "", None

            def p_run(argv, timeout=30.0, env=None):
                p_calls.append(list(argv))
                return 0, "", "", None

            killed.clear()
            with mock.patch("os.kill", side_effect=lambda pid, sig: killed.append((pid, sig))):
                rc = cli.cmd_toggle(paths, "account", runner=t_run, priv_runner=p_run, env={"HOME": str(home)})
            self.assertEqual(rc, 0)
            self.assertIn(["systemctl", "--user", "stop", "opencode-unlimited-guard.service"], t_calls)
            self.assertIn(["systemctl", "stop", "opencode-unlimited-keeper.service"], p_calls)
            self.assertEqual([p for p, _ in killed], [555])


if __name__ == "__main__":
    unittest.main()
