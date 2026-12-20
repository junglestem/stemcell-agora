"""The platform theme registry, and the token packs the main UI and Analytics both consume."""
import re
from pathlib import Path

from django.test import SimpleTestCase

from apps.core import themes
from apps.core.logo_color import MIN_RATIO, contrast, derive, theme_css

ROOT = Path(__file__).resolve().parents[2]
PACKS = ("junglestem", "signal", "elevation", "kind")
SEMANTIC = (
    "--ok:", "--danger:", "--warn:", "--success-surface:", "--danger-surface:",
    "--warning-surface:", "--info-text:", "--info-surface:",
)


def _rules(css):
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(selector.strip(), body) for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)]


def _body(css, palette, *, dark):
    bodies = []
    for selector, body in _rules(css):
        if f'[data-palette="{palette}"]' not in selector:
            continue
        # The light companion names the dark attribute inside :not(), so it stays a light rule.
        is_dark = '[data-theme="dark"]' in selector and ':not([data-theme="dark"])' not in selector
        if is_dark == dark:
            bodies.append(body)
    return "\n".join(bodies)


def _tokens(body):
    found = {}
    for part in body.split(";"):
        if ":" not in part:
            continue
        name, value = part.split(":", 1)
        key = name.strip()
        if key.startswith("--"):
            found[key[2:]] = value.strip()
    return found


def _rgb(value):
    text = value.lstrip("#")
    return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))


class ThemeRegistryTests(SimpleTestCase):
    def test_the_jungleSTEM_tenant_is_offered_the_full_set(self):
        self.assertEqual(themes.offer_ids("junglestem", logo_available=True), themes.FULL)
        without_logo = themes.offer_ids("junglestem", logo_available=False)
        self.assertEqual(without_logo, ("junglestem", "signal", "elevation", "kind"))
        self.assertIn(themes.FALLBACK, without_logo)

    def test_another_tenant_is_offered_the_curated_subset(self):
        self.assertEqual(themes.offer_ids("acme", logo_available=False), ("junglestem", "elevation"))
        self.assertEqual(themes.offer_ids("acme", logo_available=True), ("junglestem", "logo", "elevation"))
        self.assertNotIn("signal", themes.offer_ids("globex", logo_available=True))
        self.assertNotIn("kind", themes.offer_ids("globex", logo_available=True))

    def test_an_unavailable_choice_resolves_to_jungleSTEM(self):
        self.assertEqual(themes.resolve("elevation", slug="acme", logo_available=False), "elevation")
        self.assertEqual(themes.resolve("signal", slug="acme", logo_available=True), "junglestem")
        self.assertEqual(themes.resolve("logo", slug="acme", logo_available=False), "junglestem")
        self.assertEqual(themes.resolve("logo", slug="acme", logo_available=True), "logo")
        self.assertEqual(themes.resolve("showcase", slug="junglestem", logo_available=True), "junglestem")
        self.assertEqual(themes.resolve("", slug="acme", logo_available=False), "junglestem")

    def test_the_logo_choice_is_a_palette_of_jungleSTEM(self):
        self.assertEqual(themes.present("logo"), ("junglestem", True))
        self.assertEqual(themes.present("elevation"), ("elevation", False))
        self.assertEqual(themes.present("junglestem"), ("junglestem", False))


class ThemePackTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.base = (ROOT / "apps/core/static/core/base.css").read_text()
        cls.shell = (ROOT / "apps/core/static/core/shell.css").read_text()
        cls.moab = (ROOT / "apps/moab/static/shell/shell.css").read_text()
        cls.aliases = (ROOT / "apps/moab/static/shell/display-themes.css").read_text()
        cls.mode = (ROOT / "apps/core/static/core/theme.js").read_text()

    def test_every_shipped_pack_has_a_light_set_and_a_dark_set(self):
        for palette in PACKS:
            light = _body(self.base, palette, dark=False)
            dark = _body(self.base, palette, dark=True)
            self.assertIn("--bg:", light, palette)
            self.assertIn("--accent:", light, palette)
            self.assertIn("--bg:", dark, palette)
            self.assertIn("--accent:", dark, palette)
            for token in SEMANTIC:
                self.assertNotIn(token, light, palette)
                self.assertNotIn(token, dark, palette)
        for palette in ("signal", "elevation", "kind"):
            self.assertIn(f':root[data-palette="{palette}"]:not([data-theme="dark"]) .app-signed-in', self.base)
            self.assertIn(f':root[data-theme="dark"][data-palette="{palette}"] .app-signed-in', self.base)
        self.assertNotIn('[data-palette="logo"]', self.base)

    def test_kind_uses_one_category_scale_for_chips_series_and_blocks(self):
        for dark in (False, True):
            tokens = _tokens(_body(self.base, "kind", dark=dark))
            for index in range(8):
                self.assertIn(f"s{index}", tokens)
        self.assertIn(':root[data-palette="kind"] .ctx-tile[data-cat="suite"]', self.shell)
        self.assertIn("--ctx-ink: var(--s0)", self.shell)
        self.assertIn("--ctx-ink: var(--s1)", self.shell)
        self.assertIn("--ctx-ink: var(--s2)", self.shell)
        self.assertIn(".moab-c0 { --c:var(--s0); }", self.moab)
        self.assertIn(".moab-swatch { display:inline-block; width:.75rem; height:.75rem; border-radius:3px; background:var(--c); flex:none; }", self.moab)

    def test_analytics_aliases_the_same_tokens_and_does_not_pick_a_theme(self):
        self.assertIn("--dt-accent:var(--accent)", self.aliases)
        self.assertIn("--dt-ok:var(--ok)", self.aliases)
        self.assertIn("--dt-warn:var(--warn)", self.aliases)
        self.assertIn("--dt-bad:var(--danger)", self.aliases)
        self.assertNotIn("data-palette", self.aliases)

    def test_the_mode_script_does_not_choose_a_palette(self):
        self.assertNotIn("dataset.palette", self.mode)
        self.assertNotIn("setPalette", self.mode)
        self.assertNotIn("agora-palette", self.mode)
        self.assertIn('"system"', self.mode)
        self.assertIn('"light"', self.mode)
        self.assertIn('"dark"', self.mode)
        self.assertIn("data-theme", self.mode)

    def test_pack_text_and_accent_clear_their_surfaces(self):
        for palette in PACKS:
            for dark in (False, True):
                tokens = _tokens(_body(self.base, palette, dark=dark))
                bg = _rgb(tokens["bg"])
                self.assertGreaterEqual(contrast(_rgb(tokens["text"]), bg), MIN_RATIO, f"{palette} text")
                self.assertGreaterEqual(contrast(_rgb(tokens["accent"]), bg), MIN_RATIO, f"{palette} accent")
                if "accent-fill" in tokens and "on-accent" in tokens and tokens["on-accent"].startswith("#"):
                    self.assertGreaterEqual(
                        contrast(_rgb(tokens["on-accent"]), _rgb(tokens["accent-fill"])), MIN_RATIO, f"{palette} fill",
                    )
        for dark in (False, True):
            tokens = _tokens(_body(self.base, "kind", dark=dark))
            for name in ("s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7"):
                ink = _rgb(tokens[name])
                self.assertGreaterEqual(contrast(ink, _rgb(tokens["panel"])), MIN_RATIO, name)
                self.assertGreaterEqual(contrast(ink, _rgb(tokens["bg"])), MIN_RATIO, name)

    def test_the_logo_overlay_is_light_and_dark_accents_on_jungleSTEM(self):
        generated = theme_css(derive("#226622")["light"], derive("#226622")["dark"])
        self.assertIn(':root[data-palette="junglestem"][data-logo-palette="1"]', generated)
        self.assertIn(':root[data-theme="dark"][data-palette="junglestem"][data-logo-palette="1"]', generated)
        self.assertIn(".app-signed-in", generated)
        self.assertNotIn("--bg:", generated)
        self.assertNotIn("--ok:", generated)
        self.assertNotIn('[data-palette="logo"]', generated)
