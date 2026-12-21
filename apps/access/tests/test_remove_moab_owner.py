"""stemcell-agora#145: moab.owner is not a role. Grants of it are deleted; the tenant owner keeps full access; Moab reads stay domain grants, read only."""
import importlib

from django.apps import apps as django_apps
from django.test import Client, TestCase

from apps.access import catalog as cat
from apps.access import services as access
from apps.access.models import AuditEntry, Grant
from apps.moab.document_views import scope_for
from apps.oidc.claims import claims_for
from config import testkit
from config.testkit import member

migration = importlib.import_module("apps.access.migrations.0005_remove_moab_owner")
HX = {"HTTP_HX_REQUEST": "true"}


def codes(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except access.PolicyDenied as exc:
        return exc.code
    raise AssertionError("expected PolicyDenied")


class RemoveMoabOwnerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def test_the_migration_deletes_only_moab_owner_and_records_each_revoke(self):
        w = self.w
        holder = member(w.olive, w.acme, "hold@acme.example", (w.north, "moab.operator"))
        kept = testkit.stored_grant(holder, w.acme_root, "moab.operator")
        removed = testkit.stored_grant(holder, w.acme_root, "moab.owner")
        other = testkit.stored_grant(w.olive, w.south, "moab.owner")
        before = AuditEntry.objects.count()
        migration.remove_moab_owner(django_apps, None)
        self.assertFalse(Grant.objects.filter(role="moab.owner").exists())
        self.assertTrue(Grant.objects.filter(pk=kept.pk, role="moab.operator").exists())
        self.assertTrue(Grant.objects.filter(user=w.olive, role="agora.tenant_owner").exists())
        rows = list(AuditEntry.objects.order_by("id")[before:])
        self.assertEqual({(r.target_email, r.role, r.module, r.action) for r in rows}, {
            ("hold@acme.example", "moab.owner", "moab", "grant.revoke"),
            ("olive@acme.example", "moab.owner", "moab", "grant.revoke"),
        })
        for row in rows:
            self.assertEqual((row.actor_id, row.detail["via"], row.detail["issue"]), (None, "migration", "stemcell-agora#145"))
            self.assertEqual(row.before["role"], "moab.owner")
            self.assertIsNone(row.after)
        self.assertFalse(Grant.objects.filter(pk__in=[removed.pk, other.pk]).exists())

    def test_a_second_run_and_a_database_without_the_grant_change_nothing(self):
        before = (Grant.objects.count(), AuditEntry.objects.count())
        migration.remove_moab_owner(django_apps, None)
        self.assertEqual((Grant.objects.count(), AuditEntry.objects.count()), before)
        holder = member(self.w.olive, self.w.acme, "again@acme.example")
        testkit.stored_grant(holder, self.w.acme_root, "moab.owner")
        migration.remove_moab_owner(django_apps, None)
        once = (Grant.objects.count(), AuditEntry.objects.count())
        migration.remove_moab_owner(django_apps, None)
        self.assertEqual((Grant.objects.count(), AuditEntry.objects.count()), once)

    def test_the_tenant_owner_keeps_full_access_and_moab_reads_follow_domain_grants(self):
        w = self.w
        vocabulary = {p for role in cat.load().roles.values() for p in role.permissions}
        for node in (w.acme_root, w.north, w.south):
            self.assertEqual(access.authority(w.olive).permissions_at(node), vocabulary, node.name)
        self.assertIsNone(cat.load().role("moab.owner"))
        self.assertEqual(codes(access.grant_role, w.olive, member(w.olive, w.acme, "new@acme.example"), w.north, "moab.owner"), "unknown_role")

        owner_claims = access.integration_department_claims(w.olive, w.acme)
        self.assertEqual(set(owner_claims), {"*"})
        for verbs in owner_claims.values():
            self.assertEqual(set(verbs), {"read"})
            self.assertIn(w.acme_root.pk, verbs["read"])
        owner_scope = scope_for(w.olive)
        self.assertEqual(owner_scope.write_domains, frozenset())
        self.assertTrue(owner_scope.fact_grants)
        self.assertTrue(all(verb == "read" for _domain, verb, _node in owner_scope.fact_grants))
        self.assertIn(w.acme_root.pk, owner_scope.operations_read_nodes)

        reader = member(w.olive, w.acme, "ops@acme.example", (w.north, "department.operations.view"))
        narrow = access.integration_department_claims(reader, w.acme)
        self.assertEqual(set(narrow), {"operations"})
        self.assertEqual(narrow["operations"]["read"], [w.north.pk])
        narrow_scope = scope_for(reader)
        self.assertEqual(narrow_scope.write_domains, frozenset())
        self.assertEqual({node for _domain, verb, node in narrow_scope.fact_grants}, {w.north.pk})
        self.assertTrue(all(verb == "read" for _domain, verb, _node in narrow_scope.fact_grants))

        legacy = member(w.olive, w.acme, "legacy@acme.example")
        testkit.stored_grant(legacy, w.acme_root, "moab.owner")
        self.assertEqual(access.integration_department_claims(legacy, w.acme), {})
        self.assertEqual(access.effective_grants(legacy, "moab"), {})
        self.assertEqual(scope_for(legacy).fact_grants, frozenset())
        before = access.integration_department_claims(w.olive, w.acme)
        migration.remove_moab_owner(django_apps, None)
        self.assertEqual(access.integration_department_claims(w.olive, w.acme), before)
        self.assertFalse(Grant.objects.filter(user=legacy, role="moab.owner").exists())

        projected = claims_for(w.olive, "moab")
        self.assertEqual(projected["tier"], "tenant_owner")
        self.assertEqual(set(projected["rights"]), {"view"})
        self.assertNotIn("moab.owner", projected["grants"])
        self.assertIn(str(w.acme_root.pk), projected["rights"]["view"])

    def test_the_grants_page_neither_lists_nor_offers_moab_owner(self):
        w = self.w
        person = member(w.olive, w.acme, "page@acme.example", (w.acme_root, "moab.operator"))
        testkit.stored_grant(person, w.acme_root, "moab.owner")
        client = Client()
        self.assertEqual(client.post("/login/", {"email": "olive@acme.example", "password": testkit.PASSWORD}).status_code, 302)
        body = client.get(f"/organizations/users/{person.pk}/").content.decode()
        self.assertIn("Moab operator", body)
        self.assertNotIn("Moab owner", body)
        self.assertNotIn("moab.owner", body)
        refused = client.post(
            f"/organizations/users/{person.pk}/grants/add/",
            {"node": str(w.north.pk), "role": "moab.owner"}, **HX,
        )
        self.assertIn("not in the catalog", refused.content.decode())
        self.assertFalse(Grant.objects.filter(user=person, node=w.north, role="moab.owner").exists())
        migration.remove_moab_owner(django_apps, None)
        after = client.get(f"/organizations/users/{person.pk}/").content.decode()
        self.assertIn("Moab operator", after)
        self.assertNotIn("Moab owner", after)
        self.assertNotIn("moab.owner", after)
        self.assertFalse(Grant.objects.filter(role="moab.owner").exists())
