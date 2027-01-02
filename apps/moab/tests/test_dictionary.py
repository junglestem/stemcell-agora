import re
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from lxml import html

from apps.access import services as access
from apps.accounts import services as accounts
from apps.core.guides import schema_dictionary
from apps.moab import integrations
from apps.moab.integrations.schema import Origin, OriginKind
from apps.moab.read_models import staged
from apps.moab.services import deployment_dictionary_catalog
from config.testkit import World, member
from tools.refresh_wiki_provenance import SECTION_INPUTS, git, source_stamp


class WikiTests(TestCase):
    pages = {
        "Data Dictionary": "/help/wiki/data-dictionary/",
        "Schema": "/help/wiki/schema/",
        "Projections": "/help/wiki/projections/",
        "Component Library": "/help/wiki/component-library/",
        "Dashboard Examples": "/help/wiki/dashboard-examples/",
        "Style Guide": "/help/wiki/style-guide/",
    }
    floorplan_url = "/help/wiki/floorplan/"
    legacy_routes = (
        "/help/data-dictionary/", "/help/schema-maps/", "/help/schema/",
        "/help/component-library/", "/help/dashboard-examples/", "/configure/style-guide/",
    )

    @classmethod
    def setUpTestData(cls):
        world = World()
        cls.tenant, cls.owner = world.acme, world.olive
        cls.tenant.slug = "junglestem"
        cls.tenant.save(update_fields=["slug"])
        cls.admin = member(cls.owner, cls.tenant, "wiki-admin@example.test",
                           (world.acme_root, "agora.tenant_admin"))
        cls.viewer = member(cls.owner, cls.tenant, "wiki-viewer@example.test")
        _, cls.other_owner, _ = world.second_tenant()
        with connection.cursor() as cursor:
            cursor.execute("""
                INSERT INTO collector_integration (integration_key, org_node_id, rbac_domain, enabled)
                VALUES ('porkbun', %s, 'operational', false)
            """, [world.acme_root.pk])

    def assert_help_menu(self, response, *, wiki=False):
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.content)
        links = page.xpath('//details[summary[@title="Get Help"]]//a')
        labels = ["User Guide", "Runbooks", "Privacy Policy"]
        if wiki:
            labels.append("Wiki")
        self.assertEqual([link.text_content().strip() for link in links], labels)
        self.assertEqual(links[2].get("target"), "_blank")
        self.assertEqual(links[2].get("href"), "https://junglestem.com/privacy-policy/")
        main, = page.xpath("//main")
        self.assertEqual(main.text_content().strip(), "User Guide")
        self.assertFalse(main.xpath(".//a"))
        if not wiki:
            self.assertNotContains(response, "/help/wiki/")

    def test_wiki_index_and_help_for_the_junglestem_owner(self):
        self.client.force_login(self.owner)
        self.assert_help_menu(self.client.get("/help/user-guide/"), wiki=True)
        index = self.client.get("/help/wiki/")
        self.assertContains(index, "<h1>Wiki Index</h1>")
        page = html.fromstring(index.content)
        self.assertFalse(page.xpath("//main//table"))
        self.assertEqual(len(page.xpath('//ul[@class="wiki-document-list"]/li')), 7)
        for title, url in self.pages.items():
            row, = page.xpath('//ul[@class="wiki-document-list"]/li[a[@href=$url]]', url=url)
            stamp, = row.xpath('./span[following-sibling::a]/time')
            document = html.fromstring(self.client.get(url).content)
            header, = document.xpath('//main/h1[.=$title]/following-sibling::p[1]//time', title=title)
            self.assertEqual(header.get("datetime"), stamp.get("datetime"))
            self.assertEqual(header.getparent().text_content(), stamp.getparent().text_content())
        self.assertRedirects(self.client.get("/help/schema/"), self.pages["Data Dictionary"],
                             status_code=301, fetch_redirect_response=False)

    def test_floorplan_serves_standalone_export_with_provenance_in_index(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.floorplan_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
        self.assertIn("no-store", response["Cache-Control"])
        artifact = b"".join(response.streaming_content)
        self.assertTrue(artifact.startswith(b"<!doctype html>"))
        self.assertIn(b'data-floorplan-policy="export"', artifact)
        self.assertIn(b"window.FLOORPLAN = ", artifact)

        index = html.fromstring(self.client.get("/help/wiki/").content)
        line, = index.xpath('//ul[@class="wiki-document-list"]/li[a[@href=$url]]', url=self.floorplan_url)
        stamp, = line.xpath('.//time[@data-local="iso-seconds"]')
        generated_at = stamp.get("datetime")
        self.assertIn(f'"generatedAt":"{generated_at}"'.encode(), artifact)
        self.assertEqual(line.xpath(".//strong/text()"), ["Updated"])
        commit, = line.xpath(".//code/text()")
        self.assertRegex(commit, r"^[0-9a-f]{7}$")
        self.assertIn(f'"head":"{commit}'.encode(), artifact)

    def test_source_change_and_missing_stamp_in_both_placements(self):
        self.client.force_login(self.owner)
        url = self.pages["Data Dictionary"]

        def rendered_stamps(stamp):
            sections = {"dictionary": stamp} if stamp else {}
            with patch("apps.core.wiki_provenance.wiki_provenance", return_value={"sections": sections}):
                index = html.fromstring(self.client.get("/help/wiki/").content)
                doc = html.fromstring(self.client.get(url).content)
            return (
                index.xpath('//ul[@class="wiki-document-list"]/li[a[@href=$url]]//time/@datetime', url=url),
                doc.xpath('//main/h1/following-sibling::p[1]//time/@datetime'),
            )

        with TemporaryDirectory() as workspace:
            root = Path(workspace)
            git(root, "init", "-q")
            git(root, "config", "user.name", "Wiki test")
            git(root, "config", "user.email", "wiki@example.test")
            path = "apps/core/guides.py"
            (root / path).parent.mkdir(parents=True)
            paths = SECTION_INPUTS["dictionary"]

            def commit(filename, contents, timestamp):
                (root / filename).write_text(contents)
                git(root, "add", filename)
                git(root, "-c", f"core.hooksPath={root / 'no-hooks'}", "commit",
                    "-q", "--date", timestamp, "-m", contents)

            with patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2026-12-01T12:00:00+00:00"}):
                commit(path, "initial", "2026-12-01T12:00:00+00:00")
            initial = source_stamp(root, paths)
            self.assertEqual(rendered_stamps(initial), ([initial["generated_at"]],) * 2)

            with patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2026-12-02T12:00:00+00:00"}):
                commit("unrelated.txt", "unrelated", "2026-12-02T12:00:00+00:00")
            self.assertEqual(rendered_stamps(source_stamp(root, paths)), ([initial["generated_at"]],) * 2)

            with patch.dict("os.environ", {"GIT_COMMITTER_DATE": "2026-12-03T12:00:00+00:00"}):
                commit(path, "update source", "2026-12-03T12:00:00+00:00")
            updated = source_stamp(root, paths)
            self.assertGreater(updated["generated_at"], initial["generated_at"])
            self.assertEqual(rendered_stamps(updated), ([updated["generated_at"]],) * 2)

        self.assertEqual(rendered_stamps(None), ([], []))

    def test_anonymous_cannot_open_projections(self):
        self.assertEqual(self.client.get(self.pages["Projections"]).status_code, 404)

    def test_anonymous_cannot_open_floorplan(self):
        self.assertEqual(self.client.get(self.floorplan_url).status_code, 404)

    def assert_wiki_hidden(self):
        self.assert_help_menu(self.client.get("/help/user-guide/"))
        for url in ("/help/wiki/", self.floorplan_url, *self.pages.values(), *self.legacy_routes):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 404)

    def test_wiki_hidden_from_admin_and_viewer(self):
        for actor in (self.admin, self.viewer):
            self.client.force_login(actor)
            self.assert_wiki_hidden()

    def test_owner_of_a_different_tenant_cannot_open_the_wiki(self):
        access.invite_member(self.owner, self.tenant, self.other_owner.email, self.other_owner.name)
        self.client.force_login(self.other_owner)
        self.assert_wiki_hidden()

    def test_wiki_hidden_from_other_tenants(self):
        self.tenant.slug = "acme"
        self.tenant.save(update_fields=["slug"])
        self.client.force_login(self.owner)
        self.assert_wiki_hidden()

    @override_settings(ROOT_URLCONF="config.client_urls")
    def test_wiki_hidden_on_client_urlconf(self):
        self.client.force_login(self.owner)
        self.assert_wiki_hidden()

    def test_inactive_session_cannot_read_help(self):
        self.client.force_login(self.owner)
        accounts.set_active(self.owner, False)
        for url in ("/help/user-guide/", "/help/wiki/", *self.pages.values(), *self.legacy_routes):
            self.assertEqual(self.client.get(url).status_code, 404 if url == self.pages["Projections"] else 302)

    def test_both_metadata_pages_show_disabled_api_declarations_without_reading_data(self):
        forbidden = Mock(side_effect=AssertionError("Wiki tried to read integration data"))
        self.client.force_login(self.owner)
        with patch.dict(integrations._registered), patch.object(integrations, "generate", forbidden):
            original = integrations.get("porkbun")
            integrations.register(replace(original, read=forbidden, read_query=forbidden, can_read=forbidden))
            for title in ("Data Dictionary", "Schema"):
                with self.subTest(title=title), CaptureQueriesContext(connection) as queries:
                    page = self.client.get(self.pages[title])
                    self.assertContains(page, "tenancy.OrgNode")
                    self.assertContains(page, "<h3>Porkbun</h3>")
                    self.assertTrue(original.schema.entities)
                    self.assertContains(page, original.schema.entities[0].name)
                    self.assertIn("private", page["Cache-Control"])
                    self.assertIn("no-store", page["Cache-Control"])
                    self.assertFalse(any("staged_fact" in q["sql"] or "observation" in q["sql"] for q in queries))
        forbidden.assert_not_called()

    def test_schema_diagram_matches_registry_and_text_relationships(self):
        self.client.force_login(self.owner)
        url = self.pages["Schema"]
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.content)
        abos, integration = page.xpath("//main/section")
        self.assertEqual(abos.findtext("h2"), "Agora Business Operating System (ABOS)")
        self.assertEqual(integration.findtext("h2"), "Application Integrations")
        stage, first_text_section = abos[1:3]
        diagram, = stage.xpath('.//svg[@class="schema-diagram-canvas"]')
        self.assertIsNotNone(first_text_section.find("h3"))
        self.assertFalse(integration.xpath('.//svg[@class="schema-diagram-canvas"]'))
        self.assertFalse(page.xpath("//main//*[@download]"))
        self.assertNotIn("Content-Disposition", response)

        registry = {row["label"]: row for row in schema_dictionary(documentation=True)}
        self.assertEqual(diagram.xpath(".//*[@data-model]/@data-model"), list(registry))
        for box in diagram.xpath(".//*[@data-model]"):
            label = box.get("data-model")
            expected = [label]
            for field in registry[label]["fields"]:
                expected.extend((
                    field["name"], field["kind"],
                    " ".join(key for key, applies in (
                        ("PK", field["primary_key"]),
                        ("FK", field["kind"] in ("ForeignKey", "OneToOneField")),
                    ) if applies),
                ))
            self.assertEqual([text.text or "" for text in box.findall("text")], expected)

        for group in diagram.xpath('.//g[@class="schema-diagram-group"]'):
            boxes = group.xpath('.//rect[@class="schema-diagram-box"]')
            self.assertEqual(len({box.get("x") for box in boxes}), min(2, len(boxes)))

        connectors = diagram.xpath(".//*[@data-kind]")
        rendered = [
            (edge.get("data-source"), edge.get("data-target"), edge.findtext("text"))
            for edge in connectors
        ]
        expected_edges = [
            (f"{label}.{field['name']}", ".".join(filter(None, (field["related"], field["target_field"]))),
             field["kind"])
            for label, row in registry.items() for field in row["fields"]
            if field["related"] in registry
        ]
        self.assertEqual(rendered, list(dict.fromkeys(expected_edges)))
        for connector in connectors:
            model, field_name = connector.get("data-source").rsplit(".", 1)
            field = next(field for field in registry[model]["fields"] if field["name"] == field_name)
            self.assertEqual(connector.get("data-kind"), field["kind"])
            path = connector.find("path")
            if field["kind"] == "ManyToManyField":
                start, end = "zero-many", "zero-many"
            else:
                start = "zero-one" if field["unique"] else "zero-many"
                end = "zero-one" if field["null"] else "one"
            self.assertEqual(path.get("marker-start"), f"url(#schema-diagram-{start})")
            self.assertEqual(path.get("marker-end"), f"url(#schema-diagram-{end})")
        text_edges = [
            (link["source"], link["target"], link["kind"])
            for section in response.context["sections"][0]["sections"]
            for entry in section["entries"] for link in entry["links"]
        ]
        self.assertEqual(Counter(rendered), Counter(text_edges))
        self.assertEqual(Counter(kind for _, _, kind in rendered), Counter(kind for _, _, kind in text_edges))

        svg_markup = re.compile(rb'<svg[^>]+aria-labelledby="schema-diagram-title.*?</svg>', re.S)
        self.assertEqual(svg_markup.search(response.content)[0], svg_markup.search(self.client.get(url).content)[0])
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_catalog_groups_include_every_integration_in_stable_display_order(self):
        catalog = sorted(deployment_dictionary_catalog(), key=lambda item: item.display_name.casefold())
        expected = [(integration.key, integration.display_name) for integration in catalog]
        self.assertTrue(expected)
        self.client.force_login(self.owner)
        for title in ("Data Dictionary", "Schema", "Projections"):
            with self.subTest(title=title):
                response = self.client.get(self.pages[title])
                self.assertEqual(response.status_code, 200)
                abos, integrations_group = response.context["sections"]
                self.assertEqual(abos["label"], "Agora Business Operating System (ABOS)")
                self.assertEqual(integrations_group["label"], "Application Integrations")
                self.assertEqual(
                    [(section["key"], section["label"]) for section in integrations_group["sections"]],
                    expected,
                )
                self.assertEqual(bool(abos["sections"]), title != "Projections")

    def test_unavailable_catalog_keeps_abos_metadata(self):
        self.client.force_login(self.owner)
        with patch.object(integrations, "catalog", side_effect=DatabaseError("Fixture catalog failure")):
            for title in ("Data Dictionary", "Schema"):
                response = self.client.get(self.pages[title])
                self.assertContains(response, "Integration information is temporarily unavailable.")
                self.assertContains(response, "tenancy.OrgNode")
                self.assertNotContains(response, "Fixture catalog failure")

    def test_projections_render_every_declared_origin(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.pages["Projections"])
        self.assertContains(response, "<h1>Projections</h1>")
        page = html.fromstring(response.content)
        for key, surfaces in staged.CATALOG_SURFACES.items():
            entities = {entity.name: entity for entity in integrations.get(key).schema.entities}
            self.assertEqual(set(entities), set(surfaces))
            for name, (_, spec) in surfaces.items():
                self.assertEqual(
                    {field.name for field in entities[name].fields},
                    {"source_record", *(field.name for field, _ in staged._fields(spec))},
                )
        for integration in integrations.catalog():
            for entity in integration.schema.entities:
                if not entity.dataset:
                    continue
                with self.subTest(integration=integration.key, projection=entity.name):
                    rows = page.xpath("//section[@id=$projection]//tbody/tr", projection=f"{integration.key}-{entity.name}")
                    displayed = {
                        row.findtext("th/code"): tuple(cell.text_content() for cell in row.findall("td"))
                        for row in rows
                    }
                    self.assertEqual(displayed, {
                        field.name: (field.origin.kind, field.origin.detail) if field.origin else ("source", field.name)
                        for field in entity.fields
                    })
        self.assertContains(response, "Days from DueDate to the current UTC date")
        self.assertContains(response, "<td>bookkeeping</td>")
        self.assertContains(response, "<td><code>MetaData.LastUpdatedTime</code></td>")

    def test_dictionary_renders_quickbooks_invoice_due_date_definition(self):
        expected = "`DueDate` supplies this projection. Date payment is due on the invoice."
        schema = integrations.get("quickbooks").schema.describe()
        invoice = next(entity for entity in schema["entities"] if entity["name"] == "invoice")
        due_date = next(field for field in invoice["fields"] if field["name"] == "due_date")
        self.assertEqual(due_date["description"], expected)

        self.client.force_login(self.owner)
        response = self.client.get(self.pages["Data Dictionary"])
        self.assertEqual(response.status_code, 200)
        descriptions = html.fromstring(response.content).xpath(
            '//section[h3="QuickBooks"]//table[@aria-label="invoice fields"]'
            '//tr[th/code="due_date"]/td[last()]/text()'
        )
        # The deployment Dictionary lists both QuickBooks keys under the same display name.
        self.assertEqual(descriptions, [expected, expected])

    def test_dictionary_renders_analytics_report_vocabulary(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.pages["Data Dictionary"])
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.content)
        for entity, field, term in (
            ("top_page", "views", "Views counts page and screen views"),
            ("event", "count", "Event count is the number of times"),
            ("traffic_source", "sessions", "Sessions recorded by GA4"),
            ("traffic_source", "source", "Direct and Organic Social"),
            ("daily_traffic", "users", "Total users counts distinct users"),
        ):
            with self.subTest(entity=entity, field=field):
                descriptions = page.xpath(
                    '//table[@aria-label=$table]//tr[th/code=$field]/td[last()]/text()',
                    table=f"{entity} fields", field=field,
                )
                self.assertEqual(len(descriptions), 1)
                self.assertIn(term, descriptions[0])

    def test_dictionary_renders_unifi_pack_definitions(self):
        integration = integrations.get("unifi_home")
        expected = {
            (entity["name"], field["name"]): field["description"]
            for entity in integration.schema.describe()["entities"]
            for field in entity["fields"]
        }

        self.client.force_login(self.owner)
        response = self.client.get(self.pages["Data Dictionary"])
        self.assertEqual(response.status_code, 200)
        page = html.fromstring(response.content)
        sections = page.xpath("//section[h3=$label]", label=integration.display_name)
        self.assertEqual(len(sections), 1)
        displayed = {
            (table.get("aria-label").removesuffix(" fields"), row.findtext("th/code")):
                row.findall("td")[-1].text_content()
            for table in sections[0].xpath(".//table")
            for row in table.xpath("./tbody/tr")
        }
        self.assertEqual(displayed, expected)
        self.assertIn("Client Devices connection filter", displayed["client", "is_wired"])
        self.assertIn("All Network Health", displayed["site_health", "status"])
        self.assertIn("System Uptime", displayed["device_statistics", "uptime_seconds"])

    def test_projection_fixture_and_technical_dictionary_description(self):
        entity = integrations.Entity("fixture_projection", "Fixture projection", (
            integrations.Field("score", "integer", "Technical score description",
                               origin=Origin(OriginKind.DERIVED, "Double the score.")),
            integrations.Field("team", "string", "Team description",
                               origin=Origin(OriginKind.LOOKUP, "teams.name")),
            integrations.Field("title", "string", "Title description",
                               origin=Origin(OriginKind.FALLBACK, "headline → subject → empty string")),
            integrations.Field("updated_at", "string", "Last update time",
                               origin=Origin(OriginKind.RENAMED, "MetaData.LastUpdatedTime")),
            integrations.Field("source_record", "string", "Staged source record",
                               origin=Origin(OriginKind.BOOKKEEPING, "Original staged source record")),
            integrations.Field("id", "string", "Source identifier"),
        ), dataset="fixture_dataset")
        self.client.force_login(self.owner)
        with patch.dict(integrations._registered):
            original = integrations.get("websites")
            integrations.register(replace(original, schema=integrations.Schema((entity,))))
            projections = self.client.get(self.pages["Projections"])
            self.assertContains(projections, "<code>fixture_dataset</code>")
            for field in entity.fields:
                if field.origin:
                    self.assertContains(projections, f"<td>{field.origin.kind}</td>")
                    detail = field.origin.detail
                    if field.origin.kind == OriginKind.RENAMED:
                        detail = f"<code>{detail}</code>"
                    self.assertContains(projections, f"<td>{detail}</td>")
            dictionary = self.client.get(self.pages["Data Dictionary"])
            self.assertContains(dictionary, "<h3><code>tenancy.OrgNode</code></h3>")
            self.assertContains(dictionary, "Technical score description")

            page = html.fromstring(dictionary.content)
            rows = page.xpath('//table[@aria-label="fixture_projection fields"]//th[@scope="row"]')
            displayed = {
                row.findtext("code"): [
                    (tag.findtext("strong"), tag.find("strong").tail.strip())
                    for tag in row.xpath('./span[@class="provenance-tag"]')
                ]
                for row in rows
            }
            self.assertEqual(displayed, {
                field.name: [(field.origin.kind, field.origin.detail)] if field.origin else []
                for field in entity.fields
            })

    def test_edges_and_declaration_refresh(self):
        source = integrations.Entity("sample_source", "Technical source", (
            integrations.Field("pointer", "string", "Technical pointer", ref="sample_target.identity"),
            integrations.Field("hidden", "string", "Technical hidden field"),
            integrations.Field("identity", "string", "Unrelated identity"),
        ))
        target = integrations.Entity("sample_target", "Technical target", (
            integrations.Field("identity", "string", "Technical identity"),
        ))
        relation = integrations.Relationship(
            "sample_target.identity", "sample_source", "Reverse derivation",
        )
        hidden = integrations.Relationship(
            "sample_source.hidden", "sample_target.identity", "Private relationship",
        )
        schema = integrations.Schema((source, target), (relation, relation, hidden))
        with patch.dict(integrations._registered):
            original = integrations.get("websites")
            integrations.register(replace(original, schema=schema))
            self.client.force_login(self.owner)
            full = self.client.get("/help/wiki/schema/")
            self.assertContains(full, "<code>sample_source.pointer</code> → <code>sample_target.identity</code>")
            self.assertContains(full, "<code>sample_target.identity</code> → <code>sample_source</code> (Derivation)")
            self.assertContains(full, "Reverse derivation", count=1)
            self.assertContains(full, "Private relationship")
            self.assertNotContains(full, "sample_source.identity")
            self.assertNotContains(full, "sample_target.identity</code> → <code>sample_source.pointer")
            updated = replace(source, description="Updated technical source")
            integrations.register(replace(original, schema=replace(schema, entities=(updated, target))))
            self.assertContains(self.client.get("/help/wiki/schema/"), "Updated technical source")
