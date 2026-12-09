"""access.0004: grants of the roles the permissions model retired become their equivalents, audited, never dropped."""
import importlib

from django.apps import apps as django_apps
from django.test import TestCase

from apps.access import services as access
from apps.access.models import AuditEntry, Grant
from config import testkit
from config.testkit import member

migration = importlib.import_module("apps.access.migrations.0004_permissions_model")


class ConvertTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def legacy(self, user, node, role):
        return Grant.objects.create(user=user, node=node, role=role, granted_by=self.w.olive)

    def roles(self, user):
        return sorted((g.node.name, g.role) for g in Grant.objects.filter(user=user).select_related("node"))

    def test_locations_roles_become_the_rights_they_carried(self):
        w = self.w
        lm = member(w.olive, w.acme, "lm@acme.example")
        lv = member(w.olive, w.acme, "lv@acme.example")
        self.legacy(lm, w.north, "agora.locations_manager")
        self.legacy(lv, w.acme_root, "agora.locations_viewer")
        migration.convert(django_apps, None)
        self.assertEqual(self.roles(lm), [("North", "agora.right_create"), ("North", "agora.right_delete"), ("North", "agora.right_update")])
        self.assertEqual(self.roles(lv), [("Acme", "agora.right_view")])
        self.assertTrue(access.can(lm, w.acme, "data.create", w.north) and not access.can(lm, w.acme, "data.create", w.south))
        self.assertEqual(AuditEntry.objects.filter(detail__issue="stemcell-agora#48", action="grant.revoke").count(), 2)
        self.assertEqual(AuditEntry.objects.filter(detail__issue="stemcell-agora#48", action="grant.add").count(), 4)

    def test_a_site_scoped_administrator_becomes_a_site_manager_and_a_root_administrator_is_untouched(self):
        w = self.w
        sid = member(w.olive, w.acme, "sid@acme.example")
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.legacy(sid, w.north, "agora.tenant_admin")
        migration.convert(django_apps, None)
        self.assertEqual(self.roles(sid), [("North", "agora.site_manager")])
        self.assertEqual(self.roles(adam), [("Acme", "agora.tenant_admin")])
        self.assertEqual(self.roles(w.olive), [("Acme", "agora.tenant_owner")])

    def test_it_is_idempotent_and_a_fresh_install_is_a_no_op(self):
        w = self.w
        before = (Grant.objects.count(), AuditEntry.objects.count())
        migration.convert(django_apps, None)
        self.assertEqual((Grant.objects.count(), AuditEntry.objects.count()), before)
        lm = member(w.olive, w.acme, "lm@acme.example")
        self.legacy(lm, w.north, "agora.locations_manager")
        migration.convert(django_apps, None)
        once = self.roles(lm)
        migration.convert(django_apps, None)
        self.assertEqual(self.roles(lm), once)
