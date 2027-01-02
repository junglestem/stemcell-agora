from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from apps.commondata.collector.retention import sweep
from apps.commondata.collector.window import cutoff
from apps.logs.models import LogEntry
from config.testkit import World


class RetentionSweeperTests(TestCase):
    def test_report_and_apply_preserve_current_and_ditto_anchor(self):
        now = timezone.now()
        boundary = cutoff(now)
        old = boundary - timedelta(days=1)
        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, stdout=StringIO())
        LogEntry.objects.create(tenant_id=world.north.tenant_id, kind="system", summary="Expired", at=old)
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category)
                VALUES ('quickbooks', 'customer', %s, 'financial', 'source'),
                       ('websites', 'http', %s, 'operational', 'source')
                RETURNING id
            """, (world.north.pk, world.north.pk))
            qb, websites = [row[0] for row in cursor.fetchall()]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, payload)
                VALUES (%s, 'live', %s, %s, 'settled', '{"value":1}'),
                       (%s, 'live', %s, %s, 'settled', '{"value":2}'),
                       (%s, 'site', %s, %s, 'settled', '{"value":1}'),
                       (%s, 'site', %s, %s, 'settled', '{"value":2}')
                RETURNING id
            """, (qb, old - timedelta(days=1), old, qb, old, old,
                  websites, now - timedelta(days=31), now - timedelta(days=31), websites, now, now))
            _, anchor, _, current_probe = [row[0] for row in cursor.fetchall()]
            cursor.execute("""
                UPDATE facts_record_current SET payload_hash = 'known' WHERE fact_id = %s
            """, (anchor,))
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
                VALUES (%s, 'live', %s, %s, 'settled', 'ditto'),
                       (%s, 'live', %s, %s, 'settled', 'ditto') RETURNING id
            """, (qb, old + timedelta(hours=1), old, qb, boundary, boundary))
            _, live_ditto = [row[0] for row in cursor.fetchall()]
            # This second anchor is superseded as current, but a retained
            # Ditto still reads its payload through the older, expired Ditto.
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, payload)
                VALUES (%s, 'changed', %s, %s, 'settled', '{"value":3}') RETURNING id
            """, (qb, old, old))
            historical_anchor, = cursor.fetchone()
            cursor.execute("UPDATE facts_record_current SET payload_hash = 'known' WHERE fact_id = %s",
                           (historical_anchor,))
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
                VALUES (%s, 'changed', %s, %s, 'settled', 'ditto'),
                       (%s, 'changed', %s, %s, 'settled', 'ditto') RETURNING id
            """, (qb, old + timedelta(hours=1), old, qb, boundary, boundary))
            _, historical_ditto = [row[0] for row in cursor.fetchall()]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, payload)
                VALUES (%s, 'changed', %s, %s, 'settled', '{"value":4}') RETURNING id
            """, (qb, now, now))
            replacement, = cursor.fetchone()
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('quickbooks', %s, %s, 'settled'), ('quickbooks', %s, %s, 'settled')
            """, (old, old, now, now))
            cursor.execute("""
                INSERT INTO collector_schedule_revision (integration_key, effective_at, mode, cadence_seconds)
                VALUES ('quickbooks', %s, 'auto', 120), ('quickbooks', %s, 'auto', 180)
            """, (old - timedelta(days=1), old))
        expected = dict(logs=1, capture_history_snapshots=1, staged_fact_history=4,
                        source_records_retired=0, compression_credits=0, schedule_revisions=1)
        self.assertEqual(sweep(connection, now), expected)
        self.assertEqual(LogEntry.objects.filter(summary="Expired").count(), 1)
        self.assertEqual(sweep(connection, now, apply=True), expected)
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM facts_fact WHERE endpoint_id IN (%s, %s) ORDER BY id", (qb, websites))
            self.assertEqual([row[0] for row in cursor.fetchall()],
                             sorted([anchor, live_ditto, current_probe, historical_anchor, historical_ditto, replacement]))
            cursor.execute("""
                SELECT source_record, fact_id FROM facts_record_current
                WHERE endpoint_id = %s ORDER BY source_record
            """, (qb,))
            self.assertEqual(cursor.fetchall(), [("changed", replacement), ("live", anchor)])
            cursor.execute("SELECT cadence_seconds FROM collector_schedule_revision WHERE integration_key = 'quickbooks'")
            self.assertEqual(cursor.fetchall(), [(180,)])
        self.assertFalse(LogEntry.objects.filter(summary="Expired").exists())
        self.assertTrue(LogEntry.objects.filter(detail__staged_fact_history=3).exists())
        self.assertEqual(sweep(connection, now, apply=True), dict.fromkeys(expected, 0))

    def test_report_and_apply_remove_credits_before_the_surviving_snapshot_span(self):
        now = timezone.now()
        node = World().north
        call_command("seed_collector_config", org_node_id=node.pk, stdout=StringIO())
        for key, old, beat in (
            ("quickbooks", cutoff(now) - timedelta(days=1), cutoff(now)),
            ("websites", now - timedelta(days=31), now - timedelta(days=1)),
        ):
            with connection.cursor() as cursor:
                cursor.execute("""
                    INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category)
                    VALUES (%s, 'fixture', %s, 'operational', 'source') RETURNING id
                """, (key, node.pk))
                endpoint, = cursor.fetchone()
                cursor.execute("""
                    INSERT INTO facts_fact (endpoint_id, source_record, observed_at, captured_at, state, payload)
                    VALUES (%s, 'one', %s, %s, 'settled', '{"value":1}'),
                           (%s, 'one', %s, %s, 'settled', '{"value":2}')
                """, (endpoint, old, old, endpoint, now, now))
                cursor.execute("""
                    INSERT INTO collector_compression_credit (integration_key, endpoint_id, effective_at, credits)
                    VALUES (%s, %s, %s, 1), (%s, %s, %s, 1)
                """, (key, endpoint, beat, key, endpoint, now))

        report = sweep(connection, now)
        self.assertEqual(report["compression_credits"], 2)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_compression_credit")
            self.assertEqual(cursor.fetchone(), (4,))

        self.assertEqual(sweep(connection, now, apply=True), report)
        with connection.cursor() as cursor:
            cursor.execute("SELECT effective_at FROM collector_compression_credit ORDER BY integration_key")
            self.assertEqual(cursor.fetchall(), [(now,), (now,)])
