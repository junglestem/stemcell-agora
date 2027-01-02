"""Capture controls and staged Health & Events statistics."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase

from apps.commondata.capture_health import (
    capture_totals,
    list_capture_health,
    note_staged_read,
    _compression as ratio_from_counts,
    refresh_capture_stats,
    upstream_empty_sources,
)
from apps.commondata.collector.compression import record_live_schedule
from apps.commondata.collector.dispatch import DISPATCH_INTERVAL, ElapsedClock, dispatch_due
from apps.commondata.collector.health import reconcile_integration_health
from apps.commondata.collector.heartbeat import snap_down
from apps.commondata.collector.pollers import github, homeassistant, meta, quickbooks, square, unifi_home
from apps.commondata.collector import schedule as collector_schedule
from apps.commondata.collector.schedule import cycle, rebase_ordinary_deadlines
from apps.commondata.collector.stage import Outcome, Record, stage_records
from apps.core.services import utcnow
from apps.notifications.services import sync_integration_status
from config.testkit import World, github_fixture_dates


class UpstreamEmptyTests(TestCase):
    def test_recent_ga4_header_only_pages_clear_when_a_report_has_rows(self):
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        now = utcnow()
        integration = {
            "key": "analytics", "org_node_id": world.acme_root.pk,
            "rbac_domain": "sales_marketing", "public": False,
        }

        def page(kind, response):
            return Record("report_page", kind, {"report": kind, "response": response}, snapshot=True)

        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'analytics'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, last_success_at, consecutive_failures)
                VALUES ('analytics', %s, %s, 0)
            """, (now, now))
            self.assertEqual(upstream_empty_sources(["analytics"], now=now), set())

            def badge():
                row = next(row for row in list_capture_health(include_dataset_coverage=False)
                           if row["key"] == "analytics")
                return row["badges"][0]["value"]

            self.assertEqual(badge(), "Broken")

            headers = {"dimensionHeaders": [{"name": "date"}]}
            total = page("metric_total", {"rows": [{"metricValues": [{"value": "0"}]}]})
            stage_records(cursor, integration, [page("daily_traffic", headers), total], now)

            self.assertEqual(badge(), "No data yet upstream")
            self.assertEqual(upstream_empty_sources(["analytics"], now=now + timedelta(days=1)), set())
            cursor.execute("UPDATE collector_state SET consecutive_failures = 1 WHERE integration_key = 'analytics'")
            self.assertEqual(badge(), "Broken")
            cursor.execute("UPDATE collector_state SET consecutive_failures = 0 WHERE integration_key = 'analytics'")

            for offset, value, expected in ((1, "1", "Connected"), (2, "0", "No data yet upstream")):
                stage_records(cursor, integration, [
                    page("metric_total", {"rows": [{"metricValues": [{"value": value}]}]}),
                ], now + timedelta(seconds=offset))
                self.assertEqual(badge(), expected)

            rows = [{"dimensionValues": [{"value": "20270101"}]}]
            stage_records(cursor, integration, [page("daily_traffic", {**headers, "rows": rows})],
                          now + timedelta(seconds=3))
            self.assertEqual(badge(), "Connected")

            stage_records(cursor, integration, [
                page("daily_traffic", headers),
                Record("top_page", "home", {"dimensions": {"pagePath": "/"}}, snapshot=True),
            ], now + timedelta(seconds=4))
            self.assertEqual(badge(), "Connected")


class CaptureDispatchTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)

    def test_event_records_always_append(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")

        def poll(*args, **kwargs):
            return Outcome([Record("repository", "repo", {"same": True, "updated_at": "2026-12-15T00:00:00Z"}, scope={"account": "junglestem"})])
        for offset in (0, 300):
            when = self.now + timedelta(seconds=offset)
            cycle(connection, now=when, registry={"github": SimpleNamespace(poll=poll)}, environ={"GITHUB_TOKEN": "token"})
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT marker FROM facts_fact JOIN facts_endpoint ON endpoint_id = facts_endpoint.id
                WHERE dataset = 'repository' ORDER BY observed_at
            """)
            self.assertEqual(cursor.fetchall(), [("",), ("",)])

    def test_snapshot_counts_without_any_ditto_measurements(self):
        note_staged_read("not_an_integration", 4)
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            self.assertEqual(cursor.fetchone()[0], 1)
        note_staged_read("github", 12, datetime(2026, 12, 20, 12, 5, tzinfo=timezone.utc))
        before = _github()
        self.assertEqual(before["figures"][5]["value"], "12 ms")
        self.assertEqual(before["figures"][0]["value"], "Not staged")
        self.assertEqual(before["figures"][6]["value"], "Not measured")
        refresh_capture_stats(connection, utcnow())
        github = _github()
        self.assertEqual(github["figures"][0]["value"], "0")
        self.assertEqual(github["figures"][5]["value"], "12 ms")
        self.assertIsNone(github["dittos_n"])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT dittos, volatile_fields, read_latency_ms
                FROM collector_capture_stat WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), (None, None, 12))


def _github():
    return next(row for row in list_capture_health() if row["key"] == "github")


def _figure(row, slug):
    return next(item for item in row["figures"] if item["slug"] == slug)


def _badge(slug, label, value, tone):
    return {"slug": slug, "label": label, "value": value, "tone": tone}


def _latest_staged(key):
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT staged_observations FROM collector_run
            WHERE integration_key = %s AND outcome = 'settled'
            ORDER BY finished_at DESC NULLS LAST, id DESC
            LIMIT 1
        """, [key])
        return cursor.fetchone()[0]


class CaptureSignalTests(TestCase):
    """Staging figures after a snapshot refresh, plus live collector state."""

    def setUp(self):
        self.now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)

    def _enable(self, key):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                "UPDATE collector_integration SET enabled = true, cadence_seconds = 60, cadence_mode = 'manual' WHERE integration_key = %s",
                [key],
            )

    def test_settled_cycles_that_stage_nothing_read_as_unhealthy(self):
        def poll(credentials, settings, **kwargs):
            return Outcome([])

        self._enable("quickbooks")
        registry = {"quickbooks": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        cycle(connection, now=self.now + timedelta(minutes=2), environ={}, registry=registry)
        refresh_capture_stats(connection, self.now + timedelta(minutes=2))
        row = next(item for item in list_capture_health() if item["key"] == "quickbooks")
        staging = _figure(row, "staging")
        self.assertEqual(staging["value"], "Settled, staging nothing")
        self.assertTrue(staging["warn"])
        self.assertEqual(row["captures_n"], 2)
        self.assertEqual(row["records_n"], 0)
        self.assertEqual(_figure(row, "failures")["value"], "0")

    def test_a_later_empty_cycle_is_staging_nothing_after_real_records(self):
        written = {"on": True}

        def poll(credentials, settings, **kwargs):
            if written["on"]:
                return Outcome([Record("row", "one", {"ok": True}, scope={"account": "junglestem"})])
            return Outcome([])

        self._enable("github")
        registry = {"github": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        refresh_capture_stats(connection, self.now)
        self.assertEqual(_figure(_github(), "staging")["value"], "Settled and staging")
        written["on"] = False
        # The 60s pin is due on its deadline. The poll keeps that phase, so the
        # following deadline is one minute later and a half-minute tick is idle.
        cycle(connection, now=self.now + timedelta(minutes=1), environ={}, registry=registry)
        refresh_capture_stats(connection, self.now + timedelta(minutes=1))
        staging = _figure(_github(), "staging")
        self.assertEqual(staging["value"], "Settled, staging nothing")
        self.assertTrue(staging["warn"])
        self.assertEqual(_github()["records_n"], 1)
        self.assertFalse(cycle(
            connection, now=self.now + timedelta(minutes=1, seconds=30), environ={}, registry=registry,
        ))
        held = _figure(_github(), "staging")
        self.assertEqual(held["value"], "Settled, staging nothing")
        self.assertTrue(held["warn"])
        self.assertEqual(_github()["captures_n"], 2)
        self.assertEqual(_github()["records_n"], 1)

    def test_a_failed_poll_that_appends_history_keeps_the_empty_settled_result(self):
        """Websites and GitHub still stage rows when the run fails.

        That history is not a new settled cycle. The empty settled run stays
        "staging nothing", including on the collector total.
        """
        phase = {"failed": False}

        def poll(credentials, settings, **kwargs):
            if not phase["failed"]:
                return Outcome([])
            return Outcome(
                [Record("row", "one", state="failed", error_class="HTTP_500", scope={"account": "junglestem"})],
                failed=True, error_class="HTTP_500",
            )

        self._enable("github")
        registry = {"github": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        refresh_capture_stats(connection, self.now)
        self.assertEqual(_figure(_github(), "staging")["value"], "Settled, staging nothing")
        self.assertEqual(_github()["history_n"], 0)
        phase["failed"] = True
        cycle(connection, now=self.now + timedelta(minutes=1), environ={}, registry=registry)
        refresh_capture_stats(connection, self.now + timedelta(minutes=1))
        row = _github()
        staging = _figure(row, "staging")
        self.assertEqual(staging["value"], "Settled, staging nothing")
        self.assertTrue(staging["warn"])
        self.assertEqual(row["captures_n"], 1)
        self.assertEqual(row["history_n"], 1)
        self.assertEqual(row["records_n"], 0)
        self.assertEqual(_latest_staged("github"), 0)
        self.assertFalse(cycle(
            connection, now=self.now + timedelta(minutes=1, seconds=30), environ={}, registry=registry,
        ))
        held = _github()
        self.assertEqual(_figure(held, "staging")["value"], "Settled, staging nothing")
        self.assertEqual(held["history_n"], 1)
        self.assertEqual(held["captures_n"], 1)
        total = _figure({"figures": capture_totals(list_capture_health())["figures"]}, "staging")
        self.assertEqual(total["value"], "1")
        self.assertTrue(total["warn"])

    def test_a_settled_append_and_prune_that_holds_history_size_still_stages(self):
        """Websites retention deletes an expired row as it appends a new one.

        The history count can stay put. The run still inserted a data observation,
        so the label stays "Settled and staging".
        """
        calls = {"n": 0}

        def poll(credentials, settings, **kwargs):
            calls["n"] += 1
            now = kwargs["now"]
            scope = {"account": "junglestem"}
            if calls["n"] == 1:
                return Outcome([
                    Record("row", "one", {"ok": True}, observed_at=now - timedelta(days=31), scope=scope),
                    Record("row", "one", {"ok": True}, scope=scope),
                ])
            return Outcome([
                Record("row", "one", {"ok": True}, scope=scope, prune_before=now - timedelta(days=30)),
            ])

        self._enable("github")
        registry = {"github": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        refresh_capture_stats(connection, self.now)
        before = _github()
        self.assertEqual(_figure(before, "staging")["value"], "Settled and staging")
        self.assertEqual(before["history_n"], 2)
        self.assertEqual(before["records_n"], 1)
        self.assertEqual(_latest_staged("github"), 2)
        cycle(connection, now=self.now + timedelta(minutes=2), environ={}, registry=registry)
        refresh_capture_stats(connection, self.now + timedelta(minutes=2))
        after = _github()
        self.assertEqual(_figure(after, "staging")["value"], "Settled and staging")
        self.assertFalse(_figure(after, "staging")["warn"])
        self.assertEqual(after["captures_n"], 2)
        self.assertEqual(after["history_n"], before["history_n"])
        self.assertEqual(after["records_n"], before["records_n"])
        self.assertEqual(_latest_staged("github"), 1)

    def test_attempt_history_does_not_read_as_staging_and_holds_across_a_tick(self):
        """Audited QuickBooks: historical ``_attempt`` rows and zero data records.

        The first snapshot must say staging nothing. A later tick that settles
        nothing new must keep that reading, including on the collector total.
        """
        def boom(credentials, settings, **kwargs):
            raise AssertionError("quickbooks was not due")

        self._enable("quickbooks")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT org_node_id::text, rbac_domain, public, target_scope
                FROM collector_integration WHERE integration_key = 'quickbooks'
            """)
            org_node_id, domain, public, target_scope = cursor.fetchone()
            stage_records(cursor, {
                "key": "quickbooks",
                "org_node_id": org_node_id,
                "rbac_domain": domain,
                "public": bool(public),
                "target_scope": target_scope or {},
                "secrets": [],
            }, [Record("_attempt", "poll", state="failed", error_class="target_scope")], self.now)
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('quickbooks', %s, %s, 'settled')
            """, [self.now, self.now])
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, consecutive_failures)
                VALUES ('quickbooks', %s, 0)
            """, [self.now + timedelta(hours=1)])
            cursor.execute("""
                SELECT count(*) FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = 'quickbooks' AND endpoint.dataset = '_attempt'
            """)
            self.assertEqual(cursor.fetchone()[0], 1)
        refresh_capture_stats(connection, self.now)
        row = next(item for item in list_capture_health() if item["key"] == "quickbooks")
        staging = _figure(row, "staging")
        self.assertEqual(staging["value"], "Settled, staging nothing")
        self.assertTrue(staging["warn"])
        self.assertEqual(row["records_n"], 0)
        self.assertEqual(row["history_n"], 0)
        self.assertEqual(row["captures_n"], 1)
        self.assertEqual(_figure({"figures": capture_totals(list_capture_health())["figures"]}, "staging")["value"], "1")

        self.assertFalse(cycle(
            connection, now=self.now + timedelta(minutes=1), environ={},
            registry={"quickbooks": SimpleNamespace(poll=boom)},
        ))
        held = next(item for item in list_capture_health() if item["key"] == "quickbooks")
        held_staging = _figure(held, "staging")
        self.assertEqual(held_staging["value"], "Settled, staging nothing")
        self.assertTrue(held_staging["warn"])
        self.assertEqual(held["captures_n"], 1)
        self.assertEqual(held["records_n"], 0)
        self.assertEqual(held["history_n"], 0)
        total = _figure({"figures": capture_totals(list_capture_health())["figures"]}, "staging")
        self.assertEqual(total["value"], "1")
        self.assertTrue(total["warn"])

    def test_failure_count_and_last_success_come_from_collector_state(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'godaddy')")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures, last_error_class)
                VALUES ('godaddy', 797, 'HTTP_429')
            """)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures, last_success_at)
                VALUES ('github', 0, %s)
            """, [self.now])
        godaddy = next(item for item in list_capture_health() if item["key"] == "godaddy")
        github = _github()
        self.assertEqual(_figure(godaddy, "failures")["value"], "797 · HTTP_429")
        self.assertTrue(_figure(godaddy, "failures")["warn"])
        self.assertEqual(_figure(godaddy, "success")["value"], "None")
        self.assertEqual(_figure(godaddy, "ratelimit")["value"], "Not reported")
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_state SET rate_limit = %s::jsonb WHERE integration_key = 'godaddy'",
                ['{"limit": 600, "remaining": 0, "reset_seconds": 1399}'],
            )
        godaddy = next(item for item in list_capture_health() if item["key"] == "godaddy")
        reported = _figure(godaddy, "ratelimit")
        self.assertEqual(reported["value"], "600 limit · 0 left · resets in 1,399s")
        self.assertTrue(reported["warn"])
        self.assertEqual(_figure(github, "failures")["value"], "0")
        self.assertEqual(_figure(github, "success")["when"], self.now)
        self.assertEqual(godaddy["badges"][0], _badge("api", "API", "Broken", "negative"))
        self.assertEqual(github["badges"][0], _badge("api", "API", "Broken", "negative"))
        totals = capture_totals(list_capture_health())
        self.assertEqual(_figure({"figures": totals["figures"]}, "failures")["value"], "797 · HTTP_429")
        self.assertEqual(_figure({"figures": totals["figures"]}, "success")["lead"], "GitHub")

    def test_beat_badge_names_the_cadence_source(self):
        """A throttle streak or a paced continuation does not replace the cadence."""
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'godaddy'")
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('godaddy', %s)",
                (self.now + timedelta(seconds=900),),
            )
        for streak, reset in ((1, False), (0, True), (0, False)):
            with self.subTest(streak=streak, reset=reset), connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_state SET throttle_streak = %s, paced_continuation = %s
                    WHERE integration_key = 'godaddy'
                """, (streak, reset))
                with patch("apps.commondata.capture_health.utcnow", return_value=self.now):
                    row = next(item for item in list_capture_health() if item["key"] == "godaddy")
                self.assertIn(_badge("beat", "Beat", "300s (auto)", "info"), row["badges"])
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 900
                WHERE integration_key = 'godaddy'
            """)
        with patch("apps.commondata.capture_health.utcnow", return_value=self.now):
            row = next(item for item in list_capture_health() if item["key"] == "godaddy")
        self.assertIn(_badge("beat", "Beat", "900s (manual)", "warning"), row["badges"])

    def test_badges_present_api_and_the_live_ratio(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'godaddy')")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures)
                VALUES ('github', 0), ('godaddy', 4)
            """)
            cursor.execute("""
                INSERT INTO collector_capture_stat
                    (integration_key, measured_at, captures, changes, records, history_rows,
                     dittos, full_writes, stored_dittos)
                VALUES
                    ('github', %s, 1, 4, 4, 8, 9, 4, 4),
                    ('quickbooks', %s, 1, 2, 2, 3, NULL, 2, 0),
                    ('godaddy', %s, 1, 0, 0, 4, NULL, 0, 0)
            """, [self.now, self.now, self.now])
        github = next(item for item in list_capture_health() if item["key"] == "github")
        quickbooks = next(item for item in list_capture_health() if item["key"] == "quickbooks")
        godaddy = next(item for item in list_capture_health() if item["key"] == "godaddy")
        square = next(item for item in list_capture_health() if item["key"] == "square")
        beat = _badge("beat", "Beat", "300s (auto)", "info")
        self.assertEqual(github["badges"], [
            _badge("api", "API", "—", "neutral"),
            _badge("ratio", "Compression", "2:1", "info"),
            beat,
        ])
        self.assertEqual(quickbooks["badges"], [
            _badge("ratio", "Compression", "1:1", "info"),
            beat,
        ])
        self.assertEqual(godaddy["badges"], [
            _badge("api", "API", "Broken", "negative"),
            _badge("ratio", "Compression", "—", "neutral"),
            beat,
        ])
        self.assertEqual(square["badges"], [
            _badge("ratio", "Compression", "Not staged", "neutral"),
            beat,
        ])
        self.assertEqual([item["slug"] for item in github["figures"]], [
            "captures", "changes", "records", "history", "ratio", "latency",
            "dittos", "volatile", "staging", "failures", "success", "partial_retry", "ratelimit",
        ])
        self.assertEqual(_figure(github, "ratelimit")["value"], "Not reported")
        self.assertEqual(_figure(github, "dittos")["value"], "9")
        self.assertEqual(_figure(github, "ratio")["value"], "2:1")
        self.assertEqual(_figure(github, "ratio")["label"], "Compression")
        self.assertEqual(github["figures"][5]["slug"], "latency")
        totals = capture_totals(list_capture_health())
        self.assertNotIn("badges", totals)
        self.assertEqual(_figure({"figures": totals["figures"]}, "ratio")["label"], "Compression")
        self.assertEqual(_figure({"figures": totals["figures"]}, "ratio")["value"], "1.7:1")

    def _wake(self, moment):
        dispatch_due(
            connection, now=moment, environ={},
            wall=ElapsedClock(moment, source=lambda: 0.0), pause=lambda seconds: None,
            registry={},
        )

    def _arm(self, key, *, cadence, mode, due, last, anchor, streak=0):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_seconds = %s, cadence_mode = %s, aligned_beat_seconds = 300
                WHERE integration_key = %s
            """, [cadence, mode, key])
            cursor.execute("""
                INSERT INTO collector_state
                    (integration_key, due_at, last_fire_mark, cadence_anchor, throttle_streak)
                VALUES (%s, %s, %s, %s, %s)
            """, [key, due, last, anchor, streak])

    def _stage_current(self, key, source, when, prune_before=None, dataset="state", payload=None, *, failed=False):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT org_node_id::text, rbac_domain, public, target_scope
                FROM collector_integration WHERE integration_key = %s
            """, [key])
            org_node_id, domain, public, target_scope = cursor.fetchone()
            if isinstance(target_scope, str):
                target_scope = json.loads(target_scope)
            stage_records(cursor, {
                "key": key,
                "org_node_id": org_node_id,
                "rbac_domain": domain,
                "public": bool(public),
                "target_scope": target_scope or {},
            }, [Record(
                dataset, source, None if failed else (payload if payload is not None else {"closed": True}),
                snapshot=not failed, prune_before=prune_before,
                state="failed" if failed else "settled",
                error_class="TimeoutError" if failed else None,
            )], when)

    def _skipped(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT skipped_full_writes, compression_accounted
                FROM collector_state WHERE integration_key = %s
            """, [key])
            return cursor.fetchone()

    def _compression(self, key):
        item = next(row for row in list_capture_health() if row["key"] == key)
        badge = next(part for part in item["badges"] if part["slug"] == "ratio")
        figure = _figure(item, "ratio")
        self.assertEqual(badge["value"], figure["value"])
        self.assertEqual(figure["label"], "Compression")
        return badge["value"]

    def _window(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT full_writes, stored_dittos, skipped_full_writes
                FROM collector_capture_stat WHERE integration_key = %s
            """, [key])
            return cursor.fetchone()

    def test_skipped_beats_survive_a_cadence_change(self):
        """Today's cadence does not rewrite beats that already closed."""
        start = self.now
        self._stage_current("proxmox", "a", start)
        self._stage_current("proxmox", "b", start)
        self._arm(
            "proxmox", cadence=300, mode="auto", due=start + timedelta(seconds=300),
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        self.assertEqual(self._skipped("proxmox"), (0, start))
        self._wake(start + timedelta(seconds=360))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("proxmox")[0], 0)

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 300, cadence_mode = 'manual'
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("""
                UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'
            """, [start + timedelta(seconds=1800)])
            # After the wake at 660s, and before the 900s boundary's window ends.
            record_live_schedule(cursor, ["proxmox"], start + timedelta(seconds=800))
        self._wake(start + timedelta(seconds=960))
        self.assertEqual(self._skipped("proxmox")[0], 2)
        self._stage_current("proxmox", "c", start + timedelta(seconds=1000))
        self._wake(start + timedelta(seconds=1260))
        self.assertEqual(self._skipped("proxmox")[0], 5)

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 300, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("""
                UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'
            """, [start + timedelta(seconds=1500)])
            # After the 1200s boundary has been counted, and before the 1500s window ends.
            record_live_schedule(cursor, ["proxmox"], start + timedelta(seconds=1400))
        self._wake(start + timedelta(seconds=1560))
        self._wake(start + timedelta(seconds=1860))
        self.assertEqual(self._skipped("proxmox")[0], 5)
        refresh_capture_stats(connection, start + timedelta(seconds=1860))
        self.assertEqual(self._compression("proxmox"), "2.7:1")

    def test_a_schedule_change_after_the_boundary_keeps_the_governing_decision(self):
        """A rebase after the tolerance window does not turn a missed one-times poll into a skip.

        The open boundary is recorded at 1× with its deadline on that boundary.
        The cadence and deadline then move, before accounting runs. That closed
        beat stays a miss. The following beat uses the rebased schedule.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        self._stage_current("proxmox", "a", start)
        self._stage_current("proxmox", "b", start)
        self._arm(
            "proxmox", cadence=300, mode="auto", due=boundary,
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        self.assertEqual(self._skipped("proxmox"), (0, start))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT cadence_seconds, due_at
                FROM collector_schedule_revision
                WHERE integration_key = 'proxmox' AND effective_at <= %s
                ORDER BY effective_at DESC, id DESC
                LIMIT 1
            """, [boundary + timedelta(seconds=5)])
            self.assertEqual(cursor.fetchone(), (300, boundary))

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 300, cadence_mode = 'manual'
                WHERE integration_key = 'proxmox'
            """)
            rebase_ordinary_deadlines(cursor, only_key="proxmox", moment=start + timedelta(seconds=310))
            cursor.execute("""
                SELECT i.cadence_seconds, s.due_at
                FROM collector_integration i
                JOIN collector_state s ON s.integration_key = i.integration_key
                WHERE i.integration_key = 'proxmox'
            """)
            cadence, due = cursor.fetchone()
            cursor.execute("""
                SELECT effective_at FROM collector_schedule_revision
                WHERE integration_key = 'proxmox'
                ORDER BY effective_at DESC, id DESC
                LIMIT 1
            """)
            revised = cursor.fetchone()[0]
        self.assertEqual((cadence, due), (900, start + timedelta(seconds=900)))
        self.assertGreater(revised, boundary + timedelta(seconds=5))

        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("proxmox"), (0, boundary))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("proxmox")[0], 2)

    def test_a_save_on_each_side_of_the_close_keeps_the_one_that_governed(self):
        """A slower cadence saved while the window is open still governs it.

        Dispatch has already recorded a one-times deadline on boundary B.
        A save before B+5 moves the deadline to B+600. A second save after
        B+5, still before accounting, must not put the original snapshot back
        in charge.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        self._stage_current("proxmox", "a", start)
        self._stage_current("proxmox", "b", start)
        self._arm(
            "proxmox", cadence=300, mode="auto", due=boundary,
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        self.assertEqual(self._skipped("proxmox"), (0, start))

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 300, cadence_mode = 'manual'
                WHERE integration_key = 'proxmox'
            """)
            rebase_ordinary_deadlines(cursor, only_key="proxmox", moment=start + timedelta(seconds=200))
            cursor.execute("""
                SELECT due_at FROM collector_state WHERE integration_key = 'proxmox'
            """)
            self.assertEqual(cursor.fetchone()[0], boundary + timedelta(seconds=600))

        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 300, aligned_beat_seconds = 300, cadence_mode = 'auto'
                WHERE integration_key = 'proxmox'
            """)
            rebase_ordinary_deadlines(cursor, only_key="proxmox", moment=start + timedelta(seconds=310))

        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("proxmox"), (2, boundary))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("proxmox")[0], 2)

    def test_a_settlement_after_the_close_does_not_govern_the_boundary(self):
        """A poll that settles after the close does not start a second clock.

        The manual poll starts before B and settles after B+5. The next due is
        one pin later. Neither boundary is a skip, because the pin is shorter
        than the beat.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        began = start + timedelta(seconds=240)
        settled = start + timedelta(seconds=310)
        self._stage_current("square", "a", start)
        self._stage_current("square", "b", start)
        self._arm(
            "square", cadence=60, mode="manual", due=began,
            last=start, anchor=None,
        )
        self._wake(start + timedelta(seconds=60))
        self.assertEqual(self._skipped("square"), (0, start))

        clock = ElapsedClock(began, source=lambda: 0.0)

        def poll(credentials, settings, **kwargs):
            clock.advance(70)
            return Outcome(rate_limit={"reset_seconds": 900})

        cycle(
            connection, now=began, environ={}, wall=clock,
            registry={"square": SimpleNamespace(poll=poll)},
            completed=lambda: settled,
        )
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT due_at, throttle_streak FROM collector_state WHERE integration_key = 'square'
            """)
            due, streak = cursor.fetchone()
            cursor.execute("""
                SELECT effective_at, server_wait
                FROM collector_schedule_revision
                WHERE integration_key = 'square'
                ORDER BY effective_at DESC, id DESC
                LIMIT 1
            """)
            effective, waiting = cursor.fetchone()
        self.assertEqual(streak, 0)
        self.assertEqual(due, began + timedelta(seconds=60))
        self.assertEqual(waiting, False)
        self.assertEqual(effective, settled)
        self.assertGreater(effective, boundary + timedelta(seconds=5))

        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("square"), (0, boundary))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("square"), (0, boundary + timedelta(seconds=300)))

    def test_a_wait_written_after_the_close_does_not_govern_the_boundary(self):
        """Poll return and the schedule write sit on opposite sides of the close.

        The manual poll returns just before B+5. Settlement then takes
        the clock lock, and the revision is stamped at the write. The next due
        is one pin later. A pin shorter than the beat skips neither boundary.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        began = start + timedelta(seconds=240)
        returned = boundary + timedelta(seconds=4)
        settled = boundary + timedelta(seconds=20)
        self._stage_current("square", "a", start)
        self._stage_current("square", "b", start)
        self._arm(
            "square", cadence=60, mode="manual", due=began,
            last=start, anchor=None,
        )
        self._wake(start + timedelta(seconds=60))
        self.assertEqual(self._skipped("square"), (0, start))

        clock = ElapsedClock(began, source=lambda: 0.0)
        state = {"settle": False}
        real_lock = collector_schedule._clock_lock

        def locking(cursor):
            real_lock(cursor)
            if not state["settle"]:
                return
            state["settle"] = False
            lag = (settled - clock()).total_seconds()
            if lag > 0:
                clock.advance(lag)

        def poll(credentials, settings, **kwargs):
            lag = (returned - clock()).total_seconds()
            if lag > 0:
                clock.advance(lag)
            state["settle"] = True
            return Outcome(rate_limit={"reset_seconds": 900})

        with patch.object(collector_schedule, "_clock_lock", locking):
            cycle(
                connection, now=began, environ={}, wall=clock,
                registry={"square": SimpleNamespace(poll=poll)},
                completed=lambda: returned,
            )
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT finished_at FROM collector_run
                WHERE integration_key = 'square'
                ORDER BY id DESC LIMIT 1
            """)
            finished_at = cursor.fetchone()[0]
            cursor.execute("""
                SELECT due_at, throttle_streak FROM collector_state WHERE integration_key = 'square'
            """)
            due, streak = cursor.fetchone()
            cursor.execute("""
                SELECT effective_at, server_wait
                FROM collector_schedule_revision
                WHERE integration_key = 'square'
                ORDER BY effective_at DESC, id DESC
                LIMIT 1
            """)
            effective, waiting = cursor.fetchone()
        self.assertEqual(streak, 0)
        self.assertEqual(due, began + timedelta(seconds=60))
        self.assertEqual(waiting, False)
        self.assertEqual(finished_at, returned)
        self.assertLess(finished_at, boundary + timedelta(seconds=5))
        self.assertEqual(effective, settled)
        self.assertGreater(effective, boundary + timedelta(seconds=5))

        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("square"), (0, boundary))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("square"), (0, boundary + timedelta(seconds=300)))

    def test_a_refresh_after_retention_drops_skip_credits_with_the_interval(self):
        """Retention drops an interval's facts and its skip credits together.

        Two full writes and one skipped beat sit in the older interval. A later
        write of changed records prunes the expired facts. The refresh after
        that prune counts only the retained writes, so the ratio falls to 1:1
        instead of rising on the leftover credits.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        kept = start + timedelta(seconds=1000)
        cutoff = start + timedelta(seconds=500)
        self._stage_current("proxmox", "a", start)
        self._stage_current("proxmox", "b", start)
        self._arm(
            "proxmox", cadence=300, mode="auto", due=boundary,
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 300, cadence_mode = 'manual'
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("""
                UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'
            """, [start + timedelta(seconds=900)])
            record_live_schedule(cursor, ["proxmox"], start + timedelta(seconds=200))
        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("proxmox")[0], 2)
        refresh_capture_stats(connection, start + timedelta(seconds=360))
        self.assertEqual(self._window("proxmox"), (2, 0, 2))
        self.assertEqual(self._compression("proxmox"), "2:1")

        self._stage_current("proxmox", "a", kept, prune_before=cutoff, payload={"closed": False})
        self._stage_current("proxmox", "b", kept, prune_before=cutoff, payload={"closed": False})
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT count(*) FROM collector_compression_credit
                WHERE integration_key = 'proxmox' AND effective_at < %s
            """, [cutoff])
            self.assertEqual(cursor.fetchone()[0], 0)
            cursor.execute("""
                SELECT count(*) FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = 'proxmox'
                  AND endpoint.dataset <> '_attempt'
                  AND fact.observed_at < %s
            """, [cutoff])
            self.assertEqual(cursor.fetchone()[0], 0)
        refresh_capture_stats(connection, kept)
        self.assertEqual(self._window("proxmox"), (2, 0, 0))
        self.assertEqual(self._compression("proxmox"), "1:1")

    def test_a_refresh_windows_each_endpoint_when_one_ages_out(self):
        """One endpoint ages out while another keeps an older row.

        Websites prunes by endpoint. A failed read leaves that endpoint's current
        settled row in place, and a full row kept only to rebuild a Ditto stays
        after its interval. The refresh counts full writes, Dittos, and skip
        credits from the endpoint that still has the facts they were measured
        against. The anchor and the other endpoint's older row do not hold the
        aged-out credit.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        kept = start + timedelta(seconds=1000)
        cutoff = start + timedelta(seconds=500)
        ditto_at = start + timedelta(seconds=60)
        # Proxmox has no partial-coverage retry, so the cadence skip is the same
        # beat the other compression tests count. The rows use the websites rule:
        # prune one endpoint by time, and leave the other endpoint's current row.
        key = "proxmox"
        self._stage_current(key, "up", start, dataset="http")
        self._stage_current(key, "up", start, dataset="dns")
        self._stage_current(key, "up", ditto_at, dataset="http")
        self._stage_current(key, "up", ditto_at, dataset="dns")
        self._arm(
            key, cadence=300, mode="auto", due=boundary,
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 300, cadence_mode = 'manual'
                WHERE integration_key = %s
            """, [key])
            cursor.execute("""
                UPDATE collector_state SET due_at = %s WHERE integration_key = %s
            """, [start + timedelta(seconds=900), key])
            record_live_schedule(cursor, [key], start + timedelta(seconds=200))
        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped(key)[0], 2)

        self._stage_current(
            key, "up", kept, prune_before=cutoff, dataset="http", payload={"closed": False},
        )
        self._stage_current(key, "up", kept, prune_before=cutoff, dataset="dns", failed=True)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT endpoint.dataset, fact.marker, fact.retained_anchor, fact.observed_at
                FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = %s AND fact.state = 'settled'
                ORDER BY endpoint.dataset, fact.observed_at, fact.id
            """, [key])
            self.assertEqual(cursor.fetchall(), [
                ("dns", "", False, start),
                ("dns", "ditto", False, ditto_at),
                ("http", "", True, start),
                ("http", "", False, kept),
            ])
            cursor.execute("""
                SELECT endpoint.dataset, credit.credits, credit.effective_at < %s
                FROM collector_compression_credit AS credit
                JOIN facts_endpoint AS endpoint ON endpoint.id = credit.endpoint_id
                WHERE credit.integration_key = %s
                ORDER BY endpoint.dataset
            """, [cutoff, key])
            self.assertEqual(cursor.fetchall(), [("dns", 1, True)])
        refresh_capture_stats(connection, kept)
        self.assertEqual(self._window(key), (2, 1, 1))
        self.assertEqual(self._compression(key), "2:1")

    def test_a_mixed_age_endpoint_counts_every_retained_snapshot(self):
        """A current full row older than another site's Ditto still counts.

        Websites keeps one dataset endpoint for every site. Site B's full row
        at T0 stays the current pointer when the next probe is a Ditto. Site
        A's later full row is the newest fact on the endpoint. All three are
        inside retention. The old edge opened at the Ditto, dropped B's
        snapshot, and displayed 2:1 from one full write and one Ditto. The
        retained rows are two snapshots and one Ditto, which is 1.5:1.
        """
        start = self.now
        key = "websites"
        cutoff = start - timedelta(days=1)
        first = start + timedelta(days=1)
        ditto_at = start + timedelta(days=2)
        later = start + timedelta(days=3)
        payload = {"state": "up", "detail": "ok"}
        self._stage_current(key, "site-b", first, prune_before=cutoff, dataset="http", payload=payload)
        self._stage_current(key, "site-b", ditto_at, prune_before=cutoff, dataset="http", payload=payload)
        self._stage_current(
            key, "site-a", later, prune_before=cutoff, dataset="http", payload={"state": "up", "detail": "slow"},
        )
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT fact.marker, fact.retained_anchor, fact.observed_at,
                       current.fact_id IS NOT NULL
                FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                LEFT JOIN facts_record_current AS current
                  ON current.endpoint_id = fact.endpoint_id AND current.fact_id = fact.id
                WHERE endpoint.integration_key = %s AND endpoint.dataset = 'http'
                  AND fact.state = 'settled'
                ORDER BY fact.observed_at, fact.id
            """, [key])
            rows = cursor.fetchall()
        self.assertEqual(rows, [
            ("", False, first, True),
            ("ditto", False, ditto_at, False),
            ("", False, later, True),
        ])
        full_writes = sum(marker == "" and not anchor for marker, anchor, _at, _pointer in rows)
        stored_dittos = sum(marker == "ditto" and not anchor for marker, anchor, _at, _pointer in rows)
        self.assertEqual((full_writes, stored_dittos), (2, 1))
        expected = ratio_from_counts(True, full_writes, stored_dittos, 0)
        self.assertEqual(expected[0][0], "1.5:1")
        refresh_capture_stats(connection, later)
        self.assertEqual(self._window(key), (2, 1, 0))
        self.assertEqual(self._compression(key), expected[0][0])

    def test_a_manual_cadence_longer_than_the_beat_is_the_skip(self):
        """A manual pin at or under one beat is not a skip, with or without a server wait.

        A manual cadence longer than the beat leaves the closed boundary unpolled.
        A throttle streak or a paced continuation does not.
        """
        start = self.now
        boundary = start + timedelta(seconds=300)
        self._stage_current("square", "a", start)
        self._stage_current("square", "b", start)

        def run(*, streak, paced, cadence=300):
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM collector_state WHERE integration_key = 'square'")
            self._arm(
                "square", cadence=cadence, mode="manual", due=start + timedelta(seconds=900),
                last=start, anchor=None, streak=streak,
            )
            if paced:
                with connection.cursor() as cursor:
                    cursor.execute("""
                        UPDATE collector_state
                        SET paced_continuation = true, throttle_streak = 0, cadence_anchor = NULL
                        WHERE integration_key = 'square'
                    """)
            self._wake(start + timedelta(seconds=60))
            self._wake(start + timedelta(seconds=360))
            return self._skipped("square")

        self.assertEqual(run(streak=0, paced=False), (0, boundary))
        self.assertEqual(run(streak=1, paced=False), (0, boundary))
        self.assertEqual(run(streak=0, paced=True), (0, boundary))
        self.assertEqual(run(cadence=90, streak=1, paced=False), (0, boundary))
        self.assertEqual(run(cadence=900, streak=0, paced=False), (2, boundary))

    def test_a_manual_cadence_counts_beats_as_they_close_and_keeps_them(self):
        start = self.now
        self._stage_current("godaddy", "a", start)
        self._stage_current("godaddy", "b", start)
        self._arm(
            "godaddy", cadence=900, mode="manual", due=start + timedelta(seconds=900),
            last=start, anchor=None, streak=1,
        )
        refresh_capture_stats(connection, start)
        self._wake(start + timedelta(seconds=60))
        with patch("apps.commondata.capture_health.utcnow", return_value=start + timedelta(seconds=60)):
            self.assertEqual(self._compression("godaddy"), "1:1")
            row = next(item for item in list_capture_health() if item["key"] == "godaddy")
        self.assertIn(_badge("beat", "Beat", "900s (manual)", "warning"), row["badges"])
        self.assertEqual(self._skipped("godaddy")[0], 0)

        self._wake(start + timedelta(seconds=360))
        self._wake(start + timedelta(seconds=660))
        self.assertEqual(self._skipped("godaddy")[0], 4)
        self._wake(start + timedelta(seconds=840))
        self.assertEqual(self._skipped("godaddy")[0], 4)

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_state SET throttle_streak = 0 WHERE integration_key = 'godaddy'
            """)
        self._wake(start + timedelta(seconds=840))
        self.assertEqual(self._skipped("godaddy")[0], 4)
        refresh_capture_stats(connection, start + timedelta(seconds=840))
        self.assertEqual(self._compression("godaddy"), "3:1")

    def test_a_missed_stretch_and_a_fast_pin_add_no_skips(self):
        start = self.now
        self._stage_current("proxmox", "a", start)
        self._stage_current("proxmox", "b", start)
        self._arm(
            "proxmox", cadence=900, mode="auto", due=start + timedelta(seconds=1800),
            last=start, anchor=start,
        )
        self._wake(start + timedelta(seconds=60))
        self._wake(start + timedelta(seconds=960))
        self.assertEqual(self._skipped("proxmox"), (0, start + timedelta(seconds=900)))

        self._arm(
            "square", cadence=90, mode="manual", due=start + timedelta(seconds=420),
            last=start, anchor=None,
        )
        self._stage_current("square", "a", start)
        self._stage_current("square", "b", start)
        self._wake(start + timedelta(minutes=1))
        self._wake(start + timedelta(seconds=360))
        self.assertEqual(self._skipped("square"), (0, start + timedelta(seconds=300)))

    def test_compression_counts_the_first_ditto(self):
        key = "homeassistant"
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = %s", [key])
            cursor.execute("""
                SELECT org_node_id::text, rbac_domain, public, target_scope, settings
                FROM collector_integration WHERE integration_key = %s
            """, [key])
            org_node_id, domain, public, target_scope, _settings = cursor.fetchone()
        if isinstance(target_scope, str):
            target_scope = json.loads(target_scope)
        integration = {
            "key": key, "org_node_id": org_node_id, "rbac_domain": domain, "public": bool(public),
            "target_scope": target_scope or {},
        }
        record = Record("state", "door", {"closed": True, "last_updated": "2026-12-15T00:00:00Z"}, snapshot=True)

        def stage(at):
            with connection.cursor() as cursor:
                stage_records(cursor, integration, [record], at)

        stage(self.now)
        stage(self.now + timedelta(minutes=1))
        refresh_capture_stats(connection, self.now)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT marker, is_change, payload IS NOT NULL
                FROM facts_fact ORDER BY id
            """)
            self.assertEqual(cursor.fetchall(), [("", True, True), ("ditto", False, False)])
        row = next(item for item in list_capture_health() if item["key"] == key)
        self.assertEqual(_figure(row, "dittos")["value"], "1")
        self.assertEqual(self._compression(key), "2:1")

        for step in range(1, 6):
            stage(self.now + timedelta(minutes=1 + step))
        refresh_capture_stats(connection, self.now)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT count(*) FILTER (WHERE marker = '' AND state = 'settled'),
                       count(*) FILTER (WHERE marker = 'ditto')
                FROM facts_fact
            """)
            full_writes, stored = cursor.fetchone()
        self.assertEqual((full_writes, stored), (1, 6))
        self.assertEqual(self._compression(key), "7:1")


class DatasetCoverageTests(TestCase):
    def setUp(self):
        self.now = utcnow()
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)

    def _stage(self, key, records, *, age=0, domain="operations", target_scope=None):
        when = self.now - timedelta(seconds=age)
        integration = {"key": key, "org_node_id": self.world.north.pk, "rbac_domain": domain,
                       "public": False}
        if target_scope is not None:
            integration["target_scope"] = target_scope
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = %s", [key])
            stage_records(cursor, integration, records, when)
            cursor.execute("""
                UPDATE facts_fact SET staged_at = %s
                WHERE endpoint_id IN (SELECT id FROM facts_endpoint WHERE integration_key = %s)
                  AND observed_at = %s
            """, [when, key, when])

    def _records(self, datasets):
        return [Record(dataset, "one", {"ok": True, **github_fixture_dates(self.now), "time": int(self.now.timestamp())}) for dataset in datasets]

    def test_legacy_home_assistant_optional_absence_is_quiet(self):
        payload = dict.fromkeys(("last_updated", "when", "start"), self.now.isoformat())
        self._stage("homeassistant", [
            Record(dataset, "one", payload) for dataset in homeassistant.DATASETS
            if dataset not in {"discovery_info", "calendar", "calendar_event"}
        ])
        self._stage("homeassistant", [
            Record("discovery_info", "/api/discovery_info", state="failed", error_class="HTTP_404"),
            Record("calendar", "calendars", state="failed", error_class="HTTP_404"),
        ])
        row = next(row for row in list_capture_health() if row["key"] == "homeassistant")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Connected", "positive"))
        self.assertEqual(row["dataset_issues"], [])

    def test_legacy_plaid_non_responses_clear_the_health_event(self):
        key = "plaid"
        scope = {"account": "item-1"}

        def coverage():
            return next(row for row in list_capture_health() if row["key"] == key)

        def stage_failure(dataset, error, age):
            self._stage(key, [
                Record(dataset, "poll", state="failed", error_class=error, scope=scope),
            ], age=age, domain="finance", target_scope=scope)

        stage_failure("liability", "INVALID_PRODUCT", age=120)
        self.assertEqual(coverage()["dataset_status"]["value"], "Broken")
        self.assertEqual(coverage()["dataset_issues"], [])

        self._stage(key, [
            Record("account", "one", {"account_id": "one"}, scope=scope),
        ], domain="finance", target_scope=scope)
        event = sync_integration_status(
            self.world.north.tenant_id, self.world.north.pk, key, "Plaid", "Partial",
            ["liability (failed, never staged: INVALID_PRODUCT)"], at=self.now, using=connection.alias,
        )
        reconcile_integration_health(connection, self.now + timedelta(seconds=1))
        event.refresh_from_db()
        self.assertIsNotNone(event.cleared_at)
        self.assertEqual(coverage()["dataset_status"]["value"], "Connected")
        self.assertEqual(coverage()["dataset_issues"], [])

        for age, error in enumerate(("PRODUCT_NOT_READY", "PRODUCTS_NOT_SUPPORTED", "PRODUCT_NOT_ENABLED")):
            for dataset in ("balance", "liability"):
                with self.subTest(dataset=dataset, error=error):
                    stage_failure(dataset, error, age=90 - age)
                    row = coverage()
                    self.assertEqual(row["dataset_status"]["value"], "Connected")
                    self.assertEqual(row["dataset_issues"], [])

        stage_failure("balance", "INVALID_PRODUCT", age=30)
        self.assertEqual(coverage()["dataset_status"]["value"], "Partial")
        self.assertEqual(coverage()["dataset_issues"], ["balance (failed, never staged: INVALID_PRODUCT)"])

    def test_meta_singleton_diagnostic_is_visible_as_partial_coverage(self):
        payload = {"end_time": self.now.isoformat(), "date_start": self.now.date().isoformat()}
        self._stage("meta", [
            Record(dataset, "one", payload) for dataset in meta.DATASETS if dataset != "insight_failure"
        ], domain="sales_marketing")
        self._stage("meta", [
            Record("insight_failure", "asset:metric", state="failed", error_class="HTTP_500"),
        ], domain="sales_marketing")
        row = next(row for row in list_capture_health() if row["key"] == "meta")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Partial", "warning"))
        self.assertIn("page_insight (failed: HTTP_500)", row["dataset_issues"])

    def test_github_is_connected_when_all_configured_datasets_land(self):
        self._stage("github", self._records(github.DATASETS))
        row = _github()
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Connected", "positive"))
        self.assertEqual(row["dataset_issues"], [])
        self.assertIsNotNone(row["latest_capture_at"])

    def test_classic_unifi_is_connected_when_some_datasets_have_no_facts(self):
        expected = unifi_home.expected_datasets({}, {})
        self._stage("unifi_home", self._records(set(expected) - {"client", "device"}))
        row = next(row for row in list_capture_health() if row["key"] == "unifi_home")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Connected", "positive"))
        self.assertEqual(row["dataset_issues"], [])

    def test_unifi_alarm_health_tracks_the_latest_read_even_when_it_is_empty(self):
        expected = set(unifi_home.expected_datasets({}, {}))
        self._stage("unifi_home", self._records(expected - {"list_alarm"}))
        self._stage("unifi_home", [Record("list_alarm", "default:alarm", {"archived": False})], age=172800)

        def issues():
            return next(row for row in list_capture_health() if row["key"] == "unifi_home")["dataset_issues"]

        self.assertEqual(issues(), [])
        empty = Record("list_alarm", "default", {"data": []}, empty=True)
        self._stage("unifi_home", [empty], age=20)
        self.assertEqual(issues(), [])
        self._stage("unifi_home", [
            Record("list_alarm", "default", state="failed", error_class="HTTP_500"),
        ], age=10)
        self.assertEqual(issues(), ["list_alarm (failed: HTTP_500)"])
        self._stage("unifi_home", [empty])
        self.assertEqual(issues(), [])

    def test_an_empty_only_classic_read_stays_staged_after_a_later_failure(self):
        """A dataset that has only ever returned empty still has that history after a failure."""
        expected = set(unifi_home.expected_datasets({}, {}))
        self._stage("unifi_home", self._records(expected - {"list_alarm"}))
        self._stage("unifi_home", [
            Record("list_alarm", "default", {"data": []}, empty=True),
        ], age=40)

        def issues():
            return next(row for row in list_capture_health() if row["key"] == "unifi_home")["dataset_issues"]

        def alarm_facts():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT e.dataset, f.state, f.staged_at
                    FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE e.integration_key = 'unifi_home'
                      AND e.dataset IN ('list_alarm', '_empty.list_alarm')
                    ORDER BY e.dataset, f.staged_at
                """)
                return cursor.fetchall()

        self.assertEqual(alarm_facts(), [("_empty.list_alarm", "settled", self.now - timedelta(seconds=40))])
        self.assertEqual(issues(), [])
        self._stage("unifi_home", [
            Record("list_alarm", "default", state="failed", error_class="HTTP_500"),
        ], age=10)
        self.assertEqual(alarm_facts(), [
            ("_empty.list_alarm", "settled", self.now - timedelta(seconds=40)),
            ("list_alarm", "failed", self.now - timedelta(seconds=10)),
        ])
        self.assertEqual(issues(), ["list_alarm (failed: HTTP_500)"])

    def test_an_empty_read_does_not_hide_a_failure_staged_at_the_same_time(self):
        expected = set(unifi_home.expected_datasets({}, {}))
        when = self.now - timedelta(seconds=10)
        self._stage("unifi_home", self._records(expected - {"list_alarm"}))
        self._stage("unifi_home", [
            Record("list_alarm", "default", {"data": []}, empty=True),
            Record("list_alarm", "other", state="failed", error_class="HTTP_500"),
        ], age=10)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT e.dataset, f.state, f.staged_at
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home'
                  AND e.dataset IN ('list_alarm', '_empty.list_alarm')
                ORDER BY e.dataset
            """)
            rows = cursor.fetchall()
        self.assertEqual(rows, [
            ("_empty.list_alarm", "settled", when),
            ("list_alarm", "failed", when),
        ])
        row = next(row for row in list_capture_health() if row["key"] == "unifi_home")
        self.assertEqual(row["dataset_issues"], ["list_alarm (failed: HTTP_500)"])

    def test_settled_empty_marker_is_evidence_even_with_a_later_failure(self):
        self._stage("unifi_home", [
            Record("list_alarm", "default", {"data": []}, empty=True),
        ], age=30)
        self._stage("unifi_home", [
            Record("list_alarm", "default", state="failed", error_class="HTTP_500"),
        ], age=10)
        row = next(row for row in list_capture_health() if row["key"] == "unifi_home")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Partial", "warning"))
        self.assertEqual(row["dataset_issues"], ["list_alarm (failed: HTTP_500)"])

    def test_a_fresh_empty_marker_still_counts_when_the_failure_shares_its_timestamp(self):
        """A same-timestamp failure wins the latest state and does not erase empty freshness."""
        expected = set(unifi_home.expected_datasets({}, {}))
        when = self.now - timedelta(seconds=20)
        self._stage("unifi_home", self._records(expected - {"list_alarm"}), age=601)
        self._stage("unifi_home", [
            Record("list_alarm", "default", {"data": []}, empty=True),
            Record("list_alarm", "default", state="failed", error_class="HTTP_500"),
        ], age=20)
        row = next(row for row in list_capture_health() if row["key"] == "unifi_home")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Partial", "warning"))
        self.assertIn("list_alarm (failed: HTTP_500)", row["dataset_issues"])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT e.dataset, f.state, f.staged_at
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'unifi_home'
                  AND e.dataset IN ('list_alarm', '_empty.list_alarm')
                ORDER BY e.dataset
            """)
            self.assertEqual(cursor.fetchall(), [
                ("_empty.list_alarm", "settled", when),
                ("list_alarm", "failed", when),
            ])

    def test_square_answered_empty_covers_a_dataset_and_a_refusal_stays_failed(self):
        rows = [Record("locations", "LOC1", {"id": "LOC1"}, scope={"site": "LOC1"})]
        rows.extend(
            Record(dataset, "one", {"id": "one", "created_at": self.now.isoformat()})
            for dataset in square.DATASETS if dataset != "locations"
        )
        silent = ("customers", "orders", "payments", "payouts", "subscriptions")
        self._stage("square", [record for record in rows if record.dataset not in silent], domain="finance")

        def square_row():
            return next(row for row in list_capture_health() if row["key"] == "square")

        self.assertEqual(square_row()["dataset_status"], _badge("api", "API", "Connected", "positive"))
        self.assertEqual(square_row()["dataset_issues"], [])
        self._stage("square", [
            Record(dataset, "poll", {"data": []}, empty=True) for dataset in silent
        ], domain="finance")
        self.assertEqual(square_row()["dataset_issues"], [])
        self.assertEqual(square_row()["dataset_status"], _badge("api", "API", "Connected", "positive"))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT e.dataset, f.state
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'square' AND e.dataset LIKE %s
                ORDER BY e.dataset
            """, ["_empty.%"])
            self.assertEqual(cursor.fetchall(), [
                (f"_empty.{dataset}", "settled") for dataset in silent
            ])
        self._stage("square", [
            Record("payments", "poll", state="failed", error_class="INSUFFICIENT_SCOPES"),
        ], domain="finance")
        self.assertEqual(square_row()["dataset_issues"], ["payments (failed: INSUFFICIENT_SCOPES)"])

    def test_an_empty_locations_read_is_coverage_rather_than_a_dropped_row(self):
        self._stage("square", [
            Record(dataset, "poll", {"data": []}, empty=True) for dataset in square.DATASETS
        ], domain="finance")
        row = next(item for item in list_capture_health() if item["key"] == "square")
        self.assertEqual(row["dataset_issues"], [])
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Connected", "positive"))
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT dataset FROM facts_endpoint
                WHERE integration_key = 'square' AND dataset = '_empty.locations'
            """)
            self.assertEqual(cursor.fetchall(), [("_empty.locations",)])

    def test_unifi_uses_the_worker_catalog_for_a_legacy_api_key(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'unifi_home'")

        def poll(credentials, settings, **kwargs):
            return Outcome(self._records(unifi_home.expected_datasets(settings, credentials)))

        cycle(connection, now=snap_down(self.now, 300), environ={unifi_home.API_KEY: "fixture"},
              registry={"unifi_home": SimpleNamespace(poll=poll)})
        row = next(row for row in list_capture_health() if row["key"] == "unifi_home")
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Connected", "positive"))
        with connection.cursor() as cursor:
            cursor.execute("SELECT resolved_credential_names FROM collector_state WHERE integration_key = 'unifi_home'")
            self.assertEqual(cursor.fetchone()[0], [unifi_home.API_KEY])

    def test_latest_dataset_failure_overrides_recent_success(self):
        self._stage("github", self._records(github.DATASETS), age=60)
        self._stage("github", [Record("repository", "one", state="failed", error_class="HTTP_403"),
                               Record("repository", "two", {"ok": True, "updated_at": self.now.isoformat()})])
        row = _github()
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Partial", "warning"))
        self.assertEqual(row["dataset_issues"], ["repository (failed: HTTP_403)"])

    def test_attempt_markers_without_settled_data_are_broken(self):
        self._stage("github", self._records(["_attempt"]))
        row = _github()
        self.assertEqual(row["dataset_status"], _badge("api", "API", "Broken", "negative"))
        self.assertEqual(row["dataset_issues"], [])

    def test_poll_failure_is_broken_even_with_fresh_data(self):
        self._stage("github", self._records(github.DATASETS), age=60)
        self._stage("github", [Record("_attempt", "poll", state="failed", error_class="HTTP_503")])
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO collector_state (integration_key, consecutive_failures) VALUES ('github', 1)")
        self.assertEqual(_github()["dataset_status"], _badge("api", "API", "Broken", "negative"))

    def test_a_missed_beat_keeps_staged_api_evidence(self):
        start = snap_down(self.now, 300)
        missed = start + timedelta(seconds=300)
        following = start + timedelta(seconds=600)
        staged = start + timedelta(seconds=60)
        self._stage("github", self._records(github.DATASETS), age=(self.now - staged).total_seconds())
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_fire_mark, due_at, last_success_at, cadence_anchor)
                VALUES ('github', %s, %s, %s, %s)
            """, (start, missed, start, start))

        late = missed + timedelta(seconds=6)
        dispatch_due(
            connection, now=late, environ={},
            wall=ElapsedClock(late, source=lambda: 0.0), pause=lambda seconds: None,
            registry={},
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT due_at FROM collector_state WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone()[0], following)

        for elapsed in (306, 450, 599, 600, 660):
            with self.subTest(elapsed=elapsed), patch(
                "apps.commondata.capture_health.utcnow", return_value=start + timedelta(seconds=elapsed),
            ):
                self.assertEqual(_github()["dataset_status"]["value"], "Connected")
        with patch("apps.commondata.capture_health.utcnow", return_value=start + timedelta(seconds=661)):
            self.assertEqual(_github()["dataset_status"]["value"], "Connected")

    def test_a_healthy_poll_stays_connected_across_the_minute_wake(self):
        """GitHub's first wake is 12:00:00, on the beat, and stages at 12:00:01.

        The 12:04:00 wake sleeps and invokes the 12:05:00 boundary. Staging follows
        that invocation by one second. A 12:06:02 wake does not start the next poll:
        that boundary is 12:10:00. ``staged_at`` is the database
        insert clock, which this test's dispatch clock is not.
        """
        start = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
        boundary = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        completion = timedelta(seconds=1)
        clock = {"now": start}
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key = 'github'
                RETURNING cadence_seconds
            """)
            cadence = cursor.fetchone()[0]
        self.assertEqual(DISPATCH_INTERVAL, timedelta(minutes=1))
        self.assertEqual(cadence, 300)

        stamps = []

        def poll(credentials, settings, **kwargs):
            stamps.append(kwargs["now"])
            return Outcome([
                Record(
                    dataset, "one", {"ok": True, "cut": kwargs["now"].isoformat(), **github_fixture_dates(kwargs["now"])},
                    scope={"account": "junglestem"},
                )
                for dataset in github.DATASETS
            ])

        def settled_runs():
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT count(*) FROM collector_run
                    WHERE integration_key = 'github' AND outcome = 'settled'
                """)
                return cursor.fetchone()[0]

        def dispatch_at(moment):
            clock["now"] = moment
            before = len(stamps)
            dispatch_due(
                connection, now=moment, environ={},
                wall=ElapsedClock(moment, source=lambda: 0.0), pause=lambda seconds: None,
                registry={"github": SimpleNamespace(poll=poll)},
            )
            if len(stamps) == before:
                return
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE facts_fact AS fact SET staged_at = %s
                    FROM facts_endpoint AS endpoint
                    WHERE endpoint.id = fact.endpoint_id
                      AND endpoint.integration_key = 'github'
                      AND fact.observed_at = %s
                """, [stamps[-1] + completion, stamps[-1]])

        def expect(moment, badge, issues=()):
            clock["now"] = moment
            row = _github()
            self.assertEqual(row["dataset_status"], badge)
            self.assertEqual(row["dataset_issues"], list(issues))

        connected = _badge("api", "API", "Connected", "positive")
        with patch("apps.commondata.capture_health.utcnow", lambda: clock["now"]):
            dispatch_at(start)
            expect(start + completion, connected)
            self.assertEqual(settled_runs(), 1)
            with connection.cursor() as cursor:
                cursor.execute("SELECT due_at FROM collector_state WHERE integration_key = 'github'")
                self.assertEqual(cursor.fetchone()[0], boundary)

            early = datetime(2026, 12, 21, 12, 4, tzinfo=timezone.utc)
            dispatch_at(early)
            self.assertEqual(stamps, [start, boundary])
            self.assertEqual(settled_runs(), 2)
            expect(boundary + completion, connected)

            late = datetime(2026, 12, 21, 12, 6, 2, tzinfo=timezone.utc)
            dispatch_at(late)
            self.assertEqual(stamps, [start, boundary])
            self.assertEqual(settled_runs(), 2)
            expect(late, connected)

            second_staged = boundary + completion
            held = second_staged + timedelta(seconds=2 * cadence)
            expect(held, connected)
            expect(held + timedelta(seconds=1), connected)


QUICKBOOKS_SCOPE = {"account": "1234"}


class QuickBooksShapeHealthTests(TestCase):
    """A stored fault that says the realm has no such data is shape, not a failure.

    Facts written before the empty marker can still be the latest row. Their
    text is the evidence. A paging fault stays a failure. Square and UniFi
    answered-empty rows are unchanged: those pollers do not report shape.
    """

    def setUp(self):
        self.now = utcnow()
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)

    def _stage(self, key, records, *, age=0, domain="operations", target_scope=None):
        DatasetCoverageTests._stage(
            self, key, records, age=age, domain=domain, target_scope=target_scope,
        )

    def _quickbooks(self):
        return next(row for row in list_capture_health() if row["key"] == "quickbooks")

    def _stage_quickbooks(self, records, *, age=0):
        self._stage(
            "quickbooks", records, age=age, domain="finance", target_scope={"account": ["1234"]},
        )

    def _fresh_catalog(self, *, skip=()):
        return [
            Record(dataset, "one", {
                "ok": True, "TxnDate": self.now.date().isoformat(), "AsOfDate": self.now.date().isoformat(),
                "MetaData": {"LastUpdatedTime": self.now.isoformat()},
            }, scope=QUICKBOOKS_SCOPE)
            for dataset in quickbooks.DATASETS if dataset not in skip
        ]

    def test_a_prefix_fault_is_shape_and_the_badge_stays_connected(self):
        records = self._fresh_catalog(skip={"fixedasset", "changeorder"})
        records.append(Record(
            "fixedasset", "1234", state="failed", scope=QUICKBOOKS_SCOPE,
            error_class="Invalid query; QueryValidationError: Metadata not found for Entity: FixedAsset; 4001",
        ))
        records.append(Record(
            "changeorder", "1234", state="failed", scope=QUICKBOOKS_SCOPE,
            error_class="Invalid query; available for Intuit Enterprise Suite and Advanced sku with Construction addon; 9347",
        ))
        self._stage_quickbooks(records)
        row = self._quickbooks()
        self.assertEqual(row["dataset_status"]["value"], "Connected")
        issues = row["dataset_issues"]
        self.assertEqual(len(issues), 2)
        self.assertTrue(any(
            issue.startswith("fixedasset (shape:") and "metadata not found" in issue.lower()
            for issue in issues
        ))
        self.assertTrue(any(
            issue.startswith("changeorder (shape:") and "9347" in issue for issue in issues
        ))
        self.assertFalse(any("failed" in issue or "stale" in issue or "never staged" in issue for issue in issues))

    def test_an_old_shape_fault_does_not_pin_the_badge(self):
        records = self._fresh_catalog(skip={"fixedasset"})
        self._stage_quickbooks(records)
        self._stage_quickbooks([Record(
            "fixedasset", "1234", state="failed", scope=QUICKBOOKS_SCOPE,
            error_class="Metadata not found for Entity: FixedAsset",
        )], age=100000)
        row = self._quickbooks()
        self.assertEqual(row["dataset_status"]["value"], "Connected")
        self.assertEqual(len(row["dataset_issues"]), 1)
        self.assertTrue(row["dataset_issues"][0].startswith("fixedasset (shape:"))
        self.assertNotIn("stale", row["dataset_issues"][0])
        self.assertNotIn("failed", row["dataset_issues"][0])

    def test_an_empty_shape_marker_is_shape_and_a_later_row_clears_it(self):
        records = self._fresh_catalog(skip={"fixedasset"})
        records.append(Record(
            "fixedasset", "1234", {"shape": {"kind": "empty"}}, scope=QUICKBOOKS_SCOPE, empty=True,
        ))
        self._stage_quickbooks(records)
        row = self._quickbooks()
        self.assertEqual(row["dataset_status"]["value"], "Connected")
        self.assertEqual(row["dataset_issues"], ["fixedasset (shape)"])
        self._stage_quickbooks([
            Record("fixedasset", "fa-1", {"Id": "fa-1", "MetaData": {"LastUpdatedTime": self.now.isoformat()}}, scope=QUICKBOOKS_SCOPE),
        ])
        row = self._quickbooks()
        self.assertEqual(row["dataset_issues"], [])
        self.assertEqual(row["dataset_status"]["value"], "Connected")

    def test_a_read_failure_stays_failed_when_the_text_is_not_shape(self):
        records = self._fresh_catalog(skip={"customer", "exchangerate", "class"})
        records.extend([
            Record("customer", "1234", state="failed", error_class="HTTP_500", scope=QUICKBOOKS_SCOPE),
            Record(
                "exchangerate", "1234", state="failed", scope=QUICKBOOKS_SCOPE,
                error_class="QueryValidationError; pagination offset exceeds the maximum allowed limit; 4001; LIST-10418",
            ),
            Record(
                "class", "1234", state="failed", scope=QUICKBOOKS_SCOPE,
                error_class="QueryValidationError; Class is not available; 4001",
            ),
        ])
        self._stage_quickbooks(records)
        row = self._quickbooks()
        self.assertEqual(row["dataset_status"]["value"], "Partial")
        # No settled row on these endpoints, so the label is the never-staged failure.
        self.assertEqual(row["dataset_issues"], [
            "class (failed, never staged: QueryValidationError; Class is not available; 4001)",
            "customer (failed, never staged: HTTP_500)",
            "exchangerate (failed, never staged: QueryValidationError; pagination offset exceeds the maximum allowed limit; 4001; LIST-10418)",
        ])
