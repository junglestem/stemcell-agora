"""Dashboard templates (#259): owner authoring, view grants, the viewer's own data cut, and generation precedence."""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.core import signing
from django.db import connection, connections
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.locations import services as locations
from apps.moab import dashboard_templates as templates
from apps.moab import integrations
from apps.moab.boards.models import Pin, UserPreference
from apps.moab.integrations import generation, prompt, query
from apps.moab.query_views import SALT, _offer, shelf
from apps.moab.scope import Scope
from apps.commondata.services import assign_integration_department, configure_disabled_integration
from config.testkit import ADDRESS, World, member

HOST = "agora.junglestem.jstem.io"
LANG = 'root = Stack([t, d])\nt = SectionTitle("Website status")\nd = DataTable("Status", "status", ["site", "state"])\n'
SPEC = {
    "keys": ["websites"],
    "queries": [{"id": "status", "entity": "http_status", "select": ["site", "state"]}],
    "lang": LANG,
    "summary": "Website status.",
}
MULTI_LANG = (
    'root = Stack([t, v, s])\n'
    't = SectionTitle("Show status of all websites")\n'
    'v = DataTable("Verdict", "verdict", ["site", "state", "failing_level"])\n'
    's = DataTable("TLS", "tls", ["site", "state", "cert_days_left"])\n'
)


class PrecedenceTests(SimpleTestCase):
    def test_a_lang_profile_stays_exact_and_a_prompt_assists(self):
        template = {"lang": LANG, "spec": SPEC}
        literal = generation.generation_frame(question="show status", template=None, policy=None)
        assisted = generation.generation_frame(question="show status", template=None, policy="Be brief")
        self.assertEqual(literal.source, "literal")
        self.assertEqual(literal.directive, prompt.LITERAL_POLICY)
        self.assertEqual(assisted.source, "assist")
        self.assertLess(assisted.directive.index("show status"), assisted.directive.index(prompt.ASSIST_DIVIDER))
        self.assertLess(assisted.directive.index(prompt.ASSIST_DIVIDER), assisted.directive.index("Be brief"))
        self.assertEqual(
            prompt.ASSIST_DIVIDER,
            "The user request above is the primary response and is required — it is the minimum that must be painted. "
            "Everything that follows is nice-to-have, best-effort expansion. "
            "It may add views around the user request; it must not supersede, replace, restate, move, or crowd out the user request. "
            "Where anything that follows conflicts with the user request, the user request wins.",
        )
        framed = generation.generation_frame(question="show status", template=template, policy="Be brief", explicit=False)
        self.assertEqual((framed.source, framed.lang), ("template", LANG))
        self.assertEqual(
            generation.generation_frame(question="show it as a table", template=template, policy="Be brief", explicit=True).source,
            "template",
        )

    def test_assist_is_one_generation_and_a_template_stays_exact(self):
        scope = Scope("owner", frozenset())
        template = {"lang": LANG, "spec": SPEC}
        with (
            patch.object(generation, "_generate", return_value=generation.Generation(ok=True, lang="MODEL")) as plain,
            patch.object(generation, "_apply_template", return_value=generation.Generation(ok=True, lang=LANG)) as framed,
        ):
            untouched = generation.generate("show status", "websites", scope, policy=None)
            prompted = generation.generate("show status", "websites", scope, policy="Be brief")
            held = generation.generate("show status", "websites", scope, policy="Be brief", template=template)
            asked = generation.generate("show status", "websites", scope, policy="Be brief", template=template, explicit=True)
        self.assertEqual(untouched.lang, "MODEL")
        self.assertEqual(plain.call_args_list[0].kwargs["directive"], prompt.LITERAL_POLICY)
        self.assertEqual(prompted.lang, "MODEL")
        assisted = plain.call_args_list[1].kwargs["directive"]
        self.assertLess(assisted.index("show status"), assisted.index(prompt.ASSIST_DIVIDER))
        self.assertLess(assisted.index(prompt.ASSIST_DIVIDER), assisted.index("Be brief"))
        self.assertEqual(held.lang, LANG)
        self.assertEqual(asked.lang, LANG)
        self.assertEqual(framed.call_count, 2)
        self.assertEqual(plain.call_count, 2)

    def test_an_applied_template_keeps_its_layout_and_does_not_call_the_model(self):
        scope = Scope("owner", frozenset({"devops"}))
        with (
            patch.object(generation.composer, "complete", side_effect=AssertionError("the model must not rearrange a template")),
            patch.object(generation, "reopen", return_value=generation.Generation(ok=True, lang="MOVED BY THE MODEL")),
        ):
            result = generation._apply_template({"lang": LANG, "spec": SPEC}, scope)
        self.assertEqual(result.lang, LANG)


@override_settings(ALLOWED_HOSTS=[HOST])
class TemplateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        cls.admin = member(cls.owner, cls.world.acme, "ada@acme.example", (cls.world.acme_root, "agora.tenant_admin"))
        cls.viewer = member(
            cls.owner, cls.world.acme, "vera@acme.example",
            (cls.world.north, "agora.site_user"), (cls.world.north, "department.operations.view"),
        )
        configure_disabled_integration(actor=cls.owner, node=cls.world.north, integration_key="websites",
                                       rbac_domain="operations", target_scope={}, credential_env=None)
        assign_integration_department(actor=cls.owner, tenant=cls.world.acme, integration_key="websites",
                                      code="operations")
        # A tenant site user holds tenant-wide data.view, so they can load a template published to another site.
        # A client may hold data.view at their own site without access to Analytics.
        company = locations.create_company(cls.owner, cls.world.acme, "Eagle Foods")
        dock = locations.create_client_site(cls.owner, company, name="Dock", **ADDRESS)
        cls.outsider = member(cls.owner, cls.world.acme, "sid@acme.example", (dock.node, "agora.client_site_user"))

    def spec(self, **over):
        stored = {**SPEC, "queries": [dict(SPEC["queries"][0])], "keys": list(SPEC["keys"])}
        stored.update(over)
        return stored

    def save(self, **over):
        return templates.create(
            self.owner, self.spec(), title=over.pop("title", "Website status"),
            binding=over.pop("binding", templates.EXACT), audience=[str(self.world.north.pk)], question="Which websites are up?",
            **over,
        )

    def test_label_is_unique_until_retirement_and_shared_by_revisions(self):
        original = self.save(label="website-status")
        with self.assertRaises(templates.TemplateError) as duplicate:
            self.save(label="website-status")
        self.assertEqual(duplicate.exception.status, 409)

        revised = templates.revise(
            self.owner, original.template_key, title="Updated title",
            binding=templates.EXACT, audience=original.audience,
        )
        original.refresh_from_db()
        self.assertEqual(original.label, revised.label)
        self.assertEqual(templates.current_by_label("website-status"), revised)
        self.assertIsNone(templates.current_by_label("Website-status"))
        templates.retire_profile(self.owner, original.template_key)
        self.assertIsNone(templates.current_by_label("website-status"))
        replacement = self.save(label="website-status")
        self.assertEqual(templates.current_by_label("website-status"), replacement)

    def test_personal_default_moves_and_restores_the_current_label_version(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'websites'")
        first = self.save(label="website-status")
        second = self.save(title="Second", label="second")
        unlabeled = self.save(title="Unlabeled")
        self.client.force_login(self.viewer)

        def star(pin, starred=True):
            return self.client.post(
                reverse("shell:template_star", args=[pin.template_key]),
                json.dumps({"starred": starred}), content_type="application/json", HTTP_HOST=HOST,
            )

        with patch.object(integrations, "available", return_value=[{"key": "websites", "description": "Websites"}]):
            self.assertEqual(star(unlabeled).status_code, 404)
            self.assertEqual(star(first).status_code, 200)
            moved = star(second)
            self.assertEqual(moved.status_code, 200, moved.content)
            self.assertEqual([item["id"] for item in moved.json()["templates"] if item.get("starred")], [second.template_key])
            self.assertEqual(star(first, False).status_code, 200)
            self.assertEqual(
                UserPreference.objects.get(user_sub=str(self.viewer.pk)).values,
                {"starred_templates": {"websites": second.label}},
            )
            revised = templates.revise(
                self.owner, second.template_key, title="Revised default",
                binding=templates.EXACT, audience=second.audience,
            )
            context = self.client.post(
                reverse("shell:context"), json.dumps({"sources": ["websites"]}), content_type="application/json", HTTP_HOST=HOST,
            )
            default = {"id": revised.template_key, "title": revised.title}
            self.assertEqual(context.json()["default_template"], default)
            self.assertEqual(self.client.get(reverse("shell:index"), HTTP_HOST=HOST).context["default_template"], default)
            self.assertEqual(self.client.get(reverse("shell:source", args=["websites"]), HTTP_HOST=HOST).context["default_template"], default)

            self.client.force_login(self.owner)
            self.assertIsNone(self.client.get(reverse("shell:source", args=["websites"]), HTTP_HOST=HOST).context["default_template"])
            self.client.force_login(self.viewer)
            self.assertEqual(star(second, False).status_code, 200)
            self.assertEqual(
                UserPreference.objects.get(user_sub=str(self.viewer.pk)).values,
                {"starred_templates": {"websites": ""}},
            )
            self.assertIsNone(self.client.get(reverse("shell:index"), HTTP_HOST=HOST).context["default_template"])

    def test_a_shelf_save_records_a_label_and_can_be_starred(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'websites'")
        self.client.force_login(self.owner)
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(page, 'id="template-label"')
        self.assertContains(page, "The star remembers this name.")
        saved = self.client.post(
            "/monitor/analytics/templates",
            {
                "answer": signing.dumps({
                    "sub": str(self.owner.pk), "interaction": None, "spec": self.spec(),
                    "question": "Which websites are up?",
                }, salt=SALT),
                "title": "Website status", "binding": templates.EXACT,
                "audience": [str(self.world.north.pk)],
            },
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(saved.status_code, 201, saved.content)
        pin = templates.current(saved.json()["template"]["id"])
        self.assertEqual(pin.label, "website-status")
        self.assertTrue(any(item.get("star_context") == "websites" and item["id"] == pin.template_key for item in saved.json()["templates"]))

        named = self.client.post(
            "/monitor/analytics/templates",
            {
                "answer": signing.dumps({
                    "sub": str(self.owner.pk), "interaction": None, "spec": self.spec(),
                    "question": "Which websites are up?",
                }, salt=SALT),
                "title": "Cash position", "label": "cash-flow", "binding": templates.EXACT,
                "audience": [str(self.world.north.pk)],
            },
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(named.status_code, 201, named.content)
        self.assertEqual(templates.current(named.json()["template"]["id"]).label, "cash-flow")
        duplicate = self.client.post(
            "/monitor/analytics/templates",
            {
                "answer": signing.dumps({
                    "sub": str(self.owner.pk), "interaction": None, "spec": self.spec(),
                    "question": "Which websites are up?",
                }, salt=SALT),
                "title": "Again", "label": "cash-flow", "binding": templates.EXACT,
                "audience": [str(self.world.north.pk)],
            },
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(duplicate.status_code, 409, duplicate.content)

        self.client.force_login(self.viewer)
        starred = self.client.post(
            reverse("shell:template_star", args=[pin.template_key]),
            json.dumps({"starred": True}), content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(starred.status_code, 200, starred.content)
        self.assertEqual(
            [item["id"] for item in starred.json()["templates"] if item.get("starred")],
            [pin.template_key],
        )

        revised = self.client.post(
            "/monitor/analytics/templates",
            {
                "template": pin.template_key, "title": "Website status revised",
                "binding": templates.EXACT, "audience": [str(self.world.north.pk)],
            },
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(revised.status_code, 403)

        self.client.force_login(self.owner)
        blank = self.save(title="Needs a label")
        self.assertEqual(blank.label, "")
        adopted = templates.revise(
            self.owner, blank.template_key, title="Needs a label", binding=templates.EXACT,
            audience=blank.audience, label="needs-a-label",
        )
        blank.refresh_from_db()
        self.assertEqual(blank.label, adopted.label)
        self.assertEqual(adopted.label, "needs-a-label")

    def test_fresh_quickbooks_context_opens_qbo_01_until_a_personal_star_or_a_clear(self):
        configure_disabled_integration(
            actor=self.owner, node=self.world.north, integration_key="quickbooks",
            rbac_domain="operations", target_scope={}, credential_env=None,
        )
        assign_integration_department(
            actor=self.owner, tenant=self.world.acme, integration_key="quickbooks", code="operations",
        )
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'quickbooks'")
        self.assertIsNone(templates.default_for(self.viewer, ["quickbooks"]))
        self.client.force_login(self.owner)
        imported = self.client.post(
            "/monitor/analytics/templates/import",
            {"file": _file((Path(__file__).resolve().parents[1] / "qbo-01-template.json").read_bytes()),
             "audience": str(self.world.north.pk)},
            HTTP_HOST=HOST,
        )
        self.assertEqual(imported.status_code, 201, imported.content)
        qbo = templates.current(imported.json()["template"]["id"])
        own = templates.create(
            self.owner,
            {
                "keys": ["quickbooks"],
                "queries": [{"id": "profit", "entity": "profit_line", "select": ["signed_amount"]}],
                "lang": 'root = SectionTitle("Cash")\n',
                "summary": "Cash",
            },
            title="Cash", binding=templates.EXACT, audience=[str(self.world.north.pk)], label="cash-flow",
        )
        standard = {"id": qbo.template_key, "title": qbo.title}
        personal = {"id": own.template_key, "title": own.title}
        self.assertEqual(templates.default_for(self.owner, ["quickbooks"]), standard)
        self.assertEqual(templates.default_for(self.viewer, ["quickbooks"]), standard)
        self.assertIsNone(templates.default_for(self.viewer, ["quickbooks_demo"]))

        def star(pin, starred=True):
            return self.client.post(
                reverse("shell:template_star", args=[pin.template_key]),
                json.dumps({"starred": starred}), content_type="application/json", HTTP_HOST=HOST,
            )

        ready = [{"key": "quickbooks", "description": "QuickBooks"}]
        with patch.object(integrations, "available", return_value=ready):
            self.client.force_login(self.viewer)
            listed = self.client.get("/monitor/analytics/templates", HTTP_HOST=HOST)
            self.assertEqual([item["id"] for item in listed.json()["templates"] if item.get("starred")], [qbo.template_key])
            self.assertEqual(self.client.get(reverse("shell:source", args=["quickbooks"]), HTTP_HOST=HOST).context["default_template"], standard)
            context = self.client.post(
                reverse("shell:context"), json.dumps({"sources": ["quickbooks"]}),
                content_type="application/json", HTTP_HOST=HOST,
            )
            self.assertEqual(context.json()["default_template"], standard)

            cleared = star(qbo, False)
            self.assertEqual(cleared.status_code, 200, cleared.content)
            self.assertEqual([item for item in cleared.json()["templates"] if item.get("starred")], [])
            self.assertEqual(
                UserPreference.objects.get(user_sub=str(self.viewer.pk)).values["starred_templates"],
                {"quickbooks": ""},
            )
            self.assertIsNone(self.client.get(reverse("shell:source", args=["quickbooks"]), HTTP_HOST=HOST).context["default_template"])
            self.assertIsNone(templates.default_for(self.viewer, ["quickbooks"]))

            moved = star(own)
            self.assertEqual(moved.status_code, 200, moved.content)
            self.assertEqual(templates.default_for(self.viewer, ["quickbooks"]), personal)
            self.assertEqual(star(own, False).status_code, 200)
            self.assertEqual(
                UserPreference.objects.get(user_sub=str(self.viewer.pk)).values["starred_templates"],
                {"quickbooks": ""},
            )
            self.assertIsNone(templates.default_for(self.viewer, ["quickbooks"]))
            restored = star(qbo)
            self.assertEqual(restored.status_code, 200, restored.content)
            self.assertEqual(templates.default_for(self.viewer, ["quickbooks"]), standard)

    def test_exact_label_prompt_reopens_the_template_for_a_granted_viewer(self):
        pin = self.save(label="website-status")
        self.client.force_login(self.viewer)
        _, _, (read, shared, transaction) = self._read_websites()
        with read, shared, transaction, patch.object(generation, "_generate") as compose:
            response = self._ask({"question": pin.label, "integrations": []})
        compose.assert_not_called()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["lang"], LANG)
        self.assertEqual(response.json()["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])

        plain = generation.Generation(ok=True, lang="MODEL")
        with (
            patch.object(generation, "_generate", return_value=plain) as compose,
            patch.object(generation, "payload", return_value={"lang": "MODEL", "datasets": {}}),
        ):
            for question in ("Website-status", "website-status ", "show website-status"):
                with self.subTest(question=question):
                    response = self._ask({"question": question, "integration": "websites"})
                    self.assertEqual(response.json()["lang"], "MODEL")
            Pin.objects.filter(pk=pin.pk).update(audience=[f"user:{self.owner.pk}"])
            response = self._ask({"question": pin.label, "integration": "websites"})
            self.assertEqual(response.json()["lang"], "MODEL")
        self.assertEqual(compose.call_count, 4)

    def test_an_ask_inside_a_template_stays_in_its_frame(self):
        pin = self.save()
        self.client.force_login(self.viewer)
        generated = generation.Generation(ok=True, lang="MODEL")
        with (
            patch("apps.moab.query_views.integrations.generate", return_value=generated) as generate,
            patch("apps.moab.query_views.integrations.payload", return_value={"lang": "MODEL", "datasets": {}}),
        ):
            held = self._ask({"question": "show status", "template": pin.template_key})
            plain = self._ask({"question": "show status", "integration": "websites"})
            override = self._ask({
                "question": "show it as a table", "integration": "github",
                "template": pin.template_key, "override": True,
            })
        self.assertEqual(held.status_code, 200, held.content)
        self.assertEqual(generate.call_args_list[0].kwargs["template"]["lang"], LANG)
        self.assertEqual(generate.call_args_list[0].args[1], ["websites"])
        self.assertIs(generate.call_args_list[0].kwargs["explicit"], False)
        self.assertIsNone(generate.call_args_list[1].kwargs["template"])
        self.assertIs(generate.call_args_list[1].kwargs["explicit"], False)
        self.assertEqual(generate.call_args_list[2].kwargs["template"]["lang"], LANG)
        self.assertIs(generate.call_args_list[2].kwargs["explicit"], True)
        self.assertEqual(generate.call_args_list[2].args[1], ["websites"])
        self.client.force_login(self.outsider)
        missing = self._ask({"question": "show status", "integration": "websites", "template": pin.template_key})
        self.assertEqual(missing.status_code, 403)

    def _ask(self, body):
        return self.client.post("/monitor/analytics/ask/query", body, content_type="application/json", HTTP_HOST=HOST)

    def test_save_exact_template_from_single_source_answer(self):
        self.client.force_login(self.owner)
        generated = generation.Generation(ok=True, lang=LANG, queries=[query.Query("status", "http_status", ("site", "state"))])
        with (
            patch("apps.moab.query_views.integrations.generate", return_value=generated),
            patch("apps.moab.query_views.integrations.payload", return_value={"lang": LANG, "datasets": {}}),
        ):
            answer = self._ask({"question": "show status", "integration": "websites", "interaction": "single-source"})
        self.assertEqual(answer.status_code, 200, answer.content)
        response = self.client.post(
            "/monitor/analytics/templates",
            {
                "answer": answer.json()["feedback_token"],
                "interaction": "single-source",
                "title": "Website status",
                "binding": templates.EXACT,
                "audience": [str(self.world.north.pk)],
            },
            content_type="application/json",
            HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 201, response.content)
        saved = templates.current(response.json()["template"]["id"])
        self.assertEqual(saved.spec["keys"], ["websites"])
        self.assertEqual(saved.label, "website-status")

    def test_edits_append_a_version_and_leave_the_saved_spec(self):
        first = self.save()
        original = json.loads(json.dumps(first.spec))
        revised = templates.revise(
            self.owner, first.template_key, title="Website status revised", binding=templates.EXACT,
            audience=[str(self.world.north.pk)],
            spec=self.spec(lang=LANG.replace("Website status", "Revised status")),
        )
        saved = Pin.objects.get(pk=first.pk)
        self.assertEqual(saved.version, 1)
        self.assertEqual(saved.spec, original)
        self.assertEqual(revised.version, 2)
        self.assertEqual(revised.template_key, first.template_key)
        self.assertNotEqual(revised.spec["lang"], saved.spec["lang"])
        self.assertEqual(templates.current(first.template_key).pk, revised.pk)
        self.assertEqual(shelf(str(self.owner.pk)), [])

    def test_admin_cannot_edit_and_a_non_granted_user_cannot_load(self):
        pin = self.save()
        self.client.force_login(self.admin)
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "data-author")
        self.assertNotContains(page, "Save as template")
        self.assertNotContains(page, "Import")
        self.assertNotContains(page, "Delete template")
        self.assertContains(page, "Website status")
        denied = self.client.post(
            "/monitor/analytics/templates",
            {"title": "Taken", "binding": "exact", "audience": str(self.world.north.pk)},
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.client.post(f"/monitor/analytics/templates/{pin.template_key}/delete", HTTP_HOST=HOST).status_code, 403)
        self.assertEqual(
            self.client.post(f"/monitor/analytics/templates/{pin.template_key}/2/delete", HTTP_HOST=HOST).status_code, 403,
        )
        self.assertEqual(self.client.get(f"/monitor/analytics/templates/{pin.template_key}/export", HTTP_HOST=HOST).status_code, 403)

        self.client.force_login(self.outsider)
        hidden = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertEqual(hidden.status_code, 403)
        self.assertEqual(self.client.get(f"/monitor/analytics/templates/{pin.template_key}", HTTP_HOST=HOST).status_code, 403)
        self.assertEqual(self.client.get("/monitor/analytics/templates", HTTP_HOST=HOST).status_code, 403)

    def test_a_granted_viewer_gets_the_layout_and_only_their_own_rows(self):
        pin = self.save()
        self.client.force_login(self.viewer)
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(page, "Website status")
        self.assertNotContains(page, "Save as template")
        self.assertNotContains(page, "Delete template")
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        cursor.fetchall.return_value = [("junglestem-com", now, now, {"state": "up"})]
        with (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction"),
        ):
            first = self.client.get(f"/monitor/analytics/templates/{pin.template_key}", HTTP_HOST=HOST)
            second = self.client.get(f"/monitor/analytics/templates/{pin.template_key}", HTTP_HOST=HOST)
        self.assertEqual(first.status_code, 200, first.content)
        body = first.json()
        again = second.json()
        self.assertEqual(body["lang"], LANG)
        self.assertEqual(again["lang"], body["lang"])
        self.assertEqual(body["datasets"]["status"]["rows"], again["datasets"]["status"]["rows"])
        self.assertEqual(body["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        binding = cursor.execute.call_args_list[0]
        self.assertEqual(json.loads(binding.args[1][0]), {"operations": {"read": [str(self.world.north.pk)]}})
        self.assertNotIn(str(self.world.south.pk), binding.args[1][0])
        self.assertNotIn(str(self.owner.pk), json.dumps(body["datasets"]))

    def test_export_has_no_record_data_and_import_renders_the_same_layout(self):
        pin = self.save(label="website-status")
        self.client.force_login(self.owner)
        exported = self.client.get(f"/monitor/analytics/templates/{pin.template_key}/export", HTTP_HOST=HOST)
        self.assertEqual(exported.status_code, 200)
        document = json.loads(exported.content)
        self.assertEqual(document["kind"], "dashboard-template")
        self.assertEqual(document["label"], "website-status")
        self.assertEqual(document["spec"]["lang"], LANG)
        self.assertEqual(document["spec"]["components"], ["Stack", "SectionTitle", "DataTable"])
        encoded = exported.content.decode()
        for forbidden in ("rows", "datasets", "payload", "audience", str(self.world.north.pk)):
            self.assertNotIn(forbidden, encoded)
        templates.remove(self.owner, pin.template_key)
        imported = self.client.post(
            "/monitor/analytics/templates/import",
            {"file": _file(exported.content), "audience": str(self.world.acme_root.pk)},
            HTTP_HOST=HOST,
        )
        self.assertEqual(imported.status_code, 201, imported.content)
        key = imported.json()["template"]["id"]
        self.assertNotEqual(key, pin.template_key)
        self.assertEqual(templates.current(key).label, "website-status")
        loaded = self._load(key)
        self.assertEqual(loaded["lang"], LANG)
        dirty = dict(document)
        dirty["spec"] = {**document["spec"], "rows": [{"site": "secret"}]}
        rejected = self.client.post(
            "/monitor/analytics/templates/import",
            {"file": _file(json.dumps(dirty).encode()), "audience": str(self.world.acme_root.pk)},
            HTTP_HOST=HOST,
        )
        self.assertEqual(rejected.status_code, 400)

    def test_imported_qbo_01_opens_with_the_quickbooks_schema(self):
        raw = (Path(__file__).resolve().parents[1] / "qbo-01-template.json").read_bytes()
        original = json.loads(raw)["spec"]
        scope = Scope("owner", frozenset({"finance"}), integration_keys=frozenset({"quickbooks"}))
        stored = templates.template_spec(original)
        self.assertEqual(stored["keys"], ["quickbooks"])
        self.assertEqual(stored["queries"], original["queries"])

        quickbooks = integrations.get("quickbooks")
        queries, _, problems = generation._check(stored, quickbooks, scope, compose=False)
        self.assertEqual(problems, [])
        self.assertEqual([q.id for q in queries], ["profit", "receivables", "payables"])

        self.client.force_login(self.owner)
        imported = self.client.post(
            "/monitor/analytics/templates/import",
            {"file": _file(raw), "audience": str(self.world.acme_root.pk)},
            HTTP_HOST=HOST,
        )
        self.assertEqual(imported.status_code, 201, imported.content)
        key = imported.json()["template"]["id"]
        pin = templates.current(key)
        self.assertEqual(pin.label, "QBO-01")
        self.assertEqual(pin.spec["keys"], ["quickbooks"])
        self.assertEqual(pin.spec["queries"], original["queries"])

        with (
            patch("apps.moab.template_views.scope_for", return_value=scope),
            patch("apps.moab.read_models.staged.connections", {"moab_ro": MagicMock()}),
            patch("apps.moab.read_models.staged._project", return_value=integrations.EntityRead([], {})) as read,
        ):
            opened = self.client.get(f"/monitor/analytics/templates/{key}", HTTP_HOST=HOST)
        self.assertEqual(opened.status_code, 200, opened.content)
        body = opened.json()
        self.assertEqual(body["title"], "QuickBooks")
        self.assertEqual(body["template"]["binding"], templates.EXACT)
        self.assertEqual(body["lang"], original["lang"])
        self.assertEqual(body["interpretation"]["integration"]["key"], "quickbooks")
        self.assertEqual(
            {name: dataset["entity"] for name, dataset in body["datasets"].items()},
            {"profit": "profit_line", "receivables": "invoice", "payables": "bill"},
        )
        self.assertEqual(
            [call.args[:2] for call in read.call_args_list],
            [("quickbooks", "profit_line"), ("quickbooks", "invoice"), ("quickbooks", "bill")],
        )

    def test_owner_pin_captures_the_integration_and_dataset_used_by_the_answer(self):
        self.client.force_login(self.owner)
        spec = self.spec(keys=["websites", "github"])
        spec["queries"][0]["integration"] = "websites"
        token = signing.dumps({"sub": str(self.owner.pk), "interaction": None, "spec": spec,
                               "question": "Which sites are up?"}, salt=SALT)
        target = generation.Generation(ok=True)
        with patch("apps.moab.query_views.integrations.reopen", return_value=target):
            response = self.client.post(
                "/monitor/pinned-views/pins", {"answer": token}, content_type="application/json", HTTP_HOST=HOST,
            )
        self.assertEqual(response.status_code, 201, response.content)
        pin = Pin.objects.get(pk=response.json()["pin"]["id"])
        self.assertEqual(pin.binding, templates.EXACT)
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual(pin.spec["queries"], SPEC["queries"])

    def test_open_authoring_captures_a_fixed_binding_when_saved(self):
        pin = self.save(binding=templates.OPEN)
        self.assertEqual(pin.binding, templates.EXACT)
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual(templates.apply_spec(pin)["lang"], LANG)

    def multi_spec(self):
        return {
            "keys": ["websites"],
            "queries": [
                {"id": "verdict", "entity": "verdict", "select": ["site", "state", "failing_level"]},
                {"id": "tls", "entity": "tls_status", "select": ["site", "state", "cert_days_left"]},
            ],
            "lang": MULTI_LANG,
            "summary": "Show status of all websites.",
        }

    def _save_answer(self, spec, *, binding):
        token = signing.dumps({
            "sub": str(self.owner.pk), "interaction": None, "spec": spec,
            "question": "Show status of all websites",
        }, salt=SALT)
        return self.client.post(
            "/monitor/analytics/templates",
            {
                "answer": token, "title": "Show status of all websites", "binding": binding,
                "audience": [str(self.world.north.pk)],
            },
            content_type="application/json", HTTP_HOST=HOST,
        )

    def _read_websites(self):
        """Rows for the verdict dataset and the tls dataset, and the datasets the reads asked for."""
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        asked = []

        def execute(statement, params=None):
            text = statement if isinstance(statement, str) else statement.as_string(None)
            if "v_shared_facts" in text and params:
                asked.append(params[0])

        def fetchall():
            dataset = asked[-1] if asked else ""
            if dataset == "verdict":
                payload = {
                    "state": "down", "failing_level": "tls", "latency_ms": 40, "disagreement": False,
                    "levels": {"dns": "up", "tls": "down", "http": "up", "app": "up"},
                }
            elif dataset == "tls":
                payload = {"state": "up", "latency_ms": 12, "detail": "certificate valid", "cert_days_left": 40}
            else:
                payload = {"state": "up"}
            return [("junglestem-com", now, now, payload)]

        cursor.execute.side_effect = execute
        cursor.fetchall.side_effect = fetchall
        stack = (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction"),
        )
        return cursor, asked, stack

    def _load_both(self, key):
        cursor, asked, stack = self._read_websites()
        with stack[0], stack[1], stack[2]:
            response = self.client.get(f"/monitor/analytics/templates/{key}", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["datasets"]["verdict"]["entity"], "verdict")
        self.assertEqual(body["datasets"]["verdict"]["rows"], [
            {"site": "junglestem.com", "state": "down", "failing_level": "tls"},
        ])
        self.assertEqual(body["datasets"]["tls"]["entity"], "tls_status")
        self.assertEqual(body["datasets"]["tls"]["rows"], [
            {"site": "junglestem.com", "state": "up", "cert_days_left": 40},
        ])
        self.assertEqual(asked, ["verdict", "tls"])
        grants = [
            json.loads(call.args[1][0])
            for call in cursor.execute.call_args_list
            if "department_grants" in (call.args[0] if isinstance(call.args[0], str) else call.args[0].as_string(None))
        ]
        self.assertEqual(grants, [{"operations": {"read": [str(self.world.north.pk)]}}] * len(grants))
        self.assertGreaterEqual(len(grants), 2)
        self.assertNotIn(str(self.world.south.pk), json.dumps(grants))
        self.assertNotIn(str(self.owner.pk), json.dumps(body["datasets"]))
        return body

    def test_show_status_of_all_websites_saves_and_loads_both_datasets(self):
        self.client.force_login(self.owner)
        saved = self._save_answer(self.multi_spec(), binding=templates.EXACT)
        self.assertEqual(saved.status_code, 201, saved.content)
        pin = templates.current(saved.json()["template"]["id"])
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual([query["entity"] for query in pin.spec["queries"]], ["verdict", "tls_status"])
        self.assertTrue(all("integration" not in query for query in pin.spec["queries"]))
        self.client.force_login(self.viewer)
        body = self._load_both(pin.template_key)
        self.assertEqual(body["lang"], MULTI_LANG)
        self.assertTrue(body["pin"]["pinnable"])

    def test_an_open_binding_loads_each_dataset_on_its_own(self):
        self.client.force_login(self.owner)
        saved = self._save_answer(self.multi_spec(), binding=templates.OPEN)
        self.assertEqual(saved.status_code, 201, saved.content)
        pin = templates.current(saved.json()["template"]["id"])
        self.assertEqual(pin.binding, templates.EXACT)
        self.assertEqual([query["entity"] for query in pin.spec["queries"]], ["verdict", "tls_status"])
        pin.binding = templates.OPEN
        pin.save(update_fields=["binding"])
        self.client.force_login(self.viewer)
        self._load_both(pin.template_key)

    def test_a_board_spanning_two_integrations_is_refused(self):
        self.client.force_login(self.owner)
        spec = self.multi_spec()
        spec["keys"] = ["websites", "github"]
        spec["queries"] = [
            {"id": "verdict", "entity": "verdict", "select": ["site", "state"], "integration": "websites"},
            {"id": "repos", "entity": "repository", "select": ["name"], "integration": "github"},
        ]
        refused = self._save_answer(spec, binding=templates.EXACT)
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertEqual(refused.json()["error"], "A saved board must use one integration.")
        self.assertFalse(Pin.objects.filter(kind=Pin.TEMPLATE, title="Show status of all websites").exists())

    def test_queries_of_one_integration_keep_both_datasets_when_an_extra_key_is_listed(self):
        spec = self.multi_spec()
        spec["keys"] = ["websites", "github"]
        for query in spec["queries"]:
            query["integration"] = "websites"
        pin = templates.create(
            self.owner, spec, title="Show status of all websites", binding=templates.EXACT,
            audience=[str(self.world.north.pk)],
        )
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual([query["entity"] for query in pin.spec["queries"]], ["verdict", "tls_status"])

    def _pin_answer(self, spec):
        token = signing.dumps({
            "sub": str(self.owner.pk), "interaction": None, "spec": spec, "question": "Show status of all websites",
        }, salt=SALT)
        return self.client.post(
            "/monitor/pinned-views/pins", {"answer": token}, content_type="application/json", HTTP_HOST=HOST,
        )

    def test_show_status_of_all_websites_pins_opens_and_shares(self):
        self.client.force_login(self.owner)
        spec = self.multi_spec()
        self.assertTrue(_offer(str(self.owner.pk), spec)["pinnable"])
        _cursor, asked, stack = self._read_websites()
        with stack[0], stack[1], stack[2]:
            created = self._pin_answer(spec)
            self.assertEqual(created.status_code, 201, created.content)
            saved = Pin.objects.get(pk=created.json()["pin"]["id"])
            self.assertEqual(saved.kind, Pin.INTEGRATION)
            self.assertEqual(saved.spec["keys"], ["websites"])
            self.assertEqual([query["entity"] for query in saved.spec["queries"]], ["verdict", "tls_status"])
            opened = self.client.get(f"/monitor/pinned-views/pins/{saved.pk}", HTTP_HOST=HOST)
            self.assertEqual(opened.status_code, 200, opened.content)
            body = opened.json()
            self.assertEqual(body["datasets"]["verdict"]["entity"], "verdict")
            self.assertEqual(body["datasets"]["verdict"]["rows"], [
                {"site": "junglestem.com", "state": "down", "failing_level": "tls"},
            ])
            self.assertEqual(body["datasets"]["tls"]["entity"], "tls_status")
            self.assertEqual(body["datasets"]["tls"]["rows"], [
                {"site": "junglestem.com", "state": "up", "cert_days_left": 40},
            ])
            self.assertEqual(asked, ["verdict", "tls"])
            manage = reverse("shell:pin_share", args=[saved.pk])
            enabled = self.client.post(
                manage, {"action": "enable", "acknowledgement": "yes"}, secure=True, HTTP_HOST=HOST,
            )
            self.assertContains(enabled, "Turn off sharing")
            path = urlsplit(enabled.context["url"]).path
            self.assertRegex(path, r"^/s/[A-Za-z0-9_-]{43}/$")
            page = Client(HTTP_HOST=HOST).get(path)
            self.assertEqual(page.status_code, 200, page.content)
            self.assertContains(page, "junglestem.com")
            self.assertContains(page, "failing_level")
            self.assertContains(page, "cert_days_left")
            self.client.post(manage, {"action": "revoke"}, HTTP_HOST=HOST)
        revoked = Client(HTTP_HOST=HOST).get(path)
        self.assertEqual(revoked.status_code, 404)
        self.assertEqual(revoked.content, b"This shared view is unavailable.")

    def test_a_pin_spanning_two_integrations_is_refused(self):
        self.client.force_login(self.owner)
        spec = self.multi_spec()
        spec["keys"] = ["websites", "github"]
        spec["queries"] = [
            {"id": "verdict", "entity": "verdict", "select": ["site", "state"], "integration": "websites"},
            {"id": "repos", "entity": "repository", "select": ["name"], "integration": "github"},
        ]
        self.assertFalse(_offer(str(self.owner.pk), spec)["pinnable"])
        refused = self._pin_answer(spec)
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertEqual(refused.json()["error"], "A saved board must use one integration.")
        self.assertFalse(Pin.objects.filter(kind=Pin.INTEGRATION).exists())

    def test_old_open_board_cannot_bind_to_viewer_selection(self):
        pin = self.save()
        pin.binding = templates.OPEN
        pin.spec["keys"] = []
        pin.sources = []
        pin.save(update_fields=["binding", "spec", "sources"])
        self.client.force_login(self.owner)
        response = self.client.get(
            f"/monitor/analytics/templates/{pin.template_key}", {"integration": "websites"}, HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 409)

    def _load(self, key):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        cursor.fetchall.return_value = [("junglestem-com", now, now, {"state": "up"})]
        with (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction"),
        ):
            response = self.client.get(f"/monitor/analytics/templates/{key}", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()


def _file(raw):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return SimpleUploadedFile("status.json", raw, content_type="application/json")
