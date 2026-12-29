import json
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client, SimpleTestCase, TestCase, override_settings

from apps.moab.composer_client import Completion
from apps.moab.integrations import steering
from apps.moab.integrations.prompt import ASSIST_DIVIDER
from apps.moab.tests.test_ask_158 import _assert_provider_reading_order
from apps.moab.models import QueryPlan, SelectedPolicyVersion
from apps.moab.smart_board import profile_document
from apps.tenancy import services as tenancy
from config.testkit import World, member

ANALYTICS = "/monitor/analytics/"
POLICY = f"{ANALYTICS}smart-board-policy"
PREFERENCES = "/settings/moab/preferences"
SEED_OPENING = "You are building a data view in ABOS Analytics"


class SmartBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        w = cls.world
        cls.admin = member(w.olive, w.acme, "admin@example.test", (w.acme_root, "agora.tenant_admin"))
        cls.viewer = member(w.olive, w.acme, "viewer@example.test", (w.north, "agora.site_user"))

    def post_json(self, url, body):
        return self.client.post(url, body, content_type="application/json")

    def test_toggle_defaults_on_and_persists_for_each_viewer(self):
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get(ANALYTICS), 'role="switch"\n          aria-labelledby="smart-board-label" aria-checked="true"')
        self.post_json(PREFERENCES, {"values": {"smart_board": False}})
        self.assertContains(self.client.get(ANALYTICS), 'role="switch"\n          aria-labelledby="smart-board-label" aria-checked="false"')
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(ANALYTICS), 'role="switch"\n          aria-labelledby="smart-board-label" aria-checked="true"')
        self.client.force_login(self.viewer)
        self.assertContains(self.client.get(ANALYTICS), 'role="switch"\n          aria-labelledby="smart-board-label" aria-checked="false"')

    def test_edit_policy_is_disabled_while_smart_board_is_off(self):
        self.client.force_login(self.world.olive)
        self.assertNotIn("disabled", self.policy_button(self.client.get(ANALYTICS)))
        self.post_json(PREFERENCES, {"values": {"smart_board": False}})
        self.assertIn("disabled", self.policy_button(self.client.get(ANALYTICS)))
        self.post_json(PREFERENCES, {"values": {"smart_board": True}})
        self.assertNotIn("disabled", self.policy_button(self.client.get(ANALYTICS)))

    def policy_button(self, response):
        html = response.content.decode()
        start = html.find('id="edit-smart-board"')
        self.assertGreater(start, 0)
        return html[html.rfind("<button", 0, start):html.find(">", start)]

    def test_owner_can_save_and_restore_prior_versions(self):
        self.client.force_login(self.world.olive)
        self.assertContains(self.client.get(ANALYTICS), "Edit policy")
        self.assertContains(self.client.get(POLICY), SEED_OPENING)
        self.assertContains(self.client.post(POLICY, {"text": "Use a short summary.", "department": "operations"}), "Saved version 2.")
        self.assertContains(self.client.get(f"{POLICY}?version=1"), SEED_OPENING)
        versions = tenancy.setting_versions(self.world.acme, tenancy.SMART_BOARD_POLICY)
        seed = versions.get(version=1).text

        self.assertContains(self.client.post(POLICY, {"text": seed, "department": "operations"}), "Saved version 3.")
        self.assertEqual([(v, (profile_document(t) or {}).get("text", t), actor)
                          for v, t, actor in versions.values_list("version", "text", "edited_by")], [
            (3, seed, self.world.olive.pk), (2, "Use a short summary.", self.world.olive.pk), (1, seed, None),
        ])

    def test_original_is_disabled_and_refuses_deletion(self):
        self.client.force_login(self.world.olive)
        response = self.client.get(f"{POLICY}?version=1")
        self.assertContains(response, 'data-delete-name="Smart Board policy version 1" data-delete-kind="policy version"')
        self.assertNotContains(response, f'hx-post="{POLICY}/1/delete"')
        self.assertEqual(self.client.post(f"{POLICY}/1/delete", {"selected": 2}).status_code, 403)
        versions = tenancy.setting_versions(self.world.acme, tenancy.SMART_BOARD_POLICY)
        with self.assertRaises(IntegrityError), transaction.atomic():
            versions.filter(version=1).delete()
        self.assertContains(self.client.get(f"{POLICY}?version=1"), SEED_OPENING)
        self.assertEqual(list(versions.values_list("version", flat=True)), [1])

    def test_deleted_revision_disappears_and_its_number_is_never_reused(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        response = self.client.post(f"{POLICY}/3/delete", {"selected": 3})
        self.assertContains(response, "Deleted Smart Board policy version 3.")
        self.assertContains(response, "Second policy.")
        self.assertEqual(response.context["selected"], 2)
        self.assertContains(response, 'value="2" selected')
        self.assertNotContains(response, 'value="3"')
        self.assertEqual(self.client.get(f"{POLICY}?version=3").status_code, 404)
        self.assertEqual(self.client.post(f"{POLICY}/3/delete", {"selected": 2}).status_code, 404)
        audit = self.client.get("/monitor/logs/audit/")
        self.assertContains(audit, "Deleted Smart Board policy version 3", count=1)
        self.assertContains(audit, self.world.olive.email)
        self.assertContains(self.client.post(POLICY, {"text": "Fourth policy.", "department": "operations"}), "Saved version 4.")

    def test_deleting_another_revision_preserves_selection(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        response = self.client.post(f"{POLICY}/2/delete", {"selected": 1})
        self.assertContains(response, SEED_OPENING)
        self.assertEqual(response.context["selected"], 1)
        self.assertEqual(response.context["current"], 3)
        self.assertNotContains(response, 'value="2"')

    def test_version_selection_persists_across_navigation_and_sessions(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.assertContains(self.client.post(POLICY, {"version": "1"}), 'value="1" selected')
        self.client.get(ANALYTICS)
        self.assertContains(self.client.get(POLICY), 'value="1" selected')
        self.assertNotContains(self.client.get(POLICY), 'value="2" selected')
        self.client.logout()
        self.client.force_login(self.world.olive)
        self.assertContains(self.client.get(POLICY), 'value="1" selected')
        SelectedPolicyVersion.objects.create(owner_sub=str(self.admin.pk), version=2)
        self.assertContains(self.client.get(POLICY), 'value="1" selected')
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=str(self.admin.pk)).version, 2)

    def test_dropdown_post_persists_and_a_get_leaves_it(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        opened = self.client.get(POLICY)
        self.assertContains(opened, 'method="post" hx-post="/monitor/analytics/smart-board-policy"')
        self.assertContains(opened, "csrfmiddlewaretoken")
        self.assertNotContains(opened, 'method="get"')
        self.assertNotContains(opened, "hx-get=")
        chosen = self.client.post(POLICY, {"version": "1"})
        self.assertContains(chosen, 'value="1" selected')
        self.assertContains(chosen, SEED_OPENING)
        owner = str(self.world.olive.pk)
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 1)
        plain = self.client.get(POLICY)
        self.assertContains(plain, 'value="1" selected')
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 1)
        viewed = self.client.get(f"{POLICY}?version=2")
        self.assertContains(viewed, 'value="2" selected')
        self.assertContains(viewed, "Second policy.")
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 1)
        self.assertContains(self.client.get(POLICY), 'value="1" selected')
        self.assertEqual(self.client.post(POLICY, {"version": "9"}).status_code, 404)
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 1)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.world.olive)
        self.assertEqual(strict.post(POLICY, {"version": "2"}).status_code, 403)
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 1)

    def test_opening_without_a_cached_version_selects_the_newest(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        opened = self.client.get(POLICY)
        self.assertContains(opened, 'value="2" selected')
        self.assertNotContains(opened, 'value="1" selected')
        self.assertFalse(SelectedPolicyVersion.objects.filter(owner_sub=str(self.world.olive.pk)).exists())

    def test_saving_a_version_leaves_an_earlier_cached_selection(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"version": "1"})
        saved = self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        self.assertContains(saved, "Saved version 3.")
        self.assertContains(saved, 'value="3" selected')
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=str(self.world.olive.pk)).version, 1)
        self.client.get(ANALYTICS)
        again = self.client.get(POLICY)
        self.assertContains(again, 'value="1" selected')
        self.assertContains(again, 'value="3"')
        self.assertNotContains(again, 'value="3" selected')

    def test_deleting_the_cached_revision_stores_the_highest_remaining(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        self.client.post(POLICY, {"version": "3"})
        SelectedPolicyVersion.objects.create(owner_sub=str(self.admin.pk), version=3)
        response = self.client.post(f"{POLICY}/3/delete", {"selected": 3})
        self.assertEqual(response.context["selected"], 2)
        self.assertContains(response, 'value="2" selected')
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=str(self.world.olive.pk)).version, 2)
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=str(self.admin.pk)).version, 2)
        self.client.get(ANALYTICS)
        self.assertContains(self.client.get(POLICY), 'value="2" selected')

    def test_a_stale_cached_revision_renders_newest_without_writing(self):
        # After the Agora delete commits and before release() runs, the cache can
        # still name the deleted revision. A plain open must show the newest
        # survivor and leave that row alone so another tab's choice is not lost.
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        owner = str(self.world.olive.pk)
        SelectedPolicyVersion.objects.create(owner_sub=owner, version=3)
        self.assertTrue(tenancy.delete_smart_board_revision(self.world.acme, 3))
        opened = self.client.get(POLICY)
        self.assertContains(opened, 'value="2" selected')
        self.assertNotContains(opened, 'value="3"')
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=owner).version, 3)

    def test_deleting_a_revision_leaves_a_different_cached_selection(self):
        self.client.force_login(self.world.olive)
        self.client.post(POLICY, {"text": "Second policy.", "department": "operations"})
        self.client.post(POLICY, {"text": "Third policy.", "department": "operations"})
        self.client.post(POLICY, {"version": "1"})
        response = self.client.post(f"{POLICY}/2/delete", {"selected": 1})
        self.assertEqual(response.context["selected"], 1)
        self.assertEqual(response.context["current"], 3)
        self.assertEqual(SelectedPolicyVersion.objects.get(owner_sub=str(self.world.olive.pk)).version, 1)
        self.assertContains(self.client.get(POLICY), 'value="1" selected')

    def test_admin_and_viewer_cannot_open_save_or_delete_policy(self):
        tenancy.save_setting(self.world.acme, tenancy.SMART_BOARD_POLICY, "Second policy.", actor_id=self.world.olive.pk)
        for user in (self.admin, self.viewer):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                self.assertNotContains(self.client.get(ANALYTICS), "Edit policy")
                self.assertEqual(self.client.get(POLICY).status_code, 403)
                self.assertEqual(self.client.post(POLICY, {"text": "Unauthorized edit", "department": "operations"}).status_code, 403)
                self.assertEqual(self.client.post(f"{POLICY}/2/delete", {"selected": 2}).status_code, 403)
        self.assertEqual(tenancy.setting_versions(self.world.acme, tenancy.SMART_BOARD_POLICY).count(), 2)

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_generation_uses_current_policy_when_enabled_and_literal_query_when_disabled(self):
        self.client.force_login(self.world.olive)
        uploaded = self.client.post(f"{ANALYTICS}sources/documents/upload", {
            "file": SimpleUploadedFile("numbers.csv", b"region,total\nNorth,10\n"),
        })
        source = uploaded.json()["uploaded"]["key"]
        question = {"question": "Show the regions and totals as a table.", "integration": source}
        asked = {
            "interpretation": "Regions and totals.",
            "queries": [{"id": "sales", "entity": "data", "select": ["region", "total"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Regional totals")\nd = DataTable("Sales", "sales", ["region", "total"])',
        }
        enriched = {
            "interpretation": "Regions and totals, with a chart after the table.",
            "queries": [{"id": "sales", "entity": "data", "select": ["region", "total"]}],
            "lang": (
                'root = Stack([t, b, d])\n'
                't = SectionTitle("Regional totals")\n'
                'b = BarChart("Totals", "sales", "region", "count")\n'
                'd = DataTable("Sales", "sales", ["region", "total"])'
            ),
        }
        revised = "Prefer a chart of the results when the query leaves the view open."

        def complete(messages, **kwargs):
            self.assertEqual(messages[1]["content"], question["question"])
            reply = enriched if revised in messages[0]["content"] else asked
            return Completion(json.dumps(reply), "test/model", 0, 0, 0, None)

        with patch("apps.moab.composer_client.complete", side_effect=complete) as model:
            answer = self.post_json(f"{ANALYTICS}ask/query", question).json()
            self.assertEqual(model.call_count, 1)
            system = model.call_args.args[0][0]["content"]
            self.assertLess(system.index(question["question"]), system.index(ASSIST_DIVIDER))
            self.assertLess(system.index(ASSIST_DIVIDER), system.index(SEED_OPENING))
            _assert_provider_reading_order(self, system, assisted_ask=True)
            self.assertNotIn(revised, system)
            self.assertNotIn("BarChart", answer["lang"])
            self.assertEqual(answer["datasets"]["sales"]["rows"], [{"region": "North", "total": 10}])

            self.client.post(POLICY, {"text": revised, "department": "operations"})
            # The plan cache keys on the question and sources, so a policy change
            # replays the first plan. Drop it to compile against the saved policy.
            QueryPlan.objects.filter(owner_sub=str(self.world.olive.pk)).delete()
            answer = self.post_json(f"{ANALYTICS}ask/query", question).json()
            self.assertEqual(model.call_count, 2)
            system = model.call_args.args[0][0]["content"]
            self.assertLess(system.index(question["question"]), system.index(ASSIST_DIVIDER))
            self.assertLess(system.index(ASSIST_DIVIDER), system.index(revised))
            _assert_provider_reading_order(self, system, assisted_ask=True)
            self.assertNotIn(SEED_OPENING, system)
            self.assertEqual(answer["lang"].count('BarChart('), 1)
            self.assertIn('SectionTitle("Regional totals")', answer["lang"])
            self.assertIn('DataTable("Sales", "sales", ["region", "total"])', answer["lang"])
            self.assertEqual(answer["shape"], "stack")
            self.assertNotIn("controls", answer)
            self.assertEqual(answer["datasets"]["sales"]["rows"], [{"region": "North", "total": 10}])

            self.post_json(PREFERENCES, {"values": {"smart_board": False}})
            # Turning Smart Board off is not part of the key either.
            QueryPlan.objects.filter(owner_sub=str(self.world.olive.pk)).delete()
            answer = self.post_json(f"{ANALYTICS}ask/query", question).json()
            self.assertEqual(model.call_count, 3)
            system, user = model.call_args.args[0]
            self.assertIn("Follow the user's query literally", system["content"])
            self.assertIn("Add controls only when requested", system["content"])
            _assert_provider_reading_order(self, system["content"], assisted_ask=False)
            self.assertNotIn(revised, system["content"])
            self.assertNotIn(SEED_OPENING, system["content"])
            self.assertNotIn(ASSIST_DIVIDER, system["content"])
            self.assertNotIn("BarChart", answer["lang"])
            self.assertIn('DataTable("Sales"', answer["lang"])
            self.assertEqual(user["content"], question["question"])
            self.assertEqual(answer["shape"], "stack")
            self.assertNotIn("controls", answer)
            self.assertEqual(answer["datasets"]["sales"]["rows"], [{"region": "North", "total": 10}])


class ShowDataSteeringTests(SimpleTestCase):
    def test_a_plain_show_data_is_a_new_question(self):
        self.assertIn(
            'A plain request for data such as "Show data" is a new question even when a board is visible. '
            "Only treat it as an edit when it asks to change a control or the layout of this board.",
            steering.RULES,
        )


class BoardPageContractTests(SimpleTestCase):
    def test_the_composer_plans_a_canonical_page_of_rows(self):
        from apps.moab.components import composition

        text = composition.board_prompt_block()
        self.assertEqual(composition.BOARD_VERSION, 2)
        self.assertIn("canonical grid", text)
        self.assertIn(f"at most {composition.PAGE_ROWS} rows", text)
        self.assertIn("never a taller scrolling page", text)
        self.assertEqual(composition.PAGE_ROWS, 3)
