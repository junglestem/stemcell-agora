from django.db import IntegrityError, connection, transaction
from django.db.models import JSONField, TextField
from django.test import TestCase

from apps.workflow.models import ProcessDefinition, ProcessInstance, content_hash

from . import bpmn, support


class DefinitionImmutabilityTests(TestCase):
    def setUp(self):
        self.draft = ProcessDefinition.objects.create(key="simple", version=1, process_id="simple", bpmn_xml=bpmn.SIMPLE)

    def publish(self):
        self.draft.status = ProcessDefinition.PUBLISHED
        self.draft.save()
        return ProcessDefinition.objects.get(pk=self.draft.pk)

    def test_a_draft_is_editable_and_deletable_and_its_hash_follows_the_text(self):
        self.draft.bpmn_xml = bpmn.CHAIN
        self.draft.save()
        self.assertEqual(ProcessDefinition.objects.get(pk=self.draft.pk).content_hash, content_hash(bpmn.CHAIN))
        self.draft.delete()
        self.assertFalse(ProcessDefinition.objects.exists())

    def test_publishing_stamps_the_time_and_freezes_the_content(self):
        published = self.publish()
        self.assertIsNotNone(published.published_at)
        for change in ({"bpmn_xml": bpmn.CHAIN}, {"form_specs": {"a": []}}, {"process_id": "other"}, {"version": 2}, {"key": "other"}):
            with self.subTest(change=change), self.assertRaisesMessage(Exception, "immutable"), transaction.atomic():
                ProcessDefinition.objects.filter(pk=published.pk).update(**change)

    def test_a_published_definition_can_only_be_superseded_never_deleted_or_reopened(self):
        published = self.publish()
        with self.assertRaisesMessage(Exception, "never deleted"), transaction.atomic():
            published.delete()
        with self.assertRaisesMessage(Exception, "only move to superseded"), transaction.atomic():
            ProcessDefinition.objects.filter(pk=published.pk).update(status="draft")
        ProcessDefinition.objects.filter(pk=published.pk).update(status="superseded")
        with self.assertRaisesMessage(Exception, "only move to superseded"), transaction.atomic():
            ProcessDefinition.objects.filter(pk=published.pk).update(status="published")

    def test_the_stored_hash_is_the_sha256_of_the_stored_text_and_the_database_says_so(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProcessDefinition.objects.filter(pk=self.draft.pk).update(content_hash="0" * 64)

    def test_key_and_version_are_unique(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProcessDefinition.objects.create(key="simple", version=1, process_id="simple", bpmn_xml=bpmn.SIMPLE)


class StorageTests(TestCase):
    """E0 finding 1: the engine's state blob and the BPMN text are text, never jsonb."""

    def test_the_engine_documents_are_text_columns_not_json(self):
        self.assertIs(type(ProcessInstance._meta.get_field("state")), TextField)
        self.assertIs(type(ProcessDefinition._meta.get_field("bpmn_xml")), TextField)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_name IN ('workflow_processinstance', 'workflow_processdefinition') AND column_name IN ('state', 'bpmn_xml')"
            )
            self.assertEqual({(t, c): d for t, c, d in cursor.fetchall()}, {
                ("workflow_processinstance", "state"): "text", ("workflow_processdefinition", "bpmn_xml"): "text",
            })

    def test_no_model_field_that_holds_an_engine_document_is_a_json_field(self):
        json_fields = {
            f"{m.__name__}.{f.name}" for m in (ProcessDefinition, ProcessInstance) for f in m._meta.get_fields() if isinstance(f, JSONField)
        }
        self.assertEqual(json_fields, {"ProcessDefinition.form_specs", "ProcessInstance.pins", "ProcessInstance.formulation_pin"})

    def test_the_bpmn_text_round_trips_byte_for_byte_with_its_encoding_declaration(self):
        definition = support.publish("simple", bpmn.SIMPLE, "simple")
        stored = ProcessDefinition.objects.get(pk=definition.pk)
        self.assertEqual(stored.bpmn_xml, bpmn.SIMPLE)
        self.assertTrue(stored.bpmn_xml.startswith("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"))
        self.assertEqual(stored.content_hash, content_hash(bpmn.SIMPLE))
