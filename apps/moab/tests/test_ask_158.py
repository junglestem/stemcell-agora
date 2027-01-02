"""Ask reads distinguish an unsupported question, an unavailable source, and a true zero (#158)."""
import base64
import json
import socket
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from django.core import signing
from django.core.management import call_command
from django.db import connection
from django.db.backends.utils import CursorWrapper
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from psycopg.errors import QueryCanceled
from psycopg.types.json import Jsonb

from apps.commondata.collector.catalog import record_date_paths
from apps.commondata.collector.pollers import REGISTRY, grafana, unifi_home, websites as websites_poller
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.tests.test_collector_pollers import _Conn, _Page, run
from apps.commondata.services import assign_integration_department, collector_datasets
from apps.moab import document_views, integrations, query_protection
from apps.moab.components import descriptors, lang
from apps.moab.components.composition import violations
from apps.moab.composer_client import Completion
from apps.moab.integrations import Integration
from apps.moab.integrations.generation import Generation, _check, _execute, _generate, payload
from apps.moab.integrations.query import MAX_LIMIT, Query
from apps.moab.integrations.prompt import ASSIST_DIVIDER, LITERAL_POLICY, assisted
from apps.moab.integrations.schema import Entity, Field, Schema
from apps.moab.models import QueryPlan
from apps.moab.scope import Scope
from apps.moab.documents.services import upload
from apps.moab.query_views import SALT
from apps.moab.read_models import staged, websites
from apps.moab.read_models.exposure import EXCLUSIONS, entity_datasets, exposure_problems
from apps.moab.read_models.outcomes import SCOPED_BINDINGS
from config.testkit import PASSWORD, World, member

HOST = "agora.junglestem.jstem.io"
ROOT = Path(__file__).resolve().parents[3]
UNCONDITIONAL_ORDER = "Every answer reads in one order: headline, then evidence (charts), then detail (tables and lists), then notes."
UNCONDITIONAL_REJECTION = "breaks the first, third (columns and rows) and fourth"
ASSISTED_ORDER = "An assisted answer paints the records the user asked for first."
ASSISTED_ACCEPTS = "The system accepts a chart after those records and does not reject it"


def _assert_provider_reading_order(test, text, *, assisted_ask):
    """The composition block of the provider system message, above the generation policy. A mocked reply cannot satisfy this."""
    if assisted_ask:
        lead = text.index(ASSISTED_ORDER)
        policy = text.index("## Generation policy")
        test.assertLess(lead, policy)
        test.assertLess(policy, text.index(ASSIST_DIVIDER))
        test.assertIn(ASSISTED_ACCEPTS, text)
        test.assertIn("do not move that chart in front of the records", text)
        test.assertNotIn(UNCONDITIONAL_ORDER, text)
        test.assertNotIn(UNCONDITIONAL_REJECTION, text)
    else:
        test.assertLess(text.index(UNCONDITIONAL_ORDER), text.index("## Generation policy"))
        test.assertIn(UNCONDITIONAL_REJECTION, text)
        test.assertNotIn(ASSISTED_ORDER, text)
        test.assertNotIn(ASSIST_DIVIDER, text)


# Each case describes upstream responses and one scalar projection per requested dataset.
EXPOSURE_CASES = (
    ("github", {"GITHUB_TOKEN": "test-token"}, {}, {"account": ["junglestem"]}, {
        "/user/repos": [{"full_name": "junglestem/example"}],
        "/repos/junglestem/example": {"default_branch": "main", "updated_at": "2026-12-15T00:00:00Z"},
        "/repos/junglestem/example/pulls": [{"number": 1, "updated_at": "2026-12-15T00:00:00Z",
                                                   "body_text": "Full text", "body_html": "<p>Full text</p>"}],
        "/repos/junglestem/example/branches": [{"name": "main", "commit": {"sha": "abc"}}],
        "/repos/junglestem/example/branches/main": {
            "name": "main",
            "commit": {"sha": "abc", "commit": {"message": "Initial commit"}},
            "_links": {
                "self": "https://api.github.com/repos/junglestem/example/branches/main",
                "html": "https://github.com/junglestem/example/tree/main",
            },
            "protection": {"enabled": False},
        },
        "/repos/junglestem/example/commits": [{"sha": "abc", "commit": {"message": "Initial commit",
                                            "committer": {"date": "2026-12-15T00:00:00Z"}}}],
        "/repos/junglestem/example/commits/abc/check-suites": {"total_count": 1},
        "/repos/junglestem/example/commits/abc/check-runs": {
            "total_count": 1, "check_runs": [{"id": 8, "name": "review", "head_sha": "abc", "started_at": "2026-12-15T00:00:00Z"}],
        },
        "/repos/junglestem/example/actions/runs": {
            "total_count": 1, "workflow_runs": [{"id": 7, "head_sha": "abc", "created_at": "2026-12-15T00:00:00Z"}],
        },
        "/repos/junglestem/example/actions/runs/7/jobs": {
            "total_count": 1,
            "jobs": [{"id": 10, "name": "tests", "conclusion": "success", "started_at": "2026-12-15T00:00:00Z", "steps": [{"name": "raw"}]}],
        },
    }, {
        "pull": ("pull", {"number": 1, "body_text": "Full text", "body_html": "<p>Full text</p>"}),
        "branch": ("branch", {"name": "main", "sha": "abc"}),
        "commit": ("commit", {"sha": "abc", "message": "Initial commit"}),
        "workflow_run": ("workflow_run", {"id": 7, "head_sha": "abc"}),
        "check_run": ("check_run", {"id": 8, "name": "review", "head_sha": "abc"}),
        "workflow_job": ("workflow_job", {"id": 10, "name": "tests", "conclusion": "success"}),
    }),
    ("proxmox", {"PROXMOX_TOKEN_ID": "test-id", "PROXMOX_TOKEN_SECRET": "test-secret"},
     {"PROXMOX_HOST": "https://pve.example.test"}, {}, {
         "/api2/json/cluster/status": {"data": [{"type": "node", "name": "pve", "online": 1}]},
         "/api2/json/nodes/pve/status": {"data": {"cpu": 0.25, "memory": {"used": 256, "total": 512}}},
         "/api2/json/nodes/pve/qemu": {"data": []},
         "/api2/json/nodes/pve/lxc": {"data": []},
         "/api2/json/nodes/pve/storage": {"data": []},
         "/api2/json/nodes/pve/tasks": {"data": [{"node": "pve", "type": "qmstart", "status": "OK", "starttime": 1797292800, "upid": "recent-task"}]},
     }, {
         "node_status": ("node_status", {"cpu": 0.25, "memory_used": 256, "memory_total": 512}),
         "task": ("tasks", {"node": "pve", "type": "qmstart", "status": "OK", "start_time": 1797292800, "upid": "recent-task"}),
     }),
    ("porkbun", {"PORKBUN_API_KEY": "test-id", "PORKBUN_SECRET_API_KEY": "test-secret"}, {}, {}, {
        "/api/json/v3/domain/listAll": {"status": "SUCCESS", "domains": [
            {"domain": "shop.test", "labels": [{"name": "production"}]},
        ]},
        "/api/json/v3/dns/retrieve/shop.test": (403, {"code": "API_ACCESS_DISABLED"}),
        "/api/json/v3/domain/getNs/shop.test": {"status": "SUCCESS", "ns": ["ns1.porkbun.com"]},
        "/api/json/v3/domain/getUrlForwarding/shop.test": {"status": "SUCCESS", "forwards": []},
        "/api/json/v3/email/getForwards/shop.test": {"status": "SUCCESS", "forwards": [], "dnsConfigured": True},
        "/api/json/v3/domain/getGlue/shop.test": {"status": "SUCCESS", "glue": [], "hosts": []},
        "/api/json/v3/dns/getDnssecRecords/shop.test": {"status": "SUCCESS", "records": {}},
        "/api/json/v3/ssl/retrieve/shop.test": {"status": "SUCCESS", "certificatechain": "chain", "publickey": "public"},
    }, {
        "dns_access": ("dns_access", {"domain": "shop.test", "api_access": False}),
        "domain": ("domain", {"domain": "shop.test", "labels": '[{"name": "production"}]'}),
        "nameservers": ("nameservers", {"domain": "shop.test", "nameservers": '["ns1.porkbun.com"]'}),
        "url_forwarding": ("url_forwarding", {"domain": "shop.test", "forwards": "[]"}),
        "email_forwarding": ("email_forwarding", {"domain": "shop.test", "dns_configured": True}),
        "glue": ("glue", {"domain": "shop.test", "glue": "[]"}),
        "dnssec": ("dnssec", {"domain": "shop.test", "records": "{}"}),
        "ssl_bundle": ("ssl_bundle", {"domain": "shop.test", "certificate_chain": "chain"}),
    }),
    ("grafana", {"GRAFANA_READ_TOKEN": "test-token"}, {"GRAFANA_URL": "https://grafana.example.test"},
     {}, {
         grafana.FOLDERS_PATH: [{"uid": "folder-home", "title": "Home", "id": 1}],
         grafana.RULER_PATH: {"Airport": [{"name": "PRISM Alerts", "rules": [{"grafana_alert": {"uid": "rule-1"}}]}]},
         grafana.STATES_PATH: {"data": {"groups": [{"name": "PRISM Alerts", "rules": [
             {"uid": "rule-1", "name": "Temperature", "state": "firing", "health": "ok"},
         ]}]}},
         grafana.HISTORY_PATH: {"data": {"values": [
             [1797418800000], [{"previous": "Normal", "current": "Alerting", "labels": {"device": "raw"}}],
         ]}},
         grafana.SILENCES_PATH: [],
         grafana.ALERTS_PATH: [],
         grafana.ANNOTATIONS_PATH: [],
         grafana.SEARCH_PATH: [],
     }, {
         "alert_state": ("grafana_states", {"uid": "rule-1", "group": "PRISM Alerts", "state": "firing"}),
         "alert_history": ("grafana_history", {
             "uid": "rule-1", "timestamp_ms": 1797418800000, "previous_state": "Normal", "current_state": "Alerting",
         }),
     }),
    ("homeassistant", {"HOMEASSISTANT_TOKEN": "test-token"}, {"HOMEASSISTANT_URL": "https://ha.example.test"}, {}, {
        "/api/config": {"version": "2026.10.0", "unit_system": {"length": "km"}, "latitude": 10.5},
        "/api/states": [{"entity_id": "sensor.hall", "state": "19", "last_updated": "2026-12-15T00:00:00Z"}],
        "/api/": {"message": "API running."},
        "/api/services": [{"domain": "light", "services": {"turn_on": {"name": "Turn on"}}}],
        "/api/events": [{"event": "state_changed", "listener_count": 5}],
        "/api/components": ["recorder"],
        "/api/discovery_info": {"location_name": "Home", "version": "2026.10.0"},
        "/api/calendars": [{"entity_id": "calendar.home", "name": "Home"}],
        "/api/calendars/calendar.home": [{"summary": "Delivery", "start": {"date": "2026-12-17"}}],
        "/api/history/period/2026-12-15T12%3A00%3A00%2B00%3A00": [
            [{"entity_id": "sensor.hall", "state": "18", "last_changed": "2026-12-16T09:00:00+00:00"}],
        ],
        "/api/logbook/2026-12-15T12%3A00%3A00%2B00%3A00": [
            {"entity_id": "sensor.hall", "name": "Hall", "state": "19", "when": "2026-12-16T10:00:00+00:00"},
        ],
    }, {
        "config": ("config", {"version": "2026.10.0", "length_unit": "km"}),
        "state": ("state", {"entity_id": "sensor.hall", "state": "19"}),
        "api_status": ("api_status", {"message": "API running."}),
        "service": ("service", {"domain": "light"}),
        "event": ("event", {"event": "state_changed", "listener_count": 5}),
        "component": ("component", {"name": "recorder"}),
        "discovery_info": ("discovery_info", {"location_name": "Home"}),
        "calendar": ("calendar", {"entity_id": "calendar.home", "name": "Home"}),
        "calendar_event": ("calendar_event", {"calendar_entity_id": "calendar.home", "summary": "Delivery"}),
        "history": ("history", {"entity_id": "sensor.hall", "state": "18"}),
        "logbook": ("logbook", {"entity_id": "sensor.hall", "state": "19"}),
    }),
    ("plaid", {"PLAID_CLIENT_ID": "test-id", "PLAID_SECRET": "test-secret", "PLAID_ACCESS_TOKEN": "test-token"},
     {"PLAID_ENVIRONMENT": "sandbox"}, {"account": ["item-1"]}, {
         "/accounts/get": {"accounts": [], "item": {"item_id": "item-1", "institution_id": "ins_1"}},
         "/accounts/balance/get": {"accounts": []},
         "/liabilities/get": {"liabilities": {"credit": [], "mortgage": [], "student": []}},
         "/transactions/sync": {"added": [], "modified": [], "removed": [], "next_cursor": "done", "has_more": False},
     }, {
         "item": ("item", {"item_id": "item-1", "institution_id": "ins_1"}),
     }),
    ("square", {"SQUARE_ACCESS_TOKEN": "test-token"}, {"SQUARE_ENVIRONMENT": "sandbox"}, {}, {
        "/v2/locations": {"locations": [{"id": "LOC1", "name": "North", "status": "ACTIVE", "currency": "USD"}]},
        "/v2/customers/search": {"customers": [{"id": "cust-1", "given_name": "Jane", "email_address": "private@test",
                                              "updated_at": "2026-12-15T00:00:00Z"}], "count": 1},
        "/v2/payments": {"payments": []},
        "/v2/orders/search": {"orders": []},
        "/v2/subscriptions/search": {"subscriptions": []},
        "/v2/bank-accounts": {"bank_accounts": [
            {"id": "bank-1", "bank_name": "Example Bank", "creditable": True, "account_number_suffix": "1234"},
        ]},
        "/v2/payouts": {"payouts": []},
    }, {
        "location": ("locations", {"id": "LOC1", "name": "North", "status": "ACTIVE"}),
        "customer": ("customers", {"id": "cust-1", "given_name": "Jane"}),
        "bank_account": ("bank_accounts", {"id": "bank-1", "bank_name": "Example Bank", "creditable": True}),
    }),
)


class WebsiteProber:
    def dns(self, host):
        return {"state": "up", "latency_ms": 6, "detail": "resolves to 1 address(es)"}

    def tls(self, host):
        return {"state": "responding", "latency_ms": 37, "detail": "certificate valid for 4 more days", "cert_days_left": 4}

    def http(self, url):
        return (
            {"state": "up", "latency_ms": 90, "detail": "status 200", "status_code": 200},
            {"state": "up", "latency_ms": None, "detail": "HTML page returned", "content_length": 1200},
        )


def _finish(key, outcome="settled", *, age=None, error_class=None):
    finished = timezone.now() if age is None else timezone.now() - age
    with connection.cursor() as cursor:
        cursor.execute("""
            INSERT INTO collector_run (integration_key, started_at, finished_at, outcome, error_class)
            VALUES (%s, %s, %s, %s, %s)
        """, (key, finished, finished, outcome, error_class))


def _stack_views(source: str) -> list[tuple[str, str]]:
    """The rendered Stack, in child order: component and its label.

    Statement order in the Lang source is not the order the Stack paints.
    """
    program = lang.parse(source if source.endswith("\n") else source + "\n")
    root = program.by_name()["root"].expr
    views = []
    for item in root.args[0].items:
        call = program.by_name()[item.name].expr
        label = next(arg.value for arg in call.args if isinstance(arg, lang.Str))
        views.append((call.name, label))
    return views


def _stage(key, records, target_scope=None):
    with connection.cursor() as cursor:
        if target_scope is not None:
            cursor.execute(
                "UPDATE collector_integration SET target_scope = %s WHERE integration_key = %s",
                [Jsonb(target_scope), key],
            )
        cursor.execute("""
            SELECT org_node_id, rbac_domain, public, target_scope
            FROM collector_integration WHERE integration_key = %s
        """, [key])
        node, domain, public, scope = cursor.fetchone()
        if isinstance(scope, str):
            scope = json.loads(scope)
        stage_records(cursor, {
            "key": key, "org_node_id": node, "rbac_domain": domain, "public": public,
            "target_scope": scope or {}, "secrets": [],
        }, records, timezone.now())


_QBO_TXN_DATASETS = frozenset({
    "invoice", "salesreceipt", "creditmemo", "refundreceipt",
    "bill", "purchase", "vendorcredit", "journalentry",
    "payment", "billpayment",
})


def _qbo_window_payload(dataset, payload):
    """Stamp the source clock the rolling window requires before a QuickBooks row can be staged.

    Transaction datasets admit on ``TxnDate``. Accounts and items admit on
    ``MetaData.LastUpdatedTime``. A missing clock is refused at stage time.
    """
    stamped = dict(payload)
    if dataset in _QBO_TXN_DATASETS:
        stamped.setdefault("TxnDate", timezone.now().date().isoformat())
        return stamped
    meta = stamped.get("MetaData")
    meta = dict(meta) if isinstance(meta, dict) else {}
    meta.setdefault("LastUpdatedTime", timezone.now().isoformat())
    stamped["MetaData"] = meta
    return stamped


def _qbo_record(dataset, identity, payload, scope):
    return Record(dataset, identity, _qbo_window_payload(dataset, payload), scope=scope)


def _qbo_profit_fixture(account="demo", invoice_amount=100):
    """Staged ledger for one QuickBooks twin.

    The default invoice of 100 is USD 139 income-side less USD 62 expense-side = USD 77.
    ``invoice_amount`` changes only that income line, so each twin asserts its own total.
    """
    scope = {"account": account}

    def record(dataset, identity, **payload):
        return _qbo_record(dataset, f"{dataset}:{identity}", {"Id": identity, **payload}, scope)

    def line(amount, ref, identity, detail, **extra):
        return {
            "Amount": amount, "DetailType": detail,
            detail: {ref: {"value": identity}, **extra},
        }

    def sale(amount, item):
        return line(amount, "ItemRef", item, "SalesItemLineDetail")

    def purchase(amount, account):
        return line(amount, "AccountRef", account, "AccountBasedExpenseLineDetail")

    def journal(amount, account, posting):
        return line(amount, "AccountRef", account, "JournalEntryLineDetail", PostingType=posting)

    today = timezone.now().date().isoformat()
    records = [
        record("account", "income", AccountType="Income"),
        record("account", "other_income", AccountType="Other Income"),
        record("account", "expense", AccountType="Expense"),
        record("account", "cogs", AccountType="Cost of Goods Sold"),
        record("account", "other_expense", AccountType="Other Expense"),
        record("account", "cash", AccountType="Bank"),
        record("item", "service", IncomeAccountRef={"value": "income"}),
        record("item", "orphan", IncomeAccountRef={"value": "absent"}),
        record("invoice", "inv", DueDate=today, Balance=invoice_amount, Line=[
            sale(invoice_amount, "service"), sale(900, "missing"), sale(800, "orphan"),
            {"Amount": 100, "DetailType": "SubTotalLineDetail"},
        ]),
        record("salesreceipt", "sales", Line=[sale(50, "service")]),
        record("creditmemo", "credit", Line=[sale(15, "service")]),
        record("refundreceipt", "refund", Line=[sale(5, "service")]),
        record("bill", "bill", DueDate=today, Balance=40, Line=[purchase(40, "expense")]),
        record("purchase", "buy", Line=[purchase(25, "cogs"), purchase(700, "absent")]),
        record("vendorcredit", "vendor", Line=[purchase(8, "expense")]),
        record("journalentry", "journal", Line=[
            journal(12, "other_income", "Credit"), journal(3, "income", "Debit"),
            journal(7, "other_expense", "Debit"), journal(2, "expense", "Credit"),
            journal(500, "cash", "Debit"), journal(600, "income", "Unknown"),
        ]),
        record("payment", "paid", Line=[{"Amount": 100, "LinkedTxn": [{"TxnId": "inv"}]}]),
        record("billpayment", "settled", Line=[{"Amount": 40, "LinkedTxn": [{"TxnId": "bill"}]}]),
    ]
    for row in records:
        row.payload["CurrencyRef"] = {"value": "USD"}
    expected = {
        "invoice:inv:0": invoice_amount, "invoice:inv:1": None, "invoice:inv:2": None, "invoice:inv:3": None,
        "salesreceipt:sales:0": 50, "creditmemo:credit:0": -15, "refundreceipt:refund:0": -5,
        "bill:bill:0": -40, "purchase:buy:0": -25, "purchase:buy:1": None,
        "vendorcredit:vendor:0": 8, "journalentry:journal:0": 12, "journalentry:journal:1": -3,
        "journalentry:journal:2": -7, "journalentry:journal:3": 2,
        "journalentry:journal:4": None, "journalentry:journal:5": None,
    }
    net = (invoice_amount + 50 - 15 - 5 + 12 - 3) - (40 + 25 - 8 + 7 - 2)
    return records, expected, net


class AssistedReadingOrderTests(SimpleTestCase):
    def test_an_assisted_chart_may_follow_the_requested_tables(self):
        components = {item["name"]: item for item in descriptors.load()["components"]}
        trailing = lang.parse(
            'root = Stack([table, chart])\n'
            'table = DataTable("Records", "rows", ["name"])\n'
            'chart = PieChart("By type", "rows", "name", "count")\n'
        )
        crowded = violations(trailing, components, "Stack")
        self.assertTrue(any("fixed-reading-order" in problem for problem in crowded), crowded)
        self.assertFalse(any("fixed-reading-order" in problem for problem in violations(
            trailing, components, "Stack", allow_trailing_evidence=True,
        )))
        headline_after = lang.parse(
            'root = Stack([table, total])\n'
            'table = DataTable("Records", "rows", ["name"])\n'
            'total = StatTile("Total", "rows", "count")\n'
        )
        still = violations(headline_after, components, "Stack", allow_trailing_evidence=True)
        self.assertTrue(any("fixed-reading-order" in problem and "StatTile" in problem for problem in still), still)

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_both_provider_prompts_follow_the_assisted_order(self):
        """The messages sent to the provider, for one integration and for several. The reply is a refusal, so it cannot hide the instruction."""
        schema = Schema(entities=(Entity("item", "An item.", (Field("name", "string", "Its name"),)),))

        def unread(entity, scope):
            raise AssertionError("the prompt check must not read staged rows")

        plaid = Integration(key="plaid", display_name="Plaid", domain="finance", description="Accounts.", schema=schema, read=unread)
        github = Integration(key="github", display_name="GitHub", domain="devops", description="Repositories.", schema=schema, read=unread)
        by_key = {"plaid": plaid, "github": github}
        scope = Scope(role="owner", read_domains=frozenset({"devops", "finance", "prism", "canopy"}))
        sent = []

        def selected(key, scope):
            keys = [key] if isinstance(key, str) else list(key)
            return [by_key[item] for item in keys]

        def complete(messages, **kwargs):
            sent.append(messages[0]["content"])
            return Completion('{"cannot_answer": "stop"}', "test/model", 0, 0, 0, None)

        cases = (
            ("plaid", True),
            (["plaid", "github"], True),
            ("plaid", False),
            (["plaid", "github"], False),
        )
        with patch("apps.moab.integrations.generation._selected", side_effect=selected), patch(
            "apps.moab.integrations.generation.services.catalog", return_value=[],
        ), patch("apps.moab.integrations.generation.composer.complete", side_effect=complete):
            for key, assisted_ask in cases:
                sent.clear()
                directive = assisted("Show data", "Add a chart.") if assisted_ask else LITERAL_POLICY
                _generate("Show data", key, scope, directive=directive, assisted=assisted_ask)
                self.assertEqual(len(sent), 1, key)
                text = sent[0]
                with self.subTest(sources=key, assisted=assisted_ask):
                    _assert_provider_reading_order(self, text, assisted_ask=assisted_ask)
                    if isinstance(key, str):
                        self.assertIn("SCHEMA of Plaid", text)
                        self.assertNotIn("SELECTED INTEGRATIONS", text)
                    else:
                        self.assertIn("SELECTED INTEGRATIONS", text)
                        self.assertIn("GitHub (key: github)", text)
                        self.assertIn("Plaid (key: plaid)", text)


@override_settings(ALLOWED_HOSTS=[HOST], COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
class AskReadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())

    def setUp(self):
        self.client.force_login(self.owner)

    def _patched(self):
        return (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        )

    def _read(self, key, entity):
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            scope = document_views.scope_for(self.owner)
            return integrations.get(key).read(entity, scope)

    def _ask(self, question, key, reply, *, complete=None):
        with self._patched()[0], self._patched()[1], self._patched()[2], patch.object(
            websites, "connections", {"moab_ro": connection},
        ), patch(
            "apps.moab.composer_client.complete", side_effect=complete,
            return_value=Completion(json.dumps(reply), "test/model", 0, 0, 0, None),
        ):
            return self.client.post(
                "/monitor/analytics/ask/query",
                {"question": question, "integration": key, "interaction": "board-158"},
                content_type="application/json", HTTP_HOST=HOST,
            )

    def test_github_repository_rows_come_back_when_the_account_is_in_scope(self):
        _stage("github", [Record("repository", "stemcell-agora", {
            "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"}, "updated_at": timezone.now().isoformat(),
        }, scope={"account": "junglestem"})])
        result = self._read("github", "repository")
        self.assertEqual(result.rows, [{
            "source_record": "stemcell-agora", "name": "stemcell-agora",
            "full_name": "junglestem/stemcell-agora", "description": "Agora",
            "default_branch": "main", "private": False,
        }])
        self.assertEqual(result.source["outcome"], "matched")
        self.assertEqual(result.source["ref"], "github.repository")

    def test_unifi_and_proxmox_rows_come_back(self):
        _stage("unifi_home", [Record("device", "hall", {
            "id": "ap", "name": "Hall", "model": "U6", "state": "ONLINE",
        }, scope={"site": "default"})], {"site": ["default"]})
        _stage("proxmox", [Record("cluster_status", "0:pve", {"name": "pve", "type": "node", "online": 1})])
        unifi = self._read("unifi_home", "device")
        proxmox = self._read("proxmox", "cluster_member")
        self.assertEqual(unifi.rows[0]["state"], "online")
        self.assertEqual(unifi.source["outcome"], "matched")
        self.assertEqual(proxmox.rows[0]["name"], "pve")
        self.assertEqual(proxmox.source["outcome"], "matched")

    def test_owner_reads_unassigned_unifi_clients_devices_and_github(self):
        """#280 left every integration unassigned. The owner's fact read still returns those rows."""
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration
                SET department_tenant_id = NULL, department_code = NULL
                WHERE integration_key IN ('unifi_home', 'github')
            """)
            cursor.execute("""
                SELECT integration_key, department_code FROM collector_integration
                WHERE integration_key IN ('unifi_home', 'github') ORDER BY integration_key
            """)
            self.assertEqual(cursor.fetchall(), [("github", None), ("unifi_home", None)])
        site = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
        _stage("unifi_home", [
            Record("client", f"{site}:phone", {"id": "phone", "name": "Phone", "type": "WIRELESS"}, scope={"site": site}),
            Record("device", f"{site}:ap", {"id": "ap", "name": "Hall", "model": "U6", "state": "ONLINE"}, scope={"site": site}),
        ], {"site": ["default"]})
        _stage("github", [Record("repository", "stemcell-agora", {
            "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"}, "updated_at": timezone.now().isoformat(),
        }, scope={"account": "junglestem"})])
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT dataset FROM facts_endpoint
                WHERE integration_key = 'unifi_home' AND dataset IN ('client', 'device')
                ORDER BY dataset
            """)
            self.assertEqual([row[0] for row in cursor.fetchall()], ["client", "device"])
        client = self._read("unifi_home", "client")
        device = self._read("unifi_home", "device")
        repository = self._read("github", "repository")
        self.assertEqual(client.source["outcome"], "matched")
        self.assertEqual(client.rows[0]["name"], "Phone")
        self.assertEqual(device.source["outcome"], "matched")
        self.assertEqual(device.rows[0]["name"], "Hall")
        self.assertEqual(device.rows[0]["state"], "online")
        self.assertEqual(repository.source["outcome"], "matched")
        self.assertEqual(repository.rows[0]["name"], "stemcell-agora")
        reader = member(
            self.world.olive, self.world.acme, "ops-reader@acme.example",
            (self.world.acme_root, "department.operations.view"),
        )
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            hidden = integrations.get("unifi_home").read("client", document_views.scope_for(reader))
        self.assertEqual(hidden.rows, [])

    def test_quickbooks_aging_uses_staged_due_date_and_positive_balance(self):
        now = timezone.now()
        cases = [
            (-1, 25, "Current"), (0, 25, "Current"),
            (1, 25, "1–30"), (30, 25, "1–30"),
            (31, 25, "31–60"), (60, 25, "31–60"),
            (61, 25, "61–90"), (90, 25, "61–90"),
            (91, 25, "91+"), (91, 0, None), (91, None, None),
            (None, 25, None),
        ]
        key = "quickbooks_demo"
        for entity in ("invoice", "bill"):
            records = []
            for index, (days, balance, _) in enumerate(cases):
                due_date = (now.date() - timedelta(days=days)).isoformat() if days is not None else None
                records.append(Record(entity, f"{entity}:{index:02}", {
                    "Id": str(index), "TxnDate": now.date().isoformat(), "DueDate": due_date, "Balance": balance, "TotalAmt": 50,
                }, scope={"account": "demo"}))
            _stage(key, records, {"account": ["demo"]})
            with self.subTest(entity=entity), patch.object(staged, "utcnow", return_value=now):
                rows = self._read(key, entity).rows
                self.assertEqual([row["aging_bucket"] for row in rows], [case[2] for case in cases])
                self.assertEqual(
                    [(row["due_date"], row["balance"], row["total"]) for row in rows],
                    [(record.payload["DueDate"], record.payload["Balance"], 50) for record in records],
                )
                with self._patched()[0], self._patched()[1], self._patched()[2]:
                    scope = document_views.scope_for(self.owner)
                    query = SimpleNamespace(entity=entity, select=["aging_bucket"], where=[], order_by=[], limit=1)
                    page = integrations.get(key).read_query(query, scope)
                self.assertEqual(page.rows, [{"aging_bucket": "Current"}])

    def test_quickbooks_recurring_transactions_project_wrapper_children(self):
        """id and updated come from the wrapped child, not from sibling wrapper fields."""
        entity = "recurringtransaction"
        now = timezone.now()
        invoice_updated = now.isoformat()
        bill_updated = (now - timedelta(days=1)).isoformat()
        wrapper_clock = (now - timedelta(days=3)).isoformat()
        expected = {
            "Invoice:9": ("9", invoice_updated),
            "Bill:20": ("20", bill_updated),
        }
        # The Invoice shape matches the staged wrapper: scalar siblings and a
        # MetaData object that has no Id. That MetaData carries a different
        # LastUpdatedTime so a top-level read cannot satisfy ``updated``.
        payloads = {
            "Invoice:9": {
                "domain": "QBO",
                "sparse": False,
                "MetaData": {"CreateTime": wrapper_clock, "LastUpdatedTime": wrapper_clock},
                "Invoice": {
                    "Id": "9",
                    "DocNumber": "1002",
                    "MetaData": {"LastUpdatedTime": invoice_updated},
                },
            },
            "Bill:20": {
                "Bill": {
                    "Id": "20",
                    "SyncToken": "0",
                    "VendorRef": {"value": "56", "name": "Books by Bessie"},
                    "MetaData": {"LastUpdatedTime": bill_updated},
                },
            },
        }
        for key, account in (("quickbooks", "live"), ("quickbooks_demo", "demo")):
            with self.subTest(integration=key):
                records = [
                    Record(entity, source, payloads[source], scope={"account": account})
                    for source in expected
                ]
                _stage(key, records, {"account": [account]})
                self.assertEqual(
                    {row["source_record"]: (row["id"], row["updated"])
                     for row in self._read(key, entity).rows},
                    expected,
                )
                with self._patched()[0], self._patched()[1], self._patched()[2]:
                    scope = document_views.scope_for(self.owner)
                    query = SimpleNamespace(
                        entity=entity, select=["id", "updated"], where=[], order_by=[], limit=2,
                    )
                    page = integrations.get(key).read_query(query, scope)
                self.assertCountEqual(page.rows, [
                    {"id": identity, "updated": updated} for identity, updated in expected.values()
                ])

    def test_quickbooks_profit_line_catalog_binds_lookups_and_documents(self):
        """Both twins share one catalog entry; the read path consumes its documents and chains."""
        demo = staged.DERIVED_PROJECTIONS["quickbooks_demo"]["profit_line"]
        production = staged.DERIVED_PROJECTIONS["quickbooks"]["profit_line"]
        self.assertIs(demo, production)
        self.assertIs(demo, staged._QBO_PROFIT_LINE)
        self.assertEqual(
            staged.CATALOG_SURFACES["quickbooks"]["profit_line"],
            ("profit_line", demo.fields),
        )
        self.assertEqual(
            staged.CATALOG_SURFACES["quickbooks_demo"]["profit_line"],
            ("profit_line", demo.fields),
        )
        self.assertEqual(set(demo.documents), {
            "invoice", "salesreceipt", "creditmemo", "refundreceipt",
            "bill", "purchase", "vendorcredit", "journalentry",
        })
        account = staged.Lookup("account_id", "account", "AccountType", "Id")
        sales = (
            ("account_id", staged.Lookup("item_id", "item", "IncomeAccountRef.value", "Id")),
            ("account_type", account),
        )
        direct = (("account_type", account),)
        for dataset in ("invoice", "salesreceipt"):
            self.assertEqual(demo.documents[dataset], (sales, 1))
        for dataset in ("creditmemo", "refundreceipt"):
            self.assertEqual(demo.documents[dataset], (sales, -1))
        for dataset in ("bill", "purchase", "journalentry"):
            self.assertEqual(demo.documents[dataset], (direct, 1))
        self.assertEqual(demo.documents["vendorcredit"], (direct, -1))
        # Parallel module constants must not remain as a second source of truth.
        self.assertFalse(hasattr(staged, "_QBO_PROFIT_DOCUMENTS"))

        # The projector walks the catalog entry's document set for each twin.
        slim = replace(demo, documents={
            "invoice": demo.documents["invoice"],
        })
        for key, account in (("quickbooks", "live"), ("quickbooks_demo", "demo")):
            records, _expected, _net = _qbo_profit_fixture(account=account)
            _stage(key, records, {"account": [account]})
            with patch.dict(staged.DERIVED_PROJECTIONS[key], {"profit_line": slim}):
                rows = self._read(key, "profit_line").rows
            self.assertEqual({row["source_record"] for row in rows}, {
                "invoice:inv:0", "invoice:inv:1", "invoice:inv:2", "invoice:inv:3",
            }, key)
            self.assertEqual(
                {row["source_record"]: row["signed_amount"] for row in rows},
                {"invoice:inv:0": 100, "invoice:inv:1": None, "invoice:inv:2": None, "invoice:inv:3": None},
                key,
            )

    def test_quickbooks_profit_line_purchase_descriptions(self):
        scope = {"account": "demo"}
        _stage("quickbooks_demo", [
            _qbo_record("purchase", "purchase:with-memo", {
                "PrivateNote": "Header memo",
                "Line": [
                    {"Amount": 10, "Description": "Office supplies"},
                    {"Amount": 20, "Description": "Shipping"},
                    {"Amount": 30, "Description": ""},
                ],
            }, scope),
            _qbo_record("purchase", "purchase:without-memo", {
                "Line": [{"Amount": 40}],
            }, scope),
        ], {"account": ["demo"]})
        rows = self._read("quickbooks_demo", "profit_line").rows
        self.assertEqual({row["amount"]: row["description"] for row in rows}, {
            10: "Office supplies",
            20: "Shipping",
            30: "Header memo",
            40: "",
        })

    def test_quickbooks_profit_lines_tie_out_to_staged_documents(self):
        """Each twin's signed-profit read is asserted under its own key."""
        books = {
            "quickbooks_demo": ("demo", 100, 77),
            "quickbooks": ("live", 110, 87),
        }
        staged_books = {}
        for key, (account, invoice_amount, net) in books.items():
            records, expected, computed = _qbo_profit_fixture(account=account, invoice_amount=invoice_amount)
            self.assertEqual(computed, net)
            _stage(key, records, {"account": [account]})
            staged_books[key] = (expected, net, {row.dataset for row in records})
        # A same-ID item on the other twin must not satisfy a reference.
        _stage("quickbooks", [
            _qbo_record("item", "item:foreign", {
                "Id": "foreign", "IncomeAccountRef": {"value": "income"}, "CurrencyRef": {"value": "USD"},
            }, {"account": "live"}),
        ])
        _stage("quickbooks_demo", [
            _qbo_record("salesreceipt", "salesreceipt:cross", {
                "CurrencyRef": {"value": "USD"},
                "Line": [{
                    "Amount": 999, "DetailType": "SalesItemLineDetail",
                    "SalesItemLineDetail": {"ItemRef": {"value": "foreign"}},
                }],
            }, {"account": "demo"}),
        ])
        _stage("quickbooks_demo", [
            _qbo_record("item", "item:foreign-demo", {
                "Id": "foreign-demo", "IncomeAccountRef": {"value": "income"}, "CurrencyRef": {"value": "USD"},
            }, {"account": "demo"}),
        ])
        _stage("quickbooks", [
            _qbo_record("salesreceipt", "salesreceipt:cross", {
                "CurrencyRef": {"value": "USD"},
                "Line": [{
                    "Amount": 888, "DetailType": "SalesItemLineDetail",
                    "SalesItemLineDetail": {"ItemRef": {"value": "foreign-demo"}},
                }],
            }, {"account": "live"}),
        ])

        results = {}
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            viewer = document_views.scope_for(self.owner)
            for key, (expected, net, datasets) in staged_books.items():
                before = {dataset: deepcopy(staged._stored(key, dataset, viewer)) for dataset in datasets}
                rows = self._read(key, "profit_line").rows
                self.assertEqual(before, {dataset: staged._stored(key, dataset, viewer) for dataset in before})
                signed = {row["source_record"]: row["signed_amount"] for row in rows}
                results[key] = signed
                self.assertEqual(signed["salesreceipt:cross:0"], None, key)
                for source, amount in expected.items():
                    self.assertEqual(signed[source], amount, f"{key} {source}")
                self.assertEqual(sum(amount or 0 for amount in signed.values()), net, key)
                self.assertEqual(self._read(key, "invoice").rows[0]["aging_bucket"], "Current", key)
                self.assertEqual(self._read(key, "bill").rows[0]["aging_bucket"], "Current", key)
        self.assertEqual(results["quickbooks_demo"]["invoice:inv:0"], 100)
        self.assertEqual(results["quickbooks"]["invoice:inv:0"], 110)
        self.assertNotEqual(
            results["quickbooks"]["invoice:inv:0"],
            results["quickbooks_demo"]["invoice:inv:0"],
        )

        _stage("quickbooks_demo", [
            _qbo_record("account", "account:income", {
                "Id": "income", "AccountType": "Bank", "CurrencyRef": {"value": "USD"},
            }, {"account": "demo"}),
        ])
        demo = {row["source_record"]: row for row in self._read("quickbooks_demo", "profit_line").rows}
        production = {row["source_record"]: row for row in self._read("quickbooks", "profit_line").rows}
        self.assertEqual(demo["invoice:inv:0"]["account_type"], "Bank")
        self.assertIsNone(demo["invoice:inv:0"]["signed_amount"])
        self.assertEqual(production["invoice:inv:0"]["signed_amount"], 110)
        self.assertEqual(production["invoice:inv:0"]["account_type"], "Income")

        _stage("quickbooks", [
            _qbo_record("account", "account:income", {
                "Id": "income", "AccountType": "Bank", "CurrencyRef": {"value": "USD"},
            }, {"account": "live"}),
        ])
        demo = {row["source_record"]: row for row in self._read("quickbooks_demo", "profit_line").rows}
        production = {row["source_record"]: row for row in self._read("quickbooks", "profit_line").rows}
        self.assertIsNone(demo["invoice:inv:0"]["signed_amount"])
        self.assertEqual(production["invoice:inv:0"]["account_type"], "Bank")
        self.assertIsNone(production["invoice:inv:0"]["signed_amount"])

    def test_quickbooks_net_profit_board_sums_each_twin(self):
        """A standalone Net profit question sums each twin beyond the 200-row query cap."""
        question = "What is net profit?"
        books = {
            "quickbooks_demo": ("demo", 100, 77),
            "quickbooks": ("live", 110, 87),
        }
        for key, (account, invoice_amount, net) in books.items():
            records, _expected, computed = _qbo_profit_fixture(account=account, invoice_amount=invoice_amount)
            self.assertEqual(computed, net)
            sale = next(record for record in records if record.dataset == "salesreceipt")
            line = sale.payload["Line"][0]
            sale.payload["Line"].extend({**line, "Amount": 2} for _ in range(717))
            sale.payload["Line"].append({**line, "Amount": 399.81})
            _stage(key, records, {"account": [account]})
        def forbidden(*args, **kwargs):
            self.fail("A standalone net profit question should not call the composer")

        for key, (_account, _invoice_amount, net) in books.items():
            answer = self._ask(question, key, {}, complete=forbidden).json()
            self.assertEqual(answer["outcome"], "matched", answer)
            self.assertIn('Kpi("Net profit", "profit", "sum", "signed_amount")', answer["lang"])
            self.assertEqual(answer["lang"].count("Kpi("), 1)
            queries = answer["interpretation"]["queries"]
            self.assertEqual(len(queries), 1, key)
            self.assertEqual(queries[0]["entity"], "profit_line")
            self.assertEqual(queries[0]["limit"], 200)
            self.assertIn("signed_amount", queries[0]["select"])
            data = answer["datasets"]["profit"]
            self.assertEqual(len(data["rows"]), 200)
            self.assertEqual(data["total"], 729)
            signed = [Decimal(str(row["signed_amount"])) for row in self._read(key, "profit_line").rows
                      if row["signed_amount"] is not None]
            self.assertEqual(len(signed), 729)
            self.assertEqual(sum(signed), net + Decimal("1833.81"))
            self.assertEqual(int(data["figures"]["sum|signed_amount"][0]["scaled"]), sum(signed) * 10**6)

        template = json.loads((ROOT / "apps/moab/qbo-01-template.json").read_text())["spec"]
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            scope = document_views.scope_for(self.owner)
            result = integrations.reopen(template["keys"], template["queries"], template["lang"], template["summary"], scope)
        self.assertTrue(result.ok, result.refusal)
        self.assertEqual(result.datasets["profit"]["total"], 729)
        self.assertEqual(result.datasets["profit"]["figures"], data["figures"])
        self.assertEqual(result.datasets["profit"]["figures"]["sum|signed_amount"][0]["value"], "1,920.81")

    def test_staged_analytics_totals_include_all_matching_rows(self):
        today = timezone.now().strftime("%Y%m%d")
        _stage("analytics", [
            Record("daily_traffic", str(i), {
                "dimensions": {"date": today}, "metrics": {"sessions": str(i)},
            }, scope={"account": "123"})
            for i in range(1, 251)
        ], {"account": ["123"]})
        reply = {
            "queries": [{"id": "traffic", "entity": "daily_traffic", "select": ["date", "sessions"], "limit": 200}],
            "lang": (
                'root = Stack([title, total, count, chart])\n'
                'title = SectionTitle("Traffic")\n'
                'total = StatTile("Sessions", "traffic", "sum", "sessions")\n'
                'count = StatTile("Days", "traffic", "count")\n'
                'chart = BarChart("Sessions by date", "traffic", "date", "sum", "sessions")\n'
            ),
        }
        expected = sum(row["sessions"] for row in self._read("analytics", "daily_traffic").rows)
        self.assertEqual(expected, sum(range(1, 251)))
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            scope = document_views.scope_for(self.owner)
            first = integrations.reopen("analytics", reply["queries"], reply["lang"], "", scope)
            second = integrations.reopen("analytics", reply["queries"], reply["lang"], "", scope)
            rows_only = _execute([Query("traffic", "daily_traffic", ("sessions",), limit=MAX_LIMIT)],
                                 integrations.get("analytics"), scope)["traffic"]
        self.assertTrue(first.ok, first.refusal)
        self.assertEqual(len(rows_only["rows"]), MAX_LIMIT)
        self.assertEqual(rows_only["total"], 250)
        self.assertTrue(rows_only["truncated"])
        dataset = first.datasets["traffic"]
        self.assertEqual(len(dataset["rows"]), 200)
        self.assertTrue(dataset["truncated"])
        self.assertEqual(dataset["figures"]["sum|sessions"][0]["value"], f"{expected:,}")
        self.assertEqual(dataset["figures"]["count|"][0]["rows"], 250)
        groups = dataset["groups"]["group|date|sum:sessions"]
        self.assertEqual([part["_values"] for part in groups], [[str(expected * 10**6)]])
        self.assertEqual(dataset["figures"], second.datasets["traffic"]["figures"])

    def test_plaid_transaction_dates_validate_and_filter_staged_rows(self):
        dashboard = (
            'root = Dashboard([bar, section])\n'
            'bar = FilterBar([dates])\n'
            'dates = DateRangeFilter("transactions", "date")\n'
            'section = Section("Checking transactions", [row])\n'
            'row = Row([card])\n'
            'card = Card("Transactions by date", [trend], "full")\n'
            'trend = TimeSeries("transactions", "date", [total])\n'
            'total = Series("Total", "sum", "amount")'
        )
        december = [
            {"field": "date", "op": "gte", "value": "2026-12-01"},
            {"field": "date", "op": "lte", "value": "2026-12-31"},
        ]
        for key, count, december_count in (("plaid", 128, 55), ("plaid_demo", 128, 31)):
            days = (["2026-12-01", "2026-12-31"] * december_count)[:december_count]
            days += (["2026-11-30", "2027-01-01"] * count)[:count - december_count]
            _stage(key, [
                Record("transaction", f"tx-{i}", {
                    "transaction_id": f"tx-{i}", "account_id": "checking",
                    "date": day, "amount": 4.50, "iso_currency_code": "USD",
                }, scope={"account": key})
                for i, day in enumerate(days)
            ], {"account": [key]})
            with self._patched()[0], self._patched()[1], self._patched()[2]:
                scope = document_views.scope_for(self.owner)
                integration = integrations.get(key)
                self.assertEqual(integration.schema.entity("transaction").field("date").type, "date")
                for bounds, expected in (([], count), (december, december_count)):
                    with self.subTest(key=key, bounds=bounds):
                        queries, _, problems = _check({
                            "lang": dashboard,
                            "queries": [{
                                "id": "transactions", "entity": "transaction",
                                "select": ["date", "amount"], "limit": 200, "where": bounds,
                            }],
                        }, integration, scope)
                        self.assertEqual(problems, [])
                        rows = _execute(queries, integration, scope)["transactions"]["rows"]
                        self.assertEqual(len(rows), expected)
                        if bounds:
                            self.assertEqual({row["date"] for row in rows}, {"2026-12-01", "2026-12-31"})

    def test_plaid_net_cash_position_uses_one_full_population_total(self):
        def forbidden(*args, **kwargs):
            self.fail("A standalone net cash position question should not call the composer")

        for key, investment in (("plaid", 300), ("plaid_demo", 150)):
            with self.subTest(integration=key):
                balances = [("depository", 10)] * (MAX_LIMIT + 1) + [
                    ("investment", investment), ("credit", 100), ("loan", 200),
                    ("credit", -5), ("other", 900), ("depository", None),
                ]
                _stage(key, [
                    Record("balance", f"acct-{index}", {
                        "account_id": f"acct-{index}",
                        "type": kind,
                        "balances": {"current": value, "iso_currency_code": "USD"},
                    }, scope={"account": key})
                    for index, (kind, value) in enumerate(balances)
                ], {"account": [key]})
                answer = self._ask("show net cash position", key, {}, complete=forbidden).json()
                self.assertEqual(answer["outcome"], "matched", answer)
                self.assertEqual(answer["lang"].count("Kpi("), 1)
                self.assertIn('Kpi("Net cash position", "position", "sum", "signed_balance")', answer["lang"])
                data = answer["datasets"]["position"]
                self.assertEqual(data["total"], MAX_LIMIT + 5)
                self.assertEqual(len(data["rows"]), MAX_LIMIT)
                self.assertEqual(
                    int(data["figures"]["sum|signed_balance"][0]["scaled"]),
                    ((MAX_LIMIT + 1) * 10 + investment - 100 - 200 + 5) * 10**6,
                )

    def test_plaid_show_data_keeps_rows_one_chart_and_distinct_additions(self):
        """Assisted Show data paints Items, Accounts, and Transactions once, then distinct views.

        A second ask of the same question replays that compiled structure and does not
        call the model. Literal mode stays the full board, without the divider or the added chart.
        """
        _stage("plaid", [
            Record("item", "item-1", {"item_id": "item-1", "institution_id": "ins_1"}, scope={"account": "item-1"}),
            Record("account", "account-1", {
                "account_id": "account-1", "name": "Checking", "type": "depository",
                "balances": {"iso_currency_code": "USD"},
            }, scope={"account": "item-1"}),
            Record("transaction", "tx-1", {
                "transaction_id": "tx-1", "account_id": "account-1", "name": "Coffee",
                "date": "2026-12-01", "amount": 4.5, "pending": False, "iso_currency_code": "USD",
            }, scope={"account": "item-1"}),
        ], {"account": ["item-1"]})
        policy = "Add an account-type filter and keep the records."
        response = self.client.post(
            "/monitor/analytics/smart-board-policy", {"text": policy, "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        queries = [
            {"id": "items", "entity": "item", "select": ["item_id", "institution_id"]},
            {"id": "accounts", "entity": "account", "select": ["name", "type"]},
            {"id": "transactions", "entity": "transaction", "select": ["name", "date"]},
        ]
        literal = {
            "interpretation": "Plaid items, accounts, and transactions.",
            "queries": queries,
            "lang": (
                'root = Stack([title, items, accounts, txns])\n'
                'title = SectionTitle("Show data")\n'
                'items = DataTable("Items", "items", ["item_id", "institution_id"])\n'
                'accounts = DataTable("Accounts", "accounts", ["name", "type"])\n'
                'txns = DataTable("Transactions", "transactions", ["name", "date"])'
            ),
        }
        assisted = {
            "interpretation": "Plaid items, accounts, and transactions, with one type chart and a filter.",
            "queries": queries,
            "lang": (
                'root = Stack([title, items, accounts, txns, chart, picker])\n'
                'title = SectionTitle("Show data")\n'
                'items = DataTable("Items", "items", ["item_id", "institution_id"])\n'
                'accounts = DataTable("Accounts", "accounts", ["name", "type"])\n'
                'txns = DataTable("Transactions", "transactions", ["name", "date"])\n'
                'chart = PieChart("Accounts by type", "accounts", "type", "count")\n'
                'picker = TableFilter("Account type", "accounts", "type")'
            ),
        }
        expected = {
            "items": [{"item_id": "item-1", "institution_id": "ins_1"}],
            "accounts": [{"name": "Checking", "type": "depository"}],
            "transactions": [{"name": "Coffee", "date": "2026-12-01"}],
        }

        def rows(answer):
            return {key: dataset["rows"] for key, dataset in answer["datasets"].items()}

        def ask(question, enabled, *, expect_calls=1):
            calls = []

            def complete(messages, **kwargs):
                system, user = messages
                text = system["content"]
                calls.append(text)
                self.assertEqual(user["content"], question)
                if enabled:
                    self.assertLess(text.index(question), text.index(ASSIST_DIVIDER))
                    self.assertLess(text.index(ASSIST_DIVIDER), text.index(policy))
                    _assert_provider_reading_order(self, text, assisted_ask=True)
                    reply = assisted
                else:
                    self.assertIn("Follow the user's query literally", text)
                    self.assertNotIn(ASSIST_DIVIDER, text)
                    self.assertNotIn(policy, text)
                    _assert_provider_reading_order(self, text, assisted_ask=False)
                    reply = literal
                return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

            answer = self._ask(question, "plaid", literal, complete=complete).json()
            self.assertEqual(len(calls), expect_calls)
            self.assertEqual(answer["outcome"], "matched", answer)
            return answer

        for enabled in (False, True):
            # Exercise fresh generation in both modes with the same question.
            QueryPlan.objects.filter(owner_sub=str(self.owner.pk)).delete()
            with self.subTest(smart_board=enabled):
                preference = self.client.post(
                    "/settings/moab/preferences", {"values": {"smart_board": enabled}},
                    content_type="application/json", HTTP_HOST=HOST,
                )
                self.assertEqual(preference.status_code, 200)
                first = ask("Show data", enabled)
                second = ask("Show data", enabled, expect_calls=0)
                self.assertEqual(rows(first), expected)
                self.assertEqual(first["lang"], second["lang"])
                self.assertEqual(rows(first), rows(second))
                required = [
                    ("SectionTitle", "Show data"),
                    ("DataTable", "Items"),
                    ("DataTable", "Accounts"),
                    ("DataTable", "Transactions"),
                ]
                additions = [
                    ("PieChart", "Accounts by type"),
                    ("TableFilter", "Account type"),
                ]
                views = _stack_views(first["lang"])
                if enabled:
                    self.assertEqual(views, [*required, *additions])
                    self.assertEqual(sum(kind == "PieChart" for kind, _label in views), 1)
                    self.assertEqual([kind for kind, _label in views].count("DataTable"), len(required) - 1)
                else:
                    self.assertEqual(views, required)
                    self.assertNotIn("PieChart", first["lang"])
                    self.assertNotIn("TableFilter", first["lang"])

    def test_every_collector_integration_has_an_analytics_schema(self):
        for key in REGISTRY:
            with self.subTest(key=key):
                self.assertTrue(integrations.get(key).schema.entities)

    def test_every_unifi_dataset_is_bound_in_the_composer_schema(self):
        classic = {
            path.removeprefix("/api/s/{site}/").removeprefix("/api/").replace("/", "_")
            for path in unifi_home.CLASSIC_SURFACE + unifi_home.CLASSIC_READS
        }
        expected = classic | {"site", "device", "client", "device_detail", "device_statistics"}
        held = {dataset for key, dataset in EXCLUSIONS if key == "unifi_home"}
        self.assertEqual(held, set())
        surface = staged.SURFACES["unifi_home"]
        entities = integrations.get("unifi_home").schema.describe()["entities"]
        shown = {surface[entity["name"]][0] for entity in entities}
        self.assertEqual(shown, expected)
        self.assertIn("stat_dpi", shown)
        self.assertIn("stat_sitedpi", shown)

    def test_legacy_bare_get_facts_do_not_fill_the_composer_after_an_empty_typed_poll(self):
        """A current {} or {o, oid, site} fact survives an empty typed poll and must not take a page slot.

        The empty observation is ``_empty.<dataset>``. It does not replace the
        bare-GET row, and the poller does not retire it. The composer still
        counts only rows that carry a typed scalar.
        """
        site = {"site": "default"}
        _stage("unifi_home", [
            Record("stat_dpi", "default:0", {}, scope=site, snapshot=True),
            Record("stat_dpi", "default:a", {
                "cat": 4, "app": 7, "tx_bytes": 10, "rx_bytes": 20,
            }, scope=site, snapshot=True),
            Record("stat_dpi", "default:b", {
                "cat": 9, "app": 8, "tx_bytes": 11, "rx_bytes": 21,
            }, scope=site, snapshot=True),
            Record("stat_sitedpi", "default:0", {}, scope=site, snapshot=True),
            Record("stat_report_hourly.ap", "default:0", {
                "o": "ap", "oid": "old", "site": "default",
            }, scope=site, snapshot=True),
            Record("stat_report_hourly.ap", "default:real", {
                "o": "ap", "oid": "obj-1", "site": "default",
                "time": 1735689600000, "bytes": 9000, "tx_bytes": 3000, "rx_bytes": 6000,
            }, scope=site, snapshot=True),
        ])

        def handler(method, url, kwargs):
            if url.endswith("/api/login"):
                return 200, {"meta": {"rc": "ok"}}, {"cookies": {"unifises": "session-secret"}}
            if url.endswith("/logout"):
                return 200, {}, None
            if url.endswith("/api/self/sites"):
                return 200, {"meta": {"rc": "ok"}, "data": [{"name": "default", "desc": "Home"}]}, None
            if url.endswith("/stat/dpi") or url.endswith("/stat/sitedpi"):
                self.assertEqual(method, "POST")
                self.assertEqual(kwargs["json"], {"type": "by_app"})
                return 200, {"meta": {"rc": "ok"}, "data": {}}, None
            return 200, {"meta": {"rc": "ok"}, "data": []}, None

        outcome, _calls = run(unifi_home.poll, {
            "UNIFI_HOME_USERNAME": "admin", "UNIFI_HOME_PASSWORD": "pw",
        }, {"UNIFI_HOME_URL": "https://unifi.example.test"}, handler)
        for dataset in ("stat_dpi", "stat_sitedpi", "stat_report_hourly.ap"):
            polled = [record for record in outcome.records if record.dataset == dataset]
            self.assertTrue(polled, dataset)
            self.assertTrue(all(record.empty for record in polled), dataset)
        _stage("unifi_home", outcome.records)

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT endpoint.dataset, current.source_record, fact.payload
                FROM public.facts_record_current AS current
                JOIN public.facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
                JOIN public.facts_fact AS fact ON fact.id = current.fact_id
                WHERE endpoint.integration_key = 'unifi_home'
                  AND endpoint.dataset IN (
                    'stat_dpi', 'stat_sitedpi', '_empty.stat_dpi', '_empty.stat_sitedpi',
                    'stat_report_hourly.ap'
                  )
                ORDER BY endpoint.dataset, current.source_record
            """)
            current = cursor.fetchall()
        by_dataset = {}
        for dataset, source, payload in current:
            if isinstance(payload, str):
                payload = json.loads(payload)
            by_dataset.setdefault(dataset, []).append((source, payload))
        self.assertEqual(
            [source for source, _payload in by_dataset["stat_dpi"]],
            ["default:0", "default:a", "default:b"],
        )
        self.assertEqual(by_dataset["stat_dpi"][0][1], {})
        self.assertEqual(by_dataset["stat_sitedpi"], [("default:0", {})])
        self.assertEqual(by_dataset["stat_report_hourly.ap"][0], (
            "default:0", {"o": "ap", "oid": "old", "site": "default"},
        ))
        self.assertIn("_empty.stat_dpi", by_dataset)
        self.assertIn("_empty.stat_sitedpi", by_dataset)

        queries = [
            Query("dpi", "traffic_category", ("category", "application", "tx_bytes", "rx_bytes"), limit=1),
            Query("site", "site_traffic_category", ("category", "application", "tx_bytes", "rx_bytes"), limit=1),
            Query("ap", "hourly_access_point_report", ("time", "bytes", "tx_bytes", "rx_bytes"), limit=1),
        ]
        with self._patched()[0], self._patched()[1], self._patched()[2]:
            datasets = _execute(queries, integrations.get("unifi_home"), document_views.scope_for(self.owner))
        self.assertEqual(datasets["dpi"]["rows"], [{
            "category": "4", "application": "7", "tx_bytes": 10.0, "rx_bytes": 20.0,
        }])
        self.assertEqual(datasets["dpi"]["total"], 2)
        self.assertTrue(datasets["dpi"]["truncated"])
        self.assertEqual(datasets["dpi"]["source"]["outcome"], "matched")
        self.assertEqual(datasets["site"]["rows"], [])
        self.assertEqual(datasets["site"]["total"], 0)
        self.assertFalse(datasets["site"]["truncated"])
        self.assertEqual(datasets["site"]["source"]["state"], "settled")
        self.assertEqual(datasets["site"]["source"]["outcome"], "zero")
        self.assertEqual(datasets["ap"]["rows"], [{
            "time": 1735689600000, "bytes": 9000.0, "tx_bytes": 3000.0, "rx_bytes": 6000.0,
        }])
        self.assertEqual(datasets["ap"]["total"], 1)
        self.assertFalse(datasets["ap"]["truncated"])
        for part in datasets.values():
            for row in part["rows"]:
                self.assertTrue(any(value is not None for value in row.values()), row)

    def test_unifi_fresh_ask_binds_health_devices_and_alarms_in_both_modes(self):
        records = [
            ("stat_health", {"subsystem": "wlan", "status": "ok", "num_ap": 1}),
            ("device", {"_id": "ap", "name": "Hall", "state": 1}),
            ("list_alarm", {"_id": "alarm", "msg": "Access point restarted", "archived": False}),
        ]
        _stage("unifi_home", [
            Record(dataset, "default:one", data, scope={"site": "default"})
            for dataset, data in records
        ], {"site": ["default"]})
        response = self.client.post(
            "/monitor/analytics/smart-board-policy", {"text": "Prefer a concise overview.", "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        reply = {
            "interpretation": "UniFi site health, devices, and alarms.",
            "queries": [
                {"id": "health", "entity": "site_health", "select": ["subsystem", "status", "access_points"]},
                {"id": "devices", "entity": "device", "select": ["id", "name", "state"]},
                {"id": "alarms", "entity": "alarm", "select": ["message", "archived"]},
            ],
            "lang": (
                'root = Stack([t, h, d, a])\n'
                't = SectionTitle("UniFi Home")\n'
                'h = DataTable("Site health", "health", ["subsystem", "status", "access_points"])\n'
                'd = DataTable("Devices", "devices", ["id", "name", "state"])\n'
                'a = DataTable("Alarms", "alarms", ["message", "archived"])'
            ),
        }
        expected = {
            "health": [{"subsystem": "wlan", "status": "ok", "access_points": 1}],
            "devices": [{"id": "ap", "name": "Hall", "state": "online"}],
            "alarms": [{"message": "Access point restarted", "archived": False}],
        }
        question = "Show UniFi site health, devices, and alarms"
        for enabled in (False, True):
            # Exercise fresh generation in both modes with the same question.
            QueryPlan.objects.filter(owner_sub=str(self.owner.pk)).delete()
            with self.subTest(smart_board=enabled):
                preference = self.client.post(
                    "/settings/moab/preferences", {"values": {"smart_board": enabled}},
                    content_type="application/json", HTTP_HOST=HOST,
                )
                self.assertEqual(preference.status_code, 200)

                seen = {"policy": 0, "literal": 0}

                def complete(messages, **kwargs):
                    system, user = messages
                    self.assertEqual(user["content"], question)
                    if "Prefer a concise overview." in system["content"]:
                        seen["policy"] += 1
                        self.assertLess(system["content"].index(question), system["content"].index(ASSIST_DIVIDER))
                        self.assertLess(system["content"].index(ASSIST_DIVIDER), system["content"].index("Prefer a concise overview."))
                    else:
                        seen["literal"] += 1
                        self.assertIn("Follow the user's query literally", system["content"])
                        self.assertNotIn(ASSIST_DIVIDER, system["content"])
                    for query in reply["queries"]:
                        self.assertIn(f'"name": "{query["entity"]}"', system["content"])
                    return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

                # The second ask replays the compiled structure against the same rows.
                answers = [
                    self._ask(question, "unifi_home", reply, complete=complete).json()
                    for _ in range(2)
                ]
                for answer in answers:
                    self.assertEqual(answer["outcome"], "matched", answer)
                    self.assertEqual({
                        key: dataset["rows"] for key, dataset in answer["datasets"].items()
                    }, expected)
                # Off is one literal compile. On is one assisted compile. The repeat does not call the model.
                self.assertEqual(seen, {"policy": 1, "literal": 0} if enabled else {"policy": 0, "literal": 1})
                self.assertEqual(answers[0]["lang"], answers[1]["lang"])

    def _collector_fixture_cases(self):
        cases = []
        for key, credentials, settings, scope, responses, bindings in EXPOSURE_CASES:
            def handler(method, url, kwargs):
                body = responses[urlsplit(url).path]
                status, body = body if isinstance(body, tuple) else (200, body)
                return status, body, None

            with self.subTest(collector=key):
                outcome, _ = run(REGISTRY[key].poll, credentials, settings, handler,
                                 target_scope=scope if key == "grafana" else None)
                self.assertFalse(outcome.failed, outcome.error_class)
                cases.append((key, scope, outcome.records, bindings))

        outcome, _ = run(REGISTRY["websites"].poll, {}, {}, None, prober=WebsiteProber())
        cases.append(("websites", {}, [
            record for record in outcome.records if record.source_record == "junglestem-com"
        ], {
            "dns_status": ("dns", {"state": "up", "latency_ms": 6}),
            "tls_status": ("tls", {"state": "responding", "cert_days_left": 4}),
            "app_status": ("app", {"state": "up", "content_length": 1200}),
        }))

        return cases

    def _record_show_data_completion(self, messages, calls, policy):
        """Classify one Show data completion the way the Plaid board test does.

        An assisted completion carries the question, the divider, and the policy.
        A literal completion carries the literal policy and neither of those.
        """
        system, user = messages
        text = system["content"]
        self.assertEqual(user["content"], "Show data")
        if ASSIST_DIVIDER in text:
            self.assertLess(text.index("Show data"), text.index(ASSIST_DIVIDER))
            self.assertLess(text.index(ASSIST_DIVIDER), text.index(policy))
            self.assertNotIn("Follow the user's query literally", text)
            calls.append("assisted")
        else:
            self.assertIn("Follow the user's query literally", text)
            self.assertNotIn(ASSIST_DIVIDER, text)
            self.assertNotIn(policy, text)
            calls.append("literal")

    def _assert_one_show_data_completion(self, calls, *, enabled):
        """ON is one assisted completion. OFF is one literal completion."""
        self.assertEqual(calls, ["assisted"] if enabled else ["literal"])

    def _pre_312_assisted_board(self, question, key, reply, policy):
        """The assisted path before #312, against one identical Show data reply.

        That path executed the literal ask, then requested an assisted completion
        and did not use it when the reply matched. The literal board, and its
        rows, stayed in place.
        """
        calls = []

        def complete(messages, **kwargs):
            self._record_show_data_completion(messages, calls, policy)
            return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

        with self._patched()[0], self._patched()[1], self._patched()[2], patch(
            "apps.moab.composer_client.complete", side_effect=complete,
        ):
            scope = document_views.scope_for(self.owner)
            literal = _generate(question, key, scope, directive=LITERAL_POLICY, assisted=False)
            assisted_board = _generate(
                question, key, scope, directive=assisted(question, policy), assisted=True,
            )
        self.assertTrue(literal.ok, literal.refusal)
        self.assertTrue(assisted_board.ok, assisted_board.refusal)
        self.assertEqual(literal.lang.strip(), assisted_board.lang.strip())
        self.assertFalse(literal.assist_applied)
        return calls, literal

    def test_plaid_on_guard_rejects_the_pre_312_literal_board(self):
        """Plaid ON fails when the assisted reply leaves the literal board, and passes on the single #312 run."""
        _stage("plaid", [
            Record("item", "item-1", {"item_id": "item-1", "institution_id": "ins_1"}, scope={"account": "item-1"}),
        ], {"account": ["item-1"]})
        policy = "Prefer a concise overview."
        _, reply = self._exposure_ask("item", ["item_id"])
        reply["interpretation"] = "Show data"
        calls, board = self._pre_312_assisted_board("Show data", "plaid", reply, policy)
        rows = board.datasets["results"]["rows"]
        self.assertTrue(rows)
        self.assertFalse(board.assist_applied)
        # Literal, then assisted. Seeing the policy among those prompts still
        # accepted this literal board.
        self.assertEqual(calls, ["literal", "assisted"])
        with self.assertRaises(AssertionError):
            self._assert_one_show_data_completion(calls, enabled=True)

        response = self.client.post(
            "/monitor/analytics/smart-board-policy",
            {"text": policy, "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        preference = self.client.post(
            "/settings/moab/preferences", {"values": {"smart_board": True}},
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(preference.status_code, 200)
        live = []

        def complete(messages, **kwargs):
            self._record_show_data_completion(messages, live, policy)
            return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

        response = self._ask("Show data", "plaid", reply, complete=complete)
        self.assertEqual(response.status_code, 200, response.content)
        answer = response.json()
        result = answer.get("datasets", {}).get("results", {})
        details = {name: answer.get(name) for name in ("outcome", "refusal")}
        details["source"] = result.get("source")
        self.assertEqual(answer["outcome"], "matched", details)
        self.assertTrue(result.get("rows"), details)
        self.assertEqual(result.get("rows"), rows)
        self._assert_one_show_data_completion(live, enabled=True)

    def test_catalog_integrations_show_data_in_both_modes(self):
        self.assertEqual(exposure_problems(), [])
        fixtures = {key: (scope, records) for key, scope, records, _ in self._collector_fixture_cases()}
        asks = {}
        for key, datasets in sorted(collector_datasets().items()):
            included = datasets - {dataset for (owner, dataset) in EXCLUSIONS if owner == key}
            if not included:
                continue
            with self.subTest(integration=key):
                integration = integrations.get(key)
                self.assertIsNotNone(integration)
                entities = {
                    name: dataset for name, dataset in entity_datasets(integration).items()
                    if dataset in included
                }
                self.assertTrue(entities, "No exposed datasets")
                scope, records = fixtures.get(key, ({}, []))
                settled = {record.dataset for record in records if record.state == "settled"}
                candidates = {name: dataset for name, dataset in entities.items() if dataset in settled}
                if not candidates:
                    # A minimal settled fact exercises the same collector storage and
                    # registered read binding when the richer poll fixture is absent.
                    dimension = SCOPED_BINDINGS.get(key)
                    identity = {dimension: "fixture"} if dimension else {}
                    scope = {name: [value] for name, value in identity.items()}
                    entity, dataset = next(
                        ((name, dataset) for name, dataset in entities.items() if not record_date_paths(key, dataset)),
                        next(iter(entities.items())),
                    )
                    stamp = timezone.now().isoformat()
                    payload = {"createdAt": stamp, "updatedAt": stamp} if key == "render" else {}
                    records = [Record(dataset, "fixture", payload, scope=identity)]
                else:
                    entity = next(iter(candidates))
                _stage(key, records, scope)
                field = integration.schema.entity(entity).fields[0].name
                _, reply = self._exposure_ask(entity, [field])
                reply["interpretation"] = "Show data"
                asks[key] = reply

        policy = "Prefer a concise overview."
        response = self.client.post(
            "/monitor/analytics/smart-board-policy",
            {"text": policy, "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        for enabled in (False, True):
            # Exercise fresh generation in both modes with the same question.
            QueryPlan.objects.filter(owner_sub=str(self.owner.pk)).delete()
            preference = self.client.post(
                "/settings/moab/preferences", {"values": {"smart_board": enabled}},
                content_type="application/json", HTTP_HOST=HOST,
            )
            self.assertEqual(preference.status_code, 200)
            for key, reply in asks.items():
                with self.subTest(integration=key, mode="Smart Board ON" if enabled else "Smart Board OFF"):
                    calls = []

                    def complete(messages, reply=reply, **kwargs):
                        self._record_show_data_completion(messages, calls, policy)
                        # One completion is the board (#312). Both modes return the
                        # canonical Show data query; a planted empty filter is not the ask.
                        return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

                    response = self._ask("Show data", key, reply, complete=complete)
                    self.assertEqual(response.status_code, 200, response.content)
                    answer = response.json()
                    result = answer.get("datasets", {}).get("results", {})
                    details = {name: answer.get(name) for name in ("outcome", "refusal")}
                    details["source"] = result.get("source")
                    self.assertEqual(answer["outcome"], "matched", details)
                    self.assertTrue(result.get("rows"), details)
                    self._assert_one_show_data_completion(calls, enabled=enabled)

    def test_exposure_gaps_bind_collector_records_in_fresh_asks_in_both_modes(self):
        cases = self._collector_fixture_cases()
        for key, scope, records, bindings in cases:
            surface = websites.PROBE_DATASETS if key == "websites" else {
                entity: dataset for entity, (dataset, _) in staged.SURFACES[key].items()
            }
            self.assertEqual({entity: surface[entity] for entity in bindings},
                             {entity: dataset for entity, (dataset, _) in bindings.items()})
            emitted = {record.dataset for record in records if record.state == "settled"}
            self.assertLessEqual({dataset for dataset, _ in bindings.values()}, emitted)
            _stage(key, records, scope)

        response = self.client.post(
            "/monitor/analytics/smart-board-policy", {"text": "Prefer a concise overview.", "department": "operations"}, HTTP_HOST=HOST,
        )
        self.assertLess(response.status_code, 400)
        for enabled in (False, True):
            # Exercise fresh generation in both modes with the same question.
            QueryPlan.objects.filter(owner_sub=str(self.owner.pk)).delete()
            preference = self.client.post(
                "/settings/moab/preferences", {"values": {"smart_board": enabled}},
                content_type="application/json", HTTP_HOST=HOST,
            )
            self.assertEqual(preference.status_code, 200)
            for key, _, _, bindings in cases:
                for entity, (_, expected) in bindings.items():
                    with self.subTest(smart_board=enabled, integration=key, entity=entity):
                        question, reply = self._exposure_ask(entity, list(expected))

                        seen = {"policy": 0, "literal": 0}

                        def complete(messages, **kwargs):
                            system, user = messages
                            self.assertEqual(user["content"], question)
                            if "Prefer a concise overview." in system["content"]:
                                seen["policy"] += 1
                                self.assertLess(system["content"].index(question), system["content"].index(ASSIST_DIVIDER))
                                self.assertLess(
                                    system["content"].index(ASSIST_DIVIDER),
                                    system["content"].index("Prefer a concise overview."),
                                )
                            else:
                                seen["literal"] += 1
                                self.assertIn("Follow the user's query literally", system["content"])
                                self.assertNotIn(ASSIST_DIVIDER, system["content"])
                            self.assertIn(f'"name": "{entity}"', system["content"])
                            return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

                        answer = self._ask(question, key, reply, complete=complete).json()
                        self.assertEqual(answer["outcome"], "matched", answer)
                        self.assertEqual(answer["datasets"]["results"]["rows"], [expected])
                        self.assertEqual(seen, {"policy": 1, "literal": 0} if enabled else {"policy": 0, "literal": 1})

    @staticmethod
    def _exposure_ask(entity, fields):
        title = entity.replace("_", " ").capitalize()
        question = f"Show {title.lower()} records"
        return question, {
            "interpretation": question,
            "queries": [{"id": "results", "entity": entity, "select": fields}],
            "lang": f'root = Stack([table])\ntable = DataTable("{title}", "results", {json.dumps(fields)})',
        }

    def test_website_probe_evidence_round_trips_through_analytics(self):
        body = b"<html>" + bytes(range(256)) * 32
        address = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))
        certificate = {"notAfter": "Dec 31 23:59:59 2099 GMT"}
        with (
            patch.object(websites_poller, "SITES", websites_poller.SITES[:1]),
            patch.object(websites_poller.socket, "getaddrinfo", side_effect=[socket.gaierror(), [address]]),
            patch.object(websites_poller, "_open", return_value=_Conn(_Page(body=body), certificate)),
        ):
            outcome, _ = run(websites_poller.poll, {}, {}, None)
        self.assertFalse(outcome.failed)
        _stage("websites", outcome.records)

        fields = {
            "dns_status": ["addresses", "initial_attempt"],
            "tls_status": ["peer_certificates"],
            "http_status": ["responses", "initial_attempt"],
            "app_status": ["content_length", "initial_attempt"],
            "verdict": ["state", "initial_attempt"],
        }
        rows = {}
        for entity, columns in fields.items():
            with self.subTest(entity=entity):
                question, reply = self._exposure_ask(entity, columns)
                answer = self._ask(question, "websites", reply).json()
                self.assertEqual(answer["outcome"], "matched", answer)
                rows[entity] = answer["datasets"]["results"]["rows"][0]
        self.assertEqual(json.loads(rows["dns_status"]["addresses"])[0]["socket_address"], ["192.0.2.1", 443])
        self.assertEqual(json.loads(rows["dns_status"]["initial_attempt"])["state"], "down")
        self.assertEqual(json.loads(rows["tls_status"]["peer_certificates"])[0]["certificate"], certificate)
        response = json.loads(rows["http_status"]["responses"])[0]
        self.assertEqual(base64.b64decode(response["body_base64"]), body)
        self.assertEqual(response["headers"][1], {"name": "X-Test", "value": "second"})
        self.assertEqual(json.loads(rows["http_status"]["initial_attempt"])["state"], "unknown")
        self.assertEqual(rows["app_status"]["content_length"], len(body))
        self.assertEqual(json.loads(rows["app_status"]["initial_attempt"])["state"], "unknown")
        self.assertEqual(rows["verdict"]["state"], "up")
        self.assertEqual(json.loads(rows["verdict"]["initial_attempt"])["state"], "down")

    def test_new_staged_reads_use_the_viewers_own_fact_grants(self):
        w = self.world
        north_reader = member(w.olive, w.acme, "north@acme.example", (w.north, "department.finance.view"))
        no_grants = member(w.olive, w.acme, "ungranted@acme.example")
        # The catalog permits the north reader to query, but the fact view must still filter
        # each row. Assign the collector to Operations for member access, then move
        # it between sites to stage rows under different fact grants.
        for key, entity, north_record, south_record in (
            ("proxmox", "node_status", Record("node_status", "north", {"uptime": 10}),
             Record("node_status", "south", {"uptime": 20})),
            ("websites", "dns_status", Record("dns", "junglestem-com", {"latency_ms": 10, "state": "up"}),
             Record("dns", "peachcounty-gov", {"latency_ms": 20, "state": "up"})),
        ):
            for node, record in ((w.south, south_record), (w.north, north_record)):
                with connection.cursor() as cursor:
                    cursor.execute(
                        """UPDATE collector_integration
                           SET org_node_id = %s, department_tenant_id = %s, department_code = 'operations'
                           WHERE integration_key = %s""",
                        [node.pk, w.acme.pk, key],
                    )
                _stage(key, [record])
            assign_integration_department(actor=w.olive, tenant=w.acme, integration_key=key, code="finance")
            field = "uptime" if key == "proxmox" else "latency_ms"
            with self._patched()[0], self._patched()[1], self._patched()[2], patch.object(
                websites, "connections", {"moab_ro": connection},
            ):
                for viewer, expected in ((w.olive, [10, 20]), (north_reader, [10]), (no_grants, [])):
                    with self.subTest(key=key, viewer=viewer.email):
                        result = integrations.get(key).read(entity, document_views.scope_for(viewer))
                        self.assertEqual(sorted(row[field] for row in result.rows), expected)

            self.client.force_login(north_reader)
            question, reply = self._exposure_ask(entity, [field])
            answer = self._ask(question, key, reply).json()
            self.assertEqual(answer["datasets"]["results"]["rows"], [{field: 10}])

    def test_home_assistant_ask_reads_staged_entity_states(self):
        _stage("homeassistant", [Record("state", "binary_sensor.hall", {
            "entity_id": "binary_sensor.hall", "state": "on", "last_updated": timezone.now().isoformat(),
            "attributes": {"friendly_name": "Hall motion"},
        })])
        response = self._ask("Please show home assistant data", "homeassistant", {
            "interpretation": "Home Assistant entity states.",
            "queries": [{"id": "states", "entity": "state", "select": ["name", "state"]}],
            "lang": 'root = Stack([d])\nd = DataTable("States", "states", ["name", "state"])',
        })
        self.assertEqual(response.status_code, 200)
        dataset = response.json()["datasets"]["states"]
        self.assertEqual(dataset["source"]["ref"], "homeassistant.state")
        self.assertEqual(dataset["source"]["outcome"], "matched")

    def test_scope_read_failure_names_each_selected_integration(self):
        for key, name in (("homeassistant", "Home Assistant"), ("unifi_home", "UniFi"),
                          ("github", "GitHub")):
            with self.subTest(key=key), patch("apps.moab.query_views.scope_for", side_effect=RuntimeError):
                response = self._ask("Show online devices", key, {})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["outcome"], "unavailable")
                self.assertIn(name, response.json()["error"])

    def test_canceled_render_dataset_degrades_without_resetting_budget(self):
        now = timezone.now().isoformat()
        _stage("render", [
            Record("service", "srv", {"name": "Agora", "updatedAt": now}),
            Record("deploy", "dep", {"status": "live", "createdAt": now}),
        ])
        reply = {
            "queries": [
                {"id": "services", "entity": "service", "select": ["name"]},
                {"id": "deploys", "entity": "deploy", "select": ["status"]},
                {"id": "later", "entity": "service", "select": ["name"], "limit": 1},
            ],
            "lang": 'root = Stack([s, d, l])\ns = DataTable("Services", "services", ["name"])'
                    '\nd = DataTable("Deploys", "deploys", ["status"])'
                    '\nl = DataTable("Later", "later", ["name"])',
        }
        clock = 100.0
        pages = []

        def cancel_deploy(execute, sql, params, many, context):
            nonlocal clock
            if "chosen_domain" in str(sql):
                pages.append(params[1])
                if params[1] == "deploy":
                    clock += query_protection.QUERY_SECONDS
                    raise QueryCanceled("canceling statement due to statement timeout")
                clock += 1
            return execute(sql, params, many, context)

        with (
            connection.execute_wrapper(cancel_deploy),
            patch.object(query_protection, "monotonic", side_effect=lambda: clock),
            self.assertLogs("apps.moab.read_models.staged", level="ERROR"),
        ):
            response = self._ask("Show server status", "render", reply)

        self.assertEqual(response.status_code, 200, response.content)
        datasets = response.json()["datasets"]
        self.assertEqual(datasets["services"]["rows"], [{"name": "Agora"}])
        self.assertEqual(datasets["deploys"]["source"]["outcome"], "unavailable")
        self.assertEqual(datasets["later"]["source"]["outcome"], "unavailable")
        self.assertEqual(pages, ["service", "deploy"])

    def _cancel_staged_page(self, *, cancel_limit=None, limits=None):
        original = CursorWrapper._execute

        def execute(cursor, sql, params, *args):
            if "chosen_domain" in str(sql):
                if limits is not None:
                    limits.append(params[-1])
                if cancel_limit is None or params[-1] == cancel_limit:
                    raise QueryCanceled("canceling statement due to statement timeout")
            return original(cursor, sql, params, *args)

        return patch.object(CursorWrapper, "_execute", execute)

    def test_degraded_snapshot_ask_does_not_compose_again(self):
        _stage("render", [Record("deploy", "dep", {"status": "live", "createdAt": timezone.now().isoformat()})])
        question = "Show deploy status"
        reply = {
            "queries": [{"id": "deploys", "entity": "deploy", "select": ["status"]}],
            "lang": 'root = Stack([d])\nd = DataTable("Deploys", "deploys", ["status"])',
        }
        first = self._ask(question, "render", reply)
        self.assertEqual(first.json()["datasets"]["deploys"]["rows"], [{"status": "live"}])
        with (
            self._cancel_staged_page(),
            patch("apps.moab.query_views.integrations.generate", wraps=integrations.generate) as generate,
            patch("apps.moab.query_views.read_budget", wraps=query_protection.read_budget) as budget,
            self.assertLogs("apps.moab.read_models.staged", level="ERROR"),
        ):
            response = self._ask(question, "render", reply)
        generate.assert_not_called()
        budget.assert_called_once_with()
        self.assertEqual(response.status_code, 200, response.content)
        answer = response.json()
        self.assertIn("from cache", answer["provenance"])
        self.assertEqual(answer["datasets"]["deploys"]["rows"], [])
        self.assertEqual(answer["datasets"]["deploys"]["source"]["outcome"], "unavailable")

    def test_degraded_saved_board_ask_does_not_open_second_budget(self):
        _stage("render", [Record("deploy", "dep", {"status": "live", "createdAt": timezone.now().isoformat()})])
        reply = {
            "queries": [{"id": "deploys", "entity": "deploy", "select": ["status"]}],
            "lang": (
                'root = Dashboard([section])\n'
                'section = Section("Deploys", [row])\n'
                'row = Row([card])\n'
                'card = Card("Deploys", [table], "full")\n'
                'table = Table("deploys", [column])\ncolumn = Column("status", "Status")'
            ),
        }
        with (
            self._cancel_staged_page(),
            patch("apps.moab.query_views.boards.board_state", return_value=({"status": "live"}, [])),
            patch("apps.moab.query_views.read_budget", wraps=query_protection.read_budget) as second_budget,
            patch("apps.moab.integrations.generation.read_budget", wraps=query_protection.read_budget) as first_budget,
            self.assertLogs("apps.moab.read_models.staged", level="ERROR"),
        ):
            response = self._ask("Show deploy count", "render", reply)
        first_budget.assert_called_once_with()
        second_budget.assert_not_called()
        self.assertEqual(response.status_code, 200, response.content)
        answer = response.json()
        self.assertEqual(answer["shape"], "board")
        self.assertEqual(answer["datasets"]["deploys"]["rows"], [])
        self.assertEqual(answer["datasets"]["deploys"]["source"]["outcome"], "unavailable")

    def test_unhandled_budget_expiry_returns_timed_out(self):
        with (
            patch.object(query_protection, "monotonic", side_effect=[100.0, 100.0 + query_protection.QUERY_SECONDS]),
            self.assertRaises(query_protection.QueryBudgetExceeded),
            query_protection.read_budget(),
        ):
            pass

        def exhausted(*args, **kwargs):
            raise query_protection.QueryBudgetExceeded

        response = self._ask("Show server status", "render", {}, complete=exhausted)
        self.assertEqual(response.status_code, 504)
        self.assertEqual(response.json()["state"], "timed_out")

    def test_filtered_ordered_render_read_returns_full_match_head(self):
        now = timezone.now().isoformat()
        _stage("render", [
            Record("deploy", f"dep-{index:04d}", {
                "id": f"dep-{index:04d}", "status": "live", "createdAt": now,
            })
            for index in range(MAX_LIMIT + 1)
        ])
        reply = {
            "queries": [{
                "id": "deploys", "entity": "deploy", "select": ["id"], "limit": 2,
                "where": [{"field": "id", "op": "ne", "value": f"dep-{MAX_LIMIT - 1:04d}"}],
                "order_by": [{"field": "id", "direction": "desc"}],
            }],
            "lang": 'root = Stack([d])\nd = DataTable("Deploys", "deploys", ["id"])',
        }
        pages = []

        def capture_page(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if "chosen_domain" in str(sql):
                pages.append((params[-1], context["cursor"].rowcount))
            return result

        with connection.execute_wrapper(capture_page):
            response = self._ask("Show live deploys in descending ID order", "render", reply)
        self.assertEqual(response.status_code, 200, response.content)
        dataset = response.json()["datasets"]["deploys"]
        self.assertEqual(pages, [(MAX_LIMIT, MAX_LIMIT), (MAX_LIMIT + 1, MAX_LIMIT + 1)])
        self.assertEqual(dataset["rows"], [{"id": f"dep-{i:04d}"} for i in (MAX_LIMIT, MAX_LIMIT - 2)])
        self.assertEqual(dataset["total"], MAX_LIMIT)
        self.assertTrue(dataset["truncated"])

    def test_filtered_render_read_does_not_report_partial_page_as_matches(self):
        now = timezone.now().isoformat()
        _stage("render", [
            Record("deploy", f"dep-{index:04d}", {"status": "live", "createdAt": now})
            for index in range(MAX_LIMIT + 1)
        ])
        reply = {
            "queries": [{
                "id": "deploys", "entity": "deploy", "select": ["status"],
                "where": [{"field": "status", "op": "eq", "value": "live"}],
            }],
            "lang": 'root = Stack([d])\nd = DataTable("Deploys", "deploys", ["status"])',
        }
        for cancel_limit, expected in ((MAX_LIMIT, [MAX_LIMIT]), (MAX_LIMIT + 1, [MAX_LIMIT, MAX_LIMIT + 1])):
            with self.subTest(cancel_limit=cancel_limit):
                limits = []

                with (
                    self._cancel_staged_page(cancel_limit=cancel_limit, limits=limits),
                    self.assertLogs("apps.moab.read_models.staged", level="ERROR"),
                ):
                    response = self._ask("Show live deploys", "render", reply)
                self.assertEqual(response.status_code, 200, response.content)
                dataset = response.json()["datasets"]["deploys"]
                self.assertEqual(limits, expected)
                self.assertEqual(dataset["source"]["outcome"], "unavailable")
                self.assertEqual(dataset["rows"], [])
                self.assertEqual(dataset["total"], 0)
                self.assertFalse(dataset["truncated"])

    def test_a_stored_domain_the_usual_label_misses_is_still_read(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('github', 'repository', %s, 'financial', 'source', false)
                RETURNING id
            """, [self.world.acme_root.pk])
            endpoint = cursor.fetchone()[0]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, 'stemcell-agora', %s, 'settled', %s)
            """, [endpoint, timezone.now(), Jsonb({"name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
                                                    "description": "Agora", "default_branch": "main", "private": False})])
        result = self._read("github", "repository")
        self.assertEqual(result.rows[0]["name"], "stemcell-agora")
        self.assertEqual(result.source["outcome"], "matched")

    def test_github_settled_with_no_account_scope_is_unavailable(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET target_scope = '{}'::jsonb WHERE integration_key = 'github'")
            cursor.execute("UPDATE facts_endpoint SET latest_settled_fact_id = NULL WHERE integration_key = 'github'")
            cursor.execute("""
                DELETE FROM facts_fact WHERE endpoint_id IN (
                    SELECT id FROM facts_endpoint WHERE integration_key = 'github'
                )
            """)
        _finish("github")
        result = self._read("github", "repository")
        self.assertEqual(result.rows, [])
        self.assertIsNotNone(result.source)
        self.assertEqual(result.source["outcome"], "unavailable")
        self.assertIn("account", result.source["error"])
        self.assertNotIn("no data yet", result.source["error"])

    def test_unifi_read_error_is_a_caused_unavailable_answer(self):
        reply = {
            "interpretation": "Devices on the home network.",
            "queries": [{"id": "devices", "entity": "device", "select": ["name", "state"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Network")\nd = DataTable("Devices", "devices", ["name", "state"])',
        }
        with (
            patch("apps.commondata.services.moab_staged_page", side_effect=RuntimeError("secret payload")),
            self.assertLogs("apps.moab.read_models.staged", level="ERROR") as logs,
        ):
            response = self._ask("Show network status", "unifi_home", reply)
        self.assertIn("staged read failed for unifi_home.device", logs.output[0])
        self.assertIn("RuntimeError: secret payload", logs.output[0])
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["outcome"], "unavailable")
        source = body["datasets"]["devices"]["source"]
        self.assertEqual(source["outcome"], "unavailable")
        self.assertIn("RuntimeError", source["error"])
        self.assertNotIn("secret payload", source["error"])
        self.assertNotEqual(body.get("error"), "The request failed.")

    def test_cannot_answer_is_unsupported_and_a_filtered_read_is_a_true_zero(self):
        refused = self._ask("Show repositories", "github", {"cannot_answer": "That is not in the GitHub data."})
        self.assertEqual(refused.status_code, 200)
        self.assertEqual(refused.json()["outcome"], "unsupported")
        self.assertIn("not in the GitHub data", refused.json()["refusal_text"])

        _stage("github", [Record("repository", "stemcell-agora", {
            "name": "stemcell-agora", "full_name": "junglestem/stemcell-agora",
            "description": "Agora", "default_branch": "main", "private": False,
            "owner": {"login": "junglestem"}, "updated_at": timezone.now().isoformat(),
        }, scope={"account": "junglestem"})])
        reply = {
            "interpretation": "Repositories named no-such-repo.",
            "queries": [{"id": "repos", "entity": "repository", "select": ["name"],
                         "where": [{"field": "name", "op": "eq", "value": "no-such-repo"}]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Repositories")\nd = DataTable("Repositories", "repos", ["name"])',
        }
        response = self._ask("Show repositories", "github", reply)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["outcome"], "zero")
        dataset = body["datasets"]["repos"]
        self.assertEqual(dataset["rows"], [])
        self.assertEqual(dataset["source"]["state"], "settled")
        self.assertNotEqual(dataset["source"]["outcome"], "unavailable")

    def test_an_empty_settled_collection_reports_its_age_when_unavailable(self):
        _finish("proxmox")
        fresh = self._read("proxmox", "cluster_member")
        self.assertEqual(fresh.rows, [])
        self.assertEqual(fresh.source["outcome"], "zero")
        self.assertEqual(fresh.source["state"], "settled")

        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET cadence_seconds = 120 WHERE integration_key = 'godaddy'")
        now = timezone.now()
        with patch.object(timezone, "now", return_value=now):
            _finish("godaddy", age=timedelta(hours=1))
        with patch("apps.moab.read_models.outcomes.utcnow", return_value=now):
            old = self._read("godaddy", "domain")
        self.assertEqual(old.rows, [])
        self.assertEqual(old.source["outcome"], "unavailable")
        self.assertTrue(old.source["error"].endswith("is unavailable because its last collection was 3600 seconds ago."))

    def test_a_partial_answer_stays_matched_when_one_dataset_is_unavailable(self):
        integration = integrations.get("github")
        generated = Generation(
            ok=True, integration=integration, integrations=[integration], lang="",
            datasets={
                "repos": {"rows": [{"name": "stemcell-agora"}], "source": {"outcome": "matched"}},
                "pulls": {"rows": [], "source": {"outcome": "unavailable", "error": "RuntimeError"}},
            },
        )
        answered = payload(generated, Scope("owner", frozenset({"devops"})))
        self.assertEqual(answered["outcome"], "matched")
        self.assertNotIn("error", answered)

    def test_query_history_keeps_failed_submissions_per_source_and_viewer(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        owner_sub = str(self.owner.pk)
        first = upload(owner_sub, "first.csv", b"name,total\nAlice,2\n")
        second = upload(owner_sub, "second.csv", b"name,total\nBob,4\n")
        first_key, second_key = f"doc-{first.pk}", f"doc-{second.pk}"
        ask_url = "/monitor/analytics/ask/query"

        def submit(question, **sources):
            return self.client.post(
                ask_url, {"question": question, **sources}, content_type="application/json", HTTP_HOST=HOST,
            )

        def history(path="/monitor/analytics/"):
            response = self.client.get(path, HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])
            return response.context["query_history"]

        other = member(self.owner, self.world.acme, "history-viewer@example.test", (self.world.north, "agora.site_user"))
        with patch("apps.moab.integrations.generate", side_effect=RuntimeError("reader failed")), patch(
            "apps.moab.query_views.logger.exception",
        ):
            for index in range(26):
                self.assertEqual(submit(f"GitHub {index}", integration="github").json()["outcome"], "unavailable")
            submit("Across sources", integrations=["github", first_key, first_key])
            submit("Second document", integration=second_key)
            self.assertEqual(submit("ABOS question").status_code, 400)
            self.assertEqual(submit("   ", integration="github").status_code, 400)
            self.client.logout()
            self.client.force_login(other)
            submit("Attempt to use another viewer's document", integration=first_key)
            self.assertEqual(history(), {})

        self.client.logout()
        self.client.force_login(self.owner)
        expected = {
            "abos": ["ABOS question"],
            "github": [f"GitHub {index}" for index in range(2, 26)] + ["Across sources"],
            first_key: ["Across sources"],
            second_key: ["Second document"],
        }
        self.assertEqual(history(), expected)
        self.assertEqual(history("/monitor/analytics/ask/"), expected)

    def test_votes_are_recorded_changed_and_read_back_per_user(self):
        token = signing.dumps({
            "sub": str(self.owner.pk), "interaction": "board-158",
            "spec": {"keys": "github", "queries": [], "lang": "", "summary": ""},
            "question": "Show repositories",
        }, salt=SALT, compress=True)
        body = {"answer": token, "interaction": "board-158"}

        def post(extra=None):
            sent = dict(body)
            if extra is not None:
                sent.update(extra)
            return self.client.post("/monitor/analytics/ask/vote", sent, content_type="application/json", HTTP_HOST=HOST)

        self.assertEqual(post().json(), {"vote": ""})
        self.assertEqual(post({"vote": "up"}).json(), {"vote": "up"})
        self.assertEqual(post().json(), {"vote": "up"})
        self.assertEqual(post({"vote": "down"}).json(), {"vote": "down"})
        self.assertEqual(post().json(), {"vote": "down"})
        self.assertEqual(post({"vote": ""}).json(), {"vote": ""})
        self.assertEqual(post().json(), {"vote": ""})
        self.assertEqual(post({"vote": "sideways"}).status_code, 400)

        other = member(self.owner, self.world.acme, "viewer-158@example.test", (self.world.north, "agora.site_user"))
        self.client.force_login(other)
        self.assertEqual(post({"vote": "up"}).status_code, 404)

    def test_the_page_offers_ink_thumbs_and_a_caused_failure(self):
        response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(response, 'id="answer-feedback"')
        self.assertContains(response, 'aria-label="Thumbs up"')
        self.assertContains(response, 'aria-label="Thumbs down"')
        self.assertContains(response, "data-vote=")
        self.assertContains(response, "feedback-cats")
        for category in ("wrong_scope", "wrong_data", "wrong_presentation", "data_missing"):
            self.assertContains(response, f'value="{category}"')
        css = (ROOT / "apps/moab/static/shell/shell.css").read_text()
        thumb = css.split(".thumb {", 1)[1].split("}", 1)[0]
        self.assertIn("border-radius:0", thumb)
        self.assertNotIn("border-radius:50%", thumb)
        self.assertIn('.thumb[aria-pressed="true"] { color:var(--dt-ink); }', css)
        self.assertNotIn('.thumb[aria-pressed="true"] { color:var(--dt-accent)', css)
        script = (ROOT / "apps/moab/static/shell/shell.js").read_text()
        self.assertIn("result.data.error", script)
        canvas = (ROOT / "apps/moab/static/shell/canvas.js").read_text()
        self.assertIn("unavailable", canvas)
