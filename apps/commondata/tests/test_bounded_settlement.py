"""Differential settlement fixtures with isolated copies of the same seed state."""
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase

from apps.commondata.collector.bounded_stage import stage_spool
from apps.commondata.collector.budget import collecting_records
from apps.commondata.collector.errors import BudgetExhausted
from apps.commondata.collector.http import Http, Response
from apps.commondata.collector.memory import settlement_memory
from apps.commondata.collector.pollers import homeassistant, meta, quickbooks, unifi_home, websites
from apps.commondata.collector.schedule import POLL_LOCK_NAMESPACE, _poll_lock, _run_entry, cycle
from apps.commondata.collector.spool import Spool, reap
from apps.commondata.collector.stage import Outcome, Record, record_batch, stage_records
from config.testkit import World


NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
SLICES = (1, 7, 64, 1000)


class BoundedSettlementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO())

    def sql(self, query, params=()):
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall() if cursor.description else None

    def integration(self, key):
        names = ("org_node_id", "rbac_domain", "public", "settings", "target_scope")
        row, = self.sql("""
            SELECT org_node_id, rbac_domain, public, settings::text, target_scope::text
            FROM collector_integration WHERE integration_key = %s
        """, (key,))
        result = dict(zip(names, row))
        result.update(key=key, settings=json.loads(result["settings"]), target_scope=json.loads(result["target_scope"]))
        return result

    def spool(self, key):
        (run,), = self.sql("""
            INSERT INTO collector_run (integration_key, started_at)
            VALUES (%s, %s) RETURNING id
        """, (key, NOW))
        return Spool(connection, run)

    def state(self, key):
        # Sequence allocation itself is outside transaction rollback. Normalize the
        # generated ids while preserving insert order and exact pointer targets.
        return (
            self.sql("""
                SELECT endpoint.dataset, fact.source_record, fact.source_revision,
                       fact.observed_at, fact.captured_at, fact.state, fact.payload::text,
                       fact.error_class, fact.marker, fact.clock_fields, fact.is_change
                FROM facts_fact fact JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = %s ORDER BY fact.id
            """, (key,)),
            self.sql("""
                WITH ranked AS (SELECT id, row_number() OVER (ORDER BY id) AS ordinal FROM facts_fact)
                SELECT endpoint.dataset, current.source_record, ranked.ordinal,
                       current.payload_hash, current.last_seen, current.last_staged_at
                FROM facts_record_current current
                JOIN facts_endpoint endpoint ON endpoint.id = current.endpoint_id
                JOIN ranked ON ranked.id = current.fact_id
                WHERE endpoint.integration_key = %s ORDER BY endpoint.dataset, current.source_record
            """, (key,)),
            self.sql("""
                WITH ranked AS (SELECT id, row_number() OVER (ORDER BY id) AS ordinal FROM facts_fact)
                SELECT endpoint.dataset, ranked.ordinal, endpoint.keep_snapshots
                FROM facts_endpoint endpoint LEFT JOIN ranked ON ranked.id = endpoint.latest_settled_fact_id
                WHERE endpoint.integration_key = %s ORDER BY endpoint.dataset
            """, (key,)),
            self.sql("SELECT capture_evidence::text FROM collector_capture_state WHERE integration_key = %s", (key,)),
            self.sql("SELECT dittos, volatile_fields FROM collector_capture_stat WHERE integration_key = %s", (key,)),
        )

    def settle(self, integration, now, outcome, *, spool=None, size=None):
        integration["secrets"] = outcome.secrets
        integration.pop("ditto_capture", None)
        counts = {}
        complete = not (outcome.failed or outcome.partial or outcome.budget_limited or outcome.resume_after is not None)
        with connection.cursor() as cursor:
            stage = stage_records if spool is None else stage_spool
            options = {} if spool is None else {"slice_size": size}
            result = stage(
                cursor, integration, outcome.records if spool is None else spool, now,
                complete=complete, complete_datasets=outcome.complete_datasets,
                present_sources=outcome.present_sources, prune_before=outcome.prune_before,
                prune_datasets=outcome.prune_datasets, gate_counts=counts, **options,
            )
            if spool is not None:
                spool.clear_rows(cursor)
        return result, counts, integration.get("ditto_capture"), outcome.cursor, outcome.refreshed_sources

    def run_fixture(self, key, produce, size):
        with transaction.atomic():
            returns = []
            for step in range(produce.polls):
                integration = self.integration(key)
                now = NOW + step * timedelta(minutes=1)
                spool = self.spool(key) if size is not None else None
                with collecting_records(spool):
                    outcome = produce(step, now)
                returns.append(self.settle(integration, now, outcome, spool=spool, size=size))
            result = returns, self.state(key)
            transaction.set_rollback(True)
        return result

    def equivalent(self, key, produce, polls=1):
        produce.polls = polls
        expected = self.run_fixture(key, produce, None)
        for size in SLICES:
            with self.subTest(slice_size=size):
                self.assertEqual(self.run_fixture(key, produce, size), expected)
        return expected

    def test_home_assistant_production_shaped(self):
        def produce(step, now):
            def transport(method, url, **kwargs):
                data = {}
                if url.endswith("/api/states"):
                    data = [
                        {"entity_id": f"sensor.room_{index}", "state": "open", "last_updated": NOW.isoformat(),
                         "attributes": {"friendly_name": f"Room {index}", "device_class": "door"}}
                        for index in range(10_000)
                    ]
                elif url.endswith(("/services", "/events", "/components", "/calendars")) or "/logbook/" in url or "/history/" in url:
                    data = []
                return Response(200, json.dumps(data))

            return homeassistant.poll(
                {"HOMEASSISTANT_TOKEN": "fixture"}, {"HOMEASSISTANT_URL": "https://ha.example.test"},
                now=now, timeout=30, state_cursor=None, http=Http(transport=transport),
            )

        outcomes, state = self.equivalent("homeassistant", produce, polls=2)
        self.assertGreaterEqual(outcomes[0][0], 10_000)
        self.assertGreaterEqual(sum(row[8] == "ditto" for row in state[0]), 10_000)

    def test_meta_continuation_and_late_secret(self):
        secret = "page-token-appears-before-it-is-issued"

        continuation = None

        def produce(step, now):
            nonlocal continuation

            def transport(method, url, *, params, **kwargs):
                path = url.removeprefix(meta.GRAPH + "/")
                if path == "me/accounts" and not params.get("after"):
                    return Response(200, json.dumps({
                        "data": [{"id": "111", "name": secret}],
                        "paging": {"next": "https://example.test", "cursors": {"after": "second"}},
                    }))
                if path == "111":
                    return Response(200, json.dumps({"access_token": secret}))
                if path == "me/accounts" and step == 0:
                    raise BudgetExhausted("meta")
                if path == "me/accounts":
                    return Response(200, '{"data":[{"id":"222"}]}')
                if path == "222":
                    return Response(200, json.dumps({"access_token": secret}))
                return Response(200, '{"data":[]}')

            outcome = meta.poll(
                {meta.TOKEN: "system-token"}, {}, now=now, timeout=30,
                state_cursor=None if step == 0 else continuation, http=Http(transport=transport),
            )
            continuation = outcome.cursor
            return outcome

        outcomes, state = self.equivalent("meta", produce, polls=2)
        self.assertTrue(outcomes[0][3]["pending"])
        self.assertEqual(outcomes[1][3], {})
        self.assertNotIn(secret, repr(state))

    def test_websites_window_and_empty_enumeration(self):
        def produce(step, now):
            attempts = [("sample", {
                "error": None,
                "levels": {level: {"state": "up", "latency_ms": 10} for level in websites.LEVELS},
                "verdict": {"state": "up"},
            })]
            return websites._from_attempts(
                attempts if step < 2 else [], now - timedelta(days=30) if step < 2 else now,
            )

        _, state = self.equivalent("websites", produce, polls=3)
        self.assertEqual(state[0], [])

    def test_poll_wide_duplicate_scope_failure_learning_binding_and_retirement(self):
        def produce(step, now):
            if step == 6:
                self.sql("UPDATE collector_integration SET settings = '{}' WHERE integration_key = 'homeassistant'")
            records = record_batch()
            if step < 8:
                for i in range(70):
                    records.append(Record("config", f"sensor.{i}", {
                        "status": "open", "stamp": now.isoformat(timespec="microseconds"),
                    }, snapshot=True))
            if step == 4:
                records.append(Record("config", "sensor.0", {"duplicate": True}, snapshot=True))
                records.append(Record("config", "wrong-site", {}, scope={"site": "unknown"}, snapshot=True))
            if step == 5:
                records.append(Record("config", "failed-last", state="failed", snapshot=True))
            return Outcome(records, complete_datasets={"config"})

        _, state = self.equivalent("homeassistant", produce, polls=9)
        self.assertTrue(any(row[8] == "tombstone" for row in state[0]))
        self.assertTrue(any(row[8] == "ditto" for row in state[0]))

    def test_quickbooks_selected_order_and_elision(self):
        def produce(step, now):
            count = 1 if step == 0 else quickbooks.ELIDE_UNCHANGED_AFTER + 1
            unchanged = [
                Record("preferences", f"A{i}", {"same": True}, snapshot=True)
                for i in range(count)
            ]
            changed = Record("preferences", "B", {"changed": step, "rate": Decimal("1.2300")}, snapshot=True)
            if step == 0:
                return Outcome([changed, *unchanged])
            return Outcome(
                [changed], refreshed_datasets={"preferences"},
                refreshed_sources={"preferences": [record.source_record for record in unchanged]},
                budget_limited=True,
            )

        outcomes, state = self.equivalent("quickbooks", produce, polls=2)
        self.assertEqual([row[1] for row in state[0]], ["B", "A0", "B"])
        self.assertEqual(len(outcomes[1][-1]["preferences"]), quickbooks.ELIDE_UNCHANGED_AFTER + 1)
        self.assertIn('"1.2300"', state[0][-1][6])

    def test_record_date_gate_and_retention(self):
        def produce(step, now):
            return Outcome([
                Record("state", "sensor.current", {"last_updated": NOW.isoformat()}, snapshot=True),
                Record("state", "sensor.old", {"last_updated": "2000-01-01T00:00:00Z"}, snapshot=True),
                Record("state", "sensor.invalid", {"last_updated": "invalid"}, snapshot=True),
            ], complete_datasets={"state"})

        outcomes, state = self.equivalent("homeassistant", produce)
        self.assertEqual([row[1] for row in state[0]], ["sensor.current"])
        self.assertEqual(outcomes[0][1]["state"]["policy"], 1)
        self.assertEqual(outcomes[0][1]["state"]["invalid-clock"], 1)

    def test_uncaught_budget_uses_construction_order(self):
        for size in (None, *SLICES):
            with self.subTest(slice_size=size), transaction.atomic():
                spool = self.spool("homeassistant")

                def invoke():
                    first = Record("config", "A", {"value": 1}, snapshot=True)
                    second = Record("config", "B", {"value": 2}, snapshot=True)
                    Outcome([second, first])
                    raise BudgetExhausted("homeassistant")

                outcome, error, _ = _run_entry({
                    "row": self.integration("homeassistant"), "run_id": spool.run_id,
                    "started": NOW, "wall": None, "connection": connection,
                    "bounded_settlement": size is not None, "caller_atomic": True,
                }, invoke)
                self.assertIsNone(error)
                self.assertTrue(outcome.budget_limited)
                self.settle(self.integration("homeassistant"), NOW, outcome, spool=spool if size else None, size=size)
                self.assertEqual([row[1] for row in self.state("homeassistant")[0]], ["A", "B"])
                transaction.set_rollback(True)

    def test_unifi_uncaught_budget_guards_prefix_with_learned_cookie(self):
        key = "unifi_home"
        cookie = "fixture-issued-session-value"
        credentials = {"UNIFI_HOME_USERNAME": "fixture-user", "UNIFI_HOME_PASSWORD": "fixture-password"}

        def transport(method, url, **kwargs):
            if url.endswith("/api/login"):
                return Response(200, "{}", cookies={"unifises": cookie})
            if url.endswith("/api/self/sites"):
                return Response(200, json.dumps({"meta": {"rc": "ok"}, "data": [
                    {"name": "default", "desc": cookie},
                ]}))
            if url.endswith("/logout"):
                return Response(200, "{}")
            raise BudgetExhausted(key)

        def invoke():
            return unifi_home.poll(credentials, {"UNIFI_HOME_URL": "https://unifi.example.test"},
                                   now=NOW, timeout=30, state_cursor=None, http=Http(transport=transport))

        expected = None
        for size in (None, *SLICES):
            with self.subTest(slice_size=size), transaction.atomic():
                run = self.spool(key)
                context = {
                    "row": self.integration(key), "run_id": run.run_id, "started": NOW,
                    "wall": None, "connection": connection, "caller_atomic": True,
                    "bounded_settlement": size is not None,
                }
                outcome, error, _ = _run_entry(context, invoke)
                self.assertIsNone(error)
                self.assertTrue(outcome.budget_limited)
                self.assertEqual(outcome.secrets, [cookie])
                result = self.settle(self.integration(key), NOW, outcome, spool=context.get("spool"), size=size)
                self.assertEqual(result[0], 1)
                state = self.state(key)
                self.assertEqual(json.loads(state[0][0][6])["desc"], "")
                self.assertNotIn(cookie, repr(state))
                if expected is None:
                    expected = result, state
                self.assertEqual((result, state), expected)
                transaction.set_rollback(True)

    def test_scheduler_rolls_back_finalization_and_retains_spool(self):
        key = "homeassistant"
        self.sql("""
            UPDATE collector_integration SET enabled = true, cadence_seconds = 1, cadence_mode = 'manual'
            WHERE integration_key = %s
        """, (key,))
        before = self.state(key)
        for size in (None, *SLICES):
            with self.subTest(slice_size=size), transaction.atomic():
                self.sql("UPDATE collector_integration SET bounded_settlement = %s WHERE integration_key = %s",
                         (size is not None, key))

                def poll(*args, **kwargs):
                    return Outcome([Record("config", "source", {"sample": True}, snapshot=True)])

                from apps.commondata.collector import schedule

                finish = schedule._finish_cursor

                def fail_at_finalize(*args, **kwargs):
                    if kwargs["outcome"] == "settled":
                        raise RuntimeError("injected finalization failure")
                    return finish(*args, **kwargs)

                with (
                    patch.object(schedule, "_finish_cursor", side_effect=fail_at_finalize),
                    patch("apps.commondata.collector.capture.COMPARE_SLICE", size or 64),
                ):
                    self.assertTrue(cycle(
                        connection, now=NOW, registry={key: SimpleNamespace(poll=poll)},
                        environ={"HOMEASSISTANT_TOKEN": "fixture"}, completed=lambda: NOW,
                    ))
                self.assertEqual(self.state(key), before)
                self.assertEqual(self.sql("SELECT outcome, error_class FROM collector_run"),
                                 [("failed", "RuntimeError")])
                self.assertEqual(self.sql("SELECT count(*) FROM collector_settlement_spool"),
                                 [(int(size is not None),)])
                transaction.set_rollback(True)

    def test_reaper_skips_active_runs_and_preserves_recent_rows(self):
        stale = self.spool("meta")
        active = self.spool("websites")
        recent = self.spool("homeassistant")
        for spool in (stale, active, recent):
            spool.append(Record("config", "sample", {"transient": True}))
        moment = datetime.now(UTC)
        self.sql("UPDATE collector_settlement_spool SET created_at = %s WHERE run_id IN (%s, %s)",
                 (moment - timedelta(hours=2), stale.run_id, active.run_id))
        self.assertTrue(_poll_lock(connection, "websites"))
        try:
            with connection.cursor() as cursor:
                reap(cursor, moment, POLL_LOCK_NAMESPACE)
            self.assertEqual(self.sql("SELECT run_id FROM collector_settlement_spool ORDER BY run_id"),
                             [(active.run_id,), (recent.run_id,)])
        finally:
            _poll_lock(connection, "websites", release=True)
        with connection.cursor() as cursor:
            reap(cursor, moment, POLL_LOCK_NAMESPACE)
        self.assertEqual(self.sql("SELECT run_id FROM collector_settlement_spool"), [(recent.run_id,)])

    def test_home_assistant_settlement_rss_ceiling(self):
        spool = self.spool("homeassistant")
        with collecting_records(spool):
            records = record_batch()
            for i in range(10_000):
                records.append(Record("state", f"sensor.{i}", {
                    "entity_id": f"sensor.{i}", "last_updated": NOW.isoformat(),
                    "attributes": {"long_state": f"{i:05}" * 2000},
                }, snapshot=True))
            outcome = Outcome(records)
        samples = []
        with settlement_memory(samples.append, {"key": "homeassistant"}, spool.run_id, spool.selected):
            result = self.settle(self.integration("homeassistant"), NOW, outcome, spool=spool, size=64)
        self.assertEqual(result[0], 10_000)
        start, end = [dict(item.split("=", 1) for item in sample.split()[1:]) for sample in samples]
        ceiling_kib = 64 * 1024
        self.assertLessEqual(int(end["max_rss_kib"]), max(
            int(start["max_rss_kib"]), int(start["rss_kib"]) + ceiling_kib,
        ))
