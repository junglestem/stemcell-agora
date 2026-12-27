"""Integration health, the operator surface for capture mode and the fleet rollup."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import monotonic, sleep
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.urls import reverse
from django.utils.html import strip_tags

from apps.commondata import capture_health_loop
from apps.commondata.capture_health import RELEASE_REASON, refresh_capture_stats
from apps.commondata.collector.heartbeat import read_beat
from apps.commondata.collector.pollers import github
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.services import system_beat_seconds
from apps.core.services import utcnow
from apps.moab.read_models.exposure import _schema_exposure
from config.testkit import RealCommitTestCase, World

from .test_console import HX, ConsoleBase


class CapturePageTests(ConsoleBase):
    def setUp(self):
        super().setUp()
        call_command("seed_collector_config", org_node_id=self.w.north.pk, verbosity=0)

    def test_operator_sees_the_mode_the_figures_and_inactive_dedup(self):
        page = self.olive_c.get("/health/integration-health/")
        self.assertEqual(page.status_code, 200)
        self.assertTemplateUsed(page, "console/integration_health.html")
        self.assertNotContains(page, "Not built yet")
        body = page.content.decode()
        self.assertNotIn("{#", body)
        self.assertIn("Capture mode for GitHub", body)
        self.assertIn("Stewardship for GitHub", body)
        self.assertIn("Automatic. No switch recorded yet.", body)
        self.assertIn("Shadow measures potential savings", body)
        self.assertIn(">Not active<", body)
        self.assertIn(">Not staged<", body)
        self.assertIn('aria-label="Mode | Off"', body)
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
        self.assertContains(page, "<h2>All integrations</h2>")
        self.assertLess(body.index('id="capture-totals"'), body.index('class="capture-grid"'))
        self.assertNotIn("Collector state", body)
        self.assertNotIn("/health/collector-state/", body)
        self.assertNotIn("Totals from the latest staged snapshot.", body)
        self.assertEqual(self.olive_c.get("/health/collector-state/").status_code, 404)
        self.assertEqual(self.sid_c.get("/health/integration-health/").status_code, 404)
        self.assertEqual(self.sid_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "on", "capture_hold": "pinned",
        }).status_code, 404)
        self.assertEqual(self.sid_c.get("/health/collector-state/").status_code, 404)

    def test_integration_card_displays_only_the_friendly_name(self):
        page = self.olive_c.get(reverse("console:integration_health"))
        self.assertContains(page, '<article class="list-card capture-card" id="unifi_home">')
        card = page.content.decode().split('id="unifi_home">', 1)[1].split("</article>", 1)[0]
        self.assertIn("<h2>UniFi</h2>", card)
        self.assertNotIn("unifi_home", strip_tags(card))

    def test_a_mode_change_persists_across_reload(self):
        posted = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "automatic",
            "capture_reason": "Checked the row.",
        })
        self.assertRedirects(posted, "/health/integration-health/#github", fetch_redirect_response=False)
        body = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('<option value="shadow" selected>', body)
        self.assertIn('<option value="pinned" selected>', body)
        self.assertIn("Pinned by olive@acme.example.", body)
        self.assertIn("Checked the row.", body)
        self.assertIn('value="Checked the row."', body)
        audit = self.olive_c.get(reverse("console:tenant_audit"))
        self.assertContains(audit, "Capture mode changed from off to shadow. Checked the row.")
        self.assertIn('class="lv-badge lv-badge--warning" aria-label="Mode | Shadow"', body)
        self.assertIn('<span class="lv-badge-label">Mode</span><span class="lv-badge-value">Shadow</span>', body)
        refused = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "live", "capture_hold": "pinned", "capture_reason": "",
        })
        self.assertEqual(refused.status_code, 400)
        self.assertContains(refused, "off, shadow, or on", status_code=400)
        self.assertIn('<option value="shadow" selected>', self.html(self.olive_c, "/health/integration-health/"))

    def test_the_summary_card_totals_the_staged_snapshot(self):
        refresh_capture_stats(connection, utcnow())
        health = self.html(self.olive_c, "/health/integration-health/")
        card = health.split('id="capture-totals">', 1)[1].split("</article>", 1)[0]
        self.assertIn("Staged snapshot for 15 of 15 integrations.", card)
        self.assertIn('id="capture-total-captures">0<', card)
        self.assertIn('id="capture-total-dittos" class="capture-quiet">Not active<', card)
        self.assertIn('id="capture-total-volatile" class="capture-quiet">Not active<', card)
        self.assertIn('id="capture-total-staging" class="capture-quiet">0<', card)
        self.assertIn('id="capture-total-failures" class="capture-quiet">Not staged<', card)
        self.assertIn(">Compression<", card)
        self.assertNotIn("lv-badge", card)
        self.assertIn('<article class="list-card capture-card" id="capture-totals">', health)
        self.assertIn('id="capture-staging-github" class="capture-quiet">Disabled<', health)
        self.assertIn('class="lv-badge lv-badge--neutral" aria-label="Mode | Off"', health)
        self.assertIn('aria-label="Compression | —"', health)
        self.assertNotIn('aria-label="Compression | Not staged"', health)
        self.assertNotIn("API | ", health)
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

    def test_api_mode_and_ratio_render_as_two_segment_badges(self):
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true, capture_mode = 'on' WHERE integration_key = 'github'")
            integration = {"key": "github", "org_node_id": self.w.north.pk, "rbac_domain": "operations",
                           "target_scope": {"account": ["junglestem"]}, "public": False}
            stage_records(cursor, integration, [
                Record(dataset, "one", {"ok": True}, scope={"account": "junglestem"})
                for dataset in github.DATASETS
            ], now)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures)
                VALUES ('github', 0)
            """)
            cursor.execute("""
                INSERT INTO collector_capture_stat
                    (integration_key, measured_at, captures, changes, records, history_rows, full_writes)
                VALUES ('github', %s, 1, 1, 1, 10, 1)
            """, [now])
        body = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('id="capture-api-github"', body)
        self.assertIn('class="lv-badge lv-badge--positive" aria-label="API | Connected"', body)
        self.assertIn('class="lv-badge lv-badge--positive" aria-label="Mode | On"', body)
        self.assertIn(
            'class="lv-badge lv-badge--info" aria-label="Compression | 1:1" id="capture-ratio-github"',
            body,
        )
        self.assertIn(
            '<span class="lv-badge-label">Compression</span><span class="lv-badge-value">1:1</span>',
            body,
        )
        self.assertNotIn(">History per record<", body)
        self.assertIn('id="capture-mode-github"', body)
        self.assertIn('<option value="on" selected>', body)


    def test_dropdown_and_beat_apply_through_htmx_without_save_buttons(self):
        page = self.html(self.olive_c, "/health/integration-health/")
        self.assertNotIn("Save capture mode", page)
        self.assertNotIn("Save system beat", page)
        self.assertNotIn('id="capture-save-', page)
        self.assertIn('hx-post="/health/integration-health/"', page)
        self.assertNotIn("from:find select", page)
        self.assertIn('id="capture-mode-github"', page)
        self.assertIn('hx-trigger="change"', page)
        self.assertIn('hx-vals=\'{"changed": "capture_mode"}\'', page)
        self.assertIn('id="capture-hold-github"', page)
        self.assertIn('hx-vals=\'{"changed": "capture_hold"}\'', page)
        self.assertIn('hx-trigger="blur changed"', page)
        self.assertIn('hx-vals=\'{"changed": "capture_reason"}\'', page)
        self.assertIn('id="system-beat-form"', page)
        self.assertIn('hx-trigger="change, submit"', page)
        self.assertIn('hx-sync="this:queue"', page)
        self.assertEqual(page.count('hx-sync="#capture-controls-github:queue all"'), 3)
        self.assertNotIn('hx-sync="#capture-controls-github:queue"', page)
        self.assertIn("console/integration-health.js", page)

        posted = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "automatic",
            "capture_reason": "Checked the row.", "changed": "capture_mode",
        }, **HX)
        self.assertEqual(posted.status_code, 200)
        self.assertIsNone(posted.headers.get("Location"))
        body = posted.content.decode()
        self.assertIn("Pinned by olive@acme.example.", body)
        self.assertIn("Checked the row.", body)
        self.assertIn('<option value="pinned" selected>', body)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned, capture_set_kind, capture_set_by, capture_reason,
                       capture_set_at IS NOT NULL
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(
                cursor.fetchone(),
                ("shadow", True, "manual", "olive@acme.example", "Checked the row.", True),
            )

        noted = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "pinned",
            "capture_reason": "A later note.", "changed": "capture_reason",
        }, **HX)
        self.assertEqual(noted.status_code, 200)
        self.assertIn("A later note.", noted.content.decode())
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_pinned, capture_set_kind, capture_reason
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), (True, "manual", "A later note."))

        released = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "automatic",
            "capture_reason": "", "changed": "capture_hold",
        }, **HX)
        self.assertEqual(released.status_code, 200)
        self.assertIn("Handed back by olive@acme.example.", released.content.decode())
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned, capture_set_kind, capture_reason
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), ("shadow", False, "manual", RELEASE_REASON))
        self.assertEqual(self.sid_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "on", "capture_hold": "pinned",
        }, **HX).status_code, 404)

        stored = system_beat_seconds()
        refused = self.olive_c.post("/health/integration-health/", {
            "action": "set_system_beat", "system_beat_seconds": "0",
        }, **HX)
        self.assertEqual(refused.status_code, 200)
        refused_body = refused.content.decode()
        self.assertIn("whole number of seconds from 1 to 3600", refused_body)
        self.assertIn(f'value="{stored}"', refused_body)
        self.assertNotIn('value="0"', refused_body)
        self.assertEqual(system_beat_seconds(), stored)
        too_high = self.olive_c.post("/health/integration-health/", {
            "action": "set_system_beat", "system_beat_seconds": "3601",
        }, **HX)
        self.assertEqual(too_high.status_code, 200)
        self.assertEqual(system_beat_seconds(), stored)
        live = self.olive_c.get("/health/integration-health/refresh/", **HX).content.decode()
        self.assertIn('id="system-beat-seconds"', live)
        self.assertIn(f'value="{stored}"', live)
        self.assertNotIn("<form", live)
        self.assertNotIn('name="capture_reason"', live)

        applied = self.olive_c.post("/health/integration-health/", {
            "action": "set_system_beat", "system_beat_seconds": "90",
        }, **HX)
        self.assertEqual(applied.status_code, 200)
        self.assertEqual(system_beat_seconds(), 90)
        applied_body = applied.content.decode()
        self.assertIn('value="90"', applied_body)
        self.assertIn('id="health-refresh"', applied_body)
        self.assertIn("every 90s", applied_body)
        refreshed = self.olive_c.get("/health/integration-health/refresh/", **HX).content.decode()
        self.assertIn('value="90"', refreshed)

    def test_a_reason_edit_does_not_restore_a_mode_the_collector_promoted(self):
        self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "automatic",
            "capture_reason": "Open card.", "changed": "capture_mode",
        }, **HX)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET capture_mode = 'on', capture_pinned = false, capture_set_kind = 'worker',
                    capture_set_by = 'promotion-worker', capture_set_at = %s,
                    capture_reason = 'Shadow sample passed verification and stability thresholds.'
                WHERE integration_key = 'github'
            """, [utcnow()])
        noted = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "shadow", "capture_hold": "automatic",
            "capture_reason": "Noted while the card was open.", "changed": "capture_reason",
        }, **HX)
        self.assertEqual(noted.status_code, 200)
        body = noted.content.decode()
        self.assertIn('<option value="on" selected>', body)
        self.assertIn('<option value="automatic" selected>', body)
        self.assertNotIn('<option value="shadow" selected>', body)
        self.assertIn("Noted while the card was open.", body)
        self.assertIn("Set by the promotion worker (promotion-worker).", body)
        self.assertNotIn("Pinned by olive@acme.example.", body)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned, capture_set_kind, capture_reason
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(
                cursor.fetchone(),
                ("on", False, "worker", "Noted while the card was open."),
            )


class SlowCaptureRefreshTests(RealCommitTestCase):
    def test_page_and_poll_serve_the_snapshot_during_a_slow_refresh(self):
        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        now = utcnow()
        refresh_capture_stats(connection, now - timedelta(hours=2))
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
                refreshed = capture_health_loop.refresh_if_due(connection)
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
        self.assertNotContains(fragment, 'name="capture_reason"')
        self.assertFalse(capture_health_loop.refresh_if_due(connection))

        with connection.cursor() as cursor:
            beat = read_beat(cursor)
            cursor.execute("SELECT measured_at FROM collector_capture_stat WHERE integration_key = 'github'")
            measured_at = cursor.fetchone()[0]
        next_beat = measured_at + timedelta(seconds=beat)
        with patch.object(capture_health_loop, "utcnow", return_value=next_beat):
            self.assertTrue(capture_health_loop.refresh_if_due(connection))
        with connection.cursor() as cursor:
            cursor.execute("SELECT measured_at FROM collector_capture_stat WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone()[0], next_beat)
