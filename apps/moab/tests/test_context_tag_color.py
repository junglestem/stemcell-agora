"""The selected integration tag uses the Amber gold, not the warning pair (#271, #284)."""
import re
from pathlib import Path

from django.test import SimpleTestCase

from apps.core.logo_color import MIN_RATIO, _css_rgb, _srgb_oklch, contrast

ROOT = Path(__file__).resolve().parents[3]
MOAB = ROOT / "apps/moab/static/shell/shell.css"
BASE = ROOT / "apps/core/static/core/base.css"
SHELL = ROOT / "apps/core/static/core/shell.css"


def _rules(css):
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(selector.strip(), body) for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)]


def _decl(body, name):
    for part in body.split(";"):
        key, _, value = part.partition(":")
        if key.strip() == name:
            return value.strip()
    raise AssertionError(f"{name} is not set")


def _rendered(css):
    """Lightness, chroma, and hue of the sRGB color an oklch() token paints."""
    return _srgb_oklch(*_css_rgb(css))


def _near_hue(hue, target, window=8):
    return abs((hue - target + 180) % 360 - 180) <= window


class IntegrationTagGoldTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.moab = _rules(MOAB.read_text())
        cls.base = _rules(BASE.read_text())
        cls.shell = SHELL.read_text()

    def _rule(self, selector):
        matches = [body for found, body in self.moab if found == selector]
        self.assertEqual(len(matches), 1, selector)
        return matches[0]

    def test_the_app_tag_copies_the_editorial_gold_and_leaves_warning_tokens(self):
        light = self._rule('.ctx-tile[data-cat="app"]')
        dark = self._rule(':root[data-theme="dark"] .ctx-tile[data-cat="app"]')
        editorial = dict(self.base)
        light_gold = editorial[':root[data-palette="editorial"]']
        self.assertEqual(_decl(light, "--ctx-app-ink"), _decl(light_gold, "--accent"))
        self.assertEqual(_decl(light, "--ctx-app-fill"), _decl(light_gold, "--sel-bg"))
        self.assertEqual(_decl(light, "--ctx-ink"), "var(--ctx-app-ink)")
        self.assertEqual(_decl(light, "--ctx-fill"), "var(--ctx-app-fill)")
        for body in (light, dark):
            self.assertNotIn("--warn", body)
            self.assertNotIn("--warning-surface", body)
        self.assertIn("--warn: oklch(87% .11 85);", BASE.read_text())
        self.assertIn("--warning-surface: oklch(30% .055 85);", BASE.read_text())
        self.assertIn("--warn: #944a00;", self.shell)
        self.assertIn("--warning-surface: #fff0e0;", self.shell)
        self.assertIn(
            ':root[data-palette="kind"] .ctx-tile[data-cat="app"] { --ctx-fill: color-mix(in srgb, var(--s1) 16%, var(--panel)); --ctx-ink: var(--s1); }',
            self.shell,
        )
        suite = self._rule('.ctx-tile[data-cat="suite"]')
        doc = self._rule('.ctx-tile[data-cat="doc"]')
        self.assertEqual(_decl(suite, "--ctx-ink"), "var(--ok)")
        self.assertEqual(_decl(suite, "--ctx-fill"), "var(--success-surface)")
        self.assertEqual(_decl(doc, "--ctx-ink"), "var(--blue-ink)")
        self.assertEqual(_decl(doc, "--ctx-fill"), "var(--sel-bg)")

    def test_app_tag_fill_renders_gold_in_both_themes(self):
        # Token equality with the editorial dark selection is what let the mustard fill ship (#272).
        light = self._rule('.ctx-tile[data-cat="app"]')
        dark = self._rule(':root[data-theme="dark"] .ctx-tile[data-cat="app"]')
        light_l, light_c, light_h = _rendered(_decl(light, "--ctx-app-fill"))
        dark_l, dark_c, dark_h = _rendered(_decl(dark, "--ctx-app-fill"))
        self.assertTrue(_near_hue(light_h, 95))
        self.assertGreaterEqual(light_l, 0.90)
        self.assertLess(light_c, 0.08)
        self.assertTrue(_near_hue(dark_h, 95))
        self.assertGreaterEqual(dark_l, 0.77)
        self.assertLessEqual(dark_l, 0.85)
        self.assertGreaterEqual(dark_c, 0.12)
        ink_l, ink_c, ink_h = _rendered(_decl(dark, "--ctx-app-ink"))
        self.assertTrue(_near_hue(ink_h, 95))
        self.assertLessEqual(ink_l, 0.50)
        self.assertGreaterEqual(ink_c, 0.06)

    def test_gold_ink_clears_its_fill_in_both_themes(self):
        light = self._rule('.ctx-tile[data-cat="app"]')
        dark = self._rule(':root[data-theme="dark"] .ctx-tile[data-cat="app"]')
        for body in (light, dark):
            ratio = contrast(_css_rgb(_decl(body, "--ctx-app-ink")), _css_rgb(_decl(body, "--ctx-app-fill")))
            self.assertGreaterEqual(ratio, MIN_RATIO)
