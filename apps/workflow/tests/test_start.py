from django.db import transaction
from django.test import TestCase

from apps.workflow import services
from apps.workflow.models import ProcessInstance

from . import bpmn, support

SPEC_ROWS = [{"test": "ph", "method": "M1", "min": "6.5", "max": "7.5", "unit": "pH", "required_sample": 1}]


def pin(rows=None, **over):
    rows = SPEC_ROWS if rows is None else rows
    return {"key": "f1", "version": 3, "content_hash": services.formulation_content_hash(rows), "scale": {"quantity": "500", "unit": "kg"},
            "spec_rows": rows, **over}


class StartTests(TestCase):
    def setUp(self):
        support.register_test_handlers(self)
        self.defs = support.standard_definitions()
        self.node, self.other_node = support.sites()

    def start(self, key="simple", business_key="O-1", **kw):
        return services.start(key, business_key, self.node.id, data={"order_id": business_key}, **kw)

    def test_start_runs_to_the_first_rest_point_and_commits_one_revision(self):
        result = self.start()
        instance = ProcessInstance.objects.get(pk=result.instance_id)
        self.assertEqual((result.status, result.revision, result.steps, result.replayed), ("waiting", 1, 3, False))
        self.assertEqual((instance.status, instance.version, instance.business_key, instance.org_node_id), ("waiting", 1, "O-1", self.node.id))
        self.assertEqual(instance.definition, self.defs["simple"])
        self.assertEqual(support.records(), ["record:O-1"])
        self.assertEqual([t.task_name for t in services.open_tasks(instance.id)], ["approve"])

    def test_start_takes_the_highest_published_version_and_an_instance_stays_on_the_one_it_started_on(self):
        first = self.start()
        v2 = support.publish("simple", bpmn.SIMPLE.replace('name="Approve the order"', 'name="Approve v2"'), "simple", version=2)
        self.defs["simple"].__class__.objects.filter(pk=self.defs["simple"].pk).update(status="superseded")
        second = self.start(business_key="O-2")
        self.assertEqual(ProcessInstance.objects.get(pk=first.instance_id).definition.version, 1)
        self.assertEqual(ProcessInstance.objects.get(pk=second.instance_id).definition, v2)
        # the old instance keeps running on release 1: its task still reads as v1, and it completes
        self.assertEqual(services.open_tasks(first.instance_id)[0].title, "Approve the order")
        self.assertEqual(services.open_tasks(second.instance_id)[0].title, "Approve v2")
        done = services.complete(first.instance_id, services.open_tasks(first.instance_id)[0].task_id, idempotency_key="k")
        self.assertEqual(done.status, "completed")

    def test_an_explicit_version_must_be_published(self):
        support.publish("simple", bpmn.SIMPLE, "simple", version=2)
        self.assertEqual(ProcessInstance.objects.get(pk=self.start(version=1).instance_id).definition.version, 1)
        self.defs["simple"].__class__.objects.create(key="simple", version=3, process_id="simple", bpmn_xml=bpmn.SIMPLE)  # a draft
        with self.assertRaises(services.UnknownDefinition):
            self.start(version=3, business_key="O-9")
        with self.assertRaises(services.UnknownDefinition):
            self.start("nope")

    def test_one_active_instance_per_business_key_and_a_finished_one_frees_it(self):
        first = self.start()
        with self.assertRaises(services.DuplicateBusinessKey), transaction.atomic():
            self.start()
        services.complete(first.instance_id, services.open_tasks(first.instance_id)[0].task_id, idempotency_key="k")
        self.assertEqual(self.start().status, "waiting")

    def test_a_definition_that_does_not_parse_is_refused_and_leaves_nothing(self):
        support.publish("bad", bpmn.NO_OPERATOR, "nooperator")
        support.publish("garbled", "<not-xml", "x")
        for key in ("bad", "garbled"):
            with self.subTest(key=key), self.assertRaises(services.InvalidDefinition):
                self.start(key, business_key=key)
        self.assertFalse(ProcessInstance.objects.filter(business_key__in=["bad", "garbled"]).exists())

    def test_pins_and_the_formulation_pin_are_stored_at_start(self):
        result = self.start(pins={"qc.ph": 2}, formulation_pin=pin())
        instance = ProcessInstance.objects.get(pk=result.instance_id)
        self.assertEqual(instance.pins, {"qc.ph": 2})
        self.assertEqual(instance.formulation_pin, pin())

    def test_a_formulation_pin_whose_hash_does_not_match_its_rows_refuses_the_start(self):
        bad = pin(content_hash="0" * 64)
        with self.assertRaisesMessage(services.InvalidPin, "content_hash"):
            self.start(formulation_pin=bad)
        tampered = pin()
        tampered["spec_rows"] = [{**SPEC_ROWS[0], "max": "9.9"}]
        with self.assertRaises(services.InvalidPin):
            self.start(formulation_pin=tampered)
        for malformed in ({"key": "f1"}, pin(scale={"quantity": "1"}), pin(spec_rows="x")):
            with self.subTest(malformed=malformed), self.assertRaises(services.InvalidPin):
                self.start(formulation_pin=malformed)
        self.assertFalse(ProcessInstance.objects.exists())

    def test_malformed_decision_pins_are_refused(self):
        for bad in ({"qc.ph": "2"}, {"qc.ph": True}, {1: 2}, ["qc.ph"]):
            with self.subTest(bad=bad), self.assertRaises(services.InvalidPin):
                self.start(pins=bad)

    def test_the_formulation_pin_and_identity_columns_cannot_be_updated_afterwards(self):
        result = self.start(formulation_pin=pin())
        for change in ({"formulation_pin": None}, {"business_key": "other"}, {"definition": self.defs["chain"]}, {"org_node_id": self.other_node.id}):
            with self.subTest(change=list(change)), self.assertRaisesMessage(Exception, "never changes"), transaction.atomic():
                ProcessInstance.objects.filter(pk=result.instance_id).update(**change)
        # the decision pins are the one thing a later (audited, E5) re-pin may change
        ProcessInstance.objects.filter(pk=result.instance_id).update(pins={"qc.ph": 5})

    def test_instances_are_never_deleted(self):
        result = self.start()
        with self.assertRaises(Exception), transaction.atomic():
            ProcessInstance.objects.filter(pk=result.instance_id).delete()

    def test_a_missing_business_key_is_refused(self):
        with self.assertRaises(ValueError):
            services.start("simple", " ", self.node.id)
