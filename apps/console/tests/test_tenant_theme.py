"""The tenant owner picks the theme on the company record. Every user of the tenant renders it."""
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from apps.console.tests.test_logo_theme import png, signed_in
from apps.core import services as core
from apps.core import themes
from config import testkit
from config.testkit import member


def opening(response):
    """The `<html>` tag. The logo stylesheet later repeats the overlay selector as text."""
    text = response.content.decode()
    head = text.split("<head", 1)[0]
    return head


class TenantThemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        self.admin = member(self.w.olive, self.w.acme, "ada@acme.example", (self.w.acme_root, "agora.tenant_admin"))
        self.olive = signed_in("olive@acme.example")
        self.ada = signed_in("ada@acme.example")
        self.root = self.w.acme_root.pk
        self.record = f"/organizations/companies/{self.root}/"
        self.theme = self.record + "theme/"

    def test_the_owner_picks_from_the_registry_and_everyone_renders_it(self):
        page = self.olive.get(self.record)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn('id="tenant-theme"', body)
        self.assertIn(">jungleSTEM<", body)
        self.assertIn(">Elevation<", body)
        self.assertNotIn(">Signal<", body)
        self.assertNotIn(">Kind<", body)
        self.assertNotIn(">Acme Logo<", body)

        self.assertEqual(self.ada.get(self.record).status_code, 404)
        self.assertEqual(self.ada.post(self.theme, {"theme": "elevation"}).status_code, 404)

        saved = self.olive.post(self.theme, {"theme": "elevation"})
        self.assertEqual(saved.status_code, 302)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, "elevation")

        for client in (self.olive, self.ada):
            for path in ("/", "/monitor/analytics/"):
                tag = opening(client.get(path))
                self.assertIn('data-palette="elevation"', tag, path)
                self.assertNotIn("data-logo-palette", tag, path)
            settings = client.get("/settings/").content.decode()
            self.assertIn('id="appearance"', settings)
            self.assertNotIn('id="tenant-theme"', settings)
            self.assertNotIn('id="display-palette"', settings)
            for label in (">Blue<", ">Violet<", ">Amber<", ">Teal<", ">Signal<", ">Kind<", ">Elevation<"):
                self.assertNotIn(label, settings)

        refused = self.olive.post(self.theme, {"theme": "signal"})
        self.assertEqual(refused.status_code, 400)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, "elevation")

    def test_the_jungleSTEM_tenant_is_offered_the_packs_the_client_list_hides(self):
        self.w.acme.slug = "junglestem"
        self.w.acme.save(update_fields=["slug"])
        body = self.olive.get(self.record).content.decode()
        for label in (">jungleSTEM<", ">Signal<", ">Elevation<", ">Kind<"):
            self.assertIn(label, body)
        self.assertNotIn(">Acme Logo<", body)

    def test_the_logo_palette_and_a_removed_theme_fall_back_to_jungleSTEM(self):
        green = png((46, 140, 30, 255))
        saved = self.olive.post(self.record + "logo/save/", {"primary": "#226622", "file": SimpleUploadedFile("green.png", green)})
        self.assertEqual(saved.status_code, 200, saved.content)
        chosen = self.olive.post(self.theme, {"theme": "logo"})
        self.assertEqual(chosen.status_code, 302)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, "logo")
        self.assertEqual(core.resolve_tenant_theme(self.w.acme), "logo")

        for path in ("/", "/monitor/analytics/"):
            tag = opening(self.olive.get(path))
            self.assertIn('data-palette="junglestem"', tag)
            self.assertIn('data-logo-palette="1"', tag)
            self.assertNotIn('data-palette="logo"', tag)

        removed = self.olive.post(self.record + "logo/remove/")
        self.assertEqual(removed.status_code, 200)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, themes.FALLBACK)
        tag = opening(self.olive.get("/"))
        self.assertIn('data-palette="junglestem"', tag)
        self.assertNotIn("data-logo-palette", tag)

        self.w.acme.theme = "showcase"
        self.w.acme.save(update_fields=["theme"])
        self.assertEqual(core.resolve_tenant_theme(self.w.acme), "junglestem")
        self.assertIn('data-palette="junglestem"', opening(self.ada.get("/monitor/analytics/")))
        self.assertNotIn("data-logo-palette", opening(self.ada.get("/")))

    def test_personal_settings_keep_mode_and_drop_the_palette(self):
        posted = self.ada.post(
            "/settings/moab/preferences",
            json.dumps({"values": {"theme": "dark", "display_theme": "signal"}}),
            content_type="application/json",
        )
        self.assertEqual(posted.status_code, 200, posted.content)
        preferences = posted.json()["preferences"]
        self.assertEqual(preferences.get("theme"), "dark")
        self.assertNotIn("display_theme", preferences)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, "junglestem")
        self.assertIn('data-palette="junglestem"', opening(self.ada.get("/")))
