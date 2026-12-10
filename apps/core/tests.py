"""Smoke tests: the app boots, /healthz answers, the base layout renders, and the shell helpers behave."""
import re
from datetime import datetime, timedelta, timezone as dt_timezone

from django.apps import apps
from django.conf import settings
from django.template import Context, Template
from django.test import TestCase

from apps.core import services


class SkeletonBootTests(TestCase):
    def test_core_is_installed_as_the_shared_shell(self):
        self.assertEqual(apps.get_app_config("core").name, "apps.core")

    def test_healthz_reports_ok_and_touches_the_database(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_the_base_layout_renders_with_both_logo_variants_and_the_favicon(self):
        response = self.client.get("/no-such-page/")  # an anonymous surface that keeps the base layout's header (the sign-in card has none)
        self.assertEqual(response.status_code, 404)
        html = response.content.decode()
        self.assertIn("<title>", html)
        # dark-theme original (white lettering) and light-theme variant (black lettering); CSS picks by effective theme
        self.assertIn("core/img/junglestem-logo.png", html)
        self.assertIn("core/img/junglestem-logo-light.png", html)
        # HTMX-ready: vendored script and the CSRF header for every HTMX request
        self.assertIn("core/vendor/htmx.min.js", html)
        self.assertIn("hx-headers", html)
        # the Agora favicon, and no icon bar before sign-in
        self.assertIn("core/img/favicon-32.png", html)
        self.assertNotIn("app-switcher", html)
        self.assertEqual(html.count("smarter systems, brilliant business."), 1)
        header = html[html.index('<header class="topbar">'):html.index("</header>")]
        name = header.index('<span class="brand-name">Agora</span>')
        tagline = header.index('<em class="brand-tagline">smarter systems, brilliant business.</em>')
        self.assertEqual(header[name + len('<span class="brand-name">Agora</span>'):tagline], "")
        self.assertLess(header.index("junglestem-logo.png"), name)
        brand = header[:header.index("</a>")]
        self.assertEqual(brand.count("<img"), 2)

    def test_the_sign_in_surfaces_use_the_shared_card_not_the_header(self):
        # the suite login pattern (issue #40): Canopy's box, the branding sitting directly on the card, no header, no theme control
        for path in ("/login/", "/password/reset/", f"/{settings.BREAKGLASS_LOGIN_PATH}/login/"):
            html = self.client.get(path).content.decode()
            self.assertIn('class="login-page"', html, path)
            self.assertIn('<div class="login-card">', html, path)
            self.assertIn('class="login-logo logo-dark" src="/static/core/img/junglestem-logo.png"', html, path)  # the logo follows the card's theme
            self.assertIn('class="login-logo logo-light" src="/static/core/img/junglestem-logo-light.png"', html, path)
            self.assertNotIn('class="topbar"', html, path)
            self.assertNotIn("data-theme-option", html, path)  # no suite login screen has a theme toggle
            self.assertNotIn("AgoraTheme.set", html, path)
            self.assertEqual(html.count("<main"), 1, path)

    def test_the_profile_menu_card_uses_the_suite_card_recipe_and_its_contents_stay_solid(self):
        from django.contrib.staticfiles import finders

        # owner ruling, Dec 10, 2026 (issue #78): the website menu-card recipe, 75% surface + 14px backdrop blur; a translucent colour, never `opacity`
        css = open(finders.find("core/base.css")).read()
        card = re.search(r"\.profile-pop \{([^}]*)\}", css).group(1)
        self.assertIn("background:color-mix(in srgb, var(--panel) 75%, transparent)", card)
        self.assertIn("backdrop-filter:blur(14px)", card)
        self.assertIn("-webkit-backdrop-filter:blur(14px)", card)
        self.assertNotRegex(card, r"(?<![-\w])opacity\s*:")
        for rule in re.findall(r"\.profile-pop[^{]*\{([^}]*)\}", css):
            self.assertNotRegex(rule, r"(?<![-\w])opacity\s*:")  # no item, icon or control on the card is faded

    def test_the_login_box_is_moabs_and_the_strip_is_seamless(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/base.css")).read()
        card = re.search(r"\.login-card \{([^}]*)\}", css).group(1)
        self.assertIn("font-size:15px", card)  # Moab's card font (owner ruling, Dec 9, 2026, issue #72): the card's em lengths are px at 15
        self.assertIn("max-width:28em", card)  # Moab's width: 420px rendered with the border
        self.assertIn("padding:1.5em 2em 1.75em", card)  # and padding
        self.assertNotRegex(card, r"\d\s*rem\b")  # no rem on the card: it would not follow the card font
        self.assertIn("var(--login-edge)", card)  # the card has a defined edge against the bright wallpaper...
        self.assertIn("box-shadow", card)  # ...and a shadow
        self.assertIn("background:color-mix(in srgb, var(--login-card) 75%, transparent)", card)  # the surface is the suite recipe: 75% (owner ruling, Dec 10, 2026, issue #78, amended from 50%)...
        self.assertIn("backdrop-filter:blur(14px)", card)  # ...plus the 14px backdrop blur
        self.assertIn("-webkit-backdrop-filter:blur(14px)", card)
        self.assertNotRegex(card, r"(?<![-\w])opacity\s*:")  # ...as a translucent colour, never `opacity`, which would fade the contents too
        branding = re.search(r"\.login-branding \{([^}]*)\}", css).group(1)
        self.assertNotRegex(branding, r"\bborder\s*:")  # no border around the logo strip
        self.assertNotRegex(branding, r"\bbackground\s*:")  # and no colour of its own: it is the card's
        self.assertNotIn("border-radius", branding)

    def test_the_wallpaper_is_the_owners_hallstatt_photo_byte_for_byte(self):
        import hashlib

        from django.contrib.staticfiles import finders

        path = finders.find("core/img/agora-login-wallpaper-hallstatt.jpg")
        self.assertIsNotNone(path)
        self.assertEqual(hashlib.sha256(open(path, "rb").read()).hexdigest(), "2c1938fef7bdf60ce637236e22a17e411c825e7d06ac1f749bab6fe549595af8")
        self.assertIn('url("img/agora-login-wallpaper-hallstatt.jpg")', open(finders.find("core/base.css")).read())

    def test_the_stack_instance_name_sits_under_the_product_name_and_is_optional(self):
        with self.settings(AGORA_INSTANCE_NAME="jungleSTEM"):
            html = self.client.get("/login/").content.decode()
        self.assertIn('<span class="login-instance">jungleSTEM</span>', html)
        self.assertLess(html.index('<span class="brand-name">Agora</span>'), html.index("login-instance"))
        with self.settings(AGORA_INSTANCE_NAME=""):
            self.assertNotIn("login-instance", self.client.get("/login/").content.decode())

    def test_the_root_requires_sign_in(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("/login/"))

    def test_static_assets_resolve(self):
        from django.contrib.staticfiles import finders

        for name in (
            "core/base.css", "core/theme.js", "core/local-time.js", "core/profile-menu.js", "core/vendor/htmx.min.js",
            "core/img/junglestem-logo.png", "core/img/junglestem-logo-light.png",
            "core/img/favicon-32.png", "core/img/apple-touch-icon.png", "core/img/agora-login-wallpaper-hallstatt.jpg",
        ):
            self.assertIsNotNone(finders.find(name), name)

    def test_suite_theme_tokens_are_in_the_stylesheet(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/base.css")).read().lower()
        for token in ("#181819", "#faf7f0", "#8dc63f"):
            self.assertIn(token, css)
        self.assertRegex(css, r"\.brand-tagline \{[^}]*font-size:12px;[^}]*font-style:italic")
        self.assertRegex(css, r"@media \(max-width:600px\) \{[^}]*\.brand-tagline \{ display:none;")
        self.assertIn("--header-h:54.375px", css)
        self.assertRegex(css, r"\.sidebar \{[^}]*width:60px")


class TimeStandardTests(TestCase):
    """UTC stored, viewer-local displayed."""

    def test_utc_time_tag_emits_utc_with_a_local_hook(self):
        # 14:30 at UTC-5 is 19:30 UTC; the server emits UTC whatever zone the value arrived in.
        eastern = dt_timezone(timedelta(hours=-5))
        value = datetime(2026, 12, 7, 14, 30, tzinfo=eastern)
        html = Template("{% load core_tags %}{% utc_time value %}").render(Context({"value": value}))
        self.assertEqual(html, '<time datetime="2026-12-07T19:30:00Z" data-local>2026-12-07 19:30 UTC</time>')

    def test_utc_time_tag_refuses_naive_datetimes(self):
        with self.assertRaises(ValueError):
            Template("{% load core_tags %}{% utc_time value %}").render(Context({"value": datetime(2026, 12, 7)}))

    def test_utcnow_is_aware_utc(self):
        self.assertEqual(services.utcnow().utcoffset(), timedelta(0))

    def test_zone_of_falls_back_to_utc_and_never_assumes_a_deployment_zone(self):
        self.assertEqual(str(services.zone_of("America/Denver")), "America/Denver")
        for bad in (None, "", "Not/AZone", "x" * 200, "../etc"):
            self.assertEqual(str(services.zone_of(bad)), "UTC")


class HeaderLineTests(TestCase):
    """The thin full-width line under the header (owner, #50): Canopy's restored geometry (stemcell-canopy #107), an inset shadow rather than
    a border so the fixed 54.375px bar and its centring are untouched, in the rail's border colour, which is Canopy's --ui-border in both themes."""

    def css(self):
        from django.contrib.staticfiles import finders

        return open(finders.find("core/base.css")).read()

    def test_the_topbar_carries_a_one_pixel_inset_rule_and_no_border(self):
        css = self.css()
        self.assertIn("--header-rule-w:1px", css)
        self.assertIn("--header-rule:var(--rail-border)", css)
        rule = re.search(r"\n\.topbar \{([^}]*)\}", css).group(1)
        self.assertIn("box-shadow:inset 0 calc(var(--header-rule-w) * -1) 0 var(--header-rule)", rule)
        self.assertIn("width:100%", rule)  # full width
        self.assertNotRegex(rule, r"border-bottom:\s*[1-9]")  # a border would take its pixel out of the fixed header height
        self.assertIn("--header-h:54.375px", css)

    def test_the_rule_colour_is_canopys_border_in_both_themes(self):
        css = self.css()
        dark = re.findall(r"--rail-border:(#[0-9a-f]{6})", css)
        self.assertEqual(dark, ["#d8dfe3", "#3b4148", "#3b4148"])  # light, dark by system preference, dark by choice
