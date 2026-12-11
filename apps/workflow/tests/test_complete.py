from django.test import TestCase

from SpiffWorkflow.util.task import TaskState

from apps.workflow import engine, services
from apps.workflow.models import AdvanceReceipt, ProcessInstance

from . import bpmn, support


class CompleteTests(TestCase):
    def setUp(self):
        support.register_test_handlers(self)
        support.standard_definitions()
        self.node = support.sites()[0]
        self.started = services.start("simple", "O-1", self.node.id, data={"order_id": "O-1"})
        self.iid = self.started.instance_id
        self.task = services.open_tasks(self.iid)[0].task_id

    def test_completing_the_user_task_advances_to_the_end(self):
        result = services.complete(self.iid, self.task, {"note": "ok"}, idempotency_key="k1")
        self.assertEqual((result.status, result.revision, result.replayed), ("completed", 2, False))
        self.assertEqual(services.open_tasks(self.iid), [])
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).next_wake_at, None)

    def test_a_duplicate_submission_returns_the_original_result_and_acts_once(self):
        first = services.complete(self.iid, self.task, {"note": "ok"}, idempotency_key="k1")
        again = services.complete(self.iid, self.task, {"note": "ok"}, idempotency_key="k1")
        self.assertTrue(again.replayed)
        self.assertEqual(
            (again.instance_id, again.status, again.revision, again.steps), (first.instance_id, first.status, first.revision, first.steps)
        )
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 2)  # one advance, not two
        self.assertEqual(AdvanceReceipt.objects.count(), 1)

    def test_the_replay_is_the_original_outcome_not_the_current_state(self):
        services.complete(self.iid, self.task, {}, idempotency_key="k1")
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).status, "completed")
        self.assertEqual(services.complete(self.iid, self.task, {}, idempotency_key="k1").revision, 2)

    def test_a_competing_completion_with_another_key_gets_stale_task_and_changes_nothing(self):
        services.complete(self.iid, self.task, {"who": "first"}, idempotency_key="k1")
        before = ProcessInstance.objects.get(pk=self.iid)
        with self.assertRaises(services.StaleTask):
            services.complete(self.iid, self.task, {"who": "second"}, idempotency_key="k2")
        after = ProcessInstance.objects.get(pk=self.iid)
        self.assertEqual((after.version, after.state), (before.version, before.state))
        self.assertEqual(AdvanceReceipt.objects.count(), 1)

    def test_a_task_that_never_existed_is_stale(self):
        for bogus in ("00000000-0000-0000-0000-000000000000", "not-a-uuid"):
            with self.subTest(task=bogus), self.assertRaises(services.StaleTask):
                services.complete(self.iid, bogus, {}, idempotency_key="k" + bogus[:4])

    def test_a_key_reused_for_a_different_request_is_a_conflict_not_a_replay(self):
        services.complete(self.iid, self.task, {"a": 1}, idempotency_key="k1")
        with self.assertRaises(services.IdempotencyConflict):
            services.complete(self.iid, self.task, {"a": 2}, idempotency_key="k1")

    def test_an_expected_revision_behind_the_instance_is_refused(self):
        with self.assertRaises(services.StaleRevision):
            services.complete(self.iid, self.task, {}, idempotency_key="k1", expected_revision=0)
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 1)
        self.assertEqual(services.complete(self.iid, self.task, {}, idempotency_key="k2", expected_revision=1).status, "completed")

    def test_stale_task_outranks_stale_revision(self):
        services.complete(self.iid, self.task, {}, idempotency_key="k1")
        with self.assertRaises(services.StaleTask):
            services.complete(self.iid, self.task, {}, idempotency_key="k2", expected_revision=1)

    def test_an_engine_task_is_not_completable_by_a_person(self):
        support.publish("c2", bpmn.CHAIN, "chain")
        started = services.start("c2", "C-1", self.node.id, data={"order_id": "C-1"}, step_budget=1)
        self.assertEqual(started.status, "running")
        # the budget stopped before the next service task: it is READY, and it is the engine's, not a person's
        instance = ProcessInstance.objects.get(pk=started.instance_id)
        wf = engine.load(instance.state, instance)
        engine_task = next(t for t in wf.get_tasks() if t.state == TaskState.READY and not t.task_spec.manual)
        with self.assertRaises(services.NotCompletable):
            services.complete(started.instance_id, str(engine_task.id), {}, idempotency_key="k")

    def test_unknown_instance_and_an_unusable_key(self):
        with self.assertRaises(services.UnknownInstance):
            services.complete("00000000-0000-0000-0000-000000000000", self.task, {}, idempotency_key="k")
        with self.assertRaises(services.UnknownInstance):
            services.complete("garbage", self.task, {}, idempotency_key="k")
        with self.assertRaises(ValueError):
            services.complete(self.iid, self.task, {}, idempotency_key=" ")
