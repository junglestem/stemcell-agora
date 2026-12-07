"""Smoke tests: the skeleton boots, /healthz answers, the base layout renders, and the kernel placeholder is wired."""
from datetime import datetime, timedelta, timezone as dt_timezone

from django.apps import apps
from django.template import Context, Template
from django.test import TestCase

from apps.core import services


class SkeletonBootTests(TestCase):
    def test_core_is_installed_as_the_kernel_placeholder(self):
        self.assertEqual(apps.get_app_config("core").name, "apps.core")

    def test_healthz_reports_ok_and_touches_the_database(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_index_renders_the_base_layout_with_both_logo_variants(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn("<title>Agora</title>", html)
        # dark-theme original (white lettering) and light-theme variant (black lettering); CSS picks by effective theme
        self.assertIn("core/img/junglestem-logo.png", html)
        self.assertIn("core/img/junglestem-logo-light.png", html)
        # HTMX-ready: vendored script and the CSRF header for every HTMX request
        self.assertIn("core/vendor/htmx.min.js", html)
        self.assertIn("hx-headers", html)

    def test_static_assets_resolve(self):
        from django.contrib.staticfiles import finders

        for name in (
            "core/base.css", "core/theme.js", "core/local-time.js", "core/vendor/htmx.min.js",
            "core/img/junglestem-logo.png", "core/img/junglestem-logo-light.png",
        ):
            self.assertIsNotNone(finders.find(name), name)

    def test_suite_theme_tokens_are_in_the_stylesheet(self):
        from django.contrib.staticfiles import finders

        css = open(finders.find("core/base.css")).read().lower()
        for token in ("#181819", "#faf7f0", "#8dc63f"):
            self.assertIn(token, css)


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
