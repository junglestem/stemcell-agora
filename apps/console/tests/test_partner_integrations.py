import json
import os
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
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.access import services as access
from apps.commondata import services as shared
from apps.commondata.services import system_beat_seconds
from apps.commondata.collector.pollers import github
from apps.commondata.collector.pollers.qbo_auth import access_pair
from apps.commondata.collector.heartbeat import snap_down
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.collector.vault import ANALYTICS_KEY, KEY_ENV, resolve
from apps.core.services import utcnow
from config.testkit import RealCommitTestCase, World, member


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
            "nodered": ("Username", "Password"),
            "unifi_home": ("Username", "Password", "API key"),
            "render": ("Read-only Render API key",),
            "square": ("Access token",),
            "plaid": ("Client ID", "Secret", "Access token"),
            "github": ("Token",),
            "godaddy": ("API key", "API secret"),
            "porkbun": ("API key", "Secret API key"),
            "prism": ("Influx PRISM read token", "Grafana read token"),
            "websites": (),
            "quickbooks": ("Client ID", "Client secret"),
            "analytics": ("Service-account JSON",),
            "cpanel": ("Token",),
        }
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())
        self.assertEqual({row["key"] for row in self.client.get(self.url).context["rows"]}, expected.keys())
        for key, labels in expected.items():
            with self.subTest(integration=key):
                response = self.client.get(self.detail(key))
                credentials = response.context["row"]["credentials"]
                self.assertEqual(tuple(credential["label"] for credential in credentials), labels)
                for credential in credentials:
                    name, label = credential["name"], credential["label"]
                    self.assertContains(response, f"</span> {label}</h3>")
                    self.assertContains(response, f'name="{name}"')
                    self.assertNotContains(response, f"</span> {name}</h3>")

    def test_owner_only_listing_and_mutations(self):
        response = self.client.get(self.url)
        html = response.content.decode()
        self.assertIn("<title>Integrations · ", html)
        self.assertIn("<h1>Integrations</h1>", html)
        self.assertNotIn('id="model-legend"', html)
        self.assertIn('aria-label="API | — | —"', html)
        self.assertNotIn('aria-label="API | 300s', html)
        self.assertIn(f"every {system_beat_seconds()}s [!this.contains(document.activeElement)]", html)
        self.assertIn('title="Integrations" aria-current="page"><span>Integrations</span>', html)
        self.assertIn('aria-label="Breadcrumb">/ Configure / Integrations</nav>', html)
        self.assertIn("Integrations <small>Configure / Integrations</small>", html)
        self.assertNotRegex(html, r"(?i)partner integrations")
        guide = self.client.get(reverse("core:app_help_view")).content.decode()
        self.assertNotRegex(guide, r"(?i)partner integrations")
        self.assertContains(response, 'role="switch"', count=15)
        self.client.force_login(self.operator)
        self.assertNotContains(self.client.get("/"), self.url)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(self.detail("github")).status_code, 404)
        self.assertEqual(self.client.post(self.detail("github"), {"action": "reveal"}).status_code, 404)

    def test_list_badge_uses_the_keepers_scheduled_interval(self):
        node = self.world.acme_root.pk
        call_command("seed_collector_config", org_node_id=node, stdout=StringIO())
        now = utcnow()
        fire = now - timedelta(seconds=500)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_fire_mark, due_at, last_success_at)
                VALUES ('github', %s, %s, %s)
            """, (fire, fire + timedelta(seconds=600), fire))
            integration = {"key": "github", "org_node_id": node, "rbac_domain": "operations", "public": False}
            stage_records(cursor, integration, [Record(dataset, "one", {"present": True}) for dataset in github.DATASETS], fire)
            cursor.execute("""
                UPDATE facts_fact SET staged_at = %s
                WHERE endpoint_id IN (SELECT id FROM facts_endpoint WHERE integration_key = 'github')
            """, (fire,))

        page = self.client.get(self.url)
        row = next(row for row in page.context["rows"] if row["key"] == "github")
        self.assertEqual(row["cadence_seconds"], 300)
        self.assertEqual(row["api"]["value"], "Connected")
        self.assertEqual(row["list_badge"]["tone"], "positive")
        self.assertContains(page, 'aria-label="API | 600s |')

    @override_settings(COMPOSER_MODEL="")
    def test_badges_and_health_use_the_staged_dataset_coverage(self):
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
                stage_records(cursor, integration, [Record(dataset, "one", {"present": True}) for dataset in datasets], now)
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 1800 WHERE integration_key = 'github'")
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 3600 WHERE integration_key = 'unifi_home'")

        page = self.client.get(self.url)
        rows = {row["key"]: row for row in page.context["rows"]}
        self.assertEqual(rows["unifi_home"]["api"]["value"], "Partial")
        self.assertEqual(rows["github"]["api"]["value"], "Connected")
        self.assertEqual(rows["github"]["list_badge"]["value"], "1800s")
        self.assertEqual(rows["github"]["list_badge"]["tone"], "positive")
        self.assertEqual(rows["github"]["list_badge"]["cadence_mode"], "auto")
        self.assertEqual(rows["unifi_home"]["list_badge"]["value"], "3600s")
        self.assertEqual(rows["unifi_home"]["list_badge"]["tone"], "warning")
        self.assertEqual(rows["nodered"]["list_badge"]["value"], "300s")
        self.assertEqual(rows["nodered"]["list_badge"]["tone"], "neutral")
        self.assertContains(page, 'class="lv-badge lv-badge--warning" aria-label="API | 3600s | Claude Sonnet 4.6"')
        self.assertContains(page, 'data-cadence-mode="auto"')
        self.assertContains(page, 'aria-label="API | 1800s | Claude Sonnet 4.6"')
        self.assertNotContains(page, 'id="model-legend"')
        self.assertNotContains(page, '<span class="lv-badge-copy">Connected</span>')
        self.assertNotContains(page, '<span class="lv-badge-copy">Partial</span>')
        self.assertNotContains(page, '<span class="lv-badge-copy">Broken</span>')
        self.assertContains(page, '<span class="lv-badge-sizer" aria-hidden="true">Connected</span>')
        self.assertContains(page, '<span class="lv-badge-sizer" aria-hidden="true">864000s</span>')
        self.assertNotContains(page, "Beat |")
        html = page.content.decode()

        def header(key):
            start = html.index(f'id="{key}"')
            return html[start:html.index("</header>", start)]

        github_card = header("github")
        self.assertLess(github_card.index('aria-label="API | 1800s | Claude Sonnet 4.6"'), github_card.index(">Enabled<"))
        self.assertIn('class="lv-badge lv-badge--positive"', github_card)
        self.assertLess(github_card.index(">Enabled<"), github_card.index('role="switch"'))
        self.assertIn('aria-checked="true"', github_card)
        nodered_card = header("nodered")
        self.assertIn('class="lv-badge lv-badge--neutral" aria-label="API | 300s | —"', nodered_card)
        self.assertLess(nodered_card.index(">Enabled<"), nodered_card.index('role="switch"'))
        self.assertIn('aria-checked="false"', nodered_card)
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'aria-label="API | Connected | Claude Sonnet 4.6"')
        self.assertContains(detail, ">Connected<")
        self.assertContains(detail, 'aria-label="Beat | 1800s"')
        self.assertNotContains(detail, 'id="model-legend"')
        health = self.client.get(reverse("console:integration_health"))
        self.assertContains(health, 'aria-label="API | Connected"')
        self.assertContains(health, 'aria-label="API | Partial"')
        self.assertContains(health, 'id="capture-dataset-issues-unifi_home"')
        self.assertContains(health, "client (never staged)")
        self.assertContains(health, "device (never staged)")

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
            self.assertNotContains(page, "QuickBooks Demo")
            self.assertContains(page, "Square Demo")
        self.assertEqual(page.context["board_title"], "QuickBooks")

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
        self.assertContains(panel, 'aria-label="Token"')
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
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fixture-legacy", "CPANEL_TOKEN": "fixture-cpanel"}):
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
        pair = access_pair(connection, {KEY_ENV: self.key.decode()}, "123", now, http)
        self.assertEqual(pair["access_token"], "fixture-access")
        self.assertEqual(pair["refresh_token"], "fixture-refresh")
        http.request.assert_not_called()
        self.assertNotContains(self.client.get(self.detail("quickbooks")), "fixture-refresh")

    def _seed(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, stdout=StringIO())

    def _assign(self, key):
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, department_tenant_id = %s, department_code = 'operations'
                WHERE integration_key = %s
            """, [self.world.acme.pk, key])

    def test_system_beat_has_one_owner_only_editor_and_updates_auto_sidecars(self):
        from apps.tenancy import services as tenancy

        self._seed()
        self._assign("github")
        health_url = reverse("console:integration_health")
        beat_data = {"action": "set_system_beat", "system_beat_seconds": "600"}
        versions = tenancy.setting_versions(self.world.acme, tenancy.SYSTEM_HEARTBEAT)

        self.assertContains(self.client.get(health_url), 'name="system_beat_seconds"', count=1)
        detail = self.client.get(self.detail("github"))
        self.assertContains(detail, 'aria-label="Beat | 300s"')
        self.assertNotContains(detail, 'name="system_beat_seconds"')
        self.assertContains(detail, 'name="cadence_seconds"')
        self.assertContains(detail, 'placeholder="Auto"')

        self.assertRedirects(self.client.post(self.detail("github"), {
            "action": "save", "department": "operations",
            "system_beat_seconds": "600", "cadence_seconds": "60",
        }), self.url)
        self.assertEqual(versions.count(), 1)
        self.assertRedirects(self.client.post(health_url, beat_data), health_url)
        self.assertContains(self.client.get(self.detail("github")), 'aria-label="Beat | 60s"')
        self.assertContains(self.client.get(self.detail("proxmox")), 'aria-label="Beat | 600s"')
        self.assertRedirects(self.client.post(health_url, beat_data), health_url)
        self.assertEqual(versions.count(), 2)
        self.assertContains(self.client.post(health_url, {**beat_data, "system_beat_seconds": "0"}),
                            "Enter the system beat as a whole number of seconds from 1 to 3600.",
                            status_code=400)

        admin = member(self.world.olive, self.world.acme, "admin@acme.example",
                       (self.world.acme_root, "agora.tenant_admin"))
        self.client.force_login(admin)
        self.assertNotContains(self.client.get(health_url), 'name="system_beat_seconds"')
        self.assertEqual(self.client.post(health_url, {**beat_data, "system_beat_seconds": "900"}).status_code, 404)
        self.assertEqual(versions.count(), 2)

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
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET cadence_mode = 'manual', cadence_seconds = 60
                WHERE integration_key IN ('github', 'godaddy')
            """)
        self.assertContains(self.client.get(self.url), "Manual cadence pins")
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET cadence_mode = 'auto' WHERE integration_key = 'godaddy'
            """)
        self.assertNotContains(self.client.get(self.url), "Manual cadence pins")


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
