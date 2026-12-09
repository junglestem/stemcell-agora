"""Upgrading an instance that was bootstrapped under the old model (issue #21): a reserved platform tenant, a first platform
administrator and grants inside it. The migration retires that as DATA and mints no authority. The test rebuilds the OLD schema inside
the test transaction (Postgres DDL is transactional, so it rolls back), loads the old shape through the historical models, runs the
real migration function, and checks what the upgraded instance looks like."""
import importlib
import io
import os
import threading
from unittest import mock

from django.apps import apps as live_apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase, TransactionTestCase

from apps.access import services as access
from apps.access.models import AuditEntry, Grant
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


    # --- the platform tenant is the ONLY tenant (issue #32): converted, not retired -----------------------------------------------
    def sole_tenant_instance(self):
        """jungleSTEM's own stack as `bootstrap_platform` left it: the client's tenant flagged as the platform tenant (slug "platform"),
        one corporate node, the owner holding the platform roles in it plus an ordinary module role, a support user, a named member."""
        tenant = self.Tenant.objects.create(name="jungleSTEM", slug="platform", is_platform=True)
        root = self.Node.objects.create(tenant=tenant, parent=None, kind="corporate", name="jungleSTEM")
        owner, support, named = (self.user(e) for e in ("owner@jungle.example", "sam@jungle.example", "nina@jungle.example"))
        for u in (owner, support, named):
            self.Membership.objects.create(user=u, tenant=tenant)
        self.Grant.objects.create(user=owner, node=root, role="agora.platform_admin")
        self.Grant.objects.create(user=owner, node=root, role="moab.owner")
        self.Grant.objects.create(user=support, node=root, role="agora.platform_support")
        self.Grant.objects.create(user=named, node=root, role="agora.tenant_admin")
        return tenant, root, owner, support, named

    def test_a_sole_platform_tenant_is_converted_and_keeps_its_tenant_node_memberships_and_grants(self):
        tenant, root, owner, support, named = self.sole_tenant_instance()
        MIGRATION.retire_platform_layer(self.old, None)

        t = self.Tenant.objects.get(pk=tenant.pk)
        self.assertTrue(t.is_active)
        self.assertFalse(t.is_platform)
        self.assertEqual(t.slug, "junglestem")  # the reserved slug is replaced; the id, which everything references, is not
        self.assertEqual(self.Tenant.objects.count(), 1)
        self.assertTrue(self.Node.objects.get(pk=root.pk).is_active)
        self.assertEqual(self.Membership.objects.filter(tenant=tenant, is_active=True).count(), 3)  # every membership intact
        roles = lambda u: sorted(self.Grant.objects.filter(user=u).values_list("role", flat=True))  # noqa: E731
        self.assertEqual(roles(owner), ["agora.tenant_owner", "moab.owner"])  # platform_admin -> tenant_owner; the module role untouched
        self.assertEqual(roles(support), [])  # support loses the grant and gets nothing in its place, keeps the membership
        self.assertEqual(roles(named), ["agora.tenant_admin"])
        self.assertFalse(self.Grant.objects.filter(role__in=MIGRATION.REMOVED_ROLES).exists())
        # the tenant owner grant sits at the corporate node and is actor-less, as provision_tenant makes it
        self.assertEqual(self.Grant.objects.get(user=owner, role="agora.tenant_owner").node_id, root.pk)
        self.assertIsNone(self.Grant.objects.get(user=owner, role="agora.tenant_owner").granted_by_id)
        # accounts untouched
        self.assertEqual(self.User.objects.filter(is_active=True).count(), 3)

    def test_a_sole_tenant_conversion_is_audited_actor_less_with_the_reason_and_never_retires_anything(self):
        tenant, root, owner, support, named = self.sole_tenant_instance()
        MIGRATION.retire_platform_layer(self.old, None)
        rows = self.Audit.objects.order_by("id")
        self.assertEqual(sorted(r.action for r in rows), ["grant.add", "grant.revoke", "grant.revoke", "tenant.convert"])
        for r in rows:
            self.assertEqual((r.actor_id, r.detail["via"], r.detail["issue"], r.tenant_id), (None, "migration", "stemcell-agora#32", tenant.pk))
        added = next(r for r in rows if r.action == "grant.add")
        self.assertEqual((added.target_email, added.role, added.node_id), ("owner@jungle.example", "agora.tenant_owner", root.pk))
        convert = next(r for r in rows if r.action == "tenant.convert")
        self.assertEqual((convert.before, convert.after), ({"slug": "platform", "is_platform": True}, {"slug": "junglestem", "is_platform": False}))
        self.assertFalse(self.Audit.objects.filter(action__in=["tenant.retire", "membership.end"]).exists())

    def test_the_sole_tenant_conversion_runs_once_and_a_second_run_changes_nothing(self):
        self.sole_tenant_instance()
        MIGRATION.retire_platform_layer(self.old, None)
        before = (self.Audit.objects.count(), self.Grant.objects.count())
        MIGRATION.retire_platform_layer(self.old, None)
        self.assertEqual((self.Audit.objects.count(), self.Grant.objects.count()), before)

    def test_a_sole_tenant_with_a_site_and_a_custom_slug_keeps_both(self):
        tenant, root, owner, support, named = self.sole_tenant_instance()
        site = self.Node.objects.create(tenant=tenant, parent=root, kind="site", name="Plant 1")
        self.Grant.objects.create(user=owner, node=site, role="moab.operator")
        MIGRATION.retire_platform_layer(self.old, None)
        self.assertTrue(self.Node.objects.get(pk=site.pk).is_active)
        self.assertTrue(self.Grant.objects.filter(user=owner, node=site, role="moab.operator").exists())

    def converted_sole_tenant(self, name):
        tenant, root, owner, support, named = self.sole_tenant_instance()
        tenant.name = name
        tenant.save(update_fields=["name"])
        MIGRATION.retire_platform_layer(self.old, None)
        return self.Tenant.objects.get(pk=tenant.pk)

    def test_a_sole_tenant_whose_name_slugifies_to_empty_gets_the_tenant_id(self):
        tenant = self.converted_sole_tenant("!!!")
        self.assertEqual(tenant.slug, str(tenant.pk))
        self.assertNotEqual(tenant.slug, "platform")
        self.assertTrue(tenant.is_active)
        self.assertFalse(tenant.is_platform)
        self.assertEqual(self.Audit.objects.get(action="tenant.convert").after["slug"], str(tenant.pk))

    def test_a_sole_tenant_whose_name_slugifies_to_platform_gets_the_tenant_id(self):
        tenant = self.converted_sole_tenant("Platform")
        self.assertEqual(tenant.slug, str(tenant.pk))
        self.assertNotEqual(tenant.slug, "platform")
        self.assertTrue(tenant.is_active)
        self.assertFalse(tenant.is_platform)
        self.assertEqual(self.Audit.objects.get(action="tenant.convert").after["slug"], str(tenant.pk))

    def test_with_a_separate_client_tenant_the_platform_tenant_is_still_retired_not_converted(self):
        """The case the migration was written for: nothing about the sole-tenant path may leak into it."""
        ptenant, proot, client, croot, padmin, psupport, owner, named = self.legacy_instance()
        MIGRATION.retire_platform_layer(self.old, None)
        t = self.Tenant.objects.get(pk=ptenant.pk)
        self.assertEqual((t.slug, t.is_active), ("platform", False))
        self.assertFalse(self.Grant.objects.filter(user=padmin, role="agora.tenant_owner").exists())  # no owner minted for the first admin
        self.assertFalse(self.Audit.objects.filter(action__in=["tenant.convert", "grant.add"]).exists())
        self.assertEqual(self.Audit.objects.filter(action="tenant.retire").count(), 1)
        self.assertTrue(self.Tenant.objects.get(pk=client.pk).is_active)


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


class RestoreSoleTenantTests(TestCase):
    """The Dec 8 incident: the ORIGINAL access.0003 retired jungleSTEM's only tenant. The retirement code is still in the migration
    (`retire_tenants`, which is exactly what ran), so each test builds a sole tenant in the old shape, runs it, and repairs with the
    command. Built through services where it can be; the legacy role keys are plain strings in Grant rows."""

    def run_command(self, *args):
        out = io.StringIO()
        call_command("restore_sole_tenant", *args, stdout=out)
        return out.getvalue()

    def retired_sole_tenant(self, *, support=True, name="jungleSTEM"):
        tenant, root = tenancy.create_tenant(name, "platform")
        owner, sam, nina, gone = (accounts.create_user(e, e.split("@")[0], testkit.PASSWORD) for e in ("owner@jungle.example", "sam@jungle.example", "nina@jungle.example", "gone@jungle.example"))
        for u in (owner, sam, nina, gone):
            accounts.add_membership(u, tenant)
        Grant.objects.create(user=owner, node=root, role="agora.platform_admin")
        Grant.objects.create(user=owner, node=root, role="moab.owner")
        if support:
            Grant.objects.create(user=sam, node=root, role="agora.platform_support")
        Grant.objects.create(user=nina, node=root, role="agora.tenant_admin")
        accounts.end_membership(gone, tenant)  # left before the migration ran: must not come back
        MIGRATION.retire_tenants(live_apps, [tenant.pk])
        self.assertFalse(tenancy.get_tenant(slug="platform").is_active)
        return tenant, root, owner, sam, nina, gone

    def test_the_command_restores_the_instance_the_old_migration_retired(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        # the incident's state: retired, no grants, no active members
        self.assertFalse(Grant.objects.filter(node=root).exists())
        self.assertEqual(accounts.members_of(tenant, active_only=True), [])

        output = self.run_command()
        self.assertIn("restored", output)

        tenant = tenancy.get_tenant(id=tenant.pk)
        self.assertEqual((tenant.slug, tenant.is_active, tenancy.root_of(tenant).is_active), ("junglestem", True, True))
        self.assertEqual({m.user.email for m in accounts.members_of(tenant, active_only=True)}, {"owner@jungle.example", "sam@jungle.example", "nina@jungle.example"})
        self.assertFalse(accounts.has_active_membership(gone, tenant))
        self.assertEqual(sorted(Grant.objects.filter(user=owner).values_list("role", flat=True)), ["agora.tenant_owner", "moab.owner"])
        self.assertEqual(list(Grant.objects.filter(user=nina).values_list("role", flat=True)), ["agora.tenant_admin"])
        self.assertFalse(Grant.objects.filter(user=sam).exists())  # platform support is not restored
        self.assertIn("agora.platform_support", output)  # ...and the operator is told so
        # what the issue's manual repair verified: the owner has real authority again, and the owner role reaches the module feed
        self.assertTrue(access.authority(owner).has_permission(tenancy.root_of(tenant), "identity.accounts.manage"))
        self.assertIn("moab.owner", str(access.effective_grants(owner, "moab")))

    def test_every_restoring_change_is_audited_actor_less_through_the_command(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        before = AuditEntry.objects.count()
        self.run_command()
        rows = list(AuditEntry.objects.order_by("id"))[before:]
        self.assertEqual(
            sorted(r.action for r in rows),
            ["grant.add"] * 3 + ["membership.restore"] * 3 + ["tenant.convert", "tenant.restore"],
        )
        for r in rows:
            self.assertEqual((r.actor_id, r.detail["via"], r.detail["issue"], r.tenant_id), (None, "management command", "stemcell-agora#32", tenant.pk))
        self.assertEqual(
            {r.role for r in rows if r.action == "grant.add"}, {"agora.tenant_owner", "moab.owner", "agora.tenant_admin"}
        )

    def test_re_running_changes_nothing_and_never_undoes_a_later_revoke(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        self.run_command()
        # the new owner removes nina's admin access in the app; a second run of the command must not hand it back
        access.revoke_role(owner, nina, tenancy.root_of(tenant), "agora.tenant_admin")
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        self.assertIn("nothing to restore", self.run_command())
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)

    def test_an_instance_the_corrected_migration_converted_or_the_operator_repaired_by_hand_needs_nothing(self):
        testkit.World()  # an ordinary, healthy single-tenant instance, as bootstrap_tenant leaves it
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        self.assertIn("nothing to restore", self.run_command())
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)

    def test_it_refuses_an_instance_with_more_than_one_tenant_and_changes_nothing(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        tenancy.create_tenant("Eagle Bridges", "eagle")
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        with self.assertRaisesMessage(CommandError, "exactly one tenant"):
            self.run_command()
        self.assertFalse(tenancy.get_tenant(id=tenant.pk).is_active)
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)

    def test_it_refuses_a_tenant_a_person_retired(self):
        tenant, root = tenancy.create_tenant("Acme", "acme")
        tenancy.set_tenant_active(tenant, False)
        with self.assertRaisesMessage(CommandError, "not retired by the platform-layer migration"):
            self.run_command()
        self.assertFalse(tenancy.get_tenant(id=tenant.pk).is_active)

    def test_with_no_first_administrator_on_record_it_fails_whole_until_an_owner_is_named(self):
        tenant, root = tenancy.create_tenant("jungleSTEM", "platform")
        sam, nina = (accounts.create_user(e, e.split("@")[0], testkit.PASSWORD) for e in ("sam@jungle.example", "nina@jungle.example"))
        for u in (sam, nina):
            accounts.add_membership(u, tenant)
        Grant.objects.create(user=sam, node=root, role="agora.platform_support")
        MIGRATION.retire_tenants(live_apps, [tenant.pk])

        with self.assertRaisesMessage(CommandError, "--owner-email"):
            self.run_command()
        self.assertFalse(tenancy.get_tenant(id=tenant.pk).is_active)  # rolled back whole: still exactly as the migration left it
        self.assertEqual(accounts.members_of(tenant, active_only=True), [])

        self.run_command("--owner-email", "Nina@Jungle.example")
        self.assertTrue(access.authority(nina).has_permission(tenancy.root_of(tenant), "identity.accounts.manage"))
        self.assertFalse(Grant.objects.filter(user=sam).exists())

    def test_an_owner_cannot_be_named_for_a_tenant_that_has_one_or_for_a_non_member(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        with self.assertRaisesMessage(CommandError, "not an active member"):
            self.run_command("--owner-email", "gone@jungle.example")
        self.assertFalse(tenancy.get_tenant(id=tenant.pk).is_active)  # the refusal rolled the restore back too
        with self.assertRaisesMessage(CommandError, "already has an owner"):
            self.run_command("--owner-email", "sam@jungle.example")
        self.assertFalse(Grant.objects.filter(user=sam).exists())
        self.assertTrue(self.run_command("--owner-email", "owner@jungle.example"))  # naming the existing owner is fine (idempotent)

    def test_an_explicit_slug_wins_and_a_later_override_on_the_active_tenant_is_ignored(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        out = self.run_command("--slug", "jungle")
        self.assertEqual(tenancy.get_tenant(id=tenant.pk).slug, "jungle")
        self.assertIn("slug 'platform' -> 'jungle'", out)
        # The tenant is active. A second run does not process --slug, reserved or otherwise.
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        again = self.run_command("--slug", "platform")
        self.assertIn("nothing to restore", again)
        self.assertNotIn("reserved", again)
        self.assertEqual(tenancy.get_tenant(id=tenant.pk).slug, "jungle")
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)

    def test_a_reserved_slug_requested_while_the_tenant_is_still_retired_uses_the_name(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant()
        out = self.run_command("--slug", "platform")
        self.assertEqual(tenancy.get_tenant(id=tenant.pk).slug, "junglestem")
        self.assertIn("reserved", out)
        self.assertIn("slug 'platform' -> 'junglestem'", out)
        self.assertTrue(tenancy.get_tenant(id=tenant.pk).is_active)

    def test_restore_uses_the_tenant_id_when_the_name_slugifies_to_empty(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant(name="!!!")
        out = self.run_command()
        restored = tenancy.get_tenant(id=tenant.pk)
        self.assertEqual(restored.slug, str(tenant.pk))
        self.assertNotEqual(restored.slug, "platform")
        self.assertIn("tenant id", out)
        self.assertEqual(AuditEntry.objects.get(action="tenant.convert", tenant=tenant).after["slug"], str(tenant.pk))

    def test_restore_uses_the_tenant_id_when_the_name_slugifies_to_platform(self):
        tenant, root, owner, sam, nina, gone = self.retired_sole_tenant(name="Platform")
        out = self.run_command()
        restored = tenancy.get_tenant(id=tenant.pk)
        self.assertEqual(restored.slug, str(tenant.pk))
        self.assertNotEqual(restored.slug, "platform")
        self.assertIn("tenant id", out)
        self.assertEqual(AuditEntry.objects.get(action="tenant.convert", tenant=tenant).after["slug"], str(tenant.pk))

    def test_an_unrelated_active_sole_tenant_ignores_a_slug_override(self):
        tenant, root = tenancy.create_tenant("Acme", "acme")
        owner = accounts.create_user("pat@acme.example", "Pat", testkit.PASSWORD)
        accounts.add_membership(owner, tenant)
        Grant.objects.create(user=owner, node=root, role="agora.tenant_owner")
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        self.assertIn("nothing to restore", self.run_command("--slug", "renamed"))
        self.assertEqual(tenancy.get_tenant(id=tenant.pk).slug, "acme")
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)

    def test_an_unrelated_active_sole_tenant_ignores_an_owner_override(self):
        """A live member with no effective owner is not minted one: the override never runs without a retirement record."""
        tenant, root = tenancy.create_tenant("Acme", "acme")
        member = accounts.create_user("pat@acme.example", "Pat", testkit.PASSWORD)
        accounts.add_membership(member, tenant)
        counts = (AuditEntry.objects.count(), Grant.objects.count())
        self.assertIn("nothing to restore", self.run_command("--owner-email", "pat@acme.example"))
        self.assertFalse(Grant.objects.filter(user=member).exists())
        self.assertEqual(tenancy.get_tenant(id=tenant.pk).slug, "acme")
        self.assertTrue(tenancy.get_tenant(id=tenant.pk).is_active)
        self.assertEqual((AuditEntry.objects.count(), Grant.objects.count()), counts)


class RestoreSoleTenantConcurrencyTests(TransactionTestCase):
    """Two overlapping repair runs, each on its own database connection (so each really is a separate transaction). The append-only
    tables refuse TRUNCATE, which is how a TransactionTestCase resets the database, so those guards are lifted around that reset only."""

    GUARDS = """SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                WHERE t.tgfoid = 'agora_forbid_change'::regproc AND (t.tgtype & 32) = 32"""  # tgtype bit 32: fires on TRUNCATE

    def _set_guards(self, action):
        with connection.cursor() as cur:
            cur.execute(self.GUARDS)
            for table, trigger in cur.fetchall():
                cur.execute(f'ALTER TABLE "{table}" {action} TRIGGER "{trigger}"')

    def _fixture_teardown(self):
        self._set_guards("DISABLE")
        try:
            super()._fixture_teardown()
        finally:
            self._set_guards("ENABLE")

    def test_overlapping_runs_with_different_slugs_repair_once_and_the_loser_changes_nothing(self):
        tenant, *_ = RestoreSoleTenantTests.retired_sole_tenant(self)
        first_in, second_at_lock, release_first = threading.Event(), threading.Event(), threading.Event()
        results, errors = {}, []
        real_replay, real_lock = access._replay_retirement, tenancy.lock_tenant

        def replay(*args, **kwargs):  # the first run holds its transaction open here, after deciding the tenant is inactive
            if threading.current_thread().name == "first":
                first_in.set()
                self.assertTrue(release_first.wait(15))
            return real_replay(*args, **kwargs)

        def lock(*args, **kwargs):  # tell the test the second run has arrived at the point where it decides
            if threading.current_thread().name == "second":
                second_at_lock.set()
            return real_lock(*args, **kwargs)

        def run(name, slug):
            try:
                results[name] = access.restore_sole_tenant(slug=slug)
            except BaseException as exc:  # reported on the main thread
                errors.append(exc)
            finally:
                connection.close()

        with mock.patch.object(access, "_replay_retirement", replay), mock.patch.object(tenancy, "lock_tenant", lock):
            first = threading.Thread(target=run, args=("first", "alpha"), name="first")
            second = threading.Thread(target=run, args=("second", "beta"), name="second")
            first.start()
            self.assertTrue(first_in.wait(15))
            second.start()
            self.assertTrue(second_at_lock.wait(15))
            second.join(1)  # the second run must be held at the tenant, not racing past it
            self.assertTrue(second.is_alive())
            release_first.set()
            first.join(30)
            second.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(results["first"].changes[0], "tenant and corporate node reactivated")
        self.assertEqual(results["second"].changes, [])
        current = tenancy.get_tenant(id=tenant.pk)
        self.assertTrue(current.is_active)
        self.assertEqual(current.slug, "alpha")  # the loser's slug did not replace the winner's
        for action in ("tenant.restore", "tenant.convert"):
            self.assertEqual(AuditEntry.objects.filter(action=action).count(), 1, action)
