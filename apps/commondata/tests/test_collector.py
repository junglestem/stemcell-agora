import json
import os
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase

from apps.commondata.collector.errors import NotConfigured, PollError
from apps.commondata.collector.schedule import cycle
from apps.commondata.collector.stage import Outcome, Record
from config.db_router import ModuleRouter
from config.testkit import World


class SeedTests(TestCase):
    def test_seed_inserts_thirteen_disabled_rows_and_leaves_existing_rows_unchanged(self):
        node_id = str(World().north.pk)
        output = StringIO()
        call_command("seed_collector_config", "--org-node-id", node_id, "--integration-settings",
                     '{"PROXMOX_HOST":"proxmox.example.test"}', stdout=output)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, rbac_domain, ctid
                FROM collector_integration ORDER BY integration_key
            """)
            first = cursor.fetchall()
            self.assertEqual(len(first), 13)
            self.assertTrue(all(not enabled and cadence == 300 for _, enabled, cadence, *_ in first))
            by_key = {row[0]: row for row in first}
            self.assertEqual((by_key["proxmox"][3], json.loads(by_key["proxmox"][4])), (
                ["PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"], {"PROXMOX_HOST": "proxmox.example.test"},
            ))
            self.assertEqual(json.loads(by_key["homeassistant"][4]), {"HOMEASSISTANT_URL": None})
            self.assertEqual(json.loads(by_key["websites"][4]), {})
            self.assertEqual(by_key["websites"][3], [])
            self.assertEqual(by_key["github"][3], ["GITHUB_TOKEN"])
            self.assertEqual(json.loads(by_key["prism"][4]), {
                "INFLUX_PRISM_BUCKET": "stemcell-moab-prism", "GRAFANA_URL": "https://junglestem.grafana.net/",
            })
            self.assertEqual(json.loads(by_key["quickbooks"][4])["QBO_ENVIRONMENT"], "sandbox")
            self.assertEqual(
                {row[0] for row in first if row[5] == "financial"}, {"plaid", "quickbooks", "square"},
            )
            self.assertTrue(all(row[5] == "operational" for row in first if row[0] not in {"plaid", "quickbooks", "square"}))
            self.assertNotIn("ga4", by_key)
            self.assertNotIn("cpanel", by_key)

            call_command("seed_collector_config", "--org-node-id", node_id, stdout=output)
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, rbac_domain, ctid
                FROM collector_integration ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), first)
        self.assertEqual(output.getvalue().splitlines(), [
            "Created 13 disabled collector integrations", "Created 0 disabled collector integrations",
        ])


class SchedulerTests(TestCase):
    def setUp(self):
        call_command("seed_collector_config", "--org-node-id", str(World().north.pk))
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('proxmox', 'plaid', 'square', 'github')
            """)
            cursor.execute(
                "INSERT INTO collector_state (integration_key, due_at) VALUES ('square', %s)",
                (self.now + timedelta(hours=1),),
            )

    def test_due_disabled_not_due_failure_and_skipped_configuration(self):
        seen = []

        def proxmox_poll(credentials, settings, **kwargs):
            seen.append(("proxmox", tuple(credentials)))
            return Outcome([Record("node_status", "pve", {"name": "pve", "token": "sekrit", "account_number": "1234"})])

        def plaid_poll(credentials, settings, **kwargs):
            seen.append(("plaid",))
            raise PollError("HTTP_401")

        def github_poll(credentials, settings, **kwargs):
            seen.append(("github",))
            raise NotConfigured()

        def boom(credentials, settings, **kwargs):
            raise AssertionError("not due or disabled")

        registry = {
            "proxmox": SimpleNamespace(poll=proxmox_poll),
            "plaid": SimpleNamespace(poll=plaid_poll),
            "github": SimpleNamespace(poll=github_poll),
            "square": SimpleNamespace(poll=boom),
            "homeassistant": SimpleNamespace(poll=boom),
        }
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry=registry)
        self.assertEqual([item[0] for item in seen], ["github", "plaid", "proxmox"])
        self.assertEqual(set(seen[2][1]), {"PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"})

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, outcome, error_class FROM collector_run ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [
                ("github", "skipped", None), ("plaid", "failed", "HTTP_401"), ("proxmox", "settled", None),
            ])
            cursor.execute("""
                SELECT integration_key, consecutive_failures, last_error_class, last_success_at IS NOT NULL
                FROM collector_state ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [
                ("github", 0, None, False), ("plaid", 1, "HTTP_401", False),
                ("proxmox", 0, None, True), ("square", 0, None, False),
            ])
            cursor.execute("""
                SELECT e.dataset, f.source_record, f.state, f.payload::text, f.error_class, e.latest_settled_fact_id IS NOT NULL
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                ORDER BY e.integration_key, e.dataset
            """)
            rows = cursor.fetchall()
        self.assertIn(("node_status", "pve", "settled", True), [
            (dataset, source, state, current) for dataset, source, state, payload, error, current in rows
        ])
        proxmox = next(row for row in rows if row[0] == "node_status")
        payload = json.loads(proxmox[3])
        self.assertEqual(payload["token"], {"present": True})
        self.assertEqual(payload["account_number"], "1234")
        self.assertEqual(payload["name"], "pve")
        self.assertIn(("_attempt", "poll", "failed", "HTTP_401", False), [
            (dataset, source, state, error, current) for dataset, source, state, payload, error, current in rows
        ])
        with patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            self.assertFalse(cycle(connection, now=self.now, environ={}, registry=registry))

    def test_a_staging_error_does_not_stop_the_next_integration(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("""
                UPDATE collector_integration SET enabled = true
                WHERE integration_key IN ('github', 'proxmox')
            """)

        def github_poll(credentials, settings, **kwargs):
            return Outcome([Record("repository", "junglestem/example", {"name": "example"})])

        def proxmox_poll(credentials, settings, **kwargs):
            return Outcome([Record("node_status", "pve", {"name": "pve"})])

        def explode(cursor, integration, records, now):
            if integration["key"] == "github":
                raise RuntimeError("stage blew up")
            from apps.commondata.collector.stage import stage_records
            stage_records(cursor, integration, records, now)

        with patch("apps.commondata.collector.schedule.stage_records", side_effect=explode), \
                patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")):
            cycle(connection, now=self.now, environ={}, registry={
                "github": SimpleNamespace(poll=github_poll),
                "proxmox": SimpleNamespace(poll=proxmox_poll),
            })
        with connection.cursor() as cursor:
            cursor.execute("SELECT integration_key, outcome, error_class FROM collector_run ORDER BY integration_key")
            self.assertEqual(cursor.fetchall(), [
                ("github", "failed", "RuntimeError"), ("proxmox", "settled", None),
            ])

    def test_unknown_integration_is_isolated(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false")
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'render'")
        cycle(connection, now=self.now, environ={}, registry={})
        with connection.cursor() as cursor:
            cursor.execute("SELECT outcome, error_class FROM collector_run")
            self.assertEqual(cursor.fetchone(), ("failed", "unknown_integration"))


class CollectorTests(SimpleTestCase):
    command = "apps.commondata.management.commands.run_collector"

    def test_disabled_worker_heartbeats_without_dialing_out_or_polling(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("agora_collector", "agora_collector")
        cursor.fetchall.return_value = [("proxmox", False), ("plaid", False)]
        output = StringIO()
        with patch.dict(os.environ, clear=True), patch.dict(settings.DATABASES, {"agora_collector": {}}), \
                patch(f"{self.command}.connections", {"agora_collector": runtime}), \
                patch(f"{self.command}.sleep", side_effect=[None, None, KeyboardInterrupt]) as sleep, \
                patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected dial-out")), \
                patch.object(socket.socket, "connect_ex", side_effect=AssertionError("unexpected dial-out")):
            call_command("run_collector", stdout=output)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(cursor.execute.call_count, 5)
        self.assertEqual(runtime.close.call_count, 4)
        self.assertEqual(output.getvalue().splitlines(), [
            "collector started with 2 disabled integrations", "collector heartbeat", "collector heartbeat",
        ])

    def test_worker_rejects_a_wrong_login(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("agora_collector", "agora_app")
        with patch.dict(settings.DATABASES, {"agora_collector": {}}), \
                patch(f"{self.command}.connections", {"agora_collector": runtime}):
            with self.assertRaisesMessage(CommandError, "must authenticate as agora_collector"):
                call_command("run_collector")

    def test_optional_alias_and_collector_only_settings(self):
        env = {
            "DJANGO_SECRET_KEY": "test-only",
            "AGORA_ISSUER": "https://agora.example.jstem.io",
            "DATABASE_URL": "postgresql://localhost/test",
        }
        script = (
            "from config.settings import DATABASES; "
            "print(DATABASES['default']['ENGINE'].rsplit('.', 1)[-1]); "
            "print(DATABASES.get('agora_collector', {}).get('USER'))"
        )
        for extra, expected in (
            ({}, "postgresql\nNone"),
            ({"AGORA_COLLECTOR_DATABASE_URL": "postgresql://agora_collector@localhost/test"},
             "dummy\nagora_collector"),
        ):
            test_env = env | extra
            if extra:
                del test_env["DATABASE_URL"]
            result = subprocess.check_output([sys.executable, "-c", script], env=test_env, text=True)
            self.assertEqual(result.strip(), expected)

    def test_collector_routes_are_pinned_only_when_alias_exists(self):
        router = ModuleRouter()
        for table in ("collector_integration", "collector_state", "collector_run", "facts_endpoint",
                      "facts_fact", "telemetry_measurement", '"collector_secret"."oauth_token"', "registry_device_seen"):
            model = SimpleNamespace(_meta=SimpleNamespace(app_label="commondata", db_table=table))
            self.assertEqual(router.db_for_read(model), settings.AGORA_DB_ALIAS)
            with patch.dict(settings.DATABASES, {"agora_collector": {}}):
                self.assertEqual(router.db_for_read(model), "agora_collector")
                self.assertEqual(router.db_for_write(model), "agora_collector")
                self.assertFalse(router.allow_migrate("agora_collector", "commondata"))
