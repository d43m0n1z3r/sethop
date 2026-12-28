from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import sethop  # noqa: E402

INSTALLERS = ROOT / "installers"


class InstallerStaticTests(unittest.TestCase):
    def test_posix_scripts_parse(self) -> None:
        bash = shutil.which("bash")
        self.assertIsNotNone(bash)
        scripts = sorted(INSTALLERS.glob("*.sh"))
        self.assertEqual(
            [p.name for p in scripts],
            ["install.sh", "toggle.sh", "uninstall.sh"],
        )
        for script in scripts:
            with self.subTest(script=script.name):
                proc = subprocess.run(
                    [bash, "-n", str(script)],  # type: ignore[list-item]
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_powershell_scripts_parse_when_pwsh_available(self) -> None:
        pwsh = shutil.which("pwsh")
        if not pwsh:
            self.skipTest("pwsh not installed")
        scripts = sorted(INSTALLERS.glob("*.ps1"))
        self.assertEqual(
            [p.name for p in scripts],
            ["install.ps1", "toggle.ps1", "uninstall.ps1"],
        )
        for script in scripts:
            with self.subTest(script=script.name):
                command = (
                    "$errors = $null; "
                    f"[System.Management.Automation.Language.Parser]::ParseFile("
                    f"'{script}', [ref]$null, [ref]$errors) | Out-Null; "
                    "if ($errors -and $errors.Count -gt 0) { "
                    "$errors | ForEach-Object { Write-Error $_.Message }; exit 1 }"
                )
                proc = subprocess.run(
                    [pwsh, "-NoLogo", "-NoProfile", "-Command", command],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_wrappers_delegate_to_shared_python_core(self) -> None:
        for name in ("toggle.sh", "uninstall.sh"):
            text = (INSTALLERS / name).read_text(encoding="utf-8")
            self.assertIn("-m sethop", text, name)
        for name in ("toggle.ps1", "uninstall.ps1"):
            text = (INSTALLERS / name).read_text(encoding="utf-8")
            self.assertIn('"-m", "sethop"', text, name)
            self.assertIn('@("-3")', text, name)

    def test_no_wildcard_sudoers_in_installers_or_scripts(self) -> None:
        files = list(INSTALLERS.glob("*"))
        files += sorted((ROOT / "sethop").glob("*.py"))
        files += sorted((ROOT / "scripts").glob("*.py"))
        for path in files:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                self.assertNotIn("warp-cli *", text)
                self.assertNotRegex(text, r"NOPASSWD:\s*/[^\n]*\*")
        # installers never write sudoers directly; the shared core does.
        install_sh = (INSTALLERS / "install.sh").read_text(encoding="utf-8")
        install_ps1 = (INSTALLERS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("sudoers --write", install_sh)
        self.assertNotIn("/etc/sudoers.d", install_ps1)
        self.assertNotIn("warp-cli *", install_ps1)

    def test_openhop_pins_match_installers(self) -> None:
        sh = (INSTALLERS / "install.sh").read_text(encoding="utf-8")
        ps = (INSTALLERS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn(sethop.OPENHOP_ZIP_URL, sh)
        self.assertIn(sethop.OPENHOP_ZIP_SHA256, sh)
        self.assertIn(sethop.OPENHOP_VERSION, sh)
        # The Windows installer gets openhop.exe version+hash from release.json
        # (generated from the package constants) and pins the download URL.
        self.assertIn(sethop.OPENHOP_EXE_URL, ps)
        self.assertIn("windows_exe.sha256", ps)
        self.assertNotIn(sethop.OPENHOP_EXE_SHA256, ps)

    def test_integrity_overrides_are_explicit_and_documented_in_help(self) -> None:
        sh_help = subprocess.run(
            [shutil.which("bash") or "bash", str(INSTALLERS / "install.sh"), "--help"],
            capture_output=True,
            text=True,
            env={**os.environ, "NO_COLOR": "1"},
            timeout=30,
        )
        self.assertEqual(sh_help.returncode, 0, sh_help.stderr)
        self.assertIn("--openhop-sha256", sh_help.stdout)
        self.assertIn("--allow-unverified-openhop", sh_help.stdout)
        self.assertIn("--skip-dashboard", sh_help.stdout)

        ps = (INSTALLERS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("$OpenhopSha256", ps)
        self.assertIn("$AllowUnverifiedOpenhop", ps)
        self.assertIn("$SkipDashboard", ps)

    def test_install_sh_rejects_invalid_override_before_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = {**os.environ, "HOME": td, "NO_COLOR": "1"}
            proc = subprocess.run(
                [
                    shutil.which("bash") or "bash",
                    str(INSTALLERS / "install.sh"),
                    "--openhop-sha256",
                    "not-a-hash",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("64-character hex SHA-256", proc.stdout + proc.stderr)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_tests_do_not_reference_live_state_paths(self) -> None:
        forbidden = [
            re.compile("/home/" + "daemonizer"),
            re.compile(r"/etc/sudoers\.d"),
            re.compile(r"Path\.home\(\)"),
        ]
        for path in sorted((ROOT / "tests").glob("*.py")):
            if path.name == Path(__file__).name:
                continue
            text = path.read_text(encoding="utf-8")
            for pattern in forbidden:
                with self.subTest(path=path.name, pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))


if __name__ == "__main__":
    unittest.main()
