from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.access.services import moab_domain_claims
from apps.moab import document_views, integrations
from apps.moab.boards.models import Pin
from apps.moab.read_models import websites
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

    @override_settings(SUITE_APPS='[{"id":"moab","origin":"https://moab.ci.jstem.io"},'
                                  '{"id":"canopy","origin":"https://canopy.ci.jstem.io"}]')
    def test_board_chrome_on_the_moab_door(self):
        self.client.force_login(self.owner)
        Pin.objects.create(owner_sub=str(self.owner.pk), kind=Pin.INTEGRATION,
                           title="Website status", sources=["websites"])
        response = self.client.get("/", HTTP_HOST=HOST)
        self.assertContains(response, 'href="/settings"')
        self.assertContains(response, 'data-app-id="moab" aria-current="true"')
        self.assertContains(response, 'class="src suite-destination" href="https://canopy.ci.jstem.io/"')
        self.assertContains(response, 'data-source="websites"')
        for key in ("eraser", "help-viewer-item", "help-overview-item"):
            self.assertContains(response, f'id="{key}"')
        for tile in response.context["selector"]["integrations"]:
            self.assertContains(response, f'/static/{tile["icon"]}')
        self.assertContains(self.client.get("/settings", HTTP_HOST=HOST), "Change password")

    def test_kiosk_catalog_and_direct_reads_are_demo_only(self):
        self.client.force_login(self.owner)
        self.client.post("/kiosk", {"enabled": True}, HTTP_HOST=HOST, content_type="application/json")
        pin = Pin.objects.create(owner_sub=str(self.owner.pk), kind=Pin.INTEGRATION, title="Private pin")
        self.client.post("/logout", HTTP_HOST=HOST)
        self.client.post("/kiosk/enter", HTTP_HOST=HOST)
        response = self.client.get("/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        self.assertEqual({tile["key"] for tile in response.context["selector"]["integrations"]}, DEMO)
        self.assertNotContains(response, 'id="settings-item"')
        self.assertNotContains(response, 'id="kiosk-item"')
        self.assertNotContains(response, "Private pin")
        self.assertEqual(self.client.get(f"/pins/{pin.pk}", HTTP_HOST=HOST).status_code, 404)

        scope = document_views.scope_for(response.wsgi_request.user)
        with patch.object(websites.shared, "moab_website_facts") as live:
            self.assertEqual(websites.read("http_status", scope).rows, list(websites.SAMPLE["http_status"]))
            live.assert_not_called()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET demo_owner_sub = 'somebody-else' WHERE integration_key = 'websites'")
        scope = document_views.scope_for(response.wsgi_request.user)
        self.assertFalse(integrations.readable(integrations.get("websites"), scope))
