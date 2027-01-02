"""Analytics refresh follows the stored beat and does not save board state."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from django.test import TestCase
from lxml import html

from apps.commondata.services import system_beat_seconds
from apps.moab.integrations.generation import Generation
from apps.tenancy import services as tenancy
from apps.tenancy.setting_seeds import SYSTEM_HEARTBEAT
from config.testkit import World


class AnalyticsRefreshTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()

    def setUp(self):
        self.client.force_login(self.world.olive)

    def test_the_board_and_scope_poll_use_the_stored_beat(self):
        beat = system_beat_seconds()
        page = self.client.get("/monitor/analytics/")
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn(f'data-beat="{beat}"', body)
        self.assertIn(f'hx-trigger="every {beat}s, abos:refocus"', body)
        self.assertIn('hx-get="/monitor/analytics/scope/"', body)
        self.assertNotIn("refresh=scope", body)
        self.assertIn('id="question"', body)
        tenancy.save_setting(self.world.acme, SYSTEM_HEARTBEAT, "90", actor_id=self.world.olive.pk)
        changed = self.client.get("/monitor/analytics/").content.decode()
        self.assertIn('data-beat="90"', changed)
        self.assertIn('hx-trigger="every 90s, abos:refocus"', changed)
        self.assertNotIn(f'hx-trigger="every {beat}s, abos:refocus"', changed)
        scope = self.client.get("/monitor/analytics/scope/", HTTP_HX_REQUEST="true")
        page_again = self.client.get("/monitor/analytics/?refresh=scope", HTTP_HX_REQUEST="true")
        self.assertContains(page_again, 'id="analytics-refresh"')
        self.assertEqual(scope.status_code, 200)
        payload = scope.json()
        self.assertEqual(set(payload), {"pins", "templates", "sources"})

    def test_upstream_empty_source_stays_selectable_and_refreshes(self):
        scope = SimpleNamespace(integration_keys={"analytics"})
        with (
            patch("apps.moab.entry.document_views.scope_for", return_value=scope),
            patch("apps.moab.entry.integrations.available", return_value=[
                {"key": "analytics", "description": "GA4"},
            ]),
            patch("apps.moab.entry.upstream_empty_sources", return_value={"analytics"}) as empty,
            patch("apps.moab.entry.document_views.drawer_for", return_value={"documents": []}),
            patch("apps.moab.entry.dashboard_templates.library", return_value=[]),
        ):
            scope.owner_sub = str(self.world.olive.pk)
            page = self.client.get("/monitor/analytics/")
            self.assertEqual(page.status_code, 200)
            button, = html.fromstring(page.content).xpath(
                '//div[@id="selector-integrations"]/button[@data-key="analytics"]'
            )
            self.assertEqual(button.get("data-state"), "ready")
            self.assertIsNone(button.get("aria-disabled"))
            self.assertEqual(len(button.xpath('.//*[@data-upstream-status and not(@hidden)]'
                                              '//*[@aria-label="Payload | No data yet upstream"]')), 1)
            url = "/monitor/analytics/scope/"
            self.assertTrue(self.client.get(url).json()["sources"]["analytics"]["upstream_empty"])
            empty.return_value = set()
            state = self.client.get(url).json()["sources"]["analytics"]
            self.assertFalse(state["upstream_empty"])
            self.assertEqual(state["state"], "ready")

    def test_scope_refresh_skips_page_context_and_keeps_the_unannotated_library(self):
        from apps.moab import dashboard_templates
        from apps.moab.boards.models import Pin

        Pin.objects.create(
            owner_sub=str(self.world.olive.pk), kind=Pin.TEMPLATE, title="Ops board",
            template_key="opsboard", version=1, spec_key="opsboard-v1", binding="exact", audience=[],
        )
        with (
            patch("apps.moab.entry.query_history.read", side_effect=AssertionError("question history")),
            patch("apps.moab.entry.dashboard_templates.audience_choices", side_effect=AssertionError("template audience")),
        ):
            scope = self.client.get("/monitor/analytics/scope/", HTTP_HX_REQUEST="true")
        self.assertEqual(scope.status_code, 200, scope.content)
        payload = scope.json()
        self.assertEqual(payload["templates"], dashboard_templates.library(self.world.olive))
        for row in payload["templates"]:
            self.assertNotIn("rotation_kind", row)
            self.assertNotIn("rotating", row)
        system = next(pin for pin in payload["pins"] if pin.get("system"))
        self.assertEqual(system["id"], "opsboard")
        self.assertEqual(system["rotation_kind"], "template")
        self.assertIn("rotating", system)
        self.assertIn("marks", system)
        page = self.client.get("/monitor/analytics/")
        self.assertContains(page, 'data-rotation-kind="template" data-rotation-id="opsboard"', count=2)
        self.assertContains(page, 'id="question"')

    def test_an_htmx_poll_does_not_save_board_state(self):
        result = Generation(integration=SimpleNamespace(key="github"), ok=True)
        rendered = (result, {"shape": "board"}, {"period": "today"})
        payload = {"pin": 1, "params": {"period": "today"}, "timezone": "UTC"}
        with (
            patch("apps.moab.query_views._owned_pin", return_value=SimpleNamespace(spec={}, spec_key="board")),
            patch("apps.moab.query_views._render", return_value=rendered),
            patch("apps.moab.query_views.boards.board_state", return_value=({}, [])),
            patch("apps.moab.query_views.boards.save_board_state") as save,
        ):
            polled = self.client.post(
                "/monitor/analytics/rerun",
                urlencode({"payload": json.dumps(payload)}),
                content_type="application/x-www-form-urlencoded; charset=UTF-8",
                HTTP_HX_REQUEST="true",
            )
            self.assertEqual(polled.status_code, 200, polled.content)
            self.assertTrue(polled.headers["X-ABOS-Section-Scope"])
            save.assert_not_called()
            chosen = self.client.post(
                "/monitor/analytics/rerun",
                json.dumps(payload),
                content_type="application/json",
            )
            self.assertEqual(chosen.status_code, 200, chosen.content)
            save.assert_called_once()

    def test_chart_poll_skips_a_focused_island_and_template_draws_bump_revision(self):
        shell = Path("apps/moab/static/shell/shell.js").read_text()
        self.assertIn("island.contains(document.activeElement)", shell)
        templates = Path("apps/moab/static/shell/templates.js").read_text()
        draw = templates.split("function draw(items)", 1)[1].split("async function send", 1)[0]
        self.assertIn("revision += 1", draw)
