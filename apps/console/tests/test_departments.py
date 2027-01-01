from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.access import services as access
from apps.commondata import services as shared
from apps.moab.document_views import scope_for
from config.testkit import World, member


class DepartmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = w = World()
        cls.reader = member(w.olive, w.acme, "reader@acme.example", (w.north, "agora.site_user"))
        cls.admin = member(w.olive, w.acme, "admin@acme.example", (w.acme_root, "agora.tenant_admin"))
        # The stored fact classification deliberately differs from the eventual home department.
        shared.configure_disabled_integration(
            actor=w.olive, node=w.north, integration_key="websites", rbac_domain="operations",
            target_scope={}, credential_env=None,
        )
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('websites', 'http', %s, 'operations', 'source', false) RETURNING id
            """, (w.north.pk,))
            endpoint, = cursor.fetchone()
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, 'junglestem-com', %s, 'settled', '{"state":"up"}')
            """, (endpoint, timezone.now()))

    def grant(self, code, node, tier="view"):
        access.set_department_tier(self.world.olive, self.reader, node, code, tier)

    def assign(self, code):
        shared.assign_integration_department(actor=self.world.olive, tenant=self.world.acme,
                                             integration_key="websites", code=code)

    def assert_can_read(self, actor, allowed):
        scope = scope_for(actor)
        self.assertEqual("websites" in scope.integration_keys, allowed)
        with (
            patch.object(shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            current = shared.moab_staged_facts(integration="websites", dataset="http", domain="operations",
                                               grants=scope.fact_grants)
            history = shared.moab_website_facts(dataset="http", since=timezone.now().replace(year=2020),
                                                grants=scope.fact_grants)
        for facts in (current, history):
            self.assertEqual([row[-1] for row in facts], [{"state": "up"}] if allowed else [])

    def test_home_department_and_scope_apply_to_catalog_and_fact_reads(self):
        w = self.world
        self.assert_can_read(w.olive, True)
        self.assert_can_read(self.reader, False)
        self.grant("operations", w.acme_root)
        self.assert_can_read(self.reader, False)
        self.assign("finance")
        self.assert_can_read(self.reader, False)
        self.grant("finance", w.south)
        self.assert_can_read(self.reader, False)
        self.grant("finance", w.acme_root)
        self.assert_can_read(self.reader, True)
        self.grant("finance", w.acme_root, "manager")
        self.assert_can_read(self.reader, True)
        self.grant("finance", w.acme_root, "")
        self.assert_can_read(self.reader, False)
        self.assign("operations")
        self.assert_can_read(self.reader, True)

    def test_department_deactivation_preserves_assignments_and_hides_new_choices(self):
        w = self.world
        self.client.force_login(w.olive)
        page = reverse("console:departments")
        add = reverse("console:department_create")
        grants = reverse("console:person", args=[self.reader.pk])
        self.assertContains(self.client.get(page), 'aria-label="Add department"')
        self.assertContains(self.client.get(add), "<h1>Add Department</h1>", html=True)
        response = self.client.post(add, {"name": "Research"})
        code = next(code for code, name in access.departments(w.acme) if name == "Research")
        detail = reverse("console:department_detail", args=[code])
        self.assertRedirects(response, detail)
        self.assertContains(self.client.get(page), f'href="{detail}" data-shell-detail')
        self.assertNotContains(self.client.get(page), "data-delete-name")
        self.assertEqual(self.client.post(page, {"action": "remove", "code": code}).status_code, 405)
        self.assign(code)
        self.grant(code, w.north)
        self.assert_can_read(self.reader, True)

        self.assertRedirects(self.client.post(detail, {"action": "deactivate"}), detail)
        self.assertNotContains(self.client.get(page), "Research")
        self.assertContains(self.client.get(f"{page}?state=inactive"), "Research")
        self.assertContains(self.client.get(detail), ">Reactivate<")
        self.assertContains(self.client.get(grants), "Research ·")
        self.assertNotContains(self.client.get(grants), f'name="department" value="{code}"')
        self.assert_can_read(self.reader, True)
        with self.assertRaises(access.PolicyDenied):
            self.grant(code, w.south)
        self.assertRedirects(self.client.post(detail, {"action": "reactivate"}), detail)
        self.assertContains(self.client.get(page), "Research")
        self.assertNotContains(self.client.get(f"{page}?state=inactive"), "Research")

    def test_department_writes_require_the_tenant_owner(self):
        w = self.world
        self.client.force_login(self.admin)
        page = reverse("console:departments")
        self.assertNotContains(self.client.get(page), "Add department")
        self.assertEqual(self.client.post(reverse("console:department_create"), {"name": "Research"}).status_code, 404)
        with self.assertRaisesMessage(access.PolicyDenied, "Only the tenant owner"):
            access.set_department_tier(self.admin, self.reader, w.north, "finance", "view")
