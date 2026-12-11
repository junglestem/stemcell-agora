from django.test import TestCase
from SpiffWorkflow.util.task import TaskState

from apps.workflow import engine, services
from apps.workflow.models import AdvanceReceipt, ProcessInstance

from . import bpmn, support


class DeliverMessageTests(TestCase):
    """E0 finding 4(iv): the engine raises for duplicate, unknown AND early messages and buffers none, so the semantics are ours."""

    def setUp(self):
        support.register_test_handlers(self)
        support.standard_definitions()
        self.node = support.sites()[0]
        self.started = services.start("order", "O-1", self.node.id, data={"order_id": "O-1"})
        self.iid = self.started.instance_id

    def test_a_message_reaches_the_waiting_catch_event_and_the_run_moves_on(self):
        result = services.deliver_message("O-1", "payment_received", {"paid": True}, "evt-1")
        self.assertEqual((result.status, result.revision, result.replayed), ("waiting", 2, False))
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 2)

    def test_the_payload_is_merged_into_the_data_of_the_catching_task(self):
        # the order fixture's message catch sets no spiffworkflow:messageVariable, where SpiffWorkflow alone would drop the payload
        services.deliver_message("O-1", "payment_received", {"paid": True, "amount": 10}, "evt-1")
        instance = ProcessInstance.objects.get(pk=self.iid)
        wf = engine.load(instance.state, instance)
        (payment,) = wf.get_tasks(spec_name="payment")
        self.assertEqual(payment.state, TaskState.COMPLETED)
        self.assertEqual((payment.data["paid"], payment.data["amount"]), (True, 10))
        self.assertEqual(payment.data["order_id"], "O-1")  # the existing data is kept
        # and it flows on: once the other branches are done, the task after the join can read what the message carried
        for index, name in enumerate(("produce", "ship")):
            task = next(t for t in services.open_tasks(self.iid) if t.task_name == name)
            services.complete(self.iid, task.task_id, {}, idempotency_key=f"k{index}")
        instance = ProcessInstance.objects.get(pk=self.iid)
        (review,) = engine.load(instance.state, instance).get_tasks(spec_name="review")
        self.assertEqual((review.data["paid"], review.data["amount"]), (True, 10))

    def test_a_duplicate_event_id_returns_the_original_outcome_and_does_nothing(self):
        first = services.deliver_message("O-1", "payment_received", {"paid": True}, "evt-1")
        again = services.deliver_message("O-1", "payment_received", {"paid": True}, "evt-1")
        self.assertTrue(again.replayed)
        self.assertEqual((again.revision, again.status), (first.revision, first.status))
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 2)
        self.assertEqual(AdvanceReceipt.objects.filter(scope="message").count(), 1)

    def test_a_duplicate_still_replays_after_the_process_has_finished(self):
        services.deliver_message("O-1", "payment_received", {}, "evt-1")
        for index, name in enumerate(("produce", "ship", "review")):
            task = next(t for t in services.open_tasks(self.iid) if t.task_name == name)
            services.complete(self.iid, task.task_id, {}, idempotency_key=f"k{index}")
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).status, "completed")
        # the instance no longer holds its business key as an active one, yet the redelivered event is answered, not refused
        replay = services.deliver_message("O-1", "payment_received", {}, "evt-1")
        self.assertTrue(replay.replayed)
        self.assertEqual(replay.revision, 2)

    def test_an_unknown_correlation_is_an_explicit_typed_error_and_nothing_is_recorded(self):
        with self.assertRaises(services.UnknownCorrelation) as caught:
            services.deliver_message("NO-SUCH-ORDER", "payment_received", {}, "evt-9")
        self.assertIsInstance(caught.exception, services.UndeliverableMessage)
        self.assertFalse(AdvanceReceipt.objects.exists())
        # because nothing was recorded, the same event id can be delivered once the instance exists
        services.start("order", "NO-SUCH-ORDER", self.node.id, data={"order_id": "x"})
        self.assertFalse(services.deliver_message("NO-SUCH-ORDER", "payment_received", {}, "evt-9").replayed)

    def test_a_message_name_the_instance_is_not_waiting_for_is_an_explicit_typed_error(self):
        with self.assertRaises(services.MessageNotExpected):
            services.deliver_message("O-1", "shipment_confirmed", {}, "evt-2")
        self.assertFalse(AdvanceReceipt.objects.exists())

    def test_a_message_before_the_catch_event_is_reached_is_refused_then_accepted_when_redelivered_later(self):
        # start -> hold (user task) -> payment (message catch) -> end: the message can arrive before `hold` is completed
        xml = bpmn.HEAD + '  <bpmn:message id="Msg_p" name="payment_received"/>\n  <bpmn:process id="early" isExecutable="true">\n' \
            '    <bpmn:startEvent id="start"/>\n' + bpmn.flow("start", "hold") + '    <bpmn:userTask id="hold" name="Hold"/>\n' \
            + bpmn.flow("hold", "payment") \
            + '    <bpmn:intermediateCatchEvent id="payment"><bpmn:messageEventDefinition messageRef="Msg_p"/></bpmn:intermediateCatchEvent>\n' \
            + bpmn.flow("payment", "end") + '    <bpmn:endEvent id="end"/>\n  </bpmn:process>\n' + bpmn.TAIL
        support.publish("early", xml, "early")
        started = services.start("early", "E-1", self.node.id)
        with self.assertRaises(services.MessageNotExpected):
            services.deliver_message("E-1", "payment_received", {}, "evt-early")
        self.assertEqual(ProcessInstance.objects.get(pk=started.instance_id).version, 1)  # untouched
        services.complete(started.instance_id, services.open_tasks(started.instance_id)[0].task_id, {}, idempotency_key="k")
        # the adapter's retry of the very same event now lands
        done = services.deliver_message("E-1", "payment_received", {}, "evt-early")
        self.assertEqual((done.status, done.replayed), ("completed", False))

    def test_a_repeat_under_a_new_event_id_after_the_message_was_consumed_is_refused(self):
        services.deliver_message("O-1", "payment_received", {}, "evt-1")
        with self.assertRaises(services.MessageNotExpected):
            services.deliver_message("O-1", "payment_received", {}, "evt-1-again")

    def test_an_event_id_reused_for_a_different_message_is_a_conflict(self):
        services.deliver_message("O-1", "payment_received", {"paid": True}, "evt-1")
        with self.assertRaises(services.IdempotencyConflict):
            services.deliver_message("O-1", "payment_received", {"paid": False}, "evt-1")

    def test_an_event_id_is_required(self):
        with self.assertRaises(ValueError):
            services.deliver_message("O-1", "payment_received", {}, "")
