from io import StringIO
from unittest.mock import patch
from urllib.parse import urlsplit

from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.access import services as access
from apps.commondata.collector.stage import Record
from apps.moab.boards.models import Pin, PinnedViewShare
from apps.moab.read_models import staged
from config.testkit import World, member

from .test_ask_158 import HOST, _stage


@override_settings(ALLOWED_HOSTS=[HOST])
class SharedPinTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        cls.pin = Pin.objects.create(
            owner_sub=str(cls.owner.pk), kind=Pin.INTEGRATION, title="Repository status",
            spec={"keys": "github", "queries": [
                {"id": "repos", "entity": "repository", "select": ["name"]},
                {"id": "unused", "entity": "repository", "select": ["description"]},
            ], "lang": 'root = Stack([d])\nd = DataTable("Repositories", "repos", ["name"])', "summary": ""},
        )

    def setUp(self):
        self.owner_client = Client(HTTP_HOST=HOST)
        self.owner_client.force_login(self.owner)
        self.anonymous = Client(HTTP_HOST=HOST)
        self.manage_url = reverse("shell:pin_share", args=[self.pin.pk])

    def _enable(self):
        response = self.owner_client.post(self.manage_url, {"action": "enable", "acknowledgement": "yes"}, secure=True)
        self.assertContains(response, 'name="action" value="revoke"')
        self.assertContains(response, 'readonly value="https://')
        self.assertContains(response, 'aria-label="Copy public link"')
        return urlsplit(response.context["url"]).path

    def _stage(self, name):
        _stage("github", [Record("repository", "one", {
            "name": name, "description": "unused description", "full_name": "junglestem/one",
            "default_branch": "main", "private": True, "owner": {"login": "junglestem"},
        }, scope={"account": "junglestem"}), Record("repository", "other", {
            "name": "Other account", "full_name": "other/other", "default_branch": "main",
            "private": True, "owner": {"login": "other"},
        }, scope={"account": "other"})])

    def test_opt_in_refresh_and_revoke(self):
        unknown = reverse("shell:shared_pin", args=["x" * 43])
        self.assertEqual(self.anonymous.get(unknown).status_code, 404)
        self.assertContains(self.owner_client.get(self.manage_url), 'type="checkbox"')
        missing = self.owner_client.post(self.manage_url, {"action": "enable"})
        self.assertContains(missing, "Acknowledge", status_code=400)
        self.assertFalse(PinnedViewShare.objects.exists())

        path = self._enable()
        self.assertRegex(path, r"^/s/[A-Za-z0-9_-]{43}/$")
        self.assertEqual(self._enable(), path)
        self._stage("Current repository")
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            page = self.anonymous.get(path)
            self.assertContains(page, "Current repository")
            signed_in = self.owner_client.get(reverse("shell:pin", args=[self.pin.pk])).json()
            self.assertEqual(page.context["canvas"]["lang"], signed_in["lang"])
            self.assertEqual(page.context["canvas"]["datasets"]["repos"]["rows"], signed_in["datasets"]["repos"]["rows"])
            self.assertContains(page, "board-stage-present")
            self.assertContains(page, 'hx-trigger="every 30s"')
            self.assertNotContains(page, "Other account")
            self.assertNotContains(page, "unused description")
            self.assertNotContains(page, "<nav")
            self.assertNotContains(page, 'id="ask"')
            self.assertNotContains(page, "feedback_token")
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertEqual(page.headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(self.anonymous.post(path).status_code, 405)

            self._stage("Updated repository")
            fragment = self.anonymous.get(path, HTTP_HX_REQUEST="true")
            self.assertContains(fragment, "Updated repository")
            self.assertNotContains(fragment, "<html")
            self.assertNotContains(fragment, "Current repository")

        self.owner_client.post(self.manage_url, {"action": "revoke"})
        self.assertEqual(self.anonymous.get(path).status_code, 404)
        self.assertEqual(self.anonymous.get(path, HTTP_HX_REQUEST="true").status_code, 404)
        entries = access.AuditEntry.objects.filter(action__startswith="pinned_view_share.", tenant=self.world.acme)
        self.assertEqual(list(entries.values_list("action", flat=True)), ["pinned_view_share.revoke", "pinned_view_share.enable"])
        for entry in entries:
            self.assertEqual(entry.actor, self.owner)
            self.assertIsNotNone(entry.at)
            self.assertEqual(entry.detail["pin_id"], self.pin.pk)
        self.assertIs(entries.last().detail["acknowledged"], True)
        self.assertNotEqual(self._enable(), path)
        self.assertEqual(self.anonymous.get(path).status_code, 404)

    def test_only_the_owner_can_manage_a_pin(self):
        other = member(self.owner, self.world.acme, "other@acme.example", (self.world.acme_root, "agora.tenant_admin"))
        client = Client(HTTP_HOST=HOST)
        client.force_login(other)
        self.assertEqual(client.get(self.manage_url).status_code, 404)
        self.assertEqual(client.post(self.manage_url, {"action": "enable", "acknowledgement": "yes"}).status_code, 404)
        self.assertEqual(self.anonymous.get(self.manage_url).status_code, 302)

    def test_public_read_requires_the_sharing_owners_current_access(self):
        admin = member(self.owner, self.world.acme, "admin@acme.example", (self.world.acme_root, "agora.tenant_admin"))
        self.pin.owner_sub = str(admin.pk)
        self.pin.save(update_fields=["owner_sub"])
        self.owner_client.force_login(admin)
        path = self._enable()
        access.set_user_active(self.owner, admin, False)
        with patch("apps.moab.share_views.render_pin") as render_pin:
            self.assertEqual(self.anonymous.get(path).status_code, 404)
            render_pin.assert_not_called()

    def test_unpin_revokes_the_public_link(self):
        path = self._enable()
        self.assertEqual(self.owner_client.post(reverse("shell:pin_remove", args=[self.pin.pk])).status_code, 200)
        self.assertEqual(self.anonymous.get(path).status_code, 404)
        self.assertTrue(access.AuditEntry.objects.filter(action="pinned_view_share.revoke", actor=self.owner).exists())

    def test_enable_rolls_back_if_audit_write_fails(self):
        with patch("apps.moab.boards.sharing.access.record_audit", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self._enable()
        self.assertFalse(PinnedViewShare.objects.exists())
