"""The deployment beat, the manual cadence, and the snap onto that beat."""
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
from django.core.management import call_command
from django.db import ProgrammingError, connection, connections, transaction
from django.test import SimpleTestCase, TestCase
from psycopg import sql

from apps.commondata.collector import schedule as collector_schedule
from apps.commondata.collector.dispatch import ElapsedClock, dispatch_due
from apps.commondata.collector.errors import PollError
from apps.commondata.collector.heartbeat import (
    DEFAULT_BEAT, MAX_SECONDS, effective_cadence, migrated_cadence, nearest_beat, next_auto_due,
    require_seconds, snap_up,
)
from apps.commondata.collector.pollers import DEFAULT_RUN_ORDER, github, godaddy, porkbun, proxmox
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record
from apps.commondata.dbroles import (
    CADENCE_UPDATES, DEADLINE_UPDATES, SCHEMA_ROLES, expected_grants, relation_grants, table_key,
)
from apps.commondata.partner_integrations import change_partner, set_max_threads, set_run_order, set_system_beat
from apps.commondata.tests.test_collector_pollers import run
from apps.tenancy import services as tenancy
from apps.tenancy.setting_seeds import SYSTEM_HEARTBEAT_V1
from config.testkit import RealCommitTestCase, World


class HeartbeatLadderTests(SimpleTestCase):
    def test_existing_seconds_ceil_onto_the_beat_ladder(self):
        cases = {
            0: 300, 60: 300, 300: 300,
            301: 600, 600: 600,
            601: 900, 900: 900,
            901: 1200, 3000: 3000, 99999: 3600,
        }
        for seconds, aligned in cases.items():
            self.assertEqual(migrated_cadence(seconds), (aligned, DEFAULT_BEAT), seconds)
        self.assertEqual(SYSTEM_HEARTBEAT_V1, str(DEFAULT_BEAT))

    def test_auto_follows_the_live_beat_and_manual_keeps_its_seconds(self):
        self.assertEqual(effective_cadence("auto", 600, 300, 600), 600)
        self.assertEqual(effective_cadence("auto", 900, 900, 300), 300)
        self.assertEqual(effective_cadence("manual", 60, 300, 300), 60)
        self.assertEqual(effective_cadence("manual", MAX_SECONDS + 1, 300, 300), MAX_SECONDS)

    def test_ordinary_due_lands_on_the_beat_and_a_hint_snaps_forward(self):
        boundary = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        late = datetime(2026, 12, 21, 12, 0, 2, tzinfo=timezone.utc)
        self.assertEqual(next_auto_due(boundary, 300, 300), boundary + timedelta(seconds=300))
        self.assertEqual(next_auto_due(late, 300, 300), datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc))
        self.assertEqual(snap_up(boundary + timedelta(seconds=1399), 300), boundary + timedelta(seconds=1500))
        self.assertEqual(snap_up(boundary + timedelta(seconds=900), 300), boundary + timedelta(seconds=900))
        legacy = datetime(2026, 12, 21, 12, 5, 2, tzinfo=timezone.utc)
        self.assertEqual(nearest_beat(legacy, 300), datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc))
        self.assertEqual(
            nearest_beat(datetime(2026, 12, 21, 12, 7, 30, tzinfo=timezone.utc), 300),
            datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc),
        )
        self.assertEqual(nearest_beat(datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc), 300),
                         datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc))
        self.assertEqual(require_seconds("60"), 60)
        css = Path(__file__).resolve().parents[3].joinpath("apps/core/static/core/shell.css").read_text()
        self.assertIn('aria-label^="Beat | "', css)
        self.assertIn('content: "86400s (manual)"', css)

    def test_elapsed_measurement_starts_at_the_tick(self):
        """300ms before running() and 50ms after still count from the tick.

        The old clock reported 12:05:00.850 for this wake and still accepted the
        12:05 cut. The tick plus both intervals is 12:05:01.150.
        """
        tick = datetime(2026, 12, 21, 12, 5, 0, 800000, tzinfo=timezone.utc)
        at = {"seconds": 1000.0}

        def source():
            return at["seconds"]

        clock = ElapsedClock(tick, source=source)
        at["seconds"] = 1000.3
        clock.running()
        at["seconds"] = 1000.35
        reported = clock()
        self.assertEqual(reported.replace(microsecond=0), datetime(2026, 12, 21, 12, 5, 1, tzinfo=timezone.utc))
        self.assertLess(abs((reported - tick).total_seconds() - 0.35), 0.001)
        self.assertGreater(reported, tick + timedelta(milliseconds=50))
        for bad in ("", "0", "1.5", "86401", "-1", "60s", "100000"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    require_seconds(bad)

    def test_the_collector_reads_the_beat_without_the_settings_table(self):
        self.assertEqual(relation_grants("v_system_heartbeat")["agora_collector"], {"SELECT"})
        self.assertEqual(relation_grants("v_system_heartbeat")["agora_app"], {"SELECT"})
        self.assertNotIn("agora_collector", relation_grants("tenancy_tenantsettingversion"))
        self.assertNotIn("agora_collector", relation_grants("tenancy_tenant"))

    def test_the_worker_updates_only_the_cadence_columns(self):
        self.assertEqual(relation_grants("collector_integration")["agora_collector"], {"SELECT"})
        self.assertEqual(
            set(CADENCE_UPDATES["agora_collector"]),
            {"aligned_beat_seconds", "cadence_seconds"},
        )

    def test_the_web_role_updates_the_deadline_and_when_it_changed(self):
        """The save moves due_at and appends the schedule interval. It does not rewrite the rest of the row."""
        self.assertEqual(relation_grants("collector_state")["agora_app"], {"SELECT"})
        self.assertEqual(set(DEADLINE_UPDATES["agora_app"]), {"due_at"})
        self.assertEqual(
            relation_grants("collector_schedule_revision")["agora_app"],
            {"SELECT", "INSERT"},
        )
        self.assertEqual(
            relation_grants("collector_schedule_revision")["agora_collector"],
            {"SELECT", "INSERT"},
        )
        self.assertEqual(relation_grants("collector_compression_credit")["agora_app"], {"SELECT"})
        self.assertEqual(
            relation_grants("collector_compression_credit")["agora_collector"],
            {"SELECT", "INSERT", "DELETE"},
        )
        self.assertNotIn("agora_app", CADENCE_UPDATES)


class OverlappingDispatchTests(RealCommitTestCase):
    def test_later_wake_preserves_a_reserved_mark_and_shares_the_read_cap(self):
        world = World()
        call_command("seed_collector_config", "--org-node-id", str(world.north.pk), verbosity=0)
        set_max_threads(actor=world.olive, tenant=world.acme, value="1")
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        later = cut + timedelta(seconds=6)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('websites', 'github', 'proxmox')
            """)
            cursor.execute("""
                UPDATE collector_integration SET cadence_mode = 'manual', cadence_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.executemany(
                "INSERT INTO collector_state (integration_key, due_at) VALUES (%s, %s)",
                [("websites", cut), ("github", cut), ("proxmox", later)],
            )

        first_started = threading.Event()
        first_waiting = threading.Event()
        release_first = threading.Event()
        second_waiting = threading.Event()
        calls = []
        errors = []
        active = 0
        counts = []
        guard = threading.Lock()
        first_clock = ElapsedClock(cut, source=lambda: 0.0)
        take_slot = collector_schedule._take_read_slot

        def observe_slot(db, key, limit):
            slot = take_slot(db, key, limit)
            if slot is None:
                if key == "github":
                    first_waiting.set()
                if key == "proxmox":
                    second_waiting.set()
            return slot

        def poll(key):
            def read(credentials, settings, **kwargs):
                nonlocal active
                with guard:
                    active += 1
                    counts.append(active)
                    calls.append((key, kwargs["now"]))
                try:
                    if key == "websites":
                        first_started.set()
                        if not release_first.wait(10):
                            errors.append("Timed out holding the first read")
                    return Outcome([])
                finally:
                    with guard:
                        active -= 1
            return read

        registry = {key: SimpleNamespace(poll=poll(key)) for key in ("websites", "github", "proxmox")}

        def wake(start, clock):
            db = connections["default"]
            try:
                dispatch_due(db, now=start, environ={}, wall=clock, pause=clock.advance, registry=registry)
            except Exception as exc:
                errors.append(exc)
            finally:
                db.close()

        first = threading.Thread(target=wake, args=(cut, first_clock))
        second = threading.Thread(target=wake, args=(later, ElapsedClock(later, source=lambda: 0.0)))
        with patch.object(collector_schedule, "_take_read_slot", side_effect=observe_slot):
            first.start()
            try:
                self.assertTrue(first_started.wait(5))
                self.assertTrue(first_waiting.wait(5))
                first_clock.advance(6)
                second.start()
                self.assertTrue(second_waiting.wait(5))
                with connection.cursor() as cursor:
                    cursor.execute("SELECT due_at FROM collector_state WHERE integration_key = 'github'")
                    self.assertEqual(cursor.fetchone()[0], cut)
                self.assertEqual(calls, [("websites", cut)])
            finally:
                release_first.set()
                first.join(10)
                if second.ident is not None:
                    second.join(10)

        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        self.assertCountEqual(calls, [("websites", cut), ("github", cut), ("proxmox", later)])
        self.assertEqual(counts, [1, 1, 1])


class HeartbeatSchedulerTests(TestCase):
    def setUp(self):
        self.world = World()
        call_command("seed_collector_config", "--org-node-id", str(self.world.north.pk), verbosity=0)
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)

    def _only(self, key="proxmox"):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                "UPDATE collector_integration SET enabled = true WHERE integration_key = %s", (key,),
            )
            cursor.execute("DELETE FROM collector_state WHERE integration_key = %s", (key,))

    def _cadence(self, key="proxmox"):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT cadence_mode, cadence_seconds, aligned_beat_seconds FROM collector_integration WHERE integration_key = %s",
                (key,),
            )
            return cursor.fetchone()

    def _due(self, key="proxmox"):
        with connection.cursor() as cursor:
            cursor.execute("SELECT due_at, throttle_streak FROM collector_state WHERE integration_key = %s", (key,))
            return cursor.fetchone()

    def test_auto_polls_land_on_the_beat_and_never_go_sub_beat(self):
        self._only()

        calls = {"n": 0}

        def poll(credentials, settings, **kwargs):
            # Every declared dataset, so coverage stays Connected and the partial retry does not pull due_at.
            # Each call is a new observation. This test is the sub-beat guard, not the unchanged-capture rung.
            calls["n"] += 1
            observed = kwargs["now"] + timedelta(microseconds=calls["n"])
            return Outcome([
                Record(dataset, "pve", {"name": "pve", "n": calls["n"]}, observed_at=observed)
                for dataset in proxmox.DATASETS
            ])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        due, _ = self._due()
        self.assertEqual(due, self.now + timedelta(seconds=300))

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 60, cadence_mode = 'auto', aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'proxmox'")
        cycle(connection, now=self.now, environ={}, registry=registry)
        due, _ = self._due()
        self.assertEqual(due, self.now + timedelta(seconds=300))
        self.assertFalse(cycle(
            connection, now=self.now + timedelta(seconds=60), environ={}, registry=registry,
        ))
        self.assertEqual(self._due()[0], due)

    def test_a_throttle_keeps_the_stored_cadence_and_waits_one_beat(self):
        """A 429 records the error and is due on the next beat. The stored cadence stays."""
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 1200 WHERE integration_key = 'proxmox'")
        state = {"throttle": True, "n": 0}

        def poll(credentials, settings, **kwargs):
            if state["throttle"]:
                raise PollError("HTTP_429", retry_after=1)
            # Every dataset stays Connected. A partial result would pull the next due off the beat.
            state["n"] += 1
            observed = kwargs["now"] + timedelta(microseconds=state["n"])
            return Outcome([
                Record(dataset, "pve", {"name": "pve", "n": state["n"]}, observed_at=observed)
                for dataset in proxmox.DATASETS
            ])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        moment = self.now
        backed = []
        for _ in range(4):
            cycle(connection, now=moment, environ={}, registry=registry, completed=lambda: moment)
            backed.append(self._cadence()[1])
            due, streak = self._due()
            self.assertEqual(streak, 0)
            self.assertEqual(due, moment + timedelta(seconds=300))
            moment = due
        self.assertEqual(backed, [1200, 1200, 1200, 1200])

        state["throttle"] = False
        cycle(connection, now=moment, environ={}, registry=registry, completed=lambda: moment)
        self.assertEqual(self._cadence()[0:2], ("auto", 1200))
        self.assertEqual(self._due()[0], moment + timedelta(seconds=300))

    def test_a_manual_pin_survives_restarts_and_a_throttle_floor(self):
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 60
                WHERE integration_key = 'proxmox'
            """)

        def poll(credentials, settings, **kwargs):
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=60))
        self.assertEqual(self._cadence(), ("manual", 60, 300))
        cycle(connection, now=self.now + timedelta(seconds=60), environ={}, registry=registry)
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=120))
        self.assertEqual(self._cadence()[0:2], ("manual", 60))

        def throttled(credentials, settings, **kwargs):
            raise PollError("HTTP_429", retry_after=1399)

        moment = self.now + timedelta(seconds=120)
        cycle(
            connection, now=moment, environ={}, registry={"proxmox": SimpleNamespace(poll=throttled)},
            completed=lambda: moment,
        )
        due, streak = self._due()
        self.assertEqual(due, moment + timedelta(seconds=60))
        self.assertEqual(streak, 0)
        self.assertEqual(self._cadence()[0:2], ("manual", 60))

    def test_a_reset_wait_snaps_to_the_beat_without_moving_the_cadence(self):
        self._only()

        def poll(credentials, settings, **kwargs):
            return Outcome(
                [Record("node_status", "pve", {"name": "pve"})],
                resume_after=1399,
            )

        cycle(
            connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)},
            completed=lambda: self.now,
        )
        due, streak = self._due()
        self.assertGreaterEqual(due, self.now + timedelta(seconds=1399))
        self.assertEqual(due, self.now + timedelta(seconds=1500))
        self.assertEqual(streak, 0)
        self.assertEqual(self._cadence(), ("auto", 300, 300))

    def test_changing_the_beat_rebases_auto_without_rewriting_the_row(self):
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 600, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
        tenancy.save_setting(self.world.acme, tenancy.SYSTEM_HEARTBEAT, "600", actor_id=self.world.olive.pk)

        def poll(credentials, settings, **kwargs):
            raise PollError("HTTP_401")

        cycle(connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)})
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=600))
        self.assertEqual(self._cadence(), ("auto", 600, 300))
        self.assertEqual(tenancy.setting_versions(self.world.acme, tenancy.SYSTEM_HEARTBEAT).count(), 2)

    def test_complete_ditto_captures_tune_and_changes_reset_the_run(self):
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_mode = 'on', capture_pinned = true, capture_set_kind = 'manual',
                    capture_set_by = 'owner', capture_reason = 'test pin', capture_set_at = now()
                WHERE integration_key = 'proxmox'
            """)
        payload = {"name": "pve", "status": "down"}

        def poll(credentials, settings, **kwargs):
            return Outcome([
                Record(dataset, "pve", dict(payload), snapshot=True) for dataset in proxmox.DATASETS
            ])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_mode = 'on', capture_pinned = true,
                    capture_evidence = jsonb_set(capture_evidence, '{samples}', '100')
                WHERE integration_key = 'proxmox'
            """)
        for _ in range(4):
            cycle(connection, now=self._due()[0], environ={}, registry=registry)
            self.assertEqual(self._cadence()[1], 300)

        payload["status"] = "up"
        cycle(connection, now=self._due()[0], environ={}, registry=registry)
        self.assertEqual(self._cadence()[1], 300)
        payload["status"] = "down"
        cycle(connection, now=self._due()[0], environ={}, registry=registry)
        self.assertEqual(self._cadence()[1], 300)

    def test_porkbun_repeated_poll_stages_dittos_and_tunes(self):
        def handler(method, url, kwargs):
            if url.endswith("/domain/listAll"):
                return 200, {"status": "SUCCESS", "domains": [{"domain": "example.test", "notLocal": 0}]}, None
            return 200, {"status": "SUCCESS", "records": [{"type": "A", "name": "example.test", "content": "192.0.2.1"}]}, None

        self._assert_domain_poll_dittos(porkbun, {"PORKBUN_API_KEY": "test-key", "PORKBUN_SECRET_API_KEY": "test-secret"}, handler)

    def test_godaddy_repeated_poll_stages_dittos_and_tunes(self):
        def handler(method, url, kwargs):
            if url.endswith("/v1/domains"):
                return 200, [{"domain": "example.test"}], None
            return 200, [{"type": "A", "name": "@", "data": "192.0.2.1"}], None

        self._assert_domain_poll_dittos(godaddy, {"GODADDY_API_KEY": "test-key", "GODADDY_API_SECRET": "test-secret"}, handler)

    def _assert_domain_poll_dittos(self, poller, credentials, handler):
        key = poller.__name__.rsplit(".", 1)[-1]
        self._only(key)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_mode = 'on', capture_pinned = true, capture_set_kind = 'manual',
                    capture_set_by = 'owner', capture_reason = 'test pin', capture_set_at = now()
                WHERE integration_key = %s
            """, (key,))

        def poll(_credentials, settings, **kwargs):
            outcome, _ = run(poller.poll, credentials, settings, handler, cursor=kwargs["state_cursor"])
            return outcome

        registry = {key: SimpleNamespace(poll=poll)}
        cycle(connection, now=self.now, environ={}, registry=registry)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_evidence = jsonb_set(capture_evidence, '{samples}', '100')
                WHERE integration_key = %s
            """, (key,))

        for _ in range(3):
            at = self._due(key)[0]
            cycle(connection, now=at, environ={}, registry=registry)
            self.assertEqual(self._cadence(key)[1], 300)
            with connection.cursor() as cursor:
                cursor.execute("SELECT consecutive_dittos FROM collector_state WHERE integration_key = %s", (key,))
                self.assertEqual(cursor.fetchone()[0], 0)
                cursor.execute("""
                    SELECT e.dataset, f.marker
                    FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                    WHERE e.integration_key = %s AND f.observed_at = %s AND e.dataset <> '_attempt'
                    ORDER BY e.dataset
                """, (key, at))
                self.assertEqual(cursor.fetchall(), [("dns_record", "ditto"), ("domain", "ditto")])

    def test_config_change_during_credential_resolution_refuses_the_prepared_poll(self):
        self._only()
        calls = []

        def resolve(*args):
            with connection.cursor() as cursor:
                cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key = 'proxmox'")
            return {}

        registry = {"proxmox": SimpleNamespace(poll=lambda *args, **kwargs: calls.append(kwargs["now"]))}
        with patch.object(collector_schedule.vault, "resolve", side_effect=resolve):
            cycle(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual(calls, [])
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'proxmox'")
            self.assertEqual(cursor.fetchone()[0], 0)

    def test_stored_mark_blocks_the_early_side_of_the_window(self):
        self._only()
        self._remember("proxmox", self.now)
        calls = []
        registry = {"proxmox": SimpleNamespace(poll=lambda *args, **kwargs: calls.append(kwargs["now"]) or Outcome([]))}
        cycle(connection, now=self.now - timedelta(seconds=1), environ={}, registry=registry)
        self.assertEqual(calls, [])
        cycle(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual(calls, [self.now])

    def test_a_pending_deadline_moves_when_the_cadence_changes(self):
        """The sidecar's 60s pin replaces a deadline that was already stored."""
        self._only()
        old_due = self.now + timedelta(seconds=3000)
        self._remember("proxmox", old_due)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 3000, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
            data={"department": "operations", "cadence_seconds": "60"},
        )
        self.assertEqual(self._cadence()[0:2], ("manual", 60))
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=60))

        held = self.now + timedelta(seconds=4000)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_state
                SET due_at = %s, cadence_anchor = NULL, paced_continuation = true, throttle_streak = 0
                WHERE integration_key = 'proxmox'
            """, (held,))
        change_partner(
            actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
            data={"department": "operations", "cadence_seconds": "30"},
        )
        self.assertEqual(self._cadence()[0:2], ("manual", 30))
        self.assertEqual(self._due()[0], held)

    def test_a_pending_deadline_moves_when_the_beat_changes(self):
        self._only()
        self._remember("proxmox", self.now + timedelta(seconds=600))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 600, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        server_due = self.now + timedelta(seconds=5000)
        self._remember("github", server_due, waiting=True)
        set_system_beat(actor=self.world.olive, tenant=self.world.acme, seconds="600")
        self.assertEqual(self._cadence(), ("auto", 600, 300))
        self.assertEqual(self._due(), (self.now + timedelta(seconds=600), 0))
        with connection.cursor() as cursor:
            cursor.execute("SELECT due_at, paced_continuation FROM collector_state WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone(), (snap_up(server_due, 600), True))

    def test_dispatch_keeps_a_90_second_pin_and_a_90_second_beat(self):
        """The minute wake waits. Neither interval is rounded out to two minutes."""
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 90
                WHERE integration_key = 'proxmox'
            """)
        manual = self._drive(self.now, (0, 60, 120, 180))
        self.assertEqual(manual, [
            self.now,
            self.now + timedelta(seconds=90),
            self.now + timedelta(seconds=180),
        ])

        tenancy.save_setting(self.world.acme, tenancy.SYSTEM_HEARTBEAT, "90", actor_id=self.world.olive.pk)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 300, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'proxmox'")
        auto = self._drive(self.now, (60, 120, 180))
        self.assertEqual(auto, [
            self.now + timedelta(seconds=90),
            self.now + timedelta(seconds=180),
        ])

    def test_a_poll_commits_under_the_collector_role_without_rewriting_cadence(self):
        """The worker can finish a poll. It cannot disable the row, and it does not rewrite the cadence."""
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 600 WHERE integration_key = 'proxmox'")
        role = _ensure_collector_role()
        self.assertFalse(role)
        with connection.cursor() as cursor:
            cursor.execute("SAVEPOINT collector_role")
        try:
            with connection.cursor() as cursor:
                _grant_collector(cursor)
                cursor.execute("GRANT agora_collector TO CURRENT_USER")
                cursor.execute("SET ROLE agora_collector")
            with self.assertRaises(ProgrammingError):
                with transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "UPDATE collector_integration SET enabled = false WHERE integration_key = 'proxmox'",
                        )
            moment = self.now

            def throttled(credentials, settings, **kwargs):
                raise PollError("HTTP_429", retry_after=1)

            dispatch_due(
                connection, now=moment, environ={}, pause=lambda seconds: None,
                registry={"proxmox": SimpleNamespace(poll=throttled)}, completed=lambda: moment,
            )
            self.assertEqual(self._cadence()[0:2], ("auto", 600))
            due, streak = self._due()
            self.assertEqual(due, moment + timedelta(seconds=300))
            self.assertEqual(streak, 0)
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT count(*) FROM facts_fact AS fact
                    JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                    WHERE endpoint.integration_key = 'proxmox' AND fact.state = 'failed'
                """)
                self.assertEqual(cursor.fetchone()[0], 1)

            def settled(credentials, settings, **kwargs):
                return Outcome([Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS])

            dispatch_due(
                connection, now=due, environ={}, pause=lambda seconds: None,
                registry={"proxmox": SimpleNamespace(poll=settled)}, completed=lambda: due,
            )
            self.assertEqual(self._cadence()[0:2], ("auto", 600))
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT count(*) FROM facts_fact AS fact
                    JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                    WHERE endpoint.integration_key = 'proxmox' AND fact.state = 'settled'
                """)
                self.assertGreater(cursor.fetchone()[0], 0)
        finally:
            with connection.cursor() as cursor:
                cursor.execute("ROLLBACK TO SAVEPOINT collector_role")

    def test_the_web_role_rebases_an_existing_deadline_and_keeps_a_server_wait(self):
        """The sidecar runs as agora_app. SELECT on collector_state is not enough to move due_at."""
        self._only()
        self._remember("proxmox", self.now + timedelta(seconds=600))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 600, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        server_due = self.now + timedelta(seconds=5000)
        self._remember("github", server_due, waiting=True)
        role = _ensure_collector_role("agora_app")
        self.assertFalse(role)
        versions = tenancy.setting_versions(self.world.acme, tenancy.SYSTEM_HEARTBEAT).count()
        with connection.cursor() as cursor:
            cursor.execute("SAVEPOINT web_role")
        try:
            with connection.cursor() as cursor:
                _grant_role(cursor, "agora_app")
                cursor.execute("GRANT agora_app TO CURRENT_USER")
                cursor.execute("SET LOCAL ROLE agora_app")
            set_system_beat(actor=self.world.olive, tenant=self.world.acme, seconds="600")
            self.assertEqual(
                tenancy.setting_versions(self.world.acme, tenancy.SYSTEM_HEARTBEAT).count(),
                versions + 1,
            )
            self.assertEqual(self._cadence(), ("auto", 600, 300))
            self.assertEqual(self._due(), (self.now + timedelta(seconds=600), 0))
            self._assert_server_wait("github", snap_up(server_due, 600))
            change_partner(
                actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
                data={"department": "operations", "cadence_seconds": "60"},
            )
            self.assertEqual(self._cadence()[0:2], ("manual", 60))
            self.assertEqual(self._due()[0], self.now + timedelta(seconds=60))
            self._assert_server_wait("github", snap_up(server_due, 600))
            with connection.cursor() as cursor:
                cursor.execute("SAVEPOINT deadline_only")
                with self.assertRaises(ProgrammingError):
                    cursor.execute(
                        "UPDATE collector_state SET consecutive_failures = 1 WHERE integration_key = 'proxmox'",
                    )
                cursor.execute("ROLLBACK TO SAVEPOINT deadline_only")
        finally:
            with connection.cursor() as cursor:
                cursor.execute("ROLLBACK TO SAVEPOINT web_role")

    def test_an_in_flight_finish_keeps_the_saved_clock(self):
        """A poll that started on the old clock cannot put that deadline back."""
        self._only()
        self._remember("proxmox", self.now)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'auto', cadence_seconds = 3000, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute(
                "UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'",
                (self.now,),
            )
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        server_due = self.now + timedelta(seconds=5000)
        self._remember("github", server_due, waiting=True)

        def poll(credentials, settings, **kwargs):
            change_partner(
                actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
                data={"department": "operations", "cadence_seconds": "60"},
            )
            return Outcome([Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS])

        cycle(connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)})
        self.assertEqual(self._cadence()[0:2], ("manual", 60))
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=60))
        self._assert_server_wait("github", server_due)

    def test_an_in_flight_throttle_uses_the_saved_beat(self):
        self._only()
        self._remember("proxmox", self.now)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_state SET due_at = %s, paced_continuation = false WHERE integration_key = 'proxmox'",
                (self.now,),
            )
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        server_due = self.now + timedelta(seconds=5000)
        self._remember("github", server_due, waiting=True)

        def poll(credentials, settings, **kwargs):
            set_system_beat(actor=self.world.olive, tenant=self.world.acme, seconds="600")
            raise PollError("HTTP_429", retry_after=10)

        cycle(
            connection, now=self.now, environ={}, registry={"proxmox": SimpleNamespace(poll=poll)},
            completed=lambda: self.now,
        )
        due, streak = self._due()
        # The saved beat is 600s. A 429 takes that next beat and does not start a streak.
        self.assertEqual(due, self.now + timedelta(seconds=600))
        self.assertEqual(streak, 0)
        self.assertEqual(self._cadence(), ("auto", 300, 300))
        self._assert_server_wait("github", snap_up(server_due, 600))

    def test_an_auto_poll_starts_on_the_boundary_and_a_slow_poll_shortens_the_next_wait(self):
        """The deployed 300s beat. The wake is ten seconds early.

        The first wait is five seconds. Warming credentials takes three more,
        leaving two seconds until the stored mark. After the 20s poll finishes,
        the 90s pin is due in 20s.
        """
        wake = datetime(2026, 12, 21, 12, 4, 50, tzinfo=timezone.utc)
        auto_due = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        pin_due = datetime(2026, 12, 21, 12, 5, 40, tzinfo=timezone.utc)
        self._enable(("proxmox", "github"))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 90
                WHERE integration_key = 'github'
            """)
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s), ('github', %s)",
                (auto_due, pin_due),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        slept = []
        seen = self._watching(clock)

        real_resolve = collector_schedule.vault.resolve

        def resolving(conn, key, names, environ):
            if key == "proxmox":
                clock.advance(3)
            return real_resolve(conn, key, names, environ)

        with patch("apps.commondata.collector.schedule.vault.resolve", side_effect=resolving):
            dispatch_due(
                connection, now=wake, environ={}, wall=clock, pause=lambda seconds: slept.append(seconds),
                registry={
                    "proxmox": SimpleNamespace(poll=seen("proxmox", 20)),
                    "github": SimpleNamespace(poll=seen("github", 0)),
                },
            )
        asked = auto_due
        self.assertEqual(seen.rows, [
            ("proxmox", auto_due, asked, auto_due),
            ("github", pin_due, pin_due, pin_due),
        ])
        self.assertEqual(slept, [5.0, 2.0, 20.0])
        self.assertEqual(self._run("proxmox"), (asked, asked + timedelta(seconds=20)))
        self.assertEqual(self._run("github"), (pin_due, pin_due))
        self.assertEqual(self._due("proxmox")[0], datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc))
        self.assertEqual(self._due("github")[0], pin_due + timedelta(seconds=90))

    def test_integrations_due_together_start_on_the_boundary(self):
        """Two auto rows share 12:05:00. A slow first poll does not move the other off it.

        Both poll functions are entered while the clock still reads that boundary.
        Each run starts there. The next deadline for each is the following boundary.
        """
        wake = datetime(2026, 12, 21, 12, 4, 50, tzinfo=timezone.utc)
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._enable(("github", "proxmox"))
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('github', %s), ('proxmox', %s)",
                (cut, cut),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        entered = []
        overlapped = {}
        resolved = []

        real_resolve = collector_schedule.vault.resolve

        def resolving(conn, key, names, environ):
            resolved.append((key, clock()))
            clock.advance(3)
            return real_resolve(conn, key, names, environ)

        def make(key, burn):
            def poll(credentials, settings, **kwargs):
                entered.append((key, kwargs["now"], clock()))
                if burn:
                    limit = time.monotonic() + 2
                    while not any(item[0] == "proxmox" for item in entered) and time.monotonic() < limit:
                        time.sleep(0.01)
                    overlapped["slow"] = any(item[0] == "proxmox" for item in entered)
                    clock.advance(burn)
                scope = {"account": "junglestem"} if key == "github" else None
                datasets = github.DATASETS if key == "github" else proxmox.DATASETS
                return Outcome([
                    Record(dataset, "item", {"name": "item"}, scope=scope) for dataset in datasets
                ])
            return poll

        with patch("apps.commondata.collector.schedule.vault.resolve", side_effect=resolving):
            dispatch_due(
                connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
                registry={
                    "github": SimpleNamespace(poll=make("github", 20)),
                    "proxmox": SimpleNamespace(poll=make("proxmox", 0)),
                },
            )
        self.assertEqual([item[0] for item in resolved], ["github", "proxmox"])
        self.assertTrue(all(at < cut for _, at in resolved))
        self.assertEqual(sorted(item[0] for item in entered), ["github", "proxmox"])
        for _key, invoked, wall in entered:
            self.assertEqual(invoked, cut)
            self.assertLessEqual(abs((wall - cut).total_seconds()), 5)
        self.assertTrue(overlapped.get("slow"))
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        for key in ("github", "proxmox"):
            started, finished = self._run(key)
            self.assertLessEqual(abs((started - cut).total_seconds()), 5)
            self.assertGreaterEqual(finished, started)
            self.assertEqual(self._due(key)[0], nxt)

    def test_websites_settles_while_a_slow_read_on_the_same_mark_is_active(self):
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._enable(("github", "websites", "proxmox"))
        set_max_threads(actor=self.world.olive, tenant=self.world.acme, value="2")
        clock = ElapsedClock(cut, source=lambda: 0.0)
        launched = []
        github_started = threading.Event()
        next_started = threading.Event()
        checks = []

        def websites_poll(credentials, settings, **kwargs):
            launched.append("websites")
            checks.append(github_started.wait(5))
            # Hold both slots until the next beat, then release just this one.
            clock.advance(301)
            return Outcome([
                Record(dataset, "junglestem-com", {"state": "up", "latency_ms": 180, "detail": "status 200"},
                       observed_at=cut, snapshot=True)
                for dataset in ("dns", "tls", "http", "app", "verdict")
            ])

        def github_poll(credentials, settings, **kwargs):
            launched.append("github")
            github_started.set()
            checks.append(next_started.wait(5))
            return Outcome([])

        def proxmox_poll(credentials, settings, **kwargs):
            launched.append("proxmox")
            checks.append(kwargs["now"] == cut)
            next_started.set()
            return Outcome([])

        dispatch_due(
            connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={
                "github": SimpleNamespace(poll=github_poll),
                "proxmox": SimpleNamespace(poll=proxmox_poll),
                "websites": SimpleNamespace(poll=websites_poll),
            },
        )
        self.assertEqual(launched, ["websites", "github", "proxmox"])
        self.assertEqual(checks, [True, True, True])
        start, finish = self._run("websites")
        self.assertEqual(start, cut)
        self.assertEqual(self._staged("websites"), 5)
        self.assertGreaterEqual(self._run("proxmox")[0], cut + timedelta(seconds=301))
        self.assertLessEqual(finish, self._run("github")[1])

    def test_single_slot_runs_the_custom_order_serially(self):
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._enable(("github", "websites", "proxmox"))
        set_max_threads(actor=self.world.olive, tenant=self.world.acme, value="1")
        order = ["proxmox", "github", "websites"]
        remaining = [key for key in DEFAULT_RUN_ORDER if key not in order]
        set_run_order(actor=self.world.olive, tenant=self.world.acme, keys=order + remaining)
        clock = ElapsedClock(cut, source=lambda: 0.0)
        calls = []

        def poll(key):
            def read(credentials, settings, **kwargs):
                calls.append((key, "start"))
                clock.advance(301)
                calls.append((key, "finish"))
                return Outcome([])
            return read

        dispatch_due(
            connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={key: SimpleNamespace(poll=poll(key)) for key in order},
        )
        self.assertEqual(calls, [(key, step) for key in order for step in ("start", "finish")])

    def test_a_later_slot_can_free_before_the_first_read_returns(self):
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._enable(("github", "proxmox", "websites"))
        set_max_threads(actor=self.world.olive, tenant=self.world.acme, value="2")
        clock = ElapsedClock(cut, source=lambda: 0.0)
        last_started = threading.Event()
        overlap = []

        def slow(credentials, settings, **kwargs):
            overlap.append(last_started.wait(5))
            return Outcome([])

        def fast(credentials, settings, **kwargs):
            return Outcome([])

        def last(credentials, settings, **kwargs):
            last_started.set()
            return Outcome([])

        dispatch_due(
            connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={
                "websites": SimpleNamespace(poll=slow),
                "github": SimpleNamespace(poll=fast),
                "proxmox": SimpleNamespace(poll=last),
            },
        )
        self.assertEqual(overlap, [True])

    def test_an_end_of_wake_boundary_survives_a_late_wakeup(self):
        """The beat on the wake's last instant is taken when sleep returns a little late.

        The clock moves by the time actually slept, plus a few milliseconds. A frozen
        clock that lands on the instant does not show this path.
        """
        wake = datetime(2026, 12, 21, 12, 4, tzinfo=timezone.utc)
        boundary = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (boundary,),
            )
        elapsed = {"at": 0.0}

        def source():
            return elapsed["at"]

        def pause(seconds):
            elapsed["at"] += seconds + 0.02

        clock = ElapsedClock(wake, source=source)
        seen = []

        def poll(credentials, settings, **kwargs):
            seen.append((kwargs["now"], clock()))
            return Outcome([Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS])

        dispatch_due(
            connection, now=wake, environ={}, wall=clock, pause=pause,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        invoked, wall = seen[0]
        self.assertEqual(invoked, boundary)
        self.assertGreater(wall, boundary)
        self.assertLess(wall, boundary + timedelta(seconds=1))
        self.assertEqual(wall.replace(microsecond=0), boundary)
        started, finished = self._run("proxmox")
        self.assertEqual(started, wall)
        self.assertEqual(started.replace(microsecond=0), boundary)
        self.assertGreaterEqual(finished, started)
        self.assertEqual(self._due()[0], datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc))

    def test_a_missed_auto_boundary_waits_for_the_next_one(self):
        """An ask more than five seconds after 12:05 does not start that poll.

        The next cut is 12:10:00. A wake that can reach 12:10 sleeps until it
        and invokes the poll there. A wake at 12:11 with an older deadline does
        not start off the grid either. The keeper also remembers the spent
        12:10 mark when the stored deadline is moved back.
        """
        missed = datetime(2026, 12, 21, 12, 5, 6, tzinfo=timezone.utc)
        boundary = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (boundary,),
            )
        clock = ElapsedClock(missed, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=missed, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(self._due()[0], nxt)

        reach = datetime(2026, 12, 21, 12, 9, 30, tzinfo=timezone.utc)
        clock = ElapsedClock(reach, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=reach, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [("proxmox", nxt, nxt, nxt)])
        self.assertEqual(self._run("proxmox"), (nxt, nxt))
        self.assertEqual(self._due()[0], datetime(2026, 12, 21, 12, 15, tzinfo=timezone.utc))

        late = datetime(2026, 12, 21, 12, 11, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_run WHERE integration_key = 'proxmox'")
            cursor.execute(
                "UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'",
                (datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),),
            )
        clock = ElapsedClock(late, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=late, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [])
        self.assertEqual(self._due()[0], datetime(2026, 12, 21, 12, 15, tzinfo=timezone.utc))

        landed = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_state SET due_at = %s WHERE integration_key = 'proxmox'",
                (datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc),),
            )
        clock = ElapsedClock(landed, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=landed, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [])
        self.assertIsNone(self._run("proxmox"))

    def test_a_missed_server_wait_moves_to_the_next_boundary(self):
        """A snapped floor is a beat. Six seconds later does not poll it, and the flag stays set."""
        boundary = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        missed = boundary + timedelta(seconds=6)
        self._only()
        self._remember("proxmox", boundary, waiting=True)
        clock = ElapsedClock(missed, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=missed, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [])
        self._assert_server_wait("proxmox", boundary + timedelta(seconds=300))

    def test_a_partial_retry_still_runs_off_the_beat(self):
        self._only()
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([Record(proxmox.DATASETS[0], "pve", {"name": "pve"})])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        dispatch_due(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual(self._due()[0], self.now + timedelta(seconds=60))
        retry = self.now + timedelta(seconds=60)
        dispatch_due(
            connection, now=retry, environ={}, registry=registry,
            wall=ElapsedClock(retry, source=lambda: 0.0), pause=lambda seconds: None,
        )
        self.assertEqual(calls, [self.now, retry])

    def test_a_late_manual_pin_keeps_its_phase(self):
        due = datetime(2026, 12, 21, 12, 1, 30, tzinfo=timezone.utc)
        wake = due + timedelta(seconds=2)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 90
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (due,),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [("proxmox", due, wake, due)])
        self.assertEqual(self._run("proxmox"), (wake, wake))
        self.assertEqual(self._due()[0], due + timedelta(seconds=90))

    def test_an_ordinary_legacy_deadline_runs_on_the_nearest_beat(self):
        """A 12:05:02 deadline left by the previous scheduler is polled at 12:05:00."""
        wake = datetime(2026, 12, 21, 12, 4, 50, tzinfo=timezone.utc)
        legacy = datetime(2026, 12, 21, 12, 5, 2, tzinfo=timezone.utc)
        boundary = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at, cadence_anchor) VALUES ('proxmox', %s, %s)",
                (legacy, legacy),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        seen = self._watching(clock)
        dispatch_due(
            connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows[0][0], "proxmox")
        self.assertEqual(seen.rows[0][1], boundary)
        self.assertEqual(seen.rows[0][3], boundary)
        self.assertLessEqual(abs((seen.rows[0][2] - boundary).total_seconds()), 5)
        started, _finished = self._run("proxmox")
        self.assertLessEqual(abs((started - boundary).total_seconds()), 5)
        self.assertEqual(self._due()[0], datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc))

    def test_a_legacy_wake_moves_ordinary_and_reset_deadlines_and_keeps_a_partial(self):
        """12:05:06 does not poll the old ordinary row or shorten a server wait.

        The ordinary deadline and the active reset both land on 12:10:00. The
        partial retry at 12:05:30 still runs.
        """
        wake = datetime(2026, 12, 21, 12, 5, 6, tzinfo=timezone.utc)
        reset = datetime(2026, 12, 21, 12, 7, 13, tzinfo=timezone.utc)
        partial = datetime(2026, 12, 21, 12, 5, 30, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._enable(("proxmox", "github", "homeassistant"))
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (wake,),
            )
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, paced_continuation)
                VALUES ('github', %s, true)
            """, (reset,))
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, partial_retries)
                VALUES ('homeassistant', %s, 1)
            """, (partial,))
        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([])

        clock = ElapsedClock(wake, source=lambda: 0.0)
        dispatch_due(
            connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"homeassistant": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [partial])
        self.assertIsNone(self._run("proxmox"))
        self.assertIsNone(self._run("github"))
        self.assertEqual(self._due("proxmox")[0], nxt)
        self._assert_server_wait("github", nxt)

    def test_a_cycle_load_that_crosses_the_boundary_second_waits_until_the_next_beat(self):
        """The dispatcher selected 12:05:00. Reading the cycle returns six seconds later.

        That is outside the mark's window. Nothing is invoked until the following
        boundary, 12:10:00. The guard is still the clock read after the load.
        """
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (cut,),
            )
        clock = ElapsedClock(cut, source=lambda: 0.0)
        calls = []

        class _Crossing:
            """Advance the wake clock while ``cycle`` loads its rows."""

            def __init__(self, inner, clock):
                self._inner = inner
                self._clock = clock
                self.alias = inner.alias

            def cursor(self):
                return _CrossingCursor(self._inner.cursor(), self._clock)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        class _CrossingCursor:
            def __init__(self, inner, clock):
                self._inner = inner
                self._clock = clock

            def execute(self, query, params=None):
                self._inner.execute(query) if params is None else self._inner.execute(query, params)
                if isinstance(query, str) and "aligned_beat_seconds" in query:
                    self._clock.advance(6)

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self._inner.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS])

        dispatch_due(
            _Crossing(connection, clock), now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(self._due()[0], nxt)

        reach = nxt - timedelta(seconds=30)
        later = ElapsedClock(reach, source=lambda: 0.0)
        seen = self._watching(later)
        dispatch_due(
            connection, now=reach, environ={}, wall=later, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=seen("proxmox", 0))},
        )
        self.assertEqual(seen.rows, [("proxmox", nxt, nxt, nxt)])
        self.assertEqual(self._run("proxmox"), (nxt, nxt))

    def test_a_dispatch_lock_that_crosses_the_boundary_second_uses_the_production_clock(self):
        """The tick is 12:05:00.800. The advisory lock itself takes six seconds.

        ``dispatch_due`` builds the production ``ElapsedClock``. The cycle-load
        regression advances an injected clock later, during the row read. This
        one moves the monotonic source while the lock is taken, before
        ``running`` is called. The ask is outside the 12:05 window, so that
        cut is refused and the next poll is 12:10.
        """
        tick = datetime(2026, 12, 21, 12, 5, 0, 800000, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (tick.replace(microsecond=0),),
            )
        mono = {"at": 5000.0, "burned": False}

        def source():
            return mono["at"]

        class _Lock:
            def __init__(self, inner):
                self._inner = inner
                self.alias = inner.alias

            def cursor(self):
                return _LockCursor(self._inner.cursor())

            def __getattr__(self, name):
                return getattr(self._inner, name)

        class _LockCursor:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, query, params=None):
                if params is None:
                    self._inner.execute(query)
                else:
                    self._inner.execute(query, params)
                if not mono["burned"] and isinstance(query, str) and "pg_try_advisory_lock" in query:
                    mono["at"] += 6
                    mono["burned"] = True

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self._inner.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([])

        with patch("apps.commondata.collector.dispatch.time.monotonic", source):
            dispatch_due(
                _Lock(connection), now=tick, environ={}, pause=lambda seconds: None,
                registry={"proxmox": SimpleNamespace(poll=poll)},
            )
        self.assertTrue(mono["burned"])
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(self._due()[0], nxt)

    def test_staggered_cohort_entries_keep_the_cut_and_defer_the_late_member(self):
        """Two auto polls enter on 12:05 at their own times. QuickBooks is later.

        Thread startup crosses the second after proxmox is in and before QuickBooks
        runs on the caller connection. GitHub and Proxmox still run. QuickBooks is
        the only one deferred, and the two starts are not one shared timestamp.
        """
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        wake = cut
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._enable(("github", "proxmox", "quickbooks"))
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO collector_state (integration_key, due_at)
                VALUES ('github', %s), ('proxmox', %s), ('quickbooks', %s)
                """,
                (cut, cut, cut),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        entered = []
        github_in = threading.Event()
        proxmox_in = threading.Event()
        real_start = threading.Thread.start

        def start(self):
            if self.name.endswith("github"):
                clock.advance(0.25)
                return real_start(self)
            if self.name.endswith("proxmox"):
                if not github_in.wait(2):
                    raise AssertionError("github was not invoked")
                clock.advance(0.25)
                real_start(self)
                if not proxmox_in.wait(2):
                    raise AssertionError("proxmox was not invoked")
                clock.advance(5)
                return None
            return real_start(self)

        def make(key, event):
            def poll(credentials, settings, **kwargs):
                entered.append((key, kwargs["now"], clock()))
                event.set()
                scope = {"account": "junglestem"} if key == "github" else None
                datasets = github.DATASETS if key == "github" else proxmox.DATASETS
                return Outcome([
                    Record(dataset, "item", {"name": "item"}, scope=scope) for dataset in datasets
                ])
            return poll

        def quickbooks(credentials, settings, **kwargs):
            entered.append(("quickbooks", kwargs["now"], clock()))
            return Outcome([])

        with patch("apps.commondata.collector.schedule.threading.Thread.start", start):
            dispatch_due(
                connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
                registry={
                    "github": SimpleNamespace(poll=make("github", github_in)),
                    "proxmox": SimpleNamespace(poll=make("proxmox", proxmox_in)),
                    "quickbooks": SimpleNamespace(poll=quickbooks),
                },
            )
        self.assertEqual([item[0] for item in entered], ["github", "proxmox"])
        self.assertEqual(entered[0][1], cut)
        self.assertEqual(entered[1][1], cut)
        self.assertEqual(self._run("github")[0], cut + timedelta(microseconds=250000))
        self.assertEqual(self._run("proxmox")[0], cut + timedelta(microseconds=500000))
        self.assertNotEqual(self._run("github")[0], self._run("proxmox")[0])
        self.assertIsNone(self._run("quickbooks"))
        for key in ("github", "proxmox", "quickbooks"):
            self.assertEqual(self._due(key)[0], nxt)

    def test_a_new_auto_integration_takes_its_first_poll_on_the_beat(self):
        """No stored deadline. The tick is 12:05:00.800, inside the 300s boundary.

        The first deadline is that boundary, stored before the poll. The poll
        clock is 12:05:00. The enablement instant is not the due time. The next
        poll is 12:10:00.
        """
        tick = datetime(2026, 12, 21, 12, 5, 0, 800000, tzinfo=timezone.utc)
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        clock = ElapsedClock(tick, source=lambda: 0.0)
        armed = []
        calls = []

        def poll(credentials, settings, **kwargs):
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT due_at FROM collector_state WHERE integration_key = 'proxmox'",
                )
                armed.append(cursor.fetchone()[0])
            calls.append(kwargs["now"])
            return Outcome([
                Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS
            ])

        dispatch_due(
            connection, now=tick, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(armed, [cut])
        self.assertEqual(calls, [cut])
        started, finished = self._run("proxmox")
        self.assertEqual(started.replace(microsecond=0), cut)
        self.assertEqual(started, tick)
        self.assertGreaterEqual(finished, started)
        self.assertEqual(self._due()[0], nxt)

    def test_a_new_auto_integration_that_leaves_its_first_second_waits(self):
        """No stored deadline. The tick is 12:05:00.800. Loading the cycle takes six seconds.

        The ask was inside the 12:05 window. The guard, after that load, is not.
        Nothing is called. The deadline stored then is the next boundary, 12:10:00.
        """
        tick = datetime(2026, 12, 21, 12, 5, 0, 800000, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        clock = ElapsedClock(tick, source=lambda: 0.0)
        burned = {"done": False}

        class _Crossing:
            def __init__(self, inner):
                self._inner = inner
                self.alias = inner.alias

            def cursor(self):
                return _CrossingCursor(self._inner.cursor())

            def __getattr__(self, name):
                return getattr(self._inner, name)

        class _CrossingCursor:
            def __init__(self, inner):
                self._inner = inner

            def execute(self, query, params=None):
                self._inner.execute(query) if params is None else self._inner.execute(query, params)
                if (
                    not burned["done"]
                    and isinstance(query, str)
                    and "consecutive_failures" in query
                    and "aligned_beat_seconds" in query
                ):
                    clock.advance(6)
                    burned["done"] = True

            def __enter__(self):
                self._inner.__enter__()
                return self

            def __exit__(self, *exc):
                return self._inner.__exit__(*exc)

            def __getattr__(self, name):
                return getattr(self._inner, name)

        calls = []

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([])

        dispatch_due(
            _Crossing(connection), now=tick, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertTrue(burned["done"])
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(self._due()[0], nxt)

    def test_an_auto_row_enabled_mid_wake_with_no_deadline_calls_on_the_beat(self):
        """Proxmox is enabled between beats, with no stored deadline.

        The wake cannot reach the next mark, so nothing is called and no
        deadline is written. The following wake's ask lands on 12:10 and that
        is the poll clock. A second wake on the same mark does not call again.
        """
        cut = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        wake = datetime(2026, 12, 21, 12, 7, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'proxmox'")
        calls = []
        enabled = {"done": False}

        def pause(seconds):
            if not enabled["done"]:
                enabled["done"] = True
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE collector_integration SET enabled = true WHERE integration_key = 'proxmox'",
                    )

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([
                Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS
            ])

        clock = ElapsedClock(wake, source=lambda: 0.0)
        dispatch_due(
            connection, now=wake, environ={}, wall=clock, pause=pause,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertTrue(enabled["done"])
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertIsNone(self._due("proxmox"))

        later = ElapsedClock(cut - timedelta(seconds=20), source=lambda: 0.0)
        dispatch_due(
            connection, now=cut - timedelta(seconds=20), environ={}, wall=later,
            pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [cut])
        started, _finished = self._run("proxmox")
        self.assertEqual(started, cut)
        self.assertEqual(self._due("proxmox")[0], cut + timedelta(seconds=300))

        again = ElapsedClock(cut, source=lambda: 0.0)
        dispatch_due(
            connection, now=cut, environ={}, wall=again, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [cut])

    def test_an_ask_one_and_five_seconds_late_fires_that_mark(self):
        """A late ask still belongs to the mark it missed by at most five seconds.

        One second late and five seconds late each fire for 12:05, not for 12:10.
        Six seconds late does not. A two-times row and a server wait fire only
        on their own marks.
        """
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)

        seq = {"n": 0}

        def poll(credentials, settings, **kwargs):
            seq["n"] += 1
            calls.append(kwargs["now"])
            # A new observation each time, so a later lateness case is not an unchanged-capture back-off.
            observed = kwargs["now"] + timedelta(microseconds=seq["n"])
            return Outcome([
                Record(dataset, "pve", {"name": "pve", "n": seq["n"]}, observed_at=observed)
                for dataset in proxmox.DATASETS
            ])

        for late in (1, 5):
            with self.subTest(late=late):
                calls = []
                self._only()
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                        (cut,),
                    )
                wake = cut + timedelta(seconds=late)
                clock = ElapsedClock(wake, source=lambda: 0.0)
                dispatch_due(
                    connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
                    registry={"proxmox": SimpleNamespace(poll=poll)},
                )
                self.assertEqual(calls, [cut])
                self.assertEqual(self._due()[0], nxt)

        calls = []
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (cut,),
            )
        late = cut + timedelta(seconds=6)
        clock = ElapsedClock(late, source=lambda: 0.0)
        dispatch_due(
            connection, now=late, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [])
        self.assertEqual(self._due()[0], nxt)

        calls = []
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 600, aligned_beat_seconds = 300
                WHERE integration_key = 'proxmox'
            """)
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (nxt,),
            )
        clock = ElapsedClock(cut, source=lambda: 0.0)
        dispatch_due(
            connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [])
        clock = ElapsedClock(nxt, source=lambda: 0.0)
        dispatch_due(
            connection, now=nxt, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [nxt])

        calls = []
        self._only()
        self._remember("proxmox", nxt, waiting=True)
        clock = ElapsedClock(cut, source=lambda: 0.0)
        dispatch_due(
            connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [])
        self._assert_server_wait("proxmox", nxt)
        clock = ElapsedClock(nxt + timedelta(seconds=1), source=lambda: 0.0)
        dispatch_due(
            connection, now=nxt + timedelta(seconds=1), environ={}, wall=clock,
            pause=lambda seconds: None,
            registry={"proxmox": SimpleNamespace(poll=poll)},
        )
        self.assertEqual(calls, [nxt])

    def test_signature_preparation_past_the_cut_defers_that_cohort_member(self):
        """Two auto rows share 12:05. Proxmox's signature inspection leaves the window.

        GitHub is invoked on the cut. Inspecting Proxmox's signature then moves
        the clock more than five seconds past the mark. The guard after that
        preparation defers Proxmox. Its poll is not called. Both next deadlines
        are 12:10.
        """
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._enable(("github", "proxmox"))
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO collector_state (integration_key, due_at)
                VALUES ('github', %s), ('proxmox', %s)
                """,
                (cut, cut),
            )
        mono = {"at": 0.0}

        def source():
            return mono["at"]

        clock = ElapsedClock(cut, source=source)
        entered = []
        finished_names = set()
        real_start = threading.Thread.start
        real_join = threading.Thread.join

        def start(self):
            if str(self.name).startswith("collector-"):
                self._target(*self._args, **(self._kwargs or {}))
                finished_names.add(self.name)
                return None
            return real_start(self)

        def join(self, timeout=None):
            if str(self.name) in finished_names:
                return None
            return real_join(self, timeout)

        def github_poll(credentials, settings, **kwargs):
            entered.append(("github", kwargs["now"], clock()))
            mono["at"] = 0.999990
            return Outcome([
                Record(dataset, "item", {"name": "item"}, scope={"account": "junglestem"})
                for dataset in github.DATASETS
            ])

        def proxmox_poll(credentials, settings, **kwargs):
            entered.append(("proxmox", kwargs["now"], clock()))
            return Outcome([
                Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS
            ])

        real_signature = collector_schedule.inspect.signature

        def signature(func):
            bound = real_signature(func)
            if func is proxmox_poll:
                mono["at"] = 5.000040
            return bound

        with (
            patch("apps.commondata.collector.schedule.threading.Thread.start", start),
            patch("apps.commondata.collector.schedule.threading.Thread.join", join),
            patch("apps.commondata.collector.schedule.inspect.signature", signature),
        ):
            dispatch_due(
                connection, now=cut, environ={}, wall=clock, pause=lambda seconds: None,
                registry={
                    "github": SimpleNamespace(poll=github_poll),
                    "proxmox": SimpleNamespace(poll=proxmox_poll),
                },
            )
        self.assertEqual([item[0] for item in entered], ["github"])
        self.assertEqual(entered[0][1], cut)
        self.assertEqual(entered[0][2].replace(microsecond=0), cut)
        self.assertEqual(self._run("github")[0].replace(microsecond=0), cut)
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(mono["at"], 5.000040)
        for key in ("github", "proxmox"):
            self.assertEqual(self._due(key)[0], nxt)

    def test_start_bookkeeping_past_the_cut_does_not_spend_the_mark(self):
        cut = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = cut + timedelta(minutes=5)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (cut,),
            )
        clock = ElapsedClock(cut, source=lambda: 0.0)
        clock.advance(4.95)
        calls = []
        real_record = collector_schedule._record_mark

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([])

        def record_mark(*args):
            signature.assert_any_call(poll)
            real_record(*args)
            clock.advance(0.1)

        with (
            patch.object(collector_schedule.inspect, "signature", wraps=collector_schedule.inspect.signature) as signature,
            patch.object(collector_schedule, "_record_mark", side_effect=record_mark) as record,
        ):
            dispatch_due(
                connection, now=clock(), environ={}, wall=clock, pause=lambda seconds: None,
                registry={"proxmox": SimpleNamespace(poll=poll)},
            )
        record.assert_called_once()
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        with connection.cursor() as cursor:
            cursor.execute("SELECT due_at, last_fire_mark FROM collector_state WHERE integration_key = 'proxmox'")
            self.assertEqual(cursor.fetchone(), (nxt, None))

    def test_a_sidecar_change_between_open_and_invocation_rejects_the_stale_call(self):
        """A manual poll opened at 12:02 does not start if the row changes before the call.

        Signature binding is the preparation between open and invocation. Releasing
        the pin, or disabling the row, commits there. The start decision reloads
        the row and does not call.
        """
        opened = datetime(2026, 12, 21, 12, 2, tzinfo=timezone.utc)

        def drive(change):
            self._only()
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_integration
                    SET cadence_mode = 'manual', cadence_seconds = 120, enabled = true
                    WHERE integration_key = 'proxmox'
                """)
                cursor.execute("DELETE FROM collector_run WHERE integration_key = 'proxmox'")
                cursor.execute(
                    "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                    (opened,),
                )
            calls = []
            applied = {"done": False}
            errors = []

            def poll(credentials, settings, **kwargs):
                calls.append(kwargs["now"])
                return Outcome([])

            real_signature = collector_schedule.inspect.signature

            def signature(func):
                bound = real_signature(func)
                # One commit. A later save would dirty the row again, and a frozen
                # clock would keep selecting it after the stale call was refused.
                if func is poll and not applied["done"]:
                    applied["done"] = True
                    try:
                        change()
                    except Exception as exc:
                        errors.append(f"{type(exc).__name__}: {exc}")
                        raise
                return bound

            clock = ElapsedClock(opened, source=lambda: 0.0)
            with patch("apps.commondata.collector.schedule.inspect.signature", signature):
                dispatch_due(
                    connection, now=opened, environ={}, wall=clock, pause=lambda seconds: None,
                    registry={"proxmox": SimpleNamespace(poll=poll)},
                )
            self.assertTrue(applied["done"])
            self.assertEqual(errors, [])
            self.assertEqual(calls, [])
            self.assertIsNone(self._run("proxmox"))
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT last_fire_mark FROM collector_state WHERE integration_key = 'proxmox'",
                )
                self.assertIsNone(cursor.fetchone()[0])

        def release():
            change_partner(
                actor=self.world.olive, node=self.world.north, key="proxmox", action="save",
                data={"department": "operations", "cadence_seconds": ""},
            )

        def disable():
            change_partner(
                actor=self.world.olive, node=self.world.north, key="proxmox", action="disable", data={},
            )

        with self.subTest(change="pin release"):
            drive(release)
            self.assertEqual(self._cadence()[0], "auto")
        with self.subTest(change="disable"):
            drive(disable)
            with connection.cursor() as cursor:
                cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'proxmox'")
                self.assertFalse(cursor.fetchone()[0])

    def test_a_reset_shorter_than_the_rung_uses_the_next_beat(self):
        """A 60s Retry-After at 12:05 is due at 12:10, the next beat.

        The stored cadence stays at 600s. The server hint is not a second clock.
        A sweep continuation whose remaining wait is 60s uses that same beat.
        """
        completed = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 600 WHERE integration_key = 'proxmox'")

        def throttled(credentials, settings, **kwargs):
            raise PollError("HTTP_429", retry_after=60)

        cycle(
            connection, now=completed, environ={}, registry={"proxmox": SimpleNamespace(poll=throttled)},
            completed=lambda: completed,
        )
        due, streak = self._due()
        self.assertEqual(due, nxt)
        self.assertEqual(streak, 0)
        self.assertEqual(self._cadence(), ("auto", 600, 300))

        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'proxmox'")
            cursor.execute("DELETE FROM collector_run WHERE integration_key = 'proxmox'")

        def continued(credentials, settings, **kwargs):
            return Outcome(
                [Record(dataset, "pve", {"name": "pve"}) for dataset in proxmox.DATASETS],
                resume_after=60,
            )

        cycle(
            connection, now=completed, environ={}, registry={"proxmox": SimpleNamespace(poll=continued)},
            completed=lambda: completed,
        )
        due, streak = self._due()
        self.assertEqual(due, nxt)
        self.assertEqual(streak, 0)
        self.assertEqual(self._cadence(), ("auto", 600, 300))
        self._assert_server_wait("proxmox", nxt)

    def test_a_slow_credential_read_on_the_boundary_waits_for_the_next_one(self):
        """Resolving credentials after the window has closed does not start that poll."""
        wake = datetime(2026, 12, 21, 12, 5, tzinfo=timezone.utc)
        nxt = datetime(2026, 12, 21, 12, 10, tzinfo=timezone.utc)
        self._only()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('proxmox', %s)",
                (wake,),
            )
        clock = ElapsedClock(wake, source=lambda: 0.0)
        calls = []
        real_resolve = collector_schedule.vault.resolve

        def resolving(conn, key, names, environ):
            clock.advance(6)
            return real_resolve(conn, key, names, environ)

        def poll(credentials, settings, **kwargs):
            calls.append(kwargs["now"])
            return Outcome([])

        with patch("apps.commondata.collector.schedule.vault.resolve", side_effect=resolving):
            dispatch_due(
                connection, now=wake, environ={}, wall=clock, pause=lambda seconds: None,
                registry={"proxmox": SimpleNamespace(poll=poll)},
            )
        self.assertEqual(calls, [])
        self.assertIsNone(self._run("proxmox"))
        self.assertEqual(self._due()[0], nxt)

    def _watching(self, clock):
        """Record ``(key, invocation, wall, scheduled cut)`` for each poll."""
        rows = []
        datasets = {"proxmox": proxmox.DATASETS, "github": github.DATASETS}

        def watch(key, burn):
            def inner(credentials, settings, **kwargs):
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT due_at FROM collector_state WHERE integration_key = %s",
                        (key,),
                    )
                    cut = cursor.fetchone()[0]
                rows.append((key, kwargs["now"], clock(), cut))
                clock.advance(burn)
                self._watch_seq = getattr(self, "_watch_seq", 0) + 1
                # A later wake can invoke this poll at a timestamp already stored. The clock tests
                # need a new observation so an unchanged-capture back-off does not move the due.
                observed = kwargs["now"] + timedelta(microseconds=self._watch_seq)
                scope = {"account": "junglestem"} if key == "github" else None
                return Outcome([
                    Record(
                        dataset, "item", {"name": "item", "seq": self._watch_seq},
                        observed_at=observed, scope=scope,
                    )
                    for dataset in datasets[key]
                ])
            return inner

        watch.rows = rows
        return watch

    def _run(self, key):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT started_at, finished_at FROM collector_run
                WHERE integration_key = %s ORDER BY id DESC LIMIT 1
                """,
                (key,),
            )
            return cursor.fetchone()

    def _staged(self, key="proxmox"):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT staged_observations FROM collector_run
                WHERE integration_key = %s ORDER BY id DESC LIMIT 1
                """,
                (key,),
            )
            return cursor.fetchone()[0]

    def _facts(self, key="proxmox"):
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT count(*) FROM facts_fact AS fact
                JOIN facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
                WHERE endpoint.integration_key = %s AND fact.state = 'settled'
                """,
                (key,),
            )
            return cursor.fetchone()[0]

    def _assert_server_wait(self, key, due):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT due_at, paced_continuation FROM collector_state WHERE integration_key = %s",
                (key,),
            )
            self.assertEqual(cursor.fetchone(), (due, True))

    def _enable(self, keys):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute(
                "UPDATE collector_integration SET enabled = true WHERE integration_key = ANY(%s)",
                (list(keys),),
            )
            cursor.execute("DELETE FROM collector_state WHERE integration_key = ANY(%s)", (list(keys),))

    def _remember(self, key, due, *, waiting=False):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES (%s, %s, %s, 'settled')
            """, (key, self.now, self.now))
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, paced_continuation, cadence_anchor)
                VALUES (%s, %s, %s, %s)
            """, (key, due, waiting, None if waiting else self.now))

    def _drive(self, start, offsets):
        seen = []

        def poll(credentials, settings, **kwargs):
            seen.append(kwargs["now"])
            # A later auto poll can fall on a manual poll's timestamp. It is still a new observation.
            observed = kwargs["now"] + timedelta(microseconds=len(seen))
            return Outcome([
                Record(dataset, "pve", {"name": "pve", "seq": len(seen)}, observed_at=observed)
                for dataset in proxmox.DATASETS
            ])

        registry = {"proxmox": SimpleNamespace(poll=poll)}
        for offset in offsets:
            dispatch_due(
                connection, now=start + timedelta(seconds=offset), environ={}, registry=registry,
                pause=lambda seconds: None,
            )
        return seen


def _ensure_collector_role(name="agora_collector"):
    """Cluster-wide role. CREATE ROLE cannot run inside the test transaction."""
    conf = connection.settings_dict
    kwargs = {"dbname": conf["NAME"], "autocommit": True}
    for field, name_field in (("USER", "user"), ("PASSWORD", "password"), ("HOST", "host"), ("PORT", "port")):
        if conf.get(field):
            kwargs[name_field] = conf[field]
    with psycopg.connect(**kwargs) as raw:
        with raw.cursor() as cursor:
            cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = %s", (name,))
            row = cursor.fetchone()
            if row is None:
                cursor.execute(sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(name)))
                return False
            return row[0]


def _grant_collector(cursor):
    """The worker's grants, including UPDATE on only the two cadence columns."""
    _grant_role(cursor, "agora_collector")


def _grant_role(cursor, role):
    """One deployed role: table grants, then the column grants that role actually has."""
    schemas = list(SCHEMA_ROLES)
    cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
        sql.SQL(", ").join(sql.Identifier(name) for name in schemas),
        sql.Identifier(role),
    ))
    cursor.execute("""
        SELECT n.nspname, c.relname, c.relkind, parent_n.nspname, parent.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_depend d ON d.classid = 'pg_class'::regclass AND d.objid = c.oid
            AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')
            AND c.relkind = 'S'
        LEFT JOIN pg_class parent ON parent.oid = d.refobjid
        LEFT JOIN pg_namespace parent_n ON parent_n.oid = parent.relnamespace
        WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'S')
    """, (schemas,))
    for schema, table, kind, parent_schema, parent in cursor.fetchall():
        if kind == "S":
            grants = expected_grants(schema, table, "S", parent_schema, parent).get(role, set())
            object_type = "SEQUENCE"
        else:
            grants = relation_grants(table_key(schema, table)).get(role, set())
            object_type = "TABLE"
        if not grants:
            continue
        cursor.execute(sql.SQL("GRANT {} ON {} {}.{} TO {}").format(
            sql.SQL(", ").join(sql.SQL(privilege) for privilege in sorted(grants)),
            sql.SQL(object_type), sql.Identifier(schema), sql.Identifier(table),
            sql.Identifier(role),
        ))
    if role in CADENCE_UPDATES:
        cursor.execute(sql.SQL("GRANT UPDATE ({}) ON public.collector_integration TO {}").format(
            sql.SQL(", ").join(sql.Identifier(column) for column in sorted(CADENCE_UPDATES[role])),
            sql.Identifier(role),
        ))
    if role in DEADLINE_UPDATES:
        cursor.execute(sql.SQL("GRANT UPDATE ({}) ON public.collector_state TO {}").format(
            sql.SQL(", ").join(sql.Identifier(column) for column in sorted(DEADLINE_UPDATES[role])),
            sql.Identifier(role),
        ))
    if role == "agora_collector":
        cursor.execute("GRANT SELECT (id, tenant_id) ON public.tenancy_orgnode TO agora_collector")
