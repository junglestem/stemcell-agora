"""Overlapping password-reset operations on Postgres (docs/consumer-contract.md section 9).

The same shape as RestoreSoleTenantConcurrencyTests: a TransactionTestCase, one database connection per thread, and the
append-only tables' TRUNCATE guards lifted only while Django flushes between tests. The second thread must still be blocked
while the first holds the account row (tenancy.lock_tenant's select_for_update on the shared parent, taken before any code row).
"""
import re
import threading
import time
from unittest import mock

from django.db import connection
from django.test import TransactionTestCase

from apps.accounts import services as accounts
from apps.accounts.models import ResetCode
from apps.outbox.models import OutboxMessage
from config.testkit import PASSWORD

CODE = re.compile(r"\b([A-Z2-9]{4}-[A-Z2-9]{4})\b")
NEW_PASSWORD = "a brand new passphrase 77"


def _entitled(user):
    return True


class ResetConcurrencyTests(TransactionTestCase):
    """Two overlapping reset operations, each on its own connection. The append-only tables refuse TRUNCATE, which is how a
    TransactionTestCase resets the database, so those guards are lifted around that reset only."""

    GUARDS = """SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                WHERE t.tgfoid = 'agora_forbid_change'::regproc AND (t.tgtype & 32) = 32"""  # tgtype bit 32: fires on TRUNCATE

    def _set_guards(self, action):
        with connection.cursor() as cur:
            cur.execute(self.GUARDS)
            for table, trigger in cur.fetchall():
                cur.execute(f'ALTER TABLE "{table}" {action} TRIGGER "{trigger}"')

    def _fixture_teardown(self):
        self._set_guards("DISABLE")
        try:
            super()._fixture_teardown()
        finally:
            self._set_guards("ENABLE")

    def setUp(self):
        self.user = accounts.create_user("ann@acme.example", "Ann", PASSWORD)

    def _overlap(self, first_fn, second_fn):
        """Run the two calls on two threads. The first holds the account lock; the second must still be waiting on it."""
        first_holding, second_at_lock, release_first = threading.Event(), threading.Event(), threading.Event()
        errors = []
        real_lock = accounts._lock_account

        def lock(user):
            if threading.current_thread().name == "second":
                second_at_lock.set()
            row = real_lock(user)
            if threading.current_thread().name == "first":
                first_holding.set()
                if not release_first.wait(15):
                    raise TimeoutError("the first reset was not released")
            return row

        def run(name, fn):
            try:
                fn()
            except BaseException as exc:  # reported on the main thread; a deadlock lands here too
                errors.append((name, exc))
            finally:
                connection.close()

        second = None
        with mock.patch.object(accounts, "_lock_account", lock):
            first = threading.Thread(target=run, args=("first", first_fn), name="first")
            first.start()
            try:
                self.assertTrue(first_holding.wait(15), errors)
                second = threading.Thread(target=run, args=("second", second_fn), name="second")
                second.start()
                self.assertTrue(second_at_lock.wait(15), errors)
                self.assertTrue(self._wait_for_row_lock(), errors)  # waiting in Postgres, not merely slow after the lock
                self.assertTrue(second.is_alive(), errors)
            finally:
                release_first.set()
                first.join(30)
                if second is not None:
                    second.join(30)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])

    def _wait_for_row_lock(self):
        """True once some other backend is waiting on a lock. The first thread holds the account row and is idle in Python;
        the second's select_for_update is the waiter."""
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with connection.cursor() as cur:
                cur.execute(
                    """SELECT 1 FROM pg_stat_activity
                       WHERE datname = current_database() AND pid <> pg_backend_pid() AND wait_event_type = 'Lock' LIMIT 1"""
                )
                if cur.fetchone() is not None:
                    return True
            time.sleep(0.02)
        return False

    def test_overlapping_requests_leave_one_live_code_and_void_the_earlier(self):
        email = self.user.email

        def issue():
            accounts.request_reset_code(email, audience="canopy", app_name="Canopy", entitled=_entitled)

        self._overlap(issue, issue)
        rows = list(ResetCode.objects.filter(user=self.user, audience="canopy").order_by("id"))
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[0].used_at)  # the earlier code is voided, not merely hidden once the newer one expires
        self.assertIsNone(rows[1].used_at)
        first, second = (CODE.search(message.body).group(1) for message in OutboxMessage.objects.order_by("id"))
        with self.assertRaises(accounts.ResetCodeInvalid):
            accounts.check_reset_code(email, audience="canopy", code=first, entitled=_entitled)
        accounts.check_reset_code(email, audience="canopy", code=second, entitled=_entitled)

    def test_overlapping_completions_for_two_audiences_wait_on_the_account_and_finish(self):
        email = self.user.email
        codes = {}
        for audience in ("canopy", "moab"):
            accounts.request_reset_code(email, audience=audience, app_name=audience.title(), entitled=_entitled)
            codes[audience] = CODE.search(OutboxMessage.objects.order_by("id").last().body).group(1)
        self.assertEqual(ResetCode.objects.filter(user=self.user, used_at__isnull=True).count(), 2)
        results = {}

        def finish(audience):
            try:
                accounts.complete_reset(email, audience=audience, code=codes[audience], new_password=NEW_PASSWORD, entitled=_entitled)
            except accounts.ResetCodeInvalid:
                results[threading.current_thread().name] = "invalid"
            else:
                results[threading.current_thread().name] = "ok"

        self._overlap(lambda: finish("canopy"), lambda: finish("moab"))
        self.assertEqual(results, {"first": "ok", "second": "invalid"})
        person = accounts.get_by_email(email)
        self.assertTrue(person.check_password(NEW_PASSWORD))
        self.assertFalse(person.check_password(PASSWORD))
        self.assertEqual(ResetCode.objects.filter(user=self.user, used_at__isnull=True).count(), 0)
