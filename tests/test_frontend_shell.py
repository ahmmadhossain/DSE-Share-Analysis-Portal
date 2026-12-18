"""The Streamlit shell: every page is reachable from the grouped navigation, and the Bengali labels are complete."""

import re
import sys
import unittest
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[1] / "frontend"


class NavigationTests(unittest.TestCase):
    def test_every_page_is_in_the_navigation(self):
        listed = set(re.findall(r'page\("([^"]+\.py)"', (FRONTEND / "app.py").read_text(encoding="utf-8")))
        on_disk = {p.name for p in (FRONTEND / "pages").glob("*.py")}
        self.assertEqual(on_disk, listed)

    def test_pages_leave_page_config_to_the_shell(self):
        # A page's own set_page_config would replace the brand's tab title and favicon
        for p in (FRONTEND / "pages").glob("*.py"):
            self.assertNotIn("set_page_config", p.read_text(encoding="utf-8"), p.name)

    def test_brand_assets_exist(self):
        for name in ("logo.svg", "logo-dark.svg", "icon.svg", "favicon.png"):
            self.assertTrue((FRONTEND / "static" / name).is_file(), name)


class LanguageTests(unittest.TestCase):
    def test_every_label_has_english_and_bengali(self):
        sys.path.insert(0, str(FRONTEND))
        try:
            from i18n import STRINGS
        except ImportError:  # streamlit is not installed in the backend test environment
            self.skipTest("streamlit not installed")
        finally:
            sys.path.remove(str(FRONTEND))
        for key, entry in STRINGS.items():
            self.assertIn("en", entry, key)  # may be empty: a note shown only in Bengali
            self.assertTrue(entry.get("bn"), key)

    def test_navigation_keys_are_translated(self):
        keys = set(re.findall(r'"((?:nav|page)\.[a-z0-9_]+)"', (FRONTEND / "app.py").read_text(encoding="utf-8")))
        src = (FRONTEND / "i18n.py").read_text(encoding="utf-8")
        for key in keys:
            self.assertIn(f'"{key}"', src, key)


if __name__ == "__main__":
    unittest.main()
