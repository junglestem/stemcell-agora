import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.capture_health import list_capture_health, set_capture_mode
from apps.commondata.collector.capture import BURN_IN, SHADOW_CAPTURES
from apps.commondata.collector.pollers import quickbooks
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record
from apps.commondata.tests.test_collector_pollers import EXCHANGE_RATE_ROW, Transport
from apps.logs import services as logs
from config.testkit import World


class DittoCaptureTests(TestCase):
    def setUp(self):
        self.world = World()
        self.now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        self.sql("""
            UPDATE collector_integration
            SET enabled = true, cadence_seconds = 1, cadence_mode = 'manual'
            WHERE integration_key = 'homeassistant'
        """)

    def sql(self, sql, params=()):
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall() if cursor.description else None

    def poll(self, payloads, *, partial=False, failed=False, keep=None):
        records = [
            Record("state", key, payload, snapshot=key != "event", keep=keep)
            for key, payload in payloads.items()
        ]
        outcome = Outcome(records, partial=partial, failed=failed, error_class="failed" if failed else None,
                          complete_datasets={"state"} if "event" not in payloads else ())
        registry = {"homeassistant": SimpleNamespace(poll=lambda *args, **kwargs: outcome)}
        self.assertTrue(cycle(
            connection, now=self.now, registry=registry, environ={"HOMEASSISTANT_TOKEN": "fixture"},
            completed=lambda: self.now,
        ))
        self.now += timedelta(minutes=6)

    def mode(self):
        return self.sql("""
            SELECT capture_mode, capture_pinned FROM collector_integration WHERE integration_key = 'homeassistant'
        """)[0]

    def pin(self, mode, hold="pinned"):
        with patch("apps.commondata.capture_health.utcnow", return_value=self.now - timedelta(seconds=1)):
            set_capture_mode(actor=self.world.olive, integration_key="homeassistant", mode=mode, hold=hold, reason="Test.")

    def facts(self):
        return self.sql("SELECT source_record, marker, payload::text FROM facts_fact ORDER BY observed_at, id")

    def views(self, view):
        self.sql("SELECT set_config('app.fact_grants', %s, true)",
                 (json.dumps({"operations": {"read": [str(self.world.north.pk)]}}),))
        # Both public view names are fixed by the read contract.
        query = {
            "history": "SELECT source_record, observed_at, payload::text FROM v_shared_facts ORDER BY observed_at, id",
            "current": "SELECT source_record, observed_at, payload::text FROM v_shared_current_facts ORDER BY source_record",
        }
        return [(key, observed, json.loads(payload)) for key, observed, payload in self.sql(query[view])]

    def test_shadow_promotes_after_verified_window_and_event_rows_still_append(self):
        payloads = {"door": {"closed": True}, "event": {"value": 7}}
        for _ in range(SHADOW_CAPTURES):
            self.poll(payloads)
            self.assertEqual(self.mode(), ("shadow", False))
        self.assertTrue(all(marker == "" and payload for _, marker, payload in self.facts()))
        self.poll(payloads)
        self.assertEqual(self.mode(), ("on", False))
        last = self.now
        self.poll(payloads)
        self.assertEqual(self.facts()[-2:], [("door", "ditto", None), ("event", "", '{"value": 7}')])
        self.assertEqual(self.views("history")[-2:], [
            ("door", last, {"closed": True}), ("event", last, {"value": 7}),
        ])
        self.assertEqual(self.views("current"), self.views("history")[-2:])
        self.assertEqual(self.sql("""
            SELECT dedup_active, dittos, volatile_fields FROM collector_capture_stat
            WHERE integration_key = 'homeassistant'
        """), [(True, 1, 0)])
        changes = logs.capture_audit_entries(self.world.olive, self.world.acme)
        self.assertEqual([entry.detail["to"] for entry in changes], ["on", "shadow"])
        application = logs.recent(self.world.olive, self.world.acme, now=self.now)
        self.assertTrue(any(entry.kind == "system" and entry.detail.get("criteria") for entry in application))
        self.sql("SELECT set_config('app.fact_grants', '{}', true)")
        self.assertEqual(self.sql("SELECT count(*) FROM v_shared_facts"), [(0,)])

    def test_shadow_retires_absence_while_still_appending_payloads(self):
        self.pin("shadow")
        first = {"a": {"value": 1}, "b": {"value": 2}}
        for _ in range(BURN_IN + 1):
            self.poll(first)
        self.poll({"b": first["b"]})
        self.assertEqual(self.mode(), ("shadow", True))
        self.assertIn(("a", "tombstone", None), self.facts())
        self.assertEqual([item[0] for item in self.views("current")], ["b"])
        self.assertTrue(all(marker == "" or marker == "tombstone" for _, marker, _ in self.facts()))

    def test_complete_snapshot_retires_absence_and_reappearance_starts_with_full_payload(self):
        self.pin("on")
        first = {"a": {"value": 1}, "b": {"value": 2}}
        for _ in range(BURN_IN + 2):
            self.poll(first)
        for kwargs in ({"partial": True}, {"failed": True}):
            self.poll({"b": first["b"]}, **kwargs)
            self.assertEqual([item[0] for item in self.views("current")], ["a", "b"])
            self.assertFalse(any(marker == "tombstone" for _, marker, _ in self.facts()))
        self.poll({"b": first["b"]})
        self.assertIn(("a", "tombstone", None), self.facts())
        self.assertEqual([item[0] for item in self.views("current")], ["b"])
        self.poll(first)
        self.assertEqual([row for row in self.facts() if row[0] == "a"][-1], ("a", "", '{"value": 1}'))
        self.poll({})
        self.assertEqual(self.views("current"), [])
        self.assertEqual([marker for _, marker, _ in self.facts()[-2:]], ["tombstone", "tombstone"])

    def test_clock_field_is_learned_and_reconstructed_without_losing_exceptions(self):
        self.pin("on")
        expected = []
        for _ in range(BURN_IN + 8):
            value = {"status": "closed", "stamp": self.now.isoformat(timespec="microseconds")}
            expected.append(("door", self.now, value))
            self.poll({"door": value})
        self.assertEqual(self.facts()[-1], ("door", "ditto", None))
        self.assertEqual(self.views("history"), expected)
        self.assertEqual(self.views("current"), expected[-1:])
        self.assertEqual(self.sql("""
            SELECT volatile_fields FROM collector_capture_stat WHERE integration_key = 'homeassistant'
        """), [(1,)])
        self.poll({"door": {"status": "closed", "stamp": "upstream clock stopped"}})
        self.assertEqual(self.views("current")[0][2]["stamp"], "upstream clock stopped")
        self.assertEqual(self.facts()[-1][1], "")

    def test_shape_change_appends_entire_batch_and_demotes_unpinned_mode(self):
        self.pin("on")
        values = {"a": {"value": 1}, "b": {"value": 2}}
        for _ in range(BURN_IN + 2):
            self.poll(values)
        self.pin("on", hold="automatic")
        values["a"]["added"] = True
        self.poll(values)
        self.assertEqual([marker for _, marker, _ in self.facts()[-2:]], ["", ""])
        self.assertEqual(self.mode(), ("shadow", False))
        self.assertEqual(logs.capture_audit_entries(self.world.olive, self.world.acme)[0].detail["reason"],
                         "Record shape changed.")
        self.pin("on")
        values["a"]["added"] = False
        values["b"]["value"] = [2]
        self.poll(values)
        self.assertEqual(self.mode(), ("on", True))

    def test_false_projected_match_preserves_payload_and_demotes(self):
        self.pin("on")
        for _ in range(BURN_IN + 2):
            self.poll({"door": {"value": 1}})
        self.pin("on", hold="automatic")
        # Force a hash collision to exercise the independent full-row comparison.
        with patch("apps.commondata.collector.capture.payload_hash", return_value=self.sql(
            "SELECT payload_hash FROM facts_record_current"
        )[0][0]):
            self.poll({"door": {"value": 2}})
        self.assertEqual(self.mode(), ("shadow", False))
        self.assertEqual(self.views("current")[0][2], {"value": 2})
        self.assertEqual(self.facts()[-1][1], "")

    def test_count_retention_keeps_the_anchor_for_remaining_dittos(self):
        self.pin("on")
        for _ in range(BURN_IN + 5):
            self.poll({"door": {"value": 1}}, keep=2)
        self.assertEqual(self.facts()[-1], ("door", "ditto", None))
        self.poll({"door": {"value": 2}}, keep=2)
        self.assertEqual([payload for _, _, payload in self.views("history")],
                         [{"value": 1}, {"value": 2}])

    def test_mass_append_demotes_after_full_payloads_are_saved(self):
        self.pin("on")
        values = {str(index): {"value": 0} for index in range(10)}
        for _ in range(BURN_IN + 2):
            self.poll(values)
        self.pin("on", hold="automatic")
        for _ in range(BURN_IN + 1):
            self.poll(values)
        values.update({str(index): {"value": 1} for index in range(8)})
        self.poll(values)
        self.assertEqual(self.mode(), ("shadow", False))
        self.assertEqual([marker for _, marker, _ in self.facts()[-10:]], [""] * 10)
        self.assertEqual(logs.capture_audit_entries(self.world.olive, self.world.acme)[0].detail["reason"],
                         "Mass append detected.")

    def test_late_change_is_resolved_in_both_reads(self):
        self.pin("on")
        for _ in range(BURN_IN + 2):
            self.poll({"door": {"value": 0}})
        ditto_time = self.now - timedelta(minutes=6)
        self.assertEqual(self.facts()[-1][1], "ditto")
        late_time = ditto_time - timedelta(minutes=1)
        self.sql("""
            INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
            SELECT id, 'door', %s, 'settled', '{"value": 2}' FROM facts_endpoint WHERE dataset = 'state'
        """, (late_time,))
        self.assertEqual(self.views("history")[-1], ("door", ditto_time, {"value": 2}))
        self.assertEqual(self.views("current"), self.views("history")[-1:])


class QuickBooksDittoTests(TestCase):
    """The deployed list entities go through capture. Transactions stay append-only.

    A budget stop is not an enumeration, even of the pages already read. The poll that
    finishes the sweep can retire, and it still counts ids that arrived on the earlier page.
    """

    def setUp(self):
        self.world = World()
        self.now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        self.sql("""
            UPDATE collector_integration
            SET enabled = true, cadence_seconds = 1, cadence_mode = 'manual',
                settings = %s::jsonb, target_scope = %s::jsonb
            WHERE integration_key = 'quickbooks'
        """, (
            json.dumps({"QBO_REALM_ID": "1234", "QBO_ENVIRONMENT": "sandbox"}),
            json.dumps({"account": ["1234"]}),
        ))
        self.customers = [
            {"Id": "A", "DisplayName": "Ada"},
            {"Id": "B", "DisplayName": "Bea"},
        ]
        with patch("apps.commondata.capture_health.utcnow", return_value=self.now - timedelta(seconds=1)):
            set_capture_mode(
                actor=self.world.olive, integration_key="quickbooks", mode="on", hold="pinned", reason="Test.",
            )

    def sql(self, sql, params=()):
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall() if cursor.description else None

    def handler(self, method, url, kwargs):
        query = (kwargs.get("params") or {}).get("query")
        if query:
            entity = query.split(" FROM ", 1)[1].split(" ", 1)[0]
            start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
            if entity == "OtherName":
                return 400, {"Fault": {"Error": [{
                    "Message": "QueryValidationError", "Detail": "not in this company", "code": "4001",
                }], "type": "ValidationFault"}}, None
            if entity == "ExchangeRate":
                page = [EXCHANGE_RATE_ROW] if start == 1 else []
            elif entity == "Customer":
                page = self.customers[start - 1:start - 1 + quickbooks.PAGE_SIZE]
            elif entity == "Invoice":
                page = [{"Id": "inv-1", "TotalAmt": 5}] if start == 1 else []
            elif entity == "Class":
                page = [{"Id": "class-1", "Name": "Ops"}] if start == 1 else []
            else:
                page = [{"Id": entity}] if start == 1 else []
            return 200, {"QueryResponse": {entity: page, "startPosition": start}}, None
        if url.endswith("/companyinfo/1234"):
            return 200, {"CompanyInfo": {"Id": "info-1", "CompanyName": "Fixture"}}, None
        if url.endswith("/preferences"):
            return 200, {"Preferences": {"Id": "pref-1"}}, None
        raise AssertionError(url)

    def sweep(self):
        with patch.object(quickbooks, "access_pair", return_value={
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
        }):
            self.assertTrue(cycle(
                connection, now=self.now, registry={"quickbooks": quickbooks},
                environ={"QBO_CLIENT_ID": "fixture-client", "QBO_CLIENT_SECRET": "fixture-secret"},
                transport=Transport(self.handler), sleep=lambda _seconds: None, completed=lambda: self.now,
            ))
        self.now += timedelta(minutes=6)

    def tail(self, dataset, source):
        return self.sql("""
            SELECT fact.marker, fact.payload::text
            FROM facts_fact fact JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE endpoint.integration_key = 'quickbooks' AND endpoint.dataset = %s AND fact.source_record = %s
            ORDER BY fact.observed_at, fact.id
        """, (dataset, source))

    def observed(self, dataset, source):
        return self.sql("""
            SELECT fact.observed_at
            FROM facts_fact fact JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE endpoint.integration_key = 'quickbooks' AND endpoint.dataset = %s AND fact.source_record = %s
            ORDER BY fact.observed_at DESC, fact.id DESC LIMIT 1
        """, (dataset, source))[0][0]

    def current(self):
        self.sql(
            "SELECT set_config('app.fact_grants', %s, true)",
            (json.dumps({"finance": {"read": [str(self.world.north.pk)]}}),),
        )
        return {
            (dataset, source): json.loads(payload)
            for dataset, source, payload in self.sql("""
                SELECT dataset, source_record, payload::text FROM v_shared_current_facts
            """)
        }

    def test_unchanged_rows_ditto_and_a_partial_sweep_cannot_retire(self):
        for _ in range(BURN_IN + 2):
            self.sweep()
        self.assertEqual(self.tail("customer", "A")[-1], ("ditto", None))
        self.assertEqual(self.tail("customer", "B")[-1], ("ditto", None))
        self.assertEqual(self.current()[("customer", "A")]["DisplayName"], "Ada")
        invoice = self.tail("invoice", "inv-1")
        self.assertGreater(len(invoice), 1)
        self.assertEqual(invoice[-1], ("ditto", None))

        self.customers[0]["DisplayName"] = "Ada Lovelace"
        self.sweep()
        self.assertEqual(self.tail("customer", "A")[-1][0], "")
        self.assertEqual(self.current()[("customer", "A")]["DisplayName"], "Ada Lovelace")
        self.assertEqual(self.tail("customer", "B")[-1][0], "ditto")
        self.assertEqual(self.current()[("customer", "B")]["DisplayName"], "Bea")
        self.assertIn("TotalAmt", self.current()[("invoice", "inv-1")])

        opened_at = self.now
        with patch.object(quickbooks, "PAGE_SIZE", 1), patch.object(quickbooks, "REQUEST_BUDGET", 3):
            self.sweep()
        self.assertEqual(self.observed("customer", "A"), opened_at)
        self.assertNotIn("tombstone", {marker for marker, _payload in self.tail("customer", "B")})
        self.assertEqual(self.current()[("customer", "B")]["DisplayName"], "Bea")
        self.assertEqual(self.current()[("class", "class-1")]["Name"], "Ops")
        stored = self.sql("SELECT cursor FROM collector_state WHERE integration_key = 'quickbooks'")[0][0]
        if isinstance(stored, str):
            stored = json.loads(stored)
        self.assertEqual(stored["open"], ["A"])
        self.assertNotIn("customer", stored["sweep"])

        self.customers[:] = [self.customers[0]]
        finished_at = self.now
        self.sweep()
        self.assertEqual(self.observed("customer", "A"), opened_at)
        self.assertEqual(self.current()[("customer", "A")]["DisplayName"], "Ada Lovelace")
        self.assertNotIn(("customer", "B"), self.current())
        self.assertEqual(self.tail("customer", "B")[-1][0], "tombstone")
        self.assertEqual(self.observed("customer", "B"), finished_at)
        self.assertEqual(self.current()[("class", "class-1")]["Name"], "Ops")
        self.assertTrue(all(marker != "tombstone" for marker, _payload in self.tail("invoice", "inv-1")))


class QuickBooksShapeTests(TestCase):
    """Unsupported entities are shape, and a large unchanged set is not staged again.

    The second sweep still requests every entity. A type that was shape and then
    returns rows is staged on that sweep. Rows past the elision threshold stay
    in the store already written; one changed row still arrives.
    """

    RATE_COUNT = 1200

    def setUp(self):
        self.world = World()
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        self.sql("""
            UPDATE collector_integration
            SET enabled = true, cadence_seconds = 300, cadence_mode = 'manual',
                settings = %s::jsonb, target_scope = %s::jsonb
            WHERE integration_key = 'quickbooks'
        """, (
            json.dumps({"QBO_REALM_ID": "1234", "QBO_ENVIRONMENT": "sandbox"}),
            json.dumps({"account": ["1234"]}),
        ))
        # One day inside the newest window. A full page of that day is what
        # pages forward; every wider page splits instead of raising the offset.
        self.rate_day = self.now.astimezone(timezone.utc).date().isoformat()
        self.rates = [
            {
                "SourceCurrencyCode": f"C{index:04d}", "TargetCurrencyCode": "EUR",
                "Rate": 1, "AsOfDate": self.rate_day,
            }
            for index in range(self.RATE_COUNT)
        ]
        self.othername = None
        self.requested = []
        self.spans = []
        self.rate_starts = []
        self.durations = []

    def sql(self, sql, params=()):
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall() if cursor.description else None

    def handler(self, method, url, kwargs):
        query = (kwargs.get("params") or {}).get("query")
        if query:
            entity = query.split(" FROM ", 1)[1].split(" ", 1)[0]
            self.requested.append(entity)
            start = int(query.split("STARTPOSITION ", 1)[1].split(" ", 1)[0])
            if entity == "OtherName":
                if self.othername is None:
                    return 400, {"Fault": {"Error": [{
                        "Message": "Invalid query",
                        "Detail": "QueryValidationError: Metadata not found for Entity: OtherName",
                        "code": "4001",
                    }], "type": "ValidationFault"}}, None
                page = [self.othername] if start == 1 else []
                return 200, {"QueryResponse": {"OtherName": page, "startPosition": start}}, None
            if entity == "ExchangeRate":
                begin = query.split("AsOfDate >= '", 1)[1].split("'", 1)[0]
                end = query.split("AsOfDate < '", 1)[1].split("'", 1)[0]
                self.assertLess(start, quickbooks.RATE_OFFSET_CAP)
                self.rate_starts.append(start)
                matched = [row for row in self.rates if begin <= row["AsOfDate"] < end]
                page = matched[start - 1:start - 1 + quickbooks.PAGE_SIZE]
                return 200, {"QueryResponse": {"ExchangeRate": page, "startPosition": start}}, None
            page = [{"Id": entity}] if start == 1 else []
            return 200, {"QueryResponse": {entity: page, "startPosition": start}}, None
        if url.endswith("/companyinfo/1234"):
            self.requested.append("CompanyInfo")
            return 200, {"CompanyInfo": {"Id": "info-1", "CompanyName": "Fixture"}}, None
        if url.endswith("/preferences"):
            self.requested.append("Preferences")
            return 200, {"Preferences": {"Id": "pref-1"}}, None
        raise AssertionError(url)

    def sweep(self):
        started = time.perf_counter()
        before = len(self.requested)
        with patch.object(quickbooks, "access_pair", return_value={
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
        }):
            self.assertTrue(cycle(
                connection, now=self.now, registry={"quickbooks": quickbooks},
                environ={"QBO_CLIENT_ID": "fixture-client", "QBO_CLIENT_SECRET": "fixture-secret"},
                transport=Transport(self.handler), sleep=lambda _seconds: None, completed=lambda: self.now,
            ))
        self.spans.append(self.requested[before:])
        self.durations.append(time.perf_counter() - started)

    def assert_catalog(self, sweep_index):
        """One pass over the catalog. ExchangeRate is a window walk, not one offset."""
        got = self.spans[sweep_index]
        body = [name for name in got if name != "ExchangeRate"]
        expected = [name for name in quickbooks.SCHEMA_ENTITIES if name != "ExchangeRate"]
        self.assertEqual(body, expected)
        self.assertGreaterEqual(got.count("ExchangeRate"), 2)

    def counts(self):
        return dict(self.sql("""
            SELECT endpoint.dataset, count(*)
            FROM facts_fact fact
            JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE endpoint.integration_key = 'quickbooks'
              AND endpoint.dataset IN ('exchangerate', 'othername', '_empty.othername')
            GROUP BY endpoint.dataset
        """))

    def staged_runs(self):
        return [
            count for count, in self.sql("""
                SELECT staged_observations FROM collector_run
                WHERE integration_key = 'quickbooks' ORDER BY started_at, id
            """)
        ]

    def verification(self, dataset):
        """The timestamp Ask uses: max staged_at on the current facts view.

        That column is ``COALESCE(facts_record_current.last_staged_at, facts_fact.staged_at)``.
        Reading ``facts_fact`` directly is the proxy that stays fresh when the pointer does not.
        """
        self.sql(
            "SELECT set_config('app.fact_grants', %s, true)",
            (json.dumps({"finance": {"read": [str(self.world.north.pk)]}}),),
        )
        return self.sql("""
            SELECT count(*), min(staged_at), max(staged_at), max(observed_at)
            FROM v_shared_current_facts
            WHERE integration_key = 'quickbooks' AND dataset = %s
        """, (dataset,))[0]

    def test_shape_recovers_and_a_repeat_sweep_keeps_the_large_set(self):
        catalog = len(quickbooks.SCHEMA_ENTITIES)
        self.sweep()
        self.assert_catalog(0)
        mode, recorded, reason = self.sql("""
            SELECT capture_mode, capture_set_at IS NOT NULL, capture_reason
            FROM collector_integration WHERE integration_key = 'quickbooks'
        """)[0]
        self.assertEqual(mode, "shadow")
        self.assertTrue(recorded)
        self.assertIn("shadow", reason.lower())
        self.assertEqual(self.counts(), {"exchangerate": self.RATE_COUNT, "_empty.othername": 1})
        self.assertEqual(self.staged_runs(), [catalog - 2 + self.RATE_COUNT])
        opened = self.now

        self.now += timedelta(seconds=301)
        self.othername = {"Id": "on-1", "DisplayName": "Pat"}
        self.sweep()
        second = self.now
        self.assert_catalog(1)
        self.assertEqual(self.counts(), {
            "exchangerate": self.RATE_COUNT, "othername": 1, "_empty.othername": 1,
        })
        stored_name = self.sql("""
            SELECT fact.payload->>'DisplayName'
            FROM facts_fact fact
            JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE endpoint.integration_key = 'quickbooks' AND endpoint.dataset = 'othername'
        """)
        self.assertEqual(stored_name, [("Pat",)])
        rows, oldest, newest, observed = self.verification("exchangerate")
        # The keeper polls on the due mark, which can be a second before the ask.
        self.assertEqual(rows, self.RATE_COUNT)
        self.assertGreaterEqual(oldest, second - timedelta(seconds=2))
        self.assertLessEqual(newest, second)
        self.assertLessEqual(observed, opened)
        failures, success = self.sql("""
            SELECT consecutive_failures, last_success_at
            FROM collector_state WHERE integration_key = 'quickbooks'
        """)[0]
        self.assertEqual(failures, 0)
        self.assertGreaterEqual(success, second - timedelta(seconds=2))
        self.assertLessEqual(success, second)
        self.assertEqual(self.staged_runs(), [catalog - 2 + self.RATE_COUNT, catalog - 1])
        with patch("apps.commondata.capture_health.utcnow", return_value=second):
            row = next(item for item in list_capture_health() if item["key"] == "quickbooks")
        self.assertEqual(row["dataset_issues"], [])
        self.assertEqual(row["badges"][0]["value"], "Connected")
        self.assertNotIn("No switch recorded yet", row["provenance"])

        self.rates[0]["Rate"] = 2
        self.now += timedelta(seconds=301)
        self.sweep()
        self.assertEqual(self.counts()["exchangerate"], self.RATE_COUNT + 1)
        self.assertEqual(self.staged_runs(), [catalog - 2 + self.RATE_COUNT, catalog - 1, catalog])
        changed = self.sql("""
            SELECT count(*) FROM facts_fact fact
            JOIN facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
            WHERE endpoint.integration_key = 'quickbooks' AND endpoint.dataset = 'exchangerate'
              AND fact.payload->>'Rate' = '2'
        """)
        self.assertEqual(changed, [(1,)])
        self.assertEqual(len(self.durations), 3)
        self.assertLess(max(self.durations), 30, self.durations)
        self.assertTrue(self.rate_starts)
        self.assertTrue(any(start > 1 for start in self.rate_starts))
        self.assertTrue(all(start < quickbooks.RATE_OFFSET_CAP for start in self.rate_starts))
