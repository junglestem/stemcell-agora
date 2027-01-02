from datetime import datetime, timedelta, timezone
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from apps.commondata.collector import retention
from apps.commondata.collector.retention import sweep
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.collector.window import cutoff
from config.testkit import RealCommitTestCase, World


class CaptureRetentionTests(TestCase):
    def setUp(self):
        self.now = datetime(2028, 2, 29, 12, tzinfo=timezone.utc)
        self.threshold = datetime(2027, 2, 28, 12, tzinfo=timezone.utc)
        node = World().north.pk
        call_command("seed_collector_config", org_node_id=node, stdout=StringIO())
        self.integration = {
            "key": "quickbooks", "org_node_id": node, "rbac_domain": "financial",
            "public": False, "target_scope": {"account": ["1234"]},
        }

    def test_refuses_transactions_by_transaction_date_and_admits_boundary_rate(self):
        self.assertEqual(cutoff(self.now), self.threshold)
        rows = [
            Record("invoice", "old", {
                "TxnDate": "2027-02-27", "MetaData": {"LastUpdatedTime": "2028-02-29T12:00:00Z"},
            }, scope={"account": "1234"}),
            Record("invoice", "missing", {"MetaData": {"LastUpdatedTime": self.now.isoformat()}},
                   scope={"account": "1234"}),
            Record("exchangerate", "boundary", {"AsOfDate": "2027-02-28"}, scope={"account": "1234"}),
        ]
        with self.assertLogs("collector.retention", "INFO") as evidence, connection.cursor() as cursor:
            self.assertEqual(stage_records(cursor, self.integration, rows, self.now), 1)
            cursor.execute("SELECT source_record FROM public.facts_fact")
            self.assertEqual(cursor.fetchall(), [("boundary",)])
        self.assertIn("refused 2 records", evidence.output[0])

    def test_sweep_retires_dormant_current_and_keeps_surviving_ditto(self):
        old = self.threshold - timedelta(microseconds=1)
        with connection.cursor() as cursor:
            stage_records(cursor, self.integration, [
                Record("invoice", source, {"TxnDate": "2027-02-28", "amount": 42},
                       scope={"account": "1234"})
                for source in ("dormant", "resighted")
            ], old)
            cursor.execute("UPDATE public.facts_fact SET staged_at = %s", (self.now,))
            cursor.execute("UPDATE public.facts_fact SET captured_at = NULL WHERE source_record = 'dormant'")
            cursor.execute("""
                UPDATE public.facts_record_current SET payload_hash = 'test'
                WHERE source_record = 'resighted'
                RETURNING endpoint_id
            """)
            endpoint, = cursor.fetchone()
            cursor.execute("""
                INSERT INTO public.facts_fact
                    (endpoint_id, source_record, observed_at, captured_at, state, marker)
                VALUES (%s, 'resighted', %s, %s, 'settled', 'ditto')
            """, (endpoint, self.threshold, self.threshold))
        with (
            self.assertLogs("collector.retention", "INFO") as evidence,
            CaptureQueriesContext(connection) as queries,
        ):
            self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 1)
        lock_and_scan = [
            "scan" if "CLOSE collector_record_age" in query["sql"] else "lock"
            for query in queries
            if "CLOSE collector_record_age" in query["sql"]
            or ("collector_capture_state" in query["sql"] and "FOR UPDATE" in query["sql"])
        ]
        scan = lock_and_scan.index("scan")
        self.assertEqual(lock_and_scan[scan + 1], "lock")
        self.assertIn("Retention trimmed", evidence.output[0])
        self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 0)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT source_record, marker, payload->>'amount'
                FROM public.facts_fact ORDER BY source_record, observed_at
            """)
            self.assertEqual(cursor.fetchall(), [("dormant", "tombstone", None), ("resighted", "", "42"), ("resighted", "ditto", None)])
            cursor.execute("SELECT source_record FROM public.facts_record_current ORDER BY source_record")
            self.assertEqual(cursor.fetchall(), [("resighted",)])

    def test_sweep_discards_candidates_when_generation_moves_during_scan(self):
        with connection.cursor() as cursor:
            stage_records(cursor, self.integration, [
                Record("invoice", "aged", {"TxnDate": "2027-02-27"}, scope={"account": "1234"}),
            ], self.threshold - timedelta(days=1))
            stage_records(cursor, self.integration, [
                Record("invoice", "aged", {"TxnDate": "2027-02-28"}, scope={"account": "1234"}),
            ], self.threshold)

        def scan_with_reset(cursor, key, threshold):
            ids = scan(cursor, key, threshold)
            if key == "quickbooks":
                self.assertEqual(len(ids), 1)
                cursor.execute("""
                    UPDATE public.collector_capture_state
                    SET capture_generation = capture_generation + 1
                    WHERE integration_key = %s
                """, (key,))
            return ids

        scan = retention._record_expired_ids
        with patch.object(retention, "_record_expired_ids", side_effect=scan_with_reset):
            self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 0)
        with connection.cursor() as cursor:
            cursor.execute("SELECT payload->>'TxnDate' FROM public.facts_fact ORDER BY observed_at")
            self.assertEqual(cursor.fetchall(), [("2027-02-27",), ("2027-02-28",)])
        self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 1)

    def test_complete_sweep_retires_invoice_that_aged_out_after_capture(self):
        invoice = Record("invoice", "aged", {"TxnDate": "2027-02-27"},
                         scope={"account": "1234"}, snapshot=True)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE public.collector_integration
                SET rbac_domain = 'financial', target_scope = '{"account": ["1234"]}'
                WHERE integration_key = 'quickbooks'
            """)
            self.assertEqual(stage_records(cursor, self.integration, [invoice], self.threshold), 1)
            self.assertEqual(stage_records(
                cursor, self.integration, [invoice], self.now, complete_datasets={"invoice"},
            ), 0)
            cursor.execute("SELECT source_record FROM public.facts_record_current")
            self.assertEqual(cursor.fetchall(), [])
        self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 0)

    def test_sweep_retires_expired_dateless_snapshots_for_both_quickbooks_keys(self):
        old = self.threshold - timedelta(microseconds=1)
        for key in ("quickbooks", "quickbooks_demo"):
            integration = {**self.integration, "key": key}
            with connection.cursor() as cursor:
                for source, captured in (("expired", old), ("boundary", self.threshold)):
                    record = Record("taxclassification", source, {"Id": source, "Name": "Fixture"},
                                    observed_at=old, scope={"account": "1234"}, snapshot=True)
                    self.assertEqual(stage_records(cursor, integration, [record], captured), 1)
        report = sweep(connection, self.now)
        self.assertEqual(report["source_records_retired"], 2)
        self.assertEqual(report["staged_fact_history"], 2)
        self.assertEqual(sweep(connection, self.now, apply=True), report)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT endpoint.integration_key, current.source_record
                FROM public.facts_record_current current
                JOIN public.facts_endpoint endpoint ON endpoint.id = current.endpoint_id
                ORDER BY endpoint.integration_key, current.source_record
            """)
            self.assertEqual(cursor.fetchall(), [
                ("quickbooks", "boundary"),
                ("quickbooks_demo", "boundary"),
            ])

    def test_dual_clock_sweep_preserves_exact_survivors_without_temp_tables(self):
        def reject_temp_table(execute, sql, params, many, context):
            self.assertNotRegex(sql, r"(?i)\bCREATE\s+(?:GLOBAL\s+|LOCAL\s+)?TEMP(?:ORARY)?\s+TABLE\b")
            return execute(sql, params, many, context)

        yesterday = self.now - timedelta(days=1)
        scope = {"account": "1234"}

        def invoice(source, date):
            return Record("invoice", source, {"TxnDate": date, "amount": 42}, scope=scope)

        with connection.cursor() as cursor:
            # Model recent captures already on disk from before the date gate.
            self.assertEqual(stage_records(cursor, self.integration, [
                invoice("aged_current", "2027-02-28"),
                invoice("updated", "2027-02-28"),
                invoice("retired", "2027-02-28"),
                invoice("boundary", "2027-02-28"),
            ], yesterday), 4)
            cursor.execute("""
                UPDATE public.facts_fact SET payload = jsonb_set(payload, '{TxnDate}', '"2027-02-27"')
                WHERE source_record <> 'boundary'
            """)
            cursor.execute("UPDATE public.facts_record_current SET payload_hash = 'test'")
            cursor.execute("""
                INSERT INTO public.facts_fact
                    (endpoint_id, source_record, observed_at, captured_at, state, marker)
                SELECT endpoint_id, source_record, %s, %s, 'settled', 'ditto'
                FROM public.facts_record_current
            """, (yesterday + timedelta(hours=1), yesterday))
            cursor.execute("""
                INSERT INTO public.facts_fact
                    (endpoint_id, source_record, observed_at, captured_at, state, marker)
                SELECT endpoint_id, source_record, %s, %s, 'settled', 'tombstone'
                FROM public.facts_record_current WHERE source_record = 'retired'
            """, (yesterday + timedelta(hours=2), yesterday))
            self.assertEqual(stage_records(cursor, self.integration, [
                invoice("updated", "2027-02-28"),
                Record("taxclassification", "dateless", {"Id": "dateless", "TxnDate": "2000-01-01"},
                       scope=scope, observed_at=self.threshold - timedelta(days=1)),
            ], yesterday + timedelta(hours=2)), 2)
            old = self.threshold - timedelta(microseconds=1)
            self.assertEqual(stage_records(cursor, self.integration, [
                Record("taxclassification", "capture_expired", {"Id": "capture_expired"},
                       scope=scope, snapshot=True),
            ], old), 1)
            # The retired anchor now qualifies on both clocks.
            cursor.execute("""
                UPDATE public.facts_fact SET captured_at = %s
                WHERE source_record = 'retired' AND marker = ''
            """, (old,))
            cursor.execute("""
                SELECT id, payload, marker FROM public.facts_fact
                WHERE source_record IN ('boundary', 'dateless') OR payload->>'TxnDate' = '2027-02-28'
                ORDER BY id
            """)
            survivors = cursor.fetchall()

        with connection.execute_wrapper(reject_temp_table), patch(
            "apps.commondata.collector.retention.BATCH_SIZE", 1,
        ):
            self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 7)
        self.assertEqual(sweep(connection, self.now, apply=True)["staged_fact_history"], 0)
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, payload, marker FROM public.facts_fact WHERE marker <> 'tombstone' ORDER BY id")
            self.assertEqual(cursor.fetchall(), survivors)
            cursor.execute("""
                SELECT source_record, captured_at, payload FROM public.facts_fact
                WHERE marker = 'tombstone' ORDER BY source_record
            """)
            self.assertEqual(cursor.fetchall(), [
                ("aged_current", self.now, None),
                ("capture_expired", self.now, None),
                ("retired", yesterday, None),
            ])
            cursor.execute("""
                SELECT current.source_record, fact.payload->>'amount'
                FROM public.facts_record_current current JOIN public.facts_fact fact ON fact.id = current.fact_id
                ORDER BY current.source_record
            """)
            self.assertEqual(cursor.fetchall(), [("boundary", "42"), ("dateless", None), ("updated", "42")])


class CaptureRetentionLockTests(RealCommitTestCase):
    def test_ddl_can_finish_while_sweep_writes_facts(self):
        now = datetime(2028, 2, 29, 12, tzinfo=timezone.utc)
        old = cutoff(now) - timedelta(days=1)
        node = World().north.pk
        call_command("seed_collector_config", org_node_id=node, stdout=StringIO())
        integration = {
            "key": "quickbooks", "org_node_id": node, "rbac_domain": "financial",
            "public": False, "target_scope": {"account": ["1234"]},
        }
        with connection.cursor() as cursor:
            stage_records(cursor, integration, [
                Record("invoice", "aged", {"TxnDate": "2027-02-27"}, scope={"account": "1234"}),
            ], old)
            stage_records(cursor, integration, [
                Record("invoice", "aged", {"TxnDate": "2028-02-28"}, scope={"account": "1234"}),
            ], now)

        ddl = connection.copy()
        trim = retention._trim_integration

        def trim_with_ddl(cursor, key, moment, threshold, apply):
            result = trim(cursor, key, moment, threshold, apply)
            if key != "quickbooks" or not result["staged_fact_history"]:
                return result
            # From a different backend, require an exclusive table lock
            # while the retention transaction still holds its fact locks.
            with ddl.cursor() as migration:
                migration.execute("SET lock_timeout = '2s'")
                migration.execute("""
                    ALTER TABLE public.collector_capture_state
                    ADD COLUMN retention_lock_probe boolean
                """)
                migration.execute("""
                    ALTER TABLE public.collector_capture_state
                    DROP COLUMN retention_lock_probe
                """)
            return result

        try:
            with patch.object(retention, "_trim_integration", side_effect=trim_with_ddl):
                self.assertEqual(sweep(connection, now, apply=True)["staged_fact_history"], 1)
            with connection.cursor() as cursor:
                cursor.execute("SELECT payload->>'TxnDate' FROM public.facts_fact WHERE source_record = 'aged'")
                self.assertEqual(cursor.fetchall(), [("2028-02-28",)])
        finally:
            ddl.close()
