import json
import os
import socket
import subprocess
import sys
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase

from config.db_router import ModuleRouter
from config.testkit import World


class SeedTests(TestCase):
    def test_seed_inserts_seven_disabled_rows_and_leaves_existing_rows_unchanged(self):
        node_id = str(World().north.pk)
        output = StringIO()
        call_command("seed_collector_config", "--org-node-id", node_id, "--integration-settings",
                     '{"PROXMOX_HOST":"proxmox.example.test"}', stdout=output)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, ctid
                FROM collector_integration ORDER BY integration_key
            """)
            first = cursor.fetchall()
            self.assertEqual(len(first), 7)
            self.assertTrue(all(not enabled and cadence == 300 for _, enabled, cadence, *_ in first))
            proxmox = next(row for row in first if row[0] == "proxmox")
            self.assertEqual((proxmox[3], json.loads(proxmox[4])), (
                ["PROXMOX_TOKEN_ID", "PROXMOX_TOKEN_SECRET"], {"PROXMOX_HOST": "proxmox.example.test"},
            ))

            call_command("seed_collector_config", "--org-node-id", node_id, stdout=output)
            cursor.execute("""
                SELECT integration_key, enabled, cadence_seconds, credential_env, settings, ctid
                FROM collector_integration ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), first)
        self.assertEqual(output.getvalue().splitlines(), [
            "Created 7 disabled collector integrations", "Created 0 disabled collector integrations",
        ])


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
        self.assertEqual(cursor.execute.call_count, 2)
        runtime.close.assert_called_once()
        self.assertEqual(output.getvalue().splitlines(), [
            "collector started with 2 disabled integrations", "collector heartbeat", "collector heartbeat",
        ])

    def test_worker_rejects_an_enabled_integration_and_a_wrong_login(self):
        runtime = MagicMock()
        cursor = runtime.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [("proxmox", True)]
        with patch.dict(settings.DATABASES, {"agora_collector": {}}), \
                patch(f"{self.command}.connections", {"agora_collector": runtime}):
            cursor.fetchone.return_value = ("agora_collector", "agora_collector")
            with self.assertRaisesMessage(CommandError, "every integration to be disabled"):
                call_command("run_collector")
            cursor.fetchone.return_value = ("agora_collector", "agora_app")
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
