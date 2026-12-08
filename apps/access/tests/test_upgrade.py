"""Upgrading an instance that was bootstrapped under the old model (issue #21): a reserved platform tenant, a first platform
administrator and grants inside it. The migration retires that as DATA and mints no authority. The test rebuilds the OLD schema inside
the test transaction (Postgres DDL is transactional, so it rolls back), loads the old shape through the historical models, runs the
real migration function, and checks what the upgraded instance looks like."""
import importlib
import io
import os
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase

from apps.access import services as access
from apps.accounts import services as accounts
from apps.tenancy import services as tenancy
from config import testkit

MIGRATION = importlib.import_module("apps.access.migrations.0003_retire_platform_layer")
OLD = [("access", "0002_audit_append_only"), ("tenancy", "0002_guards"), ("accounts", "0002_guards")]


class LegacyInstanceUpgradeTests(TestCase):
    def setUp(self):
        with connection.cursor() as cur:
            cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # fire deferred FK checks so the DDL below has no pending trigger events
            cur.execute("ALTER TABLE tenancy_tenant ADD COLUMN is_platform boolean NOT NULL DEFAULT false")
            cur.execute("CREATE UNIQUE INDEX tenancy_one_platform_tenant ON tenancy_tenant (is_platform) WHERE is_platform")
        self.old = MigrationLoader(connection).project_state(OLD).apps
        self.Tenant, self.Node = self.old.get_model("tenancy", "Tenant"), self.old.get_model("tenancy", "OrgNode")
        self.User, self.Membership = self.old.get_model("accounts", "User"), self.old.get_model("accounts", "Membership")
        self.Grant, self.Audit = self.old.get_model("access", "Grant"), self.old.get_model("access", "AuditEntry")

    def user(self, email):
        return self.User.objects.create(email=email, name=email.split("@")[0], password="!")

    def legacy_instance(self):
        """What the live deployment looks like: platform tenant + first platform admin (+ a support user), and a client tenant with
        an owner (invited from the old platform console) and a named member holding the same person's tenant_admin access."""
        ptenant = self.Tenant.objects.create(name="jungleSTEM", slug="platform", is_platform=True)
        proot = self.Node.objects.create(tenant=ptenant, parent=None, kind="corporate", name="jungleSTEM")
        client = self.Tenant.objects.create(name="Eagle Bridges", slug="eagle")
        croot = self.Node.objects.create(tenant=client, parent=None, kind="corporate", name="Eagle Bridges")
        site = self.Node.objects.create(tenant=client, parent=croot, kind="site", name="Plant 1")
        padmin, psupport, owner, named = (self.user(e) for e in ("pat@jungle.example", "sam@jungle.example", "owen@eagle.example", "nina@jungle.example"))
        for u in (padmin, psupport):
            self.Membership.objects.create(user=u, tenant=ptenant)
        for u in (owner, named):
            self.Membership.objects.create(user=u, tenant=client)
        self.Grant.objects.create(user=padmin, node=proot, role="agora.platform_admin")
        self.Grant.objects.create(user=psupport, node=proot, role="agora.platform_support")
        self.Grant.objects.create(user=owner, node=croot, role="agora.tenant_owner")
        self.Grant.objects.create(user=named, node=croot, role="agora.tenant_admin")
        self.Grant.objects.create(user=owner, node=site, role="moab.operator")
        return ptenant, proot, client, croot, padmin, psupport, owner, named

    def test_the_platform_tenant_and_its_grants_are_retired_as_data_and_nothing_is_deleted_or_minted(self):
        ptenant, proot, client, croot, padmin, psupport, owner, named = self.legacy_instance()
        grants_before = self.Grant.objects.exclude(user__in=[padmin, psupport]).count()
        MIGRATION.retire_platform_layer(self.old, None)

        # the removed roles are gone everywhere; the client tenant's grants are untouched
        self.assertFalse(self.Grant.objects.filter(role__in=MIGRATION.REMOVED_ROLES).exists())
        self.assertFalse(self.Grant.objects.filter(user__in=[padmin, psupport]).exists())
        self.assertEqual(self.Grant.objects.count(), grants_before)
        # the platform tenant and its root are retired, never deleted; memberships in it ended
        self.assertEqual(self.Tenant.objects.filter(slug="platform", is_active=False).count(), 1)
        self.assertFalse(self.Node.objects.get(pk=proot.pk).is_active)
        self.assertFalse(self.Membership.objects.filter(tenant=ptenant, is_active=True).exists())
        self.assertEqual(self.Membership.objects.filter(tenant=ptenant).count(), 2)
        # the client tenant is exactly as it was
        self.assertTrue(self.Tenant.objects.get(pk=client.pk).is_active)
        self.assertEqual(self.Membership.objects.filter(tenant=client, is_active=True).count(), 2)
        # the accounts keep their identity (same id, still active): the audit anchor survives, with no standing
        for u in (padmin, psupport):
            self.assertTrue(self.User.objects.get(pk=u.pk).is_active)

    def test_every_retirement_is_audited_with_no_actor_and_the_reason(self):
        ptenant, proot, client, croot, padmin, psupport, owner, named = self.legacy_instance()
        MIGRATION.retire_platform_layer(self.old, None)
        rows = self.Audit.objects.order_by("id")
        self.assertEqual(sorted(r.action for r in rows), ["grant.revoke", "grant.revoke", "membership.end", "membership.end", "tenant.retire"])
        for r in rows:
            self.assertEqual((r.actor_id, r.detail["via"], r.detail["issue"]), (None, "migration", "stemcell-agora#21"))
            self.assertEqual(r.tenant_id, ptenant.pk)
        revoked = {r.target_email: r.role for r in rows if r.action == "grant.revoke"}
        self.assertEqual(revoked, {"pat@jungle.example": "agora.platform_admin", "sam@jungle.example": "agora.platform_support"})

    def test_a_named_member_with_tenant_admin_in_the_client_tenant_keeps_exactly_that(self):
        """jungleSTEM's in-app access, where needed, is an ordinary named membership holding agora.tenant_admin: untouched, not minted."""
        ptenant, proot, client, croot, padmin, psupport, owner, named = self.legacy_instance()
        MIGRATION.retire_platform_layer(self.old, None)
        self.assertEqual(list(self.Grant.objects.filter(user=named).values_list("role", flat=True)), ["agora.tenant_admin"])
        self.assertFalse(self.Grant.objects.filter(user=padmin).exists())  # the first admin was NOT converted into a client grant

    def test_an_instance_with_no_platform_tenant_is_a_no_op(self):
        before = self.Audit.objects.count()
        MIGRATION.retire_platform_layer(self.old, None)
        self.assertEqual(self.Audit.objects.count(), before)


class BootstrapCommandTests(TestCase):
    def run_command(self, password):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"AGORA_BOOTSTRAP_PASSWORD": password}):
            call_command("bootstrap_tenant", "--tenant-name", "Eagle Bridges", "--owner-email", "boss@eagle.example", "--owner-name", "Boss", stdout=out)
        return out.getvalue()

    def test_the_command_provisions_the_tenant_and_its_first_owner_once(self):
        output = self.run_command(testkit.PASSWORD)
        self.assertIn("first owner: boss@eagle.example", output)
        tenant = tenancy.get_tenant(slug="eagle-bridges")
        owner = accounts.get_by_email("boss@eagle.example")
        self.assertTrue(access.authority(owner).has_permission(tenancy.root_of(tenant), "identity.accounts.manage"))
        self.assertTrue(owner.check_password(testkit.PASSWORD))
        with self.assertRaisesMessage(CommandError, "bootstrap runs once"):
            self.run_command(testkit.PASSWORD)

    def test_a_weak_password_is_refused_and_nothing_is_created(self):
        with self.assertRaises(CommandError):
            self.run_command("password")
        self.assertEqual(tenancy.list_tenants(), [])

    def test_the_old_command_is_gone(self):
        with self.assertRaises(CommandError):
            call_command("bootstrap_" + "platform")
