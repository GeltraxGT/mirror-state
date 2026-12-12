"""Slice C demo checks: files exist, self-contained, key ids present."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "index.html"
MIRROR_JS = ROOT / "web" / "mirror.js"
STYLE_CSS = ROOT / "web" / "style.css"


class TestDemoFiles(unittest.TestCase):
    def test_files_exist(self):
        for path in (INDEX, MIRROR_JS, STYLE_CSS):
            self.assertTrue(path.is_file(), f"missing {path.relative_to(ROOT)}")

    def test_no_external_references(self):
        # Zero external resources: no http:// or https:// anywhere in the
        # demo assets, and no protocol-relative or CDN-style references.
        for path in (INDEX, MIRROR_JS, STYLE_CSS):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("http://", text, f"external ref in {path.name}")
            self.assertNotIn("https://", text, f"external ref in {path.name}")
            self.assertNotRegex(
                text,
                r"""(?:src|href)\s*=\s*["']//""",
                f"protocol-relative ref in {path.name}",
            )
            self.assertNotIn("@import", text, f"css import in {path.name}")

    def test_local_assets_referenced(self):
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn("web/mirror.js", html)
        self.assertIn("web/style.css", html)


class TestDemoMarkup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.js = MIRROR_JS.read_text(encoding="utf-8")
        cls.css = STYLE_CSS.read_text(encoding="utf-8")

    def test_key_element_ids_present(self):
        for element_id in (
            "loading",
            "app",
            "lag-slider",
            "lag-value",
            "status-text",
            "conflict-area",
            "panel-client-a",
            "panel-server",
            "panel-client-b",
            "state-client-a",
            "state-server",
            "state-client-b",
            "op-log",
            "flight-lane",
            "flight-text",
        ):
            self.assertIn(f'id="{element_id}"', self.html, f"missing id {element_id}")

    def test_panels_labelled(self):
        for label in ("Client A", "Server", "Client B"):
            self.assertIn(label, self.html)

    def test_honest_label(self):
        self.assertIn("in-browser simulation", self.html.lower())

    def test_lag_slider_range(self):
        match = re.search(r'<input[^>]*id="lag-slider"[^>]*>', self.html)
        self.assertIsNotNone(match)
        tag = match.group(0)
        self.assertIn('type="range"', tag)
        self.assertIn('min="0"', tag)
        self.assertIn('max="2000"', tag)

    def test_loading_state_first(self):
        # Loading block present, app starts hidden and busy.
        self.assertIn("Loading", self.html)
        self.assertRegex(self.html, r'id="app"[^>]*hidden')
        self.assertIn('aria-busy="true"', self.html)

    def test_accessibility_hooks(self):
        self.assertIn('aria-live="polite"', self.html)  # status in words
        self.assertIn('for="lag-slider"', self.html)
        # Conflict resolve buttons are real <button>s built by the script.
        self.assertIn('data-resolve', self.js)
        self.assertIn("server-wins", self.js)
        self.assertIn("client-wins", self.js)
        self.assertIn('role", "alert"', self.js)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion", self.css)
        self.assertIn("prefers-reduced-motion", self.js)

    def test_protocol_concepts_in_script(self):
        # Optimistic apply, base-version conflict check, commuting increment.
        for token in (
            "baseVersion",
            "pending",
            "conflict",
            "increment",
            "forceApply",
            "optimistically",
        ):
            self.assertIn(token, self.js, f"missing {token} in mirror.js")


if __name__ == "__main__":
    unittest.main()
