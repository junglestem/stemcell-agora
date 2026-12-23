import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.capture_health import set_capture_mode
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

    def test_unchanged_list_rows_ditto_and_a_partial_sweep_cannot_retire(self):
        for _ in range(BURN_IN + 2):
            self.sweep()
        self.assertEqual(self.tail("customer", "A")[-1], ("ditto", None))
        self.assertEqual(self.tail("customer", "B")[-1], ("ditto", None))
        self.assertEqual(self.current()[("customer", "A")]["DisplayName"], "Ada")
        invoice = self.tail("invoice", "inv-1")
        self.assertGreater(len(invoice), 1)
        self.assertTrue(all(marker == "" and payload for marker, payload in invoice))

        self.customers[0]["DisplayName"] = "Ada Lovelace"
        self.sweep()
        self.assertEqual(self.tail("customer", "A")[-1][0], "")
        self.assertEqual(self.current()[("customer", "A")]["DisplayName"], "Ada Lovelace")
        self.assertEqual(self.tail("customer", "B")[-1][0], "ditto")
        self.assertEqual(self.current()[("customer", "B")]["DisplayName"], "Bea")
        self.assertIn("TotalAmt", self.tail("invoice", "inv-1")[-1][1])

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
