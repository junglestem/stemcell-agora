import os
from datetime import datetime, timezone
from io import StringIO
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from apps.commondata import services as shared
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.vault import KEY_ENV
from config.testkit import World, member


class PartnerIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.operator = member(cls.world.olive, cls.world.acme, "op@acme.example",
                              (cls.world.acme_root, "moab.operator"))

    def setUp(self):
        self.url = reverse("console:partner_integrations")
        self.client.force_login(self.world.olive)
        self.key = Fernet.generate_key()
        patcher = patch.dict(os.environ, {KEY_ENV: self.key.decode()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_owner_only_listing_and_mutations(self):
        response = self.client.get(self.url)
        self.assertContains(response, "Partner integrations")
        self.assertContains(response, 'role="switch"', count=15)
        self.client.force_login(self.operator)
        self.assertNotContains(self.client.get("/"), self.url)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {"action": "reveal", "integration": "github"}).status_code, 404)

    def test_unassigned_integration_is_owner_only(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        grants = {("operations", "read", self.world.acme_root.pk)}
        self.assertIn("websites", shared.moab_integration_keys(grants, actor=self.world.olive))
        self.assertNotIn("websites", shared.moab_integration_keys(grants, actor=self.operator))
        self.assertEqual(self.client.post(self.url, {
            "integration": "websites", "action": "save", "department": "operations",
        }).status_code, 302)
        self.assertIn("websites", shared.moab_integration_keys(grants, actor=self.operator))

    def test_required_department_onboarding_rotation_and_poll(self):
        values = {"integration": "github", "action": "save", "GITHUB_TOKEN": "fixture-original"}
        self.assertEqual(self.client.post(self.url, values).status_code, 400)
        self.assertEqual(self.client.post(self.url, values | {"department": "missing"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, values | {"department": "operations"}).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled, department_code FROM collector_integration WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone(), (True, "operations"))
            cursor.execute("SELECT ciphertext FROM collector_credential WHERE integration_key = 'github'")
            ciphertext = bytes(cursor.fetchone()[0])
        self.assertNotIn(b"fixture-original", ciphertext)
        self.assertEqual(Fernet(self.key).decrypt(ciphertext), b"fixture-original")
        self.assertNotContains(self.client.get(self.url + "?integration=github"), "fixture-original")
        self.assertEqual(self.client.post(self.url, {
            "integration": "github", "action": "reveal", "credential_name": "GITHUB_TOKEN",
        }).json(), {"value": "fixture-original"})
        self.assertEqual(self.client.post(self.url, {
            "integration": "github", "action": "rotate", "credential_name": "GITHUB_TOKEN",
            "GITHUB_TOKEN": "fixture-replacement",
        }).status_code, 302)
        self.assertEqual(self.client.post(self.url, {
            "integration": "github", "action": "save", "department": "finance",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT department_code FROM collector_integration WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone(), ("finance",))
        poll = Mock(return_value=[])
        cycle(connection, now=datetime.now(timezone.utc), registry={"github": Mock(poll=poll)},
              environ={KEY_ENV: self.key.decode(), "GITHUB_TOKEN": "fixture-legacy"})
        self.assertEqual(poll.call_args.args[0], {"GITHUB_TOKEN": "fixture-replacement"})

    def test_backport_is_per_integration_idempotent_and_reversible_without_output(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        out, err = StringIO(), StringIO()
        options = {"database": connection.alias, "stdout": out, "stderr": err}
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fixture-legacy", "CPANEL_TOKEN": "fixture-cpanel"}):
            call_command("backport_collector_credentials", "github", **options)
            with connection.cursor() as cursor:
                cursor.execute("SELECT integration_key, ciphertext FROM collector_credential")
                key, ciphertext = cursor.fetchone()
                self.assertEqual(key, "github")
                self.assertEqual(Fernet(self.key).decrypt(bytes(ciphertext)), b"fixture-legacy")
            call_command("backport_collector_credentials", "github", **options)
            call_command("backport_collector_credentials", "github", rollback=True, **options)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_credential")
            self.assertEqual(cursor.fetchone(), (0,))
        self.assertEqual(out.getvalue() + err.getvalue(), "")
