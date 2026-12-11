"""The runner's mechanics: step budget, timers and next_wake_at, and what a failing step does (E0 findings 3 and 4)."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.outbox.models import OutboxMessage
from apps.workflow import engine, handlers, services
from apps.workflow.models import ProcessInstance

from . import support


def task_states(instance_id) -> dict:
    instance = ProcessInstance.objects.get(pk=instance_id)
    return {t.task_spec.name: t.state for t in engine.load(instance.state, instance).get_tasks()}


class RunnerTestCase(TestCase):
    def setUp(self):
        support.register_test_handlers(self)
        support.standard_definitions()
        self.node = support.sites()[0]

    def start(self, key, business_key="X-1", **kw):
        return services.start(key, business_key, self.node.id, data={"order_id": business_key}, **kw)


class StepBudgetTests(RunnerTestCase):
    def test_a_budgeted_run_checkpoints_as_due_now_and_reaches_the_same_final_state_as_an_unbudgeted_one(self):
        control = self.start("chain", "FULL")
        self.assertEqual((control.status, control.budget_reached), ("waiting", False))

        budgeted = self.start("chain", "BUDGETED", step_budget=2)
        self.assertEqual((budgeted.status, budgeted.budget_reached, budgeted.steps), ("running", True, 2))
        instance = ProcessInstance.objects.get(pk=budgeted.instance_id)
        self.assertLessEqual(instance.next_wake_at, timezone.now())  # the continuation is a Postgres fact: due now
        rounds = 1
        while instance.status == "running":
            result = services.tick(instance.id, step_budget=2)
            instance.refresh_from_db()
            rounds += 1
            self.assertEqual(instance.version, rounds)
            self.assertLessEqual(result.steps, 2)
        self.assertGreater(rounds, 2)
        self.assertEqual((instance.status, instance.next_wake_at), ("waiting", None))
        self.assertEqual(task_states(instance.id), task_states(control.instance_id))
        # the handlers ran exactly once each, in both runs
        self.assertEqual(support.records(), sorted(f"s{i}:{key}" for i in range(1, 6) for key in ("FULL", "BUDGETED")))

    def test_the_default_budget_applies_when_none_is_given(self):
        self.assertFalse(self.start("chain").budget_reached)


class TimerTests(RunnerTestCase):
    def test_next_wake_at_is_the_due_time_of_the_pending_timer(self):
        before = timezone.now()
        result = self.start("order")
        self.assertEqual(result.status, "waiting")
        wake = ProcessInstance.objects.get(pk=result.instance_id).next_wake_at
        self.assertEqual(wake, result.next_wake_at)
        self.assertTrue(before + timedelta(seconds=3) < wake < timezone.now() + timedelta(seconds=5), wake)

    def test_a_tick_before_the_timer_is_due_fires_nothing(self):
        result = self.start("order")
        services.tick(result.instance_id)
        self.assertNotIn("escalate:X-1", support.records())

    def test_a_due_timer_fires_in_one_tick_and_its_tasks_run_in_the_same_advance(self):
        started = self.start("order")
        with support.clock_ahead(seconds=10):
            ticked = services.tick(started.instance_id)
        # finding 4(i): the fired timer's tasks become READY only at the end of do_engine_steps; the runner went round again and ran
        # the escalation service task in the same advance rather than leaving it READY until some later pass
        self.assertIn("escalate:X-1", support.records())
        self.assertEqual(ticked.status, "waiting")
        self.assertIsNone(ticked.next_wake_at)
        self.assertEqual(ticked.revision, started.revision + 1)

    def test_completing_the_timed_task_cancels_its_timer(self):
        started = self.start("order")
        produce = next(t for t in services.open_tasks(started.instance_id) if t.task_name == "produce")
        result = services.complete(started.instance_id, produce.task_id, {}, idempotency_key="k")
        self.assertIsNone(result.next_wake_at)
        with support.clock_ahead(seconds=60):
            services.tick(started.instance_id)
        self.assertNotIn("escalate:X-1", support.records())

    def test_a_tick_on_a_finished_instance_changes_nothing(self):
        started = services.start("simple", "S-1", self.node.id, data={"order_id": "S-1"})
        services.complete(started.instance_id, services.open_tasks(started.instance_id)[0].task_id, {}, idempotency_key="k")
        result = services.tick(started.instance_id)
        self.assertEqual((result.status, result.revision, result.steps), ("completed", 2, 0))
        self.assertEqual(ProcessInstance.objects.get(pk=started.instance_id).version, 2)


class FailingStepTests(RunnerTestCase):
    def test_a_raising_handler_propagates_as_raised_and_rolls_the_whole_advance_back(self):
        with self.assertRaisesMessage(RuntimeError, "handler exploded"):
            self.start("boom")
        # the first service task ran and wrote a row before the second one raised: it is gone, and so is the instance
        self.assertFalse(ProcessInstance.objects.filter(business_key="X-1").exists())
        self.assertFalse(OutboxMessage.objects.exists())

    def test_an_unregistered_handler_name_fails_the_advance_it_does_not_hang_or_skip(self):
        with self.assertRaises(services.UnregisteredHandler):
            self.start("unregistered")
        self.assertFalse(ProcessInstance.objects.exists())

    def test_a_failing_advance_on_a_running_instance_leaves_it_exactly_as_it_was(self):
        started = self.start("order")
        before = ProcessInstance.objects.get(pk=started.instance_id)
        handlers.unregister("test.record")  # the escalation's service task can no longer resolve its handler
        self.addCleanup(handlers.register, "test.record", support.record)
        with support.clock_ahead(seconds=10), self.assertRaises(services.UnregisteredHandler):
            services.tick(started.instance_id)  # the due timer fires, the escalation runs, the advance fails
        after = ProcessInstance.objects.get(pk=started.instance_id)
        self.assertEqual((after.version, after.state, after.next_wake_at), (before.version, before.state, before.next_wake_at))


class ScriptSurfaceTests(RunnerTestCase):
    def test_a_prescript_is_refused_at_runtime(self):
        with self.assertRaisesMessage(Exception, "ScriptsDisabled"):
            self.start("prescript")
        self.assertFalse(ProcessInstance.objects.exists())

    def test_a_service_task_failure_is_not_masked_as_a_name_error(self):
        # the stock PythonScriptEngine.call_service has an undefined name in its except path (E0 finding 3): ours never reaches it
        with self.assertRaises(Exception) as caught:
            self.start("boom")
        self.assertNotIsInstance(caught.exception, NameError)
        self.assertIsInstance(caught.exception, RuntimeError)
