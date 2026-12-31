"""Integration health, the operator surface for staged counts and the fleet rollup."""
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils.html import strip_tags

from apps.commondata import capture_health_loop
from apps.commondata.capture_health import refresh_capture_stats
from apps.commondata.collector.pollers import github
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.snapshot_schedule import read_snapshot_schedule
from apps.core.services import utcnow
from apps.moab.read_models.exposure import _schema_exposure
from config.testkit import RealCommitTestCase, World, github_fixture_dates

from .test_console import HX, ConsoleBase


class CapturePageTests(ConsoleBase):
    def setUp(self):
        super().setUp()
        call_command("seed_collector_config", org_node_id=self.w.north.pk, verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'unifi_home')")

    def test_operator_sees_the_figures(self):
        page = self.olive_c.get("/health/integration-health/")
        self.assertEqual(page.status_code, 200)
        self.assertTemplateUsed(page, "console/integration_health.html")
        self.assertNotContains(page, "Not built yet")
        body = page.content.decode()
        self.assertNotIn("{#", body)
        self.assertIn(">Not measured<", body)
        self.assertIn(">Not staged<", body)
        self.assertIn('aria-label="Compression | Not staged"', body)
        exposed = len(_schema_exposure()[0]["github"])
        self.assertIn('id="capture-datasets-github"', body)
        self.assertIn(
            f'class="lv-badge lv-badge--info" aria-label="Datasets | staged 0 / exposed {exposed}"',
            body,
        )
        self.assertIn(
            f'<span class="lv-badge-label">Datasets</span><span class="lv-badge-value">staged 0 / exposed {exposed}</span>',
            body,
        )
        self.assertEqual(page.context["shell_current"]["url"], reverse("console:integration_health"))
        self.assertContains(page, 'id="capture-totals"')
        self.assertContains(page, "<h2>Enabled integrations</h2>")
        self.assertLess(body.index('id="capture-totals"'), body.index('class="capture-grid"'))
        self.assertNotIn("Collector state", body)
        self.assertNotIn("/health/collector-state/", body)
        self.assertNotIn("Totals from the latest staged snapshot.", body)
        self.assertEqual(self.olive_c.get("/health/collector-state/").status_code, 404)
        self.assertEqual(self.sid_c.get("/health/integration-health/").status_code, 404)
        self.assertEqual(self.olive_c.post("/health/integration-health/").status_code, 405)
        self.assertEqual(self.sid_c.get("/health/collector-state/").status_code, 404)

    def test_navigation_fragments_use_the_same_authenticated_section(self):
        health = reverse("console:integration_health")
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_X_ABOS_SECTION": "true"}
        fragment = self.olive_c.get(health, **headers)
        self.assertContains(fragment, "data-section-cache")
        self.assertNotContains(fragment, "<main")
        self.assertIn("X-ABOS-Section", fragment.headers["Vary"])
        self.assertIn("no-store", fragment.headers["Cache-Control"])
        home = self.olive_c.get(reverse("console:home"), **headers)
        self.assertContains(home, "data-shell-section")
        self.assertNotContains(home, "data-section-cache")
        refresh = self.olive_c.get(reverse("console:integration_health_refresh"), **HX)
        scope = refresh.headers["X-ABOS-Section-Scope"]
        self.assertContains(fragment, f'data-section-scope="{scope}"')
        self.assertContains(home, f'data-section-scope="{scope}"')
        self.assertEqual(self.sid_c.get(health, **headers).status_code, 404)

    def test_integration_card_displays_only_the_friendly_name(self):
        page = self.olive_c.get(reverse("console:integration_health"))
        self.assertContains(page, '<article class="list-card capture-card" id="unifi_home">')
        card = page.content.decode().split('id="unifi_home">', 1)[1].split("</article>", 1)[0]
        heading = card.split("<h2", 1)[1].split("</h2>", 1)[0]
        self.assertEqual(strip_tags("<h2" + heading).strip(), "UniFi")
        self.assertIn('/integrations/unifi.svg" alt="" width="24" height="24"', heading)
        self.assertNotIn("unifi_home", strip_tags(card))

    def test_the_summary_card_totals_the_staged_snapshot(self):
        refresh_capture_stats(connection, utcnow())
        health = self.html(self.olive_c, "/health/integration-health/")
        card = health.split('id="capture-totals">', 1)[1].split("</article>", 1)[0]
        self.assertIn("Staged snapshot for 2 of 2 integrations.", card)
        self.assertIn('id="capture-total-captures">0<', card)
        self.assertIn('id="capture-total-dittos" class="capture-quiet">Not measured<', card)
        self.assertIn('id="capture-total-volatile" class="capture-quiet">Not measured<', card)
        self.assertIn('id="capture-total-staging" class="capture-quiet">0<', card)
        self.assertIn('id="capture-total-failures" class="capture-quiet">Not staged<', card)
        self.assertIn(">Compression<", card)
        self.assertNotIn("lv-badge", card)
        self.assertIn('<article class="list-card capture-card" id="capture-totals">', health)
        self.assertIn('id="capture-staging-github" class="capture-quiet">No settled cycle<', health)
        self.assertIn('aria-label="Compression | —"', health)
        self.assertNotIn('aria-label="Compression | Not staged"', health)
        self.assertNotIn(">History per record<", health)

    def test_empty_settled_cycles_and_failures_render(self):
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('quickbooks', 'godaddy')")
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('quickbooks', %s, %s, 'settled')
            """, [now, now])
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures, last_error_class)
                VALUES ('godaddy', 797, 'HTTP_429')
            """)
        refresh_capture_stats(connection, now)
        body = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('id="capture-staging-quickbooks" class="capture-warn">Settled, staging nothing<', body)
        exposed = len(_schema_exposure()[0]["quickbooks"])
        self.assertIn('id="capture-datasets-quickbooks"', body)
        self.assertIn(f'aria-label="Datasets | staged 0 / exposed {exposed}"', body)
        self.assertIn('id="capture-failures-godaddy" class="capture-warn">797 · HTTP_429<', body)
        self.assertIn('id="capture-success-godaddy">None<', body)
        self.assertIn('id="capture-ratelimit-github" class="capture-quiet">Not reported<', body)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_state SET rate_limit = %s::jsonb WHERE integration_key = 'godaddy'",
                ['{"limit": 600, "remaining": 0, "reset_seconds": 1399}'],
            )
        body = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn(
            'id="capture-ratelimit-godaddy" class="capture-warn">600 limit · 0 left · resets in 1,399s<',
            body,
        )
        self.assertIn('id="capture-api-godaddy"', body)
        self.assertIn('class="lv-badge lv-badge--negative" aria-label="API | Broken"', body)
        self.assertIn(
            '<span class="lv-badge-label">API</span><span class="lv-badge-value">'
            '<span class="lv-badge-copy">Broken</span>',
            body,
        )
        self.assertIn('<span class="lv-badge-sizer" aria-hidden="true">Connected</span>', body)
        self.assertIn('id="capture-total-staging" class="capture-warn">1<', body)
        self.assertIn('id="capture-total-failures" class="capture-warn">797 · HTTP_429<', body)

    @patch("apps.commondata.capture_health.dataset_health", side_effect=AssertionError("render queried dataset coverage"))
    def test_health_page_and_refresh_skip_dataset_coverage(self, coverage):
        for surface in ("integration_health", "integration_health_refresh"):
            with self.subTest(surface=surface):
                response = self.olive_c.get(reverse(f"console:{surface}"))
                self.assertContains(response, 'id="unifi_home"')
                self.assertNotContains(response, "Dataset issues")
                for row in response.context["rows"]:
                    self.assertEqual(row["dataset_issues"], [])
                    self.assertIsNone(row["dataset_status"])
        coverage.assert_not_called()

    def test_api_badges_follow_collector_state_across_the_enabled_fleet(self):
        now = utcnow()
        enabled = {
            "analytics", "github", "godaddy", "homeassistant",
            "grafana", "proxmox", "quickbooks", "square", "unifi_home", "websites",
        }
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET enabled = integration_key = ANY(%s)",
                [sorted(enabled)],
            )
        refresh_capture_stats(connection, now - timedelta(minutes=10))
        # Only collector state changes after the snapshot. No dataset facts have settled.
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_state
                    (integration_key, last_success_at, consecutive_failures, last_error_class)
                SELECT integration_key, %s,
                       CASE WHEN integration_key = 'godaddy' THEN 797 ELSE 0 END,
                       CASE WHEN integration_key = 'godaddy' THEN 'HTTP_429' END
                FROM collector_integration WHERE enabled
            """, [now])
            cursor.execute("""
                SELECT integration_key, last_success_at, consecutive_failures, last_error_class
                FROM collector_state
            """)
            state = {key: (success, failures, error) for key, success, failures, error in cursor.fetchall()}

        for surface in ("integration_health", "integration_health_refresh"):
            response = self.olive_c.get(reverse(f"console:{surface}"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual({row["key"] for row in response.context["rows"]}, enabled)
            for row in response.context["rows"]:
                key = row["key"]
                with self.subTest(surface=surface, key=key):
                    success, failures, error = state[key]
                    expected = "Broken" if failures else "Connected"
                    self.assertEqual(row["badges"][0]["value"], expected)
                    self.assertEqual(row["last_success_at"], success)
                    self.assertEqual(row["failures_n"], failures)
                    self.assertEqual(row["error_class"], error or "")
                    body = response.content.decode()
                    card = body.split(f'id="{key}">', 1)[1].split("</article>", 1)[0]
                    self.assertIn(f'aria-label="API | {expected}"', card)

        for key, (success, failures, error) in state.items():
            for surface in ("partner_integration_detail", "partner_integration_status"):
                with self.subTest(surface=surface, key=key):
                    response = self.olive_c.get(reverse(f"console:{surface}", kwargs={"key": key}))
                    expected = "Broken" if failures else "Connected"
                    self.assertContains(response, f'aria-label="API | {expected} |')
                    row = response.context["row"]
                    self.assertEqual((row["last_success_at"], row["failures_n"], row["error_class"]),
                                     (success, failures, error))

    def test_api_and_ratio_render_as_two_segment_badges(self):
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
            integration = {"key": "github", "org_node_id": self.w.north.pk, "rbac_domain": "operations",
                           "target_scope": {"account": ["junglestem"]}, "public": False}
            stage_records(cursor, integration, [
                Record(dataset, "one", {"ok": True, **github_fixture_dates(now)}, scope={"account": "junglestem"})
                for dataset in github.DATASETS
            ], now)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_success_at)
                VALUES ('github', %s)
            """, [now])
            cursor.execute("""
                INSERT INTO collector_capture_stat
                    (integration_key, measured_at, captures, changes, records, history_rows, full_writes)
                VALUES ('github', %s, 1, 1, 1, 10, 1)
            """, [now])
        body = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('id="capture-api-github"', body)
        self.assertIn('class="lv-badge lv-badge--positive" aria-label="API | Connected"', body)
        self.assertIn(
            'class="lv-badge lv-badge--info" aria-label="Compression | 1:1" id="capture-ratio-github"',
            body,
        )
        self.assertIn(
            '<span class="lv-badge-label">Compression</span><span class="lv-badge-value">1:1</span>',
            body,
        )
        self.assertNotIn(">History per record<", body)


    def test_compression_appears_in_detail_and_stays_off_the_catalog(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_capture_stat
                    (integration_key, measured_at, full_writes, stored_dittos, skipped_full_writes)
                VALUES ('github', %s, 2, 1, 3)
            """, [utcnow()])
        detail = self.olive_c.get(reverse("console:partner_integration_detail", args=["github"]))
        self.assertContains(detail, 'aria-label="Compression | 3:1"')
        live = self.olive_c.get(reverse("console:partner_integration_status", args=["github"]), **HX)
        self.assertContains(live, 'aria-label="Compression | 3:1"')
        catalog = self.olive_c.get(reverse("console:partner_integrations"))
        self.assertNotContains(catalog, 'aria-label="Compression |')


class SlowCaptureRefreshTests(RealCommitTestCase):
    def test_page_and_poll_serve_the_snapshot_during_a_slow_refresh(self):
        self.addCleanup(self._reset_snapshot_schedule)
        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        now = utcnow()
        refresh_capture_stats(connection, now - timedelta(days=2))
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
            integration = {
                "key": "github", "org_node_id": world.north.pk, "rbac_domain": "operations",
                "target_scope": {"account": ["junglestem"]}, "public": False,
            }
            stage_records(cursor, integration, [
                Record("brand_new", "one", {"ok": True}, scope={"account": "junglestem"}),
            ], now)

        def tick():
            try:
                with connection.cursor() as cursor:
                    # Scale down the session budget to exercise the boundary in CI.
                    cursor.execute("SET statement_timeout = '500ms'")
                refreshed = capture_health_loop.refresh_if_due(connection, startup=True)
                with connection.cursor() as cursor:
                    cursor.execute("SHOW statement_timeout")
                    return refreshed, cursor.fetchone()[0]
            finally:
                connection.close()

        path = reverse("console:integration_health")
        exposed = len(_schema_exposure()[0]["github"])
        with ThreadPoolExecutor(max_workers=1) as pool:
            blocker = connection.copy()
            try:
                blocker.set_autocommit(False)
                with blocker.cursor() as cursor:
                    cursor.execute("""
                        SELECT integration_key FROM collector_capture_stat
                        WHERE integration_key = 'github' FOR NO KEY UPDATE
                    """)
                refresh = pool.submit(tick)
                # Wait for PostgreSQL to report the actual upsert waiting on the row.
                deadline = monotonic() + 5
                with connection.cursor() as cursor:
                    while monotonic() < deadline:
                        cursor.execute("""
                            SELECT EXISTS (
                                SELECT 1 FROM pg_stat_activity
                                WHERE datname = current_database() AND wait_event_type = 'Lock'
                                  AND query LIKE '%INSERT INTO public.collector_capture_stat AS stat%'
                            )
                        """)
                        if cursor.fetchone()[0]:
                            break
                        sleep(0.02)
                    else:
                        self.fail("The capture-stat upsert did not reach the locked row")
                self.assertFalse(capture_health_loop.refresh_if_due(connection))
                sleep(0.55)
                self.assertFalse(refresh.done())
                for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
                    started = monotonic()
                    response = self.client.get(path, **headers)
                    self.assertLess(monotonic() - started, 2)
                    self.assertContains(response, 'id="capture-records-github">0<')
                    self.assertContains(response, 'id="capture-history-github">0<')
                    self.assertContains(response, f'aria-label="Datasets | staged 1 / exposed {exposed}"')
            finally:
                blocker.close()
            self.assertEqual(refresh.result(timeout=5), (True, "500ms"))

        fragment = self.client.get(reverse("console:integration_health_refresh"), HTTP_HX_REQUEST="true")
        self.assertContains(fragment, 'id="capture-records-github">1<')
        self.assertContains(fragment, 'id="capture-history-github">1<')
        self.assertFalse(capture_health_loop.refresh_if_due(connection))

        with connection.cursor() as cursor:
            next_due = read_snapshot_schedule(cursor).next_due
        with patch.object(capture_health_loop, "utcnow", return_value=next_due - timedelta(seconds=1)):
            self.assertFalse(capture_health_loop.refresh_if_due(connection))
        with patch.object(capture_health_loop, "utcnow", return_value=next_due):
            self.assertTrue(capture_health_loop.refresh_if_due(connection))
            self.assertFalse(capture_health_loop.refresh_if_due(connection))
        with connection.cursor() as cursor:
            cursor.execute("SELECT measured_at FROM collector_capture_stat WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone()[0], next_due)

    @override_settings(CAPTURE_SNAPSHOT_TIME_ZONE="America/New_York")
    def test_schedule_edit_uses_local_weekdays_and_time_with_a_utc_deadline(self):
        world = World()
        self.client.force_login(world.olive)
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        path = reverse("console:partner_integrations")
        now = datetime(2026, 12, 28, 18, tzinfo=UTC)  # Monday afternoon in New York.
        self._reset_snapshot_schedule()
        self.addCleanup(self._reset_snapshot_schedule)
        self.assertContains(self.client.get(path), 'name="snapshot_daily" checked')
        self.assertContains(self.client.get(path), 'name="snapshot_time" required value="00:00"')
        with patch.object(capture_health_loop, "utcnow", return_value=now):
            self.assertTrue(capture_health_loop.refresh_if_due(connection))
        with patch("apps.commondata.partner_integrations.utcnow", return_value=now):
            response = self.client.post(path, {
                "action": "set_snapshot_schedule", "snapshot_days": ["0", "2"], "snapshot_time": "23:30",
            }, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Snapshot schedule updated.")
        due = datetime(2026, 12, 29, 4, 30, tzinfo=UTC)
        with connection.cursor() as cursor:
            schedule = read_snapshot_schedule(cursor)
        self.assertEqual(schedule.next_due, due)
        self.assertEqual(schedule.anchor_utc.utcoffset(), timedelta(0))
        self.assertContains(self.client.get(path), 'name="snapshot_time" required value="23:30"')
        with patch.object(capture_health_loop, "utcnow", return_value=due - timedelta(seconds=1)):
            self.assertFalse(capture_health_loop.refresh_if_due(connection))
        with patch.object(capture_health_loop, "utcnow", return_value=due):
            self.assertTrue(capture_health_loop.refresh_if_due(connection))
            self.assertFalse(capture_health_loop.refresh_if_due(connection))
        with connection.cursor() as cursor:
            self.assertEqual(read_snapshot_schedule(cursor).next_due, due + timedelta(days=2))

    @staticmethod
    def _reset_snapshot_schedule():
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_snapshot_schedule SET daily = true, anchor_utc = NULL,
                    zone_name = NULL, weekdays = ARRAY[0,1,2,3,4,5,6]::smallint[], next_due = NULL
            """)
