"""Units, containers and patterns (issue #52): the pattern-override rule, validation, and the view-versus-author boundary."""
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from apps.access import services as access
from apps.access.models import AuditEntry
from apps.units import services as units
from apps.units.models import Container, Pattern, Unit
from config import testkit
from config.testkit import member

GAL = dict(code="gal", name="Gallon", name_plural="Gallons", symbol="gal", int_digits=6, scale=1, step="0.1", min_value="0.1", grouping=True)


class UnitsBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.w = testkit.World()

    def setUp(self):
        w = self.w
        self.owner = w.olive
        # A tenant administrator at the corporate node: the read-only tier.
        self.admin = member(w.olive, w.acme, "ada@acme.example", (w.acme_root, "agora.tenant_admin"))
        # A tenant administrator whose authority is a single site: not tenant-level, so not configuration.
        self.site_admin = member(w.olive, w.acme, "sid@acme.example", (w.north, "agora.site_manager"))
        self.operator = member(w.olive, w.acme, "ann@acme.example", (w.acme_root, "moab.operator"))

    def gallons(self):
        return units.create_unit(self.owner, self.w.acme, **GAL)


class PatternOverrideRuleTests(UnitsBase):
    """A container's pattern overrides its unit's pattern for the same context; then the unit's; then the unit's default."""

    def setUp(self):
        super().setUp()
        self.gallons()
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        units.create_container(self.owner, self.w.acme, code="bucket", name="Bucket", unit="gal", default_amount="5")
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1")
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", container="drum", int_digits=3, scale=2, step="0.5", min_value="1", max_value="60")

    def resolve(self, context, container=None):
        return units.resolve_pattern(self.w.acme, context, "gal", container)

    def test_the_container_pattern_wins_over_the_unit_pattern_for_the_same_context(self):
        drum = self.resolve("fill", "drum")
        self.assertEqual((drum.int_digits, drum.scale, drum.step, drum.max_value), (3, 2, Decimal("0.5"), Decimal("60")))
        self.assertEqual(drum.container.code, "drum")

    def test_a_container_without_its_own_pattern_takes_the_unit_pattern_for_that_context(self):
        bucket = self.resolve("fill", "bucket")
        self.assertIsNone(bucket.container_id)
        self.assertEqual((bucket.context, bucket.int_digits, bucket.scale), ("fill", 2, 1))

    def test_the_unit_pattern_is_used_when_no_container_is_named(self):
        self.assertEqual(self.resolve("fill").int_digits, 2)

    def test_a_context_with_no_pattern_falls_back_to_the_unit_default_even_for_a_container_with_other_overrides(self):
        for container in (None, "drum", "bucket"):
            pattern = self.resolve("threshold", container)
            self.assertEqual((pattern.context, pattern.container_id, pattern.int_digits), ("default", None, 6))

    def test_a_containers_override_does_not_leak_to_other_contexts_or_containers(self):
        self.assertEqual(self.resolve("total", "drum").context, "default")
        self.assertIsNone(self.resolve("fill", "bucket").container_id)

    def test_removing_the_container_override_falls_back_to_the_unit_pattern(self):
        units.delete_pattern(self.owner, self.w.acme, context="fill", unit="gal", container="drum")
        self.assertIsNone(self.resolve("fill", "drum").container_id)

    def test_the_snapshot_carries_both_levels_for_the_consumer_to_apply_the_same_rule(self):
        rows = [p for p in units.reference_snapshot(self.w.acme)["patterns"] if p["context"] == "fill"]
        self.assertEqual([(p["unit"], p["container"]) for p in rows], [("gal", None), ("gal", "drum")])

    def test_a_container_of_another_unit_does_not_resolve(self):
        units.create_unit(self.owner, self.w.acme, code="lb", name="Pound", name_plural="Pounds", symbol="lb", int_digits=6, scale=1, step="0.1", min_value="0")
        with self.assertRaises(units.UnitsError):
            units.resolve_pattern(self.w.acme, "fill", "lb", "drum")

    def test_unknown_unit_or_container_is_a_lookup_error_not_bad_input(self):
        with self.assertRaises(units.UnknownUnit):
            units.resolve_pattern(self.w.acme, "fill", "nope")
        with self.assertRaises(units.UnknownContainer):
            units.resolve_pattern(self.w.acme, "fill", "gal", "nope")

    def test_one_pattern_per_key_is_enforced_by_the_database_too(self):
        from django.db import IntegrityError, transaction

        gal = Unit.objects.get(code="gal")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Pattern.objects.create(unit=gal, context="fill", int_digits=1, scale=0, step=1, min_value=0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Pattern.objects.create(unit=gal, container=Container.objects.get(code="drum"), context="fill", int_digits=1, scale=0, step=1, min_value=0)


class ValidationTests(UnitsBase):
    def test_an_oversized_or_overlong_step_is_a_field_error_never_an_exception(self):
        self.gallons()
        base = dict(context="fill", unit="gal", int_digits=2, scale=1, min_value="0.1")
        for step in ("1e30", "1e20", "1e999999", "100", "0.1000000000000000000000000000001", "1" + "0" * 40):
            with self.assertRaises(units.UnitsError, msg=step) as ctx:
                units.save_pattern(self.owner, self.w.acme, step=step, **base)
            self.assertEqual(set(ctx.exception.errors), {"step"}, step)
            with self.assertRaises(units.UnitsError, msg=step) as ctx:
                units.create_unit(self.owner, self.w.acme, **{**GAL, "code": "lb", "int_digits": 2, "step": step})
            self.assertEqual(set(ctx.exception.errors), {"step"}, step)
        self.assertEqual(Unit.objects.count(), 1)
        self.assertFalse(Pattern.objects.filter(context="fill").exists())
        # the largest step that fits is accepted
        units.save_pattern(self.owner, self.w.acme, step="99.9", **base)

    def test_huge_or_overlong_minimums_maximums_and_amounts_are_field_errors_too(self):
        self.gallons()
        base = dict(context="fill", unit="gal", int_digits=2, scale=1, step="1", min_value="0.1")
        for field in ("min_value", "max_value"):
            for value in ("1e30", "0.1000000000000000000000000000001"):
                with self.assertRaises(units.UnitsError, msg=(field, value)) as ctx:
                    units.save_pattern(self.owner, self.w.acme, **{**base, field: value})
                self.assertEqual(set(ctx.exception.errors), {field})
        for amount in ("1e30", "5.0000000000000000000000000000001"):
            with self.assertRaises(units.UnitsError, msg=amount) as ctx:
                units.create_container(self.owner, self.w.acme, code="pail", name="Pail", unit="gal", default_amount=amount)
            self.assertEqual(set(ctx.exception.errors), {"default_amount"})

    def test_a_unit_is_created_with_its_default_pattern_and_the_default_cannot_be_deleted(self):
        self.gallons()
        self.assertEqual(units.resolve_pattern(self.w.acme, "anything", "gal").context, "default")
        with self.assertRaises(units.UnitsError):
            units.delete_pattern(self.owner, self.w.acme, context="default", unit="gal")

    def test_a_failed_unit_creation_leaves_no_rows(self):
        with self.assertRaises(units.UnitsError) as ctx:
            units.create_unit(self.owner, self.w.acme, **{**GAL, "step": "0"})
        self.assertIn("step", ctx.exception.errors)
        self.assertFalse(Unit.objects.exists())

    def test_codes_are_lowercase_keys_and_unique(self):
        self.gallons()
        for bad in ("Gal", "1gal", "g al", ""):
            with self.assertRaises(units.UnitsError, msg=bad):
                units.create_unit(self.owner, self.w.acme, **{**GAL, "code": bad})
        with self.assertRaises(units.UnitsError) as ctx:
            self.gallons()
        self.assertIn("code", ctx.exception.errors)

    def test_pattern_fields_are_checked_against_each_other(self):
        self.gallons()
        base = dict(context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1")
        for change in ({"min_value": "100"}, {"max_value": "100"}, {"max_value": "0.05"}, {"step": "0.05"}, {"min_value": "0.11"}, {"scale": 7}, {"int_digits": 13}, {"step": "abc"}, {"step": 0.1}, {"min_value": "-1"}):
            with self.assertRaises(units.UnitsError, msg=change):
                units.save_pattern(self.owner, self.w.acme, **{**base, **change})

    def test_a_container_default_must_fit_the_pattern_it_resolves_to(self):
        self.gallons()
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1")
        for amount in ("100", "5.55", "0"):
            with self.assertRaises(units.UnitsError, msg=amount) as ctx:
                units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount=amount)
            self.assertIn("default_amount", ctx.exception.errors)
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")

    def test_narrowing_or_deleting_a_pattern_is_refused_while_a_container_default_would_stop_fitting(self):
        self.gallons()
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1")
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        with self.assertRaises(units.UnitsError) as ctx:
            units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", int_digits=1, scale=1, step="0.1", min_value="0.1")
        self.assertIn("drum", str(ctx.exception))
        self.assertEqual(Pattern.objects.get(context="fill").int_digits, 2)  # rolled back
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", container="drum", int_digits=3, scale=0, step="1", min_value="1")
        units.delete_pattern(self.owner, self.w.acme, context="fill", unit="gal", container="drum")  # 55 still fits the unit's fill pattern
        units.delete_pattern(self.owner, self.w.acme, context="fill", unit="gal")  # ... and the unit's default (nnnnnn.d)
        with self.assertRaises(units.UnitsError):  # now the default governs the drum: it may not narrow below 55
            units.save_pattern(self.owner, self.w.acme, context="default", unit="gal", int_digits=1, scale=1, step="0.1", min_value="0.1")
        self.assertEqual(Pattern.objects.get(context="default").int_digits, 6)

    def test_retiring_keeps_rows_in_the_reference_data(self):
        self.gallons()
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        with self.assertRaises(units.UnitsError):
            units.set_unit_active(self.owner, self.w.acme, "gal", False)  # its container is still active
        units.set_container_active(self.owner, self.w.acme, "drum", False)
        units.set_unit_active(self.owner, self.w.acme, "gal", False)
        snap = units.reference_snapshot(self.w.acme)
        self.assertEqual([u["active"] for u in snap["units"]], [False])
        self.assertEqual([c["active"] for c in snap["containers"]], [False])
        self.assertEqual(units.resolve_pattern(self.w.acme, "default", "gal", "drum").context, "default")  # still resolves
        with self.assertRaises(units.UnitsError):
            units.set_container_active(self.owner, self.w.acme, "drum", True)  # its unit is retired

    def test_a_retired_unit_takes_no_new_container(self):
        self.gallons()
        units.set_unit_active(self.owner, self.w.acme, "gal", False)
        with self.assertRaises(units.UnitsError):
            units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")

    def test_the_code_and_unit_never_change(self):
        self.gallons()
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")
        units.update_unit(self.owner, self.w.acme, "gal", name="US gallon", name_plural="US gallons", symbol="gal")
        units.update_container(self.owner, self.w.acme, "drum", name="Steel drum", default_amount="50")
        self.assertEqual((Unit.objects.get().code, Container.objects.get().unit.code, Container.objects.get().name), ("gal", "gal", "Steel drum"))

    def test_snapshot_etag_changes_exactly_when_the_data_does(self):
        self.gallons()
        first = units.reference_snapshot(self.w.acme)
        self.assertEqual(first["etag"], units.reference_snapshot(self.w.acme)["etag"])
        units.update_unit(self.owner, self.w.acme, "gal", name="Gallon", name_plural="Gallons", symbol="gal")  # no change
        self.assertEqual(first["etag"], units.reference_snapshot(self.w.acme)["etag"])
        units.update_unit(self.owner, self.w.acme, "gal", name="US gallon", name_plural="Gallons", symbol="gal")
        self.assertNotEqual(first["etag"], units.reference_snapshot(self.w.acme)["etag"])

    def test_decimals_cross_the_snapshot_as_plain_strings(self):
        self.gallons()
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="50")
        snap = units.reference_snapshot(self.w.acme)
        self.assertEqual(snap["containers"][0]["default_amount"], "50")
        self.assertEqual(snap["patterns"][0]["step"], "0.1")
        self.assertIsNone(snap["patterns"][0]["max_value"])


class AuthorVersusReadBoundaryTests(UnitsBase):
    """Authoring is the tenant owner's (units.manage); a tenant administrator reads (units.view); everyone else sees nothing."""

    def setUp(self):
        super().setUp()
        self.gallons()
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")

    def writes(self, actor):
        t = self.w.acme
        return {
            "create_unit": lambda: units.create_unit(actor, t, **{**GAL, "code": "lb"}),
            "update_unit": lambda: units.update_unit(actor, t, "gal", name="X", name_plural="X", symbol="x"),
            "set_unit_active": lambda: units.set_unit_active(actor, t, "gal", False),
            "create_container": lambda: units.create_container(actor, t, code="pail", name="Pail", unit="gal", default_amount="5"),
            "update_container": lambda: units.update_container(actor, t, "drum", name="X", default_amount="50"),
            "set_container_active": lambda: units.set_container_active(actor, t, "drum", False),
            "save_pattern": lambda: units.save_pattern(actor, t, context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1"),
            "delete_pattern": lambda: units.delete_pattern(actor, t, context="fill", unit="gal"),
            "apply_starter": lambda: units.apply_starter(t, actor),
        }

    def test_the_catalog_gives_view_to_both_admin_tiers_and_manage_to_the_owner_alone(self):
        from apps.access import catalog

        roles = catalog.load().roles
        self.assertEqual({k for k, r in roles.items() if "units.view" in r.permissions}, {"agora.tenant_owner", "agora.tenant_admin"})
        self.assertEqual({k for k, r in roles.items() if "units.manage" in r.permissions}, {"agora.tenant_owner"})

    def test_a_tenant_administrator_reads_but_cannot_author(self):
        self.assertTrue(units.can_view(self.admin, self.w.acme))
        self.assertFalse(units.can_manage(self.admin, self.w.acme))
        data = units.overview(self.admin, self.w.acme)
        self.assertEqual([u.code for u in data["units"]], ["gal"])
        for name, write in self.writes(self.admin).items():
            with self.assertRaises(access.PolicyDenied, msg=name) as ctx:
                write()
            self.assertEqual(ctx.exception.code, "no_permission", name)

    def test_the_tenant_owner_authors_and_reads(self):
        self.assertTrue(units.can_view(self.owner, self.w.acme) and units.can_manage(self.owner, self.w.acme))
        units.create_unit(self.owner, self.w.acme, **{**GAL, "code": "lb"})

    def test_a_site_scoped_administrator_and_a_use_role_holder_have_no_view_or_authority(self):
        for who in (self.site_admin, self.operator):
            self.assertFalse(units.can_view(who, self.w.acme))
            with self.assertRaises(access.PolicyDenied):
                units.overview(who, self.w.acme)
            self.assertIsNone(units.get_unit(who, self.w.acme, "gal"))
            for name, write in self.writes(who).items():
                with self.assertRaises(access.PolicyDenied, msg=name):
                    write()

    def test_nobody_can_author_by_holding_a_role_in_another_tenant(self):
        other, gina, _ = self.w.second_tenant()
        self.assertTrue(units.can_manage(gina, other))
        self.assertFalse(units.can_manage(gina, self.w.acme))
        with self.assertRaises(access.PolicyDenied):
            units.create_unit(gina, self.w.acme, **{**GAL, "code": "lb"})
        units.create_unit(gina, other, **GAL)  # her own tenant's data is separate from Acme's
        self.assertEqual(Unit.objects.filter(code="gal").count(), 2)
        self.assertEqual([u["code"] for u in units.reference_snapshot(self.w.acme)["units"]], ["gal"])

    def test_no_actor_cannot_author(self):
        with self.assertRaises(access.PolicyDenied):
            units.create_unit(None, self.w.acme, **{**GAL, "code": "lb"})

    def test_a_denied_write_changes_nothing_and_leaves_no_audit_row(self):
        before = AuditEntry.objects.count()
        for write in self.writes(self.admin).values():
            with self.assertRaises(access.PolicyDenied):
                write()
        self.assertEqual(AuditEntry.objects.count(), before)
        self.assertEqual(list(Unit.objects.values_list("name", flat=True)), ["Gallon"])

    def test_every_owner_write_is_audited_with_the_actor(self):
        before = AuditEntry.objects.count()
        units.update_unit(self.owner, self.w.acme, "gal", name="US gallon", name_plural="Gallons", symbol="gal")
        units.set_container_active(self.owner, self.w.acme, "drum", False)
        units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", int_digits=2, scale=1, step="0.1", min_value="0.1")
        entries = list(AuditEntry.objects.order_by("id")[before:])
        self.assertEqual([e.action for e in entries], ["unit.update", "container.retire", "pattern.create"])
        self.assertTrue(all(e.actor_id == self.owner.pk and e.tenant_id == self.w.acme.pk for e in entries))
        self.assertEqual(entries[0].before["name"], "Gallon")
        self.assertEqual(entries[0].after["name"], "US gallon")


class StarterSetTests(UnitsBase):
    def test_the_starter_set_is_copied_as_ordinary_rows_and_only_into_an_empty_tenant(self):
        self.assertTrue(units.apply_starter(self.w.acme, self.owner))
        snap = units.reference_snapshot(self.w.acme)
        self.assertEqual([u["code"] for u in snap["units"]], ["gal"])
        self.assertEqual({c["code"]: c["default_amount"] for c in snap["containers"]}, {"drum": "55", "bucket": "5"})
        self.assertEqual({p["context"] for p in snap["patterns"]}, {"default", "fill", "threshold", "total"})
        # Canopy's starter values (stemcell-canopy apps/lookups migration 0002): every context steps by 1
        steps = {p["context"]: (p["int_digits"], p["scale"], p["step"], p["min_value"], p["grouping"]) for p in snap["patterns"]}
        self.assertEqual(steps, {
            "default": (6, 1, "1", "0.1", True), "fill": (2, 1, "1", "0.1", False),
            "threshold": (5, 1, "1", "0.1", False), "total": (7, 1, "1", "0", True),
        })
        # adjustable: edit, retire, delete - and a second run puts nothing back
        units.update_container(self.owner, self.w.acme, "drum", name="Drum", default_amount="50")
        units.delete_pattern(self.owner, self.w.acme, context="threshold", unit="gal")
        self.assertFalse(units.apply_starter(self.w.acme, self.owner))
        snap = units.reference_snapshot(self.w.acme)
        self.assertEqual({c["code"]: c["default_amount"] for c in snap["containers"]}["drum"], "50")
        self.assertNotIn("threshold", {p["context"] for p in snap["patterns"]})

    def test_seeding_is_audited_and_the_template_is_not_client_specific(self):
        units.apply_starter(self.w.acme, self.owner)
        self.assertEqual(AuditEntry.objects.filter(action="units.seed", tenant=self.w.acme).count(), 1)
        template = units.starter_template()
        self.assertEqual([u["code"] for u in template["units"]], ["gal"])
        self.assertEqual({p["context"]: p["step"] for p in template["patterns"]}, {"default": "1", "fill": "1", "threshold": "1", "total": "1"})

    def test_the_command_seeds_the_deployments_tenant_without_an_actor(self):
        call_command("seed_units")
        self.assertEqual(Unit.objects.get().code, "gal")
        entry = AuditEntry.objects.get(action="units.seed")
        self.assertIsNone(entry.actor_id)
        call_command("seed_units")  # a second run changes nothing
        self.assertEqual(Unit.objects.count(), 1)
