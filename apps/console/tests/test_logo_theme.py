"""The tenant owner generates one accent palette from the tenant company's logo."""
import json
import struct
import zlib
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless

from django.conf import settings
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

    def test_variant_upload_advises_without_altering_or_rejecting_neutral_art(self):
        white = png((255, 255, 255, 255))
        brown = png((62, 37, 22, 255))
        self.assertEqual(self.ada.post(self.record, {"dark": SimpleUploadedFile("white.png", white)}).status_code, 404)
        lone = self.olive.post(self.record, {"dark": SimpleUploadedFile("white.png", white)})
        self.assertContains(lone, "hard to read in light mode")
        self.assertContains(lone, "Remove dark-mode logo")
        self.assertNotContains(lone, 'class="shell-logo-dark"')
        both = self.olive.post(self.record, {"light": SimpleUploadedFile("brown.png", brown)})
        self.assertNotContains(both, "hard to read")
        self.assertContains(both, 'class="shell-logo-light"')
        self.assertContains(both, 'class="shell-logo-dark"')
        self.assertEqual(self.olive.get("/tenant-logo/?mode=light").content, brown)
        self.assertEqual(self.olive.get("/tenant-logo/?mode=dark").content, white)
        empty = self.olive.post(self.record, {"remove": ["light", "dark"]})
        self.assertNotContains(empty, 'class="shell-tenant-logo"')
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

    def test_a_primary_only_save_requires_a_saved_logo(self):
        refused = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#226622"}), content_type="application/json")
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json()["error"], "Upload a logo before saving its theme.")
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertNotIn("Acme Logo", self.olive.get("/settings/").content.decode())

        self._save_logo("#226622", (46, 140, 30, 255))
        before = tenancy.tenant_logo(self.w.acme)
        adjusted = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#2244cc"}), content_type="application/json")
        self.assertEqual(adjusted.status_code, 200, adjusted.content)
        self.assertEqual(adjusted.json()["logo"], before)
        self.assertEqual(tenancy.tenant_logo(self.w.acme), before)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2244cc")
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
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2244cc")

        removed = self.olive.post(self.record + "logo/remove/")
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertTrue(LogoTheme.objects.filter(tenant=globex).exists())
        self.assertNotIn("Acme Logo", self.olive.get("/settings/").content.decode())

    def test_a_gray_adjustment_does_not_replace_a_saved_theme(self):
        self._save_logo("#226622", (46, 140, 30, 255))
        adjusted = self.olive.post(self.record + "logo/derive/", json.dumps({"primary": "#777777"}), content_type="application/json")
        self.assertEqual(adjusted.status_code, 400)
        self.assertIn("too close to gray", adjusted.json()["error"])
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#226622")
        refused = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#777777"}), content_type="application/json")
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#226622")

    def test_logo_is_not_a_personal_preference(self):
        before = self.olive.post("/settings/moab/preferences", json.dumps({"values": {"display_theme": "logo", "theme": "dark"}}), content_type="application/json")
        self.assertEqual(before.json()["preferences"].get("theme"), "dark")
        self.assertNotIn("display_theme", before.json()["preferences"])

    def _save_logo(self, primary, pixel, name="logo.png"):
        payload = png(pixel)
        saved = self.olive.post(self.record + "logo/save/", {"primary": primary, "file": SimpleUploadedFile(name, payload)})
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

        adjusted = self.olive.post(self.record + "logo/derive/", json.dumps({"primary": "#2244cc"}), content_type="application/json")
        self.assertEqual(adjusted.status_code, 200, adjusted.content)
        self.assertEqual(TenantLogo.objects.count(), 0)

        stored = self._save_logo("#2244cc", (46, 140, 30, 255), "green.png")
        self.assertEqual(TenantLogo.objects.get(tenant=self.w.acme).content, stored)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#2244cc")
        first = tenancy.tenant_logo(self.w.acme)
        self.assertTrue(first.startswith("/tenant-logo/?v="))
        image = self.olive.get(first)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image["Content-Type"], "image/png")
        self.assertEqual(image.content, stored)
        page = self.olive.get(self.record).content.decode()
        self.assertIn("Remove light-mode logo", page)
        self.assertIn('value="#2244cc"', page)

        replaced = self._save_logo("#3366aa", (20, 80, 180, 255), "blue.png")
        self.assertEqual(TenantLogo.objects.filter(tenant=self.w.acme).count(), 1)
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)
        self.assertNotEqual(tenancy.tenant_logo(self.w.acme), first)
        self.assertEqual(self.olive.get("/tenant-logo/").content, replaced)

        globex, _, _ = self.w.second_tenant()
        other = png((255, 0, 170, 255))
        core.save_generated_logo(globex, "#ff00aa", {"accent": "oklch(40% 0.2 330)"}, {"accent": "oklch(80% 0.1 330)"}, other)
        self.assertNotEqual(tenancy.tenant_logo(globex), tenancy.tenant_logo(self.w.acme))
        served = self.olive.get("/tenant-logo/").content
        self.assertEqual(served, replaced)
        self.assertNotEqual(served, other)

        current = tenancy.tenant_logo(self.w.acme)
        kept = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#115533"}), content_type="application/json")
        self.assertEqual(kept.status_code, 200, kept.content)
        self.assertEqual(kept.json()["logo"], current)
        self.assertEqual(tenancy.tenant_logo(self.w.acme), current)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#115533")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)

        refused = self.olive.post(
            self.record + "logo/save/",
            {"primary": "#226622", "file": SimpleUploadedFile("gray.png", png((140, 140, 140, 255)))},
        )
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#115533")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=self.w.acme).content), replaced)

        removed = self.olive.post(self.record + "logo/remove/")
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(TenantLogo.objects.filter(tenant=self.w.acme).exists())
        self.assertFalse(LogoTheme.objects.filter(tenant=self.w.acme).exists())
        self.assertIsNone(tenancy.tenant_logo(self.w.acme))
        self.assertEqual(self.olive.get("/tenant-logo/").status_code, 404)
        self.assertTrue(TenantLogo.objects.filter(tenant=globex).exists())
        self.assertNotContains(self.olive.get(self.record), "Remove light-mode logo")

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
                from apps.console.logo_theme import remove, save_primary

                cursor.execute("SET ROLE agora_app")
                self.assertEqual(shell_logo(None)["logo_theme_label"], "")
                save_primary(self.w.acme, "#226622", png((46, 140, 30, 255)))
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


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome are required")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class LogoThemeBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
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
                for mode, width, height in (("light", 400, 100), ("dark", 8, 8)):
                    page.locator(f'input[name="{mode}"]').set_input_files({
                        "name": f"{mode}.png", "mimeType": "image/png", "buffer": png((255, 255, 255, 255), width=width, height=height),
                    })
                page.get_by_role("button", name="Save logos").click()
                expect(page.get_by_text("The supplied logo may be hard to read in light mode.")).to_be_visible()
                expect(page.get_by_text("227 × 56 px", exact=False)).to_be_visible()
                self.assertEqual(227, logo.evaluate("""element => {
                    const style = getComputedStyle(element);
                    return element.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
                }"""))
                for mode, dimensions in (("light", (224, 56)), ("dark", (8, 8))):
                    page.evaluate("(mode) => document.documentElement.dataset.theme = mode", mode)
                    image = logo.locator(f".shell-logo-{mode}")
                    expect(image).to_be_visible()
                    box = image.bounding_box()
                    self.assertEqual(dimensions, (box["width"], box["height"]))
                    self.assertEqual(logo.evaluate("(element) => getComputedStyle(element).backgroundColor"), "rgba(0, 0, 0, 0)")
                    collapse = page.locator("#shell-collapse")
                    top = collapse.bounding_box()["y"]
                    collapse.click()
                    expect(logo).to_be_hidden()
                    self.assertEqual(top, collapse.bounding_box()["y"])
                    collapse.click()
            finally:
                browser.close()
