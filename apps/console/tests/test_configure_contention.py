"""Configure POSTs remain retryable when a collector connection holds locks."""
from contextlib import contextmanager
from importlib.util import find_spec
from io import StringIO
from os import environ
from shutil import which
from time import monotonic, sleep
from unittest import skipUnless
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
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
        yield holder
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

    def post_while_locked(self, query, url, data, *, subject, status=400, **headers):
        with locked_row(query), patch("apps.core.configure_writes.sleep", wraps=sleep) as pause:
            started = monotonic()
            result = self.client.post(url, data, **headers)
            self.assertLess(monotonic() - started, 6)
        pause.assert_called_once()
        self.assertNotIn("X-Configure-Succeeded", result.headers)
        self.assertContains(result, f"{subject} was not saved.", status_code=status)
        self.assertContains(result, "The collector may still be writing integration state", status_code=status)
        self.assertContains(result, "Wait 5 seconds, then submit the change again.", status_code=status)
        self.assertContains(result, 'class="callout callout--negative" role="alert" data-configure-error', status_code=status)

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
            url, data, subject="GoDaddy settings change", **headers,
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
            url, data, subject="GoDaddy failure backoff change", status=200, **headers,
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
                self.post_while_locked(query, url, data, subject="Removing vendor/example from Composer Models")
                self.assertNotIn("composer_model_undo", self.client.session)
        result = self.client.post(url, data, follow=True)
        self.assertRedirects(result, url)
        self.assertNotContains(result, "data-configure-error")
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM composer_model WHERE model_id = 'vendor/example'")
            self.assertIsNone(cursor.fetchone())

    def test_snapshot_schedule_error_can_clear_after_another_htmx_save(self):
        url = reverse("console:partner_integrations")
        self.post_while_locked(
            "SELECT revision FROM collector_snapshot_schedule FOR NO KEY UPDATE",
            url,
            {"action": "set_snapshot_schedule", "snapshot_daily": "on", "snapshot_time": "13:37"},
            subject="The snapshot schedule change", status=200, HTTP_HX_REQUEST="true",
        )
        result = self.client.post(url, {"action": "set_max_threads", "max_threads": 2}, HTTP_HX_REQUEST="true")
        self.assertEqual(result.headers["X-Configure-Succeeded"], "true")
        self.assertNotContains(result, "data-configure-error")

    def test_automatic_retry_saves_after_the_first_attempt_rolls_back(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'godaddy'")
        with locked_row(
            "SELECT integration_key FROM collector_integration WHERE integration_key = 'godaddy' FOR NO KEY UPDATE"
        ) as holder, patch("apps.core.configure_writes.sleep", side_effect=lambda _: holder.rollback()) as pause:
            started = monotonic()
            result = self.client.post(
                reverse("console:partner_integration_detail", args=["godaddy"]),
                {"action": "disable"}, HTTP_HX_REQUEST="true", HTTP_X_INTEGRATION_LIST="true",
            )
            self.assertLess(monotonic() - started, 6)
        pause.assert_called_once()
        self.assertNotContains(result, 'class="callout callout--negative" role="alert"')
        with connection.cursor() as cursor:
            cursor.execute("SELECT enabled FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (False,))


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render Configure alerts")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class ConfigureContentionBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_success_clears_the_previous_alert_outside_the_swap(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO())
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with (
            locked_row("SELECT revision FROM collector_snapshot_schedule FOR NO KEY UPDATE") as holder,
            sync_playwright() as playwright,
            playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"]) as browser,
        ):
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            schedule = page.locator("#snapshot-schedule")
            alert = schedule.get_by_role("alert")
            schedule.locator('[name="snapshot_daily"]').evaluate("(input) => { input.checked = true; }")
            schedule.locator('[name="snapshot_time"]').evaluate("(input) => { input.value = '13:37'; }")
            schedule.evaluate("(form) => form.requestSubmit()")
            expect(alert).to_contain_text("The snapshot schedule change was not saved.", timeout=8000)
            # Release the lock while Playwright's event loop is active.
            holder.connection.rollback()

            # This save swaps the threads feedback only. The schedule alert must still clear.
            threads = page.locator("#collector-max-threads")
            with page.expect_response(lambda response: response.request.method == "POST") as saved:
                threads.evaluate("(input) => { input.value = 2; input.form.requestSubmit(); }")
            self.assertEqual(saved.value.headers.get("x-configure-succeeded"), "true")
            expect(alert).to_be_hidden()
