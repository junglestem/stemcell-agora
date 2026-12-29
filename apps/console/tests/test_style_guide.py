from django.test import TestCase
from django.urls import reverse

from config.testkit import World, member


class StyleGuideTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        cls.owner = world.olive
        cls.admin = member(
            world.olive, world.acme, "admin@acme.example",
            (world.acme_root, "agora.tenant_admin"),
        )

    def test_guide_requires_the_tenant_owner(self):
        url = reverse("style_guide")
        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("console:home")), url)

        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("console:home")), url)
        response = self.client.get(url)
        for tone in ("info", "positive", "warning", "negative", "neutral", "prominent"):
            self.assertContains(response, f"callout--{tone}")
        self.assertContains(response, "API | Connected")
        self.assertContains(response, "API | Broken")
        self.assertContains(response, "Example API interruption")
        self.assertContains(self.client.get(url, {"page": "2"}), "Example API recovery")
        self.assertEqual(self.client.post(url).status_code, 405)

    def test_client_deployments_do_not_mount_the_guide(self):
        url = reverse("style_guide")
        self.client.force_login(self.owner)
        with self.settings(ROOT_URLCONF="config.client_urls"):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertNotContains(self.client.get(reverse("console:home")), url)
