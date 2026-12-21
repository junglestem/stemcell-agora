"""The tenant owner generates one accent palette from the tenant company's logo."""
import json
import re
import struct
import zlib
from importlib.util import find_spec
from pathlib import Path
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
from apps.core.logo_color import MIN_RATIO, _oklch_srgb, contrast
from apps.core.models import LogoTheme, TenantLogo
from apps.locations import services as locations
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import RealCommitTestCase, member

PW = testkit.PASSWORD


def png(pixel, secondary=None):
    row = bytes(pixel) * 8 if secondary is None else bytes(pixel) * 6 + bytes(secondary) * 2
    raw = bytearray(b"\x00" + row)
    raw = raw * 8
    compressed = zlib.compress(bytes(raw))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 8, 8, 8, 6, 0, 0, 0)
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
        self.assertIn('id="logo-remove">', page)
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
        self.assertIn('id="logo-remove" hidden>', self.olive.get(self.record).content.decode())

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


FETCH_GATE = """
() => {
  const real = window.fetch.bind(window);
  window.__derives = [];
  window.__uploads = [];
  window.__savePrimaries = [];
  window.__holdDerive = false;
  window.__holdUpload = false;
  window.fetch = (url, init) => {
    const target = String(url);
    const method = init && init.method;
    const hold = (bucket) => {
      let release;
      const gate = new Promise(resolve => { release = resolve; });
      const entry = { release };
      entry.done = gate.then(() => real(url, init));
      bucket.push(entry);
      return entry.done;
    };
    if (method === "POST" && window.__holdDerive && target.endsWith("/logo/derive/")) return hold(window.__derives);
    if (method === "POST" && window.__holdUpload && target.endsWith("/logo/")) return hold(window.__uploads);
    if (method === "POST" && target.endsWith("/logo/save/")) {
      const body = init && init.body;
      window.__savePrimaries.push(body instanceof FormData ? body.get("primary") : JSON.parse(body).primary);
    }
    return real(url, init);
  };
}
"""


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome are required for the company-record logo UI")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class LogoThemeBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """The company-record sequences: a rejected replacement saves nothing, and Save follows the latest preview."""

    def _run(self, scenario, prepare=None):
        from playwright.sync_api import expect, sync_playwright

        world = testkit.World()
        if prepare:
            prepare(world)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        logo = (Path(__file__).resolve().parents[3] / "apps/core/static/core/img/junglestem-logo.png").read_bytes()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(f"{self.live_server_url}/organizations/companies/{world.acme_root.pk}/")
                expect(page.locator("#logo-panel")).to_be_visible()
                page.evaluate(FETCH_GATE.strip())
                page.locator("#logo-input").set_input_files({"name": "junglestem-logo.png", "mimeType": "image/png", "buffer": logo})
                expect(page.locator("#logo-results li")).to_have_class("upload-ok")
                expect(page.locator("#logo-primary")).to_have_value("#8dc63f")
                expect(page.locator("#logo-save")).to_be_enabled()
                scenario(page, expect)
                self.assertEqual(errors, [])
            finally:
                browser.close()
        return world, logo

    def test_rejected_replacement_then_save(self):
        """Preview the jungleSTEM logo, choose a grayscale PNG, then Save. The neutral attempt writes nothing."""
        def scenario(page, expect):
            saves = []
            page.on("request", lambda request: saves.append(request.url) if request.method == "POST" and request.url.endswith("/logo/save/") else None)
            page.evaluate("() => { window.__holdUpload = true; }")
            page.locator("#logo-input").set_input_files({"name": "gray.png", "mimeType": "image/png", "buffer": png((140, 140, 140, 255))})
            expect(page.locator("#logo-save")).to_be_disabled()
            was_disabled = page.evaluate("""() => {
              const button = document.getElementById("logo-save");
              const disabled = button.disabled;
              button.disabled = false;
              button.click();
              return disabled;
            }""")
            self.assertTrue(was_disabled)
            self.assertEqual(saves, [])
            page.evaluate("() => window.__uploads[0].release()")
            expect(page.locator("#logo-results li")).to_have_class("upload-error")
            expect(page.locator("#logo-results li")).to_contain_text("no usable color")
            expect(page.locator("#logo-save")).to_be_disabled()
            page.evaluate("""() => {
              const button = document.getElementById("logo-save");
              button.disabled = false;
              button.click();
            }""")
            self.assertEqual(saves, [])

        world, _logo = self._run(scenario)
        self.assertFalse(LogoTheme.objects.filter(tenant=world.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=world.acme).exists())

    def test_rejected_replacement_then_picker_edit_on_an_empty_company(self):
        """Preview, replace with grayscale, then edit the picker. An empty company gains no theme and no logo."""
        def scenario(page, expect):
            saves = []
            page.on("request", lambda request: saves.append(request.url) if request.method == "POST" and request.url.endswith("/logo/save/") else None)
            page.evaluate("""() => {
              const wrapped = window.fetch;
              window.__deriveCount = 0;
              window.fetch = (url, init) => {
                if (init && init.method === "POST" && String(url).endsWith("/logo/derive/")) window.__deriveCount += 1;
                return wrapped(url, init);
              };
            }""")
            page.evaluate("() => { window.__holdUpload = true; }")
            page.locator("#logo-input").set_input_files({"name": "gray.png", "mimeType": "image/png", "buffer": png((140, 140, 140, 255))})
            expect(page.locator("#logo-preview")).to_be_hidden()
            expect(page.locator("#logo-primary")).to_be_disabled()
            expect(page.locator("#logo-restore")).to_be_hidden()
            page.evaluate("""() => {
              const input = document.getElementById("logo-primary");
              input.disabled = false;
              input.value = "#2244cc";
              input.dispatchEvent(new Event("input", { bubbles: true }));
            }""")
            page.evaluate("() => window.__uploads[0].release()")
            expect(page.locator("#logo-results li")).to_have_class("upload-error")
            expect(page.locator("#logo-results li")).to_contain_text("no usable color")
            expect(page.locator("#logo-preview")).to_be_hidden()
            expect(page.locator("#logo-primary")).to_be_disabled()
            expect(page.locator("#logo-save")).to_be_disabled()
            page.evaluate("""() => {
              const input = document.getElementById("logo-primary");
              input.disabled = false;
              input.value = "#115533";
              input.dispatchEvent(new Event("input", { bubbles: true }));
            }""")
            page.evaluate("() => new Promise(resolve => setTimeout(resolve, 350))")
            self.assertEqual(page.evaluate("() => window.__deriveCount"), 0)
            expect(page.locator("#logo-save")).to_be_disabled()
            expect(page.locator("#logo-preview")).to_be_hidden()
            page.evaluate("""() => {
              const button = document.getElementById("logo-save");
              button.disabled = false;
              button.click();
            }""")
            self.assertEqual(saves, [])

        world, _logo = self._run(scenario)
        self.assertFalse(LogoTheme.objects.filter(tenant=world.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=world.acme).exists())

    def test_the_owner_returns_to_the_saved_logo_after_a_rejected_replacement(self):
        """A saved logo stays put. After a gray replacement the picker stays shut until the owner asks for it back."""
        def scenario(page, expect):
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")):
                page.locator("#logo-save").click()
            expect(page.locator("#logo-remove")).to_be_visible()
            page.evaluate("() => { window.__holdUpload = true; }")
            page.locator("#logo-input").set_input_files({"name": "gray.png", "mimeType": "image/png", "buffer": png((140, 140, 140, 255))})
            expect(page.locator("#logo-preview")).to_be_hidden()
            expect(page.locator("#logo-primary")).to_be_disabled()
            expect(page.locator("#logo-restore")).to_be_visible()
            page.evaluate("() => window.__uploads[0].release()")
            expect(page.locator("#logo-results li")).to_have_class("upload-error")
            expect(page.locator("#logo-preview")).to_be_hidden()
            expect(page.locator("#logo-restore")).to_be_visible()
            page.locator("#logo-restore").click()
            expect(page.locator("#logo-preview")).to_be_visible()
            expect(page.locator("#logo-primary")).to_be_enabled()
            expect(page.locator("#logo-primary")).to_have_value("#8dc63f")
            expect(page.locator("#logo-save")).to_be_enabled()
            expect(page.locator("#logo-restore")).to_be_hidden()
            expect(page.locator("#logo-results li")).to_contain_text("saved logo")

        world, logo = self._run(scenario)
        self.assertEqual(LogoTheme.objects.get(tenant=world.acme).primary, "#8dc63f")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=world.acme).content), logo)

    def test_change_primary_and_save_while_derivation_pending(self):
        """Save during a pending derive commits the previewed primary, and a stale derive does not overwrite a newer one."""
        def scenario(page, expect):
            page.evaluate("() => { window.__holdDerive = true; }")
            shell = page.locator("#logo-theme-preview").text_content()
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")) as saved:
                was_disabled = page.evaluate("""() => {
                  const input = document.getElementById("logo-primary");
                  input.value = "#2244cc";
                  input.dispatchEvent(new Event("input", { bubbles: true }));
                  const button = document.getElementById("logo-save");
                  const disabled = button.disabled;
                  button.disabled = false;
                  button.click();
                  return disabled;
                }""")
            self.assertTrue(was_disabled)
            self.assertEqual(page.evaluate("() => window.__savePrimaries"), ["#8dc63f"])
            self.assertEqual(saved.value.json()["primary_hex"], "#8dc63f")
            self.assertEqual(page.locator("#logo-theme-preview").text_content(), shell)
            self.assertEqual(page.locator("#logo-primary").input_value(), "#2244cc")
            page.wait_for_function("() => window.__derives.length === 1")
            page.evaluate("""() => {
              const input = document.getElementById("logo-primary");
              input.value = "#115533";
              input.dispatchEvent(new Event("input", { bubbles: true }));
            }""")
            page.wait_for_function("() => window.__derives.length === 2")
            page.evaluate("() => window.__derives[1].release()")
            expect(page.locator("#logo-primary")).to_have_value("#115533")
            expect(page.locator("#logo-save")).to_be_enabled()
            updated = page.locator("#logo-theme-preview").text_content()
            self.assertNotEqual(updated, shell)
            page.evaluate("() => window.__derives[0].release()")
            page.evaluate("async () => { await window.__derives[0].done; await new Promise(resolve => setTimeout(resolve, 50)); }")
            self.assertEqual(page.locator("#logo-primary").input_value(), "#115533")
            self.assertEqual(page.locator("#logo-theme-preview").text_content(), updated)
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")) as again:
                page.locator("#logo-save").click()
            self.assertEqual(page.evaluate("() => window.__savePrimaries"), ["#8dc63f", "#115533"])
            self.assertEqual(again.value.json()["primary_hex"], "#115533")

        world, logo = self._run(scenario)
        self.assertEqual(LogoTheme.objects.get(tenant=world.acme).primary, "#115533")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=world.acme).content), logo)

    def test_junglestem_tenant_badge_passes_rendered_contrast(self):
        """After saving the jungleSTEM PNG as the logo theme, the sidebar tenant initial clears 4.5:1 in light and dark."""
        def scenario(page, expect):
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")):
                page.locator("#logo-save").click()
            page.evaluate("""() => {
              document.documentElement.dataset.palette = "junglestem";
              document.documentElement.dataset.logoPalette = "1";
            }""")
            expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
            expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
            expect(page.locator(".shell-avatar-tenant")).to_be_visible()

            def badge_pair(theme):
                return page.evaluate(
                    """(theme) => {
                      const html = document.documentElement;
                      if (theme === "dark") html.dataset.theme = "dark";
                      else html.removeAttribute("data-theme");
                      const style = getComputedStyle(document.querySelector(".shell-avatar-tenant"));
                      return {background: style.backgroundColor, color: style.color};
                    }""",
                    theme,
                )

            def rendered_rgb(value):
                match = re.fullmatch(r"oklch\(([\d.]+)\s+([\d.]+)\s+([\d.]+)\)", value)
                self.assertIsNotNone(match, value)
                return _oklch_srgb(float(match.group(1)), float(match.group(2)), float(match.group(3)))

            for appearance in ("light", "dark"):
                pair = badge_pair(appearance)
                ratio = contrast(rendered_rgb(pair["color"]), rendered_rgb(pair["background"]))
                self.assertGreaterEqual(ratio, MIN_RATIO, msg=f"{appearance} tenant badge {pair} ratio={ratio}")

        world, logo = self._run(scenario)
        self.assertEqual(LogoTheme.objects.get(tenant=world.acme).primary, "#8dc63f")
        self.assertEqual(bytes(TenantLogo.objects.get(tenant=world.acme).content), logo)

    def test_the_first_save_offers_the_logo_palette_without_a_reload(self):
        """A jungleSTEM company with no logo gains that palette in the picker as soon as Save succeeds."""
        ada_session = {}

        def prepare(world):
            world.acme.slug = "junglestem"
            world.acme.save(update_fields=["slug"])
            person = member(world.olive, world.acme, "ada@acme.example", (world.acme_root, "agora.tenant_admin"))
            ada = Client()
            ada.force_login(person)
            ada_session["cookie"] = ada.cookies[settings.SESSION_COOKIE_NAME]

        def see(page, expect, logo):
            for path in ("/", "/monitor/analytics/"):
                page.goto(self.live_server_url + path)
                expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
                if logo:
                    expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")
                else:
                    expect(page.locator("html")).not_to_have_attribute("data-logo-palette", "1")

        def scenario(page, expect):
            expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)
            self.assertEqual(
                page.locator("#tenant-theme option").evaluate_all("nodes => nodes.map(node => node.value)"),
                ["junglestem", "signal", "elevation", "kind"],
            )
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")) as saved:
                page.locator("#logo-save").click()
            self.assertEqual(saved.value.json()["label"], "Acme Logo")
            expect(page.locator("#tenant-theme")).to_have_value("junglestem")
            option = page.locator('#tenant-theme option[value="logo"]')
            expect(option).to_have_count(1)
            expect(option).to_have_text("Acme Logo")
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")):
                page.locator("#logo-save").click()
            expect(option).to_have_count(1)
            self.assertEqual(
                page.locator("#tenant-theme option").evaluate_all("nodes => nodes.map(node => node.value)"),
                ["junglestem", "logo", "signal", "elevation", "kind"],
            )
            with page.expect_navigation():
                page.locator("#tenant-theme").select_option("logo")
            expect(page.locator("#tenant-theme")).to_have_value("logo")
            expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
            expect(page.locator("html")).to_have_attribute("data-logo-palette", "1")

            guest = page.context.browser.new_context()
            cookie = ada_session["cookie"]
            guest.add_cookies([{"name": cookie.key, "value": cookie.value, "url": self.live_server_url}])
            other = guest.new_page()
            try:
                see(other, expect, True)
                with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/remove/")):
                    page.locator("#logo-remove").click()
                expect(page.locator('#tenant-theme option[value="logo"]')).to_have_count(0)
                expect(page.locator("#tenant-theme")).to_have_value("junglestem")
                expect(page.locator("html")).to_have_attribute("data-palette", "junglestem")
                expect(page.locator("html")).not_to_have_attribute("data-logo-palette", "1")
                see(other, expect, False)
            finally:
                guest.close()

        world, _logo = self._run(scenario, prepare)
        world.acme.refresh_from_db()
        self.assertEqual(world.acme.theme, "junglestem")
        self.assertFalse(LogoTheme.objects.filter(tenant=world.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=world.acme).exists())

    def test_low_contrast_upload_offers_an_alternate_and_keeps_the_owners_choice(self):
        def scenario(page, expect):
            preview = page.locator("#company-logo-plate")
            choice = page.locator("#logo-plate-choice")
            sidebar = page.locator(".shell-tenant-logo")
            notice = page.locator("#logo-contrast-notice")
            expect(preview).to_have_css("background-color", "rgb(0, 0, 0)")
            expect(notice).to_be_hidden()
            page.locator("#logo-save").click()
            expect(sidebar).to_have_css("background-color", "rgb(0, 0, 0)")
            for mode in ("dark", "light"):
                page.evaluate("(mode) => { document.documentElement.dataset.theme = mode; }", mode)
                expect(sidebar).to_have_css("background-color", "rgb(0, 0, 0)")
                expect(preview).to_have_css("background-color", "rgb(0, 0, 0)")

            mixed = png((118, 118, 118, 255), (34, 68, 204, 255))
            page.locator("#logo-input").set_input_files({"name": "mixed.png", "mimeType": "image/png", "buffer": mixed})
            expect(notice).to_contain_text("Try the light plate.")
            expect(choice).to_have_value("dark")
            choice.select_option("light")
            expect(preview).to_have_css("background-color", "rgb(255, 255, 255)")
            expect(sidebar).to_have_css("background-color", "rgb(0, 0, 0)")
            page.locator("#logo-save").click()
            expect(sidebar).to_have_css("background-color", "rgb(255, 255, 255)")
            page.reload()
            expect(choice).to_have_value("light")
            expect(notice).to_contain_text("Try the light plate.")
            expect(sidebar).to_have_css("background-color", "rgb(255, 255, 255)")
            expect(preview).to_have_css("background-color", "rgb(255, 255, 255)")

        self._run(scenario)

    def test_save_replace_and_remove_refresh_the_sidebar_logo_without_a_reload(self):
        """The company page updates .shell-tenant-logo from the save and remove responses. The document stays put."""

        def scenario(page, expect):
            expect(page.locator(".shell-tenant-logo")).to_have_count(0)
            page.evaluate("() => { window.__stay = 1; }")
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")) as saved:
                page.locator("#logo-save").click()
            first = saved.value.json()["logo"]
            self.assertTrue(first.startswith("/tenant-logo/?v="))
            image = page.locator(".shell-tenant-logo img")
            expect(image).to_be_visible()
            expect(image).to_have_attribute("alt", "Acme logo")
            self.assertIn(first, image.get_attribute("src"))

            page.locator("#logo-input").set_input_files({"name": "blue.png", "mimeType": "image/png", "buffer": png((20, 80, 180, 255))})
            expect(page.locator("#logo-results li")).to_have_class("upload-ok")
            expect(page.locator("#logo-save")).to_be_enabled()
            self.assertIn(first, image.get_attribute("src"))
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/save/")) as replaced:
                page.locator("#logo-save").click()
            second = replaced.value.json()["logo"]
            self.assertTrue(second.startswith("/tenant-logo/?v="))
            self.assertNotEqual(second, first)
            expect(image).to_be_visible()
            self.assertIn(second, image.get_attribute("src"))
            self.assertNotIn(first, image.get_attribute("src"))

            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/logo/remove/")) as removed:
                page.locator("#logo-remove").click()
            self.assertTrue(removed.value.json()["removed"])
            expect(page.locator(".shell-tenant-logo")).to_have_count(0)
            self.assertEqual(page.evaluate("() => window.__stay"), 1)

        world, _logo = self._run(scenario)
        self.assertFalse(LogoTheme.objects.filter(tenant=world.acme).exists())
        self.assertFalse(TenantLogo.objects.filter(tenant=world.acme).exists())
