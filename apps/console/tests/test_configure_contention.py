"""Configure POSTs remain retryable when a collector connection holds locks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from importlib.util import find_spec
from io import StringIO
from os import environ
from shutil import which
from threading import Event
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

from apps.commondata.collector import schedule
from apps.commondata.collector.retention import sweep
from apps.commondata.collector.stage import Outcome, Record, stage_records
from apps.commondata.collector.vault import KEY_ENV
from apps.core.services import utcnow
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

    @patch.dict(environ, {KEY_ENV: Fernet.generate_key().decode()})
    def test_quickbooks_saves_while_settlement_and_retention_hold_capture_state(self):
        key = "quickbooks"
        url = reverse("console:partner_integration_detail", args=[key])
        now = utcnow()
        response = self.client.post(url, {
            "action": "save", "department": "finance",
            "QBO_REALM_ID": "123", "QBO_ENVIRONMENT": "sandbox",
            "QBO_CLIENT_ID": "fixture-client", "QBO_CLIENT_SECRET": "fixture-client-secret",
            "access_token": "fixture-access", "refresh_token": "fixture-refresh",
            "access_expires_at": (now + timedelta(hours=1)).isoformat(),
            "refresh_expires_at": (now + timedelta(days=1)).isoformat(),
        })
        self.assertEqual(response.status_code, 302)
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO composer_model (model_id, label, light_fill, light_ink, dark_fill, dark_ink)
                VALUES ('vendor/one', 'One', '#FFFFFF', '#000000', '#000000', '#FFFFFF'),
                       ('vendor/two', 'Two', '#FFFFFF', '#000000', '#000000', '#FFFFFF')
            """)
            cursor.execute(schedule.LOAD_ONE, (key,))
            row = schedule._integration(cursor.fetchone())
            old = now - timedelta(days=400)
            stage_records(cursor, row, [
                Record("invoice", "old", {"TxnDate": old.date().isoformat()}, scope={"account": "123"}),
            ], old)

        run_id = schedule._insert_run(connection, key, now)
        record = Record("invoice", "new", {"TxnDate": now.date().isoformat()},
                        scope={"account": "123"}, snapshot=True)

        def settle():
            ctx = {"connection": connection, "row": row, "now": now, "log": None,
                   "completed": None, "run_id": run_id}
            return schedule._settle_with_binding(ctx, Outcome([record]), None, False, False, None, 1, now)

        for work, model, expected in (
            (settle, "vendor/one", 1),
            (lambda: sweep(connection, now, apply=True), "vendor/two", {
                "logs": 0, "capture_history_snapshots": 0, "staged_fact_history": 1,
                "source_records_retired": 1, "compression_credits": 0, "schedule_revisions": 0,
            }),
        ):
            with self.subTest(model=model), ThreadPoolExecutor(max_workers=1) as pool:
                locked, release = Event(), Event()

                def wait_after_lock(execute, sql, params, many, context):
                    result = execute(sql, params, many, context)
                    # Settlement locks the generation column directly. The sweep
                    # locks that same row as FOR UPDATE OF state after the scan.
                    holds_capture_state = (
                        isinstance(sql, str)
                        and "collector_capture_state" in sql
                        and "capture_generation" in sql
                        and "FOR UPDATE" in sql
                    )
                    if holds_capture_state:
                        locked.set()
                        if not release.wait(60):
                            raise AssertionError("Configure saves did not finish while the worker held the lock")
                    return result

                def run_worker():
                    try:
                        with connection.execute_wrapper(wait_after_lock):
                            return work()
                    finally:
                        connection.close()

                worker = pool.submit(run_worker)
                try:
                    if not locked.wait(30):
                        if worker.done():
                            worker.result()
                        self.fail("Worker did not lock capture state")
                    for data in ({"action": "set_model", "model": model},
                                 {"action": "disable"}, {"action": "enable"}):
                        response = self.client.post(
                            url, data, HTTP_HX_REQUEST="true", HTTP_X_SHELL_DETAIL="true",
                        )
                        self.assertEqual(response.headers.get("X-Configure-Succeeded"), "true")
                        self.assertNotContains(response, "data-configure-error")
                finally:
                    release.set()
                self.assertEqual(worker.result(timeout=30), expected)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT enabled, model_override FROM collector_integration WHERE integration_key = %s",
                                   (key,))
                    self.assertEqual(cursor.fetchone(), (True, model))

    def test_htmx_request_budget_change_can_retry_after_integration_unlocks(self):
        url = reverse("console:partner_integration_detail", args=["godaddy"])
        data = {"action": "set_request_budget", "request_budget": "12"}
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_X_SHELL_DETAIL": "true"}
        self.post_while_locked(
            "SELECT integration_key FROM collector_integration WHERE integration_key = 'godaddy' FOR NO KEY UPDATE",
            url, data, subject="GoDaddy request budget change", status=200, **headers,
        )
        with connection.cursor() as cursor:
            cursor.execute("SELECT request_budget FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (60,))
        self.assertContains(self.client.post(url, data, **headers), 'value="12"')
        with connection.cursor() as cursor:
            cursor.execute("SELECT request_budget FROM collector_integration WHERE integration_key = 'godaddy'")
            self.assertEqual(cursor.fetchone(), (12,))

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
