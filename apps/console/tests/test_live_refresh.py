"""Periodic HTMX refresh of dynamic regions. The interval is the stored system beat, or 30s for event streams."""
from io import StringIO
from pathlib import Path

from django.core.management import call_command

from apps.commondata.services import system_beat_seconds
from apps.tenancy import services as tenancy
from apps.tenancy.setting_seeds import SYSTEM_HEARTBEAT

from .test_console import ConsoleBase, HX


class LiveRefreshTests(ConsoleBase):
    def setUp(self):
        super().setUp()
        call_command("seed_collector_config", org_node_id=self.w.north.pk, verbosity=0)

    def test_beat_surfaces_follow_the_stored_heartbeat(self):
        beat = system_beat_seconds()
        trigger = f"every {beat}s"
        pages = {
            "/configure/partner-integrations/": "partner-integration-cards",
            "/health/integration-health/": 'hx-swap="none"',
            "/health/collector-state/": "collector",
            "/monitor/analytics/": 'id="analytics-refresh"',
        }
        for path, marker in pages.items():
            body = self.html(self.olive_c, path)
            self.assertIn(trigger, body, path)
            self.assertIn(marker, body, path)
        tenancy.save_setting(self.w.acme, SYSTEM_HEARTBEAT, "90", actor_id=self.w.olive.pk)
        self.assertEqual(system_beat_seconds(), 90)
        for path in pages:
            body = self.html(self.olive_c, path)
            self.assertIn("every 90s", body, path)
            self.assertNotIn(trigger, body, path)
        detail = self.html(self.olive_c, "/configure/partner-integrations/github/")
        self.assertIn("every 90s", detail)
        self.assertNotIn('name="system_beat_seconds"', detail)
        health = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn("every 90s", health)
        self.assertIn('name="system_beat_seconds"', health)

    def test_health_and_partner_polls_leave_the_forms(self):
        health = self.olive_c.get("/health/integration-health/", **HX)
        body = health.content.decode()
        self.assertIn('id="capture-badges-github"', body)
        self.assertIn('hx-swap-oob="innerHTML"', body)
        self.assertNotIn('name="capture_reason"', body)
        self.assertNotIn('name="system_beat_seconds"', body)
        self.assertNotIn("<form", body)
        partner = self.olive_c.get("/configure/partner-integrations/github/?refresh=status", **HX)
        live = partner.content.decode()
        self.assertIn('id="partner-live-badges"', live)
        self.assertIn('id="partner-live-tune"', live)
        self.assertIn('hx-swap-oob="innerHTML"', live)
        self.assertNotIn('name="system_beat_seconds"', live)
        self.assertNotIn('name="cadence_seconds"', live)
        self.assertNotIn("<form", live)

    def test_event_streams_refresh_the_table_and_keep_their_controls(self):
        quiet = "[!this.contains(document.activeElement)]"
        for path in ("/monitor/logs/audit/", "/monitor/logs/application-logs/"):
            page = self.html(self.olive_c, path)
            self.assertIn(f"every 30s {quiet}", page, path)
            fragment = self.olive_c.get(path, **HX).content.decode()
            self.assertNotIn("hx-trigger", fragment, path)
            self.assertNotIn("<form", fragment, path)
        events = self.html(self.olive_c, "/health/business-events/")
        self.assertIn(f"every 30s {quiet}", events)
        self.assertIn('id="event-range"', events)
        self.assertIn('id="stat-live-values"', events)
        self.assertNotIn("hx-swap-oob", events)
        refreshed = self.olive_c.get("/health/business-events/?range=today", **HX).content.decode()
        self.assertIn('hx-swap-oob="outerHTML"', refreshed)
        self.assertIn('id="stat-live-values"', refreshed)
        self.assertNotIn('id="event-range"', refreshed)
        self.assertNotIn("hx-trigger", refreshed)

    def test_sidecar_poll_is_started_by_the_shell_and_lists_skip_focused_work(self):
        shell = Path("apps/core/static/core/shell.js").read_text()
        self.assertIn("[hx-trigger*='every']", shell)
        self.assertIn("window.htmx?.process(node)", shell)
        cards = self.html(self.olive_c, "/configure/partner-integrations/")
        self.assertIn("[!this.contains(document.activeElement)]", cards)
        fragment = self.olive_c.get("/configure/partner-integrations/", **HX).content.decode()
        self.assertNotIn("hx-trigger", fragment)
        self.assertNotIn('id="shell-detail"', fragment)
