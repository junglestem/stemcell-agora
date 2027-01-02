"""Binding resets invalidate staged facts without waiting for settlement to commit."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from queue import Queue
from time import monotonic, sleep
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection

from apps.commondata.collector import schedule
from apps.commondata.collector.bounded_stage import stage_spool
from apps.commondata.collector.pollers.godaddy import DOMAIN_DATASET
from apps.commondata.collector.spool import Spool
from apps.commondata.collector.stage import Outcome, Record, stage_records
from apps.core.services import utcnow
from config.testkit import RealCommitTestCase, World


class SettlementBindingResetTests(RealCommitTestCase):
    def setUp(self):
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO())
        self.now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute(schedule.LOAD_ONE, ("godaddy",))
            self.integration = schedule._integration(cursor.fetchone())
            cursor.execute("""
                INSERT INTO collector_state (integration_key, cursor, last_success_at)
                VALUES ('godaddy', '{"page": 1}', %s)
            """, (self.now,))
        self.run_id = schedule._insert_run(connection, "godaddy", self.now)
        self.record = Record(DOMAIN_DATASET, "example.test", {"domain": "example.test"}, snapshot=True)
        self.context = {
            "connection": connection, "row": self.integration, "now": self.now, "log": None,
            "completed": None, "run_id": self.run_id, "credentials": {},
        }

    def reset_binding(self, *, backend=None):
        reset = connection.copy()
        try:
            with reset.cursor() as cursor:
                cursor.execute("SET lock_timeout = '4s'")
                if backend is not None:
                    cursor.execute("SELECT pg_backend_pid()")
                    backend.put(cursor.fetchone()[0])
                # Exercise the same reset trigger as credential replacement.
                cursor.execute("""
                    UPDATE collector_capture_state SET capture_generation = capture_generation + 1
                    WHERE integration_key = 'godaddy'
                """)
        finally:
            reset.close()

    def assert_skipped(self, *, old_facts):
        with connection.cursor() as cursor:
            cursor.execute("SELECT outcome, dataset_gate, error_class FROM collector_run WHERE id = %s", (self.run_id,))
            self.assertEqual(cursor.fetchone(), ("skipped", None, None))
            cursor.execute("SELECT count(*) FROM facts_fact")
            self.assertEqual(cursor.fetchone(), (old_facts,))
            cursor.execute("SELECT count(*) FROM facts_record_current")
            self.assertEqual(cursor.fetchone(), (0,))
            cursor.execute("SELECT count(*) FROM collector_settlement_spool")
            self.assertEqual(cursor.fetchone(), (0,))
            cursor.execute("""
                SELECT s.cursor, s.last_success_at, i.capture_generation, i.capture_evidence::text
                FROM collector_state s JOIN collector_capture_state i USING (integration_key)
                WHERE s.integration_key = 'godaddy'
            """)
            self.assertEqual(cursor.fetchone(), (None, None, self.integration["capture_generation"] + 1, "{}"))

    def test_reset_commits_after_spool_staging_and_rolls_back_staged_facts(self):
        spool = Spool(connection, self.run_id)
        spool.select(spool.append(self.record))
        self.context["spool"] = spool

        def stage_then_reset(cursor, *args, **kwargs):
            self.assertEqual(stage_spool(cursor, *args, **kwargs), 1)
            cursor.execute("SELECT count(*) FROM facts_fact")
            self.assertEqual(cursor.fetchone(), (1,))
            self.reset_binding()
            return 1

        with patch.object(schedule, "stage_spool", side_effect=stage_then_reset) as stage:
            schedule._close_poll(self.context, Outcome(cursor={"page": 2}), None, self.now)
        stage.assert_called_once()
        self.assert_skipped(old_facts=0)

    def test_reset_waiting_on_current_facts_can_win_without_a_deadlock(self):
        with connection.cursor() as cursor:
            stage_records(cursor, self.integration, [self.record], self.now - timedelta(minutes=1))
        with ThreadPoolExecutor(max_workers=1) as pool:
            reset = None

            def stage_then_start_reset(cursor, *args, **kwargs):
                nonlocal reset
                staged = stage_records(cursor, *args, **kwargs)
                backend = Queue()
                reset = pool.submit(self.reset_binding, backend=backend)
                pid = backend.get(timeout=3)
                # The reset has taken the integration row and needs the current
                # fact modified by staging. A blocking late lock would deadlock.
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    cursor.execute("SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", (pid,))
                    if cursor.fetchone()[0]:
                        return staged
                    sleep(0.02)
                self.fail("The binding reset did not reach the locked fact")

            updated = Record(DOMAIN_DATASET, self.record.source_record,
                             {"domain": "example.test", "status": "active"}, snapshot=True)
            with patch.object(schedule, "stage_records", side_effect=stage_then_start_reset) as stage:
                schedule._close_poll(self.context, Outcome([updated], cursor={"page": 2}), None, self.now)
            stage.assert_called_once()
            self.assertIsNotNone(reset)
            reset.result(timeout=5)
        self.assert_skipped(old_facts=1)
