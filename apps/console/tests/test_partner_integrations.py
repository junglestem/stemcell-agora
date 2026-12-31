import json
import os
import re
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse
from lxml import html

from apps.access import services as access
from apps.commondata import services as shared
from apps.commondata.services import system_beat_seconds
from apps.commondata.collector.http import Http
from apps.commondata.collector.pollers import github, websites
from apps.commondata.collector.pollers.qbo_auth import access_pair
from apps.commondata.collector.heartbeat import effective_cadence, snap_down
from apps.commondata.collector.schedule import _reload_clock, cycle
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.collector.vault import ANALYTICS_KEY, KEY_ENV, resolve
from apps.commondata.collector.website_sites import probe_targets, seed_rows
from apps.core.services import utcnow
from config.testkit import RealCommitTestCase, World, member, github_fixture_dates


class PartnerIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.operator = member(cls.world.olive, cls.world.acme, "op@acme.example",
                              (cls.world.acme_root, "moab.operator"))

    def setUp(self):
        self.url = reverse("console:partner_integrations")
        self.client.force_login(self.world.olive)
        self.key = Fernet.generate_key()
        patcher = patch.dict(os.environ, {KEY_ENV: self.key.decode()})
        patcher.start()
        self.addCleanup(patcher.stop)

    def detail(self, key):
        return reverse("console:partner_integration_detail", args=[key])

    def test_credential_headings_for_the_fleet(self):
        expected = {
            "proxmox": ("Token ID", "Token secret"),
            "homeassistant": ("Token",),
            "unifi_home": ("Username", "Password", "API key"),
            "render": ("Read-only Render API key",),
            "square": ("Access token",),
            "plaid": ("Client ID", "Secret", "Access token"),
            "plaid_demo": ("Client ID", "Secret", "Access token"),
            "github": ("Token",),
            "godaddy": ("API key", "API secret"),
            "porkbun": ("API key", "Secret API key"),
            "grafana": ("Read token",),
            "websites": (),
            "quickbooks": ("Client ID", "Client secret", "Access token", "Refresh token"),
            "quickbooks_demo": ("Client ID", "Client secret", "Access token", "Refresh token"),
            "analytics": ("Service-account JSON",),
            "meta": ("System user token",),
        }
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        page = self.client.get(self.url)
        self.assertEqual({row["key"] for row in page.context["disabled_rows"]}, expected.keys())
        for key, labels in expected.items():
            with self.subTest(integration=key):
                response = self.client.get(self.detail(key))
                credentials = response.context["row"]["credentials"]
                self.assertEqual(tuple(credential["label"] for credential in credentials), labels)
                # The shared SVG must stay bounded even before the stylesheet loads.
                heading = '<h3 class="card-glyph-heading"><span class="card-glyph-tile" aria-hidden="true">'
                self.assertContains(response, heading, count=len(credentials))
                self.assertContains(
                    response, heading + '<svg width="18" height="18"',
                    count=len(credentials),
                )
                for credential in credentials:
                    name, label = credential["name"], credential["label"]
                    self.assertContains(response, f"</span> {label}</h3>")
                    self.assertContains(response, f'name="{name}"')
                    self.assertNotContains(response, f"</span> {name}</h3>")

    def test_meta_card_uses_the_shipped_brand_mark(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        response = self.client.get(self.url)
        meta = next(row for row in response.context["disabled_rows"] if row["key"] == "meta")
        icon = "shell/img/integrations/meta.svg"
        self.assertEqual(meta["mark"]["icon"], icon)
        self.assertIsNotNone(finders.find(icon))
        self.assertContains(response, f'<img src="/static/{icon}" alt="" width="24" height="24">', html=True)

    def test_owner_only_listing_and_mutations(self):
        response = self.client.get(self.url)
        html = response.content.decode()
        self.assertIn("<title>Integrations · ", html)
        self.assertIn("<h1>Integrations</h1>", html)
        self.assertNotIn('id="model-legend"', html)
        self.assertIn('aria-label="API | —"', html)
        self.assertNotIn('aria-label="API | 300s', html)
        self.assertIn(f"every {system_beat_seconds()}s", html)
        self.assertIn('title="Integrations" data-section-link aria-current="page"><span>Integrations</span>', html)
        self.assertIn('aria-label="Breadcrumb">/ Configure / Integrations</nav>', html)
        self.assertIn("Integrations <small>Configure / Integrations</small>", html)
        self.assertNotRegex(html, r"(?i)partner integrations")
        guide = self.client.get(reverse("core:app_help_view")).content.decode()
        self.assertNotRegex(guide, r"(?i)partner integrations")
        self.assertContains(response, 'role="switch"', count=16)
        self.client.force_login(self.operator)
        self.assertNotContains(self.client.get("/"), self.url)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(self.detail("github")).status_code, 404)
        self.assertEqual(self.client.post(self.detail("github"), {"action": "reveal"}).status_code, 404)

    def test_list_and_health_show_the_system_heartbeat(self):
        node = self.world.acme_root.pk
        call_command("seed_collector_config", org_node_id=node, stdout=StringIO())
        now = utcnow()
        # Inside two beats (600s). A fact older than that window is stale.
        fire = now - timedelta(seconds=100)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_fire_mark, due_at, last_success_at, cadence_anchor)
                VALUES ('github', %s, %s, %s, %s)
            """, (fire, fire + timedelta(seconds=600), fire, fire))
            integration = {"key": "github", "org_node_id": node, "rbac_domain": "operations", "public": False}
            stage_records(cursor, integration, [Record(dataset, "one", {"present": True, **github_fixture_dates(fire)}) for dataset in github.DATASETS], fire)
            cursor.execute("""
                UPDATE facts_fact SET staged_at = %s
                WHERE endpoint_id IN (SELECT id FROM facts_endpoint WHERE integration_key = 'github')
            """, (fire,))

        page = self.client.get(self.url)
        row = next(row for row in page.context["enabled_rows"] if row["key"] == "github")
        self.assertEqual(row["cadence_seconds"], 300)
        self.assertEqual(row["api"]["value"], "Connected")
        self.assertEqual(row["list_badge"]["value"], "300s (auto)")
        self.assertEqual(row["list_badge"]["tone"], "positive")
        self.assertContains(page, 'aria-label="API | Connected"')
        self.assertContains(page, 'class="partner-integration-cadence">300s (auto)</td>')
        self.assertContains(self.client.get(self.detail("github")), 'aria-label="Beat | 300s (auto)"')
        health = self.client.get(reverse("console:integration_health")).content.decode()
        card = health[health.index('id="github"'):health.index("</article>", health.index('id="github"'))]
        self.assertIn('aria-label="Beat | 300s (auto)"', card)

    def test_auto_cadence_stays_on_the_heartbeat_until_a_manual_pin(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_mode = 'auto', cadence_seconds = 300, aligned_beat_seconds = 300
                WHERE integration_key = 'github'
            """)
            cursor.execute("""
                INSERT INTO collector_state (
                    integration_key, last_fire_mark, due_at, last_success_at, consecutive_dittos
                ) VALUES ('github', %s, %s, %s, 0)
            """, (now, now + timedelta(seconds=300), now))

        def shown():
            page = self.client.get(self.url)
            row = next(row for row in page.context["enabled_rows"] if row["key"] == "github")
            fragment = self.client.get(reverse("console:partner_integrations_refresh"), HTTP_HX_REQUEST="true")
            return row["list_badge"]["value"], fragment

        self.assertEqual(shown()[0], "300s (auto)")
        for seconds in (600, 900):
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE collector_integration SET cadence_seconds = %s WHERE integration_key = 'github'",
                    (seconds,),
                )
            value, fragment = shown()
            self.assertEqual(value, "300s (auto)")
            html = fragment.content.decode()
            card = html[html.index('id="github"'):html.index("</tr>", html.index('id="github"'))]
            self.assertIn('class="partner-integration-cadence">300s (auto)</td>', card)

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_seconds = 900, aligned_beat_seconds = 900, cadence_mode = 'manual'
                WHERE integration_key = 'github'
            """)
        value, fragment = shown()
        self.assertEqual(value, "900s (manual)")
        html = fragment.content.decode()
        card = html[html.index('id="github"'):html.index("</tr>", html.index('id="github"'))]
        self.assertIn('class="partner-integration-cadence">900s (manual)</td>', card)
        self.assertContains(self.client.get(self.detail("github")), 'aria-label="Beat | 900s (manual)"')

    def test_a_paced_wait_does_not_replace_the_cadence_badge(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'godaddy'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, paced_continuation)
                VALUES ('godaddy', %s, true)
            """, (now + timedelta(minutes=15),))
        with patch("apps.commondata.partner_integrations.timezone.now", return_value=now):
            self.assertContains(self.client.get(self.url), 'class="partner-integration-cadence">300s (auto)</td>')
            self.assertContains(self.client.get(self.detail("godaddy")), 'aria-label="Beat | 300s (auto)"')
        with patch("apps.commondata.partner_integrations.timezone.now", return_value=now + timedelta(minutes=15)):
            self.assertContains(self.client.get(self.url), 'class="partner-integration-cadence">300s (auto)</td>')
            self.assertContains(self.client.get(self.detail("godaddy")), 'aria-label="Beat | 300s (auto)"')

    @override_settings(COMPOSER_MODEL="")
    def test_badges_use_collector_state_even_when_dataset_coverage_disagrees(self):
        node = self.world.acme_root.pk
        call_command("seed_collector_config", org_node_id=node, stdout=StringIO())
        now = utcnow()
        # Classic datasets observed for UniFi Home in the live diagnosis on #286.
        unifi_staged = (
            "stat_health", "stat_sites", "stat_sysinfo", "stat_dashboard", "stat_dpi", "stat_sitedpi",
            "stat_session", "stat_ccode", "stat_current-channel", "stat_fwupdate_latest-version",
            "rest_networkconf", "rest_usergroup", "list_usergroup", "list_wlangroup", "list_extension",
            "cnt_alarm", "site",
        )
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, model_override = %s
                WHERE integration_key IN ('github', 'unifi_home')
            """, ("anthropic/claude-sonnet-4.6",))
            for key, datasets in (("github", github.DATASETS), ("unifi_home", unifi_staged)):
                integration = {"key": key, "org_node_id": node, "rbac_domain": "operations", "public": False}
                stage_records(cursor, integration, [Record(dataset, "one", {"present": True, **github_fixture_dates(now),
                                                                        "time": int(now.timestamp())}) for dataset in datasets], now)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_success_at, consecutive_failures, last_error_class)
                VALUES ('github', %s, 0, NULL), ('unifi_home', %s, 1, 'HTTP_429')
            """, (now, now))
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 1800 WHERE integration_key = 'github'")
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 3600 WHERE integration_key = 'unifi_home'")

        page = self.client.get(self.url)
        rows = {row["key"]: row for row in page.context["enabled_rows"] + page.context["disabled_rows"]}
        self.assertEqual(rows["unifi_home"]["api"]["value"], "Broken")
        self.assertEqual(rows["github"]["api"]["value"], "Connected")
        self.assertEqual(rows["github"]["list_badge"]["value"], "300s (auto)")
        self.assertEqual(rows["github"]["list_badge"]["tone"], "positive")
        self.assertEqual(rows["github"]["list_badge"]["cadence_mode"], "auto")
        self.assertEqual(rows["unifi_home"]["list_badge"]["value"], "300s (auto)")
        self.assertEqual(rows["unifi_home"]["list_badge"]["tone"], "negative")
        self.assertEqual(rows["analytics"]["list_badge"]["value"], "300s (auto)")
        self.assertEqual(rows["analytics"]["list_badge"]["tone"], "neutral")
        self.assertContains(page, 'class="lv-badge lv-badge--negative" aria-label="API | Broken"')
        self.assertContains(page, 'class="partner-integration-cadence">300s (auto)</td>')
        self.assertContains(page, 'aria-label="API | Connected"')
        self.assertNotContains(page, 'id="model-legend"')
        self.assertContains(page, '<span class="lv-badge-copy">Connected</span>')
        self.assertNotContains(page, '<span class="lv-badge-copy">Partial</span>')
        self.assertContains(page, '<span class="lv-badge-copy">Broken</span>')
        self.assertContains(page, '<span class="lv-badge-sizer" aria-hidden="true">Connected</span>')
        self.assertContains(page, '<span class="lv-badge-sizer" aria-hidden="true">86400s (manual)</span>')
        self.assertNotContains(page, "Beat |")
        html = page.content.decode()

        def table_row(key):
            start = html.index(f'id="{key}"')
            return html[start:html.index("</tr>", start)]

        github_card = table_row("github")
        self.assertLess(github_card.index('aria-label="API | Connected"'), github_card.index(">Enabled<"))
        self.assertIn('class="lv-badge lv-badge--positive"', github_card)
        self.assertLess(github_card.index(">Enabled<"), github_card.index('role="switch"'))
        self.assertIn('aria-checked="true"', github_card)
        analytics_card = table_row("analytics")
        self.assertIn('class="lv-badge lv-badge--neutral" aria-label="API | —"', analytics_card)
        self.assertLess(analytics_card.index(">Disabled<"), analytics_card.index('role="switch"'))
        self.assertIn('aria-checked="false"', analytics_card)
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'aria-label="API | Connected | Claude Sonnet 4.6"')
        self.assertContains(detail, ">Connected<")
        self.assertContains(detail, 'aria-label="Beat | 300s (auto)"')
        self.assertNotContains(detail, 'id="model-legend"')
        health = self.client.get(reverse("console:integration_health"))
        self.assertContains(health, 'aria-label="API | Connected"')
        self.assertContains(health, 'aria-label="API | Broken"')
        self.assertNotContains(health, "Dataset issues")

    def test_labels_follow_the_current_connection_environment(self):
        self.assertNotContains(self.client.get(self.url), "QuickBooks Demo")
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET settings = CASE integration_key
                    WHEN 'quickbooks' THEN settings - 'QBO_ENVIRONMENT'
                    ELSE '{"SQUARE_ENVIRONMENT": "Sandbox"}'::jsonb
                END, enabled = true
                WHERE integration_key IN ('quickbooks', 'square')
            """)

        health_url = reverse("console:integration_health")
        board_url = reverse("shell:source", args=["quickbooks"])
        for url in (self.url, health_url, board_url):
            page = self.client.get(url)
            self.assertContains(page, "QuickBooks Demo")
            self.assertContains(page, "Square Demo")
        self.assertEqual(page.context["board_title"], "QuickBooks Demo")

        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET settings = settings || '{"QBO_ENVIRONMENT": "production"}'::jsonb
                WHERE integration_key = 'quickbooks'
            """)

        for url in (self.url, health_url, board_url):
            page = self.client.get(url)
            self.assertContains(page, "QuickBooks")
            self.assertContains(page, "Square Demo")
        self.assertEqual(page.context["board_title"], "QuickBooks")

    def test_quickbooks_labels_distinguish_sandbox_twin_from_production(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO(),
                     integration_settings='{"QBO_ENVIRONMENT": "production"}')
        production = self.client.get(self.detail("quickbooks"))
        demo = self.client.get(self.detail("quickbooks_demo"))
        heading, = html.fromstring(production.content).xpath('//*[@id="partner-integration-detail"]//h1')
        self.assertEqual(heading.text_content().strip(), "QuickBooks")
        mark, = heading.xpath("img")
        self.assertEqual(mark.get("src"), "/static/shell/img/integrations/quickbooks.svg")
        self.assertEqual(mark.get("alt"), "")
        self.assertNotContains(production, "QuickBooks Demo")
        self.assertContains(demo, "QuickBooks Demo")
        self.assertContains(self.client.get(self.url), "QuickBooks Demo")
        # Capture health lists enabled connections. Exercise the post-onboarding state.
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('quickbooks', 'quickbooks_demo')
            """)
        health = self.client.get(reverse("console:integration_health"))
        tree = html.fromstring(health.content)
        names = {}
        for card in tree.xpath('//*[@id="main"]//article[contains(@class,"capture-card") and @id!="capture-totals"]'):
            heading, = card.xpath('.//h2[contains(@class,"capture-health-name")]')
            names[card.get("id")] = heading.text_content().strip()
        self.assertEqual(names, {"quickbooks": "QuickBooks", "quickbooks_demo": "QuickBooks Demo"})
        self.assertEqual(tree.xpath('//*[@id="main"]//select'), [])

    def test_plaid_labels_distinguish_sandbox_twin_from_production(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO(),
                     integration_settings='{"PLAID_ENVIRONMENT": "production"}')
        production = self.client.get(self.detail("plaid"))
        demo = self.client.get(self.detail("plaid_demo"))
        self.assertContains(production, "Plaid")
        self.assertNotContains(production, "Plaid Demo")
        self.assertContains(demo, "Plaid Demo")

    def test_unassigned_integration_is_owner_only(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        grants = {("operations", "read", self.world.acme_root.pk)}
        self.assertIn("websites", shared.moab_integration_keys(grants, actor=self.world.olive))
        self.assertNotIn("websites", shared.moab_integration_keys(grants, actor=self.operator))
        self.assertEqual(self.client.post(self.detail("websites"), {
            "action": "save", "department": "operations",
        }).status_code, 302)
        self.assertIn("websites", shared.moab_integration_keys(grants, actor=self.operator))

    def test_save_reports_department_removed_after_form_load(self):
        actor, tenant = self.world.olive, self.world.acme
        code = shared.add_department(actor=actor, tenant=tenant, name="Research")
        self.assertContains(self.client.get(self.detail("github")), "Research")
        lock_department = access.lock_department

        def remove_before_validation(selected_tenant, selected_code):
            with patch.object(access, "lock_department", lock_department):
                shared.remove_department(actor=actor, tenant=tenant, code=code)
            lock_department(selected_tenant, selected_code)

        with patch.object(access, "lock_department", side_effect=remove_before_validation):
            response = self.client.post(self.detail("github"), {
                "action": "save", "department": code,
                "GITHUB_TOKEN": "fixture-original",
            })
        self.assertContains(response, "Select a department.", status_code=400)

    def test_save_locks_department_in_transaction_before_touching_integration(self):
        outer_depth = len(connection.atomic_blocks)
        statements = []

        def record_save_queries(execute, sql, params, many, context):
            if len(connection.atomic_blocks) > outer_depth:
                statements.append((" ".join(sql.split()), params))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record_save_queries):
            response = self.client.post(self.detail("github"), {
                "action": "save", "department": "operations",
                "GITHUB_TOKEN": "fixture-original",
            })
        self.assertEqual(response.status_code, 302)
        lock_index = next(i for i, (sql, _) in enumerate(statements)
                          if "FROM public.tenant_department" in sql and "FOR UPDATE" in sql)
        self.assertEqual(statements[lock_index][1], (self.world.acme.pk, "operations"))
        integration_index = next(i for i, (sql, _) in enumerate(statements) if "collector_integration" in sql)
        self.assertLess(lock_index, integration_index)
        self.assertContains(self.client.post(reverse("console:departments"), {
            "action": "remove", "code": "operations",
        }), "assigned integrations")

    def test_required_department_onboarding_rotation_and_poll(self):
        values = {"action": "save", "GITHUB_TOKEN": "fixture-original"}
        self.assertEqual(self.client.post(self.detail("github"), values).status_code, 400)
        self.assertEqual(self.client.post(self.detail("github"), values | {"department": "missing"}).status_code, 400)
        self.assertEqual(self.client.post(self.detail("github"), values | {"department": "operations"}).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled, department_code FROM collector_integration WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone(), (True, "operations"))
            cursor.execute("SELECT ciphertext FROM collector_credential WHERE integration_key = 'github'")
            ciphertext = bytes(cursor.fetchone()[0])
        self.assertNotIn(b"fixture-original", ciphertext)
        self.assertEqual(Fernet(self.key).decrypt(ciphertext), b"fixture-original")
        panel = self.client.get(self.detail("github"))
        self.assertNotContains(panel, "fixture-original")
        self.assertContains(panel, 'aria-label="Token (stored)"')
        self.assertContains(panel, 'name="credential_name" value="GITHUB_TOKEN"', count=2)
        self.assertContains(panel, 'name="GITHUB_TOKEN"')
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "reveal", "credential_name": "GITHUB_TOKEN",
        }).json(), {"value": "fixture-original"})
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "rotate", "credential_name": "GITHUB_TOKEN",
            "GITHUB_TOKEN": "fixture-replacement",
        }).status_code, 302)
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "save", "department": "finance",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT department_code FROM collector_integration WHERE integration_key = 'github'")
            self.assertEqual(cursor.fetchone(), ("finance",))
        poll = Mock(return_value=[])
        cycle(
            connection, now=snap_down(datetime.now(timezone.utc), 300),
            registry={"github": Mock(poll=poll)},
            environ={KEY_ENV: self.key.decode(), "GITHUB_TOKEN": "fixture-legacy"},
        )
        self.assertEqual(poll.call_args.args[0], {"GITHUB_TOKEN": "fixture-replacement"})

    def test_backport_is_per_integration_idempotent_and_reversible_without_output(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        out, err = StringIO(), StringIO()
        options = {"database": connection.alias, "stdout": out, "stderr": err}
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fixture-legacy"}):
            call_command("backport_collector_credentials", "github", **options)
            with connection.cursor() as cursor:
                cursor.execute("SELECT integration_key, ciphertext FROM collector_credential")
                key, ciphertext = cursor.fetchone()
                self.assertEqual(key, "github")
                self.assertEqual(Fernet(self.key).decrypt(bytes(ciphertext)), b"fixture-legacy")
            call_command("backport_collector_credentials", "github", **options)
            call_command("backport_collector_credentials", "github", rollback=True, **options)
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_credential")
            self.assertEqual(cursor.fetchone(), (0,))
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_render_read_only_key_can_be_entered_and_resolved(self):
        self.assertContains(self.client.get(self.detail("render")), "Read-only Render API key")
        self.assertEqual(self.client.post(self.detail("render"), {
            "action": "save", "department": "operations",
            "RENDER_API_KEY": "fixture-render", "RENDER_OWNER_ID": "fixture-owner",
        }).status_code, 302)
        credentials = resolve(connection, "render", ["RENDER_API_KEY"], {KEY_ENV: self.key.decode()})
        self.assertEqual(credentials, {"RENDER_API_KEY": "fixture-render"})

    def test_analytics_validates_json_and_backports_file_contents(self):
        payload = {"action": "save", "department": "sales_marketing",
                   "GA_PROPERTY_IDS": "123,456"}
        document = json.dumps({"type": "service_account", "client_email": "fixture@example.test",
                               "private_key": "fixture-private-material"})
        self.assertEqual(self.client.post(self.detail("analytics"), payload | {ANALYTICS_KEY: "/secret/file.json"}).status_code, 400)
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        output = StringIO()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "service-account.json"
            path.write_text(document, encoding="utf-8")
            with patch.dict(os.environ, {ANALYTICS_KEY: str(path)}):
                call_command("backport_collector_credentials", "analytics", database=connection.alias, stdout=output)
            path.unlink()
            self.assertEqual(resolve(connection, "analytics", [ANALYTICS_KEY], {
                KEY_ENV: self.key.decode(), ANALYTICS_KEY: str(path),
            }), {ANALYTICS_KEY: document})
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.client.post(self.detail("analytics"), payload).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT target_scope->>'account' FROM collector_integration WHERE integration_key = 'analytics'")
            self.assertEqual(json.loads(cursor.fetchone()[0]), ["123", "456"])

    def test_quickbooks_onboarding_initializes_existing_collector_pair_store(self):
        now = datetime.now(timezone.utc)
        payload = {
            "action": "save", "department": "finance",
            "QBO_REALM_ID": "123", "QBO_ENVIRONMENT": "sandbox",
            "QBO_CLIENT_ID": "fixture-client", "QBO_CLIENT_SECRET": "fixture-client-secret",
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
            "access_expires_at": (now + timedelta(hours=1)).isoformat(),
            "refresh_expires_at": (now + timedelta(days=1)).isoformat(),
        }
        self.assertEqual(self.client.post(self.detail("quickbooks"), payload | {"refresh_expires_at": now.isoformat()}).status_code, 400)
        self.assertEqual(self.client.post(self.detail("quickbooks"), payload).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("SELECT ciphertext FROM collector_secret.oauth_token WHERE integration_key = 'quickbooks'")
            self.assertNotIn(b"fixture-refresh", bytes(cursor.fetchone()[0]))
        http = Mock()
        pair = access_pair(
            connection, {KEY_ENV: self.key.decode()}, payload["QBO_REALM_ID"], now, http,
            environment=payload["QBO_ENVIRONMENT"],
        )
        self.assertEqual(pair["access_token"], "fixture-access")
        self.assertEqual(pair["refresh_token"], "fixture-refresh")
        http.request.assert_not_called()
        loaded = self.client.get(self.detail("quickbooks"))
        for name in ("access_token", "refresh_token"):
            self.assertContains(loaded, f'id="credential-{name}"')
            self.assertNotContains(loaded, f'name="{name}"')
        self.assertContains(loaded, 'data-show', count=2)
        self.assertContains(loaded, 'data-copy', count=2)
        self.assertContains(loaded, 'data-credential-rotate', count=2)
        self.assertNotContains(loaded, "fixture-refresh")
        self.assertNotContains(loaded, "fixture-access")
        self.assertNotContains(loaded, "Apply credential")
        self.assertNotContains(loaded, "Apply and enable")

    def test_seeded_quickbooks_hides_legacy_access_token_vault_setup(self):
        """Production cutover left QBO_ACCESS_TOKEN in credential_env; oauth_token is the real pair."""
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO(),
                     integration_settings='{"QBO_ENVIRONMENT": "production", "QBO_REALM_ID": "9130352771655956"}')
        now = datetime.now(timezone.utc)
        pair = {
            "system": "production-9130352771655956",
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
            "access_expires_at": (now + timedelta(hours=1)).isoformat(),
            "refresh_expires_at": (now + timedelta(days=1)).isoformat(),
        }
        ciphertext = Fernet(self.key).encrypt(json.dumps(pair).encode())
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'finance',
                    credential_env = ARRAY['QBO_ACCESS_TOKEN']
                WHERE integration_key = 'quickbooks'
            """, (self.world.acme.pk,))
            cursor.execute("""
                INSERT INTO collector_secret.oauth_token (integration_key, ciphertext)
                VALUES ('quickbooks', %s)
            """, (ciphertext,))
        page = self.client.get(self.detail("quickbooks"))
        credentials = page.context["row"]["credentials"]
        self.assertEqual(
            [(credential["name"], credential["label"], credential["stored"], credential.get("vault_actions"))
             for credential in credentials],
            [
                ("access_token", "Access token", True, None),
                ("refresh_token", "Refresh token", True, None),
            ],
        )
        self.assertContains(page, 'id="credential-access_token"', count=1)
        self.assertContains(page, 'id="credential-refresh_token"', count=1)
        self.assertNotContains(page, 'name="access_token"')
        self.assertNotContains(page, 'name="QBO_ACCESS_TOKEN"')
        self.assertNotContains(page, "Apply credential")
        self.assertNotContains(page, "Apply and enable")
        self.assertNotContains(page, ">Enable<")

    def test_unseeded_quickbooks_uses_enable_not_apply_credential(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        page = self.client.get(self.detail("quickbooks"))
        self.assertContains(page, ">Enable</button>")
        self.assertNotContains(page, "Apply credential")
        self.assertNotContains(page, "Apply and enable")
        self.assertContains(page, 'name="access_token"')
        self.assertContains(page, 'name="refresh_token"')

    def test_vault_setup_commits_without_an_apply_credential_button(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-initial",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("""
                DELETE FROM collector_credential
                WHERE integration_key = 'github' AND name = 'GITHUB_TOKEN'
            """)
        page = self.client.get(self.detail("github"))
        self.assertContains(page, 'name="GITHUB_TOKEN"')
        self.assertContains(page, 'hx-trigger="change, submit"')
        self.assertNotContains(page, "Apply credential")
        self.assertNotContains(page, "Apply and enable")
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "rotate", "credential_name": "GITHUB_TOKEN", "GITHUB_TOKEN": "fixture-loaded",
        }).status_code, 302)
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "reveal", "credential_name": "GITHUB_TOKEN",
        }).json(), {"value": "fixture-loaded"})

    def _seed(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())

    def _assign(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = %s
            """, [self.world.acme.pk, key])

    def test_cadence_change_round_trips_for_every_integration(self):
        self._seed()
        listing = self.client.get(self.url)
        keys = [row["key"] for row in listing.context["enabled_rows"] + listing.context["disabled_rows"]]

        for key in keys:
            with self.subTest(key=key):
                saved = self.client.post(self.detail(key), {
                    "action": "set_cadence", "cadence_seconds": "601",
                }, HTTP_HX_REQUEST="true")
                self.assertEqual(saved.status_code, 200)
                self.assertContains(saved, "hidden")
                row = self.client.get(self.detail(key)).context["row"]
                self.assertEqual((row["cadence_mode"], row["cadence_seconds"]), ("manual", 601))
                with connection.cursor() as cursor:
                    clock = {"key": key}
                    _reload_clock(cursor, clock)
                self.assertEqual((clock["cadence_mode"], clock["cadence"]), ("manual", 601))

        listing = self.client.get(self.url)
        rows = listing.context["enabled_rows"] + listing.context["disabled_rows"]
        self.assertEqual(
            {row["key"]: row["list_badge"]["value"] for row in rows},
            dict.fromkeys(keys, "601s (manual)"),
        )

    def test_sidecar_mutations_return_only_the_affected_card(self):
        self._seed()
        options = {"HTTP_X_SHELL_DETAIL": "true"}
        cases = [
            ("github", {"action": "save", "department": "operations", "GITHUB_TOKEN": "fixture"}, False),
            ("github", {"action": "set_cadence", "cadence_seconds": "650"}, True),
            ("github", {"action": "set_request_budget", "request_budget": "12"}, True),
            ("github", {"action": "set_failure_backoff", "failure_backoff": "false"}, True),
            ("github", {"action": "auto_tune"}, True),
            ("github", {"action": "set_model", "model": "meta/muse-wonder"}, True),
            ("github", {"action": "set_department", "department": "finance"}, True),
            ("github", {"action": "rotate", "credential_name": "GITHUB_TOKEN", "GITHUB_TOKEN": "replacement"}, True),
            ("github", {"action": "disable"}, False),
            ("websites", {"action": "add_site", "name": "Example Shop",
                          "host": "example-shop.test", "url": "https://example-shop.test/"}, False),
            ("websites", {"action": "remove_site", "slug": "example-shop-test",
                          "return_to": "integration_list"}, False),
        ]
        for key, data, htmx in cases:
            with self.subTest(action=data["action"]):
                saved = self.client.post(self.detail(key), data, HTTP_HX_REQUEST=str(htmx).lower(), **options)
                self.assertContains(saved, f'id="{key}" hx-swap-oob="outerHTML" data-detail-saved-row=')
                self.assertNotContains(saved, 'id="partner-integration-cards"')
                self.assertEqual(saved.content.count(b'partner-integration-card"'), 1)
                if data["action"] == "set_cadence":
                    self.assertContains(saved, "650s (manual)")
                elif data["action"] == "set_request_budget":
                    self.assertContains(saved, 'value="12"')
                elif data["action"] in {"save", "disable"}:
                    self.assertContains(saved, f'aria-checked="{str(data["action"] == "save").lower()}"')

        undo = self.client.session["watched_site_undo"]["token"]
        restored = self.client.post(self.detail("websites"), {"action": "restore_site", "undo": undo}, **options)
        self.assertContains(restored, 'id="websites" hx-swap-oob="outerHTML"')
        rejected = self.client.post(self.detail("github"), {
            "action": "set_request_budget", "request_budget": "0",
        }, HTTP_HX_REQUEST="true", **options)
        self.assertNotContains(rejected, 'id="github" hx-swap-oob=', status_code=400)
        self.assertContains(self.client.get(self.url), 'hx-trigger="every 300s')

    def test_request_budget_and_failure_backoff_apply_on_change(self):
        rows, _departments = shared.partner_catalog(
            actor=self.world.olive, node=self.world.acme_root, selected=None,
        )
        github = next(row for row in rows if row["key"] == "github")
        self.assertEqual(github["request_budget"], 60)
        self.assertTrue(github["failure_backoff"])
        self.assertFalse(github["backing_off"])
        self._seed()
        self._assign("github")
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'name="request_budget"')
        self.assertContains(detail, 'class="row collector-setting"')
        self.assertContains(detail, "console/collector-settings.js")
        self.assertContains(detail, 'id="request-budget-github"')
        self.assertContains(detail, 'value="60"')
        self.assertContains(detail, 'hx-trigger="change, submit"')
        self.assertContains(detail, 'id="failure-backoff-github"')
        self.assertContains(detail, 'class="shell-switch"')
        self.assertContains(detail, 'aria-checked="true"')
        status = self.client.get(reverse("console:partner_integration_status", args=["github"]))
        self.assertNotContains(status, 'name="request_budget"')
        self.assertNotContains(status, 'name="failure_backoff"')

        saved = self.client.post(self.detail("github"), {
            "action": "set_request_budget", "request_budget": "12",
        }, HTTP_HX_REQUEST="true")
        self.assertEqual(saved.status_code, 200)
        self.assertContains(saved, 'value="12"')
        self.assertNotContains(saved, "Save")
        rejected = self.client.post(self.detail("github"), {
            "action": "set_request_budget", "request_budget": "0",
        }, HTTP_HX_REQUEST="true")
        self.assertEqual(rejected.status_code, 400)
        self.assertContains(
            rejected, "Enter the request budget as a whole number of requests from 1 to 1000000.", status_code=400,
        )
        self.assertContains(rejected, 'value="12"', status_code=400)
        self.assertRedirects(self.client.post(self.detail("github"), {
            "action": "set_request_budget", "request_budget": "15",
        }), self.detail("github"))

        far = utcnow() + timedelta(hours=20)
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_state (integration_key, due_at, consecutive_failures, backoff_until)
                VALUES ('github', %s, 4, %s)
                ON CONFLICT (integration_key) DO UPDATE
                SET due_at = EXCLUDED.due_at, consecutive_failures = EXCLUDED.consecutive_failures,
                    backoff_until = EXCLUDED.backoff_until
            """, [far, far])
        turned_off = self.client.post(self.detail("github"), {
            "action": "set_failure_backoff", "failure_backoff": "false",
        }, HTTP_HX_REQUEST="true")
        self.assertEqual(turned_off.status_code, 200)
        self.assertContains(turned_off, 'aria-checked="false"')
        self.assertContains(turned_off, 'class="shell-switch"')
        self.assertContains(turned_off, 'name="failure_backoff" value="true"')
        self.assertNotContains(turned_off, "primary")
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT request_budget, failure_backoff, consecutive_failures, backoff_until, due_at
                FROM collector_integration i
                JOIN collector_state s ON s.integration_key = i.integration_key
                WHERE i.integration_key = 'github'
            """)
            budget, backoff, failures, waiting, due = cursor.fetchone()
        self.assertEqual((budget, backoff, failures, waiting), (15, False, 4, None))
        self.assertLess(due, far)

    def test_system_beat_has_one_owner_only_editor_and_updates_auto_sidecars(self):
        from apps.tenancy import services as tenancy

        self._seed()
        self._assign("github")
        health_url = reverse("console:integration_health")
        beat_data = {"action": "set_system_beat", "system_beat_seconds": "600"}
        versions = tenancy.setting_versions(self.world.acme, tenancy.SYSTEM_HEARTBEAT)

        self.assertNotContains(self.client.get(health_url), 'name="system_beat_seconds"')
        self.assertContains(self.client.get(self.url), 'name="system_beat_seconds"', count=1)
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'aria-label="Beat | 300s (auto)"')
        self.assertContains(detail, 'max="86400"')
        self.assertContains(detail, "Empty follows the system heartbeat (300 seconds).")
        self.assertContains(detail, "observations within 600 seconds at this cadence")
        self.assertContains(detail, "The ceiling is 24 hours, with a dataset coverage window of 48 hours.")
        self.assertContains(detail, 'data-cadence-note')
        self.assertContains(detail, 'data-heartbeat="300"')
        self.assertNotContains(detail, 'name="system_beat_seconds"')
        self.assertContains(detail, 'name="cadence_seconds"')
        self.assertContains(detail, 'placeholder="Auto"')

        self.assertRedirects(self.client.post(self.detail("github"), {
            "action": "save", "department": "operations",
            "system_beat_seconds": "600", "cadence_seconds": "60",
        }), self.url)
        self.assertEqual(versions.count(), 1)
        self.assertRedirects(self.client.post(self.url, beat_data), self.url)
        github = self.client.get(self.detail("github"))
        self.assertContains(github, 'aria-label="Beat | 60s (manual)"')
        self.assertContains(github, "This cadence is manual (60 seconds).")
        self.assertContains(github, "observations within 120 seconds at this cadence")
        self.assertContains(github, 'data-heartbeat="600"')
        proxmox = self.client.get(self.detail("proxmox"))
        self.assertContains(proxmox, 'aria-label="Beat | 600s (auto)"')
        self.assertContains(proxmox, "Empty follows the system heartbeat (600 seconds).")
        self.assertContains(proxmox, "observations within 1200 seconds at this cadence")
        self.assertContains(proxmox, 'data-heartbeat="600"')
        self.assertRedirects(self.client.post(self.url, beat_data), self.url)
        self.assertEqual(versions.count(), 2)
        self.assertContains(self.client.post(self.url, {**beat_data, "system_beat_seconds": "0"}),
                            "Enter the system beat as a whole number of seconds from 1 to 3600.",
                            status_code=400)

        admin = member(self.world.olive, self.world.acme, "admin@acme.example",
                       (self.world.acme_root, "agora.tenant_admin"))
        self.client.force_login(admin)
        self.assertNotContains(self.client.get(health_url), 'name="system_beat_seconds"')
        self.assertEqual(self.client.post(self.url, {**beat_data, "system_beat_seconds": "900"}).status_code, 404)
        self.assertEqual(versions.count(), 2)

    def test_the_cadence_note_is_twice_the_entered_value_or_the_live_beat(self):
        from apps.commondata.partner_integrations import _cadence_note

        entered = _cadence_note("manual", 21600, 300)
        self.assertIn("This cadence is manual (21600 seconds).", entered)
        self.assertIn("observations within 43200 seconds at this cadence", entered)
        blank = _cadence_note("auto", 300, 300)
        self.assertIn("Empty follows the system heartbeat (300 seconds).", blank)
        self.assertIn("observations within 600 seconds at this cadence", blank)
        shifted = _cadence_note("auto", 600, 600)
        self.assertIn("Empty follows the system heartbeat (600 seconds).", shifted)
        self.assertIn("observations within 1200 seconds at this cadence", shifted)

    def test_scheduler_controls_and_posts_are_owner_only(self):
        self._seed()
        self._assign("github")
        self._assign("websites")
        page = self.client.get(self.url)
        self.assertContains(page, 'name="max_threads"')
        self.assertContains(page, 'draggable="true"', count=2)
        self.assertEqual([row["key"] for row in page.context["enabled_rows"]], ["websites", "github"])
        self.assertContains(self.client.post(self.url, {
            "action": "set_max_threads", "max_threads": "0",
        }), "Enter max threads as a positive whole number", status_code=400)
        self.assertContains(self.client.post(self.url, {
            "action": "set_run_order", "run_order": ["websites", "analytics"],
        }), "The integration list changed", status_code=400)

        self.assertRedirects(self.client.post(self.detail("websites"), {"action": "disable"}), self.url)
        page = self.client.get(self.url)
        disabled = page.context["disabled_rows"]
        self.assertIn("websites", [row["key"] for row in disabled])
        self.assertEqual([row["name"] for row in disabled], sorted((row["name"] for row in disabled), key=str.casefold))
        self.assertContains(page, 'draggable="true"', count=1)
        self.assertRedirects(self.client.post(self.detail("websites"), {
            "action": "save", "department": "operations",
        }), self.url)
        page = self.client.get(self.url)
        self.assertEqual([row["key"] for row in page.context["enabled_rows"]], ["github", "websites"])

        admin = member(self.world.olive, self.world.acme, "admin@acme.example",
                       (self.world.acme_root, "agora.tenant_admin"))
        self.client.force_login(admin)
        health = self.client.get(reverse("console:integration_health"))
        self.assertNotContains(health, 'name="max_threads"')
        self.assertNotContains(health, 'draggable="true"')
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {
            "action": "set_max_threads", "max_threads": "4",
        }).status_code, 404)
        self.assertEqual(self.client.post(self.url, {
            "action": "set_run_order", "run_order": ["github", "websites"],
        }).status_code, 404)

    def test_health_tracks_enabled_integrations_on_page_load_and_refresh(self):
        self._seed()
        self._assign("github")
        health_url = reverse("console:integration_health")
        refresh_url = reverse("console:integration_health_refresh")

        def assert_health_cards(expected):
            for url in (health_url, refresh_url):
                response = self.client.get(url, HTTP_HX_REQUEST="true")
                body = response.content.decode()
                self.assertEqual(re.findall(r'<article class="list-card capture-card" id="([^"]+)">', body),
                                 ["capture-totals", *expected] if url == health_url else expected)
                for key in expected:
                    treatment = ' class="on-dark"' if key == "github" else ""
                    self.assertContains(
                        response, f'/integrations/{key}.svg" alt="" width="24" height="24"{treatment}>', count=1,
                    )
                self.assertNotContains(response, "collector-integration-divider")
                for key in ("analytics",):
                    self.assertNotContains(response, f'id="capture-badges-{key}"')

        assert_health_cards(["github"])
        self.assertRedirects(self.client.post(self.detail("websites"), {
            "action": "save", "department": "operations",
        }), self.url)
        assert_health_cards(["github", "websites"])

        self.assertRedirects(self.client.post(self.url, {
            "action": "set_run_order", "run_order": ["websites", "github"],
        }), self.url)
        assert_health_cards(["websites", "github"])

        self.assertRedirects(self.client.post(self.detail("websites"), {"action": "disable"}), self.url)
        assert_health_cards(["github"])
        self.assertRedirects(self.client.post(self.detail("github"), {"action": "disable"}), self.url)
        assert_health_cards([])
        self.assertContains(self.client.get(refresh_url, HTTP_HX_REQUEST="true"), "No enabled integrations")

    def test_a_blank_cadence_returns_a_pin_and_leaves_an_auto_back_off(self):
        self._seed()
        self._assign("github")
        self.client.post(self.detail("github"), {
            "action": "save", "department": "operations", "cadence_seconds": "60",
        })
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "disable",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT cadence_mode, cadence_seconds FROM collector_integration WHERE integration_key = 'github'",
            )
            self.assertEqual(cursor.fetchone(), ("manual", 60))
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_mode = 'auto', cadence_seconds = 900, aligned_beat_seconds = 300
                WHERE integration_key = 'github'
            """)
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "save", "department": "operations",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT cadence_mode, cadence_seconds, aligned_beat_seconds FROM collector_integration WHERE integration_key = 'github'",
            )
            self.assertEqual(cursor.fetchone(), ("auto", 900, 300))
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 60
                WHERE integration_key = 'github'
            """)
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "save", "department": "operations",
        }).status_code, 302)
        self.assertEqual(self.client.get(self.detail("github")).context["row"]["cadence_mode"], "manual")
        self.assertEqual(self.client.post(self.detail("github"), {
            "action": "set_cadence", "cadence_seconds": "",
        }).status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT cadence_mode, cadence_seconds FROM collector_integration WHERE integration_key = 'github'",
            )
            self.assertEqual(cursor.fetchone(), ("auto", 300))

    def test_a_tuned_integration_offers_the_instant_for_local_display(self):
        self._seed()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuned', tuned_at = %s
                WHERE integration_key = 'unifi_home'
            """, [datetime(2026, 12, 23, 8, 3, tzinfo=timezone.utc)])
        detail = self.client.get(self.detail("unifi_home"))
        html = detail.content.decode()
        start = html.index('id="tune-state"')
        tune = html[start:html.index("</p>", start)]
        self.assertIn(
            'Tuned <time datetime="2026-12-23T08:03:00Z" data-local>Dec 23, 2026, 8:03 AM UTC</time>',
            tune,
        )
        self.assertNotIn("2026-12-23 08:03 UTC", tune)
        untouched = self.client.get(self.detail("github")).content.decode()
        never = untouched[untouched.index('id="tune-state"'):untouched.index("</p>", untouched.index('id="tune-state"'))]
        self.assertIn("Never tuned", never)
        self.assertNotIn("<time", never)

    def test_two_manual_pins_are_called_out_on_the_list(self):
        self._seed()
        self.assertContains(self.client.get(self.url), "Manual cadence pins")
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET cadence_mode = 'auto' WHERE integration_key = 'quickbooks_demo'
            """)
        self.assertNotContains(self.client.get(self.url), "Manual cadence pins")

    def test_a_running_tune_refreshes_on_the_system_beat_until_it_settles(self):
        from psycopg.types.json import Jsonb

        from apps.moab.model_bakeoff import reason_text
        from apps.tenancy import services as tenancy

        self._seed()
        tenancy.save_setting(self.world.acme, tenancy.SYSTEM_HEARTBEAT, "45", actor_id=self.world.olive.pk)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuning', tune_due_at = NULL, bakeoff = NULL,
                    model_override = NULL, tuned_model = NULL, tuned_at = NULL
                WHERE integration_key = 'github'
            """)
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'id="partner-api-badge"')
        self.assertContains(detail, 'hx-trigger="every 45s')
        self.assertContains(detail, 'name="cadence_seconds"')
        self.assertNotContains(detail, "hx-swap-oob")
        self.assertNotContains(detail, "every 300s")

        polling = self.client.get(reverse("console:partner_integration_tune", args=["github"]), HTTP_HX_REQUEST="true")
        self.assertEqual(polling.status_code, 200)
        self.assertContains(polling, 'id="tune-state">Tuning')
        self.assertContains(polling, 'hx-get="')
        self.assertContains(polling, 'hx-trigger="every 45s')
        self.assertContains(polling, 'hx-sync="this:queue all"')
        self.assertContains(polling, 'hx-swap-oob="outerHTML"')
        self.assertNotContains(polling, 'name="cadence_seconds"')

        pending = {
            "status": "pending", "reason": "composer_not_configured", "applied": False,
            "winner": None, "rationale": "", "candidates": [], "runs": [],
        }
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET bakeoff = %s WHERE integration_key = 'github'
            """, [Jsonb(pending)])
        blocked = self.client.get(reverse("console:partner_integration_tune", args=["github"]), HTTP_HX_REQUEST="true")
        self.assertContains(blocked, reason_text("composer_not_configured"))
        self.assertContains(blocked, 'id="tune-state">Tuning')
        self.assertContains(blocked, 'hx-trigger="every 45s')
        self.assertNotContains(blocked, 'id="bakeoff-scores"')

        failed = {
            "status": "pending", "reason": "RuntimeError", "applied": False,
            "winner": None, "rationale": "", "candidates": [], "runs": [],
        }
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET bakeoff = %s WHERE integration_key = 'github'
            """, [Jsonb(failed)])
        crashed = self.client.get(reverse("console:partner_integration_tune", args=["github"]), HTTP_HX_REQUEST="true")
        self.assertContains(crashed, reason_text("RuntimeError"))
        self.assertNotContains(crashed, "This tune has not run.")
        self.assertContains(crashed, 'id="tune-state">Tuning')
        self.assertContains(crashed, 'hx-trigger="every 45s')
        self.assertNotContains(crashed, 'id="bakeoff-scores"')

        started = self.client.post(self.detail("github"), {"action": "auto_tune"}, HTTP_HX_REQUEST="true")
        self.assertEqual(started.status_code, 200)
        self.assertContains(started, 'id="tune-state">Tuning')
        self.assertContains(started, 'hx-trigger="every 45s')
        self.assertNotContains(started, reason_text("composer_not_configured"))
        self.assertNotContains(started, reason_text("RuntimeError"))
        self.assertNotContains(started, 'name="cadence_seconds"')
        plain = self.client.post(self.detail("github"), {"action": "auto_tune"})
        self.assertEqual(plain.status_code, 302)

        scored = {
            "status": "scored", "reason": "", "applied": True,
            "winner": "anthropic/claude-sonnet-4.6", "rationale": "Sonnet answered the pull requests.",
            "candidates": [{
                "label": "Claude Sonnet 4.6", "passes": 4, "stability": 1,
                "richness": 2, "relevance": 1, "cost": 0.02,
            }],
            "runs": [{
                "label": "Claude Sonnet 4.6", "question": "Show open pull requests",
                "repeat": 1, "passed": True, "richness": 2, "cost": 0.02,
            }],
        }
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuned', tuned_model = %s, model_override = NULL,
                    tuned_at = %s, tune_due_at = NULL, bakeoff = %s
                WHERE integration_key = 'github'
            """, ["anthropic/claude-sonnet-4.6", datetime(2026, 12, 24, 15, 4, tzinfo=timezone.utc), Jsonb(scored)])
        settled = self.client.get(reverse("console:partner_integration_tune", args=["github"]), HTTP_HX_REQUEST="true")
        self.assertEqual(settled.status_code, 200)
        self.assertContains(settled, 'id="tune-state">Tuned')
        self.assertContains(settled, 'datetime="2026-12-24T15:04:00Z"')
        self.assertContains(settled, 'value="anthropic/claude-sonnet-4.6" selected')
        self.assertContains(settled, "Claude Sonnet 4.6: 4 passes")
        self.assertContains(settled, "Sonnet answered the pull requests.")
        self.assertNotContains(settled, 'hx-trigger="every')
        self.assertNotContains(settled, "hx-get")
        page = self.client.get(self.detail("github"))
        page_html = page.content.decode()
        tune_at = page_html.index('id="model-tune"')
        tune_section = page_html[tune_at:page_html.index("</section>", tune_at)]
        self.assertNotIn('hx-trigger="every', tune_section)
        self.assertIn('hx-trigger="every 45s', page_html)
        self.assertContains(page, 'name="cadence_seconds"')

        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("console:partner_integration_tune", args=["github"]), HTTP_HX_REQUEST="true").status_code, 404)
        self.assertEqual(self.client.get(reverse("console:partner_integration_status", args=["github"]), HTTP_HX_REQUEST="true").status_code, 404)

    def test_adding_and_removing_a_watched_site_changes_the_next_probe_and_the_board(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        detail = self.detail("websites")
        page = self.client.get(detail)
        self.assertContains(page, "Watched sites")
        self.assertContains(page, "Add site")
        html = page.content.decode()
        watched = html[html.index("Watched sites"):html.index("Add site")]
        self.assertIn('class="abos-remove"', watched)
        self.assertIn("M6 6l12 12M18 6 6 18", watched)
        self.assertIn("data-sites-page", watched)
        self.assertIn("data-sites-sidecar", watched)
        self.assertIn(">Host<", watched)
        self.assertIn(">URL<", watched)
        self.assertNotIn(">Remove<", watched)
        for row in seed_rows():
            self.assertContains(page, row["name"])
            self.assertContains(page, f'aria-label="Remove {row["name"]}"')
            self.assertContains(page, f'title="Remove {row["name"]}"')
        self.assertContains(page, "https://www.gacooling.com/")
        self.assertContains(page, "https://www.appalachian-ministry.com/")
        document, enabled = self._websites_row()
        self.assertEqual(document["sites"], seed_rows())
        self.assertFalse(enabled)

        added = self.client.post(detail, {
            "action": "add_site", "name": "Example Shop",
            "host": "example-shop.test", "url": "https://example-shop.test/home",
        })
        self.assertEqual(added.status_code, 302)
        self.assertContains(self.client.get(detail), "Example Shop")
        document, enabled = self._websites_row()
        self.assertEqual(document["sites"][:-1], seed_rows())
        self.assertEqual(document["sites"][-1], {
            "slug": "example-shop-test", "name": "Example Shop",
            "host": "example-shop.test", "url": "https://example-shop.test/home",
        })
        self.assertFalse(enabled)

        hosts, outcome = self._probe(document)
        self.assertEqual(hosts, [row["host"] for row in document["sites"]])
        self.assertIn("example-shop-test", {record.source_record for record in outcome.records})
        self._stage_websites(outcome.records)
        shown = {row["site"] for row in self._http_status()}
        self.assertIn("Example Shop", shown)
        self.assertIn("junglestem.com", shown)

        removed = self.client.post(detail, {"action": "remove_site", "slug": "junglestem-com"})
        self.assertEqual(removed.status_code, 302)
        self.assertContains(self.client.get(detail), "Removed junglestem.com from watched sites.")
        document, enabled = self._websites_row()
        self.assertFalse(any(row["slug"] == "junglestem-com" for row in document["sites"]))
        self.assertFalse(enabled)
        hosts, outcome = self._probe(document)
        self.assertNotIn("junglestem.com", hosts)
        self.assertIn("example-shop.test", hosts)
        self._stage_websites(outcome.records)
        shown = {row["site"] for row in self._http_status()}
        self.assertNotIn("junglestem.com", shown)
        self.assertIn("Example Shop", shown)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT count(*) FROM facts_fact
                WHERE source_record = 'junglestem-com' AND state = 'settled'
            """)
            self.assertGreater(cursor.fetchone()[0], 0)
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        document, _enabled = self._websites_row()
        self.assertFalse(any(row["slug"] == "junglestem-com" for row in document["sites"]))
        self.assertTrue(any(row["slug"] == "example-shop-test" for row in document["sites"]))
        undo = self.client.session["watched_site_undo"]["token"]
        restored = self.client.post(detail, {"action": "restore_site", "undo": undo})
        self.assertEqual(restored.status_code, 302)
        document, _enabled = self._websites_row()
        self.assertEqual(document["sites"][:-1], seed_rows())


    def test_a_watched_site_change_is_owner_only_and_rejects_a_bad_url(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        github = self.client.get(self.detail("github"))
        self.assertNotContains(github, "Add site")
        self.assertNotContains(github, "Watched sites")
        self.client.force_login(self.operator)
        self.assertEqual(self.client.post(self.detail("websites"), {
            "action": "add_site", "name": "Example Shop",
            "host": "example-shop.test", "url": "https://example-shop.test/",
        }).status_code, 404)
        self.client.force_login(self.world.olive)
        refused = self.client.post(self.detail("websites"), {
            "action": "add_site", "name": "Example Shop",
            "host": "example-shop.test", "url": "http://example-shop.test/",
        })
        self.assertContains(refused, "Enter an https URL for that host.", status_code=400)
        document, _enabled = self._websites_row()
        self.assertEqual(document["sites"], seed_rows())

    def _websites_row(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT settings, enabled FROM collector_integration WHERE integration_key = 'websites'
            """)
            raw, enabled = cursor.fetchone()
        return (json.loads(raw) if isinstance(raw, str) else raw), enabled

    def _probe(self, settings):
        seen = []

        class Prober:
            def dns(self, host):
                seen.append(host)
                return {"state": "up", "latency_ms": 1, "detail": "resolves"}

            def observe(self, host, url):
                return (
                    {"state": "up", "latency_ms": 4, "detail": "certificate valid", "cert_days_left": 70},
                    {"state": "up", "latency_ms": 12, "detail": "status 200", "status_code": 200},
                    {"state": "up", "latency_ms": None, "detail": "HTML page returned", "content_length": 8},
                )

        outcome = websites.poll(
            {}, settings, now=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
            timeout=(8, 10), state_cursor=None,
            http=Http(transport=lambda *args, **kwargs: None, timeout=(8, 10)),
            sleep=lambda _seconds: None, prober=Prober(),
        )
        return seen, outcome

    def _stage_websites(self, records):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT org_node_id, rbac_domain, public, target_scope
                FROM collector_integration WHERE integration_key = 'websites'
            """)
            node, domain, public, scope = cursor.fetchone()
            if isinstance(scope, str):
                scope = json.loads(scope)
            stage_records(cursor, {
                "key": "websites", "org_node_id": node, "rbac_domain": domain,
                "public": public, "target_scope": scope or {},
            }, records, utcnow())

    def _http_status(self):
        from apps.moab.document_views import scope_for
        from apps.moab.read_models import websites as website_read

        with (
            patch.object(website_read, "connections", {"moab_ro": connection}),
            patch.object(shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            return website_read.read("http_status", scope_for(self.world.olive)).rows


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the tune line")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class TunedAtBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """The integration sidecar shows a stored UTC instant in the viewer's zone."""

    def test_the_sidecar_shows_the_tune_instant_in_the_viewer_zone(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET tune_state = 'tuned', tuned_at = %s
                WHERE integration_key = 'unifi_home'
            """, [datetime(2026, 12, 23, 8, 3, tzinfo=timezone.utc)])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context(locale="en-US", timezone_id="America/Boise")
                context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page = context.new_page()
                page.goto(self.live_server_url + reverse("console:partner_integrations"))
                page.locator("#edit-unifi_home").click()
                sidecar = page.locator("dialog.shell-detail")
                expect(sidecar).to_be_visible()
                tune = sidecar.locator("#tune-state")
                expect(tune).to_have_text("Tuned Dec 23, 2026, 1:03 AM")
                expect(tune.locator("time")).to_have_attribute("datetime", "2026-12-23T08:03:00Z")
                expect(tune.locator("time")).to_have_attribute("data-localized", "")
                expect(tune).not_to_contain_text("UTC")
                expect(tune).not_to_contain_text("2026-12-23")
            finally:
                browser.close()


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the tune refresh")
@override_settings(
    ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, COMPOSER_MODEL="",
)
class TuneRefreshBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """An open sidecar shows a tune's failure and its winner without a reload."""

    def test_the_open_sidecar_follows_a_tune_to_its_result(self):
        import re

        from playwright.sync_api import expect, sync_playwright
        from psycopg.types.json import Jsonb

        from apps.moab.model_bakeoff import reason_text
        from apps.tenancy import services as tenancy

        muse = "meta/muse-wonder"
        sonnet = "anthropic/claude-sonnet-4.6"
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        tenancy.save_setting(world.acme, tenancy.SYSTEM_HEARTBEAT, "1", actor_id=world.olive.pk)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET model_override = NULL, tuned_model = %s, tune_state = 'tuned',
                    tuned_at = %s, tune_due_at = NULL, bakeoff = NULL
                WHERE integration_key = 'github'
            """, [muse, datetime(2026, 12, 23, 8, 3, tzinfo=timezone.utc)])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        list_url = self.live_server_url + reverse("console:partner_integrations")

        def write_bakeoff(state, bakeoff, tuned=muse, tuned_at=None):
            # Playwright's sync API runs on an asyncio loop. Django refuses cursors there.
            import threading

            holder = {}

            def run():
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("""
                            UPDATE collector_integration
                            SET tune_state = %s, tuned_model = %s, model_override = NULL,
                                tuned_at = %s, tune_due_at = NULL, bakeoff = %s
                            WHERE integration_key = 'github'
                        """, [state, tuned, tuned_at, Jsonb(bakeoff) if bakeoff is not None else None])
                except Exception as exc:
                    holder["error"] = exc
                finally:
                    connection.close()

            thread = threading.Thread(target=run)
            thread.start()
            thread.join()
            if "error" in holder:
                raise holder["error"]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context(locale="en-US", timezone_id="America/Boise")
                context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page = context.new_page()
                page.goto(list_url)
                expect(page.locator("#github .lv-badge-model")).to_have_attribute("data-model", "meta/muse-wonder")
                page.locator("#edit-github").click()
                sidecar = page.locator("dialog.shell-detail")
                expect(sidecar).to_be_visible()
                expect(sidecar.locator('select[name="model"]')).to_have_value(muse)
                cadence = sidecar.locator('input[name="cadence_seconds"]')
                cadence.fill("42")
                sidecar.get_by_role("button", name="Auto-tune").click()
                expect(sidecar.locator("#tune-state")).to_have_text("Tuning")
                expect(sidecar.locator("#model-tune")).to_have_attribute("hx-trigger", re.compile(r"^every 1s"))
                expect(cadence).to_have_value("42")
                expect(page).to_have_url(list_url)
                expect(sidecar.locator("#partner-api-badge")).to_have_attribute("aria-label", re.compile(r"Muse Wonder$"))

                write_bakeoff("tuning", {
                    "status": "pending", "reason": "composer_not_configured", "applied": False,
                    "winner": None, "rationale": "", "candidates": [], "runs": [],
                })
                expect(sidecar.locator("#bakeoff-note")).to_have_text(
                    reason_text("composer_not_configured"), timeout=10000,
                )
                expect(sidecar.locator("#tune-state")).to_have_text("Tuning")
                expect(sidecar.locator("#model-tune")).to_have_attribute("hx-trigger", re.compile(r"^every 1s"))
                expect(cadence).to_have_value("42")
                expect(sidecar).to_be_visible()

                write_bakeoff("tuning", {
                    "status": "pending", "reason": "RuntimeError", "applied": False,
                    "winner": None, "rationale": "", "candidates": [], "runs": [],
                })
                expect(sidecar.locator("#bakeoff-note")).to_have_text(
                    reason_text("RuntimeError"), timeout=10000,
                )
                expect(sidecar.locator("#tune-state")).to_have_text("Tuning")
                expect(sidecar.locator("#model-tune")).to_have_attribute("hx-trigger", re.compile(r"^every 1s"))
                expect(cadence).to_have_value("42")
                expect(sidecar).to_be_visible()

                write_bakeoff("tuned", {
                    "status": "scored", "reason": "", "applied": True, "winner": sonnet,
                    "rationale": "Sonnet answered the pull requests.",
                    "candidates": [{
                        "label": "Claude Sonnet 4.6", "passes": 4, "stability": 1,
                        "richness": 2, "relevance": 1, "cost": 0.02,
                    }],
                    "runs": [{
                        "label": "Claude Sonnet 4.6", "question": "Show open pull requests",
                        "repeat": 1, "passed": True, "richness": 2, "cost": 0.02,
                    }],
                }, tuned=sonnet, tuned_at=datetime(2026, 12, 24, 15, 4, tzinfo=timezone.utc))
                expect(sidecar.locator("#tune-state")).to_contain_text("Tuned", timeout=10000)
                expect(sidecar.locator("#tune-state time")).to_have_attribute("datetime", "2026-12-24T15:04:00Z")
                expect(sidecar.locator("#tune-state time")).to_have_attribute("data-localized", "")
                expect(sidecar.locator("#bakeoff-scores")).to_contain_text("Claude Sonnet 4.6: 4 passes")
                expect(sidecar.locator("#bakeoff-rationale")).to_have_text("Sonnet answered the pull requests.")
                expect(sidecar.locator("#bakeoff-note")).to_have_count(0)
                expect(sidecar.locator('select[name="model"]')).to_have_value(sonnet)
                expect(sidecar.locator("#partner-api-badge")).to_have_attribute(
                    "aria-label", re.compile(r"Claude Sonnet 4\.6$"),
                )
                expect(sidecar.locator("#model-tune")).not_to_have_attribute("hx-trigger")
                expect(cadence).to_have_value("42")
                expect(page.locator("#github .lv-badge-model")).to_have_attribute(
                    "data-model", sonnet, timeout=10000,
                )
                expect(sidecar).to_be_visible()
                expect(page).to_have_url(list_url)
            finally:
                browser.close()


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the cadence preview")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class CadencePreviewBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """The editor shows twice the cadence being typed, and the live heartbeat when the field is blank."""

    def test_websites_manual_cadence_refreshes_on_back(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        detail = reverse("console:partner_integration_detail", args=["websites"])
        listing = reverse("console:partner_integrations")
        self.client.force_login(world.olive)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'websites'")
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                page = browser.new_page()
                page.context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page.goto(self.live_server_url + listing)
                page.locator("#edit-websites").click()
                cadence = page.locator('dialog.shell-detail input[name="cadence_seconds"]')
                expect(cadence).to_have_value("")
                with page.expect_response(
                    lambda response: response.request.method == "POST" and response.url.endswith(detail),
                    timeout=5000,
                ) as saved:
                    cadence.fill("600")
                    page.get_by_role("button", name="Back to integrations").click()
                self.assertEqual(saved.value.status, 200)
                self.assertIn('id="websites" hx-swap-oob="outerHTML"', saved.value.text())
                expect(page.locator("#websites .partner-integration-cadence")).to_have_text("600s (manual)")
                expect(page).to_have_url(self.live_server_url + listing)
                page.goto(self.live_server_url + detail)
                expect(page.locator('input[name="cadence_seconds"]')).to_have_value("600")
                expect(page.locator("[data-cadence-note]")).to_contain_text("This cadence is manual (600 seconds).")
            finally:
                browser.close()

        with connection.cursor() as cursor:
            clock = {"key": "websites"}
            _reload_clock(cursor, clock)
        self.assertEqual((clock["cadence_mode"], clock["cadence"]), ("manual", 600))
        self.assertEqual(effective_cadence(
            clock["cadence_mode"], clock["cadence"], clock["aligned_beat"], clock["beat"],
        ), 600)

    def test_the_callout_follows_the_typed_cadence_and_a_blank_field(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.tenancy import services as tenancy

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        tenancy.save_setting(world.acme, tenancy.SYSTEM_HEARTBEAT, "600", actor_id=world.olive.pk)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 60
                WHERE integration_key = 'github'
            """)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        saved = (
            "This cadence is manual (60 seconds). "
            "Dataset coverage checks observations within 120 seconds at this cadence. "
            "The ceiling is 24 hours, with a dataset coverage window of 48 hours."
        )
        entered = (
            "This cadence is manual (21600 seconds). "
            "Dataset coverage checks observations within 43200 seconds at this cadence. "
            "The ceiling is 24 hours, with a dataset coverage window of 48 hours."
        )
        blank = (
            "Empty follows the system heartbeat (600 seconds). "
            "Dataset coverage checks observations within 1200 seconds at this cadence. "
            "The ceiling is 24 hours, with a dataset coverage window of 48 hours."
        )

        def check(note, cadence):
            expect(cadence).to_have_value("60")
            expect(note).to_have_text(saved)
            cadence.fill("21600")
            expect(note).to_have_text(entered)
            cadence.fill("")
            expect(note).to_have_text(blank)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                page = browser.new_page()
                page.context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page.goto(self.live_server_url + reverse("console:partner_integration_detail", args=["github"]))
                check(page.locator("[data-cadence-note]"), page.locator('input[name="cadence_seconds"]'))
                page.goto(self.live_server_url + reverse("console:partner_integrations"))
                page.locator("#edit-github").click()
                sidecar = page.locator("dialog.shell-detail")
                expect(sidecar).to_be_visible()
                check(sidecar.locator("[data-cadence-note]"), sidecar.locator('input[name="cadence_seconds"]'))
            finally:
                browser.close()


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the cadence refresh")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class CadenceRefreshBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """The list cadence follows a manual pin on the HTMX beat, with no page reload."""

    def test_the_list_cadence_follows_a_manual_pin_across_an_htmx_refresh(self):
        import threading

        from playwright.sync_api import expect, sync_playwright

        from apps.tenancy import services as tenancy

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        tenancy.save_setting(world.acme, tenancy.SYSTEM_HEARTBEAT, "1", actor_id=world.olive.pk)
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, cadence_mode = 'auto', cadence_seconds = 300, aligned_beat_seconds = 1
                WHERE integration_key = 'github'
            """)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_fire_mark, due_at, last_success_at, consecutive_dittos)
                VALUES ('github', %s, %s, %s, 3)
            """, (now, now + timedelta(seconds=300), now))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        def store_cadence(seconds, mode):
            holder = {}

            def run():
                try:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            UPDATE collector_integration
                            SET cadence_seconds = %s, cadence_mode = %s
                            WHERE integration_key = 'github'
                            """,
                            (seconds, mode),
                        )
                except Exception as exc:
                    holder["error"] = exc
                finally:
                    connection.close()

            thread = threading.Thread(target=run)
            thread.start()
            thread.join()
            if "error" in holder:
                raise holder["error"]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                page = browser.new_page()
                page.context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page.goto(self.live_server_url + reverse("console:partner_integrations"))
                cadence = page.locator("#github .partner-integration-cadence")
                expect(cadence).to_have_text("1s (auto)")
                page.evaluate("""() => {
                    const mark = document.createElement("i");
                    mark.id = "cadence-stay";
                    document.body.append(mark);
                    window.__cadenceSwaps = 0;
                    document.body.addEventListener("htmx:afterSwap", (event) => {
                        if (event.detail.target && event.detail.target.id === "partner-integration-cards") {
                            window.__cadenceSwaps += 1;
                        }
                    });
                }""")
                store_cadence(600, "auto")
                expect(cadence).to_have_text("1s (auto)", timeout=8000)
                store_cadence(600, "manual")
                expect(cadence).to_have_text("600s (manual)", timeout=8000)
                self.assertGreaterEqual(page.evaluate("() => window.__cadenceSwaps"), 1)
                expect(page.locator("#cadence-stay")).to_have_count(1)
                expect(page.locator("#github .lv-badge")).to_have_attribute("aria-label", "API | Connected")
            finally:
                browser.close()


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the slide-over refresh")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class SlideOverRefreshBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Sidecar mutations refresh the card grid in place."""

    def test_removing_a_watched_site_closes_the_sidecar_and_preserves_table_remove(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        list_url = self.live_server_url + reverse("console:partner_integrations")
        detail_path = reverse("console:partner_integration_detail", args=["websites"])
        detail_url = self.live_server_url + detail_path
        added = {
            "slug": "example-shop-test", "name": "Example Shop",
            "host": "example-shop.test", "url": "https://example-shop.test/",
        }
        from psycopg.types.json import Jsonb
        with connection.cursor() as cursor:
            cursor.execute("SELECT settings FROM collector_integration WHERE integration_key = 'websites'")
            raw, = cursor.fetchone()
            document = json.loads(raw) if isinstance(raw, str) else dict(raw)
            document["sites"] = [*seed_rows(), added]
            cursor.execute(
                "UPDATE collector_integration SET settings = %s WHERE integration_key = 'websites'",
                [Jsonb(document)],
            )
        rows = [*seed_rows(), added]
        first, second, *remaining = rows

        def expect_glyph(button, color_token, fill="transparent"):
            expect(button.locator("svg")).to_be_visible()
            expect(button).to_have_text("")
            expected_color = button.evaluate("""(button, token) => {
                const reference = document.createElement('span');
                reference.style.color = `var(${token})`;
                button.after(reference);
                const color = getComputedStyle(reference).color;
                reference.remove();
                return color;
            }""", color_token)
            expect(button).to_have_css("color", expected_color)
            if fill == "transparent":
                expect(button).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            else:
                expected_fill = button.evaluate("""(button, token) => {
                    const reference = document.createElement('span');
                    reference.style.backgroundColor = `var(${token})`;
                    button.after(reference);
                    const color = getComputedStyle(reference).backgroundColor;
                    reference.remove();
                    return color;
                }""", fill)
                expect(button).to_have_css("background-color", expected_fill)
            expect(button).to_have_css("border-top-width", "0px")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page.on("dialog", lambda dialog: dialog.dismiss())
                page.goto(list_url)
                edit = page.locator("#edit-websites")
                edit.click()
                sidecar = page.locator("dialog.shell-detail")
                site_list = sidecar.locator("[data-sites-sidecar]")
                expect(sidecar.locator("[data-sites-page]")).to_be_hidden()
                expect(site_list).to_be_visible()
                expect(site_list.locator(".watched-site-name")).to_have_text([row["name"] for row in rows])
                expect(site_list.locator("th")).to_have_count(0)
                remove = site_list.get_by_role("button", name=f"Remove {first['name']}", exact=True)
                expect(remove).to_have_class("abos-remove")
                expect(remove).to_have_attribute("title", f"Remove {first['name']}")
                expect_glyph(remove, "--muted")
                fit = sidecar.evaluate("""dialog => {
                    const list = dialog.querySelector('[data-sites-sidecar]');
                    const box = dialog.getBoundingClientRect();
                    const buttons = [...list.querySelectorAll('.abos-remove')];
                    return {
                        dialogOverflow: dialog.scrollWidth - dialog.clientWidth,
                        listOverflow: list.scrollWidth - list.clientWidth,
                        buttons: buttons.length,
                        inside: buttons.every(button => {
                            const mark = button.getBoundingClientRect();
                            return mark.width > 0 && mark.left >= box.left - 1 && mark.right <= box.right + 1;
                        }),
                    };
                }""")
                self.assertLessEqual(fit["dialogOverflow"], 1)
                self.assertLessEqual(fit["listOverflow"], 1)
                self.assertEqual(fit["buttons"], len(rows))
                self.assertTrue(fit["inside"])
                evidence = os.environ.get("AGORA_EVIDENCE_DIR")
                if evidence:
                    from pathlib import Path
                    Path(evidence).mkdir(parents=True, exist_ok=True)
                    site_list.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(evidence) / "sidecar-websites.png"))
                remove.hover()
                expect_glyph(remove, "--muted", fill="--bubble")
                self.assertNotEqual(remove.evaluate("el => getComputedStyle(el).color"), remove.evaluate("""el => {
                    const sample = document.createElement("span");
                    sample.style.color = "var(--danger)";
                    el.after(sample);
                    const color = getComputedStyle(sample).color;
                    sample.remove();
                    return color;
                }"""))
                page.mouse.move(0, 0)
                expect_glyph(remove, "--muted")
                page.keyboard.press("Tab")
                remove.focus()
                expect_glyph(remove, "--muted", fill="--bubble")
                expect(remove).to_have_css("outline-style", "solid")
                expect(remove).to_have_css("outline-width", "2px")
                remove.click()
                expect(sidecar).to_be_hidden()
                expect(page).to_have_url(list_url)
                expect(edit).to_be_focused()

                edit.click()
                expect(site_list.locator(".watched-site-name")).to_have_text([
                    row["name"] for row in [second, *remaining]
                ])

                page.goto(detail_url)
                detail_table = page.locator("[data-sites-page]")
                expect(page.locator("[data-sites-sidecar]")).to_be_hidden()
                expect(detail_table).to_be_visible()
                expect(detail_table.locator("th")).to_have_text(["Name", "Host", "URL", "Actions"])
                remove = detail_table.get_by_role("button", name=f"Remove {second['name']}", exact=True)
                expect(remove).to_have_class("abos-remove")
                expect_glyph(remove, "--muted")
                self.assertEqual(detail_table.locator(".abos-remove").count(), len(rows) - 1)
                if evidence:
                    detail_table.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(evidence) / "detail-watched-sites.png"))
                with page.expect_navigation(url=detail_url):
                    remove.click()
                expect(page.locator("[data-sites-page] tbody tr td:first-child")).to_have_text([
                    row["name"] for row in remaining
                ])
            finally:
                browser.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT settings FROM collector_integration WHERE integration_key = 'websites'")
            document, = cursor.fetchone()
        self.assertEqual(
            probe_targets(json.loads(document) if isinstance(document, str) else document),
            tuple((row["slug"], row["host"], row["url"]) for row in remaining),
        )

    def test_settings_apply_on_change_and_refresh_only_the_affected_fragments(self):
        from urllib.parse import urlsplit

        from playwright.sync_api import expect, sync_playwright

        world = World()
        vault_env = patch.dict(os.environ, {KEY_ENV: Fernet.generate_key().decode()})
        vault_env.start()
        self.addCleanup(vault_env.stop)
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = 'github'
            """, [world.acme.pk])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        page_path = reverse("console:partner_integrations")
        refresh_path = reverse("console:partner_integrations_refresh")
        hx_gets = []

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context()
                context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page = context.new_page()
                page.goto(self.live_server_url + page_path)
                page.locator("#edit-github").click()
                sidecar = page.locator("dialog.shell-detail")
                expect(sidecar).to_be_visible()
                expect(sidecar.locator('select[name="department"]')).to_have_value("operations")
                page.on(
                    "request",
                    lambda request: hx_gets.append(urlsplit(request.url).path)
                    if request.method == "GET" and request.headers.get("hx-request") == "true" else None,
                )
                page.evaluate("""() => {
                    window.heldCard = document.querySelector("#websites");
                    window.heldGrid = document.querySelector("#partner-integration-cards");
                }""")
                scroll = page.evaluate("window.scrollY")
                with page.expect_response(lambda response: (
                    response.request.method == "POST"
                    and urlsplit(response.url).path == reverse("console:partner_integration_detail", args=["github"])
                )) as saved:
                    sidecar.locator('select[name="department"]').select_option("finance", force=True)
                body = saved.value.text()
                self.assertIn('id="github" hx-swap-oob="outerHTML"', body)
                self.assertNotIn('id="partner-integration-cards"', body)
                expect(sidecar).to_be_visible()
                expect(sidecar.locator("#department-result-github")).to_have_text("Department updated.")
                expect(page.locator('#enabled-integrations #github')).to_have_count(1)
                self.assertTrue(page.evaluate("window.heldCard === document.querySelector('#websites')"))
                self.assertTrue(page.evaluate("window.heldGrid === document.querySelector('#partner-integration-cards')"))
                self.assertEqual(page.evaluate("window.scrollY"), scroll)

                credential = sidecar.locator("#credential-GITHUB_TOKEN")
                entry = credential.locator('input[name="GITHUB_TOKEN"]')
                entry.fill("fixture-initial")
                entry.press("Tab")
                expect(credential.get_by_role("button", name="Reveal")).to_be_visible()
                credential.get_by_role("button", name="Rotate").click()
                entry.fill("fixture-replacement")
                entry.press("Tab")
                expect(credential.get_by_role("button", name="Rotate")).to_have_attribute("aria-expanded", "false")
                credential.get_by_role("button", name="Reveal").click()
                expect(credential.locator("input[readonly]")).to_have_value("fixture-replacement")

                budget = sidecar.locator("#request-budget-github")
                page.evaluate("window.beforeBudget = document.querySelector('#github')")
                budget.fill("12")
                budget.press("Tab")
                expect(budget).to_have_value("12")
                page.wait_for_function("window.beforeBudget !== document.querySelector('#github')")
                expect(sidecar).to_be_visible()
                sidecar.locator("#detail-enabled").click()
                expect(sidecar).to_be_hidden()
                expect(page.locator('#unused-integrations #github [aria-checked="false"]')).to_have_count(1)
                page.locator("#edit-github").click()
                sidecar.locator("#detail-enabled").click()
                expect(sidecar).to_be_hidden()
                expect(page.locator('#enabled-integrations #github [aria-checked="true"]')).to_have_count(1)
                self.assertNotIn(refresh_path, hx_gets)
                self.assertNotIn(page_path, hx_gets)
                expect(page).to_have_url(self.live_server_url + page_path)
            finally:
                browser.close()
