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
    def test_every_tenant_is_offered_the_registry(self):
        """The offer is the catalog. A slug must not grow a second, shorter list."""
        self.assertEqual(themes.FULL, tuple(themes.CATALOG))
        packs = tuple(theme_id for theme_id in themes.CATALOG if theme_id != themes.LOGO)
        for slug in ("junglestem", "acme", "globex"):
            self.assertEqual(themes.offer_ids(slug, logo_available=True), tuple(themes.CATALOG), slug)
            without_logo = themes.offer_ids(slug, logo_available=False)
            self.assertEqual(without_logo, packs, slug)
            self.assertNotIn(themes.LOGO, without_logo)
            self.assertIn(themes.FALLBACK, without_logo)

    def test_an_unavailable_choice_resolves_to_jungleSTEM(self):
        self.assertEqual(themes.resolve("elevation", slug="acme", logo_available=False), "elevation")
        self.assertEqual(themes.resolve("signal", slug="acme", logo_available=True), "signal")
        self.assertEqual(themes.resolve("kind", slug="globex", logo_available=False), "kind")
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

    def test_a_default_lock_skips_the_stored_mode(self):
        """Public intake sets data-theme-lock="default". That path must not read or write agora-theme."""
        lock = self.mode.index('getAttribute("data-theme-lock") === "default"')
        read = self.mode.index("localStorage.getItem(KEY)")
        write = self.mode.index("localStorage.setItem(KEY, choice)")
        self.assertLess(lock, read)
        self.assertIn("if (!locked)", self.mode[lock:read])
        self.assertIn("if (locked || !CHOICES.includes(next)) return;", self.mode[:write])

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
        self.assertNotIn("--radius-card:", generated)
        self.assertNotIn("--font-ui:", generated)
        self.assertNotIn('[data-palette="logo"]', generated)

    def test_shape_roles_are_steps_in_both_modes(self):
        families = {
            **{name: themes.RADIUS_STEPS for name in themes.RADIUS_ROLES},
            **{name: themes.ELEVATION_STEPS for name in themes.ELEVATION_ROLES},
            **{name: themes.SPACE_STEPS for name in themes.DENSITY_ROLES},
            **{name: themes.FONT_STEPS for name in themes.FONT_ROLES},
        }
        root = _tokens(next(body for selector, body in _rules(self.base) if selector.strip() == ":root"))
        for name, steps in families.items():
            self.assertIn(name, themes.THEME_TOKENS)
            self.assertTrue(root[name].startswith("var(--"), name)
            self.assertIn(root[name][6:-1], steps, name)
        shared_radii = {"radius-button": "var(--r-6)", "radius-field": "var(--r-6)", "radius-card": "var(--r-12)"}
        self.assertEqual({name: root[name] for name in shared_radii}, shared_radii)
        palette_roles = themes.SHAPE_TOKENS - shared_radii.keys()
        for palette in PACKS:
            light = _tokens(_body(self.base, palette, dark=False))
            dark = _tokens(_body(self.base, palette, dark=True))
            for name, steps in families.items():
                for mode, tokens in (("light", light), ("dark", dark)):
                    if name in shared_radii:
                        # Signal alone sets button/field/card to r-0 (owner Dec 29, 2026).
                        # Other packs inherit the shared Plaid steps from :root.
                        if palette == "signal":
                            self.assertEqual(tokens[name], "var(--r-0)", f"{palette} {mode} {name}")
                        else:
                            self.assertNotIn(name, tokens, f"{palette} {mode} {name} inherits from the root")
                        continue
                    self.assertIn(name, tokens, f"{palette} {mode} {name}")
                    value = tokens[name]
                    self.assertTrue(value.startswith("var(--") and value.endswith(")"), f"{palette} {mode} {value}")
                    self.assertIn(value[6:-1], steps, f"{palette} {mode} {name}")
                    self.assertNotEqual(value, f"var(--{name})")
            self.assertEqual(
                {name: light[name] for name in palette_roles},
                {name: dark[name] for name in palette_roles},
                palette,
            )
            for step in themes.RADIUS_STEPS | themes.ELEVATION_STEPS | themes.SPACE_STEPS | themes.FONT_STEPS:
                self.assertNotIn(step, light, palette)
                self.assertNotIn(step, dark, palette)
        stock = {name: root[name] for name in palette_roles}
        junglestem = {name: _tokens(_body(self.base, "junglestem", dark=False))[name] for name in palette_roles}
        kind = {name: _tokens(_body(self.base, "kind", dark=False))[name] for name in palette_roles}
        self.assertEqual(junglestem, stock)
        self.assertEqual(kind, stock)
        signal = _tokens(_body(self.base, "signal", dark=False))
        for name in themes.RADIUS_ROLES | themes.ELEVATION_ROLES:
            self.assertEqual(signal[name], "var(--r-0)" if name.startswith("radius-") else "var(--elev-0)", name)
        self.assertEqual(signal["font-ui"], "var(--font-console)")
        elevation = _tokens(_body(self.base, "elevation", dark=False))
        self.assertEqual(elevation["shadow-card"], "var(--elev-m2)")
        self.assertEqual(elevation["shadow-board"], "var(--elev-m1)")
        self.assertEqual(elevation["shadow-dialog"], "var(--elev-m3)")
        self.assertEqual(elevation["shadow-tooltip"], "var(--elev-m2)")
        self.assertEqual(elevation["shadow-badge"], "var(--elev-m2)")
        self.assertEqual(elevation["shadow-switch"], "var(--elev-m1)")
        self.assertEqual(elevation["shadow-switch-on"], "var(--elev-m1)")
        self.assertEqual(stock["shadow-dialog"], "var(--elev-dialog)")
        self.assertEqual(stock["shadow-tooltip"], "var(--elev-tooltip)")
        self.assertEqual(stock["shadow-badge"], "var(--elev-badge)")
        self.assertEqual(stock["shadow-switch"], "var(--elev-switch)")
        self.assertEqual(stock["shadow-switch-on"], "var(--elev-switch-on)")
        dialog = "--elev-dialog: 0 18px 50px rgba(0,0,0,.28);"
        tooltip = "--elev-tooltip: 0 8px 20px var(--shadow-ink);"
        badge = "--elev-badge: 0 1px 2px var(--shadow-ink), 0 8px 16px var(--shadow-ink);"
        light_badge = (
            "--elev-badge:\n"
            "    inset 0 1px 0 #ffffff,\n"
            "    inset 0 -6px 10px rgba(230, 230, 255, .4),\n"
            "    0 1px 2px rgba(4, 60, 103, .12),\n"
            "    0 8px 16px rgba(0, 23, 46, .15);"
        )
        self.assertIn(dialog, self.base)
        self.assertIn(tooltip, self.base)
        self.assertIn(badge, self.base)
        self.assertIn(dialog, self.shell)
        self.assertIn(tooltip, self.shell)
        self.assertIn(badge, self.shell)
        self.assertIn(light_badge, self.shell)
        self.assertIn("--shadow-dialog: var(--elev-dialog);", self.shell)
        self.assertIn("--shadow-tooltip: var(--elev-tooltip);", self.shell)
        self.assertIn("--shadow-badge: var(--elev-badge);", self.shell)
        self.assertIn("--shadow-switch: var(--elev-switch);", self.shell)
        self.assertIn("--shadow-switch-on: var(--elev-switch-on);", self.shell)
        switch_off = "--elev-switch: inset 0 0 2px rgba(3, 49, 86, .1);"
        switch_on = "--elev-switch-on: inset 0 0 2px color-mix(in oklch, var(--accent) 80%, black);"
        self.assertIn(switch_off, self.base)
        self.assertIn(switch_on, self.base)
        self.assertIn(switch_off, self.shell)
        self.assertIn(switch_on, self.shell)
        self.assertIn("box-shadow: var(--shadow-badge);", self.shell)
        self.assertIn("box-shadow: var(--shadow-switch);", self.shell)
        self.assertIn("box-shadow: var(--shadow-switch-on);", self.shell)
        self.assertNotIn("box-shadow: inset 0 0 2px", self.shell)
        self.assertNotIn("empty-state-badge-shadow", self.shell)
        self.assertIn("box-shadow:var(--shadow-dialog)", self.moab)
        self.assertIn("box-shadow: var(--shadow-tooltip)", self.moab)
        self.assertNotIn("0 18px 50px rgba(0,0,0,.28)", self.moab)
        self.assertNotIn("0 8px 20px var(--shadow-ink)", self.moab)
        self.assertEqual(elevation["font-ui"], "var(--font-system)")
        self.assertEqual(elevation["pad-card-y"], "var(--space-20)")
        self.assertEqual(stock["pad-card-y"], "var(--space-75rem)")
        self.assertIn("--dt-rad:var(--radius-card)", self.aliases)
        self.assertIn("--dt-shadow:var(--shadow-board)", self.aliases)
        self.assertIn("--dt-chip-rad:var(--radius-chip)", self.aliases)
        self.assertIn("--dt-pad:var(--pad-card-y) var(--pad-card-x)", self.aliases)
        self.assertIn("--dt-cell-pad:var(--pad-board-cell-y) var(--pad-board-cell-x)", self.aliases)
        self.assertIn(
            "--elev-button: inset 0 1px 1px rgba(255, 255, 255, .24), 0 1px 2px var(--button-shadow-ink, var(--shadow-ink));",
            self.shell,
        )
        self.assertIn("--card-shadow: var(--shadow-card);", self.shell)
        self.assertIn("--button-shadow: var(--shadow-button);", self.shell)
        self.assertIn('--font-inter: Inter, "Segoe UI"', self.base)
