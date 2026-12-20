"""The tenant owner generates one theme from the tenant company's logo. Settings only lists it."""
import json
import struct
import zlib

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase

from apps.core.models import LogoTheme
from apps.locations import services as locations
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
