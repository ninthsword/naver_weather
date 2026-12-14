"""Regression checks for third-party dependency compatibility."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from textwrap import dedent

REPOSITORY = Path(__file__).resolve().parents[1]
MANIFEST = REPOSITORY / "custom_components" / "naver_weather_custom" / "manifest.json"
COMPATIBILITY = (
    REPOSITORY / "custom_components" / "naver_weather_custom" / "bs4_compat.py"
)


class DependencyCompatibilityTest(unittest.TestCase):
    """Keep the parser compatible with the Home Assistant runtime."""

    def test_manifest_allows_compatible_beautifulsoup_releases(self):
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("beautifulsoup4>=4.12.3,<5", manifest["requirements"])

    def _run_real_package(self, script):
        version_check = r"""
            from importlib.metadata import version

            installed = version("beautifulsoup4")
            try:
                from packaging.specifiers import SpecifierSet
            except ModuleNotFoundError:
                import re

                match = re.match(r"\d+(?:\.\d+)*", installed)
                assert match, installed
                release = tuple(map(int, match.group().split(".")))
                assert (4, 12, 3) <= release < (5,), installed
            else:
                assert installed in SpecifierSet(">=4.12.3,<5"), installed
        """
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", dedent(version_check) + dedent(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_real_package_normal_path_exposes_tag_for_css_selection(self):
        script = f"""
            import importlib.util
            import bs4
            from bs4 import BeautifulSoup
            from bs4.element import Tag
            spec = importlib.util.spec_from_file_location("compat", {str(COMPATIBILITY)!r})
            compat = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(compat)
            assert bs4.Tag is Tag
            soup = BeautifulSoup("<div><span>ok</span></div>", "html.parser")
            assert soup.select_one("div > span").text == "ok"
        """
        self._run_real_package(script)

    def test_real_package_missing_tag_is_repaired_for_css_selection(self):
        script = f"""
            import importlib.util
            import bs4
            from bs4 import BeautifulSoup
            from bs4.element import Tag
            del bs4.Tag
            assert not hasattr(bs4, "Tag")
            spec = importlib.util.spec_from_file_location("compat", {str(COMPATIBILITY)!r})
            compat = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(compat)
            assert bs4.Tag is Tag
            soup = BeautifulSoup("<div><span>ok</span></div>", "html.parser")
            assert soup.select_one("div > span").text == "ok"
        """
        self._run_real_package(script)


if __name__ == "__main__":
    unittest.main()
