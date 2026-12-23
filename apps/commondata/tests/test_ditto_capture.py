import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase

from apps.commondata.capture_health import set_capture_mode
from apps.commondata.collector.capture import BURN_IN, SHADOW_CAPTURES
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record
from apps.logs import services as logs
from config.testkit import World


class DittoCaptureTests(TestCase):
    def setUp(self):
        self.world = World()
        self.now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
        self.sql("""
            UPDATE collector_integration SET enabled = true, cadence_seconds = 1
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
