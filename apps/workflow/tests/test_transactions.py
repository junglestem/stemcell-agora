"""The advance is one real transaction (spec §3, §8): these run with real commits (support.RealCommitTestCase), real row locks across
connections, and a "restart" that discards everything held in memory."""
import threading
import time
from unittest import mock

from django.db import connection, connections

from apps.outbox.models import OutboxMessage
from apps.workflow import engine, services
from apps.workflow.models import AdvanceReceipt, ProcessInstance

from . import support


class Crash(Exception):
    """Stands in for the process dying mid-advance."""


def restart() -> None:
    """What a process restart discards: every in-memory object, including the engine's cached serializer registry and the database
    connection. Only Postgres rows survive."""
    engine._serializer = None
    connection.close()


class RestartTests(support.RealCommitTestCase):
    def setUp(self):
        support.register_test_handlers(self)
        support.standard_definitions()
        self.node = support.sites()[0]
        started = services.start("order", "O-1", self.node.id, data={"order_id": "O-1"})
        self.iid = started.instance_id

    def snapshot(self):
        row = ProcessInstance.objects.get(pk=self.iid)
        return row.version, row.state, row.next_wake_at, row.status, OutboxMessage.objects.count(), AdvanceReceipt.objects.count()

    def task(self, name):
        return next(t.task_id for t in services.open_tasks(self.iid) if t.task_name == name)

    def test_a_death_before_commit_leaves_nothing_behind(self):
        before = self.snapshot()
        ship = self.task("ship")
        # die after the instance row was updated and the receipt would be written, before COMMIT
        with mock.patch.object(services, "_record", side_effect=Crash), self.assertRaises(Crash):
            services.complete(self.iid, ship, {"carrier": "x"}, idempotency_key="k1")
        restart()
        self.assertEqual(self.snapshot(), before)
        # the retry of the same request after the "restart" is a fresh, successful advance (the first left no receipt)
        result = services.complete(self.iid, ship, {"carrier": "x"}, idempotency_key="k1")
        self.assertEqual((result.revision, result.replayed), (before[0] + 1, False))

    def test_a_death_mid_chain_rolls_back_side_effects_a_handler_already_wrote(self):
        before = self.snapshot()
        with mock.patch.object(engine, "dump", side_effect=Crash), support_clock(), self.assertRaises(Crash):
            services.tick(self.iid)  # the due timer ran the escalation handler (a row), then the process "died" serializing
        restart()
        self.assertEqual(self.snapshot(), before)
        with support_clock():
            services.tick(self.iid)
        self.assertIn("escalate:O-1", support.records())
        self.assertEqual(support.records().count("escalate:O-1"), 1)  # exactly once, not once per attempt

    def test_after_commit_a_restart_resumes_from_the_rows_alone(self):
        services.complete(self.iid, self.task("ship"), {}, idempotency_key="k1")
        committed = self.snapshot()
        restart()
        self.assertEqual(self.snapshot(), committed)
        # serialize -> restart -> deserialize -> advance, through every kind of input the runner takes
        services.deliver_message("O-1", "payment_received", {}, "evt-1")
        restart()
        with support_clock():
            services.tick(self.iid)
        restart()
        services.complete(self.iid, self.task("produce"), {}, idempotency_key="k2")
        restart()
        done = services.complete(self.iid, self.task("review"), {}, idempotency_key="k3")
        self.assertEqual(done.status, "completed")
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, committed[0] + 4)
        # the service tasks on the way (validate, book, invoice) and the escalation each ran exactly once
        self.assertEqual(support.records(), ["book:O-1", "escalate:O-1", "invoice:O-1", "validate:O-1"])


def support_clock():
    return support.clock_ahead(seconds=10)


class ConcurrencyTests(support.RealCommitTestCase):
    def setUp(self):
        support.register_test_handlers(self)
        support.standard_definitions()
        self.node = support.sites()[0]
        self.iid = services.start("simple", "O-1", self.node.id, data={"order_id": "O-1"}).instance_id
        self.task = services.open_tasks(self.iid)[0].task_id

    def race(self, calls):
        """Run `calls` (name -> thunk) on separate connections. The first thread is held inside its advance, holding the row lock,
        until the others have started: without the lock the others would read pre-commit state and could not be refused."""
        outcomes, others_started = {}, threading.Event()
        real_load = engine.load

        def slow_load(state, instance):
            if threading.current_thread().name == first:
                others_started.wait(5)
                time.sleep(0.3)  # the others are blocked on the row lock by now
            return real_load(state, instance)

        def run(name, thunk):
            try:
                outcomes[name] = thunk()
            except Exception as exc:  # noqa: BLE001
                outcomes[name] = exc
            finally:
                connections.close_all()

        first = next(iter(calls))
        with mock.patch.object(engine, "load", slow_load):
            threads = [threading.Thread(target=run, args=(n, t), name=n) for n, t in calls.items()]
            threads[0].start()
            time.sleep(0.2)
            for thread in threads[1:]:
                thread.start()
            others_started.set()
            for thread in threads:
                thread.join(15)
        return outcomes

    def test_two_people_completing_the_same_task_one_wins_and_the_other_gets_stale_task(self):
        outcomes = self.race({
            "A": lambda: services.complete(self.iid, self.task, {"who": "A"}, idempotency_key="kA"),
            "B": lambda: services.complete(self.iid, self.task, {"who": "B"}, idempotency_key="kB"),
        })
        self.assertEqual(outcomes["A"].status, "completed")
        self.assertIsInstance(outcomes["B"], services.StaleTask)
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 2)
        self.assertEqual(AdvanceReceipt.objects.count(), 1)

    def test_the_same_submission_arriving_twice_at_once_acts_once_and_both_callers_get_the_same_outcome(self):
        outcomes = self.race({
            "A": lambda: services.complete(self.iid, self.task, {}, idempotency_key="k"),
            "B": lambda: services.complete(self.iid, self.task, {}, idempotency_key="k"),
        })
        self.assertEqual({o.revision for o in outcomes.values()}, {2})
        self.assertEqual(sorted(o.replayed for o in outcomes.values()), [False, True])
        self.assertEqual(ProcessInstance.objects.get(pk=self.iid).version, 2)
        self.assertEqual(AdvanceReceipt.objects.count(), 1)
