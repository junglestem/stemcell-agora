"""Integration health and Collector state, the operator surfaces for capture mode."""
from django.core.management import call_command
from django.db import connection
from django.urls import reverse

from apps.commondata.capture_health import refresh_capture_stats
from apps.core.services import utcnow

from .test_console import ConsoleBase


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
        self.assertIn("Capture mode for GitHub", body)
        self.assertIn("Stewardship for GitHub", body)
        self.assertIn("Automatic. No switch recorded yet.", body)
        self.assertIn("does not change what the collector writes", body)
        self.assertIn(">Not active<", body)
        self.assertIn(">Not staged<", body)
        self.assertEqual(page.context["shell_current"]["url"], reverse("console:integration_health"))
        state = self.olive_c.get("/health/collector-state/")
        self.assertEqual(state.status_code, 200)
        self.assertTemplateUsed(state, "console/collector_state.html")
        self.assertContains(state, "Not active")
        self.assertContains(state, "Not staged")
        self.assertNotContains(state, "Not built yet")
        self.assertEqual(self.sid_c.get("/health/integration-health/").status_code, 404)
        self.assertEqual(self.sid_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "on", "capture_hold": "pinned",
        }).status_code, 404)
        self.assertEqual(self.sid_c.get("/health/collector-state/").status_code, 404)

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
        refused = self.olive_c.post("/health/integration-health/", {
            "integration_key": "github", "capture_mode": "live", "capture_hold": "pinned", "capture_reason": "",
        })
        self.assertEqual(refused.status_code, 400)
        self.assertContains(refused, "off, shadow, or on", status_code=400)
        self.assertIn('<option value="shadow" selected>', self.html(self.olive_c, "/health/integration-health/"))

    def test_collector_state_totals_the_staged_snapshot(self):
        refresh_capture_stats(connection, utcnow())
        state = self.html(self.olive_c, "/health/collector-state/")
        self.assertIn("Staged snapshot for 15 of 15 integrations.", state)
        self.assertIn('id="capture-total-captures">0<', state)
        self.assertIn('id="capture-total-dittos" class="capture-quiet">Not active<', state)
        self.assertIn('id="capture-total-volatile" class="capture-quiet">Not active<', state)
        self.assertIn('id="capture-total-staging" class="capture-quiet">0<', state)
        self.assertIn('id="capture-total-failures" class="capture-quiet">Not staged<', state)
        health = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('id="capture-staging-github" class="capture-quiet">Disabled<', health)

    def test_empty_settled_cycles_and_failures_render(self):
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'quickbooks'")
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
        self.assertIn('id="capture-failures-godaddy" class="capture-warn">797 · HTTP_429<', body)
        self.assertIn('id="capture-success-godaddy">None<', body)
        state = self.html(self.olive_c, "/health/collector-state/")
        self.assertIn('id="capture-total-staging" class="capture-warn">1<', state)
        self.assertIn('id="capture-total-failures" class="capture-warn">797 · HTTP_429<', state)
