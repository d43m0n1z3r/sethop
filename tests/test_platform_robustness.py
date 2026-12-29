from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop.platform_checks import (  # noqa: E402
    is_windows_store_python_stub,
    linux_routing_prereq_message,
    resolve_apt_repo,
)

INSTALLERS = ROOT / "installers"


class PlatformRobustnessTests(unittest.TestCase):
    def test_os_release_deb822_and_legacy_and_unsupported_derivatives(self) -> None:
        # Debian 12 -> deb822 .sources
        deb12 = 'ID=debian\nVERSION_CODENAME=bookworm\n'
        plan = resolve_apt_repo(deb12)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.codename, "bookworm")
        self.assertEqual(plan.repo_format, "deb822")
        self.assertTrue(plan.target_file.endswith(".sources"))
        self.assertTrue(plan.stale_file.endswith(".list"))
        self.assertIn("Suites: bookworm", plan.content)

        # Linux Mint derivative with UBUNTU_CODENAME=noble -> deb822 noble
        mint = 'ID=linuxmint\nID_LIKE="ubuntu debian"\nVERSION_CODENAME=xia\nUBUNTU_CODENAME=noble\n'
        plan_mint = resolve_apt_repo(mint)
        self.assertTrue(plan_mint.ok)
        self.assertEqual(plan_mint.codename, "noble")
        self.assertEqual(plan_mint.repo_format, "deb822")

        # Debian 11 -> legacy .list
        deb11 = 'ID=debian\nVERSION_CODENAME=bullseye\n'
        plan_deb11 = resolve_apt_repo(deb11)
        self.assertTrue(plan_deb11.ok)
        self.assertEqual(plan_deb11.repo_format, "legacy")
        self.assertTrue(plan_deb11.target_file.endswith(".list"))

        # Unsupported derivative fails explicitly rather than defaulting to bookworm.
        unknown = 'ID=myos\nID_LIKE=debian\nVERSION_CODENAME=futuristic\n'
        plan_unk = resolve_apt_repo(unknown)
        self.assertFalse(plan_unk.ok)
        self.assertNotEqual(plan_unk.codename, "bookworm")
        self.assertIn("Unsupported", plan_unk.error)

    def test_windows_store_python_stub_detection(self) -> None:
        self.assertTrue(
            is_windows_store_python_stub(
                r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\python.exe"
            )
        )
        self.assertTrue(
            is_windows_store_python_stub(
                r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\python3.exe"
            )
        )
        self.assertFalse(
            is_windows_store_python_stub(
                r"C:\Users\alice\AppData\Local\Programs\Python\Python312\python.exe"
            )
        )

    def test_linux_routing_prereq_messages(self) -> None:
        ok, _ = linux_routing_prereq_message(True, True)
        self.assertTrue(ok)
        ok_wsl, msg_wsl = linux_routing_prereq_message(False, False, is_wsl=True)
        self.assertFalse(ok_wsl)
        self.assertIn("wsl.conf", msg_wsl)
        self.assertIn("modprobe tun", msg_wsl)
        ok_ns, msg_ns = linux_routing_prereq_message(False, True, is_wsl=False)
        self.assertFalse(ok_ns)
        self.assertIn("--account", msg_ns)

    def test_installer_scripts_include_phase4_hardening(self) -> None:
        sh = (INSTALLERS / "install.sh").read_text(encoding="utf-8")
        self.assertIn("cloudflare-client.sources", sh)
        self.assertIn("UBUNTU_CODENAME", sh)
        self.assertIn("launchctl bootstrap", sh)
        self.assertIn("launchctl bootout", sh)
        self.assertIn("com.apple.quarantine", sh)
        self.assertIn("install.log", sh)
        self.assertIn("trap ", sh)
        self.assertIn("wsl.conf", sh)

        ps = (INSTALLERS / "install.ps1").read_text(encoding="utf-8")
        self.assertIn("Test-WindowsStorePythonStub", ps)
        self.assertIn("winget install", ps)
        self.assertIn("HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\sethop", ps)
        # Ensure -Account / -NoWarp path never touches HKLM or msiexec.
        acc_block = ps.split("# ---------------------------------------------------------------- 2: WARP")[0]
        self.assertNotIn("msiexec", acc_block)
        self.assertNotIn("HKLM:", acc_block)

        un_ps = (INSTALLERS / "uninstall.ps1").read_text(encoding="utf-8")
        self.assertIn("HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\sethop", un_ps)

        # Syntax check install.sh
        proc = subprocess.run([shutil.which("bash") or "bash", "-n", str(INSTALLERS / "install.sh")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_windows_cmd_launcher_skips_windowsapps_stub(self) -> None:
        from sethop.install import _windows_cmd_launcher

        cmd = _windows_cmd_launcher("-m sethop")
        self.assertLess(cmd.index("where py"), cmd.index("where python"))
        self.assertIn("WindowsApps", cmd)
        self.assertIn("winget install", cmd)


if __name__ == "__main__":
    unittest.main()
