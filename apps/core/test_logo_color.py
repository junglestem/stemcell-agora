"""Synthetic logos for the one accent derivation. A saturated mark, a gray field, and a white field with a small mark."""
import struct
import zlib
from pathlib import Path

from django.test import SimpleTestCase

from apps.core.logo_color import (
    LOGO_MESSAGE, MIN_RATIO, NoUsableColor, analyze_logo, contrast, derive, extract_primary, theme_css, theme_label,
)

ROOT = Path(__file__).resolve().parents[2]


def png(width, height, paint):
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(paint(x, y))
    compressed = zlib.compress(bytes(raw))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def hue_of(primary):
    derived = derive(primary)
    accent = derived["light"]["accent"]
    return float(accent.removeprefix("oklch(").removesuffix(")").split()[2])


class LogoColorTests(SimpleTestCase):
    def test_black_on_white_is_the_wcag_maximum(self):
        self.assertAlmostEqual(contrast((0, 0, 0), (255, 255, 255)), 21, places=1)

    def test_a_saturated_logo_keeps_its_hue_and_passes_contrast(self):
        primary = extract_primary(png(24, 24, lambda x, y: (46, 140, 30, 255)))
        derived = derive(primary)
        self.assertGreater(hue_of(primary), 110)
        self.assertLess(hue_of(primary), 170)
        self.assertNotIn("--bg:", derived["css"])
        self.assertNotIn("--ok:", derived["css"])
        self.assertNotIn("--danger:", derived["css"])
        self.assertNotIn("--warn:", derived["css"])
        self._passes(derived)

    def test_a_gray_logo_saves_nothing(self):
        with self.assertRaises(NoUsableColor) as raised:
            extract_primary(png(16, 16, lambda x, y: (140, 140, 140, 255)))
        self.assertEqual(str(raised.exception), LOGO_MESSAGE)
        with self.assertRaises(NoUsableColor):
            derive("#8a8a8a")

    def test_a_mostly_white_logo_uses_the_mark(self):
        def paint(x, y):
            if 4 <= x < 12 and 4 <= y < 12:
                return (220, 20, 30, 255)
            return (255, 255, 255, 255)

        primary = extract_primary(png(32, 32, paint))
        self.assertGreater(hue_of(primary), 10)
        self.assertLess(hue_of(primary), 45)

    def test_a_black_field_does_not_hide_a_small_mark(self):
        def paint(x, y):
            if 20 <= x < 28 and 20 <= y < 28:
                return (255, 120, 0, 255)
            return (0, 0, 0, 255)

        primary = extract_primary(png(32, 32, paint))
        self.assertGreater(hue_of(primary), 30)
        self.assertLess(hue_of(primary), 70)

    def test_transparent_pixels_are_ignored(self):
        def paint(x, y):
            if 2 <= x < 10 and 2 <= y < 10:
                return (20, 60, 220, 255)
            return (255, 0, 0, 0)

        primary = extract_primary(png(24, 24, paint))
        self.assertGreater(hue_of(primary), 230)
        self.assertLess(hue_of(primary), 290)

    def test_the_junglestem_logo_is_the_brand_green_family(self):
        data = (ROOT / "apps/core/static/core/img/junglestem-logo.png").read_bytes()
        primary, plate = analyze_logo(data)
        self.assertEqual(primary, "#8dc63f")
        self.assertEqual(plate["recommended"], "dark")
        self.assertFalse(plate["failures"]["dark"])
        derived = derive(primary, plate=plate["recommended"])
        self.assertEqual(derived["light"]["logo-plate"], "#000000")
        self.assertEqual(derived["dark"]["logo-plate"], "#000000")
        self.assertGreater(hue_of(primary), 110)
        self.assertLess(hue_of(primary), 150)
        self._passes(derived)
        self.assertEqual(theme_label("jungleSTEM"), "jungleSTEM Logo")
        # The shell tenant badge uses --tenant-tile / --tenant-initial, not --accent-fill alone.
        # #8dc63f's text accent fails 4.5:1 on that tile; the filled pair must clear it.
        for appearance in ("light", "dark"):
            tokens = derived[appearance]
            self.assertEqual(tokens["tenant-tile"], tokens["accent-fill"])
            self.assertEqual(tokens["tenant-initial"], tokens["on-accent"])
            self.assertGreaterEqual(self._pair(tokens["tenant-tile"], tokens["tenant-initial"]), MIN_RATIO)
        self.assertIn("--tenant-tile:", derived["css"])
        self.assertIn("--tenant-initial:", derived["css"])

    def test_the_same_primary_derives_the_same_tokens(self):
        self.assertEqual(derive("#8dc63f"), derive("#8DC63F"))

    def test_stock_palette_rules_are_not_the_generated_theme(self):
        css = (ROOT / "apps/core/static/core/base.css").read_text()
        self.assertIn('[data-palette="editorial"]', css)
        self.assertNotIn('[data-palette="logo"]', css)
        generated = theme_css(derive("#226622")["light"], derive("#226622")["dark"])
        self.assertIn('[data-logo-palette="1"]', generated)
        self.assertNotIn('[data-palette="logo"]', generated)
        self.assertNotIn("[data-palette=\"editorial\"]", generated)

    def test_theme_css_fills_a_tenant_badge_pair_for_older_rows(self):
        light = {key: value for key, value in derive("#8dc63f")["light"].items() if key not in ("tenant-tile", "tenant-initial")}
        dark = {key: value for key, value in derive("#8dc63f")["dark"].items() if key not in ("tenant-tile", "tenant-initial")}
        css = theme_css(light, dark)
        self.assertIn("--tenant-tile:", css)
        self.assertIn("--tenant-initial:", css)

    def _passes(self, derived):
        for appearance in ("light", "dark"):
            tokens = derived[appearance]
            self.assertGreaterEqual(self._pair(tokens["accent-fill"], tokens["on-accent"]), MIN_RATIO)
            self.assertGreaterEqual(self._pair(tokens["accent-fill-hover"], tokens["on-accent"]), MIN_RATIO)
            self.assertGreaterEqual(self._pair(tokens["tenant-tile"], tokens["tenant-initial"]), MIN_RATIO)

    def _pair(self, foreground, background):
        from apps.core.logo_color import _css_rgb
        return contrast(_css_rgb(foreground), _css_rgb(background))
