import re
from datetime import UTC, datetime
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone
from psycopg.types.json import Jsonb

from apps.access.services import moab_domain_claims
from apps.moab import document_views, integrations
from apps.moab.boards.models import Pin
from apps.moab.integrations.query import Condition, Query, run
from apps.moab.read_models import staged, websites
from apps.outbox.models import OutboxMessage
from config.testkit import World

HOST = "moab.ci.jstem.io"
DOMAINS = {
    "finance": {"plaid", "quickbooks", "square"},
    "sales_marketing": {"analytics"},
    "operations": {
        "cpanel", "github", "godaddy", "homeassistant", "nodered", "porkbun", "prism",
        "proxmox", "render", "unifi_home", "websites",
    },
}
DEMO = {
    "analytics", "github", "godaddy", "nodered", "plaid", "porkbun", "prism",
    "quickbooks", "render", "unifi_home", "websites",
}


@override_settings(MOAB_HOST=HOST, ALLOWED_HOSTS=[HOST])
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
            cursor.execute("SELECT integration_key, rbac_domain, demo_owner_sub FROM collector_integration")
            self.assertEqual(set(cursor.fetchall()), {
                (key, domain, "moab-demo" if key in DEMO else None)
                for domain, keys in DOMAINS.items() for key in keys
            })
            cursor.execute("SELECT enabled, cadence_seconds FROM collector_integration WHERE integration_key = 'analytics'")
            self.assertEqual(cursor.fetchone(), (True, 120))
            cursor.execute("SELECT rbac_domain FROM facts_endpoint WHERE id = %s", (self.analytics_endpoint,))
            self.assertEqual(cursor.fetchone(), ("sales_marketing",))

    def test_owner_drawer_and_read_only_domain_claims(self):
        self.client.force_login(self.owner)
        response = self.client.get("/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]},
                         set().union(*DOMAINS.values()))
        claims = moab_domain_claims(self.owner)
        self.assertEqual(set(claims), {*DOMAINS, "human_resources", "customer_service"})
        self.assertTrue(all(set(verbs) == {"read"} and str(self.root.pk) in verbs["read"]
                            for verbs in claims.values()))
        for control in ("theme-item", "display-item", "settings-item", "help-item", "privacy-item", "kiosk-item"):
            self.assertContains(response, f'id="{control}"')

    def test_owner_can_select_and_read_every_source(self):
        self.client.force_login(self.owner)
        now = datetime(2026, 12, 17, tzinfo=UTC)
        fixtures = {
            ("proxmox", "cluster_member"): (
                "0:pve", {"name": "pve", "type": "node", "online": 1},
                [{"name": "pve", "type": "node", "online": 1}],
            ),
            ("analytics", "daily_traffic"): (
                "123:20261216",
                {"property_id": "123", "dimensions": {"date": "20261216"},
                 "metrics": {"sessions": 42, "totalUsers": 31}},
                [{"property_id": "123", "date": "20261216", "sessions": 42, "users": 31}],
            ),
            ("analytics", "top_page"): (
                "123:/pricing:0",
                {"property_id": "123", "dimensions": {"pagePath": "/pricing"},
                 "metrics": {"screenPageViews": 23}},
                [{"property_id": "123", "page": "/pricing", "views": 23}],
            ),
            ("analytics", "traffic_source"): (
                "123:google:organic:0",
                {"property_id": "123", "dimensions": {"sessionSource": "google", "sessionMedium": "organic"},
                 "metrics": {"sessions": 19}},
                [{"property_id": "123", "source": "google", "medium": "organic", "sessions": 19}],
            ),
            ("cpanel", "hosted_domain"): (
                "example.com", {"name": "example.com", "kind": "main"},
                [{"name": "example.com", "kind": "main"}],
            ),
            ("cpanel", "dns_record"): (
                "example.com:3",
                {"type": "record", "record_type": "MX", "dname_b64": "ZXhhbXBsZS5jb20u",
                 "data_b64": ["MTA=", "bWFpbC5leGFtcGxlLmNvbS4="], "ttl": 14400},
                [{"domain": "example.com", "type": "MX", "name": "@", "value": "mail.example.com",
                  "ttl": 14400, "priority": 10}],
            ),
            ("cpanel", "ssl_cert"): (
                "installed",
                {"id": "installed", "domain_is_configured": 1, "domains": ["example.com", "www.example.com"],
                 "issuer": {"organizationName": "Example CA"}, "not_after": 1798761600},
                [{"domain": domain, "issuer": "Example CA", "expires": "2027-01-01",
                  "days_to_expiry": 15, "expiry_window": "within_30"}
                 for domain in ("example.com", "www.example.com")],
            ),
            ("cpanel", "account_usage"): (
                "disk_usage", {"id": "disk_usage", "usage": 5, "maximum": 10},
                [{"id": "disk_usage", "usage": 5, "maximum": 10}],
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
            response = self.client.get("/", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            tiles = response.context["selector"]["integrations"]
            self.assertEqual({tile["state"] for tile in tiles}, {"ready"})
            scope = document_views.scope_for(self.owner)
            self.assertEqual({item["key"] for item in integrations.available(scope)}, set().union(*DOMAINS.values()))
            self.assertEqual(websites.read("http_status", scope).rows[0]["state"], "private-sentinel")
            for key, surface in staged.SURFACES.items():
                reader = integrations.get(key)
                domain = staged.DOMAINS.get(key, "operations")
                for entity, (dataset, _) in surface.items():
                    with self.subTest(source=key, entity=entity), connection.cursor() as cursor:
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
        self.client.force_login(self.owner)
        operations = frozenset({("operations", "read", self.root.pk)})
        with patch.object(staged.shared, "moab_read_grants", return_value=operations):
            response = self.client.get("/", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]},
                             DOMAINS["operations"])
            scope = document_views.scope_for(self.owner)
            reader = integrations.get("analytics")
            self.assertFalse(integrations.readable(reader, scope))
            self.assertEqual(reader.read("daily_traffic", scope).rows, [])

    @override_settings(AGORA_ISSUER="https://agora.ci.jstem.io",
                       SUITE_APPS='[{"id":"moab","origin":"https://moab.ci.jstem.io"},'
                                  '{"id":"canopy","origin":"https://canopy.ci.jstem.io"}]')
    def test_board_chrome_on_the_moab_door(self):
        self.client.force_login(self.owner)
        Pin.objects.create(owner_sub=str(self.owner.pk), kind=Pin.INTEGRATION,
                           title="Website status", sources=["websites"])
        response = self.client.get("/", HTTP_HOST=HOST, secure=True)
        self.assertContains(response, 'href="/settings"')
        for app in ("agora", "moab", "canopy"):
            href = f"https://{app}.ci.jstem.io/"
            self.assertContains(response, f'href="{href}" data-app-switcher data-app-id="{app}"')
            self.assertContains(response, f'class="src suite-destination" href="{href}"')
        self.assertContains(response, 'data-app-id="moab" aria-current="true"')
        self.assertContains(response, 'data-source="websites"')
        for key in ("eraser", "help-viewer-item", "help-overview-item"):
            self.assertContains(response, f'id="{key}"')
        for tile in response.context["selector"]["integrations"]:
            self.assertContains(response, f'/static/{tile["icon"]}')
        self.assertContains(self.client.get("/settings", HTTP_HOST=HOST), "Change password")

    def test_settings_password_change_preserves_board_session(self):
        self.client.force_login(self.owner)
        response = self.client.post("/settings/password/request", HTTP_HOST=HOST)
        self.assertEqual(response.json()["status"], "accepted")
        body = OutboxMessage.objects.latest("pk").body
        code = re.search(r"\b[A-Z2-9]{4}-[A-Z2-9]{4}\b", body).group()
        response = self.client.post("/settings/password/validate", {"code": code}, HTTP_HOST=HOST)
        self.assertEqual(response.json()["status"], "valid")
        password = "a brand new passphrase 77"
        response = self.client.post("/settings/password/complete", {
            "code": code, "new_password": password, "confirm_password": password,
        }, HTTP_HOST=HOST)
        self.assertEqual(response.json(), {"status": "ok", "message": "Your password has been changed."})
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.check_password(password))
        board = self.client.get("/", HTTP_HOST=HOST)
        self.assertEqual(board.status_code, 200)
        self.assertEqual(board.wsgi_request.user, self.owner)

    def test_eraser_position_persists(self):
        self.client.force_login(self.owner)
        position = {"x": 20.5, "y": 10}
        response = self.client.post("/preferences", {"values": {"eraser_position": position}},
                                    HTTP_HOST=HOST, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        response = self.client.get("/preferences", HTTP_HOST=HOST)
        self.assertEqual(response.json()["preferences"]["eraser_position"], position)

    def test_kiosk_catalog_and_direct_reads_are_demo_only(self):
        self.client.force_login(self.owner)
        self.client.post("/kiosk", {"enabled": True}, HTTP_HOST=HOST, content_type="application/json")
        pin = Pin.objects.create(owner_sub=str(self.owner.pk), kind=Pin.INTEGRATION, title="Private pin")
        self.client.post("/logout", HTTP_HOST=HOST)
        for step in ("request", "validate", "complete"):
            self.assertRedirects(self.client.post(f"/settings/password/{step}", HTTP_HOST=HOST),
                                 "/login", fetch_redirect_response=False)
        self.client.post("/kiosk/enter", HTTP_HOST=HOST)
        for step in ("request", "validate", "complete"):
            self.assertEqual(self.client.post(f"/settings/password/{step}", HTTP_HOST=HOST).status_code, 403)
        response = self.client.get("/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]}, DEMO)
        self.assertNotContains(response, 'id="settings-item"')
        self.assertNotContains(response, 'id="kiosk-item"')
        self.assertNotContains(response, "Private pin")
        self.assertNotContains(response, 'id="selector-suite"')
        self.assertEqual(self.client.get(f"/pins/{pin.pk}", HTTP_HOST=HOST).status_code, 404)

        scope = document_views.scope_for(response.wsgi_request.user)
        with patch.object(websites.shared, "moab_website_facts") as live:
            self.assertEqual(websites.read("http_status", scope).rows, list(websites.SAMPLE["http_status"]))
            live.assert_not_called()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET demo_owner_sub = 'somebody-else' WHERE integration_key = 'websites'")
        scope = document_views.scope_for(response.wsgi_request.user)
        self.assertFalse(integrations.readable(integrations.get("websites"), scope))
