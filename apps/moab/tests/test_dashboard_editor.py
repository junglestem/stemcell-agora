"""The dashboard editor writes and previews the same objects as board capture."""
import json
import re
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connections
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.commondata.services import assign_integration_department
from apps.moab.boards.models import Pin
from config.testkit import RealCommitTestCase, World, member

HOST = "agora.junglestem.jstem.io"
LANG = (
    'root = Dashboard([section])\nsection = Section("", [row])\n'
    'row = Row([card])\ncard = Card("Website status", [table], "full")\n'
    'table = Table("data", [site, state])\nsite = Column("site")\nstate = Column("state")\n'
)


@override_settings(ALLOWED_HOSTS=[HOST])
class DashboardEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        owner, tenant = cls.world.olive, cls.world.acme
        cls.admin = member(owner, tenant, "ada@acme.example", (cls.world.acme_root, "agora.tenant_admin"))
        cls.viewer = member(
            owner, tenant, "vera@acme.example",
            (cls.world.north, "agora.site_user"), (cls.world.north, "department.operations.view"),
        )

    def setUp(self):
        self.url = reverse("shell:dashboard_editor")
        self.body = {
            "action": "save", "title": "Website status", "audience": [str(self.world.north.pk)],
            "binding": "exact", "spec": {
                "keys": ["websites"], "lang": LANG,
                "queries": [{"id": "data", "entity": "http_status", "select": ["site", "state"], "limit": 100}],
            },
        }

    def submit(self, **overrides):
        return self.client.post(self.url, self.body | overrides, content_type="application/json", HTTP_HOST=HOST)

    def test_only_owner_sees_or_reaches_editor(self):
        for non_owner in (self.admin, self.viewer):
            with self.subTest(non_owner=non_owner):
                self.client.force_login(non_owner)
                self.assertNotContains(self.client.get(reverse("shell:index"), HTTP_HOST=HOST), self.url)
                self.assertEqual(self.client.get(self.url, HTTP_HOST=HOST).status_code, 403)
                self.assertEqual(self.submit().status_code, 403)
                self.assertEqual(self.submit(action="preview").status_code, 403)
        self.client.force_login(self.world.olive)
        self.assertContains(self.client.get(reverse("shell:index"), HTTP_HOST=HOST), self.url)
        self.assertContains(self.client.get(self.url, HTTP_HOST=HOST), "Dashboard template editor")

    def test_save_rejects_invalid_binding_or_grid(self):
        self.client.force_login(self.world.olive)
        spec = self.body["spec"]
        for broken in (LANG.replace('Column("site")', 'Column("missing")'), LANG.replace('"full"', '"half"')):
            with self.subTest(lang=broken):
                self.assertEqual(self.submit(spec=spec | {"lang": broken}).status_code, 400)
        self.assertFalse(Pin.objects.filter(kind=Pin.TEMPLATE).exists())

    def test_preview_save_load_and_revise(self):
        self.client.force_login(self.world.olive)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        assign_integration_department(
            actor=self.world.olive, tenant=self.world.acme,
            integration_key="websites", code="operations",
        )
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        cursor.fetchall.return_value = [("junglestem-com", now, now, {"state": "up"})]
        with (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction"),
        ):
            preview = self.submit(action="preview")
            self.assertEqual(preview.status_code, 200, preview.content)
            self.assertFalse(Pin.objects.filter(kind=Pin.TEMPLATE).exists())
            saved = self.submit()
            self.assertEqual(saved.status_code, 201, saved.content)
            key = saved.json()["template"]["id"]
            self.assertContains(self.client.get(self.url, {"template": key}, HTTP_HOST=HOST), "Save as new version")
            revised = self.submit(key=key, binding="open")
            self.assertEqual(revised.status_code, 201, revised.content)
            self.assertEqual(revised.json()["template"]["version"], 2)
            versions = Pin.objects.filter(template_key=key).order_by("version")
            self.assertEqual([pin.spec["keys"] for pin in versions], [["websites"], []])
            self.client.force_login(self.viewer)
            cursor.reset_mock()
            url = reverse("shell:template", args=[key])
            first = self.client.get(url, {"integration": "websites"}, HTTP_HOST=HOST)
            second = self.client.get(url, {"integration": "websites"}, HTTP_HOST=HOST)
            self.assertEqual(first.status_code, 200, first.content)
            self.assertEqual(second.status_code, 200, second.content)
        self.assertEqual(first.json()["lang"], preview.json()["lang"])
        self.assertEqual(second.json()["lang"], first.json()["lang"])
        self.assertEqual(first.json()["datasets"]["data"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        self.assertEqual(json.loads(cursor.execute.call_args_list[0].args[1][0]), {
            "operations": {"read": [str(self.world.north.pk)]},
        })


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class DashboardEditorBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_owner_builds_a_template_with_the_component_form(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with (
            sync_playwright() as playwright,
            patch("apps.moab.read_models.websites.connections", {"moab_ro": MagicMock()}),
        ):
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.set_default_timeout(6000)
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.goto(self.live_server_url + reverse("shell:dashboard_editor"))
                page.get_by_label("Name", exact=True).fill("Website status")
                page.locator(f'input[name="audience"][value="{world.north.pk}"]').check()
                page.get_by_role("button", name="Components", exact=True).click()
                inspector = page.get_by_role("dialog", name="Components")

                def choose(label, option):
                    inspector.get_by_role("combobox", name=re.compile(rf"^{re.escape(label)},")).click()
                    inspector.get_by_role("option", name=option, exact=True).click()

                choose("Component", "2. Section")
                inspector.get_by_role("button", name="Add Row", exact=True).click()
                inspector.get_by_role("button", name="Add Card", exact=True).click()
                inspector.get_by_role("button", name="Table", exact=True).click()
                inspector.get_by_role("button", name="Add component", exact=True).click()
                choose("Integration", "Websites")
                choose("Dataset", "http_status")
                inspector.get_by_role("button", name="Column", exact=True).click()
                inspector.get_by_role("button", name="Add component", exact=True).click()
                choose("Field", "site")
                inspector.get_by_role("button", name="Close components").click()
                expect(page.locator("#dashboard-preview .moab-board")).to_be_visible()
                page.get_by_role("button", name="Save", exact=True).click()
                expect(page.get_by_role("button", name="Save as new version")).to_be_visible()
                page.set_viewport_size({"width": 1440, "height": 900})
                page.reload()
                expect(page.locator("#dashboard-preview .moab-board")).to_be_visible()
            finally:
                browser.close()
        pin = Pin.objects.get(kind=Pin.TEMPLATE)
        self.assertEqual(pin.spec["queries"][0]["select"], ["site"])
        self.assertEqual(pin.spec["keys"], ["websites"])
