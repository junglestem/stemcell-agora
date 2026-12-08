from django.db import DatabaseError, IntegrityError, transaction
from django.test import TestCase

from apps.access import services as access
from apps.locations import services as locations
from apps.locations.models import Location
from apps.tenancy import services as tenancy
from config import testkit
from config.testkit import ADDRESS, member

DENIED = access.PolicyDenied


class LocationBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()
        # Administration does not imply use: the owner shapes the org tree, a locations manager keeps the locations.
        cls.mgr = member(cls.w.olive, cls.w.acme, "lm@acme.example", (cls.w.acme_root, "agora.locations_manager"))


class ModelShapeTests(LocationBase):
    def test_a_production_site_is_a_location_type_and_nothing_more(self):
        """Ruling 2: no gateway, workflow, scale, printer or constraint columns on the location entity."""
        fields = {f.name for f in Location._meta.get_fields()}
        self.assertEqual(fields, {
            "id", "tenant", "node", "kind", "name", "address_line1", "address_line2", "city", "region", "postal_code", "country", "timezone",
            "contacts", "external_refs", "archived_at", "created_at", "updated_at",
        })
        self.assertEqual([k for k, _ in Location.KINDS], ["production_site", "facility", "customer_site"])
        self.assertEqual(len([m for m in Location.__mro__ if m.__module__.startswith("apps.") and m is not Location]), 0)  # one model, no subclass per type

    def test_there_is_exactly_one_location_model_in_the_codebase(self):
        from django.apps import apps

        self.assertEqual([m.__name__ for m in apps.get_models() if "location" in m.__name__.lower()], ["Location"])

    def test_a_production_site_and_a_facility_are_the_same_table_with_different_kinds(self):
        w = self.w
        self.assertEqual((w.loc_north.kind, w.loc_south.kind), ("production_site", "facility"))
        self.assertEqual(type(w.loc_north), type(w.loc_south))

    def test_the_stable_id_is_a_uuid_independent_of_the_node(self):
        self.assertNotEqual(self.w.loc_north.pk, self.w.north.pk)
        self.assertEqual(len(str(self.w.loc_north.pk)), 36)


class SiteCreationTests(LocationBase):
    def test_a_site_is_its_node_and_its_location_created_together_and_audited(self):
        from apps.access.models import AuditEntry

        w = self.w
        loc = locations.create_site(w.olive, w.acme, "production_site", name="East", **ADDRESS)
        self.assertEqual((loc.node.kind, loc.node.name, loc.node.parent_id, loc.node.tenant_id), ("site", "East", w.acme_root.pk, w.acme.pk))
        self.assertEqual(AuditEntry.objects.filter(action="site.create", node=loc.node).count(), 1)

    def test_a_failed_site_leaves_no_orphan_node(self):
        w = self.w
        nodes_before = len(tenancy.nodes_of(w.acme))
        with self.assertRaises(locations.LocationError):
            locations.create_site(w.olive, w.acme, "production_site", name="Bad", **{**ADDRESS, "timezone": "Not/AZone"})
        self.assertEqual(len(tenancy.nodes_of(w.acme)), nodes_before)

    def test_only_the_tenant_owner_creates_operating_sites(self):
        w = self.w
        admin = member(w.olive, w.acme, "adam@acme.example", (w.acme_root, "agora.tenant_admin"))
        viewer = member(w.olive, w.acme, "v@acme.example", (w.acme_root, "agora.locations_viewer"))
        for actor in (self.mgr, admin, viewer):  # managing locations or administering people is not shaping the org tree
            with self.assertRaises(DENIED):
                locations.create_site(actor, w.acme, "facility", name="Rogue", **ADDRESS)
        self.assertTrue(locations.create_site(w.olive, w.acme, "facility", name="Granted", **ADDRESS).node_id)

    def test_retiring_a_site_is_the_owners_and_retiring_a_customer_location_is_the_managers(self):
        w = self.w
        with self.assertRaises(DENIED):
            locations.archive_location(self.mgr, w.loc_south)
        cust = locations.create_customer_location(self.mgr, w.acme, name="Ship-to", **ADDRESS)
        with self.assertRaises(DENIED):
            locations.archive_location(w.olive, cust)
        locations.archive_location(self.mgr, cust)
        locations.archive_location(w.olive, w.loc_south)

    def test_a_site_is_a_production_site_or_a_facility(self):
        with self.assertRaises(locations.LocationError):
            locations.create_site(self.w.olive, self.w.acme, "customer_site", name="X", **ADDRESS)

    def test_duplicate_names_in_a_tenant_are_refused(self):
        with self.assertRaises(locations.LocationError):
            locations.create_site(self.w.olive, self.w.acme, "facility", name="North", **ADDRESS)

    def test_the_node_and_location_pairing_is_enforced_by_the_database(self):
        w = self.w
        with self.assertRaises(IntegrityError), transaction.atomic():  # an operating site without a node
            Location.objects.create(tenant=w.acme, node=None, kind="facility", name="x", **ADDRESS)
        with self.assertRaises(IntegrityError), transaction.atomic():  # a customer site WITH a node
            Location.objects.create(tenant=w.acme, node=tenancy.create_site_node(w.acme, "tmp"), kind="customer_site", name="x", **ADDRESS)


class ValidationTests(LocationBase):
    def test_the_address_must_be_complete_and_the_timezone_real(self):
        w = self.w
        for bad in ({"name": ""}, {"address_line1": ""}, {"city": ""}, {"country": "USA"}, {"country": "1A"}, {"timezone": ""}, {"timezone": "Mars/Base"}, {"timezone": "../etc/passwd"}):
            with self.assertRaises(locations.LocationError, msg=str(bad)):
                locations.create_customer_location(self.mgr, w.acme, **{"name": "Cust", **ADDRESS, **bad})

    def test_the_database_also_refuses_an_incomplete_address(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Location.objects.create(tenant=self.w.acme, kind="customer_site", name="x", address_line1="", city="c", country="US", timezone="UTC")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Location.objects.create(tenant=self.w.acme, kind="customer_site", name="x", address_line1="a", city="c", country="us", timezone="UTC")

    def test_country_is_normalized_and_contacts_and_refs_are_shaped(self):
        loc = locations.create_customer_location(
            self.mgr, self.w.acme, name="Dock 4", **{**ADDRESS, "country": "us"},
            contacts=[{"name": "Dee", "email": "dee@x.example", "phone": "555", "role": "receiving", "junk": "dropped"}], external_refs={"invoicing": "C-1042"})
        self.assertEqual((loc.country, loc.external_refs, list(loc.contacts[0])), ("US", {"invoicing": "C-1042"}, ["name", "email", "phone", "role"]))

    def test_contacts_and_refs_are_bounded(self):
        with self.assertRaises(locations.LocationError):
            locations.create_customer_location(self.mgr, self.w.acme, name="X", **ADDRESS, contacts=[{"name": "n"}] * 21)
        with self.assertRaises(locations.LocationError):
            locations.create_customer_location(self.mgr, self.w.acme, name="X", **ADDRESS, external_refs={"k" * 41: "v"})


class AuthorityTests(LocationBase):
    def setUp(self):
        w = self.w
        self.cust = locations.create_customer_location(self.mgr, w.acme, name="Ship-to 1", **ADDRESS)
        self.mgr_north = member(w.olive, w.acme, "mn@acme.example", (w.north, "agora.locations_manager"))
        self.viewer = member(w.olive, w.acme, "v@acme.example", (w.acme_root, "agora.locations_viewer"))
        self.none = member(w.olive, w.acme, "none@acme.example")

    def test_a_site_scoped_manager_edits_their_own_site_and_nothing_else(self):
        w = self.w
        locations.update_location(self.mgr_north, w.loc_north, city="Meridian")
        for other in (w.loc_south, self.cust):
            with self.assertRaises(DENIED):
                locations.update_location(self.mgr_north, other, city="Nope")
        with self.assertRaises(DENIED):
            locations.create_customer_location(self.mgr_north, w.acme, name="X", **ADDRESS)  # customer sites are tenant-level

    def test_a_viewer_reads_but_cannot_write(self):
        w = self.w
        self.assertEqual({l.name for l in locations.list_locations(self.viewer, w.acme)}, {"North", "South", "Ship-to 1"})
        with self.assertRaises(DENIED):
            locations.update_location(self.viewer, w.loc_north, city="Nope")

    def test_visibility_follows_the_grant_and_a_stranger_sees_nothing(self):
        w = self.w
        self.assertEqual({l.name for l in locations.list_locations(self.mgr_north, w.acme)}, {"North"})
        self.assertEqual(locations.list_locations(self.none, w.acme), [])
        self.assertIsNone(locations.get_location(self.none, w.loc_north.pk))

    def test_the_tenant_boundary_is_hard_for_locations(self):
        w = self.w
        globex, gina, _ = w.second_tenant()
        self.assertEqual(locations.list_locations(gina, w.acme), [])
        self.assertIsNone(locations.get_location(gina, w.loc_north.pk))
        with self.assertRaises(DENIED):
            locations.update_location(gina, w.loc_north, city="Nope")
        with self.assertRaises(DENIED):
            locations.create_customer_location(w.olive, globex, name="X", **ADDRESS)  # olive holds nothing in Globex

    def test_owners_do_not_gain_location_management_from_being_owners(self):
        """Admin does not imply use: an owner needs a locations grant (from another granter) to edit."""
        w = self.w
        with self.assertRaises(DENIED):
            locations.update_location(w.olive, w.loc_north, city="Nope")
        co = member(w.olive, w.acme, "co@acme.example", (w.acme_root, "agora.tenant_owner"))
        access.grant_role(co, w.olive, w.acme_root, "agora.locations_manager")
        locations.update_location(w.olive, w.loc_north, city="Meridian")

    def test_the_tenant_owner_reads_no_locations_without_a_locations_grant(self):
        """Administration does not imply use, and there is no one above the owner whose authority would read everything."""
        w = self.w
        self.assertEqual(locations.list_locations(w.olive, w.acme), [])
        self.assertEqual(len(locations.list_locations(self.mgr, w.acme)), 3)  # North, South and the ship-to set up above


class UpdateAndRetireTests(LocationBase):
    def test_updates_are_audited_with_only_the_changed_fields(self):
        from apps.access.models import AuditEntry

        w = self.w
        mgr = member(w.olive, w.acme, "m@acme.example", (w.north, "agora.locations_manager"))
        locations.update_location(mgr, w.loc_north, city="Meridian", name="North")
        entry = AuditEntry.objects.get(action="location.update")
        self.assertEqual((entry.before, entry.after["city"]), ({"city": "Boise"}, "Meridian"))
        count = AuditEntry.objects.count()
        locations.update_location(mgr, w.loc_north, city="Meridian")  # no change: no entry
        self.assertEqual(AuditEntry.objects.count(), count)

    def test_the_kind_cannot_be_changed(self):
        w = self.w
        mgr = member(w.olive, w.acme, "m@acme.example", (w.north, "agora.locations_manager"))
        locations.update_location(mgr, w.loc_north, kind="customer_site", city="Meridian")  # `kind` is simply not an editable fact
        w.loc_north.refresh_from_db()
        self.assertEqual(w.loc_north.kind, "production_site")

    def test_renaming_a_site_renames_its_node(self):
        w = self.w
        mgr = member(w.olive, w.acme, "m@acme.example", (w.north, "agora.locations_manager"))
        locations.update_location(mgr, w.loc_north, name="North Plant")
        w.north.refresh_from_db()
        self.assertEqual(w.north.name, "North Plant")

    def test_retiring_a_site_archives_it_and_its_node_and_never_deletes(self):
        w = self.w
        locations.archive_location(w.olive, w.loc_south)
        w.loc_south.refresh_from_db()
        w.south.refresh_from_db()
        self.assertIsNotNone(w.loc_south.archived_at)
        self.assertFalse(w.south.is_active)
        with self.assertRaises(Exception):
            w.loc_south.delete()
        with self.assertRaises(DatabaseError), transaction.atomic():
            Location.objects.filter(pk=w.loc_south.pk).delete()
        with self.assertRaises(DENIED):  # a retired node cannot receive new grants
            access.grant_role(w.olive, member(w.olive, w.acme, "x@acme.example"), w.south, "moab.viewer")

    def test_only_the_owner_retires_an_operating_site_but_a_manager_archives_a_customer_site(self):
        w = self.w
        mgr = member(w.olive, w.acme, "m@acme.example", (w.acme_root, "agora.locations_manager"))
        with self.assertRaises(DENIED):
            locations.archive_location(mgr, w.loc_north)
        cust = locations.create_customer_location(mgr, w.acme, name="Ship-to", **ADDRESS)
        locations.archive_location(mgr, cust)
        cust.refresh_from_db()
        self.assertIsNotNone(cust.archived_at)
        self.assertEqual({l.name for l in locations.list_locations(mgr, w.acme)}, {"North", "South"})
        self.assertIn("Ship-to", [l.name for l in locations.list_locations(mgr, w.acme, include_archived=True)])
        with self.assertRaises(locations.LocationError):
            locations.update_location(mgr, cust, city="Nope")  # archived is read-only
