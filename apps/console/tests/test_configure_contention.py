"""Configure POSTs remain retryable when a collector connection holds locks."""
from contextlib import contextmanager
from io import StringIO
from os import environ
from time import monotonic
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse

from apps.commondata.collector.vault import KEY_ENV
from config.testkit import RealCommitTestCase, World


@contextmanager
def locked_row(query):
    holder = connection.copy()
    try:
        holder.set_autocommit(False)
        with holder.cursor() as cursor:
            cursor.execute(query)
            assert cursor.fetchone() is not None
        yield
    finally:
        holder.close()


@override_settings(COMPOSER_MODEL="", COMPOSER_API_KEY="")
class ConfigureContentionTests(RealCommitTestCase):
    def setUp(self):
        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO())
        self.client.force_login(world.olive)
        # Bound the regression itself if the application fuse is removed.
        with connection.cursor() as cursor:
            cursor.execute("SET statement_timeout = '12s'")
        self.addCleanup(self.reset_timeout)

    def reset_timeout(self):
        with connection.cursor() as cursor:
            cursor.execute("RESET statement_timeout")

    def post_while_locked(self, query, url, data, *, status=400, **headers):
        with locked_row(query):
            started = monotonic()
            result = self.client.post(url, data, **headers)
            self.assertLess(monotonic() - started, 6)
            self.assertContains(result, "The settings are busy. Try saving again", status_code=status)

    @patch.dict(environ, {KEY_ENV: Fernet.generate_key().decode()})
    def test_enable_retries_after_a_run_order_row_unlocks(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        url = reverse("console:partner_integration_detail", args=["godaddy"])
        data = {
            "action": "save", "department": "operations",
            "GODADDY_API_KEY": "fixture-key", "GODADDY_API_SECRET": "fixture-secret",
        }
        headers = {"HTTP_X_SHELL_DETAIL": "true"}
        self.post_while_locked(
            "SELECT integration_key FROM collector_integration WHERE integration_key = 'github' FOR NO KEY UPDATE",
            url, data, **headers,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (False,))
            cursor.execute("SELECT 1 FROM collector_credential WHERE integration_key = 'godaddy'")
            self.assertIsNone(cursor.fetchone())
        self.assertContains(self.client.post(url, data, **headers), "data-close-shell-detail")
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (True,))

    def test_htmx_backoff_change_can_retry_after_state_unlocks(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET failure_backoff = true WHERE integration_key = 'godaddy'")
            cursor.execute("""
                INSERT INTO collector_state (integration_key, backoff_until)
                VALUES ('godaddy', now() + interval '1 minute')
            """)
        url = reverse("console:partner_integration_detail", args=["godaddy"])
        data = {"action": "set_failure_backoff", "failure_backoff": "false"}
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_X_SHELL_DETAIL": "true"}
        self.post_while_locked(
            "SELECT integration_key FROM collector_state WHERE integration_key = 'godaddy' FOR NO KEY UPDATE",
            url, data, status=200, **headers,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT failure_backoff FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (True,))
        self.assertContains(self.client.post(url, data, **headers), 'id="failure-backoff-form-godaddy"')
        with connection.cursor() as cursor:
            cursor.execute("SELECT failure_backoff FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (False,))

    def test_model_removal_retries_after_shared_rows_unlock(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO composer_model (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
                VALUES ('vendor/example', 'Example', '#FFFFFF', '#000000', '#000000', '#FFFFFF')
            """)
        url = reverse("console:composer_models")
        data = {"action": "remove", "model": "vendor/example"}
        for query in (
            "SELECT integration_key FROM collector_integration WHERE integration_key = 'godaddy' FOR NO KEY UPDATE",
            "SELECT model_id FROM composer_model WHERE model_id = 'vendor/example' FOR NO KEY UPDATE",
        ):
            with self.subTest(query=query):
                self.post_while_locked(query, url, data)
                self.assertNotIn("composer_model_undo", self.client.session)
        self.assertRedirects(self.client.post(url, data), url)
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM composer_model WHERE model_id = 'vendor/example'")
            self.assertIsNone(cursor.fetchone())
