"""Per-user board rotation (#424): membership, dwell, and whose list it is."""
import json

from django.test import TestCase

from apps.moab.boards.models import Pin, UserPreference
from config.testkit import World, member

ANALYTICS = "/monitor/analytics/"
PREFERENCES = "/settings/moab/preferences"


class RotationPreferenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        cls.viewer = member(cls.world.olive, cls.world.acme, "viewer@example.test", (cls.world.north, "agora.site_user"))
        cls.alpha = Pin.objects.create(
            owner_sub=str(cls.owner.pk), kind=Pin.INTEGRATION, title="Alpha", spec_key="alpha", question="Alpha",
        )
        cls.beta = Pin.objects.create(
            owner_sub=str(cls.owner.pk), kind=Pin.INTEGRATION, title="Beta", spec_key="beta", question="Beta",
        )
        cls.theirs = Pin.objects.create(
            owner_sub=str(cls.viewer.pk), kind=Pin.INTEGRATION, title="Theirs", spec_key="theirs", question="Theirs",
        )
        cls.template = Pin.objects.create(
            owner_sub=str(cls.owner.pk), kind=Pin.TEMPLATE, title="Ops board", template_key="opsboard", version=1,
            spec_key="opsboard-v1", binding="exact", audience=[],
        )

    def post(self, body):
        return self.client.post(PREFERENCES, json.dumps(body), content_type="application/json")

    def stored(self, user):
        return UserPreference.objects.get(user_sub=str(user.pk)).values

    def player(self, response):
        html = response.content.decode()
        start = html.find('id="rotation-player"')
        self.assertGreater(start, 0)
        return html[html.rfind("<div", 0, start):html.find(">", start) + 1]

    def test_an_empty_rotation_has_no_play_control_and_uses_the_default_interval(self):
        self.client.force_login(self.owner)
        page = self.client.get(ANALYTICS)
        self.assertContains(page, 'id="rotation-seconds"')
        self.assertContains(page, 'value="20"')
        self.assertContains(page, ">seconds<")
        self.assertIn("hidden", self.player(page))
        self.assertContains(page, 'aria-label="Include Alpha in the rotation"')
        self.assertContains(page, 'aria-label="Include Beta in the rotation"')
        self.assertNotContains(page, 'data-rotation-id="%s" checked' % self.alpha.pk)

    def test_membership_and_interval_belong_to_the_viewer(self):
        self.client.force_login(self.owner)
        saved = self.post({"values": {
            "rotation_seconds": 15,
            "rotation_pins": [self.alpha.pk, self.beta.pk, self.theirs.pk],
            "rotation_templates": [self.template.template_key, "missing"],
            "smart_board": False,
        }})
        self.assertEqual(saved.status_code, 200, saved.content)
        body = saved.json()["preferences"]
        self.assertEqual(body["rotation_seconds"], 15)
        self.assertEqual(body["rotation_pins"], [self.alpha.pk, self.beta.pk])
        self.assertEqual(body["rotation_templates"], ["opsboard"])
        self.assertIs(body["smart_board"], False)
        page = self.client.get(ANALYTICS)
        html = page.content.decode()
        self.assertContains(page, 'value="15"')
        self.assertNotIn("hidden", self.player(page))
        self.assertNotContains(page, ">Play</button>")
        self.assertContains(page, 'id="rotation-toggle"')
        self.assertContains(page, 'aria-label="Play"')
        self.assertContains(page, 'd="M8 5v14l11-7z"')
        clear_end = html.index(">Clear board</button>") + len(">Clear board</button>")
        player_start = html.index('id="rotation-player"')
        ask_row_end = html.index("</div>", html.index("</div>", player_start) + len("</div>"))
        self.assertLess(clear_end, player_start)
        self.assertLess(player_start, ask_row_end)
        self.assertContains(page, 'data-rotation-id="%s" checked' % self.alpha.pk)
        self.assertContains(page, 'data-rotation-id="%s" checked' % self.beta.pk)
        self.assertContains(page, 'data-rotation-kind="template" data-rotation-id="opsboard" checked', count=2)

        self.client.force_login(self.viewer)
        other = self.post({"values": {"rotation_seconds": 40, "rotation_pins": [self.theirs.pk, self.alpha.pk]}})
        self.assertEqual(other.json()["preferences"]["rotation_seconds"], 40)
        self.assertEqual(other.json()["preferences"]["rotation_pins"], [self.theirs.pk])
        self.assertNotIn("rotation_templates", other.json()["preferences"])
        viewer_page = self.client.get(ANALYTICS)
        self.assertContains(viewer_page, 'value="40"')
        self.assertNotIn("hidden", self.player(viewer_page))
        self.assertNotContains(viewer_page, "Alpha")
        self.assertContains(viewer_page, 'data-rotation-id="%s" checked' % self.theirs.pk)
        cleared = self.post({"values": {"rotation_pins": []}})
        self.assertEqual(cleared.json()["preferences"]["rotation_pins"], [])
        self.assertIn("hidden", self.player(self.client.get(ANALYTICS)))

        self.client.force_login(self.owner)
        again = self.client.get(PREFERENCES)
        self.assertEqual(again.json()["preferences"]["rotation_seconds"], 15)
        self.assertEqual(again.json()["preferences"]["rotation_pins"], [self.alpha.pk, self.beta.pk])
        self.assertEqual(self.stored(self.owner)["rotation_seconds"], 15)
        self.assertEqual(self.stored(self.viewer)["rotation_seconds"], 40)
        self.assertNotIn(self.alpha.pk, self.stored(self.viewer)["rotation_pins"])

    def test_a_bad_interval_is_refused_and_leaves_the_saved_rotation(self):
        self.client.force_login(self.owner)
        self.post({"values": {"rotation_seconds": 15, "rotation_pins": [self.alpha.pk]}})
        for bad in (0, 3601, True, 1.5, "15", None):
            refused = self.post({"values": {"rotation_seconds": bad, "smart_board": True}})
            self.assertEqual(refused.status_code, 400, bad)
        self.assertEqual(self.stored(self.owner)["rotation_seconds"], 15)
        self.assertNotIn("smart_board", self.stored(self.owner))
        self.assertEqual(self.post({"values": {"rotation_pins": "alpha"}}).status_code, 400)
        self.assertEqual(self.post({"values": {"rotation_templates": [""]}}).status_code, 400)
        self.assertEqual(self.stored(self.owner)["rotation_pins"], [self.alpha.pk])
