"""The tenant owner generates one theme from the tenant company's logo. Settings only lists it."""
import json
import struct
import zlib

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase
from psycopg import sql

from apps.commondata.dbroles import DML, expected_grants, relation_grants
from apps.console.context_processors import logo_theme as shell_logo
from apps.core import services as core
from apps.core.models import LogoTheme, TenantLogo
from apps.locations import services as locations
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import member

PW = testkit.PASSWORD


def png(pixel):
    raw = bytearray(b"\x00" + bytes(pixel) * 8)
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

    def test_save_lists_the_tenant_theme_and_another_tenant_does_not_see_it(self):
        uploaded = self.olive.post(self.record + "logo/", {"file": SimpleUploadedFile("green.png", png((46, 140, 30, 255)))})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        body = uploaded.json()
        self.assertIn("Preview is on. Save to add Acme Logo to Settings.", body["message"])
        self.assertIn('data-palette="logo"', body["css"])
        self.assertNotIn("--bg:", body["css"])
        self.assertEqual(LogoTheme.objects.count(), 0)
        self.assertEqual(TenantLogo.objects.count(), 0)
        self.assertIsNone(tenancy.tenant_logo(self.w.acme))

        saved = self.olive.post(self.record + "logo/save/", json.dumps({"primary": body["primary_hex"]}), content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["label"], "Acme Logo")
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, body["primary_hex"])

        settings = self.olive.get("/settings/").content.decode()
        self.assertIn(">Acme Logo<", settings)
        self.assertIn('value="logo"', settings)
        for label in (">Blue<", ">Violet<", ">Amber<", ">Teal<"):
            self.assertIn(label, settings)
        self.assertIn('data-palette="logo"', settings)
        self.assertIn('data-logo-theme="1"', settings)

        preferences = self.olive.post("/settings/moab/preferences", json.dumps({"values": {"display_theme": "logo"}}), content_type="application/json")
        self.assertEqual(preferences.json()["preferences"]["display_theme"], "logo")

        globex, gina, root = self.w.second_tenant()
        LogoTheme.objects.create(tenant=globex, primary="#ff00aa", light={"accent": "oklch(40% 0.2 330)"}, dark={"accent": "oklch(80% 0.1 330)"})
        acme_settings = self.olive.get("/settings/").content.decode()
        self.assertNotIn("Globex Logo", acme_settings)
        self.assertNotIn("#ff00aa", acme_settings)
        self.assertIn(">Acme Logo<", acme_settings)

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
        self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#226622"}), content_type="application/json")
        adjusted = self.olive.post(self.record + "logo/derive/", json.dumps({"primary": "#777777"}), content_type="application/json")
        self.assertEqual(adjusted.status_code, 400)
        self.assertIn("too close to gray", adjusted.json()["error"])
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#226622")
        refused = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#777777"}), content_type="application/json")
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(LogoTheme.objects.get(tenant=self.w.acme).primary, "#226622")

    def test_logo_is_not_a_preference_until_the_tenant_has_one(self):
        before = self.olive.post("/settings/moab/preferences", json.dumps({"values": {"display_theme": "logo"}}), content_type="application/json")
        self.assertNotEqual(before.json()["preferences"].get("display_theme"), "logo")

    def _save_logo(self, primary, pixel, name="logo.png"):
        payload = png(pixel)
        saved = self.olive.post(self.record + "logo/save/", {"primary": primary, "file": SimpleUploadedFile(name, payload)})
        self.assertEqual(saved.status_code, 200, saved.content)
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

        kept = self.olive.post(self.record + "logo/save/", json.dumps({"primary": "#115533"}), content_type="application/json")
        self.assertEqual(kept.status_code, 200, kept.content)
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
                self.assertIn('data-palette="logo"', rendered["logo_theme_css"])
                self.assertTrue(tenancy.tenant_logo(self.w.acme).startswith("/tenant-logo/?v="))
                remove(self.w.acme)
                self.assertEqual(shell_logo(None), {"logo_theme_css": "", "logo_theme_label": ""})
                self.assertIsNone(tenancy.tenant_logo(self.w.acme))
                cursor.execute("RESET ROLE")
            except Exception:
                cursor.execute("ROLLBACK TO SAVEPOINT runtime_role")
                raise
