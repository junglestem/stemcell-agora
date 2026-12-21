"""One profile home (#294): prompt or Lang, assist that keeps the ask, and department system boards."""
import json
from unittest.mock import MagicMock, patch

from django.db import connections
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.commondata.services import assign_integration_department, configure_disabled_integration
from apps.moab import dashboard_templates as templates
from apps.moab import smart_board
from apps.moab.boards.models import Pin, UserPreference
from apps.moab.document_views import scope_for
from apps.moab.integrations import generation
from apps.moab.integrations.assist import merge_lang
from apps.tenancy import services as tenancy
from config.testkit import World, member

HOST = "agora.junglestem.jstem.io"
ANALYTICS = "/monitor/analytics/"
POLICY = f"{ANALYTICS}smart-board-policy"
LANG = 'root = Stack([t, d])\nt = SectionTitle("Website status")\nd = DataTable("Status", "status", ["site", "state"])\n'
QUERIES = [{"id": "status", "entity": "http_status", "select": ["site", "state"]}]
ASKED = (
    'root = Stack([t, d])\n'
    't = SectionTitle("Regional totals")\n'
    'd = DataTable("Sales", "sales", ["region", "total"])\n'
)
ADDED = (
    'root = Stack([t, b, d])\n'
    't = SectionTitle("Regional totals")\n'
    'b = BarChart("Totals", "sales", "region", "count")\n'
    'd = DataTable("Sales", "sales", ["region", "total"])\n'
)


class AssistMergeTests(SimpleTestCase):
    def test_asked_components_stay_first_and_complete(self):
        merged = merge_lang(ASKED, ADDED)
        again = merge_lang(ASKED, ADDED)
        self.assertEqual(merged, again)
        self.assertTrue(merged.startswith("root = Stack([t, d, b])\n"))
        self.assertIn('t = SectionTitle("Regional totals")', merged)
        self.assertIn('d = DataTable("Sales", "sales", ["region", "total"])', merged)
        self.assertLess(merged.index("DataTable"), merged.index("BarChart"))
        self.assertEqual(merge_lang(ASKED, ASKED), ASKED)

    def test_a_full_board_gains_nothing(self):
        names = ["a", "b", "c", "d", "e", "f"]
        lines = [f'{name} = SectionTitle("Part")' for name in names]
        asked = "root = Stack([" + ", ".join(names) + "])\n" + "\n".join(lines) + "\n"
        extra = "root = Stack([" + ", ".join([*names, "g"]) + "])\n" + "\n".join(lines) + '\ng = SectionTitle("More")\n'
        self.assertEqual(merge_lang(asked, extra), asked)


@override_settings(ALLOWED_HOSTS=[HOST])
class ProfileHomeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        cls.admin = member(cls.owner, cls.world.acme, "ada@acme.example", (cls.world.acme_root, "agora.tenant_admin"))
        cls.viewer = member(
            cls.owner, cls.world.acme, "vera@acme.example",
            (cls.world.north, "agora.site_user"), (cls.world.north, "department.operations.view"),
        )
        configure_disabled_integration(
            actor=cls.owner, node=cls.world.north, integration_key="websites",
            rbac_domain="operations", target_scope={}, credential_env=None,
        )
        assign_integration_department(
            actor=cls.owner, tenant=cls.world.acme, integration_key="websites", code="operations",
        )

    def setUp(self):
        self.client.defaults["HTTP_HOST"] = HOST

    def save_lang(self, **over):
        body = {
            "lang": LANG, "title": "Website status", "binding": "exact", "department": "operations",
            "dataset": "websites", "queries": json.dumps(QUERIES),
        }
        body.update(over)
        return self.client.post(POLICY, body)

    def test_a_lang_profile_that_fails_the_registry_is_rejected(self):
        self.client.force_login(self.owner)
        versions = tenancy.setting_versions(self.world.acme, tenancy.SMART_BOARD_POLICY)
        before = versions.count()
        response = self.save_lang(
            lang='root = Stack([n])\nn = NotAComponent("Nope")\n', title="Broken board", queries="[]",
        )
        self.assertContains(response, "component `NotAComponent` is not available")
        self.assertEqual(versions.count(), before)
        self.assertFalse(Pin.objects.filter(kind=Pin.TEMPLATE).exists())

    def test_owner_saves_a_prompt_and_lang_profiles_that_compile(self):
        self.client.force_login(self.owner)
        prompt = self.client.post(POLICY, {"text": "Prefer a short summary.", "department": "operations"})
        self.assertContains(prompt, "Saved version 2.")
        self.assertContains(prompt, "Prefer a short summary.")
        exact = self.save_lang(title="Exact status")
        self.assertContains(exact, "Saved version 3.")
        self.assertEqual(exact.context["profile"]["lang"], LANG)
        self.assertEqual(exact.context["text"], "")
        self.assertNotContains(exact, '"profile": "lang"')
        exact_pin = Pin.objects.get(title="Exact status", kind=Pin.TEMPLATE)
        self.assertEqual(exact_pin.spec["keys"], ["websites"])
        self.assertEqual(exact_pin.audience, ["department:operations"])
        opened = self.save_lang(title="Open status", binding="open", dataset="")
        self.assertContains(opened, "Saved version 4.")
        open_pin = Pin.objects.get(title="Open status", kind=Pin.TEMPLATE)
        self.assertEqual(open_pin.spec["keys"], [])
        self.assertNotIn("integration", open_pin.spec["queries"][0])
        self.assertIsNone(smart_board.generation_policy(self.owner))

        self.client.force_login(self.viewer)
        with self._rows():
            exact_load = self.client.get(f"{ANALYTICS}templates/{exact_pin.template_key}")
            missing = self.client.get(f"{ANALYTICS}templates/{open_pin.template_key}")
            bound = self.client.get(f"{ANALYTICS}templates/{open_pin.template_key}", {"integration": "websites"})
        self.assertEqual(exact_load.status_code, 200, exact_load.content)
        self.assertEqual(exact_load.json()["lang"], LANG)
        self.assertEqual(exact_load.json()["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        binding = self.cursor.execute.call_args_list[0]
        self.assertEqual(json.loads(binding.args[1][0]), {"operations": {"read": [str(self.world.north.pk)]}})
        self.assertNotIn(str(self.world.south.pk), binding.args[1][0])
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(missing.json()["error"], "Choose a dataset to load this template.")
        self.assertEqual(bound.status_code, 200, bound.content)
        self.assertEqual(bound.json()["lang"], LANG)
        self.assertEqual(bound.json()["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])

    def test_prompt_assist_follows_the_audience(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.post(POLICY, {"text": "Restricted prompt"}), "Choose a department.")
        self.assertContains(self.client.post(POLICY, {
            "text": "Restricted prompt", "department": "operations",
        }), "Saved version 2.")
        self.assertEqual(smart_board.generation_policy(self.viewer), "Restricted prompt")
        self.assertEqual(smart_board.generation_policy(self.owner), "Restricted prompt")
        self.assertIsNone(smart_board.generation_policy(self.admin))

    def test_only_owner_can_mutate_lang_and_history_survives_retirement(self):
        self.client.force_login(self.owner)
        self.assertContains(self.save_lang(title="Original layout"), "Saved version 2.")
        pin = Pin.objects.get(kind=Pin.TEMPLATE)
        changed_lang = LANG.replace("Status", "Revised status")
        self.client.force_login(self.admin)
        self.assertEqual(self.save_lang().status_code, 403)
        self.assertEqual(self.save_lang(template=pin.template_key, title="Reassigned").status_code, 403)
        self.assertEqual(self.client.post(f"{POLICY}/retire", {"template": pin.template_key}).status_code, 403)
        self.assertEqual(self.client.post(f"{POLICY}/2/delete").status_code, 403)
        self.assertEqual(Pin.objects.filter(kind=Pin.TEMPLATE).count(), 1)
        self.assertIsNotNone(templates.current(pin.template_key))

        self.client.force_login(self.owner)
        self.assertContains(self.save_lang(
            template=pin.template_key, title="Revised layout", lang=changed_lang, binding="open", dataset="",
        ), "Saved version 3.")
        before = self.client.post(POLICY, {"version": "2"}).context["profile"]
        self.assertEqual(before["title"], "Original layout")
        self.assertEqual(before["lang"], LANG)
        self.assertEqual(before["binding"], "exact")
        self.assertEqual(before["dataset"], "websites")

        self.assertEqual(self.client.post(f"{POLICY}/retire", {"template": pin.template_key}).status_code, 200)
        after = self.client.get(f"{POLICY}?version=2").context["profile"]
        self.assertEqual(after, {**before, "template": ""})
        self.assertIsNone(templates.current(pin.template_key))

    def test_the_editor_page_is_gone_and_a_saved_template_still_loads(self):
        with self.assertRaises(NoReverseMatch):
            reverse("shell:dashboard_editor")
        self.assertEqual(self.client.get("/monitor/analytics/templates/editor/").status_code, 404)
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(ANALYTICS), "Dashboard template editor")
        self.save_lang(title="Pulse layout")
        pin = Pin.objects.get(title="Pulse layout", kind=Pin.TEMPLATE)
        self.client.force_login(self.viewer)
        with self._rows():
            loaded = self.client.get(f"{ANALYTICS}templates/{pin.template_key}")
        self.assertEqual(loaded.status_code, 200, loaded.content)
        self.assertEqual(loaded.json()["lang"], LANG)

    def test_a_lang_profile_renders_the_same_under_both_toggles(self):
        self.client.force_login(self.owner)
        self.save_lang(title="Exact status")
        pin = Pin.objects.get(title="Exact status", kind=Pin.TEMPLATE)
        frame = templates.frame_for(self.owner, pin.template_key)
        scope = scope_for(self.owner)
        with (
            patch("apps.moab.integrations.generation.composer.complete", side_effect=AssertionError("a Lang profile is exact")),
            patch.object(generation, "reopen", return_value=generation.Generation(ok=True, lang="FILLED")),
        ):
            enabled = generation.generate("show status", "websites", scope, policy="Add a chart", template=frame)
            disabled = generation.generate("show status", "websites", scope, policy=None, template=frame)
        self.assertTrue(enabled.ok and disabled.ok)
        self.assertEqual(enabled.lang, LANG)
        self.assertEqual(disabled.lang, LANG)

        self.client.force_login(self.viewer)
        UserPreference.objects.create(user_sub=str(self.viewer.pk), values={"smart_board": True})
        with self._rows():
            on = self.client.get(f"{ANALYTICS}templates/{pin.template_key}")
            UserPreference.objects.filter(user_sub=str(self.viewer.pk)).update(values={"smart_board": False})
            off = self.client.get(f"{ANALYTICS}templates/{pin.template_key}")
        self.assertEqual(on.status_code, 200, on.content)
        self.assertEqual(off.status_code, 200, off.content)
        self.assertEqual(on.json()["lang"], off.json()["lang"])
        self.assertEqual(on.json()["datasets"], off.json()["datasets"])

    def test_a_system_board_follows_the_department_and_a_user_view_removes(self):
        self.client.force_login(self.owner)
        self.save_lang(title="Pulse board")
        pin = Pin.objects.get(title="Pulse board", kind=Pin.TEMPLATE)
        mine = Pin.objects.create(
            title="My regions", lang=LANG, owner_sub=str(self.viewer.pk), kind=Pin.INTEGRATION,
            sources=["websites"], spec={"keys": ["websites"]}, spec_key="viewer-regions", claimed=False,
            question="regions",
        )
        self.client.force_login(self.viewer)
        page = self.client.get(ANALYTICS)
        self.assertContains(page, 'data-system="true"')
        self.assertContains(page, '>Pulse board</span><span class="badge">System</span>')
        self.assertNotContains(page, "Remove saved view: Pulse board")
        self.assertNotContains(page, "Delete template: Pulse board")
        self.assertContains(page, "Remove saved view: My regions")
        removed = self.client.post(f"/monitor/pinned-views/pins/{mine.pk}/remove")
        self.assertEqual(removed.status_code, 200, removed.content)
        self.assertFalse(Pin.objects.filter(pk=mine.pk).exists())
        self.assertTrue(Pin.objects.filter(pk=pin.pk).exists())
        after = self.client.get(ANALYTICS)
        self.assertNotContains(after, "My regions")
        self.assertContains(after, '>Pulse board</span><span class="badge">System</span>')

        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(ANALYTICS), "Pulse board")

        self.client.force_login(self.owner)
        self.assertContains(self.client.get(ANALYTICS), "Pulse board")
        retired = self.client.post(f"{POLICY}/retire", {"template": pin.template_key})
        self.assertEqual(retired.status_code, 200, retired.content)
        self.assertTrue(Pin.objects.get(pk=pin.pk).retired)
        for person in (self.owner, self.viewer, self.admin):
            self.client.force_login(person)
            self.assertNotContains(self.client.get(ANALYTICS), "Pulse board")

    def _rows(self):
        connection = MagicMock()
        self.cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        self.cursor.fetchall.return_value = [("junglestem-com", now, now, {"state": "up"})]
        return _Websites(connection)


class _Websites:
    """The websites read's staged cursor, patched the same way the template load tests patch it."""

    def __init__(self, connection):
        self.connection = connection
        self.patches = (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction"),
        )

    def __enter__(self):
        for item in self.patches:
            item.start()
        return self

    def __exit__(self, *exc):
        for item in reversed(self.patches):
            item.stop()
        return False
