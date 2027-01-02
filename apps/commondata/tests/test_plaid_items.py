"""One Plaid integration holds a set of Items."""
import importlib
import json
from datetime import datetime, timedelta, timezone
from io import StringIO

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase

from apps.commondata.collector.dispatch import dispatch_due
from apps.commondata.collector.errors import PollError
from apps.commondata.collector.pollers import plaid
from apps.commondata.collector.vault import KEY_ENV, resolve
from apps.commondata.management.commands.seed_collector_config import bind_scope
from apps.commondata.tests.test_collector import _Transport
from apps.commondata.tests.test_collector_pollers import run
from config.testkit import World

SQL = importlib.import_module("apps.commondata.migrations.0038_plaid_items").SQL
WHEN = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)


def _document(value):
    return json.loads(value) if isinstance(value, str) else value


class PlaidScopeTests(SimpleTestCase):
    def test_an_explicit_item_set_is_the_account_binding(self):
        document = {"PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
        ]}
        scope = bind_scope("plaid", document, {"account": ["item-old"]})
        self.assertEqual(scope["account"], ["item-square", "item-bank"])

    def test_a_legacy_item_id_fills_only_an_empty_binding(self):
        filled = bind_scope("plaid", {"PLAID_ITEM_ID": "item-home"}, {"account": ["item-kept"]})
        self.assertEqual(filled["account"], ["item-kept"])
        empty = bind_scope("plaid_demo", {"PLAID_ITEM_ID": "item-home"}, {})
        self.assertEqual(empty["account"], ["item-home"])


class PlaidMigrationTests(TestCase):
    def test_the_legacy_vault_row_and_item_id_become_one_item(self):
        world = World()
        key = Fernet.generate_key()
        token = Fernet(key).encrypt(b"square-access-token")
        pending = Fernet(key).encrypt(b"pending-usbank-token")
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_integration (
                    integration_key, enabled, cadence_seconds, org_node_id, rbac_domain,
                    credential_env, settings, target_scope
                ) VALUES
                    ('plaid', true, 300, %s, 'finance',
                     ARRAY['PLAID_CLIENT_ID', 'PLAID_SECRET', 'PLAID_ACCESS_TOKEN'],
                     '{"PLAID_ENVIRONMENT":"production","PLAID_ITEM_ID":"item-square"}'::jsonb,
                     '{"account":"item-square"}'::jsonb),
                    ('plaid_demo', false, 300, %s, 'finance',
                     ARRAY['PLAID_CLIENT_ID', 'PLAID_SECRET', 'PLAID_ACCESS_TOKEN'],
                     '{"PLAID_ENVIRONMENT":"sandbox","PLAID_ITEM_ID":"item-demo"}'::jsonb,
                     '{}'::jsonb)
            """, [world.north.pk, world.north.pk])
            cursor.execute("""
                INSERT INTO collector_credential (integration_key, name, ciphertext)
                VALUES ('plaid', 'PLAID_ACCESS_TOKEN', %s),
                       ('plaid', 'PLAID_ACCESS_TOKEN_PENDING_USBANK', %s)
            """, [token, pending])
            cursor.execute(SQL)
            cursor.execute(SQL)
            plaid_row = self._row(cursor, "plaid")
            demo_row = self._row(cursor, "plaid_demo")
            cursor.execute("""
                SELECT name, ciphertext FROM collector_credential
                WHERE integration_key = 'plaid' ORDER BY name
            """)
            stored = cursor.fetchall()

        self.assertEqual(plaid_row["credential_env"], [
            "PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN",
        ])
        self.assertEqual(plaid_row["settings"]["PLAID_ITEM_ID"], "item-square")
        self.assertEqual(plaid_row["settings"]["PLAID_ITEMS"], [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
        ])
        self.assertEqual(plaid_row["target_scope"]["account"], ["item-square"])
        self.assertEqual(
            [(name, bytes(ciphertext)) for name, ciphertext in stored],
            [
                ("PLAID_ACCESS_TOKEN", bytes(token)),
                ("PLAID_ACCESS_TOKEN:item-square", bytes(token)),
                ("PLAID_ACCESS_TOKEN_PENDING_USBANK", bytes(pending)),
            ],
        )
        opened = resolve(
            connection, "plaid", ["PLAID_ACCESS_TOKEN:item-square"],
            {KEY_ENV: key.decode(), "PLAID_ACCESS_TOKEN:item-square": "env-token"},
        )
        self.assertEqual(opened["PLAID_ACCESS_TOKEN:item-square"], "square-access-token")
        # The collector already running resolves only credential_env and
        # requires PLAID_ACCESS_TOKEN. That declaration still opens the
        # sealed Square token after the per-item copy exists.
        legacy = resolve(
            connection, "plaid", plaid_row["credential_env"],
            {KEY_ENV: key.decode(), "PLAID_ACCESS_TOKEN": "env-token"},
        )
        self.assertEqual(legacy["PLAID_ACCESS_TOKEN"], "square-access-token")
        self.assertEqual(demo_row["credential_env"], [
            "PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN",
        ])
        self.assertEqual(demo_row["settings"]["PLAID_ITEMS"], [
            {"item_id": "item-demo", "credential": "PLAID_ACCESS_TOKEN"},
        ])
        self.assertEqual(demo_row["target_scope"]["account"], ["item-demo"])

    def test_a_row_without_an_item_id_is_left_alone(self):
        world = World()
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_integration (
                    integration_key, enabled, cadence_seconds, org_node_id, rbac_domain,
                    credential_env, settings, target_scope
                ) VALUES (
                    'plaid', false, 300, %s, 'finance',
                    ARRAY['PLAID_CLIENT_ID', 'PLAID_SECRET', 'PLAID_ACCESS_TOKEN'],
                    '{"PLAID_ENVIRONMENT":"production"}'::jsonb, '{}'::jsonb
                )
            """, [world.north.pk])
            cursor.execute(SQL)
            row = self._row(cursor, "plaid")
        self.assertNotIn("PLAID_ITEMS", row["settings"])
        self.assertEqual(row["credential_env"], [
            "PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN",
        ])
        self.assertEqual(row["target_scope"], {})

    def _row(self, cursor, key):
        cursor.execute("""
            SELECT credential_env, settings, target_scope
            FROM collector_integration WHERE integration_key = %s
        """, [key])
        credential_env, settings, scope = cursor.fetchone()
        return {
            "credential_env": list(credential_env),
            "settings": _document(settings),
            "target_scope": _document(scope),
        }


class PlaidSetPollTests(TestCase):
    def setUp(self):
        call_command("seed_collector_config", "--org-node-id", str(World().north.pk), stdout=StringIO())
        self.now = WHEN
        settings = {
            "PLAID_ENVIRONMENT": "sandbox",
            "PLAID_ITEMS": [
                {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
                {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
            ],
        }
        scope = {"account": ["item-square", "item-bank"]}
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false, request_budget = 1000000")
            cursor.execute("""
                UPDATE collector_integration
                SET enabled = true, settings = %s::jsonb, target_scope = %s::jsonb
                WHERE integration_key = 'plaid'
            """, [json.dumps(settings), json.dumps(scope)])
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'plaid'")

    def test_two_items_publish_under_their_own_scopes_and_one_failure_does_not_zero_the_other(self):
        state = {"fail_bank": False}

        def handler(method, url, kwargs):
            token = kwargs["json"]["access_token"]
            bank = token == "token-bank"
            item = "item-bank" if bank else "item-square"
            account = "acc-bank" if bank else "acc-square"
            transaction = "tx-bank" if bank else "tx-square"
            if bank and state["fail_bank"] and url.endswith("/accounts/get"):
                return 400, {"error_code": "ITEM_LOGIN_REQUIRED", "error_type": "ITEM_ERROR"}, None
            extra = "tx-square-2" if not bank and state["fail_bank"] else None
            return _item_surface(url, item=item, account=account, transaction=transaction, extra=extra)

        environ = {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN:item-square": "token-square",
            "PLAID_ACCESS_TOKEN:item-bank": "token-bank",
        }
        dispatch_due(connection, now=self.now, environ=environ, transport=_Transport(handler))
        self._assert_run("settled", None)
        self.assertEqual(self._sources("item"), ["item-bank", "item-square"])
        self.assertEqual(self._sources("transaction"), ["tx-bank", "tx-square"])
        self.assertNotIn("tx-square-2", self._sources("transaction"))
        self.assertEqual(self._current("account", "acc-bank"), "settled")
        self.assertEqual(self._current("account", "acc-square"), "settled")

        state["fail_bank"] = True
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM collector_state WHERE integration_key = 'plaid'")
        # The same observed_at would collide with the first item fact and drop the failure.
        dispatch_due(
            connection, now=self.now + timedelta(minutes=5), environ=environ, transport=_Transport(handler),
        )
        self._assert_run("failed", "HTTP_400")
        self.assertEqual(self._run_count(), 2)
        self.assertEqual(self._failures(), [("item", "item-bank", "HTTP_400")])
        self.assertEqual(self._current("account", "acc-bank"), "settled")
        self.assertEqual(self._current("item", "item-bank"), "settled")
        self.assertIn("tx-square-2", self._sources("transaction"))
        self.assertIn("tx-bank", self._sources("transaction"))
        self.assertEqual(self._tombstones(), [])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT consecutive_failures, last_error_class, backoff_until = due_at
                FROM collector_state WHERE integration_key = 'plaid'
            """)
            self.assertEqual(cursor.fetchone(), (1, "HTTP_400", True))

    def _run_count(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM collector_run WHERE integration_key = 'plaid'")
            return cursor.fetchone()[0]

    def _assert_run(self, outcome, error_class):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT outcome, error_class FROM collector_run
                WHERE integration_key = 'plaid' ORDER BY id DESC LIMIT 1
            """)
            self.assertEqual(cursor.fetchone(), (outcome, error_class))

    def _sources(self, dataset):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.source_record
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'plaid' AND e.dataset = %s AND f.state = 'settled'
                ORDER BY f.source_record
            """, [dataset])
            return [row[0] for row in cursor.fetchall()]

    def _current(self, dataset, source):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.state
                FROM facts_record_current c
                JOIN facts_fact f ON f.id = c.fact_id
                JOIN facts_endpoint e ON e.id = c.endpoint_id
                WHERE e.integration_key = 'plaid' AND e.dataset = %s AND c.source_record = %s
            """, [dataset, source])
            found = cursor.fetchone()
        self.assertIsNotNone(found)
        return found[0]

    def _failures(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT e.dataset, f.source_record, f.error_class
                FROM facts_fact f JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'plaid' AND f.state = 'failed'
                ORDER BY f.id
            """)
            return cursor.fetchall()

    def _tombstones(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT f.source_record FROM facts_fact f
                JOIN facts_endpoint e ON e.id = f.endpoint_id
                WHERE e.integration_key = 'plaid' AND f.marker = 'tombstone'
            """)
            return cursor.fetchall()


def _item_surface(url, *, item, account, transaction, extra):
    if url.endswith("/accounts/get") or url.endswith("/accounts/balance/get"):
        return 200, {
            "accounts": [{"account_id": account, "name": item, "balances": {"current": 1, "iso_currency_code": "USD"}}],
            "item": {"item_id": item},
        }, None
    if url.endswith("/liabilities/get"):
        return 200, {"accounts": [], "item": {"item_id": item}, "liabilities": {
            "credit": [], "mortgage": [], "student": [], "loan": [], "line_of_credit": [],
        }}, None
    if url.endswith("/transactions/sync"):
        added = [{"transaction_id": transaction, "account_id": account, "amount": 1, "name": item, "date": "2026-12-02"}]
        if extra and item == "item-square":
            added.append({"transaction_id": extra, "account_id": account, "amount": 2, "name": "next", "date": "2026-12-03"})
        return 200, {
            "added": added, "modified": [], "removed": [], "next_cursor": "done", "has_more": False,
        }, None
    raise AssertionError(url)


class PlaidPollSetTests(SimpleTestCase):
    def test_two_items_stage_under_their_own_scopes(self):
        def handler(method, url, kwargs):
            self.assertEqual(method, "POST")
            token = kwargs["json"]["access_token"]
            item = "item-square" if token == "token-square" else "item-bank"
            account = "acc-square" if token == "token-square" else "acc-bank"
            return _unit_surface(url, kwargs, item=item, account=account)

        outcome, calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN:item-square": "token-square",
            "PLAID_ACCESS_TOKEN:item-bank": "token-bank",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
        ]}, handler)
        self.assertFalse(outcome.failed)
        self.assertEqual(outcome.complete_datasets, frozenset(plaid.DATASETS))
        transactions = {
            record.scope["account"]: record.source_record
            for record in outcome.records if record.dataset == "transaction"
        }
        self.assertEqual(transactions, {"item-square": "tx-item-square", "item-bank": "tx-item-bank"})
        self.assertEqual(
            {kwargs["json"]["access_token"] for _, _, kwargs in calls},
            {"token-square", "token-bank"},
        )
        self.assertNotIn("PLAID_ACCESS_TOKEN", {kwargs["json"].get("access_token") for _, _, kwargs in calls})

    def test_liabilities_invalid_product_is_scoped_to_the_refused_item(self):
        def handler(method, url, kwargs):
            item = kwargs["json"]["access_token"]
            if url.endswith("/liabilities/get"):
                if item == "item-square":
                    return 400, {"error_code": "INVALID_PRODUCT"}, None
                return 200, {"liabilities": {"credit": [{"account_id": "acc-item-bank"}]}}, None
            return _unit_surface(url, kwargs, item=item, account=f"acc-{item}")

        outcome, _ = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN:item-square": "item-square",
            "PLAID_ACCESS_TOKEN:item-bank": "item-bank",
        }, {"PLAID_ENVIRONMENT": "production", "PLAID_ITEMS": ["item-square", "item-bank"]}, handler)

        self.assertFalse(outcome.failed)
        self.assertIsNone(outcome.error_class)
        self.assertEqual(outcome.complete_datasets, set(plaid.DATASETS) - {"liability", "liability_apr"})
        self.assertEqual(
            [(row.dataset, row.error_class, row.scope) for row in outcome.records if row.state == "failed"],
            [("liability", "INVALID_PRODUCT", {"account": "item-square"})],
        )
        self.assertEqual(
            {(row.dataset, row.scope["account"]) for row in outcome.records if row.state == "settled"},
            {(dataset, item) for dataset in ("item", "account", "balance", "transaction")
             for item in ("item-square", "item-bank")} | {("liability", "item-bank")},
        )

    def test_one_item_failing_still_stages_the_other_and_records_only_that_item(self):
        def handler(method, url, kwargs):
            token = kwargs["json"]["access_token"]
            if token == "token-bank" and url.endswith("/accounts/get"):
                return 400, {"error_code": "ITEM_LOGIN_REQUIRED"}, None
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        outcome, _calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN:item-square": "token-square",
            "PLAID_ACCESS_TOKEN:item-bank": "token-bank",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
        ]}, handler)
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.error_class, "HTTP_400")
        self.assertEqual(outcome.complete_datasets, frozenset())
        failed = [(record.source_record, record.error_class, record.scope) for record in outcome.records if record.state == "failed"]
        self.assertEqual(failed, [("item-bank", "HTTP_400", {"account": "item-bank"})])
        settled = {record.scope["account"] for record in outcome.records if record.state == "settled"}
        self.assertEqual(settled, {"item-square"})

    def test_a_mismatched_token_does_not_publish_onto_the_other_item(self):
        def handler(method, url, kwargs):
            token = kwargs["json"]["access_token"]
            if token == "token-bank":
                return _unit_surface(url, kwargs, item="item-square", account="acc-foreign")
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        outcome, _calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN:item-square": "token-square",
            "PLAID_ACCESS_TOKEN:item-bank": "token-bank",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
        ]}, handler)
        self.assertEqual(
            [(record.source_record, record.error_class) for record in outcome.records if record.state == "failed"],
            [("item-bank", "item_mismatch")],
        )
        self.assertFalse(any(record.source_record == "acc-foreign" for record in outcome.records))
        self.assertTrue(any(record.source_record == "acc-square" and record.state == "settled" for record in outcome.records))

    def test_the_declared_legacy_name_stays_beside_the_item_vault_key(self):
        settings = {"PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
        ]}
        self.assertEqual(
            plaid.credential_names(
                ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN"), settings,
            ),
            (
                "PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_ACCESS_TOKEN",
                "PLAID_ACCESS_TOKEN:item-square",
            ),
        )

    def test_a_sole_item_with_both_tokens_uses_the_item_vault_key(self):
        def handler(method, url, kwargs):
            self.assertEqual(kwargs["json"]["access_token"], "token-square")
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        outcome, _calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
            "PLAID_ACCESS_TOKEN": "legacy-token",
            "PLAID_ACCESS_TOKEN:item-square": "token-square",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
        ]}, handler)
        self.assertFalse(outcome.failed)
        self.assertTrue(all(record.scope == {"account": "item-square"} for record in outcome.records))

    def test_the_legacy_token_still_polls_the_one_item(self):
        def handler(method, url, kwargs):
            self.assertEqual(kwargs["json"]["access_token"], "legacy-token")
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        outcome, _calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "legacy-token",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
        ]}, handler)
        self.assertFalse(outcome.failed)
        self.assertTrue(all(record.scope == {"account": "item-square"} for record in outcome.records))

    def test_the_legacy_token_is_not_a_shared_token_for_a_second_item(self):
        def handler(method, url, kwargs):
            raise AssertionError(url)

        outcome, calls = run(plaid.poll, {
            "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret", "PLAID_ACCESS_TOKEN": "legacy-token",
        }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
            {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
        ]}, handler)
        self.assertEqual(calls, [])
        self.assertTrue(outcome.failed)
        self.assertEqual(
            [(record.source_record, record.error_class) for record in outcome.records],
            [("item-square", "missing_credential"), ("item-bank", "missing_credential")],
        )

    def test_a_throttle_on_one_item_propagates_the_server_wait(self):
        def handler(method, url, kwargs):
            token = kwargs["json"]["access_token"]
            if token == "token-bank":
                return 429, {"error_code": "RATE_LIMIT_EXCEEDED"}, {"headers": {"Retry-After": "9"}}
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        with self.assertRaises(PollError) as raised:
            run(plaid.poll, {
                "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
                "PLAID_ACCESS_TOKEN:item-square": "token-square",
                "PLAID_ACCESS_TOKEN:item-bank": "token-bank",
            }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
                {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
                {"item_id": "item-bank", "credential": "PLAID_ACCESS_TOKEN:item-bank"},
            ]}, handler)
        self.assertEqual(raised.exception.error_class, "HTTP_429")
        self.assertEqual(raised.exception.retry_after, 9)

    def test_the_only_item_still_raises_on_a_throttle(self):
        def handler(method, url, kwargs):
            if url.endswith("/accounts/balance/get"):
                return 429, {"error_code": "RATE_LIMIT_EXCEEDED"}, {"headers": {"Retry-After": "9"}}
            return _unit_surface(url, kwargs, item="item-square", account="acc-square")

        with self.assertRaises(PollError) as raised:
            run(plaid.poll, {
                "PLAID_CLIENT_ID": "id", "PLAID_SECRET": "secret",
                "PLAID_ACCESS_TOKEN:item-square": "token-square",
            }, {"PLAID_ENVIRONMENT": "sandbox", "PLAID_ITEMS": [
                {"item_id": "item-square", "credential": "PLAID_ACCESS_TOKEN:item-square"},
            ]}, handler)
        self.assertEqual(raised.exception.retry_after, 9)


def _unit_surface(url, kwargs, *, item, account):
    if "cursor" in kwargs["json"]:
        raise AssertionError(kwargs["json"]["cursor"])
    if url.endswith("/accounts/get") or url.endswith("/accounts/balance/get"):
        return 200, {
            "accounts": [{"account_id": account, "balances": {"current": 1}}],
            "item": {"item_id": item},
        }, None
    if url.endswith("/liabilities/get"):
        return 200, {"liabilities": {"credit": [], "mortgage": [], "student": []}}, None
    if url.endswith("/transactions/sync"):
        return 200, {
            "added": [{"transaction_id": f"tx-{item}", "account_id": account, "amount": 1}],
            "modified": [], "removed": [], "next_cursor": "done", "has_more": False,
        }, None
    raise AssertionError(url)
