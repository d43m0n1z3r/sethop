from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.collector import Collector  # noqa: E402
from sethop.config import load_config  # noqa: E402
from sethop.dashboard import (  # noqa: E402
    ActivityEntry,
    CommandOutput,
    QuickAction,
    RenderState,
    THEME_NAMES,
    render_frame,
    render_once,
    set_color_enabled,
    set_theme,
)
from sethop.dashboard.agent import (  # noqa: E402
    AgentClient,
    CollectorAgentServer,
    agent_socket_path,
)
from sethop.dashboard.input import build_keymap, copy_to_clipboard, parse_sgr_mouse  # noqa: E402
from sethop.dashboard.widgets import strip_ansi, visible_len  # noqa: E402
from sethop.probes import ServiceInfo  # noqa: E402
from tests.support import make_paths  # noqa: E402


def _fake_state() -> RenderState:
    return RenderState(
        platform="linux",
        mode="unlimited",
        mode_detail="lane shim",
        proxy_port=40000,
        proxy_open=True,
        warp_status="connected",
        warp_detail="SIN · warp=on",
        warp_mode="proxy",
        warp_protocol="masque",
        egress_ip="203.0.113.10",
        egress_meta="SIN · warp=on",
        egress_latency_ms=22,
        connected_since=100.0,
        now_monotonic=175.0,
        now_clock_str="12:00:00",
        last_refresh_at=175.0,
        last_refresh_duration_ms=48,
        services=[
            ServiceInfo("guard", "guard", "active", "running"),
            ServiceInfo("keeper", "keeper", "active", "running"),
            ServiceInfo("warp-svc", "warp-svc", "active", "running"),
        ],
        rotation_count=5,
        guard_hops=5,
        guard_burnt_count=1,
        last_hop_ts="11:55:00",
        quota_hit_count=2,
        last_quota_hit="free usage limit",
        last_quota_ts="11:50:00",
        log_tail_lines=[
            "2026-12-28 11:49:00 normal startup",
            "2026-12-28 11:50:00 free usage limit reached",
            "2026-12-28 11:51:00 retry ok",
        ],
        activity=[
            ActivityEntry("11:50:00", "warn", "Quota hit detected"),
            ActivityEntry("11:55:00", "ok", "Hop completed"),
        ],
        last_command=CommandOutput("Doctor", "opencode-unlimited-doctor", 0, "all good", 1.2, "11:56:00"),
        quick_actions=[
            QuickAction("h", "Hop", "action_hop"),
            QuickAction("d", "Doctor", "action_doctor"),
            QuickAction("l", "Logs", "action_open_logs"),
        ],
        stats={
            "hops": {"total": 5, "succeeded": 4, "failed": 1, "success_rate_pct": 80.0, "duration_median_s": 3.5, "duration_p95_s": 6.0},
            "quota_hits": {"total": 2, "last_24h": 2, "trend": "steady", "per_hour_24h": [0] * 22 + [1, 1]},
            "burnt_blocks": {"current": 1, "peak": 1, "delta_24h": 1},
            "reset_countdown": {"formatted": "13h 05m 00s", "next_reset_utc": "2026-12-29T01:05:00+00:00"},
        },
        paths_summary=[("warp-cli", None)],
    )


class DashboardRenderTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_theme("dark")
        set_color_enabled(True)

    def test_render_modules_import_without_blessed(self) -> None:
        script = (
            "import sys; sys.modules['blessed'] = None; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "import sethop.dashboard.theme, sethop.dashboard.widgets, "
            "sethop.dashboard.input, sethop.dashboard.views, "
            "sethop.dashboard.render, sethop.dashboard.agent; "
            "print('ok')"
        )
        proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_fixed_dimension_render_and_themes_and_no_color(self) -> None:
        width, height = 84, 24
        for theme_name in THEME_NAMES:
            with self.subTest(theme=theme_name):
                set_theme(theme_name)
                set_color_enabled(True)
                lines = render_frame(_fake_state(), width, height)
                self.assertGreaterEqual(len(lines), 16)
                for ln in lines:
                    self.assertEqual(visible_len(ln), width, repr(strip_ansi(ln)))

        set_color_enabled(False)
        plain_once = render_once(_fake_state(), width=84)
        self.assertNotIn("\x1b[", plain_once)
        self.assertIn("203.0.113.10", plain_once)
        self.assertIn("● unlimited", plain_once)

        for view in ("logs", "analytics", "output", "help"):
            s = _fake_state()
            s.view = view
            s.logs_tab = "opencode"
            s.search_query = "quota"
            s.follow_tail = False
            lines = render_frame(s, 84, 24)
            joined = "\n".join(strip_ansi(ln) for ln in lines)
            if view == "logs":
                self.assertIn("follow:off", joined)
                self.assertIn("/quota", joined)
            elif view == "analytics":
                self.assertIn("Analytics & trends", joined)
                self.assertIn("13h 05m 00s", joined)
            elif view == "output":
                self.assertIn("all good", joined)
            elif view == "help":
                self.assertIn("Help & diagnostics", joined)

    def test_keymap_collision_clipboard_and_mouse(self) -> None:
        km, warns = build_keymap({"hop": "d", "doctor": "d"})
        self.assertTrue(any("collides" in w for w in warns))
        self.assertEqual(km["hop"], "d")
        self.assertEqual(km["doctor"], "d" if km["hop"] != "d" else km["doctor"])

        buf = io.StringIO()
        ok_clip, msg = copy_to_clipboard("203.0.113.10", env={"PATH": ""}, stream=buf)
        self.assertTrue(ok_clip)
        self.assertIn("OSC 52", msg)
        self.assertTrue(buf.getvalue().startswith("\x1b]52;c;"))

        ev = parse_sgr_mouse("<0;12;5M")
        self.assertIsNotNone(ev)
        self.assertEqual((ev.button, ev.col, ev.row, ev.pressed), (0, 12, 5, True))

    def test_missing_blessed_falls_back_to_once_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            env = {
                "HOME": str(root / "home"),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_STATE_HOME": str(root / "state"),
                "PATH": "",
                "NO_COLOR": "1",
                "SETHOP_ETC_DIR": str(root / "etc"),
            }
            script = (
                "import sys; sys.modules['blessed'] = None; "
                f"sys.path.insert(0, {str(ROOT)!r}); "
                "import dashboard.dashboard as d; "
                "raise SystemExit(d.main([]))"
            )
            proc = subprocess.run([sys.executable, "-c", script], cwd=str(ROOT), env=env, text=True, capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("falling back to --once", proc.stderr)
            self.assertIn("sethop", proc.stdout)

    def test_agent_ipc_auth_permissions_and_absent_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td), platform="linux")
            cfg = load_config(paths=paths, env={})
            client = AgentClient(paths, timeout=1.0)
            ok_absent, _, err_absent = client.fetch_snapshot()
            self.assertFalse(ok_absent)
            self.assertIn("not running", err_absent)

            with Collector(
                paths=paths,
                config=cfg,
                env={"PATH": ""},
                runner=lambda argv, timeout=4.0: (1, "", "unavailable", None),
                connector=lambda addr, timeout: (_ for _ in ()).throw(OSError("closed")),
                egress_fetcher=lambda proxy_url, via_proxy, timeout: ("", None),
            ) as collector:
                server = CollectorAgentServer(collector, paths, refresh_interval=60.0)
                server.start(background=True)
                try:
                    sock_file = agent_socket_path(paths)
                    if os.name != "nt" and sock_file.exists():
                        mode = stat.S_IMODE(sock_file.stat().st_mode)
                        self.assertEqual(mode, 0o600)

                    ok_snap, snap, err = client.fetch_snapshot()
                    self.assertTrue(ok_snap, err)
                    self.assertEqual(snap["schema_version"], 1)

                    # Tampered token must be rejected.
                    ep_file = paths.state_dir / "agent.json"
                    meta = json.loads(ep_file.read_text(encoding="utf-8"))
                    saved_token = meta["token"]
                    meta["token"] = "wrong-token"
                    ep_file.write_text(json.dumps(meta), encoding="utf-8")
                    ok_bad, _, err_bad = client.fetch_snapshot()
                    self.assertFalse(ok_bad)
                    self.assertIn("unauthorized", err_bad)

                    # Restore token for clean shutdown.
                    meta["token"] = saved_token
                    ep_file.write_text(json.dumps(meta), encoding="utf-8")
                finally:
                    server.stop()


if __name__ == "__main__":
    unittest.main()
