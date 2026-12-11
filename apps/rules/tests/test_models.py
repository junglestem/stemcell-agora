"""`DecisionDefinition`: stored bytes, the hash that matches them, and immutability enforced by the database (not the engine SDK)."""
import hashlib
import json

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone

from apps.rules import services
from apps.rules.models import DecisionDefinition
from config import testkit

from .fixtures import dumps, ph_decision


def refused(test, fn):
    """Run `fn` and require the database (not Python) to refuse it. A savepoint keeps the test's transaction usable afterwards."""
    with test.assertRaises(DatabaseError) as raised:
        with transaction.atomic():
            fn()
    return raised.exception


class StoredBytesTests(TestCase):
    def test_the_hash_is_sha256_of_exactly_the_stored_text(self):
        # Unusual key order, spacing and non-ASCII: a jsonb column would reorder and re-space this, and the hash would stop matching.
        text = json.dumps({**ph_decision(), "note": "pH – ünïcode"}, separators=(",", ":"), ensure_ascii=False, sort_keys=False)
        row = services.import_definition("qc.ph", text)
        row = DecisionDefinition.objects.get(pk=row.pk)
        self.assertEqual(row.jdm, text)
        self.assertEqual(row.content_hash, hashlib.sha256(row.jdm.encode("utf-8")).hexdigest())

    def test_the_column_is_text_not_jsonb(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT data_type FROM information_schema.columns WHERE table_name = 'rules_decisiondefinition' AND column_name = 'jdm'")
            self.assertEqual(cursor.fetchone()[0], "text")

    def test_the_database_refuses_a_hash_that_does_not_match_the_bytes(self):
        row = services.import_definition("qc.ph", dumps(ph_decision()))
        refused(self, lambda: DecisionDefinition.objects.filter(pk=row.pk).update(content_hash="0" * 64))

    def test_key_and_version_shape_are_database_rules(self):
        text = dumps(ph_decision())
        h = hashlib.sha256(text.encode()).hexdigest()
        for key, version in (("Qc.ph", 1), ("qc@ph", 1), ("qc.ph", 0)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                DecisionDefinition.objects.create(key=key, version=version, jdm=text, content_hash=h)

    def test_a_published_row_must_be_attributed(self):
        text = dumps(ph_decision())
        h = hashlib.sha256(text.encode()).hexdigest()
        with self.assertRaises(IntegrityError), transaction.atomic():
            DecisionDefinition.objects.create(key="qc.ph", version=1, jdm=text, content_hash=h, status="published")

    def test_versions_are_unique_per_key(self):
        services.import_definition("qc.ph", dumps(ph_decision()))
        second = services.import_definition("qc.ph", dumps(ph_decision(4, 8)))
        other = services.import_definition("qc.temp", dumps(ph_decision()))
        self.assertEqual((second.version, other.version), (2, 1))
        with self.assertRaises(IntegrityError), transaction.atomic():
            DecisionDefinition.objects.create(key="qc.ph", version=2, jdm=second.jdm, content_hash=second.content_hash)


class ImmutabilityTests(TestCase):
    """The engine SDK serves an in-place UPDATE immediately (E0 finding 6), so the refusal has to be the database's."""

    @classmethod
    def setUpTestData(cls):
        cls.publisher = testkit.user("pia@jstem.example")

    def published(self, key="qc.ph", doc=None):
        row = services.import_definition(key, dumps(doc or ph_decision()))
        return services.publish(key, row.version, self.publisher)

    def test_a_draft_can_still_be_edited_and_discarded(self):
        row = services.import_definition("qc.ph", dumps(ph_decision()))
        edited = dumps(ph_decision(4, 8))
        DecisionDefinition.objects.filter(pk=row.pk).update(jdm=edited, content_hash=hashlib.sha256(edited.encode()).hexdigest())
        self.assertEqual(DecisionDefinition.objects.get(pk=row.pk).jdm, edited)
        DecisionDefinition.objects.filter(pk=row.pk).delete()
        self.assertFalse(DecisionDefinition.objects.filter(pk=row.pk).exists())

    def test_a_draft_keeps_its_key_and_version(self):
        row = services.import_definition("qc.ph", dumps(ph_decision()))
        refused(self, lambda: DecisionDefinition.objects.filter(pk=row.pk).update(version=9))
        refused(self, lambda: DecisionDefinition.objects.filter(pk=row.pk).update(key="qc.other"))

    def test_a_draft_cannot_skip_to_superseded(self):
        row = services.import_definition("qc.ph", dumps(ph_decision()))
        refused(self, lambda: DecisionDefinition.objects.filter(pk=row.pk).update(status="superseded"))

    def test_a_published_row_refuses_every_change(self):
        row = self.published()
        other = dumps(ph_decision(1, 14))
        for change in (
            dict(jdm=other),  # the in-place edit that the SDK would have served
            dict(jdm=other, content_hash=hashlib.sha256(other.encode()).hexdigest()),  # a consistent rewrite: hash and bytes together
            dict(version=7), dict(key="qc.other"), dict(publisher=None, status="draft"), dict(status="draft"),
            dict(published_at=timezone.now()), dict(created_at=timezone.now()),
        ):
            with self.subTest(change=list(change)):
                refused(self, lambda change=change: DecisionDefinition.objects.filter(pk=row.pk).update(**change))
        self.assertEqual(DecisionDefinition.objects.get(pk=row.pk).jdm, row.jdm)

    def test_the_model_save_path_is_refused_too(self):
        row = self.published()
        row.jdm = dumps(ph_decision(1, 14))
        refused(self, row.save)

    def test_a_published_row_is_never_deleted(self):
        row = self.published()
        refused(self, lambda: DecisionDefinition.objects.filter(pk=row.pk).delete())
        self.assertTrue(DecisionDefinition.objects.filter(pk=row.pk).exists())

    def test_the_table_is_never_truncated(self):
        self.published()
        with self.assertRaises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("TRUNCATE rules_decisiondefinition")

    def test_publishing_a_new_version_supersedes_the_old_one_and_that_is_the_only_change(self):
        v1 = self.published()
        v2 = self.published(doc=ph_decision(4, 8))
        v1.refresh_from_db()
        self.assertEqual((v1.status, v2.status, v2.version), ("superseded", "published", 2))
        self.assertEqual(v1.content_hash, hashlib.sha256(v1.jdm.encode()).hexdigest())
        refused(self, lambda: DecisionDefinition.objects.filter(pk=v1.pk).update(status="published"))  # no way back
        refused(self, lambda: DecisionDefinition.objects.filter(pk=v1.pk).update(jdm=v2.jdm, content_hash=v2.content_hash))
        refused(self, lambda: DecisionDefinition.objects.filter(pk=v1.pk).delete())

    def test_supersession_is_per_key(self):
        a = self.published("qc.ph")
        self.published("qc.temp")
        a.refresh_from_db()
        self.assertEqual(a.status, "published")

    def test_publish_records_who_and_when(self):
        row = self.published()
        self.assertEqual((row.publisher, row.status), (self.publisher, "published"))
        self.assertIsNotNone(row.published_at)
        with self.assertRaises(services.RulesError):
            services.publish("qc.ph", row.version, self.publisher)  # not a draft any more
        with self.assertRaises(services.DecisionNotFound):
            services.publish("qc.ph", 99, self.publisher)
