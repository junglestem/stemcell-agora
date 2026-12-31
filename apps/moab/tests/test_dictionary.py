from dataclasses import replace
from unittest.mock import Mock, patch

from django.db import DatabaseError, connection, models
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps

from apps.access import services as access
from apps.accounts import services as accounts
from apps.core import checks, guides
from apps.moab import integrations
from apps.moab.services import deployment_dictionary_catalog
from config.testkit import World, member, user


class DictionaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        cls.owner = world.olive
        cls.viewer = user("dictionary-viewer@example.test")
        cls.admin = member(cls.owner, world.acme, "dictionary-admin@example.test",
                           (world.acme_root, "agora.tenant_admin"))
        with connection.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO collector_integration (integration_key, org_node_id, rbac_domain, enabled)
                VALUES (%s, %s, 'operational', %s)
            """, [(key, world.acme_root.pk, enabled) for key, enabled in
                  (("websites", True), ("github", True), ("plaid", True), ("quickbooks", True),
                   ("porkbun", False))])

    def test_two_tiers_share_the_url_and_read_only_declarations(self):
        url = "/help/data-dictionary/"
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.client.get("/help/schema/").status_code, 302)
        forbidden = Mock(side_effect=AssertionError("dictionary tried to read data"))
        with (
            patch.dict(integrations._registered),
            patch.object(integrations, "generate", forbidden),
        ):
            for key in ("websites", "github", "plaid", "quickbooks"):
                integrations.register(replace(
                    integrations.get(key), read=forbidden, read_query=forbidden, can_read=forbidden,
                ))
            for actor, full in ((self.viewer, False), (self.admin, False), (self.owner, True)):
                with self.subTest(full=full):
                    self.client.force_login(actor)
                    with CaptureQueriesContext(connection) as queries:
                        page = self.client.get(url, {"tier": "plain" if full else "full"})
                    self.assertContains(page, "ABOS data")
                    self.assertContains(page, "Websites")
                    self.assertContains(page, "GitHub")
                    self.assertContains(page, "Plaid")
                    self.assertContains(page, "QuickBooks")
                    body = page.content.decode().split("<main", 1)[1]
                    crumbs = body.split("</nav>", 1)[0]
                    self.assertRegex(crumbs, r'aria-label="Breadcrumb">/\s*<a')
                    self.assertLess(body.index("ABOS data"), body.index("Websites"))
                    self.assertNotIn("Porkbun", body)
                    self.assertNotIn("porkbun", body)
                    self.assertNotIn("<h2>Render</h2>", body)
                    self.assertEqual("tenancy.OrgNode" in body, full)
                    self.assertEqual("<code>verdict</code>" in body, full)
                    self.assertEqual("Website health" in body, not full)
                    self.assertEqual("Bank accounts" in body, not full)
                    self.assertEqual("Invoices" in body, not full)
                    self.assertEqual("account_id" in body, full)
                    if not full:
                        self.assertIn("Invoice number", body)
                        self.assertIn("Current balance", body)
                        self.assertNotIn("account_id", body)
                        self.assertNotIn("No entries listed", body.split("<h2>Plaid</h2>", 1)[1].split("<h2>", 1)[0])
                        self.assertNotIn("No entries listed", body.split("<h2>QuickBooks</h2>", 1)[1].split("<h2>", 1)[0])
                    self.assertIn("private", page["Cache-Control"])
                    self.assertIn("no-store", page["Cache-Control"])
                    self.assertFalse(any("staged_fact" in q["sql"] or "observation" in q["sql"] for q in queries))
                    self.assertRedirects(self.client.get("/help/schema/"), url, status_code=301,
                                         fetch_redirect_response=False)
        forbidden.assert_not_called()

    def test_guide_and_restricted_routes_in_both_deployments(self):
        guide = "/help/user-guide/"
        technical_routes = ("/help/dashboard-examples/", "/help/component-library/")
        for urlconf in ("config.urls", "config.client_urls"):
            with self.subTest(urlconf=urlconf), override_settings(ROOT_URLCONF=urlconf):
                self.client.force_login(self.viewer)
                plain = self.client.get(guide)
                self.assertContains(plain, "<h1>User Guide</h1>")
                for route in technical_routes:
                    self.assertNotContains(plain, route)
                    self.assertEqual(self.client.get(route, HTTP_HX_REQUEST="true").status_code, 404)
                self.client.force_login(self.admin)
                for route in technical_routes:
                    self.assertEqual(self.client.get(route).status_code, 404)
                self.client.force_login(self.owner)
                for route in technical_routes:
                    self.assertEqual(self.client.get(route).status_code, 200)
                owner = self.client.get(guide)
                if urlconf == "config.urls":
                    self.assertContains(owner, "<h1>System Guide</h1>")
                    for label in ("Floorplans", "Wiki"):
                        self.assertContains(owner, f'aria-disabled="true">{label}</span>')
                    for route in ("floorplans", "wiki"):
                        self.assertEqual(self.client.get(f"/help/{route}/").status_code, 404)
                    for route in (*technical_routes, "/configure/style-guide/", "/help/data-dictionary/", "/help/schema-maps/"):
                        self.assertContains(owner, f'href="{route}"')
                else:
                    self.assertNotContains(owner, "System Guide")
                    self.assertNotContains(self.client.get("/help/data-dictionary/"), "ABOS data")

    def test_live_catalog_collisions_sparse_fields_and_empty_product_inventory(self):
        field = integrations.Field("fixture_field", "string", "Technical prose", plain_label="Fixture field")
        entity = integrations.Entity("fixture_dataset", "Technical prose", (field,), plain_label="Fixture dataset")
        bare = integrations.Entity(
            "bare_dataset", "Technical prose",
            (integrations.Field("hidden_field", "string", "Technical prose"),),
            plain_label="Bare dataset",
        )
        schema = integrations.Schema((entity, bare))
        with patch.dict(integrations._registered), patch.object(guides.apps, "get_models", return_value=[]):
            for key in ("websites", "github", "plaid", "quickbooks"):
                integrations.register(replace(integrations.get(key), schema=schema))
            catalog = deployment_dictionary_catalog()
            full = guides.dictionary_sections(catalog, full=True)
            self.assertEqual(full[0]["entries"], [])
            keys = {item["entries"][0]["fields"][0]["technical"]["key"] for item in full[1:]}
            self.assertEqual(len(keys), 4)
            self.client.force_login(self.viewer)
            page = self.client.get("/help/data-dictionary/")
            body = page.content.decode()
            self.assertContains(page, "Fixture dataset", count=8)
            self.assertContains(page, "Fixture field", count=4)
            self.assertContains(page, "Bare dataset", count=8)
            self.assertNotContains(page, "fixture_field")
            self.assertNotContains(page, "hidden_field")
            self.assertNotContains(page, "Technical prose")
            self.assertNotIn("plain_label", str(schema.describe()))
            empty = body.split("Bare dataset", 1)[1].split("</section>", 1)[0]
            self.assertIn("<th scope=\"col\">Field</th>", empty)
            self.assertIn("empty-state-cell", empty)
            self.assertIn("No fields listed", empty)
            self.assertLess(empty.index("<th scope=\"col\">Field</th>"), empty.index("No fields listed"))
            self.assertLess(empty.index("No fields listed"), empty.index("</table>"))


    def test_live_product_model_and_empty_or_unavailable_integration_catalog(self):
        self.client.force_login(self.viewer)
        url = "/help/data-dictionary/"
        self.assertNotContains(self.client.get(url), "Fixture record")
        with isolate_apps():
            class FixtureRecord(models.Model):
                __module__ = "apps.core.tests"
                internal_code = models.CharField(max_length=10, help_text="Technical wording.")
                plain_label = "Fixture record"
                field_documentation = {"internal_code": {"plain_label": "Record name"}}

                class Meta:
                    app_label = "core"

        with patch.object(guides.apps, "get_models", return_value=[FixtureRecord]), patch(
            "apps.commondata.services.enabled_deployment_integration_keys", return_value=frozenset(),
        ) as enabled:
            response = self.client.get(url)
            self.assertContains(response, "Fixture record")
            self.assertContains(response, "Record name")
            self.assertNotContains(response, "internal_code")
            self.assertNotContains(response, "Technical wording.")
            self.assertNotContains(response, "<h2>Websites</h2>")
            self.assertEqual(checks.dictionary_metadata(), [])
            with patch.dict(FixtureRecord.field_documentation, missing={"plain_label": "Missing"}):
                self.assertEqual([error.id for error in checks.dictionary_metadata()], ["core.E002"])
            enabled.side_effect = DatabaseError("Fixture catalog failure")
            response = self.client.get(url)
            self.assertContains(response, "Integration information is temporarily unavailable.")
            self.assertContains(response, "Fixture record")
            self.assertNotContains(response, "Fixture catalog failure")


    def test_inactive_session_cannot_read_help(self):
        self.client.force_login(self.viewer)
        accounts.set_active(self.viewer, False)
        for route in ("/help/user-guide/", "/help/data-dictionary/", "/help/schema/"):
            self.assertEqual(self.client.get(route).status_code, 302)


class SchemaMapsTests(TestCase):
    url = "/help/schema-maps/"

    @classmethod
    def setUpTestData(cls):
        world = World()
        cls.owner = world.olive
        cls.tenant = world.acme
        cls.root = world.acme_root
        cls.viewer = user("schema-viewer@example.test")
        cls.admin = member(cls.owner, cls.tenant, "schema-admin@example.test",
                           (cls.root, "agora.tenant_admin"))
        with connection.cursor() as cursor:
            cursor.executemany("""
                INSERT INTO collector_integration
                    (integration_key, org_node_id, rbac_domain, enabled)
                VALUES (%s, %s, 'operational', %s)
            """, [(key, cls.root.pk, enabled) for key, enabled in
                  (("websites", True), ("github", False))])

    def test_direct_route_and_guide_in_both_deployments(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        for urlconf in ("config.urls", "config.client_urls"):
            with self.subTest(urlconf=urlconf), override_settings(ROOT_URLCONF=urlconf):
                for actor, full in ((self.owner, True), (self.admin, False), (self.viewer, False)):
                    self.client.force_login(actor)
                    page = self.client.get(self.url, {"tier": "plain" if full else "full"},
                                           HTTP_HX_REQUEST="true")
                    self.assertContains(page, "<h1>Schema maps</h1>")
                    self.assertEqual(b"tenancy.OrgNode.tenant" in page.content, full)
                    self.assertContains(page, "<h2>Websites</h2>", count=int(full))
                    self.assertNotContains(page, "<h2>GitHub</h2>")
                    self.assertIn("no-store", page["Cache-Control"])
                    self.assertIn("private", page["Cache-Control"])
                    self.assertContains(self.client.get("/help/user-guide/"), f'href="{self.url}"')
                    self.assertEqual(self.client.get(self.url + "download/").status_code, 404)
        accounts.set_active(self.viewer, False)
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_edges_and_declaration_refresh(self):
        source = integrations.Entity("sample_source", "Technical source", (
            integrations.Field("pointer", "string", "Technical pointer", ref="sample_target.identity",
                               plain_label="Pointer", plain_description="The source points to its destination."),
            integrations.Field("hidden", "string", "Technical hidden field"),
            integrations.Field("identity", "string", "Unrelated identity"),
        ), plain_label="Source records")
        target = integrations.Entity("sample_target", "Technical target", (
            integrations.Field("identity", "string", "Technical identity", plain_label="Record identity"),
        ), plain_label="Target records")
        relation = integrations.Relationship(
            "sample_target.identity", "sample_source", "Reverse derivation", "Targets produce source records.",
        )
        hidden = integrations.Relationship(
            "sample_source.hidden", "sample_target.identity", "Private relationship", "Withheld gloss.",
        )
        schema = integrations.Schema((source, target), (relation, relation, hidden))
        grants = frozenset({("*", "read", self.root.pk)})
        with patch.dict(integrations._registered), patch(
            "apps.commondata.services.moab_read_grants", return_value=grants,
        ) as scope:
            original = integrations.get("websites")
            integrations.register(replace(original, schema=schema))
            self.client.force_login(self.owner)
            full = self.client.get(self.url)
            self.assertContains(full, "<code>sample_source.pointer</code> → <code>sample_target.identity</code>")
            self.assertContains(full, "<code>sample_target.identity</code> → <code>sample_source</code> (Derivation)")
            self.assertContains(full, "Reverse derivation", count=1)
            self.assertContains(full, "Private relationship")
            self.assertNotContains(full, "sample_source.identity")
            self.assertNotContains(full, "sample_target.identity</code> → <code>sample_source.pointer")
            self.client.force_login(self.viewer)
            plain = self.client.get(self.url)
            self.assertContains(plain, "The source points to its destination.")
            self.assertContains(plain, "Targets produce source records.", count=1)
            for text in ("sample_source", "sample_target", "Technical source", "Withheld gloss"):
                self.assertNotContains(plain, text)
            updated = replace(source, description="Updated technical source", plain_description="Updated source gloss")
            integrations.register(replace(original, schema=replace(schema, entities=(updated, target))))
            self.assertContains(self.client.get(self.url), "Updated source gloss")
            scope.return_value = frozenset()
            self.assertNotContains(self.client.get(self.url), "Source records")
            self.client.force_login(self.owner)
            self.assertContains(self.client.get(self.url), "Updated technical source")


    def test_ended_membership_recomputes_source_scope(self):
        self.client.force_login(self.admin)
        with patch("apps.commondata.services.access.integration_department_claims",
                   return_value={"*": {"read": [str(self.root.pk)]}}):
            self.assertContains(self.client.get(self.url), "Website health")
        access.end_membership(self.owner, self.tenant, self.admin)
        page = self.client.get(self.url)
        self.assertContains(page, "<h1>Schema maps</h1>")
        self.assertNotContains(page, "Website health")

    def test_empty_and_unavailable_projection(self):
        self.client.force_login(self.viewer)
        with patch.object(guides.apps, "get_models", return_value=[]), patch(
            "apps.commondata.services.moab_read_grants", return_value=frozenset(),
        ) as scope:
            self.assertContains(self.client.get(self.url), "No information listed")
            scope.side_effect = DatabaseError("Fixture catalog failure")
            response = self.client.get(self.url)
            self.assertContains(response, "Integration information is temporarily unavailable.")
            self.assertNotContains(response, "Fixture catalog failure")
