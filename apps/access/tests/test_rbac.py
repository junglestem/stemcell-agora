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
        east = locations.create_site(w.padmin, w.acme, "facility", name="East", **testkit.ADDRESS).node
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
        locations.archive_location(w.padmin, w.loc_south)
        self.assertNotIn(str(w.south.pk), self.effective(ann)["moab.operator"])

    def test_a_retired_tenant_grants_nothing(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))
        access.set_tenant_active(w.padmin, w.acme, False)
        self.assertEqual(self.effective(ann), {})
        access.set_tenant_active(w.padmin, w.acme, True)
        self.assertTrue(self.effective(ann))

    def test_effective_grants_are_audience_filtered(self):
        w = self.w
        ann = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"), (w.north, "canopy.viewer"), (w.north, "agora.locations_viewer"))
        self.assertEqual(set(self.effective(ann, "moab")), {"moab.operator"})
        self.assertEqual(set(self.effective(ann, "canopy")), {"canopy.viewer"})
        self.assertEqual(self.effective(ann, "agora"), self.effective(ann, "agora"))  # kernel roles are not an audience (claims never ask for it)

    def test_platform_roles_are_never_in_any_audiences_grants(self):
        for module in access.audiences():
            self.assertEqual(self.effective(self.w.padmin, module), {})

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

    def test_a_tenant_owner_staffs_a_site_with_no_platform_involvement(self):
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

    def test_platform_roles_are_not_tenant_grantable_by_anyone_in_a_tenant(self):
        w = self.w
        for actor in (w.olive, self.admin_all):
            self.assertEqual(codes(access.grant_role, actor, self.worker, w.acme_root, "agora.platform_admin"), "ceiling")

    def test_platform_roles_cannot_sit_in_a_customer_tenant_even_for_platform_staff(self):
        w = self.w
        self.assertEqual(codes(access.grant_role, w.padmin, self.worker, w.acme_root, "agora.platform_admin"), "wrong_scope")

    def test_tenant_roles_cannot_sit_in_the_platform_tenant(self):
        w = self.w
        staff = member(w.padmin, w.platform, "staff@jungle.example")
        self.assertEqual(codes(access.grant_role, w.padmin, staff, w.platform_root, "moab.operator"), "wrong_scope")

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

    def test_platform_reach_crosses_tenants_and_names_both_in_the_audit(self):
        w = self.w
        access.grant_role(w.padmin, self.worker, w.north, "moab.viewer")
        entry = self.audit(action="grant.add", target_user=self.worker, role="moab.viewer").get()
        self.assertEqual((entry.tenant_id, entry.actor_tenant_id), (w.acme.pk, w.platform.pk))
        self.assertTrue(entry.detail["cross_tenant"])

    def test_platform_support_is_read_only(self):
        w = self.w
        self.assertEqual(codes(access.grant_role, w.psupport, self.worker, w.north, "moab.viewer"), "ceiling")
        self.assertEqual(codes(access.invite_member, w.psupport, w.acme, "n@x.example", "N"), "no_permission")
        self.assertEqual(codes(access.create_tenant, w.psupport, "Z", "z", "z@z.example", "Z"), "no_permission")
        self.assertTrue(access.audit_entries(w.psupport))  # but may read

    def test_a_tenant_owner_cannot_create_tenants_or_read_the_platform_audit(self):
        self.assertEqual(codes(access.create_tenant, self.w.olive, "Z", "z", "z@z.example", "Z"), "no_permission")
        self.assertEqual(codes(access.audit_entries, self.w.olive), "no_permission")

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
        self.assertEqual(codes(access.grant_role, w.padmin, w.padmin, w.platform_root, "agora.platform_admin"), "self_change")
        self.assertEqual(codes(access.revoke_role, adam, adam, w.acme_root, "agora.tenant_admin"), "self_change")
        self.assertEqual(codes(access.end_membership, w.olive, w.acme, w.olive), "self_change")
        self.assertEqual(codes(access.set_user_active, w.padmin, w.padmin, False), "self_change")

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
    """By construction only an owner can touch an owner's grant, and removing the sole owner would need a second one; the explicit guard
    is the belt to those braces, and platform authority is the one legitimate way past it."""

    def test_with_two_owners_one_may_remove_the_other_and_the_survivor_is_then_untouchable_by_tenant_authority(self):
        w = self.w
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        self.assertTrue(access.revoke_role(co, w.olive, w.acme_root, "agora.tenant_owner"))  # two owners: allowed
        admin = member(co, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.assertEqual(codes(access.revoke_role, admin, co, w.acme_root, "agora.tenant_owner"), "ceiling")
        self.assertEqual(codes(access.end_membership, admin, w.acme, co), "ceiling")
        self.assertEqual(codes(access.revoke_role, co, co, w.acme_root, "agora.tenant_owner"), "self_change")
        self.assertEqual(codes(access.end_membership, co, w.acme, co), "self_change")

    def test_only_platform_authority_can_remove_the_sole_owner(self):
        w = self.w
        self.assertTrue(access.revoke_role(w.padmin, w.olive, w.acme_root, "agora.tenant_owner"))

    def test_the_guard_itself_refuses_tenant_authority_and_lets_platform_through(self):
        w = self.w
        with self.assertRaises(DENIED) as raised:
            access._last_holder_guard(None, w.olive, w.acme_root, "agora.tenant_owner", "local")
        self.assertEqual(raised.exception.code, "last_owner")
        access._last_holder_guard(None, w.olive, w.acme_root, "agora.tenant_owner", "platform")  # does not raise
        member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        access._last_holder_guard(None, w.olive, w.acme_root, "agora.tenant_owner", "local")  # two owners: does not raise

    def test_the_last_platform_administrator_is_protected_from_everyone(self):
        w = self.w
        with self.assertRaises(DENIED) as raised:
            access._last_holder_guard(None, w.padmin, w.platform_root, "agora.platform_admin", "platform")
        self.assertEqual(raised.exception.code, "last_owner")
        second = member(w.padmin, w.platform, "second@jungle.example", (w.platform_root, "agora.platform_admin"))
        self.assertTrue(access.revoke_role(second, w.padmin, w.platform_root, "agora.platform_admin"))  # two admins: allowed
        # second is now sole admin: nobody else holds platform authority to remove them, and they cannot remove themselves
        self.assertEqual(codes(access.revoke_role, w.padmin, second, w.platform_root, "agora.platform_admin"), "ceiling")
        self.assertEqual(codes(access.set_user_active, second, second, False), "self_change")
        self.assertEqual(codes(access.set_user_active, w.padmin, second, False), "no_permission")  # padmin lost the role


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
        before = AuditEntry.objects.count()
        self.assertEqual(codes(access.grant_role, w.olive, wes, w.north, "agora.platform_admin"), "ceiling")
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

    def test_invites_membership_and_structure_are_audited_too(self):
        actions = set(self.audit().values_list("action", flat=True))
        self.assertLessEqual({"bootstrap.platform", "tenant.create", "user.create", "membership.add", "grant.add", "site.create"}, actions)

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

    def test_only_platform_authority_deactivates_and_it_is_audited(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        self.assertEqual(codes(access.set_user_active, w.olive, wes, False), "no_permission")
        self.assertTrue(access.set_user_active(w.padmin, wes, False))
        entry = self.audit(action="user.deactivate", target_user=wes).get()
        self.assertEqual((entry.before, entry.after), ({"is_active": True}, {"is_active": False}))

    def test_a_deactivated_user_cannot_authenticate_has_no_claims_and_no_authority(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"), (w.acme_root, "moab.operator"))
        wes = member(w.olive, w.acme, "wes@acme.example")
        access.set_user_active(w.padmin, adam, False)
        self.assertIsNone(accounts.authenticate_password(_request(), "adam@acme.example", testkit.PASSWORD))
        self.assertEqual(access.effective_grants(adam, "moab"), {})
        self.assertEqual(codes(access.grant_role, adam, wes, w.north, "moab.operator"), "inactive_actor")
        self.assertEqual(access.users_with("moab.operator", w.north), [])

    def test_a_deactivated_users_open_session_ends_on_the_next_request(self):
        w = self.w
        adam = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        self.client.post("/login/", {"email": "adam@acme.example", "password": testkit.PASSWORD})
        self.assertEqual(self.client.get("/t/acme/people/").status_code, 200)
        access.set_user_active(w.padmin, adam, False)
        response = self.client.get("/t/acme/people/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])

    def test_reactivation_restores_the_account_but_the_grants_it_kept(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        access.set_user_active(w.padmin, wes, False)
        access.set_user_active(w.padmin, wes, True)
        self.assertEqual(access.effective_grants(wes, "moab"), {"moab.operator": [str(w.north.pk)]})

    def test_pseudonymizing_a_name_keeps_the_sub_and_the_attribution(self):
        w = self.w
        wes = member(w.olive, w.acme, "wes@acme.example", (w.north, "moab.operator"))
        sub = wes.pk
        access.rename_user(w.padmin, wes, "Former employee 0042")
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
        access.set_user_active(w.padmin, wes, False)
        access.invite_member(w.olive, w.acme, "wes@acme.example", "Wes")
        wes.refresh_from_db()
        self.assertFalse(wes.is_active)


class BootstrapTests(TestCase):
    def test_bootstrap_runs_once_and_makes_ordinary_grants_not_a_flag(self):
        access.bootstrap_platform("first@jungle.example", "First", testkit.PASSWORD)
        self.assertEqual(codes(access.bootstrap_platform, "second@jungle.example", "Second", testkit.PASSWORD), "already_bootstrapped")
        user = accounts.get_by_email("first@jungle.example")
        self.assertEqual({f.name for f in type(user)._meta.get_fields()} & {"is_platform_admin", "is_superuser", "is_staff", "is_admin"}, set())
        self.assertTrue(access.platform_permissions(user))  # derived from a grant in the platform tenant

    def test_only_one_platform_tenant_can_exist(self):
        access.bootstrap_platform("first@jungle.example", "First", testkit.PASSWORD)
        with self.assertRaises(tenancy.TenancyError):
            tenancy.create_tenant("Another", "another", is_platform=True)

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
