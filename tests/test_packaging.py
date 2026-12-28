from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sethop import __version__  # noqa: E402
from sethop.install import install_files, is_package_owned, update, verify_install  # noqa: E402
from sethop.toml_compat import load_file  # noqa: E402
from sethop.util import parse_version  # noqa: E402
from tests.support import make_paths, release_url_map, url_fetcher, write_release  # noqa: E402


class PackagingTests(unittest.TestCase):
    def test_pyproject_matches_version_and_entry_points(self) -> None:
        pyproject = load_file(ROOT / "pyproject.toml")
        self.assertEqual(pyproject["project"]["version"], __version__)
        scripts = pyproject["project"]["scripts"]
        self.assertEqual(scripts["sethop"], "sethop.cli:main")
        self.assertEqual(scripts["sethop-dash"], "sethop.dashboard.app:main")

    def test_packaging_templates_workflow_and_changelog_exist(self) -> None:
        required = [
            ROOT / ".github" / "workflows" / "release.yml",
            ROOT / "packaging" / "homebrew" / "sethop.rb",
            ROOT / "packaging" / "scoop" / "sethop.json",
            ROOT / "packaging" / "winget" / "sethop.yaml",
            ROOT / "packaging" / "aur" / "PKGBUILD",
            ROOT / "CHANGELOG.md",
        ]
        for path in required:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                self.assertTrue(path.is_file())
                text = path.read_text(encoding="utf-8")
                if path.name != "release.yml":
                    self.assertIn(__version__, text)

    def test_package_owned_mode_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            paths = make_paths(root)
            source = root / "src"
            write_release(source, version=__version__)
            install_files(source, paths)

            # Running from inside share_dir -> installer-owned.
            inside_file = paths.package_dir / "__init__.py"
            self.assertFalse(is_package_owned(paths, package_file=inside_file))

            # Running from outside share_dir (e.g. Homebrew/pipx site-packages) -> package-owned.
            outside_pkg = root / "site-packages" / "sethop" / "__init__.py"
            outside_pkg.parent.mkdir(parents=True, exist_ok=True)
            outside_pkg.write_text(f'__version__ = "{__version__}"\n', encoding="utf-8")
            self.assertTrue(is_package_owned(paths, package_file=outside_pkg))

            # verify_install skips manifest package entries when package-owned.
            inside_file.write_bytes(b"modified inside share\n")
            ok_inst, issues_inst = verify_install(paths, package_file=inside_file)
            self.assertFalse(ok_inst)
            self.assertTrue(any("__init__.py" in i for i in issues_inst))

            ok_pkg, issues_pkg = verify_install(paths, package_file=outside_pkg)
            self.assertTrue(ok_pkg, issues_pkg)

            # update refuses self-replacement when package-owned.
            maj, mn, pt = parse_version(__version__)
            newer_ver = f"{maj}.{mn + 1}.{pt}"
            src2 = root / "v2"
            _, _, rel2_bytes = write_release(src2, version=newer_ver)
            base = "https://example.invalid/releases"
            mapping = release_url_map(base, src2, rel2_bytes)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = update(
                    paths,
                    base_url=base,
                    fetcher=url_fetcher(mapping),
                    package_file=outside_pkg,
                )
            self.assertEqual(rc, 1)
            self.assertIn("package manager", out.getvalue())

    def test_docs_no_stale_launchctl_load(self) -> None:
        doc = (ROOT / "docs" / "DOCUMENTATION.md").read_text(encoding="utf-8")
        self.assertNotIn("launchctl load ", doc)
        self.assertNotIn("launchctl unload ", doc)
        self.assertIn("launchctl bootstrap", doc)
        self.assertIn("launchctl bootout", doc)


if __name__ == "__main__":
    unittest.main()
