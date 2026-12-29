from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import __version__  # noqa: E402
from sethop import cli  # noqa: E402
from sethop.paths import detect_platform  # noqa: E402
from tests.support import (  # noqa: E402
    MockRunner,
    SafePrivilegedRunner,
    make_paths,
    sha256_bytes,
    write_release,
)


def _make_env(paths, root: Path) -> dict:
    fakebin = root / "cli-fakebin"
    fakebin.mkdir(parents=True, exist_ok=True)
    visudo = fakebin / "visudo"
    visudo.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    visudo.chmod(0o755)
    for name in ("systemctl", "iptables", "ip6tables", "warp-cli"):
        p = fakebin / name
        p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        p.chmod(0o755)

    env = {
        k: v for k, v in os.environ.items() if not k.startswith("SETHOP_")
    }
    env.update(
        {
            "HOME": str(paths.home),
            "PATH": str(fakebin),
            "NO_COLOR": "1",
            "PYTHONPATH": str(ROOT),
            "SETHOP_ETC_DIR": str(paths.etc_dir),
        }
    )
    if paths.xdg_state_home is not None:
        env["XDG_STATE_HOME"] = str(paths.xdg_state_home)
    env.pop("LOCALAPPDATA", None)
    return env


def _run(args, env):
    return subprocess.run(
        [sys.executable, "-m", "sethop", *args],
        cwd=str(ROOT),
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )


class CliTests(unittest.TestCase):
    def test_version_status_detect_and_toggle_status(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)

            proc = _run(["version"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), f"sethop {__version__} (openhop e796fe9)")

            proc = _run(["version", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(
                json.loads(proc.stdout), {"version": __version__, "openhop": "e796fe9"}
            )

            proc = _run(["status", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["sethop_version"], __version__)
            self.assertEqual(data["platform"], detect_platform())
            self.assertEqual(data["mode"], "uninstalled")
            self.assertFalse(data["installed"])
            self.assertIsNone(data["installed_version"])
            self.assertIsNone(data["openhop_version"])
            self.assertEqual(data["pinned_openhop_version"], "e796fe9")
            self.assertEqual(data["manifest"], str(paths.manifest_file))
            self.assertEqual(data["share_dir"], str(paths.share_dir))
            self.assertEqual(data["cli_launcher"], str(paths.cli_launcher))
            self.assertTrue(data["manifest"].startswith(str(root)))
            self.assertFalse(paths.manifest_file.exists())
            self.assertFalse(paths.share_dir.exists())

            proc = _run(["status"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("not installed", proc.stdout)

            proc = _run(["detect-mode"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(proc.stdout.startswith("mode=uninstalled"))

            proc = _run(["toggle", "status"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), f"mode=uninstalled platform={detect_platform()}")

            proc = _run(["verify"], env)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("no install manifest", proc.stdout + proc.stderr)

    def test_install_files_verify_and_dry_run_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            source = root / "source"
            write_release(source, version=__version__)

            proc = _run(
                ["install-files", "--source", str(source), "--dry-run"], env
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Would install", proc.stdout)
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

            proc = _run(
                ["install-files", "--source", str(source), "--mode", "unlimited"],
                env,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(paths.dashboard_py.is_file())
            self.assertTrue(paths.cli_launcher.is_file())
            self.assertTrue(paths.dashboard_launcher.is_symlink())
            self.assertTrue(paths.manifest_file.is_file())
            self.assertTrue(str(paths.manifest_file).startswith(str(root)))

            proc = _run(["verify", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"issues": [], "ok": True})

            proc = _run(["status", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertTrue(data["installed"])
            self.assertEqual(data["installed_version"], __version__)
            self.assertEqual(data["openhop_version"], "e796fe9")

            proc = _run(["uninstall", "--dry-run"], env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Dry run complete", proc.stdout)
            self.assertTrue(paths.dashboard_py.is_file())
            self.assertTrue(paths.manifest_file.is_file())
            self.assertTrue(paths.sudoers_file.exists() is False)

            # Mutually exclusive flags fail at argument parsing before touching state.
            proc = _run(["uninstall", "--yes", "--keep-config", "--purge"], env)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("not allowed", proc.stderr + proc.stdout)
            self.assertTrue(paths.dashboard_py.is_file())

    def test_install_files_skip_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            source = root / "source"
            write_release(source, version=__version__)

            proc = _run(
                ["install-files", "--source", str(source), "--skip-dashboard"],
                env,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Dashboard installation skipped", proc.stdout)
            self.assertFalse(paths.dashboard_py.exists())
            self.assertFalse(paths.dashboard_launcher.exists())
            manifest = json.loads(paths.manifest_file.read_text(encoding="utf-8"))
            kinds = {e["kind"] for e in manifest["files"]}
            self.assertNotIn("dashboard", kinds)
            self.assertNotIn("dashboard-launcher", kinds)
            self.assertTrue(paths.package_dir.is_dir())

    def test_install_files_tampered_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            source = root / "source"
            write_release(source, version=__version__)
            (source / "dashboard" / "dashboard.py").write_bytes(b"tampered")

            proc = _run(["install-files", "--source", str(source)], env)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Integrity check failed", proc.stderr + proc.stdout)
            self.assertIn("SHA-256 mismatch", proc.stderr + proc.stdout)
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_sudoers_print_and_write_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)

            proc = _run(["sudoers", "--user", "testuser"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(proc.stdout.startswith(f"# Managed by sethop {__version__}"))
            self.assertIn("testuser ALL=(root) NOPASSWD:", proc.stdout)
            self.assertNotIn("*", proc.stdout)
            self.assertIn(
                "systemctl restart opencode-unlimited-keeper.service", proc.stdout
            )
            self.assertIn("warp-cli --accept-tos mode proxy", proc.stdout)
            self.assertIn("iptables -nL OUC_LEAKGUARD", proc.stdout)
            self.assertIn("ip6tables -nL OUC_LEAKGUARD", proc.stdout)

            proc = _run(
                ["sudoers", "--write", "--dry-run", "--user", "testuser"], env
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Would install narrowed sudoers rule", proc.stdout)
            self.assertFalse(paths.sudoers_file.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_manifest_helpers_and_verify_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            artifact = root / "artifact.bin"
            artifact.write_bytes(b"artifact bytes")
            backup = root / "artifact.bak"
            backup.write_bytes(b"backup bytes")
            extra = root / "extra-extract"
            extra.mkdir()
            (extra / "marker").write_text("x", encoding="utf-8")
            digest = hashlib.sha256(b"artifact bytes").hexdigest()

            proc = _run(["verify-file", "--path", str(artifact)], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), digest)

            proc = _run(
                ["verify-file", "--path", str(artifact), "--sha256", digest], env
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            proc = _run(
                ["verify-file", "--path", str(artifact), "--sha256", "0" * 64], env
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("SHA-256 mismatch", proc.stderr + proc.stdout)

            proc = _run(
                [
                    "manifest-add-file",
                    "--path",
                    str(artifact),
                    "--kind",
                    "custom-kind",
                ],
                env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            proc = _run(
                [
                    "manifest-update-meta",
                    "--mode",
                    "account",
                    "--openhop-version",
                    "abc123",
                ],
                env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            proc = _run(
                [
                    "manifest-record-backup",
                    "--original",
                    str(artifact),
                    "--backup",
                    str(backup),
                ],
                env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            proc = _run(["manifest-add-dir", "--path", str(extra)], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)

            manifest = json.loads(paths.manifest_file.read_text(encoding="utf-8"))
            self.assertEqual(manifest["mode"], "account")
            self.assertEqual(manifest["upstream"], {"openhop_version": "abc123"})
            self.assertEqual(manifest["extra_dirs"], [str(extra)])
            files = {e["path"]: e for e in manifest["files"]}
            self.assertEqual(files[str(artifact)]["kind"], "custom-kind")
            self.assertEqual(files[str(artifact)]["sha256"], digest)
            self.assertEqual(manifest["backups"][0]["original"], str(artifact))
            self.assertEqual(manifest["backups"][0]["backup"], str(backup))
            self.assertEqual(
                manifest["backups"][0]["sha256"], sha256_bytes(b"backup bytes")
            )

            proc = _run(["manifest-add-file", "--path", str(root / "missing")], env)
            self.assertEqual(proc.returncode, 1)
            self.assertIn("File not found", proc.stderr + proc.stdout)

            proc = _run(
                [
                    "manifest-record-backup",
                    "--original",
                    str(artifact),
                    "--backup",
                    str(root / "missing-bak"),
                ],
                env,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("Backup not found", proc.stderr + proc.stdout)

    def test_cmd_uninstall_cli_layer_with_mocks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)
            source = root / "source"
            write_release(source, version=__version__)
            from sethop.install import install_files

            install_files(source, paths)
            runner = MockRunner()
            priv = SafePrivilegedRunner(root)
            rc = cli.cmd_uninstall(
                paths,
                dry_run=False,
                yes=True,
                keep_config=False,
                purge=False,
                runner=runner,
                priv_runner=priv,
                env=env,
            )
            self.assertEqual(rc, 0)
            self.assertFalse(paths.dashboard_py.exists())
            self.assertFalse(paths.package_dir.exists())
            self.assertFalse(paths.share_dir.exists())
            self.assertFalse(paths.manifest_file.exists())

    def test_cli_usage_guard_web_and_hop_parser_and_dispatch(self) -> None:
        from unittest import mock

        from sethop.dashboard import app as dash_app
        from sethop.heal import VerifiedHopResult

        parser = cli.build_parser()
        # Parser checks for new subcommands & flags
        ns_usage = parser.parse_args(["usage", "--days", "7", "--json"])
        self.assertEqual(ns_usage.command, "usage")
        self.assertEqual(ns_usage.days, 7)
        self.assertTrue(ns_usage.json)

        ns_hop = parser.parse_args(["hop", "--no-resume", "--no-verify-opencode", "--json"])
        self.assertEqual(ns_hop.command, "hop")
        self.assertTrue(ns_hop.no_resume)
        self.assertTrue(ns_hop.no_verify_opencode)
        self.assertTrue(ns_hop.json)

        ns_guard = parser.parse_args(["guard", "start", "--foreground", "--json"])
        self.assertEqual(ns_guard.command, "guard")
        self.assertEqual(ns_guard.guard_action, "start")
        self.assertTrue(ns_guard.foreground)
        self.assertTrue(ns_guard.json)

        ns_web = parser.parse_args(["web", "status", "--json", "--bind", "127.0.0.1:9999", "--foreground"])
        self.assertEqual(ns_web.command, "web")
        self.assertEqual(ns_web.web_action, "status")
        self.assertEqual(ns_web.bind, "127.0.0.1:9999")
        self.assertTrue(ns_web.foreground)

        ns_dash = dash_app.parse_args(["--web", "127.0.0.1:9191", "--foreground", "--web-stop", "--web-status", "--json"])
        self.assertEqual(ns_dash.web, "127.0.0.1:9191")
        self.assertTrue(ns_dash.foreground)
        self.assertTrue(ns_dash.web_stop)
        self.assertTrue(ns_dash.web_status)
        self.assertTrue(ns_dash.json)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)

            # sethop usage --json & human output
            proc = _run(["usage", "--days", "7", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            usage_data = json.loads(proc.stdout)
            self.assertEqual(usage_data["days"], 7)
            self.assertIn("opencode", usage_data)
            self.assertIn("routing", usage_data)

            proc = _run(["usage", "--days", "7"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("sethop usage", proc.stdout)

            # sethop guard status / stop (when not running)
            proc = _run(["guard", "status", "--json"], env)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["running"])

            proc = _run(["guard", "stop", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["ok"])

            # sethop web status / url / stop (when not running)
            proc = _run(["web", "status", "--json"], env)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["running"])

            proc = _run(["web", "url"], env)
            self.assertEqual(proc.returncode, 1, proc.stderr)

            proc = _run(["web", "url", "--json"], env)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["running"])

            proc = _run(["web", "stop", "--json"], env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(json.loads(proc.stdout)["ok"])

            # sethop hop dispatch (mocked native hop)
            fake_ok = VerifiedHopResult(
                ok=True,
                attempts=1,
                duration_s=1.2,
                pre_ip="2001:db8::1",
                post_ip="2001:db8::2",
                colo="SJC",
                opencode_ok=True,
                resumed_sessions=1,
            )
            with mock.patch("sethop.router.run_native_hop", return_value=fake_ok):
                rc = cli.cmd_hop(paths, auto_resume=True, verify_opencode=True, as_json=True)
                self.assertEqual(rc, 0)

            fake_fail = VerifiedHopResult(
                ok=False,
                attempts=3,
                duration_s=4.5,
                pre_ip="2001:db8::1",
                post_ip="",
                error="proxy timeout",
            )
            with mock.patch("sethop.router.run_native_hop", return_value=fake_fail):
                rc = cli.cmd_hop(paths, auto_resume=False, verify_opencode=False, as_json=False)
                self.assertEqual(rc, 1)

            # sethop-dash --web-status and --web-stop via dashboard entry point
            dash_entry = str(ROOT / "dashboard" / "dashboard.py")
            proc_st = subprocess.run(
                [sys.executable, dash_entry, "--web-status", "--json"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc_st.returncode, 1, proc_st.stderr)
            self.assertFalse(json.loads(proc_st.stdout)["running"])

            proc_stop = subprocess.run(
                [sys.executable, dash_entry, "--web-stop", "--json"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc_stop.returncode, 0, proc_stop.stderr)
            self.assertTrue(json.loads(proc_stop.stdout)["ok"])

    def test_unified_sethop_cli_dash_watch_metrics_agent_and_bare_default(self) -> None:
        from unittest import mock

        # Bare `sethop` (no args) dispatches to dashboard TUI.
        with mock.patch("sethop.cli.cmd_dash", return_value=0) as m_dash:
            rc = cli.main([])
            self.assertEqual(rc, 0)
            m_dash.assert_called_once_with([])

        # Convenience subcommands delegate cleanly to dashboard args.
        with mock.patch("sethop.cli.cmd_dash", return_value=0) as m_dash:
            self.assertEqual(cli.main(["watch", "5", "--profile", "work"]), 0)
            m_dash.assert_called_once_with(["--watch", "5.0", "--profile", "work"])

        with mock.patch("sethop.cli.cmd_dash", return_value=0) as m_dash:
            self.assertEqual(cli.main(["metrics", "--bind", "127.0.0.1:9198", "--refresh", "3"]), 0)
            m_dash.assert_called_once_with(["--metrics", "127.0.0.1:9198", "--refresh", "3.0"])

        with mock.patch("sethop.cli.cmd_dash", return_value=0) as m_dash:
            self.assertEqual(cli.main(["agent", "--refresh", "4"]), 0)
            m_dash.assert_called_once_with(["--agent", "--refresh", "4.0"])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            env = _make_env(paths, root)

            # `sethop -h` lists all unified commands.
            proc_h = _run(["-h"], env)
            self.assertEqual(proc_h.returncode, 0, proc_h.stderr)
            for name in ("dash", "watch", "metrics", "agent", "web", "hop", "guard", "usage"):
                self.assertIn(name, proc_h.stdout)

            # Help for convenience subcommands.
            for subcmd in ("watch", "metrics", "agent", "dash"):
                proc = _run([subcmd, "--help"], env)
                self.assertEqual(proc.returncode, 0, f"{subcmd} --help failed: {proc.stderr}")

            # `sethop dash --json` returns schema-versioned JSON snapshot.
            proc_json = _run(["dash", "--json"], env)
            self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
            snap = json.loads(proc_json.stdout)
            self.assertEqual(snap["schema_version"], 1)

            # `sethop tui --once` alias renders plain snapshot cleanly.
            proc_tui = _run(["tui", "--once"], env)
            self.assertEqual(proc_tui.returncode, 0, proc_tui.stderr)
            self.assertIn("sethop", proc_tui.stdout)

            # `sethop-dash` alias entry point still works cleanly.
            dash_entry = str(ROOT / "dashboard" / "dashboard.py")
            proc_alias = subprocess.run(
                [sys.executable, dash_entry, "--once"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(proc_alias.returncode, 0, proc_alias.stderr)
            self.assertIn("sethop", proc_alias.stdout)


if __name__ == "__main__":
    unittest.main()
