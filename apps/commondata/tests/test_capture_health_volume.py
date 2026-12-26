"""Health reads at an exchangerate-shaped volume (#474).

Production stamped one staged_at on about 380k QuickBooks exchange-rate facts.
``ORDER BY staged_at DESC, state`` then sorted that endpoint and the integration
health page hit the web role's statement timeout. A handful of rows still plans
as a short incremental sort on ``facts_fact_history`` and finishes immediately.
The sort of the whole endpoint appears when that newest staged_at covers it.

This fixture is one endpoint, one staging timestamp, and more than 100k facts.
The failed row is inserted first, and ``latest_settled_fact_id`` points at a
later settled row. The health answer still has to be that failure, and every
other expected QuickBooks dataset still has to show as never staged.
"""
import json
from time import monotonic

from importlib import import_module

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase

from apps.commondata.capture_health import list_capture_health
from apps.commondata.collector.pollers.quickbooks import DATASETS
from apps.core.services import utcnow
from config.testkit import World

# Above the 100k bar. The rows share one staged_at, which is the shape that
# forces a sort when state is not in the index order.
FACTS = 120_000
# agora_app's statement_timeout is 30s. The page read has to finish inside a
# small share of that. The plan gate below is what rejects the sort: a compact
# table can sort this volume in memory, and the production timeout was the
# bloated heap.
BUDGET_SECONDS = 2
LATEST_CYCLE_INDEX = (
    "CREATE INDEX facts_fact_latest_cycle ON public.facts_fact "
    "USING btree (endpoint_id, staged_at DESC, state)"
)


def _nodes(plan):
    yield plan
    for child in plan.get("Plans") or ():
        yield from _nodes(child)


class ExchangeRateHealthVolumeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        cls.staged_at = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET enabled = false
            """)
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key = 'quickbooks'
                RETURNING org_node_id, rbac_domain
            """)
            org_node_id, domain = cursor.fetchone()
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('quickbooks', 'exchangerate', %s, %s, 'source', false)
                RETURNING id
            """, [org_node_id, domain])
            endpoint_id = cursor.fetchone()[0]
            cursor.execute("ALTER TABLE facts_fact DISABLE TRIGGER facts_fact_point_current")
            try:
                # The failure is not the newest id and not latest_settled_fact_id.
                cursor.execute("""
                    INSERT INTO facts_fact
                        (endpoint_id, source_record, observed_at, staged_at, state, payload, error_class)
                    VALUES (%s, 'rate-failed', %s, %s, 'failed', NULL, 'HTTP_500')
                """, [endpoint_id, cls.staged_at, cls.staged_at])
                cursor.execute("""
                    INSERT INTO facts_fact
                        (endpoint_id, source_record, observed_at, staged_at, state, payload)
                    SELECT %s, 'rate-' || g, %s, %s, 'settled', jsonb_build_object('rate', '1')
                    FROM generate_series(1, %s) AS g
                """, [endpoint_id, cls.staged_at, cls.staged_at, FACTS])
                cursor.execute("""
                    UPDATE facts_endpoint SET latest_settled_fact_id = (
                        SELECT id FROM facts_fact
                        WHERE endpoint_id = %s AND state = 'settled'
                        ORDER BY id DESC
                        LIMIT 1
                    )
                    WHERE id = %s
                """, [endpoint_id, endpoint_id])
            finally:
                cursor.execute("ALTER TABLE facts_fact ENABLE TRIGGER facts_fact_point_current")
            cursor.execute("ANALYZE facts_fact")
            cursor.execute("""
                SELECT count(*),
                       count(*) FILTER (WHERE state = 'failed'),
                       count(DISTINCT staged_at)
                FROM facts_fact WHERE endpoint_id = %s
            """, [endpoint_id])
            total, failed, stamps = cursor.fetchone()
        if total != FACTS + 1 or failed != 1 or stamps != 1:
            raise RuntimeError(f"volume seed was {total} rows, {failed} failed, {stamps} stamps")

    def test_a_fat_endpoint_stays_inside_the_health_budget_and_keeps_its_failure(self):
        self.assertIn("exchangerate", DATASETS)
        self.assertGreaterEqual(FACTS, 100_000)
        self.assertGreaterEqual(len(DATASETS), 60)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT pg_get_indexdef(indexrelid)
                FROM pg_index
                JOIN pg_class ON pg_class.oid = pg_index.indexrelid
                WHERE pg_class.relname = 'facts_fact_latest_cycle'
            """)
            self.assertEqual(cursor.fetchone()[0], LATEST_CYCLE_INDEX)
            cursor.execute("SET statement_timeout = %s", [f"{int(BUDGET_SECONDS * 1000)}ms"])
        captured = []

        def record(execute, sql, params, many, context):
            captured.append((sql, params))
            return execute(sql, params, many, context)

        try:
            started = monotonic()
            with connection.execute_wrapper(record):
                rows = list_capture_health()
            elapsed = monotonic() - started
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '0'")
        self.assertLess(elapsed, BUDGET_SECONDS, f"list_capture_health took {elapsed:.3f}s")

        row = next(item for item in rows if item["key"] == "quickbooks")
        self.assertEqual(row["latest_capture_at"], self.staged_at)
        self.assertIn("exchangerate (failed: HTTP_500)", row["dataset_issues"])
        self.assertNotIn("exchangerate (never staged)", row["dataset_issues"])
        self.assertNotIn("exchangerate (stale)", row["dataset_issues"])
        self.assertFalse(any(issue.startswith("exchangerate (failed, never staged") for issue in row["dataset_issues"]))
        self.assertIn("customer (never staged)", row["dataset_issues"])
        api = next(badge for badge in row["badges"] if badge["slug"] == "api")
        self.assertEqual(api["value"], "Partial")

        sql, params = next(
            (statement, args) for statement, args in captured
            if "ORDER BY staged_at DESC, state ASC" in statement
        )
        with connection.cursor() as cursor:
            cursor.execute("EXPLAIN (FORMAT JSON) " + sql, params)
            document = cursor.fetchone()[0]
        if isinstance(document, str):
            document = json.loads(document)
        nodes = list(_nodes(document[0]["Plan"]))
        sorts = [node["Node Type"] for node in nodes if node["Node Type"] in {"Sort", "Incremental Sort", "Gather Merge"}]
        self.assertEqual(sorts, [])
        scans = [
            node for node in nodes
            if node.get("Index Name") == "facts_fact_latest_cycle"
            and node["Node Type"] in {"Index Scan", "Index Only Scan"}
        ]
        self.assertTrue(scans)
        self.assertTrue(any(node["Node Type"] == "Limit" for node in nodes))


class LatestCycleIndexRecoveryTests(TransactionTestCase):
    """An interrupted CREATE INDEX CONCURRENTLY must not wedge the next migrate."""

    def _fixture_teardown(self):
        # The index change is committed DDL. Flushing here would wipe rows other
        # tests in this process have already committed.
        return

    def test_an_invalid_index_is_rebuilt_and_a_finished_index_stays(self):
        migration = import_module("apps.commondata.migrations.0029_facts_fact_latest_cycle")
        self.assertIs(migration.Migration.atomic, False)
        self.assertIs(migration.Migration.operations[0].atomic, False)
        self.assertIn("CREATE INDEX CONCURRENTLY", migration._create_sql(True))
        self.assertNotIn("CONCURRENTLY", migration._create_sql(False))
        self.assertIn("DROP INDEX CONCURRENTLY", migration._drop_sql(True))
        self.assertNotIn("CONCURRENTLY", migration._drop_sql(False))

        def index_row():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT pg_index.indisvalid,
                           pg_index.indisready,
                           pg_get_indexdef(pg_index.indexrelid),
                           pg_index.indexrelid
                    FROM pg_index
                    JOIN pg_class ON pg_class.oid = pg_index.indexrelid
                    WHERE pg_class.relname = 'facts_fact_latest_cycle'
                """)
                return cursor.fetchone()

        def rebuild():
            with connection.schema_editor(atomic=False) as schema_editor:
                migration.create_facts_fact_latest_cycle(None, schema_editor)

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
                self.assertTrue(cursor.fetchone()[0])
                cursor.execute("DROP INDEX CONCURRENTLY IF EXISTS public.facts_fact_latest_cycle")
                cursor.execute(
                    "CREATE INDEX facts_fact_latest_cycle ON public.facts_fact "
                    "(endpoint_id, staged_at DESC, state)"
                )
                cursor.execute("""
                    UPDATE pg_catalog.pg_index
                    SET indisvalid = false, indisready = false
                    WHERE indexrelid = 'public.facts_fact_latest_cycle'::regclass
                """)
            invalid = index_row()
            self.assertEqual(invalid[0], False)
            self.assertEqual(invalid[1], False)

            rebuild()
            rebuilt = index_row()
            self.assertEqual(rebuilt[0], True)
            self.assertEqual(rebuilt[1], True)
            self.assertEqual(rebuilt[2], LATEST_CYCLE_INDEX)

            rebuild()
            again = index_row()
            self.assertEqual(again[3], rebuilt[3])
            self.assertEqual(again[2], LATEST_CYCLE_INDEX)
        finally:
            rebuild()
