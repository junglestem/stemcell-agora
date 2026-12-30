from datetime import datetime, timedelta, timezone
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.collector.retention import purge_captures
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.collector.window import cutoff
from config.testkit import World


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
            Record("exchangerate", "boundary", {"AsOfDate": "2027-02-28"}, scope={"account": "1234"}),
        ]
        with self.assertLogs("collector.retention", "INFO") as evidence, connection.cursor() as cursor:
            self.assertEqual(stage_records(cursor, self.integration, rows, self.now), 1)
            cursor.execute("SELECT source_record FROM public.facts_fact")
            self.assertEqual(cursor.fetchall(), [("boundary",)])
        self.assertIn("refused 1 records", evidence.output[0])

    def test_purge_retires_dormant_records_and_preserves_surviving_ditto(self):
        old = self.threshold - timedelta(microseconds=1)
        with connection.cursor() as cursor:
            stage_records(cursor, self.integration, [
                Record("invoice", source, {"TxnDate": "2027-02-27", "amount": 42},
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
        with self.assertLogs("collector.retention", "INFO") as evidence:
            self.assertEqual(purge_captures(connection, self.now), (2, 1))
        self.assertIn("facts deleted=2, records retired=1", evidence.output[0])
        self.assertEqual(purge_captures(connection, self.now), (0, 0))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT source_record, marker, payload->>'amount'
                FROM public.facts_fact ORDER BY source_record
            """)
            self.assertEqual(cursor.fetchall(), [("dormant", "tombstone", None), ("resighted", "", "42")])
            cursor.execute("SELECT source_record FROM public.facts_record_current")
            self.assertEqual(cursor.fetchall(), [("resighted",)])
