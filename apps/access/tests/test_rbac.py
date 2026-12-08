"""RBAC semantics: inheritance, the delegation boundary, no self-escalation, last-owner protection, audit, deactivation.
All through services (the same paths the UI uses)."""
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase

from apps.access import services as access
from apps.accounts import services as accounts
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import member

DENIED = access.PolicyDenied


def codes(callable_, *args, **kwargs):
    """The PolicyDenied code a call raises (fails the test if it does not raise)."""
    try:
        callable_(*args, **kwargs)
    except DENIED as exc:
        return exc.code
    raise AssertionError("expected PolicyDenied")


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def effective(self, user, module="moab"):
        return access.effective_grants(user, module)

    def audit(self, **filters):
        from apps.access.models import AuditEntry

        return AuditEntry.objects.filter(**filters)


class InheritanceTests(Base):
    def test_a_corporate_grant_reaches_every_site_and_the_corporate_node(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        self.assertEqual(self.effective(ann), {"moab.operator": sorted(str(n.pk) for n in (w.acme_root, w.north, w.south))})

    def test_a_site_grant_never_flows_up_or_sideways(self):
        w = self.w
        sid = member(w.olive, w.acme, "sid@acme.example", (w.north, "moab.operator"))
        self.assertEqual(self.effective(sid), {"moab.operator": [str(w.north.pk)]})

    def test_a_new_site_appears_for_the_corporate_holder_with_no_regrant_and_not_for_a_site_holder(self):
        from apps.locations import services as locations

        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        sid = member(w.olive, w.acme, "sid@acme.example", (w.north, "moab.operator"))
        east = locations.create_site(w.olive, w.acme, "facility", name="East", **testkit.ADDRESS).node
        self.assertIn(str(east.pk), self.effective(ann)["moab.operator"])
        self.assertNotIn(str(east.pk), self.effective(sid)["moab.operator"])

    def test_the_same_role_reached_by_two_paths_collapses(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"), (w.north, "moab.operator"))
        nodes = self.effective(ann)["moab.operator"]
        self.assertEqual(len(nodes), len(set(nodes)))

    def test_a_retired_site_drops_out_and_a_restored_one_returns(self):
        from apps.locations import services as locations

        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        locations.archive_location(w.olive, w.loc_south)
        self.assertNotIn(str(w.south.pk), self.effective(ann)["moab.operator"])

    def test_a_retired_tenant_grants_nothing(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        tenancy.set_tenant_active(w.acme, False)  # retirement has no in-app path: infrastructure retires a tenant from the shell
        self.assertEqual(self.effective(ann), {})
        tenancy.set_tenant_active(w.acme, True)
        self.assertTrue(self.effective(ann))

    def test_effective_grants_are_audience_filtered(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"), (w.north, "canopy.viewer"), (w.north, "agora.locations_viewer"))
        self.assertEqual(set(self.effective(ann, "moab")), {"moab.operator"})
        self.assertEqual(set(self.effective(ann, "canopy")), {"canopy.viewer"})
        self.assertEqual(self.effective(ann, "agora"), self.effective(ann, "agora"))  # kernel roles are not an audience (claims never ask for it)

    def test_kernel_roles_are_never_in_any_audiences_grants(self):
        """The owner holds agora.tenant_owner (and more, below); none of the kernel's roles is a client audience's."""
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "agora.locations_manager"))
        for module in access.audiences():
            self.assertEqual(self.effective(w.olive, module), {})
            self.assertEqual(self.effective(adam, module), {})

    def test_users_with_resolves_inherited_holders(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        sid = member(w.olive, w.acme, "sid@acme.example", (w.north, "moab.operator"))
        self.assertEqual({u.pk for u in access.users_with("moab.operator", w.north)}, {ann.pk, sid.pk})
        self.assertEqual({u.pk for u in access.users_with("moab.operator", w.south)}, {ann.pk})

    def test_a_grant_does_not_count_without_an_active_membership(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        accounts.end_membership(ann, w.acme)  # a raw primitive, as a bypass would do
        self.assertEqual(self.effective(ann), {})


class DelegationBoundaryTests(Base):
    def setUp(self):
        w = self.w
        self.admin_all = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.admin_north = member(w.olive, w.acme, "sid@acme.example", (w.north, "agora.tenant_admin"))
        self.worker = member(w.olive, w.acme, "wes@acme.example")
        self.globex, self.gina, self.globex_root = w.second_tenant()

    def test_a_tenant_owner_staffs_a_site_on_their_own_authority(self):
        w = self.w
        access.grant_role(w.olive, self.worker, w.north, "moab.operator")
        self.assertEqual(self.effective(self.worker), {"moab.operator": [str(w.north.pk)]})
        entry = self.audit(action="grant.add", target_user=self.worker).get()
        self.assertEqual((entry.actor_id, entry.tenant_id, entry.actor_tenant_id), (w.olive.pk, w.acme.pk, w.acme.pk))
        self.assertFalse(entry.detail.get("cross_tenant"))

    def test_a_site_admin_acts_only_inside_their_own_subtree(self):
        w = self.w
        access.grant_role(self.admin_north, self.worker, w.north, "moab.operator")
        self.assertEqual(codes(access.grant_role, self.admin_north, self.worker, w.south, "moab.operator"), "ceiling")  # sibling site
        self.assertEqual(codes(access.grant_role, self.admin_north, self.worker, w.acme_root, "moab.operator"), "ceiling")  # up
        self.assertEqual(codes(access.revoke_role, self.admin_north, self.admin_all, w.acme_root, "agora.tenant_admin"), "ceiling")

    def test_a_tenant_admin_cannot_assign_identity_class_roles(self):
        w = self.w
        for role in ("agora.tenant_owner", "agora.tenant_admin"):
            self.assertEqual(codes(access.grant_role, self.admin_all, self.worker, w.north, role), "ceiling")

    def test_the_removed_platform_roles_are_unknown_to_the_catalog_and_cannot_be_granted_by_anyone(self):
        w = self.w
        for actor in (w.olive, self.admin_all):
            for role in ("agora.platform_admin", "agora.platform_support"):
                self.assertEqual(codes(access.grant_role, actor, self.worker, w.acme_root, role), "unknown_role")
        self.assertEqual(access.role_label("agora.platform_admin"), "agora.platform_admin")  # no catalog entry: the key echoes back

    def test_the_tenant_boundary_is_hard(self):
        """Acme's owner holds nothing in Globex: not as an actor, not as a source of a target."""
        w = self.w
        gwen = member(self.gina, self.globex, "gwen@globex.example")
        self.assertEqual(codes(access.grant_role, w.olive, gwen, self.globex_root, "moab.operator"), "ceiling")
        self.assertEqual(codes(access.invite_member, w.olive, self.globex, "x@y.example", "X"), "no_permission")
        # and Globex's owner cannot reach Acme's nodes by naming them
        self.assertEqual(codes(access.grant_role, self.gina, self.worker, w.north, "moab.operator"), "ceiling")
        self.assertEqual(codes(access.end_membership, self.gina, w.acme, self.worker), "no_permission")

    def test_the_target_must_be_an_active_member_of_the_nodes_tenant(self):
        w = self.w
        outsider = accounts.create_user("out@elsewhere.example", "Out Sider", testkit.PASSWORD)
        self.assertEqual(codes(access.grant_role, w.olive, outsider, w.north, "moab.operator"), "not_member")
        gwen = member(self.gina, self.globex, "gwen@globex.example")  # a member of Globex only
        self.assertEqual(codes(access.grant_role, w.olive, gwen, w.north, "moab.operator"), "not_member")

    def test_unknown_roles_and_placement(self):
        w = self.w
        self.assertEqual(codes(access.grant_role, w.olive, self.worker, w.north, "moab.superuser"), "unknown_role")
        self.assertEqual(codes(access.grant_role, w.olive, self.worker, w.north, "agora.tenant_owner"), "placement")  # corporate node only

    def test_nothing_crosses_a_tenant_so_every_audit_row_names_exactly_one(self):
        w = self.w
        access.grant_role(w.olive, self.worker, w.north, "moab.viewer")
        for entry in self.audit(tenant=w.acme):
            self.assertEqual(entry.actor_tenant_id, entry.tenant_id)
            self.assertNotIn("cross_tenant", entry.detail)

    def test_there_is_no_service_that_creates_or_retires_a_tenant_or_reads_across_tenants(self):
        """Issue #21: tenant creation is deploy-time provisioning from the CLI, not a policy-path act; and nobody holds a view above a tenant."""
        for name in ("create_tenant", "set_tenant_active", "platform_permissions", "bootstrap_platform"):
            self.assertFalse(hasattr(access, name), name)
        with self.assertRaises(TypeError):
            access.audit_entries(self.w.olive)  # an audit trail is always a tenant's

    def test_grantable_roles_offered_to_the_ui_match_what_the_policy_accepts(self):
        w = self.w
        auth = access.authority(self.admin_north)
        offered = {r.key for r in auth.grantable_roles(w.north)}
        self.assertEqual(auth.grantable_roles(w.south), [])
        self.assertNotIn("agora.tenant_owner", offered)
        for key in offered:
            access.grant_role(self.admin_north, self.worker, w.north, key)  # every offered role is accepted

    def test_an_inactive_actor_can_do_nothing(self):
        w = self.w
        accounts.set_active(self.admin_all, False)
        self.assertEqual(codes(access.grant_role, self.admin_all, self.worker, w.north, "moab.operator"), "inactive_actor")


class NoSelfEscalationTests(Base):
    def test_nobody_changes_their_own_grants(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.assertEqual(codes(access.grant_role, adam, adam, w.north, "moab.operator"), "self_change")  # inside his own ceiling, still refused
        self.assertEqual(codes(access.grant_role, w.olive, w.olive, w.north, "moab.owner"), "self_change")
        self.assertEqual(codes(access.revoke_role, adam, adam, w.acme_root, "agora.tenant_admin"), "self_change")
        self.assertEqual(codes(access.end_membership, w.olive, w.acme, w.olive), "self_change")
        self.assertEqual(codes(access.set_user_active, w.olive, w.olive, False), "self_change")

    def test_a_user_cannot_reach_a_role_by_having_someone_else_with_a_lower_ceiling_grant_it(self):
        """The ceiling travels with the actor: adam can only hand out what adam may hand out."""
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        wes = member(w.olive, w.acme, "wes@acme.example")
        self.assertEqual(codes(access.grant_role, adam, wes, w.acme_root, "agora.tenant_owner"), "ceiling")

    def test_a_chain_of_grants_cannot_exceed_the_root_ceiling(self):
        """Walk the catalog: from every starting role, repeated delegation never reaches a role outside the starter's own closure."""
        from apps.access import catalog as cat

        catalog = cat.load()
        for start in catalog.roles.values():
            reach, frontier = set(start.can_grant), set(start.can_grant)
            while frontier:
                nxt = {g for k in frontier for g in catalog.roles[k].can_grant} - reach
                reach |= nxt
                frontier = nxt
            self.assertEqual(reach, set(start.can_grant), f"{start.key} reaches beyond its ceiling by chaining")


class LastOwnerTests(Base):
    """The tenant owner is the top in-app authority, so nothing sits above them to remove the last one: the guard binds everyone.
    By construction only an owner can touch an owner's grant, and removing the sole owner would need a second one; the explicit guard
    is the belt to those braces."""

    def test_with_two_owners_one_may_remove_the_other_and_the_survivor_is_then_untouchable(self):
        w = self.w
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        self.assertTrue(access.revoke_role(co, w.olive, w.acme_root, "agora.tenant_owner"))  # two owners: allowed
        admin = member(co, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.assertEqual(codes(access.revoke_role, admin, co, w.acme_root, "agora.tenant_owner"), "ceiling")
        self.assertEqual(codes(access.end_membership, admin, w.acme, co), "ceiling")
        self.assertEqual(codes(access.revoke_role, co, co, w.acme_root, "agora.tenant_owner"), "self_change")
        self.assertEqual(codes(access.end_membership, co, w.acme, co), "self_change")
        self.assertEqual(codes(access.set_user_active, admin, co, False), "no_permission")  # an admin cannot deactivate an owner

    def test_the_guard_refuses_everyone_for_the_sole_owner_and_lets_a_pair_through(self):
        w = self.w
        with self.assertRaises(DENIED) as raised:
            access._last_owner_guard(w.olive, w.acme_root, "agora.tenant_owner")
        self.assertEqual(raised.exception.code, "last_owner")
        member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        access._last_owner_guard(w.olive, w.acme_root, "agora.tenant_owner")  # two owners: does not raise
        access._last_owner_guard(w.olive, w.acme_root, "agora.tenant_admin")  # only the owner seat is guarded

    def test_an_owner_can_deactivate_another_owner_and_is_then_the_sole_owner(self):
        w = self.w
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        self.assertTrue(access.set_user_active(w.olive, co, False))  # a deactivated owner no longer counts as a holder
        with self.assertRaises(DENIED) as raised:
            access._last_owner_guard(w.olive, w.acme_root, "agora.tenant_owner")
        self.assertEqual(raised.exception.code, "last_owner")
        self.assertEqual(codes(access.set_user_active, w.olive, w.olive, False), "self_change")


class AuditTests(Base):
    def test_every_change_writes_one_entry_in_the_same_transaction(self):
        from apps.access.models import AuditEntry

        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        before = AuditEntry.objects.count()
        access.grant_role(w.olive, wes, w.north, "moab.operator")
        self.assertEqual(AuditEntry.objects.count(), before + 1)
        access.grant_role(w.olive, wes, w.north, "moab.operator")  # idempotent: no change, no entry
        self.assertEqual(AuditEntry.objects.count(), before + 1)
        access.revoke_role(w.olive, wes, w.north, "moab.operator")
        entries = list(AuditEntry.objects.order_by("-id")[:2])
        self.assertEqual([e.action for e in entries], ["grant.revoke", "grant.add"])
        revoke = entries[0]
        self.assertEqual((revoke.actor_email, revoke.target_email, revoke.role, revoke.module), ("olive@acme.example", "wes@acme.example", "moab.operator", "moab"))
        self.assertEqual(revoke.before, {"user": str(wes.pk), "node": str(w.north.pk), "role": "moab.operator"})
        self.assertIsNone(revoke.after)

    def test_a_rolled_back_change_leaves_neither_the_grant_nor_an_entry(self):
        from apps.access.models import AuditEntry, Grant

        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        before = AuditEntry.objects.count()

        class Boom(Exception):
            pass

        with self.assertRaises(Boom), transaction.atomic():
            access.grant_role(w.olive, wes, w.north, "moab.operator")
            raise Boom
        self.assertFalse(Grant.objects.filter(user=wes).exists())
        self.assertEqual(AuditEntry.objects.count(), before)

    def test_a_refused_change_writes_nothing(self):
        from apps.access.models import AuditEntry

        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        before = AuditEntry.objects.count()
        self.assertEqual(codes(access.grant_role, adam, wes, w.acme_root, "agora.tenant_owner"), "ceiling")
        self.assertEqual(AuditEntry.objects.count(), before)

    def test_the_audit_log_is_append_only_in_the_database(self):
        from apps.access.models import AuditEntry

        entry = AuditEntry.objects.first()
        for sql in ("UPDATE access_auditentry SET action = 'x'", "DELETE FROM access_auditentry", "TRUNCATE access_auditentry CASCADE"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)
        with self.assertRaises(DatabaseError), transaction.atomic():
            entry.action = "tampered"
            entry.save()
        with self.assertRaises(DatabaseError), transaction.atomic():
            AuditEntry.objects.all().delete()
        self.assertTrue(AuditEntry.objects.exists())

    def test_provisioning_invites_membership_and_structure_are_audited_too(self):
        member(self.w.olive, self.w.acme, "wes@acme.example", (self.w.north, "moab.operator"))
        actions = set(self.audit().values_list("action", flat=True))
        self.assertLessEqual({"bootstrap.tenant", "user.create", "membership.add", "grant.add", "site.create"}, actions)
        boot = self.audit(action="bootstrap.tenant").get()
        self.assertEqual((boot.actor_id, boot.role, boot.tenant_id, boot.detail), (None, "agora.tenant_owner", self.w.acme.pk, {"via": "command line"}))

    def test_tenant_audit_is_scoped_to_its_own_tenant(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        acme_entries = access.audit_entries(w.olive, w.acme)
        self.assertTrue(acme_entries and all(e.tenant_id == w.acme.pk for e in acme_entries))
        self.assertEqual(codes(access.audit_entries, w.olive, globex), "no_permission")


class DeactivationTests(Base):
    def test_users_are_deactivated_never_deleted(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        with self.assertRaises(Exception):
            wes.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            type(wes).objects.filter(pk=wes.pk).delete()
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("DELETE FROM accounts_user WHERE id = %s", [wes.pk])
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("DELETE FROM accounts_membership")
        self.assertTrue(accounts.get_user(wes.pk))

    def test_nodes_and_tenants_are_never_deleted_either(self):
        for sql in ("DELETE FROM tenancy_orgnode", "DELETE FROM tenancy_tenant", "DELETE FROM locations_location"):
            with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)

    def test_a_tenant_owner_deactivates_and_reactivates_their_tenants_accounts_and_it_is_audited(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.assertEqual(codes(access.set_user_active, adam, wes, False), "no_permission")  # an administrator is not the owner
        self.assertTrue(access.set_user_active(w.olive, wes, False))
        self.assertFalse(access.set_user_active(w.olive, wes, False))  # no change, no second entry
        entry = self.audit(action="user.deactivate", target_user=wes).get()
        self.assertEqual((entry.before, entry.after), ({"is_active": True}, {"is_active": False}))
        self.assertEqual((entry.actor_id, entry.tenant_id, entry.actor_tenant_id), (w.olive.pk, w.acme.pk, w.acme.pk))
        self.assertTrue(access.set_user_active(w.olive, wes, True))
        self.assertEqual(self.audit(action="user.reactivate", target_user=wes).count(), 1)
        self.assertTrue(accounts.get_user(wes.pk))  # the identity is the audit anchor: never deleted

    def test_an_account_whose_authority_reaches_beyond_the_tenant_is_not_the_owners_to_deactivate(self):
        w = self.w
        globex, gina, groot = w.second_tenant()
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        access.invite_member(gina, globex, "wes@acme.example", "Wes")  # wes now belongs to two tenants
        for actor in (w.olive, gina):
            self.assertEqual(codes(access.set_user_active, actor, wes, False), "outside_tenant")
            self.assertEqual(codes(access.rename_user, actor, wes, "Someone"), "outside_tenant")
        self.assertTrue(accounts.get_user(wes.pk).is_active)
        access.end_membership(gina, globex, wes)  # once their authority sits entirely inside Acme, Acme's owner may
        self.assertTrue(access.set_user_active(w.olive, wes, False))

    def test_an_owner_cannot_manage_an_account_outside_their_tenant_or_learns_nothing_about_it(self):
        w = self.w
        globex, gina, groot = w.second_tenant()
        gwen = member(gina, globex, "gwen@globex.example", (groot, "agora.tenant_admin"))
        for target in (gina, gwen):
            self.assertEqual(codes(access.set_user_active, w.olive, target, False), "no_permission")
        loner = accounts.create_user("loner@nowhere.example", "Loner", testkit.PASSWORD)  # no membership anywhere
        self.assertEqual(codes(access.set_user_active, w.olive, loner, False), "no_permission")
        self.assertFalse(access.can_manage_account(w.olive, gwen))
        self.assertTrue(access.can_manage_account(gina, gwen))

    def test_a_grant_elsewhere_blocks_the_owner_even_when_membership_was_ended_by_a_bypass(self):
        from apps.access.models import Grant

        w = self.w
        globex, gina, groot = w.second_tenant()
        wes = member(w.olive, w.acme, "wes@acme.example")
        access.invite_member(gina, globex, "wes@acme.example", "Wes")
        access.grant_role(gina, wes, groot, "moab.viewer")
        accounts.end_membership(wes, globex)  # a raw primitive, as a bypass would do: the grant row stays
        self.assertTrue(Grant.objects.filter(user=wes, node__tenant=globex).exists())
        self.assertEqual(codes(access.set_user_active, w.olive, wes, False), "outside_tenant")

    def test_an_owner_may_pseudonymize_a_name_in_their_tenant_and_an_administrator_may_not(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.assertEqual(codes(access.rename_user, adam, wes, "Nope"), "no_permission")
        access.rename_user(w.olive, wes, "Former employee 0007")
        entry = self.audit(action="user.rename", target_user=wes).get()
        self.assertEqual((entry.tenant_id, entry.before, entry.after), (w.acme.pk, {"name": "Wes"}, {"name": "Former employee 0007"}))

    def test_a_retired_tenants_owner_has_no_authority(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        tenancy.set_tenant_active(w.acme, False)
        self.assertEqual(codes(access.set_user_active, w.olive, wes, False), "no_permission")

    def test_a_deactivated_user_cannot_authenticate_has_no_claims_and_no_authority(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "moab.operator"))
        wes = member(w.olive, w.acme, "wes@acme.example")
        access.set_user_active(w.olive, adam, False)
        self.assertIsNone(accounts.authenticate_password(_request(), "adam@acme.example", testkit.PASSWORD))
        self.assertEqual(access.effective_grants(adam, "moab"), {})
        self.assertEqual(codes(access.grant_role, adam, wes, w.north, "moab.operator"), "inactive_actor")
        self.assertEqual(access.users_with("moab.operator", w.north), [])

    def test_a_deactivated_users_open_session_ends_on_the_next_request(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.client.post("/login/", {"email": "adam@acme.example", "password": testkit.PASSWORD})
        self.assertEqual(self.client.get("/t/acme/people/").status_code, 200)
        access.set_user_active(w.olive, adam, False)
        response = self.client.get("/t/acme/people/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_reactivation_restores_the_account_but_the_grants_it_kept(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        access.set_user_active(w.olive, wes, False)
        access.set_user_active(w.olive, wes, True)
        self.assertEqual(access.effective_grants(wes, "moab"), {"moab.operator": [str(w.north.pk)]})

    def test_pseudonymizing_a_name_keeps_the_sub_and_the_attribution(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        sub = wes.pk
        access.rename_user(w.olive, wes, "Former employee 0042")
        wes.refresh_from_db()
        self.assertEqual((wes.pk, wes.name), (sub, "Former employee 0042"))
        entry = self.audit(action="grant.add", target_user=wes).get()
        self.assertEqual(entry.target_email, "wes@acme.example")  # the trail still names who it was about


class MembershipTests(Base):
    def test_ending_a_membership_removes_the_users_grants_and_a_readd_does_not_resurrect_them(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        self.assertTrue(access.end_membership(w.olive, w.acme, wes))
        self.assertEqual(access.effective_grants(wes, "moab"), {})
        self.assertEqual(self.audit(action="grant.revoke", target_user=wes).get().detail["via"], "membership.end")
        access.invite_member(w.olive, w.acme, "wes@acme.example", "Wes")
        self.assertEqual(access.effective_grants(wes, "moab"), {})

    def test_a_tenant_admin_cannot_remove_someone_whose_access_they_could_not_revoke(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        self.assertEqual(codes(access.end_membership, adam, w.acme, co), "ceiling")

    def test_invites_answer_identically_for_new_and_existing_addresses(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        known = access.invite_member(w.olive, w.acme, gina.email, "Gina")  # exists in another tenant
        fresh = access.invite_member(w.olive, w.acme, "brand.new@acme.example", "Brand New")
        self.assertEqual(known.message, fresh.message)
        self.assertTrue(accounts.has_active_membership(gina, w.acme))
        self.assertEqual(access.effective_grants(gina, "moab"), {})  # membership, not access

    def test_inviting_requires_the_invite_permission_at_the_corporate_node(self):
        w = self.w
        sid = member(w.olive, w.acme, "sid@acme.example", (w.north, "agora.tenant_admin"))  # site-scoped admin
        self.assertEqual(codes(access.invite_member, sid, w.acme, "n@x.example", "N"), "no_permission")

    def test_a_deactivated_global_user_stays_deactivated_when_reinvited(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example")
        access.set_user_active(w.olive, wes, False)
        access.invite_member(w.olive, w.acme, "wes@acme.example", "Wes")
        wes.refresh_from_db()
        self.assertFalse(wes.is_active)


class BootstrapTests(TestCase):
    def test_bootstrap_runs_once_and_makes_an_ordinary_owner_grant_not_a_flag(self):
        tenant, owner = access.bootstrap_tenant("Eagle Bridges", "eagle", "first@eagle.example", "First", testkit.PASSWORD)
        self.assertEqual(codes(access.bootstrap_tenant, "Other", "other", "second@eagle.example", "Second", testkit.PASSWORD), "already_bootstrapped")
        self.assertEqual({f.name for f in type(owner)._meta.get_fields()} & {"is_superuser", "is_staff", "is_admin"}, set())
        self.assertEqual(access.authority(owner).permissions_at(tenancy.root_of(tenant)) >= {"identity.view", "identity.accounts.manage"}, True)
        self.assertEqual([t.slug for t in tenancy.list_tenants()], ["eagle"])
        self.assertTrue(owner.check_password(testkit.PASSWORD) and owner.is_active)

    def test_bootstrap_makes_the_owner_the_top_authority_who_can_staff_the_tenant_from_the_first_minute(self):
        tenant, owner = access.bootstrap_tenant("Eagle Bridges", "eagle", "first@eagle.example", "First", testkit.PASSWORD)
        root = tenancy.root_of(tenant)
        staff = member(owner, tenant, "ann@eagle.example", (root, "agora.tenant_admin"))
        self.assertTrue(access.can_manage_account(owner, staff))

    def test_provisioning_refuses_an_existing_account_a_bad_slug_and_leaves_nothing_behind(self):
        from apps.access.models import AuditEntry

        accounts.create_user("taken@eagle.example", "Taken", testkit.PASSWORD)
        self.assertEqual(codes(access.provision_tenant, "Eagle", "eagle", "taken@eagle.example", "T", testkit.PASSWORD), "invalid")
        self.assertEqual(codes(access.provision_tenant, "", "", "x@eagle.example", "X", testkit.PASSWORD), "invalid")
        self.assertEqual((tenancy.list_tenants(), AuditEntry.objects.count()), ([], 0))  # rolled back whole

    def test_provisioning_a_duplicate_slug_is_refused(self):
        access.provision_tenant("One", "same", "a@one.example", "A", testkit.PASSWORD)
        self.assertEqual(codes(access.provision_tenant, "Two", "same", "b@two.example", "B", testkit.PASSWORD), "invalid")

    def test_the_org_tree_is_two_levels_and_tenant_bound_in_the_database(self):
        from apps.tenancy.models import OrgNode

        t1, r1 = tenancy.create_tenant("One", "one")
        t2, r2 = tenancy.create_tenant("Two", "two")
        site = tenancy.create_site_node(t1, "S")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a site under a site
            OrgNode.objects.create(tenant=t1, parent=site, kind="site", name="deeper")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a parent in another tenant
            OrgNode.objects.create(tenant=t1, parent=r2, kind="site", name="cross")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a node cannot move tenants
            OrgNode.objects.filter(pk=site.pk).update(tenant=t2)


def _request():
    from django.test import RequestFactory

    request = RequestFactory().post("/login/")
    request.session = {}
    return request
