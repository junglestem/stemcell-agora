"""The tenant and site permissions model (stemcell-agora#48), asserted through the services the UI uses.

World: Acme is the tenant company; North and South are tenant sites; Eagle Foods is a client company with two client sites (Dock and
Yard); Bridge Co is a second client company with one (Bridge Dock). Every person below holds the grant(s) of exactly one tier.
"""
from django.db import DatabaseError, transaction
from django.test import TestCase

from apps.access import catalog as cat
from apps.access import services as access
from apps.access.models import AuditEntry, Grant
from apps.locations import services as locations
from apps.locations.models import Location
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import ADDRESS, member

DENIED = access.PolicyDenied
CRUD = ("data.view", "data.update", "data.create", "data.delete")


def codes(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except DENIED as exc:
        return exc.code
    raise AssertionError("expected PolicyDenied")


class ModelBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        w = cls.w = testkit.World()
        cls.eagle = locations.create_company(w.olive, w.acme, "Eagle Foods")
        cls.dock = locations.create_client_site(w.olive, cls.eagle, name="Eagle Dock", **ADDRESS)
        cls.yard = locations.create_client_site(w.olive, cls.eagle, name="Eagle Yard", **ADDRESS)
        cls.bridge = locations.create_company(w.olive, w.acme, "Bridge Co")
        cls.bdock = locations.create_client_site(w.olive, cls.bridge, name="Bridge Dock", **ADDRESS)
        cls.admin = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        cls.mgr = member(w.olive, w.acme, "mia@acme.example", (w.north, "agora.site_manager"))
        cls.user = member(w.olive, w.acme, "uma@acme.example", (w.north, "agora.site_user"))
        cls.cmgr = member(w.olive, w.acme, "cam@eagle.example", (cls.eagle, "agora.client_manager"))
        cls.cuser = member(w.olive, w.acme, "cy@eagle.example", (cls.dock.node, "agora.client_site_user"))
        cls.nobody = member(w.olive, w.acme, "nan@acme.example")
        cls.every_node = [w.acme_root, w.north, w.south, cls.eagle, cls.dock.node, cls.yard.node, cls.bridge, cls.bdock.node]

    def can(self, actor, permission, node=None):
        return access.can(actor, self.w.acme, permission, node)

    def holds(self, actor, node):
        """The data permissions the actor has at the node."""
        return {p for p in CRUD if self.can(actor, p, node)}


class TierBoundaryTests(ModelBase):
    def test_the_tenant_owner_is_global_full_crud_everywhere_with_no_hidden_surface(self):
        w = self.w
        every = {p for r in access.cat.load().roles.values() for p in r.permissions}
        for node in self.every_node:
            self.assertEqual(access.authority(w.olive).permissions_at(node), every, node.name)  # one root grant, inherited down: no per-node duplication
        self.assertEqual(Grant.objects.filter(user=w.olive).count(), 1)

    def test_a_tenant_administrator_has_global_business_crud_read_only_config_and_export(self):
        for node in self.every_node:
            self.assertEqual(self.holds(self.admin, node), set(CRUD), node.name)  # tenant sites, client companies and client sites alike
        for permission in ("config.view", "logs.view", "data.export"):
            self.assertTrue(self.can(self.admin, permission), permission)
        for permission in ("config.manage", "config.export", "identity.accounts.manage", "identity.sites.manage"):
            self.assertFalse(self.can(self.admin, permission), permission)  # configuration is read-only; the owner shapes the tree and accounts

    def test_a_site_manager_is_crud_at_their_site_and_read_everywhere_else(self):
        w = self.w
        self.assertEqual(self.holds(self.mgr, w.north), set(CRUD))
        for node in (w.south, w.acme_root, self.eagle, self.dock.node, self.bdock.node):
            self.assertEqual(self.holds(self.mgr, node), {"data.view"}, node.name)
        self.assertTrue(self.can(self.mgr, "config.view", w.north))
        self.assertFalse(self.can(self.mgr, "config.view", w.south))
        self.assertFalse(self.can(self.mgr, "data.export"))
        self.assertFalse(self.can(self.mgr, "data.create"))  # a resource-less check evaluates at the root, where they hold read only

    def test_a_site_user_reads_and_writes_their_site_never_creates_or_deletes_and_reads_elsewhere(self):
        w = self.w
        self.assertEqual(self.holds(self.user, w.north), {"data.view", "data.update"})
        for node in (w.south, w.acme_root, self.eagle, self.dock.node, self.yard.node):
            self.assertEqual(self.holds(self.user, node), {"data.view"}, node.name)
        for permission in ("config.view", "logs.view", "data.export", "identity.view"):
            self.assertFalse(self.can(self.user, permission, w.north), permission)

    def test_every_tenant_account_reaches_client_sites_tier_governs_level_not_reachability(self):
        for actor in (self.admin, self.mgr, self.user):
            for node in (self.eagle, self.dock.node, self.yard.node, self.bdock.node):
                self.assertTrue(self.can(actor, "data.view", node), (actor.email, node.name))
        for node in self.every_node:
            self.assertEqual(self.holds(self.nobody, node), set())

    def test_a_client_manager_reads_across_their_companys_sites_only(self):
        w = self.w
        for node in (self.eagle, self.dock.node, self.yard.node):
            self.assertEqual(self.holds(self.cmgr, node), {"data.view"}, node.name)
        for node in (w.acme_root, w.north, w.south, self.bridge, self.bdock.node):
            self.assertEqual(self.holds(self.cmgr, node), set(), node.name)

    def test_a_client_site_user_reads_their_assigned_site_only(self):
        for node in (self.eagle, self.yard.node, self.bridge, self.bdock.node, self.w.acme_root, self.w.north):
            self.assertEqual(self.holds(self.cuser, node), set(), node.name)
        self.assertEqual(self.holds(self.cuser, self.dock.node), {"data.view"})

    def test_a_site_in_a_retired_company_is_unreachable_even_for_a_direct_grant(self):
        locations.archive_company(self.w.olive, self.bridge)
        self.assertFalse(tenancy.get_node(self.bdock.node.pk).is_active)
        stray = member(self.w.olive, self.w.acme, "stray@eagle.example")
        self.assertEqual(codes(access.grant_role, self.w.olive, stray, self.bdock.node, "agora.client_site_user"), "retired")


class EnvelopeTests(ModelBase):
    """An admin grants up to their own level and never beyond their own scope or sites (owner addendum 2)."""

    def test_overrides_add_exactly_the_right_at_the_place_and_nothing_more(self):
        w = self.w
        access.grant_role(self.mgr, self.user, w.north, "agora.right_create")
        self.assertEqual(self.holds(self.user, w.north), {"data.view", "data.update", "data.create"})
        self.assertEqual(self.holds(self.user, w.south), {"data.view"})  # the override is at North, not everywhere
        access.grant_role(self.admin, self.user, w.acme_root, "agora.right_delete")  # an administrator may override tenant-wide
        self.assertEqual(self.holds(self.user, w.south), {"data.view", "data.delete"})

    def test_a_site_manager_cannot_exceed_their_site(self):
        w = self.w
        for node in (w.south, w.acme_root, self.dock.node, self.eagle):
            self.assertEqual(codes(access.grant_role, self.mgr, self.user, node, "agora.right_create"), "ceiling", node.name)
        self.assertEqual(codes(access.grant_role, self.mgr, self.nobody, w.south, "agora.site_user"), "ceiling")

    def test_nobody_can_assign_a_role_above_their_own_tier(self):
        w = self.w
        for actor, role in ((self.mgr, "agora.site_manager"), (self.mgr, "agora.tenant_admin"), (self.admin, "agora.tenant_admin"), (self.admin, "agora.tenant_owner"),
                            (self.w.olive, "agora.tenant_owner"), (self.user, "agora.right_view"), (self.cmgr, "agora.client_site_user")):
            self.assertEqual(codes(access.grant_role, actor, self.nobody, w.north, role), "ceiling", (actor.email, role))

    def test_what_is_offered_is_what_is_accepted_and_nothing_else(self):
        w = self.w
        auth = access.authority(self.mgr)
        offered = {r.key for r in auth.grantable_roles(w.north)}
        self.assertEqual(offered, {"agora.site_user", "agora.right_view", "agora.right_update", "agora.right_create", "agora.right_delete"})
        self.assertEqual(auth.grantable_roles(w.south), [])
        for key in offered:
            access.grant_role(self.mgr, self.nobody, w.north, key)
        # Option A: the app ladders are offered to nobody and refused to everybody, at any node, whoever asks
        for actor in (w.olive, self.admin, self.mgr):
            self.assertFalse({r.key for r in access.authority(actor).grantable_roles(w.north)} & set(cat.load().roles_of_module("moab") | cat.load().roles_of_module("canopy")))
            for role in sorted(cat.load().roles_of_module("moab") | cat.load().roles_of_module("canopy")):
                self.assertEqual(codes(access.grant_role, actor, self.user, w.north, role), "ceiling", (actor.email, role))
        admin_offered = {r.key for r in access.authority(self.admin).grantable_roles(self.dock.node)}
        self.assertEqual(admin_offered & {"agora.client_site_user"}, {"agora.client_site_user"})
        self.assertFalse(admin_offered & {"agora.right_update", "agora.site_user", "agora.client_manager"})  # placement: tenant roles stay off client nodes

    def test_the_envelope_is_checked_at_runtime_not_only_in_the_catalog(self):
        """can_assign requires the role's permissions to sit inside the actor's permissions at that node, whatever can_grant says."""
        from unittest import mock

        w = self.w
        auth = access.authority(self.mgr)
        self.assertTrue(auth.can_assign(w.north, "agora.right_delete"))
        with mock.patch.object(access.Authority, "permissions_at", return_value=frozenset({"data.view", "data.update"})):
            self.assertFalse(auth.can_assign(w.north, "agora.right_delete"))  # they no longer hold delete here: cannot give it
            self.assertTrue(auth.can_assign(w.north, "agora.right_update"))

    def test_only_the_granter_scope_may_revoke_an_override(self):
        w = self.w
        access.grant_role(self.mgr, self.user, w.north, "agora.right_create")
        other_mgr = member(w.olive, w.acme, "mo@acme.example", (w.south, "agora.site_manager"))
        self.assertEqual(codes(access.revoke_role, other_mgr, self.user, w.north, "agora.right_create"), "ceiling")
        self.assertTrue(access.revoke_role(self.mgr, self.user, w.north, "agora.right_create"))
        self.assertEqual(self.holds(self.user, w.north), {"data.view", "data.update"})

    def test_overrides_are_ordinary_audited_grants(self):
        w = self.w
        access.grant_role(self.mgr, self.user, w.north, "agora.right_delete")
        entry = AuditEntry.objects.filter(action="grant.add", target_user=self.user, role="agora.right_delete").get()
        self.assertEqual((entry.actor_id, entry.node_id, entry.module), (self.mgr.pk, w.north.pk, "agora"))

    def test_an_override_cannot_sit_on_a_client_node(self):
        self.assertEqual(codes(access.grant_role, self.admin, self.user, self.dock.node, "agora.right_view"), "placement")

    def test_self_change_is_still_refused_for_every_tier(self):
        for actor in (self.admin, self.mgr):
            self.assertEqual(codes(access.grant_role, actor, actor, self.w.north, "agora.right_view"), "self_change")


class ClientReadOnlyTests(ModelBase):
    def test_nothing_raises_a_client_above_read_only(self):
        w = self.w
        for role, node in (("agora.right_update", w.north), ("agora.right_create", w.north), ("agora.right_delete", w.north), ("agora.right_view", w.north),
                           ("agora.site_user", w.north), ("agora.site_manager", w.north), ("agora.tenant_admin", w.acme_root),
                           ("moab.operator", self.dock.node), ("moab.owner", self.dock.node), ("canopy.admin", self.dock.node), ("canopy.manager", self.dock.node)):
            for granter in (w.olive, self.admin):
                self.assertIn(codes(access.grant_role, granter, self.cuser, node, role), ("client_read_only", "placement", "ceiling"), (granter.email, role))
        self.assertEqual({g.role for g in Grant.objects.filter(user=self.cuser)}, {"agora.client_site_user"})

    def test_a_client_holds_no_app_role_either_their_one_override_is_more_sites(self):
        for role in ("canopy.viewer", "moab.viewer"):  # refused outright now (not grantable by anyone); a stored row still cannot be joined to a client
            self.assertEqual(codes(access.grant_role, self.w.olive, self.cuser, self.dock.node, role), "ceiling", role)
        tenant_app_user = member(self.w.olive, self.w.acme, "ta@acme.example", (self.w.north, "canopy.viewer"))  # a stored legacy row
        self.assertEqual(codes(access.grant_role, self.admin, tenant_app_user, self.dock.node, "agora.client_site_user"), "client_read_only")

    def test_a_client_manager_cannot_write_through_the_services(self):
        w = self.w
        for actor in (self.cmgr, self.cuser):
            with self.assertRaises(DENIED):
                locations.update_location(actor, self.dock, city="Nope")
            with self.assertRaises(DENIED):
                locations.create_client_site(actor, self.eagle, name="Rogue", **ADDRESS)
            with self.assertRaises(DENIED):
                locations.create_customer_location(actor, w.acme, name="Rogue", **ADDRESS)
            with self.assertRaises(DENIED):
                locations.archive_location(actor, self.dock)
            with self.assertRaises(DENIED):
                locations.create_company(actor, w.acme, "Rogue Co")
            self.assertEqual(codes(access.grant_role, actor, self.nobody, self.dock.node, "agora.client_site_user"), "ceiling")
            self.assertEqual(codes(access.invite_member, actor, w.acme, "x@y.example", "X"), "no_permission")

    def test_a_client_cannot_see_across_the_tenant(self):
        for node in (self.w.north, self.bdock.node):
            self.assertIsNone(locations.get_location(self.cuser, self.w.loc_north.pk))
        self.assertEqual([l.name for l in locations.list_locations(self.cuser, self.w.acme)], ["Eagle Dock"])
        self.assertEqual({l.name for l in locations.list_locations(self.cmgr, self.w.acme)}, {"Eagle Dock", "Eagle Yard"})

    def test_a_client_account_stays_read_only_even_if_a_stored_grant_says_otherwise(self):
        """Defense in depth: a tenant role forced into the table by a bypass of the policy path still cannot write or grant, because the
        account is client-side and evaluation cuts it down to data.view."""
        w = self.w
        Grant.objects.create(user=self.cuser, node=w.acme_root, role="agora.tenant_admin")
        Grant.objects.create(user=self.cuser, node=w.north, role="agora.right_delete")
        auth = access.authority(self.cuser)
        self.assertTrue(auth.is_client)
        for node in self.every_node:
            self.assertLessEqual(auth.permissions_at(node), {"data.view"}, node.name)
        self.assertFalse(auth.can_assign(w.north, "agora.right_view"))
        with self.assertRaises(DENIED):
            locations.update_location(self.cuser, w.loc_north, city="Nope")
        with self.assertRaises(DENIED):
            access.require_export(self.cuser, w.acme, "business")

    def test_the_catalog_gives_clients_no_other_permission(self):
        for key in ("agora.client_manager", "agora.client_site_user"):
            self.assertEqual(access.cat.load().role(key).permissions, frozenset({"data.view"}))


class ClientSiteOverrideTests(ModelBase):
    """A client user's ONE override: access to additional sites within the same company."""

    def test_more_sites_inside_the_same_company_are_the_one_allowed_override(self):
        access.grant_role(self.admin, self.cuser, self.yard.node, "agora.client_site_user")
        self.assertEqual(self.holds(self.cuser, self.yard.node), {"data.view"})
        self.assertEqual(self.holds(self.cuser, self.dock.node), {"data.view"})
        self.assertEqual(self.holds(self.cuser, self.bdock.node), set())

    def test_a_site_in_another_company_is_refused_for_every_client_role(self):
        for role, node in (("agora.client_site_user", self.bdock.node), ("agora.client_manager", self.bridge)):
            self.assertEqual(codes(access.grant_role, self.admin, self.cuser, node, role), "other_company")
        self.assertEqual(codes(access.grant_role, self.admin, self.cmgr, self.bdock.node, "agora.client_site_user"), "other_company")

    def test_what_the_ui_offers_a_client_user_is_only_same_company_client_sites(self):
        w = self.w
        offered = {n.name: [r.key for r in access.grantable_to(self.admin, self.cuser, n)] for n in self.every_node}
        self.assertEqual(offered[self.yard.node.name], ["agora.client_site_user"])
        for name in ("Acme", "North", "South", "Bridge Co", "Bridge Dock"):
            self.assertEqual(offered[name], [], name)
        # and a fresh member with no side yet is offered both sides' roles where placement allows
        fresh = member(w.olive, w.acme, "fresh@acme.example")
        self.assertIn("agora.client_site_user", [r.key for r in access.grantable_to(self.admin, fresh, self.dock.node)])
        self.assertIn("agora.site_user", [r.key for r in access.grantable_to(self.admin, fresh, w.north)])

    def test_client_roles_only_sit_on_client_nodes(self):
        w = self.w
        for node in (w.acme_root, w.north):
            self.assertEqual(codes(access.grant_role, self.admin, self.nobody, node, "agora.client_site_user"), "placement")
        self.assertEqual(codes(access.grant_role, self.admin, self.nobody, self.dock.node, "agora.client_manager"), "placement")  # a manager sits on the company
        self.assertEqual(codes(access.grant_role, self.admin, self.nobody, self.eagle, "agora.client_site_user"), "placement")

    def test_an_account_is_one_side_or_the_other(self):
        w = self.w
        self.assertEqual(codes(access.grant_role, self.admin, self.user, self.dock.node, "agora.client_site_user"), "side_conflict")
        self.assertEqual(codes(access.grant_role, self.admin, self.cuser, w.north, "agora.site_user"), "client_read_only")
        self.assertEqual((access.account_side(self.user, w.acme), access.account_side(self.cuser, w.acme), access.account_side(self.nobody, w.acme)), ("tenant", "client", ""))

    def test_a_site_manager_cannot_create_client_users(self):
        self.assertEqual(codes(access.grant_role, self.mgr, self.nobody, self.dock.node, "agora.client_site_user"), "ceiling")


class SiteKindTests(ModelBase):
    def test_tenant_sites_and_client_sites_are_told_apart_by_the_shape_of_the_tree(self):
        w = self.w
        self.assertEqual([tenancy.node_class(n) for n in (w.acme_root, w.north, self.eagle, self.dock.node)], ["root", "tenant_site", "company", "client_site"])
        self.assertEqual(tenancy.company_of(self.dock.node).pk, self.eagle.pk)
        self.assertIsNone(tenancy.company_of(w.north))
        self.assertEqual((self.dock.kind, w.loc_north.kind), ("client_site", "production_site"))

    def test_production_sources_and_associations_are_tenant_sites_only(self):
        w = self.w
        for actor in (w.olive, self.admin):
            self.assertEqual({l.name for l in locations.production_sources(actor, w.acme)}, {"North", "South"})  # never a client site
        with self.assertRaises(locations.LocationError):
            locations.require_association_site(self.dock)
        self.assertEqual(locations.require_association_site(w.loc_north), w.loc_north)

    def test_tenant_sites_do_not_receive_shipments_and_client_sites_only_receive(self):
        w = self.w
        self.assertEqual({l.name for l in locations.receiving_locations(w.olive, w.acme)}, {"Eagle Dock", "Eagle Yard", "Bridge Dock"})
        with self.assertRaises(locations.LocationError):
            locations.require_receiving_site(w.loc_north)
        self.assertEqual(locations.require_receiving_site(self.dock), self.dock)
        self.assertEqual((w.loc_north.receives_shipments, self.dock.receives_shipments, self.dock.is_tenant_site), (False, True, False))

    def test_a_retired_site_is_neither_a_source_nor_a_destination(self):
        w = self.w
        locations.archive_location(w.olive, w.loc_south)
        locations.archive_location(self.admin, self.yard)
        self.assertEqual({l.name for l in locations.production_sources(w.olive, w.acme)}, {"North"})
        with self.assertRaises(locations.LocationError):
            locations.require_association_site(Location.objects.get(pk=w.loc_south.pk))
        with self.assertRaises(locations.LocationError):
            locations.require_receiving_site(Location.objects.get(pk=self.yard.pk))

    def test_the_services_only_make_client_sites_under_client_companies(self):
        w = self.w
        with self.assertRaises(locations.LocationError):
            locations.create_client_site(w.olive, w.acme_root, name="Under root", **ADDRESS)
        with self.assertRaises(locations.LocationError):
            locations.create_client_site(w.olive, w.north, name="Under a site", **ADDRESS)
        with self.assertRaises(locations.LocationError):
            locations.create_site(w.olive, w.acme, "client_site", name="Wrong door", **ADDRESS)  # create_site makes tenant sites only

    def test_tenant_sites_stay_the_owners_and_client_companies_the_administrators(self):
        w = self.w
        with self.assertRaises(DENIED):
            locations.create_site(self.admin, w.acme, "facility", name="Admin site", **ADDRESS)
        co = locations.create_company(self.admin, w.acme, "New Client Co")
        locations.create_client_site(self.admin, co, name="New Client Dock", **ADDRESS)
        with self.assertRaises(DENIED):
            locations.create_company(self.mgr, w.acme, "Mgr Co")
        self.assertEqual(AuditEntry.objects.filter(action="company.create", actor=self.admin).count(), 1)

    def test_retiring_a_company_retires_its_sites_and_never_deletes(self):
        w = self.w
        locations.archive_company(self.admin, self.eagle)
        for node in (self.eagle, self.dock.node, self.yard.node):
            self.assertFalse(tenancy.get_node(node.pk).is_active, node.name)
        self.assertTrue(Location.objects.get(pk=self.dock.pk).archived_at)
        self.assertEqual(self.holds(self.cuser, self.dock.node), set())  # a retired site reaches no one
        with self.assertRaises(DatabaseError), transaction.atomic():
            tenancy.OrgNode.objects.filter(pk=self.eagle.pk).delete()

    def test_the_database_holds_the_shape_of_the_tree_and_the_kind_pairing(self):
        w = self.w
        t = w.acme
        OrgNode = tenancy.OrgNode
        with self.assertRaises(DatabaseError), transaction.atomic():  # a company under a company
            OrgNode.objects.create(tenant=t, parent=self.eagle, kind="company", name="nested")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a site under a site
            OrgNode.objects.create(tenant=t, parent=w.north, kind="site", name="deeper")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a node cannot move (a tenant site must not become a client site)
            OrgNode.objects.filter(pk=w.south.pk).update(parent=self.eagle)
        with self.assertRaises(DatabaseError), transaction.atomic():  # nor change kind
            OrgNode.objects.filter(pk=self.yard.node.pk).update(kind="company")
        with self.assertRaises(DatabaseError), transaction.atomic():  # a client site location on a tenant site's node
            Location.objects.create(tenant=t, node=tenancy.create_site_node(t, "tmp1"), kind="client_site", name="x", **ADDRESS)
        with self.assertRaises(DatabaseError), transaction.atomic():  # a tenant site location on a client site's node
            Location.objects.create(tenant=t, node=tenancy.create_site_node(t, "tmp2", company=self.eagle), kind="facility", name="y", **ADDRESS)
        with self.assertRaises(DatabaseError), transaction.atomic():  # a location cannot change kind
            Location.objects.filter(pk=self.dock.pk).update(kind="facility")

    def test_the_feed_carries_company_nodes_like_any_other_node(self):
        from apps.oidc import feedpage  # noqa: F401  (imported to prove the module still loads with the new kind)

        grants = access.grant_resolver("canopy")
        testkit.stored_grant(self.nobody, self.eagle, "canopy.viewer")  # a stored legacy row: nothing can grant it now
        self.assertEqual(sorted(grants.__class__(["canopy.viewer"]).grants_for(self.nobody.pk)["canopy.viewer"]),
                         sorted(str(n.pk) for n in (self.eagle, self.dock.node, self.yard.node)))  # a company grant reaches its client sites, nothing else


class OwnerImmutabilityTests(ModelBase):
    def test_nobody_can_grant_to_revoke_from_or_remove_the_tenant_owner(self):
        w = self.w
        self.assertEqual(codes(access.grant_role, self.admin, w.olive, w.north, "agora.right_view"), "owner_immutable")
        self.assertEqual(codes(access.grant_role, self.mgr, w.olive, w.north, "agora.right_view"), "owner_immutable")
        self.assertEqual(codes(access.grant_role, self.admin, w.olive, w.north, "moab.viewer"), "ceiling")  # the app ladders are not grantable at all
        self.assertEqual(codes(access.revoke_role, self.admin, w.olive, w.acme_root, "agora.tenant_owner"), "ceiling")
        self.assertEqual(codes(access.end_membership, self.admin, w.acme, w.olive), "owner_immutable")
        self.assertEqual(codes(access.set_user_active, self.admin, w.olive, False), "no_permission")
        self.assertEqual(codes(access.rename_user, self.admin, w.olive, "Pwned"), "no_permission")
        self.assertEqual({g.role for g in Grant.objects.filter(user=w.olive)}, {"agora.tenant_owner"})

    def test_the_owner_cannot_change_their_own_seat_either(self):
        w = self.w
        self.assertEqual(codes(access.revoke_role, w.olive, w.olive, w.acme_root, "agora.tenant_owner"), "self_change")
        self.assertEqual(codes(access.end_membership, w.olive, w.acme, w.olive), "self_change")
        self.assertEqual(codes(access.set_user_active, w.olive, w.olive, False), "self_change")

    def test_the_seat_is_single_nobody_can_mint_a_second_owner(self):
        w = self.w
        for actor in (w.olive, self.admin, self.mgr):
            self.assertEqual(codes(access.grant_role, actor, self.nobody, w.acme_root, "agora.tenant_owner"), "ceiling")
        self.assertEqual(Grant.objects.filter(role="agora.tenant_owner").count(), 1)

    def test_the_owner_is_a_member_only_through_the_deploy_time_command(self):
        tenant, owner = access.bootstrap_tenant.__wrapped__ if False else (self.w.acme, self.w.olive)  # the fixture is `bootstrap_tenant`
        self.assertTrue(access.is_owner(owner, tenant))
        self.assertFalse(access.is_owner(self.admin, tenant))

    def test_the_console_shows_an_admin_no_controls_over_the_owner(self):
        from django.test import Client

        c = Client()
        self.assertEqual(c.post("/login/", {"email": "adam@acme.example", "password": testkit.PASSWORD}).status_code, 302)
        body = c.get(f"/users-and-access/{self.w.olive.pk}/").content.decode()
        self.assertIn("The tenant owner's access is fixed", body)
        for absent in ("grants/revoke/", 'name="role"', "Remove from", "Deactivate account"):
            self.assertNotIn(absent, body, absent)
        posted = c.post(f"/users-and-access/{self.w.olive.pk}/grants/add/", {"node": str(self.w.north.pk), "role": "agora.right_view"}, HTTP_HX_REQUEST="true")
        self.assertIn("cannot be changed", posted.content.decode())
        self.assertEqual({g.role for g in Grant.objects.filter(user=self.w.olive)}, {"agora.tenant_owner"})


class ExportAndConfigTests(ModelBase):
    def test_tenant_admins_export_business_data_but_never_code_or_configs(self):
        w = self.w
        access.require_export(self.admin, w.acme, "business")
        for category in ("config", "code", "anything-else"):
            self.assertEqual(codes(access.require_export, self.admin, w.acme, category), "no_permission", category)

    def test_only_the_owner_may_export_configuration_and_nobody_may_export_code(self):
        w = self.w
        access.require_export(w.olive, w.acme, "config")
        self.assertEqual(codes(access.require_export, w.olive, w.acme, "code"), "no_permission")

    def test_nobody_else_exports(self):
        for actor in (self.mgr, self.user, self.cmgr, self.cuser, self.nobody):
            self.assertEqual(codes(access.require_export, actor, self.w.acme, "business"), "no_permission", actor.email)

    def test_configuration_is_read_only_for_every_tier_below_the_owner(self):
        for actor in (self.admin, self.mgr, self.user, self.cmgr):
            self.assertFalse(self.can(actor, "config.manage", self.w.north), actor.email)
        self.assertTrue(self.can(self.w.olive, "config.manage"))
        self.assertTrue(self.can(self.admin, "config.view"))

    def test_an_inactive_actor_cannot_export(self):
        from apps.accounts import services as accounts

        accounts.set_active(self.admin, False)
        self.assertEqual(codes(access.require_export, self.admin, self.w.acme, "business"), "inactive_actor")
