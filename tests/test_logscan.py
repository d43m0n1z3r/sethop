from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.logscan import LogCursor, LogScanner, redact_log_summary  # noqa: E402


class LogScannerTests(unittest.TestCase):
    def test_seed_rescan_partial_line_and_restart_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            log_file = log_dir / "opencode.log"
            log_file.write_text(
                'timestamp=2026-12-28T10:00:00Z message="free usage limit reached"\n'
                'timestamp=2026-12-28T10:01:00Z message="normal log line"\n',
                encoding="utf-8",
            )

            scanner = LogScanner()
            res1 = scanner.scan(log_dir)
            self.assertTrue(res1.seeded)
            self.assertEqual(len(res1.events), 1)
            self.assertEqual(res1.total_hits, 1)

            # Second scan of identical bytes emits zero new events.
            res2 = scanner.scan(log_dir)
            self.assertEqual(res2.events, [])
            self.assertEqual(res2.total_hits, 1)

            # Partial line without newline is buffered until completed.
            with log_file.open("a", encoding="utf-8") as fh:
                fh.write('timestamp=2026-12-28T10:02:00Z cause="quota exceeded ')
            res3 = scanner.scan(log_dir)
            self.assertEqual(res3.events, [])
            self.assertEqual(res3.total_hits, 1)

            with log_file.open("a", encoding="utf-8") as fh:
                fh.write('for model"\n')
            res4 = scanner.scan(log_dir)
            self.assertEqual(len(res4.events), 1)
            self.assertEqual(res4.total_hits, 2)
            self.assertIn("quota exceeded for model", res4.last_quota_hit or "")

            # Persisted cursor restored into a fresh scanner emits zero duplicates.
            saved = scanner.cursor.to_dict()
            restarted = LogScanner(cursor=LogCursor.from_dict(saved))
            res5 = restarted.scan(log_dir)
            self.assertEqual(res5.events, [])
            self.assertEqual(res5.total_hits, 2)

    def test_rotation_and_truncation_preserve_cumulative_counts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td)
            log_file = log_dir / "opencode.log"
            log_file.write_text(
                'timestamp=2026-12-28T10:00:00Z message="quota hit 1"\n'
                'timestamp=2026-12-28T10:01:00Z message="quota hit 2"\n',
                encoding="utf-8",
            )
            scanner = LogScanner()
            res1 = scanner.scan(log_dir)
            self.assertEqual(res1.total_hits, 2)

            # Rotate to a new file (new inode).
            old_file = log_dir / "opencode.log.old"
            os.replace(log_file, old_file)
            log_file.write_text(
                'timestamp=2026-12-28T10:05:00Z message="free usage limit after rotate"\n',
                encoding="utf-8",
            )
            res2 = scanner.scan(log_dir)
            self.assertTrue(res2.rotated)
            self.assertEqual(len(res2.events), 1)
            self.assertEqual(res2.total_hits, 3)

            # Truncate in place and write a new line.
            log_file.write_text(
                'timestamp=2026-12-28T10:06:00Z message="quota reached after truncate"\n',
                encoding="utf-8",
            )
            # Force shorter size than offset by overwriting with a shorter line.
            log_file.write_text('quota hit\n', encoding="utf-8")
            res3 = scanner.scan(log_dir)
            self.assertTrue(res3.truncated)
            self.assertEqual(len(res3.events), 1)
            self.assertEqual(res3.total_hits, 4)

    def test_redact_log_summary_strips_tokens_and_query_strings(self) -> None:
        raw = (
            "GET https://discord.com/api/webhooks/12345/secret-xyz?token=abc "
            "Authorization: secretvalue api_key=mykey123"
        )
        scrubbed = redact_log_summary(raw)
        self.assertNotIn("secret-xyz", scrubbed)
        self.assertNotIn("token=abc", scrubbed)
        self.assertNotIn("secretvalue", scrubbed)
        self.assertNotIn("mykey123", scrubbed)


if __name__ == "__main__":
    unittest.main()
