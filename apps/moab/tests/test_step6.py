import re
from datetime import UTC, date, datetime
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from psycopg.types.json import Jsonb

from apps.access.services import integration_department_claims
from apps.commondata.services import assign_integration_department
from apps.moab import document_views, integrations
from apps.moab.boards.models import Pin
from apps.moab.integrations.query import Condition, Query, parse, run
from apps.moab.read_models import staged, websites
from apps.outbox.models import OutboxMessage
from config.testkit import World, member

HOST = "agora.junglestem.jstem.io"
DOMAINS = {
    "finance": {"plaid", "plaid_demo", "quickbooks", "quickbooks_demo", "square"},
    "sales_marketing": {"analytics", "meta"},
    "operations": {
        "github", "godaddy", "grafana", "homeassistant", "porkbun",
        "proxmox", "render", "unifi_home", "websites",
    },
}
class StagedDateTests(SimpleTestCase):
    def test_date_projection_formats(self):
        for field, value, expected in (
            ("end_time", "2026-12-01T08:00:00+0000", "2026-12-01"),
            ("end_time", "garbage", None),
            ("TxnDate", "2026-12-17", "2026-12-17"),
            ("date", "20261217", "2026-12-17"),
            ("date", "2026-12-17", "2026-12-17"),
        ):
            with self.subTest(field=field, value=value):
                self.assertEqual(staged._value({field: value}, field, "date"), expected)

    def test_meta_menu_date_types(self):
        menu = integrations.get("meta").schema.describe()
        date_fields = {
            entity["name"]: {field["name"] for field in entity["fields"] if field["type"] == "date"}
            for entity in menu["entities"]
        }
        for entity in ("page_insight", "instagram_account_insight", "instagram_media_insight"):
            self.assertEqual(date_fields[entity], {"start_date", "end_time"})
        for entity in ("ads_insight", "ads_conversion"):
            self.assertEqual(date_fields[entity], {"date_start", "date_stop"})


@override_settings(ALLOWED_HOSTS=[HOST])
class JungleSTEMPortTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.world.acme.slug = "junglestem"
        cls.world.acme.save(update_fields=["slug"])
        cls.owner = cls.world.olive
        cls.root = cls.world.acme_root
        call_command("seed_collector_config", org_node_id=cls.root.pk, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_integration SET rbac_domain = CASE rbac_domain
                    WHEN 'finance' THEN 'financial' ELSE 'operational' END;
                UPDATE collector_integration SET enabled = true, cadence_seconds = 120
                WHERE integration_key = 'analytics';
                UPDATE collector_integration SET public = true WHERE integration_key = 'websites'
            """)
            cursor.execute("""
                INSERT INTO facts_endpoint (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('analytics', 'report', %s, 'operational', 'source', false),
                       ('websites', 'http', %s, 'operational', 'source', true)
                RETURNING id
            """, (cls.root.pk, cls.root.pk))
            cls.analytics_endpoint, website_endpoint = [row[0] for row in cursor.fetchall()]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, 'junglestem-com', %s, 'settled', '{"state": "private-sentinel"}')
            """, (website_endpoint, timezone.now()))
        call_command("reconcile_junglestem_moab", stdout=StringIO())

    def test_command_reconciles_domains_and_preserves_collector_state(self):
        output = StringIO()
        call_command("reconcile_junglestem_moab", stdout=output)
        self.assertIn("Reconciled 0", output.getvalue())
        with connection.cursor() as cursor:
            cursor.execute("SELECT integration_key, rbac_domain FROM collector_integration")
            self.assertEqual(set(cursor.fetchall()), {
                (key, domain)
                for domain, keys in DOMAINS.items() for key in keys
            })
            cursor.execute("SELECT enabled, cadence_seconds FROM collector_integration WHERE integration_key = 'analytics'")
            self.assertEqual(cursor.fetchone(), (True, 120))
            cursor.execute("SELECT rbac_domain FROM facts_endpoint WHERE id = %s", (self.analytics_endpoint,))
            self.assertEqual(cursor.fetchone(), ("sales_marketing",))

    def test_owner_drawer_and_read_only_domain_claims(self):
        self.client.force_login(self.owner)
        response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        # #143: the scope selector lists enabled integrations. setUp enables analytics only.
        self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]},
                         {"analytics"})
        self.assertEqual(integration_department_claims(self.owner, self.world.acme), {"*": {"read": [self.root.pk]}})
        self.assertContains(response, 'id="shell-search-trigger"')
        self.assertContains(response, 'href="/settings/"')
        self.assertNotContains(response, 'id="kiosk-item"')

    def test_owner_can_select_and_read_every_source(self):
        self.client.force_login(self.owner)
        now = datetime(2026, 12, 17, tzinfo=UTC)
        fixtures = {
            ("meta", "page_insight"): (
                "222:page_media_view:day:2026-12-28",
                {"account_id": "222", "asset_id": "222", "metric": "page_media_view",
                 "period": "day", "end_time": "2026-12-28", "value": 42},
                [{"account_id": "222", "asset_id": "222", "metric": "page_media_view",
                  "period": "day", "start_date": None, "end_time": "2026-12-28", "value": 42.0}],
            ),
            ("meta", "ads_insight"): (
                "444:ad:555:2026-12-28",
                {"account_id": "444", "account_currency": "USD", "level": "ad", "ad_id": "555",
                 "date_start": "2026-12-28", "date_stop": "2026-12-28", "spend": "12.50",
                 "impressions": "90", "reach": "80", "clicks": "9", "ctr": "10"},
                [{"account_id": "444", "account_currency": "USD", "level": "ad", "ad_id": "555",
                  "campaign_id": None, "campaign_name": None, "adset_id": None, "adset_name": None,
                  "ad_name": None, "date_start": "2026-12-28", "date_stop": "2026-12-28",
                  "spend": 12.5, "impressions": 90, "reach": 80, "clicks": 9, "ctr": 10.0}],
            ),
            ("meta", "ads_conversion"): (
                "444:ad:555:2026-12-28:conversions:purchase",
                {"account_id": "444", "level": "ad", "ad_id": "555", "date_start": "2026-12-28",
                 "date_stop": "2026-12-28", "measure": "conversions", "action_type": "purchase", "value": "3"},
                [{"account_id": "444", "level": "ad", "campaign_id": None, "adset_id": None, "ad_id": "555",
                  "date_start": "2026-12-28", "date_stop": "2026-12-28", "measure": "conversions",
                  "action_type": "purchase", "value": 3.0}],
            ),
            ("meta", "instagram_account_insight"): (
                "333:views:day:2026-12-28",
                {"account_id": "333", "asset_id": "333", "metric": "views", "period": "day",
                 "start_date": "2026-12-01", "end_time": "2026-12-28", "value": 33},
                [{"account_id": "333", "asset_id": "333", "metric": "views", "period": "day",
                  "start_date": "2026-12-01", "end_time": "2026-12-28", "value": 33.0}],
            ),
            ("meta", "instagram_media_insight"): (
                "666:reach:lifetime:",
                {"account_id": "333", "asset_id": "666", "metric": "reach", "period": "lifetime", "value": 44},
                [{"account_id": "333", "asset_id": "666", "metric": "reach", "period": "lifetime",
                  "start_date": None, "end_time": None, "value": 44.0}],
            ),
            ("proxmox", "cluster_member"): (
                "0:pve", {"name": "pve", "type": "node", "online": 1},
                [{"name": "pve", "type": "node", "online": 1}],
            ),
            ("grafana", "alert_state"): (
                "prometheus",
                {"data": {"groups": [{"name": "PRISM Alerts", "folderUid": "airport", "rules": [
                    {"uid": "rule-1", "name": "Temperature", "state": "firing", "health": "ok"},
                ]}]}},
                [{"uid": "rule-1", "name": "Temperature", "group": "PRISM Alerts", "folder_uid": "airport",
                  "state": "firing", "health": "ok", "last_evaluation": None, "airport": None}],
            ),
            ("grafana", "alert_history"): (
                "rule-1:0",
                {"data": {"values": [
                    [1797418800000], [{"previous": "Normal", "current": "Alerting"}],
                ]}},
                [{"uid": "rule-1", "timestamp_ms": 1797418800000,
                  "previous_state": "Normal", "current_state": "Alerting", "airport": ""}],
            ),
            ("analytics", "daily_traffic"): (
                "123:20261216",
                {"property_id": "123", "dimensions": {"date": "20261216"},
                 "metrics": {"sessions": 42, "totalUsers": 31}},
                [{"property_id": "123", "date": "2026-12-16", "sessions": 42, "users": 31}],
            ),
            ("analytics", "top_page"): (
                "123:/pricing:0",
                {"property_id": "123", "dimensions": {"pagePath": "/pricing"},
                 "metrics": {"screenPageViews": 23, "totalUsers": 14}},
                [{"property_id": "123", "page": "/pricing", "views": 23, "users": 14}],
            ),
            ("analytics", "traffic_source"): (
                "123:google:organic:0",
                {"property_id": "123", "dimensions": {"sessionSource": "google", "sessionMedium": "organic"},
                 "metrics": {"sessions": 19, "totalUsers": 15}},
                [{"property_id": "123", "source": "google", "medium": "organic", "sessions": 19, "users": 15}],
            ),
        }
        # Exercise the shared view and grant binding on the test database.
        with (
            patch.object(staged, "utcnow", return_value=now),
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(websites, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            tiles = response.context["selector"]["integrations"]
            self.assertEqual({tile["state"] for tile in tiles}, {"ready"})
            scope = document_views.scope_for(self.owner)
            self.assertEqual({item["key"] for item in integrations.available(scope)}, set().union(*DOMAINS.values()))
            self.assertEqual(websites.read("http_status", scope).rows[0]["state"], "private-sentinel")
            for key, surface in staged.CATALOG_SURFACES.items():
                reader = integrations.get(key)
                domain = staged.DOMAINS.get(key, "operations")
                for entity, (dataset, _) in surface.items():
                    with self.subTest(source=key, entity=entity), connection.cursor() as cursor:
                        if entity in staged.DERIVED_PROJECTIONS.get(key, {}):
                            self._assert_profit_line_round_trip(
                                reader, key, entity, dataset, scope, cursor, domain,
                            )
                            continue
                        self.assertEqual(reader.read(entity, scope).rows, [])
                        cursor.execute("""
                            INSERT INTO facts_endpoint
                                (integration_key, dataset, org_node_id, rbac_domain, category, public)
                            VALUES (%s, %s, %s, %s, 'source', false) RETURNING id
                        """, (key, dataset, self.root.pk, domain))
                        endpoint = cursor.fetchone()[0]
                        fixture = fixtures.get((key, entity))
                        if fixture:
                            record, payload, expected = fixture
                            facts = [(record, payload)]
                        else:
                            facts = [(record, [{"uid": record}] if dataset == "grafana_rules" else {"name": record})
                                     for record in ("first", "second")]
                        cursor.executemany("""
                            INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                            VALUES (%s, %s, %s, 'settled', %s)
                        """, [(endpoint, record, now, Jsonb(payload)) for record, payload in facts])
                        result = reader.read(entity, scope)
                        if fixture:
                            self.assertEqual(result.rows, [
                                {"source_record": facts[0][0], **row} for row in expected
                            ])
                        else:
                            self.assertEqual([row["source_record"] for row in result.rows], ["first", "second"])
                        self.assertEqual(result.source["ref"], f"{key}.{dataset}")

    def _assert_profit_line_round_trip(self, reader, key, entity, dataset, scope, cursor, domain):
        """Derived profit_line is not a collector dataset. Stage its sources and read it back."""
        self.assertEqual(reader.read(entity, scope).rows, [])
        amount = {"quickbooks": 40, "quickbooks_demo": 15}[key]
        now = datetime(2026, 12, 17, tzinfo=UTC)
        facts = [
            ("account", "account:income", {
                "Id": "income", "AccountType": "Income", "CurrencyRef": {"value": "USD"},
            }),
            ("item", "item:service", {
                "Id": "service", "IncomeAccountRef": {"value": "income"},
            }),
            ("invoice", "invoice:roundtrip", {
                "Id": "roundtrip", "TxnDate": "2026-12-17", "CurrencyRef": {"value": "USD"},
                "Line": [{
                    "Amount": amount, "DetailType": "SalesItemLineDetail",
                    "SalesItemLineDetail": {"ItemRef": {"value": "service"}},
                }],
            }),
        ]
        for fact_dataset, record, payload in facts:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES (%s, %s, %s, %s, 'source', false)
                ON CONFLICT (integration_key, dataset, org_node_id, rbac_domain)
                DO UPDATE SET category = facts_endpoint.category
                RETURNING id
            """, (key, fact_dataset, self.root.pk, domain))
            endpoint = cursor.fetchone()[0]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, %s, %s, 'settled', %s)
            """, (endpoint, record, now, Jsonb(payload)))
        result = reader.read(entity, scope)
        self.assertEqual(result.source["ref"], f"{key}.{dataset}")
        self.assertEqual(result.source["outcome"], "matched")
        signed = {row["source_record"]: row["signed_amount"] for row in result.rows if row["signed_amount"] is not None}
        self.assertEqual(signed, {"invoice:roundtrip:0": amount})
        row = next(item for item in result.rows if item["source_record"] == "invoice:roundtrip:0")
        self.assertEqual(row["document"], "invoice")
        self.assertEqual(row["account_type"], "Income")
        self.assertEqual(row["currency"], "USD")
        self.assertEqual(row["date"], "2026-12-17")

    def test_owner_can_query_meta_page_insights_for_december(self):
        december = [date(2026, 12, day).isoformat() for day in range(1, 32)]
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('meta', 'page_insight', %s, 'sales_marketing', 'source', false)
                RETURNING id
            """, (self.root.pk,))
            endpoint = cursor.fetchone()[0]
            now = datetime(2027, 1, 1, tzinfo=UTC)
            cursor.executemany("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, %s, %s, 'settled', %s)
            """, [
                (endpoint, f"222:page_media_view:day:{day}", now, Jsonb({
                    "account_id": "222", "asset_id": "222", "metric": "page_media_view",
                    "period": "day", "end_time": f"{day}T08:00:00+0000", "value": 42,
                }))
                for day in ["2026-11-30", *december, "2027-01-01"]
            ])
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            reader = integrations.get("meta")
            query, = parse([Query(
                "december", "page_insight", ("end_time",),
                (Condition("metric", "eq", "page_media_view"),
                 Condition("end_time", "gte", "2026-12-01"),
                 Condition("end_time", "lt", "2027-01-01")),
                (("end_time", "asc"),),
            ).compiled()], reader.schema)
            result = reader.read(query.entity, document_views.scope_for(self.owner))
            rows, count = run(query, reader.schema.entity(query.entity), result.rows)
        self.assertEqual(count, 31)
        self.assertEqual(rows, [{"end_time": day} for day in december])

    def test_owner_can_query_meta_page_followers_from_settled_facts(self):
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('meta', 'page_profile', %s, 'sales_marketing', 'source', false)
                RETURNING id
            """, (self.root.pk,))
            endpoint = cursor.fetchone()[0]
            cursor.execute("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, '111', %s, 'settled', %s)
            """, (endpoint, timezone.now(), Jsonb({
                "id": "111", "name": "Junglestem", "fan_count": 29, "followers_count": 30,
                "instagram_business_account": None,
            })))
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            reader = integrations.get("meta")
            result = reader.read("page_profile", document_views.scope_for(self.owner))
            query = Query("followers", "page_profile", ("name", "followers_count"), (), ())
            rows, count = run(query, reader.schema.entity("page_profile"), result.rows)
        self.assertEqual(result.source["ref"], "meta.page_profile")
        self.assertEqual(count, 1)
        self.assertEqual(rows, [{"name": "Junglestem", "followers_count": 30}])

    def test_owner_can_query_online_unifi_devices_from_settled_facts(self):
        query = Query("online", "device", ("state", "name", "model", "id"),
                      (Condition("state", "eq", "online"),), (("name", "asc"),))
        devices = [
            {"id": "modern", "name": "Switch", "model": "USW", "state": "ONLINE"},
            {"_id": "classic", "name": "Access point", "model": "UAP", "state": 1},
            {"_id": "disconnected", "name": "Spare", "model": "UAP", "state": 0},
        ]
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO facts_endpoint
                    (integration_key, dataset, org_node_id, rbac_domain, category, public)
                VALUES ('unifi_home', 'device', %s, 'operational', 'source', false)
                RETURNING id
            """, (self.root.pk,))
            endpoint = cursor.fetchone()[0]
            cursor.executemany("""
                INSERT INTO facts_fact (endpoint_id, source_record, observed_at, state, payload)
                VALUES (%s, %s, %s, 'settled', %s)
            """, [(endpoint, device["name"], timezone.now(), Jsonb(device)) for device in devices])
        with (
            patch.object(staged, "connections", {"moab_ro": connection}),
            patch.object(staged.shared, "connections", {"default": connection, "moab_ro": connection}),
            patch("django.db.transaction.connections", {"default": connection, "moab_ro": connection}),
        ):
            scope = document_views.scope_for(self.owner)
            reader = integrations.get("unifi_home")
            result = reader.read("device", scope)
            rows, count = run(query, reader.schema.entity("device"), result.rows)
            self.assertEqual(count, 2)
            self.assertEqual(rows, [
                {"state": "online", "name": "Access point", "model": "UAP", "id": "classic"},
                {"state": "online", "name": "Switch", "model": "USW", "id": "modern"},
            ])

    def test_drawer_omits_integration_without_domain_grant(self):
        viewer = member(self.owner, self.world.acme, "ops@acme.example",
                        (self.root, "agora.tenant_admin"))
        self.client.force_login(viewer)
        operations = frozenset({("operations", "read", self.root.pk)})
        with connection.cursor() as cursor:
            cursor.execute(
                """UPDATE collector_integration SET enabled = true, department_tenant_id = %s,
                       department_code = rbac_domain WHERE integration_key IN ('godaddy', 'analytics')""",
                (self.world.acme.pk,),
            )
        assign_integration_department(actor=self.owner, tenant=self.world.acme, integration_key="godaddy",
                                      code="operations")
        with patch.object(staged.shared, "moab_read_grants", return_value=operations):
            response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            # Enabled godaddy is in the operations grant. Enabled analytics is not, and the
            # other operations rows stay disabled, so the selector shows godaddy alone.
            self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]},
                             {"godaddy"})
            scope = document_views.scope_for(viewer)
            reader = integrations.get("analytics")
            self.assertFalse(integrations.readable(reader, scope))
            self.assertEqual(reader.read("daily_traffic", scope).rows, [])

    def test_the_board_shares_the_abos_shell(self):
        self.client.force_login(self.world.olive)
        response = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(response, "shell-sidebar")
        self.assertContains(response, "Analytics")
        self.assertNotContains(response, 'class="topbar"')
        self.assertNotContains(response, 'id="eraser"')
        self.assertNotContains(response, "Party Mode")
