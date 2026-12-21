"""The standalone dashboard editor page is retired (#294). Profiles are the home for its templates."""
from django.test import TestCase, override_settings
from django.urls import NoReverseMatch, reverse

from config.testkit import World

HOST = "agora.junglestem.jstem.io"


@override_settings(ALLOWED_HOSTS=[HOST])
class RetiredEditorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()

    def test_the_standalone_editor_route_is_gone(self):
        with self.assertRaises(NoReverseMatch):
            reverse("shell:dashboard_editor")
        self.assertEqual(self.client.get("/monitor/analytics/templates/editor/", HTTP_HOST=HOST).status_code, 404)
        self.client.force_login(self.world.olive)
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Dashboard template editor")
