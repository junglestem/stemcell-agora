"""The tenant owner generates one accent palette from the tenant company's logo."""
import json
import struct
import zlib
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless

from django.conf import settings
from django.utils.html import escape
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase, override_settings
from psycopg import sql

from apps.commondata.dbroles import DML, expected_grants, relation_grants
from apps.console.context_processors import logo_theme as shell_logo
from apps.core import services as core
from apps.core.models import LogoTheme, TenantLogo
from apps.locations import services as locations
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import RealCommitTestCase, member

PW = testkit.PASSWORD


def png(pixel, secondary=None, *, width=8, height=8):
    row = bytes(pixel) * width if secondary is None else bytes(pixel) * 6 + bytes(secondary) * 2
    raw = bytearray(b"\x00" + row)
    raw = raw * height
    compressed = zlib.compress(bytes(raw))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def signed_in(email):
    client = Client()
    assert client.post("/login/", {"email": email, "password": PW}).status_code == 302
    return client


class LogoThemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        self.admin = member(self.w.olive, self.w.acme, "ada@acme.example", (self.w.acme_root, "agora.tenant_admin"))
        self.olive = signed_in("olive@acme.example")
        self.ada = signed_in("ada@acme.example")
        self.root = self.w.acme_root.pk
        self.record = f"/organizations/companies/{self.root}/"

    def test_only_the_owner_opens_the_tenant_company_record(self):
        page = self.olive.get("/organizations/companies/").content.decode()
        self.assertIn(self.record, page)
        self.assertIn("Acme", page)
        self.assertNotIn(self.record, self.ada.get("/organizations/companies/").content.decode())
        self.assertEqual(self.ada.get(self.record).status_code, 404)
        company = locations.create_company(self.w.olive, self.w.acme, "Eagle Foods")
        self.assertEqual(self.olive.get(f"/organizations/companies/{company.pk}/").status_code, 404)

    def _slot(self, mode, payload, name="logo.png"):
        return self.olive.post(
            f"{self.record}logo/{mode}/",
            {"file": SimpleUploadedFile(name, payload)},
            HTTP_HX_REQUEST="true",
        )

    def _clear_slot(self, mode):
        return self.olive.post(f"{self.record}logo/{mode}/remove/", HTTP_HX_REQUEST="true")

    def test_htmx_theme_applies_and_rejected_theme_preserves_it(self):
        endpoint = self.record + "theme/"
        applied = self.olive.post(endpoint, {"theme": "elevation"}, HTTP_HX_REQUEST="true")
        self.assertContains(applied, 'data-palette="elevation"')
        self.assertNotContains(applied, "<html")
        rejected = self.olive.post(endpoint, {"theme": "logo"}, HTTP_HX_REQUEST="true")
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(self.ada.post(endpoint, {"theme": "kind"}, HTTP_HX_REQUEST="true").status_code, 404)
        self.assertContains(self.olive.get(self.record), 'data-palette="elevation"')
        self.assertContains(self.olive.get(self.record), '<option value="elevation" selected>Elevation</option>')

    def test_variant_upload_advises_without_altering_or_rejecting_neutral_art(self):
        white = png((255, 255, 255, 255))
        brown = png((62, 37, 22, 255))
        page = self.olive.get(self.record)
        self.assertNotContains(page, "Save theme")
        self.assertContains(page, 'id="company-logos"')
        self.assertContains(page, 'hx-encoding="multipart/form-data"')
        self.assertContains(page, 'hx-target="#company-logos"')
        self.assertContains(page, 'hx-trigger="change"')
        self.assertContains(page, 'hx-swap="innerHTML"')
        self.assertContains(page, 'hx-sync="#company-logos:queue all"')
        self.assertNotContains(page, 'hx-sync="#company-logos:drop"')
        self.assertContains(page, 'id="company-logo-pending"')
        self.assertContains(page, "console/company-logos.js")
        self.assertNotContains(page, "Save logos")
        self.assertNotContains(page, 'name="remove"')
        ignored = self.olive.post(self.record, {"dark": SimpleUploadedFile("white.png", white)})
        self.assertNotContains(ignored, "Save logos")
        self.assertEqual(TenantLogo.objects.count(), 0)
        self.assertEqual(self.ada.post(self.record + "logo/dark/", {"file": SimpleUploadedFile("white.png", white)}).status_code, 404)
        self.assertEqual(self.olive.post(self.record + "logo/print/", {"file": SimpleUploadedFile("white.png", white)}).status_code, 404)
        refused = self._slot("light", b"not a png", "notes.txt")
        self.assertContains(refused, "Upload failed")
        self.assertContains(refused, "That file is not a PNG logo.")
        self.assertNotContains(refused, 'id="tenant-theme-form"')
        self.assertContains(refused, 'hx-swap-oob="innerHTML:#tenant-theme"')
        self.assertEqual(TenantLogo.objects.count(), 0)
        light_only = self._slot("light", brown, "brown.png")
        sidebar = light_only.content.decode()
        sidebar = sidebar[sidebar.index('hx-swap-oob="beforeend:.shell-sidebar-footer"'):sidebar.index('class="stack"')]
        self.assertIn('class="shell-tenant-logo"', sidebar)
        self.assertIn('alt="Acme logo"', sidebar)
        self.assertNotIn("mode=", sidebar)
        self.assertNotIn("shell-logo-", sidebar)
        self._clear_slot("light")
        self.assertEqual(TenantLogo.objects.count(), 0)
        lone = self._slot("dark", white, "white.png")
        self.assertContains(lone, "hard to read in light mode")
        self.assertContains(lone, "Delete dark-mode logo")
        self.assertContains(lone, 'class="abos-delete abos-delete-small"')
        self.assertContains(lone, 'aria-label="Delete dark-mode logo"')
        self.assertContains(lone, 'title="Delete dark-mode logo"')
        self.assertNotContains(lone, ">Remove</button>")
        self.assertContains(lone, 'data-delete-kind="logo"')
        self.assertContains(lone, 'alt="Acme dark-mode logo"')
        self.assertContains(lone, 'hx-swap-oob="delete:.shell-tenant-logo"')
        self.assertContains(lone, 'hx-swap-oob="beforeend:.shell-sidebar-footer"')
        self.assertContains(lone, 'class="shell-tenant-logo"')
        self.assertContains(lone, 'alt="Acme logo"')
        self.assertContains(lone, "mode=dark")
        self.assertNotContains(lone, "shell-logo-light")
        self.assertNotContains(lone, "shell-logo-dark")
        self.assertNotContains(lone, "Save logos")
        self.assertNotContains(lone, 'name="remove"')
        self.assertNotContains(lone, "<html")
        shown = self.olive.get(self.record)
        self.assertContains(shown, "shell-tenant-logo")
        self.assertNotContains(shown, 'class="shell-logo-dark"')
        self.assertEqual(self.olive.get("/tenant-logo/?mode=dark").content, white)
        both = self._slot("light", brown, "brown.png")
        self.assertNotContains(both, "hard to read")
        self.assertContains(both, "Delete light-mode logo")
        self.assertContains(both, "Delete dark-mode logo")
        self.assertContains(both, 'hx-swap-oob="beforeend:.shell-sidebar-footer"')
        self.assertContains(both, 'class="shell-logo-light"')
        self.assertContains(both, 'class="shell-logo-dark"')
        shown = self.olive.get(self.record)
        self.assertContains(shown, 'class="shell-logo-light"')
        self.assertContains(shown, 'class="shell-logo-dark"')
        variants = tenancy.tenant_logo_variants(self.w.acme)
        for mode, content in (("light", brown), ("dark", white)):
            with self.subTest(mode=mode):
                url = variants[mode]
                self.assertTrue(url.startswith(f"/tenant-logo/?mode={mode}&v="))
                response = self.olive.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, content)
                self.assertEqual(
                    set(response["Cache-Control"].split(", ")),
                    {"private", "max-age=31536000", "immutable"},
                )
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), brown)
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).dark_content), white)
        cleared = self._clear_slot("light")
        self.assertNotContains(cleared, "Delete light-mode logo")
        self.assertContains(cleared, "Delete dark-mode logo")
        self.assertContains(cleared, 'hx-swap-oob="beforeend:.shell-sidebar-footer"')
        self.assertContains(cleared, 'class="shell-tenant-logo"')
        self.assertNotContains(cleared, "shell-logo-light")
        self.assertNotContains(cleared, "shell-logo-dark")
        self.assertEqual(self.olive.get("/tenant-logo/?mode=dark").content, white)
        empty = self._clear_slot("dark")
        self.assertNotContains(empty, "Delete dark-mode logo")
        self.assertContains(empty, 'hx-swap-oob="delete:.shell-tenant-logo"')
        self.assertNotContains(empty, 'class="shell-tenant-logo"')
        self.assertNotContains(empty, "beforeend:.shell-sidebar-footer")
        self.assertNotContains(self.olive.get(self.record), 'class="shell-tenant-logo"')
        self.assertEqual(self.olive.get("/tenant-logo/").status_code, 404)

    def test_a_neutral_logo_saves_nothing(self):
        uploaded = self.olive.post(self.record + "logo/", {"file": SimpleUploadedFile("gray.png", png((140, 140, 140, 255)))})
        self.assertEqual(uploaded.status_code, 400)
        self.assertEqual(uploaded.json()["error"], "This logo has no usable color, so nothing was saved.")
        self.assertEqual(LogoTheme.objects.count(), 0)
        self.assertEqual(TenantLogo.objects.count(), 0)
        settings = self.olive.get("/settings/").content.decode()
        self.assertNotIn("Acme Logo", settings)
        self.assertNotIn('value="logo"', settings)

    def test_save_derives_primary_from_the_logo_even_if_a_primary_is_sent(self):
        refused = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#226622"}), content_type="application/json")
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json()["error"], "Upload a logo before saving its theme.")
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertNotIn("Acme Logo", self.olive.get("/settings/").content.decode())

        self._save_logo((46, 140, 30, 255))
        before = tenancy.tenant_logo(self.w.acme)
        adjusted = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#2244cc"}), content_type="application/json")
        self.assertEqual(adjusted.status_code, 200, adjusted.content)
        self.assertEqual(adjusted.json()["logo"], before)
        self.assertEqual(tenancy.tenant_logo(self.w.acme), before)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")
        self.assertEqual(TenantLogo.objects.filter(tenant=self.w.acme).count(), 1)

    def test_save_lists_the_tenant_theme_and_another_tenant_does_not_see_it(self):
        green = png((46, 140, 30, 255))
        uploaded = self.olive.post(self.record + "logo/", {"file": SimpleUploadedFile("green.png", green)})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        body = uploaded.json()
        self.assertIn("Preview is on. Save to keep this palette.", body["message"])
        self.assertIn('data-logo-palette="1"', body["css"])
        self.assertIn('[data-palette="junglestem"]', body["css"])
        self.assertNotIn("--bg:", body["css"])
        self.assertEqual(LogoTheme.objects.count(), 0)
        self.assertEqual(TenantLogo.objects.count(), 0)
        self.assertIsNone(tenancy.tenant_logo(self.w.acme))

        saved = self.olive.post(
            self.record + "logo/save/",
            {"primary": body["primary_hex"], "file": SimpleUploadedFile("green.png", green)},
        )
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["label"], "Acme Logo")
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, body["primary_hex"])

        settings = self.olive.get("/settings/").content.decode()
        self.assertNotIn(">Acme Logo<", settings)
        self.assertNotIn('id="display-palette"', settings)
        self.assertIn('id="appearance"', settings)
        self.assertIn('data-logo-palette="1"', settings)
        self.assertIn('data-logo-theme="1"', settings)

        preferences = self.olive.post("/settings/moab/preferences", json.dumps({"values": {"display_theme": "logo"}}), content_type="application/json")
        self.assertNotIn("display_theme", preferences.json()["preferences"])

        globex, gina, root = self.w.second_tenant()
        LogoTheme.objects.create(tenant=globex, primary="#ff00aa", light={"accent": "oklch(40% 0.2 330)"}, dark={"accent": "oklch(80% 0.1 330)"})
        acme_settings = self.olive.get("/settings/").content.decode()
        self.assertNotIn("Globex Logo", acme_settings)
        self.assertNotIn("#ff00aa", acme_settings)
        self.assertNotIn(">Acme Logo<", acme_settings)
        company = self.olive.get(self.record).content.decode()
        self.assertIn(">Acme Logo<", company)
        self.assertNotIn("Globex Logo", company)
        self.assertNotIn("#ff00aa", company)

        again = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#2244cc"}), content_type="application/json")
        self.assertEqual(again.status_code, 200, again.content)
        self.assertEqual(LogoTheme.objects.filter(tenant=self.w.acme).count(), 1)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")

        removed = self.olive.post(self.record + "logo/remove/")
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertTrue(LogoTheme.objects.filter(tenant=globex).exists())
        self.assertNotIn("Acme Logo", self.olive.get("/settings/").content.decode())

    def test_a_gray_file_does_not_replace_a_saved_theme(self):
        self._save_logo((46, 140, 30, 255))
        refused = self.olive.post(
            self.record + "logo/save/",
            {"primary": "#777777", "file": SimpleUploadedFile("gray.png", png((140, 140, 140, 255)))},
        )
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")
        ignored = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#777777"}), content_type="application/json")
        self.assertEqual(ignored.status_code, 200, ignored.content)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")

    def test_logo_is_not_a_personal_preference(self):
        before = self.olive.post("/settings/moab/preferences", json.dumps({"values": {"display_theme": "logo", "theme": "dark"}}), content_type="application/json")
        self.assertEqual(before.json()["preferences"].get("theme"), "dark")
        self.assertNotIn("display_theme", before.json()["preferences"])

    def _save_logo(self, pixel, name="logo.png"):
        payload = png(pixel)
        saved = self.olive.post(self.record + "logo/save/", {"primary": "#2244cc", "file": SimpleUploadedFile(name, payload)})
        self.assertEqual(saved.status_code, 200, saved.content)
        logo = tenancy.tenant_logo(self.w.acme)
        self.assertEqual(saved.json()["logo"], logo)
        self.assertTrue(logo.startswith("/tenant-logo/?v="))
        return payload

    def test_save_stores_the_logo_and_preview_does_not(self):
        green = png((46, 140, 30, 255))
        uploaded = self.olive.post(self.record + "logo/", {"file": SimpleUploadedFile("green.png", green)})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        self.assertEqual(TenantLogo.objects.count(), 0)
        self.assertEqual(self.olive.get("/tenant-logo/").status_code, 404)
        self.assertIsNone(tenancy.tenant_logo(self.w.acme))

        stored = self._save_logo((46, 140, 30, 255), "green.png")
        self.assertEqual(TenantLogo.objects.get(tenant=self.w.acme).content, stored)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")
        first = tenancy.tenant_logo(self.w.acme)
        self.assertTrue(first.startswith("/tenant-logo/?v="))
        image = self.olive.get(first)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertEqual(image.content, stored)
        page = self.olive.get(self.record).content.decode()
        self.assertIn("Delete light-mode logo", page)
        self.assertNotIn("Palette primary", page)
        self.assertNotIn('id="logo-primary"', page)

        replaced = self._save_logo((20, 80, 180, 255), "blue.png")
        self.assertEqual(TenantLogo.objects.filter(tenant=self.w.acme).count(), 1)
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)
        self.assertNotEqual(tenancy.tenant_logo(self.w.acme), first)
        self.assertEqual(self.olive.get("/tenant-logo/").content, replaced)

        globex, _, _ = self.w.second_tenant()
        other = png((255, 0, 170, 255))
        derived = core.derive_logo(other)
        core.save_generated_logo(globex, derived["primary_hex"], derived["light"], derived["dark"], other)
        self.assertNotEqual(tenancy.tenant_logo(globex), tenancy.tenant_logo(self.w.acme))
        served = self.olive.get("/tenant-logo/").content
        self.assertEqual(served, replaced)
        self.assertNotEqual(served, other)

        current = tenancy.tenant_logo(self.w.acme)
        kept = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#115533"}), content_type="application/json")
        self.assertEqual(kept.status_code, 200, kept.content)
        self.assertEqual(kept.json()["logo"], current)
        self.assertEqual(tenancy.tenant_logo(self.w.acme), current)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#1450b4")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)

        refused = self.olive.post(
            self.record + "logo/save/",
            {"primary": "#226622", "file": SimpleUploadedFile("gray.png", png((140, 140, 140, 255)))},
        )
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#1450b4")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)

        removed = self.olive.post(self.record + "logo/remove/")
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertIsNone(tenancy.tenant_logo(self.w.acme))
        self.assertEqual(self.olive.get("/tenant-logo/").status_code, 404)
        self.assertTrue(TenantLogo.objects.filter(tenant=globex).exists())
        self.assertNotContains(self.olive.get(self.record), "Delete light-mode logo")

    def test_agora_app_reads_the_shell_theme_and_saves_or_removes_the_logo(self):
        for table in ("core_logotheme", "core_tenantlogo"):
            self.assertEqual(relation_grants(table)["agora_app"], set(DML))
            sequence = f"{table}_id_seq"
            self.assertEqual(expected_grants("public", sequence, "S", "public", table)["agora_app"], {"USAGE"})

        with connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            superuser = cursor.fetchone()[0]
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'agora_app'")
            if cursor.fetchone() is None:
                cursor.execute("CREATE ROLE agora_app NOLOGIN")
            if not superuser:
                cursor.execute("GRANT agora_app TO CURRENT_USER")
            for table in ("tenancy_tenant", "core_logotheme", "core_tenantlogo"):
                privileges = ", ".join(sorted(relation_grants(table)["agora_app"]))
                cursor.execute(sql.SQL("REVOKE ALL ON TABLE public.{} FROM PUBLIC").format(sql.Identifier(table)))
                cursor.execute(sql.SQL("GRANT {} ON TABLE public.{} TO agora_app").format(sql.SQL(privileges), sql.Identifier(table)))
            for table in ("core_logotheme", "core_tenantlogo"):
                sequence = f"{table}_id_seq"
                cursor.execute(sql.SQL("REVOKE ALL ON SEQUENCE public.{} FROM PUBLIC").format(sql.Identifier(sequence)))
                cursor.execute(sql.SQL("GRANT USAGE ON SEQUENCE public.{} TO agora_app").format(sql.Identifier(sequence)))
            cursor.execute("SAVEPOINT runtime_role")
            try:
                from apps.console.logo_theme import remove, save_logo

                cursor.execute("SET ROLE agora_app")
                self.assertEqual(shell_logo(None)["logo_theme_label"], "")
                save_logo(self.w.acme, png((46, 140, 30, 255)))
                rendered = shell_logo(None)
                self.assertEqual(rendered["logo_theme_label"], "Acme Logo")
                self.assertIn('data-logo-palette="1"', rendered["logo_theme_css"])
                self.assertTrue(tenancy.tenant_logo(self.w.acme).startswith("/tenant-logo/?v="))
                remove(self.w.acme)
                cleared = shell_logo(None)
                self.assertEqual(cleared["logo_theme_css"], "")
                self.assertEqual(cleared["logo_theme_label"], "")
                self.assertEqual(cleared["tenant_palette"], "junglestem")
                self.assertFalse(cleared["tenant_logo_palette"])
                self.assertIsNone(tenancy.tenant_logo(self.w.acme))
                cursor.execute("RESET ROLE")
            except Exception:
                cursor.execute("ROLLBACK TO SAVEPOINT runtime_role")
                raise

    def test_slot_saves_derive_the_light_logo_and_fall_back_to_dark(self):
        white = png((255, 255, 255, 255))
        blue = png((20, 80, 180, 255))
        green = png((46, 140, 30, 255))
        neutral = self.olive.post(
            f"{self.record}logo/light/",
            {"file": SimpleUploadedFile("white.png", white), "primary": "#ff00aa"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(neutral.status_code, 200)
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertNotContains(neutral, "Palette primary")
        self._slot("light", green, "green.png")
        both = self._slot("dark", blue, "blue.png")
        self.assertEqual(both.status_code, 200)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")
        self.assertNotContains(both, "Palette primary")
        dark_only = self._clear_slot("light")
        self.assertEqual(dark_only.status_code, 200)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#1450b4")
        kept = self._slot("light", white, "white.png")
        self.assertEqual(kept.status_code, 200)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#1450b4")
        gone = self._clear_slot("dark")
        self.assertEqual(gone.status_code, 200)
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertEqual(self.olive.get("/tenant-logo/?mode=light").content, white)

    def test_slot_response_carries_the_resolved_palette(self):
        """A slot response names the palette the shell should wear, including the fallback."""
        self.w.acme.theme = "logo"
        self.w.acme.save(update_fields=["theme"])
        green = png((46, 140, 30, 255))
        blue = png((20, 80, 180, 255))
        added = self._slot("light", green, "green.png")
        green_css = core.theme_css(
            LogoTheme.objects.get(tenant=self.w.acme).light,
            LogoTheme.objects.get(tenant=self.w.acme).dark,
        )
        body = added.content.decode()
        self.assertIn('data-logo-palette-sync', body)
        self.assertIn('data-palette="junglestem"', body)
        self.assertIn('data-logo-palette="1"', body)
        self.assertIn('data-logo-theme="1"', body)
        self.assertIn(f'<div data-logo-theme-sync hidden>{escape(green_css)}</div>', body)
        self.assertIn('value="logo" selected', body)

        replaced = self._slot("light", blue, "blue.png")
        blue_css = core.theme_css(
            LogoTheme.objects.get(tenant=self.w.acme).light,
            LogoTheme.objects.get(tenant=self.w.acme).dark,
        )
        self.assertNotEqual(blue_css, green_css)
        replaced_body = replaced.content.decode()
        self.assertIn(f'<div data-logo-theme-sync hidden>{escape(blue_css)}</div>', replaced_body)
        self.assertNotIn(escape(green_css), replaced_body)
        self.assertIn('data-logo-palette="1"', replaced_body)

        cleared = self._clear_slot("light")
        cleared_body = cleared.content.decode()
        self.assertIn('data-palette="junglestem"', cleared_body)
        self.assertNotIn('data-logo-palette="1"', cleared_body)
        self.assertNotIn('data-logo-theme="1"', cleared_body)
        self.assertIn('<div data-logo-theme-sync hidden></div>', cleared_body)
        self.assertIn('value="junglestem" selected', cleared_body)
        self.w.acme.refresh_from_db()
        self.assertEqual(self.w.acme.theme, "junglestem")

        self.w.acme.theme = "elevation"
        self.w.acme.save(update_fields=["theme"])
        kept = self._slot("light", blue, "blue.png")
        kept_body = kept.content.decode()
        sync = kept_body.split('data-logo-palette-sync', 1)[1].split(">", 1)[0]
        self.assertIn('data-palette="elevation"', sync)
        self.assertNotIn("data-logo-palette", sync)
        self.assertIn('data-logo-theme="1"', sync)
        self.assertIn('value="elevation" selected', kept_body)

    def test_saved_palettes_are_rewritten_from_the_stored_logo(self):
        import importlib

        from django.apps import apps as django_apps

        derive_saved_palettes = importlib.import_module(
            "apps.core.migrations.0007_derive_saved_logo_palettes"
        ).derive_saved_palettes

        TenantLogo.objects.create(tenant=self.w.acme, content=png((46, 140, 30, 255)), dark_content=b"")
        LogoTheme.objects.create(
            tenant=self.w.acme, primary="#2244cc",
            light={"accent": "oklch(40% 0.1 140)", "logo-plate": "#000000"},
            dark={"accent": "oklch(80% 0.1 140)", "logo-plate": "#000000"},
        )
        globex, _, _ = self.w.second_tenant()
        TenantLogo.objects.create(tenant=globex, content=b"", dark_content=png((20, 80, 180, 255)))
        LogoTheme.objects.create(
            tenant=globex, primary="#ff00aa",
            light={"accent": "x", "logo-plate": "#ffffff"},
            dark={"accent": "y", "logo-plate": "#ffffff"},
        )
        bare, _, _ = self.w.second_tenant("initech", "ian@initech.example")
        LogoTheme.objects.create(
            tenant=bare, primary="#112233",
            light={"logo-plate": "#000000"}, dark={"logo-plate": "#000000"},
        )

        class Schema:
            class connection:
                alias = "default"

        derive_saved_palettes(django_apps, Schema())
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2e8c1e")
        globex_theme = LogoTheme.objects.get(tenant=globex)
        self.assertEqual(globex_theme.primary, "#1450b4")
        self.assertEqual(globex_theme.light["logo-plate"], "#ffffff")
        self.assertFalse(LogoTheme.objects.filter(tenant=bare).exists())
        self.assertTrue(TenantLogo.objects.filter(tenant=self.w.acme).exists())


class ThemeAliasTests(RealCommitTestCase):
    """Production routes the tenant through agora_app and leaves default dummy.

    A bare transaction.atomic() in the theme view opens default and 500s before the
    save. The one-connection test suite never takes that path, which is why the
    fragment tests stayed green while the owner could not change the theme.
    """

    def test_theme_post_commits_on_the_agora_alias(self):
        from django.db import connections

        world = testkit.World()
        olive = signed_in("olive@acme.example")
        record = f"/organizations/companies/{world.acme_root.pk}/theme/"
        added = "agora_app" not in connections.databases
        connections.databases["agora_app"] = {**connections.databases["default"]}
        # The guard is closed over this class. A second alias to the same database
        # is allowed only for this post; the shared parent set stays untouched.
        case = type(self)
        allowed = case.databases
        case.databases = set(allowed) | {"agora_app"}
        try:
            with override_settings(AGORA_DB_ALIAS="agora_app"):
                applied = olive.post(record, {"theme": "signal"}, HTTP_HX_REQUEST="true")
        finally:
            del case.databases
            if "agora_app" in connections:
                connections["agora_app"].close()
            if added:
                connections.databases.pop("agora_app", None)
        self.assertEqual(applied.status_code, 200, applied.content[:800])
        self.assertContains(applied, 'data-palette="signal"')
        self.assertNotContains(applied, "<html")
        world.acme.refresh_from_db()
        self.assertEqual(world.acme.theme, "signal")


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome are required")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class LogoThemeBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_each_offered_theme_restyles_the_page_without_a_reload(self):
        """Each offered theme, including the deployment logo palette, restyles the shell and survives reload and navigation."""
        from pathlib import Path

        from playwright.sync_api import expect, sync_playwright

        from apps.core import themes

        world = testkit.World()
        world.acme.name = "jungleSTEM"
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["name", "slug"])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        brand = (Path(__file__).resolve().parents[3] / "apps/core/static/core/img/junglestem-logo.png").read_bytes()
        record = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/"
        companies = f"{self.live_server_url}/organizations/companies/"
        accents = {
            "junglestem": "#2e5e1a",
            "signal": "#9a3412",
            "elevation": "#0b57d0",
            "kind": "#2a2a26",
            themes.LOGO: core.derive_logo(brand)["light"]["accent"],
        }
        page_backgrounds = {
            "junglestem": "rgb(250, 249, 245)",
            "signal": "rgb(246, 241, 234)",
            "elevation": "rgb(244, 246, 248)",
            "kind": "rgb(247, 247, 246)",
        }
        offered = themes.offer_ids(world.acme.slug, logo_available=True)
        self.assertIn(themes.LOGO, offered)
        self.assertEqual(set(offered), set(accents))
        labels = {theme_id: themes.CATALOG[theme_id] or core.theme_label(world.acme.name) for theme_id in offered}
        # The page opens on jungleSTEM. Visit every other offer, then jungleSTEM again, so persistence
        # is checked after a real change for each theme rather than only for the theme the page started on.
        sequence = [theme_id for theme_id in offered if theme_id != themes.FALLBACK]
        sequence.append(themes.FALLBACK)

        def worn_accent(page):
            return page.evaluate(
                """() => getComputedStyle(document.querySelector(".app-signed-in")).getPropertyValue("--accent").trim()"""
            )

        def expect_shell(page, theme_id):
            palette, logo_on = themes.present(theme_id)
            expect(page.locator("html")).to_have_attribute("data-palette", palette)
            if logo_on:
                expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
            else:
                expect(page.locator("html")).not_to_have_attribute("data-logo-palette", "1")
            self.assertEqual(worn_accent(page), accents[theme_id], labels[theme_id])
            expect(page.locator(".shell-sidebar")).to_have_css("background-color", "rgb(255, 255, 255)")
            expect(page.locator(".app-signed-in")).to_have_css("background-color", page_backgrounds[palette])

        def expect_selected(page, theme_id):
            expect(page.locator("#tenant-theme")).to_have_value(theme_id)
            expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text(labels[theme_id])
            expect_shell(page, theme_id)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                # Tall enough that every offered option sits in the fixed menu without the page scroll
                # that repositions that menu under the pointer.
                page = browser.new_page(viewport={"width": 1280, "height": 1400})
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(record)
                page.evaluate("() => window.AgoraTheme.set('light')")
                expect(page.locator("#tenant-theme")).to_have_value(themes.FALLBACK)
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "junglestem-logo.png", "mimeType": "image/png", "buffer": brand,
                })
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(1)
                option_values = page.locator("#tenant-theme option").evaluate_all(
                    "options => options.map(option => option.value)"
                )
                self.assertEqual(tuple(option_values), offered)
                expect_selected(page, themes.FALLBACK)
                for theme_id in sequence:
                    page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                    page.get_by_role("option", name=labels[theme_id], exact=True).click()
                    expect_selected(page, theme_id)
                    page.reload()
                    expect_selected(page, theme_id)
                    page.goto(companies)
                    expect_shell(page, theme_id)
                    page.goto(record)
                    expect_selected(page, theme_id)
            finally:
                browser.close()
        world.acme.refresh_from_db()
        self.assertEqual(world.acme.theme, themes.FALLBACK)

    def test_a_theme_picked_while_a_logo_post_is_in_flight_is_the_theme_that_is_saved(self):
        """A theme change queued behind a logo post saves the owner's pick, not the option the logo swap leaves selected."""
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        record = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/"
        state = {"hold": True, "held": []}
        theme_posts = []

        def route_logo(route):
            request = route.request
            if state["hold"] and request.method == "POST" and request.url.rstrip("/").endswith("/logo/light"):
                state["held"].append(route)
                return
            route.continue_()

        def on_request(request):
            if request.method == "POST" and request.url.rstrip("/").endswith("/theme"):
                theme_posts.append(request.post_data or "")

        def wait_held(page):
            waited = 0
            while not state["held"] and waited < 3000:
                page.wait_for_timeout(50)
                waited += 50
            self.assertEqual(len(state["held"]), 1)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.on("request", on_request)
                page.route("**/logo/**", route_logo)
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(record)
                page.evaluate("() => window.AgoraTheme.set('light')")
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "green.png", "mimeType": "image/png", "buffer": png((46, 140, 30, 255)),
                })
                wait_held(page)
                page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                page.get_by_role("option", name="Signal", exact=True).click()
                page.wait_for_timeout(400)
                self.assertEqual(theme_posts, [])
                expect(page.locator("#tenant-theme")).to_have_value("signal")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("Signal")
                expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")

                page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                page.get_by_role("option", name="Elevation", exact=True).click()
                expect(page.locator("#tenant-theme")).to_have_value("elevation")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("Elevation")
                self.assertEqual(theme_posts, [])

                state["hold"] = False
                response = state["held"][0].fetch()
                state["held"][0].fulfill(response=response)
                self.assertLess(response.status, 400)
                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                expect(page.locator("#tenant-theme")).to_have_value("elevation")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("Elevation")
                worn = page.evaluate(
                    """() => getComputedStyle(document.querySelector(".app-signed-in")).getPropertyValue("--accent").trim()"""
                )
                self.assertEqual(worn, "#0b57d0")
                self.assertTrue(theme_posts)
                for body in theme_posts:
                    self.assertIn("theme=elevation", body)
                    self.assertNotIn("theme=kind", body)
                    self.assertNotIn("theme=signal", body)
                    self.assertNotIn("theme=junglestem", body)
                page.reload()
                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                expect(page.locator("#tenant-theme")).to_have_value("elevation")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("Elevation")
            finally:
                browser.close()
        world.acme.refresh_from_db()
        self.assertEqual(world.acme.theme, "elevation")

    def test_sidebar_modes_and_collapse_position(self):
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/")
                logo = page.locator(".shell-tenant-logo")
                expect(logo).to_have_count(0)
                expect(page.get_by_role("button", name="Save logos")).to_have_count(0)
                expect(page.get_by_role("button", name="Save theme")).to_have_count(0)
                page.evaluate("() => { window.__logoSlot = 1 }")
                for mode, width, height in (("light", 400, 100), ("dark", 8, 8)):
                    page.locator(f"#logo-slot-{mode} input[type=file]").set_input_files({
                        "name": f"{mode}.png", "mimeType": "image/png", "buffer": png((255, 255, 255, 255), width=width, height=height),
                    })
                    preview = page.locator(f"#logo-slot-{mode} .company-logo-preview img")
                    remove = page.get_by_role("button", name=f"Delete {mode}-mode logo")
                    expect(preview).to_be_visible()
                    expect(remove).to_have_class("abos-delete abos-delete-small")
                    expect(remove).to_have_text("")
                    image_box = preview.bounding_box()
                    self.assertGreaterEqual(remove.bounding_box()["x"], image_box["x"] + image_box["width"])
                    if mode == "light":
                        expect(page.get_by_text("The supplied logo may be hard to read in light mode.")).to_be_visible()
                        expect(logo).to_have_count(1)
                        fallback = logo.locator("img")
                        expect(fallback).to_have_count(1)
                        expect(logo.locator(".shell-logo-light, .shell-logo-dark")).to_have_count(0)
                        self.assertNotIn("mode=", fallback.get_attribute("src"))
                        for theme in ("light", "dark"):
                            page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
                            expect(fallback).to_be_visible()
                    else:
                        expect(logo.locator("img")).to_have_count(2)
                        self.assertIn("mode=light", logo.locator(".shell-logo-light").get_attribute("src"))
                        self.assertIn("mode=dark", logo.locator(".shell-logo-dark").get_attribute("src"))
                        for theme, shown, hidden in (
                            ("light", ".shell-logo-light", ".shell-logo-dark"),
                            ("dark", ".shell-logo-dark", ".shell-logo-light"),
                        ):
                            page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
                            expect(logo.locator(shown)).to_be_visible()
                            expect(logo.locator(hidden)).to_be_hidden()
                expect(page.get_by_text("227 by 37.52 px", exact=False)).to_be_visible()
                self.assertEqual(page.evaluate("() => window.__logoSlot"), 1)
                page.reload()
                self.assertEqual(227, logo.evaluate("""element => {
                    const style = getComputedStyle(element);
                    return element.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                }"""))
                for mode, dimensions in (("light", (150.08, 37.52)), ("dark", (8, 8))):
                    page.evaluate("(mode) => document.documentElement.dataset.theme = mode", mode)
                    image = logo.locator(f".shell-logo-{mode}")
                    expect(image).to_be_visible()
                    box = image.bounding_box()
                    self.assertAlmostEqual(dimensions[0], box["width"], delta=0.05)
                    self.assertAlmostEqual(dimensions[1], box["height"], delta=0.05)
                    self.assertEqual(logo.evaluate("(element) => getComputedStyle(element).backgroundColor"), "rgba(0, 0, 0, 0)")
                    collapse = page.locator("#shell-collapse")
                    top = collapse.bounding_box()["y"]
                    collapse.click()
                    expect(logo).to_be_hidden()
                    self.assertEqual(top, collapse.bounding_box()["y"])
                    collapse.click()
                page.evaluate("() => { window.__logoSlot = 1 }")
                for mode in ("light", "dark"):
                    page.get_by_role("button", name=f"Delete {mode}-mode logo").click()
                    page.get_by_role("dialog").get_by_role("button", name="Delete logo", exact=True).click()
                    expect(page.locator(f"#logo-slot-{mode} .company-logo-preview")).to_have_count(0)
                    if mode == "light":
                        expect(logo).to_have_count(1)
                        expect(logo.locator(".shell-logo-light, .shell-logo-dark")).to_have_count(0)
                        self.assertIn("mode=dark", logo.locator("img").get_attribute("src"))
                        for theme in ("light", "dark"):
                            page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
                            expect(logo.locator("img")).to_be_visible()
                expect(logo).to_have_count(0)
                self.assertEqual(page.evaluate("() => window.__logoSlot"), 1)
                expect(page.get_by_role("button", name="Save logos")).to_have_count(0)
            finally:
                browser.close()

    def test_replacing_or_removing_a_logo_refreshes_the_rendered_palette(self):
        """A saved Logo palette updates in place, and removing the last file falls back without a reload."""
        from pathlib import Path

        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        world.acme.name = "jungleSTEM"
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["name", "slug"])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        brand = (Path(__file__).resolve().parents[3] / "apps/core/static/core/img/junglestem-logo.png").read_bytes()
        blue = png((20, 80, 180, 255))
        brand_accent = core.derive_logo(brand)["light"]["accent"]
        blue_accent = core.derive_logo(blue)["light"]["accent"]
        record = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/"

        def worn(page, token):
            return page.evaluate(
                """(token) => {
                    const link = document.querySelector('.shell-navigation a.shell-link[aria-current="page"]');
                    const probe = document.createElement("span");
                    probe.style.color = token;
                    link.appendChild(probe);
                    const resolved = getComputedStyle(probe).color;
                    probe.remove();
                    return { worn: getComputedStyle(link).color, resolved };
                }""",
                token,
            )

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(record)
                page.evaluate("() => window.AgoraTheme.set('light')")
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "junglestem-logo.png", "mimeType": "image/png", "buffer": brand,
                })
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                page.locator("#tenant-theme").select_option("logo")
                page.evaluate("() => window.AgoraTheme.set('light')")
                expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
                expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
                brand_worn = worn(page, brand_accent)
                self.assertEqual(brand_worn["worn"], brand_worn["resolved"], brand_accent)
                stock = worn(page, "#2e5e1a")
                self.assertNotEqual(brand_worn["worn"], stock["resolved"])
                page.evaluate("() => { window.__logoSlot = 1 }")

                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "blue.png", "mimeType": "image/png", "buffer": blue,
                })
                page.wait_for_function(
                    """(accent) => {
                        const node = document.getElementById("logo-theme");
                        return Boolean(node && node.textContent.includes(accent));
                    }""",
                    arg=blue_accent,
                )
                expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
                blue_worn = worn(page, blue_accent)
                self.assertEqual(blue_worn["worn"], blue_worn["resolved"], blue_accent)
                self.assertNotEqual(blue_worn["worn"], brand_worn["worn"])
                self.assertEqual(page.evaluate("() => window.__logoSlot"), 1)

                page.get_by_role("button", name="Delete light-mode logo").click()
                page.get_by_role("dialog").get_by_role("button", name="Delete logo", exact=True).click()
                expect(page.locator("#logo-slot-light .company-logo-preview")).to_have_count(0)
                expect(page.locator("#tenant-theme")).to_have_value("junglestem")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("jungleSTEM")
                self.assertIsNone(page.locator("html").get_attribute("data-logo-palette"))
                self.assertIsNone(page.locator("html").get_attribute("data-logo-theme"))
                expect(page.locator("#logo-theme")).to_have_count(0)
                fallback = worn(page, "#2e5e1a")
                self.assertEqual(fallback["worn"], fallback["resolved"])
                self.assertNotEqual(fallback["worn"], blue_worn["worn"])
                self.assertEqual(page.evaluate("() => window.__logoSlot"), 1)
            finally:
                browser.close()

    def test_theme_applies_without_navigation_and_survives_logo_slot_actions(self):
        """An applied theme persists across logo slot actions and navigation."""
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        record = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(record)
                theme = page.locator("#tenant-theme")
                trigger = page.locator("#tenant-theme-form .abos-dropdown-value")
                expect(theme).to_have_value("junglestem")
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)
                page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                page.evaluate("window.themeDocumentMarker = true")
                page.get_by_role("option", name="Elevation", exact=True).click()
                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                self.assertTrue(page.evaluate("window.themeDocumentMarker"))
                page.route("**/theme/", lambda route: route.fulfill(status=500))
                page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                with page.expect_response(lambda response: response.url.endswith("/theme/")):
                    page.get_by_role("option", name="jungleSTEM", exact=True).click()
                expect(theme).to_have_value("elevation")
                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                page.unroute("**/theme/")
                expect(theme).to_have_value("elevation")
                expect(trigger).to_have_text("Elevation")

                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "notes.txt", "mimeType": "text/plain", "buffer": b"not a png",
                })
                expect(page.get_by_text("That file is not a PNG logo.")).to_be_visible()
                expect(page.locator("#company-logos.htmx-settling")).to_have_count(0)
                expect(theme).to_have_value("elevation")
                expect(trigger).to_have_text("Elevation")
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)

                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "green.png", "mimeType": "image/png", "buffer": png((46, 140, 30, 255)),
                })
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(1)
                expect(theme).to_have_value("elevation")
                expect(trigger).to_have_text("Elevation")
                page.locator("#tenant-theme-form .abos-dropdown-trigger").click()
                expect(page.get_by_role("option", name="Acme Logo", exact=True)).to_be_visible()
                expect(page.get_by_role("option", name="Elevation", exact=True)).to_have_attribute("aria-selected", "true")
                page.keyboard.press("Escape")

                page.get_by_role("button", name="Delete light-mode logo").click()
                page.get_by_role("dialog").get_by_role("button", name="Delete logo", exact=True).click()
                expect(page.locator("#logo-slot-light .company-logo-preview")).to_have_count(0)
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)
                expect(theme).to_have_value("elevation")
                expect(trigger).to_have_text("Elevation")

                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                expect(page.locator("#tenant-theme")).to_have_value("elevation")
                expect(page.locator("#tenant-theme-form .abos-dropdown-value")).to_have_text("Elevation")
                page.goto(f"{self.live_server_url}/organizations/companies/")
                page.goto(record)
                expect(page.locator("html")).to_have_attribute("data-palette", "elevation")
                expect(theme).to_have_value("elevation")
            finally:
                browser.close()
        world.acme.refresh_from_db()
        self.assertEqual(world.acme.theme, "elevation")

    def test_a_second_slot_action_during_a_slow_upload_is_applied(self):
        """A dark-mode choice or remove while the light-mode post is held is sent after it, not dropped."""
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        light = png((255, 255, 255, 255), width=400, height=100)
        dark = png((8, 8, 8, 255), width=8, height=8)
        replaced = png((20, 80, 180, 255), width=400, height=100)
        state = {"hold_light": True, "held": []}
        posts = []

        def route_logo(route):
            request = route.request
            if request.method == "POST" and "/logo/" in request.url:
                posts.append(request.url.split("?")[0])
            if state["hold_light"] and request.method == "POST" and request.url.rstrip("/").endswith("/logo/light"):
                state["held"].append(route)
                return
            route.continue_()

        def wait_held(page, count):
            waited = 0
            while len(state["held"]) < count and waited < 3000:
                page.wait_for_timeout(50)
                waited += 50
            return len(state["held"])

        def release(route):
            response = route.fetch()
            route.fulfill(response=response)
            self.assertLess(response.status, 400)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.route("**/logo/**", route_logo)
                page.goto(f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/")
                page.evaluate("() => { window.__logoSlot = 1 }")
                pending = page.locator("#company-logo-pending")
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "light.png", "mimeType": "image/png", "buffer": light,
                })
                self.assertEqual(wait_held(page, 1), 1)
                page.locator("#logo-slot-dark input[type=file]").set_input_files({
                    "name": "dark.png", "mimeType": "image/png", "buffer": dark,
                })
                expect(pending).to_have_text("Dark-mode logo is waiting to upload.")
                self.assertEqual(posts, [f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/logo/light/"])
                release(state["held"][0])
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                expect(page.locator("#logo-slot-dark .company-logo-preview img")).to_be_visible()
                expect(pending).to_be_hidden()
                dark_url = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/logo/dark/"
                self.assertEqual(posts.count(dark_url), 1)
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": "replaced.png", "mimeType": "image/png", "buffer": replaced,
                })
                self.assertEqual(wait_held(page, 2), 2)
                page.get_by_role("button", name="Delete dark-mode logo").click()
                page.get_by_role("dialog").get_by_role("button", name="Delete logo", exact=True).click()
                expect(pending).to_have_text("Dark-mode logo is waiting to be removed.")
                self.assertFalse(any(url.rstrip("/").endswith("/logo/dark/remove") for url in posts))
                release(state["held"][1])
                expect(page.locator("#logo-slot-dark .company-logo-preview")).to_have_count(0)
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                expect(pending).to_be_hidden()
                self.assertEqual(sum(url.rstrip("/").endswith("/logo/dark/remove") for url in posts), 1)
                self.assertEqual(page.evaluate("() => window.__logoSlot"), 1)
            finally:
                browser.close()
        stored = TenantLogo.objects.get(tenant=world.acme)
        self.assertEqual(bytes(stored.content), replaced)
        self.assertEqual(bytes(stored.dark_content), b"")

    def _compare_rendered_pair(self, use_brand_logo):
        """jungleSTEM and Logo share rendered Plaid geometry. A different logo changes color only."""
        from pathlib import Path

        from django.urls import reverse
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        if use_brand_logo:
            world.acme.name = "jungleSTEM"
            world.acme.slug = "junglestem"
            world.acme.save(update_fields=["name", "slug"])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        if use_brand_logo:
            logo_bytes = (Path(__file__).resolve().parents[3] / "apps/core/static/core/img/junglestem-logo.png").read_bytes()
            upload_name = "junglestem-logo.png"
        else:
            logo_bytes = png((20, 80, 180, 255))
            upload_name = "blue.png"
        record = f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/"
        square = self.live_server_url + reverse("console:partner_integration_detail", args=["square"])
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(record)
                expect(page.get_by_text("Palette primary")).to_have_count(0)
                expect(page.get_by_role("button", name="Save logos")).to_have_count(0)
                page.locator("#logo-slot-light input[type=file]").set_input_files({
                    "name": upload_name, "mimeType": "image/png", "buffer": logo_bytes,
                })
                expect(page.locator("#logo-slot-light .company-logo-preview img")).to_be_visible()
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(1)
                expect(page.get_by_text("Palette primary")).to_have_count(0)

                def measure():
                    page.goto(square)
                    expect(page.locator('abos-dropdown:has(select[name="department"]) .abos-dropdown-trigger')).to_be_visible()
                    page.evaluate("() => document.fonts.ready.then(() => undefined)")
                    return {
                        mode: page.evaluate(
                            """(mode) => {
                              window.AgoraTheme.set(mode);
                              const input = document.querySelector('#partner-integration-detail input[type="password"]');
                              const dropdown = document.querySelector('select[name="department"]').closest("abos-dropdown").querySelector(".abos-dropdown-trigger");
                              const primary = document.createElement("button");
                              primary.className = "primary";
                              primary.textContent = "Apply";
                              dropdown.closest("label").after(primary);
                              const card = document.querySelector("#partner-integration-detail .list-card");
                              const shape = (element) => {
                                const style = getComputedStyle(element);
                                const box = element.getBoundingClientRect();
                                return [box.width, box.height, ...[
                                  "borderTopLeftRadius", "borderTopWidth", "borderTopStyle", "outlineStyle", "outlineWidth",
                                  "outlineOffset", "padding", "fontFamily", "fontSize", "fontWeight", "boxShadow",
                                ].map(name => style[name])];
                              };
                              const resting = [input, dropdown, primary, card].map(shape);
                              const fieldInk = getComputedStyle(input).borderTopColor;
                              const dropdownInk = getComputedStyle(dropdown).borderTopColor;
                              const fill = getComputedStyle(primary).backgroundColor;
                              input.focus();
                              const inputFocus = shape(input);
                              const ink = getComputedStyle(input).borderTopColor;
                              dropdown.focus();
                              const dropdownFocus = shape(dropdown);
                              primary.remove();
                              return {
                                shapes: [...resting, inputFocus, dropdownFocus],
                                ink, fieldInk,
                                labelFontSize: getComputedStyle(dropdown.closest("label")).fontSize,
                                font: getComputedStyle(document.body).fontFamily,
                                dropdownInk, fill,
                              };
                            }""",
                            mode,
                        )
                        for mode in ("light", "dark")
                    }

                stock = measure()
                page.goto(record)
                page.locator("#tenant-theme").select_option("logo")
                expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
                expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
                logo_measured = measure()
                for mode in ("light", "dark"):
                    with self.subTest(mode=mode, brand=use_brand_logo):
                        self.assertEqual(logo_measured[mode]["shapes"], stock[mode]["shapes"])
                        for property_name in ("ink", "fieldInk", "dropdownInk", "font", "labelFontSize"):
                            self.assertEqual(logo_measured[mode][property_name], stock[mode][property_name])
                        self.assertEqual(stock[mode]["labelFontSize"], "14px")
                        self.assertIn("Inter", stock[mode]["font"])
                        if mode == "light":
                            self.assertEqual(stock[mode]["fieldInk"], "rgb(201, 196, 184)")
                            self.assertEqual(stock[mode]["ink"], "rgb(24, 24, 25)")
                            self.assertEqual(stock[mode]["dropdownInk"], stock[mode]["fieldInk"])
                        else:
                            self.assertEqual(stock[mode]["fieldInk"], "rgb(102, 102, 101)")
                            self.assertEqual(stock[mode]["ink"], "rgb(248, 246, 240)")
                        input_shape, dropdown, primary, _, input_focus, dropdown_focus = stock[mode]["shapes"]
                        self.assertEqual(input_shape[1:4], [48, "6px", "1px"])
                        self.assertEqual(dropdown[1:4], [40, "6px", "1px"])
                        self.assertEqual(primary[1:3], [40, "6px"])
                        self.assertEqual(input_focus[3:6], ["2px", "solid", "none"])
                        self.assertEqual(dropdown_focus[1:4], [40, "6px", "1px"])
                        if not use_brand_logo:
                            self.assertNotEqual(logo_measured[mode]["fill"], stock[mode]["fill"])
            finally:
                browser.close()
        self.assertEqual(
            LogoTheme.objects.get(tenant=world.acme).primary,
            "#8dc63f" if use_brand_logo else "#1450b4",
        )

    def test_junglestem_logo_shares_rendered_plaid_shapes(self):
        self._compare_rendered_pair(use_brand_logo=True)

    def test_blue_logo_changes_rendered_color_only(self):
        self._compare_rendered_pair(use_brand_logo=False)
