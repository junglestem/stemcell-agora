"""The reference document is read from one database snapshot (issue #52, docs/units.md), on Postgres with real overlapping commits.

A TransactionTestCase with one connection per thread, the same shape as apps/accounts/tests/test_reset_concurrency.py: the append-only
tables refuse TRUNCATE, which is how a TransactionTestCase resets the database, so those guards are lifted around that reset only.
"""
import threading
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase

from apps.units import services as units
from apps.units.models import Unit
from config import testkit
from config.testkit import member

GAL = dict(code="gal", name="Gallon", name_plural="Gallons", symbol="gal", int_digits=6, scale=1, step="1", min_value="0.1", grouping=True)
LB = dict(code="lb", name="Pound", name_plural="Pounds", symbol="lb", int_digits=6, scale=1, step="1", min_value="0")


class SnapshotConcurrencyTests(TransactionTestCase):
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

    def setUp(self):
        self.w = testkit.World()
        self.owner = self.w.olive
        units.create_unit(self.owner, self.w.acme, **GAL)
        units.create_container(self.owner, self.w.acme, code="drum", name="Drum", unit="gal", default_amount="55")

    def _commit_elsewhere(self, fn):
        """Run `fn` on its own connection and commit, while this thread is between two statements of its read."""
        errors = []

        def run():
            try:
                fn()
            except BaseException as exc:
                errors.append(exc)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def _read_while(self, hook_name, writer):
        """Read the snapshot; just before the query named `hook_name`, another connection commits `writer`."""
        real = getattr(units, hook_name)
        fired = []

        def hooked(tenant):
            if not fired:
                fired.append(True)
                self._commit_elsewhere(writer)
            return real(tenant)

        with mock.patch.object(units, hook_name, hooked):
            snapshot = units.reference_snapshot(self.w.acme)
        self.assertTrue(fired)
        return snapshot

    def test_a_unit_and_its_default_pattern_committed_after_the_units_read_are_not_half_seen(self):
        """Before the fix the patterns query returned a pattern whose unit the units query had not seen: a KeyError, so a 500."""
        snap = self._read_while("_patterns_of", lambda: units.create_unit(self.owner, self.w.acme, **LB))
        self.assertEqual([u["code"] for u in snap["units"]], ["gal"])
        self.assertEqual({p["unit"] for p in snap["patterns"]}, {"gal"})
        later = units.reference_snapshot(self.w.acme)  # the next read sees all of it
        self.assertEqual([u["code"] for u in later["units"]], ["gal", "lb"])
        self.assertEqual({p["unit"] for p in later["patterns"]}, {"gal", "lb"})

    def test_a_container_override_committed_mid_read_is_not_serialized_as_a_unit_level_pattern(self):
        def writer():
            units.create_container(self.owner, self.w.acme, code="pail", name="Pail", unit="gal", default_amount="5")
            units.save_pattern(self.owner, self.w.acme, context="fill", unit="gal", container="pail", int_digits=2, scale=1, step="1", min_value="0.1")

        snap = self._read_while("_patterns_of", writer)
        self.assertEqual([c["code"] for c in snap["containers"]], ["drum"])
        self.assertEqual([(p["context"], p["container"]) for p in snap["patterns"]], [("default", None)])
        later = units.reference_snapshot(self.w.acme)
        self.assertIn(("fill", "pail"), {(p["context"], p["container"]) for p in later["patterns"]})

    def test_reference_rows_added_between_the_first_and_second_read_are_invisible_to_the_whole_document(self):
        snap = self._read_while("_containers_of", lambda: units.create_unit(self.owner, self.w.acme, **LB))
        self.assertEqual([u["code"] for u in snap["units"]], ["gal"])
        self.assertEqual({p["unit"] for p in snap["patterns"]}, {"gal"})
        self.assertEqual(Unit.objects.count(), 2)
