from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.config import (  # noqa: E402
    DEFAULT_CONFIG,
    load_config,
    redact_mapping,
)
from sethop.toml_compat import TOMLDecodeError, loads, loads_subset  # noqa: E402
from tests.support import make_paths  # noqa: E402


class TomlSubsetTests(unittest.TestCase):
    def test_subset_parser_matches_stdlib_on_supported_config(self) -> None:
        sample = """
        # Comment line
        [ui]
        theme = "high-contrast" # inline comment
        color = false
        compact = true

        [collector]
        refresh_interval = 3.5
        proxy_port = 40_000

        [quota]
        reset_time_utc = '02:15'
        patterns = [
          "free usage limit",
          'quota\\s+exceeded',
        ]

        [profiles.work]
        ui.theme = "light"
        collector.refresh_interval = 5
        """
        subset_data = loads_subset(sample)
        stdlib_data = loads(sample)
        self.assertEqual(subset_data, stdlib_data)
        self.assertEqual(subset_data["collector"]["proxy_port"], 40000)
        self.assertEqual(subset_data["profiles"]["work"]["ui"]["theme"], "light")
        self.assertEqual(subset_data["quota"]["patterns"], ["free usage limit", r"quota\s+exceeded"])

    def test_subset_parser_rejects_unsupported_constructs_with_line_numbers(self) -> None:
        cases = [
            ('[ui]\ninline = { a = 1 }\n', 2, "inline tables"),
            ('[ui]\nmulti = """abc\ndef"""\n', 2, "multiline strings"),
            ('[[items]]\nname = "a"\n', 1, "arrays of tables"),
            ('[ui]\nhex = 0x10\n', 2, "integer base"),
            ('[ui]\ntheme = "dark"\ntheme = "light"\n', 3, "duplicate key"),
            ('[ui]\n[ui]\n', 2, "duplicate table"),
            ('[ui]\nts = 2026-01-01T00:00:00Z\n', 2, "datetime"),
            ('[ui]\nbad = inf\n', 2, "special float"),
        ]
        for text, expected_line, expected_substr in cases:
            with self.subTest(expected=expected_substr):
                with self.assertRaises(TOMLDecodeError) as ctx:
                    loads_subset(text)
                self.assertEqual(ctx.exception.lineno, expected_line)
                self.assertIn(expected_substr, str(ctx.exception).lower())


class ConfigTests(unittest.TestCase):
    def test_defaults_when_no_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            res = load_config(paths=paths, env={})
            self.assertTrue(res.ok)
            self.assertFalse(res.source_exists)
            self.assertEqual(res.warnings, [])
            self.assertEqual(res.errors, [])
            self.assertEqual(res.data["ui"]["theme"], DEFAULT_CONFIG["ui"]["theme"])
            self.assertTrue(res.data["heal"]["enabled"])
            self.assertTrue(res.data["router"]["native_hop"])
            self.assertTrue(res.data["router"]["verify_opencode"])
            self.assertTrue(res.data["router"]["auto_resume"])
            self.assertEqual(res.data["collector"]["proxy_port"], 40000)

    def test_precedence_cli_over_env_over_profile_over_file_over_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            paths.config_file.parent.mkdir(parents=True, exist_ok=True)
            paths.config_file.write_text(
                """
                [ui]
                theme = "light"

                [collector]
                refresh_interval = 4.0
                proxy_port = 41000

                [profiles.fast]
                ui.theme = "mono"
                collector.refresh_interval = 1.5
                """,
                encoding="utf-8",
            )
            env = {
                "SETHOP_PROFILE": "fast",
                "SETHOP_THEME": "high-contrast",
                "SETHOP_REFRESH_INTERVAL": "6.0",
            }
            res = load_config(
                paths=paths,
                env=env,
                cli_overrides={"collector": {"refresh_interval": 2.5}},
            )
            self.assertTrue(res.ok, res.errors)
            self.assertEqual(res.profile, "fast")
            self.assertEqual(res.data["collector"]["proxy_port"], 41000)  # file
            self.assertEqual(res.data["ui"]["theme"], "high-contrast")  # env > profile > file
            self.assertEqual(res.data["collector"]["refresh_interval"], 2.5)  # cli > env > profile

    def test_malformed_config_never_crashes_and_warns_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            paths.config_file.parent.mkdir(parents=True, exist_ok=True)
            paths.config_file.write_text("[ui\nbroken = true\n", encoding="utf-8")
            res = load_config(paths=paths, env={})
            self.assertFalse(res.ok)
            self.assertTrue(any(":1" in e or "line 1" in e for e in res.errors), res.errors)
            self.assertEqual(res.data["ui"]["theme"], "dark")

            paths.config_file.write_text(
                """
                [unknown_section]
                foo = 1

                [ui]
                theme = "neon"
                extra_flag = true

                [keys]
                hop = "d"
                doctor = "d"
                """,
                encoding="utf-8",
            )
            res2 = load_config(paths=paths, env={})
            self.assertFalse(res2.ok)
            self.assertTrue(any("unknown_section" in w for w in res2.warnings))
            self.assertTrue(any("extra_flag" in w for w in res2.warnings))
            self.assertTrue(any("theme" in e for e in res2.errors))
            self.assertTrue(any("collides" in e for e in res2.errors))
            self.assertEqual(res2.data["ui"]["theme"], "dark")

    def test_secret_redaction_in_effective_config(self) -> None:
        redacted = redact_mapping(
            {
                "api_key": "super-secret",
                "webhook_url": "https://discord.com/api/webhooks/123/secret-token?wait=true",
                "updates": {
                    "release_base_url": "https://user:pass@example.com/releases?token=abc",
                },
                "safe": "value",
            }
        )
        self.assertEqual(redacted["api_key"], "<redacted>")
        self.assertEqual(redacted["webhook_url"], "<redacted>")
        self.assertNotIn("pass", redacted["updates"]["release_base_url"])
        self.assertNotIn("abc", redacted["updates"]["release_base_url"])
        self.assertEqual(redacted["safe"], "value")

    def test_cli_config_show_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            cfg_file = root / "custom.toml"
            cfg_file.write_text(
                '[ui]\ntheme = "light"\n[profiles.alt]\ncollector.refresh_interval = 3\n',
                encoding="utf-8",
            )
            env = {
                "HOME": str(paths.home),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_STATE_HOME": str(root / "state"),
                "NO_COLOR": "1",
                "PYTHONPATH": str(ROOT),
                "SETHOP_ETC_DIR": str(paths.etc_dir),
            }
            p_val = subprocess.run(
                [sys.executable, "-m", "sethop", "config", "validate", "--config", str(cfg_file), "--json"],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p_val.returncode, 0, p_val.stderr)
            self.assertTrue(json.loads(p_val.stdout)["ok"])

            p_show = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "sethop",
                    "config",
                    "show",
                    "--effective",
                    "--config",
                    str(cfg_file),
                    "--profile",
                    "alt",
                    "--json",
                ],
                cwd=str(ROOT),
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
            )
            self.assertEqual(p_show.returncode, 0, p_show.stderr)
            payload = json.loads(p_show.stdout)
            self.assertEqual(payload["profile"], "alt")
            self.assertEqual(payload["config"]["ui"]["theme"], "light")
            self.assertEqual(payload["config"]["collector"]["refresh_interval"], 3)


if __name__ == "__main__":
    unittest.main()
