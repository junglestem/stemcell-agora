from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from lxml import html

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

    def test_style_guide_is_linked_from_system_guide_for_owners_only(self):
        # Get Help keeps User Guide / Business Runbooks / Privacy Policy only;
        # Style guide is a System Guide reference for tenant owners (#720).
        url = reverse("style_guide")
        guide = reverse("core:app_help_view")
        for user, on_guide in ((self.owner, True), (self.admin, False)):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                home = self.client.get(reverse("console:home"))
                self.assertEqual(home.status_code, 200)
                nav = html.fromstring(home.content).xpath('//nav[@aria-label="Primary"]')[0]
                for section in ("Configure", "Get Help"):
                    group = nav.xpath('.//details[summary[@title=$title]]', title=section)
                    self.assertEqual(len(group), 1)
                    self.assertEqual(len(group[0].xpath('.//a[@href=$url]', url=url)), 0)
                self.assertNotContains(home, url)
                help_page = self.client.get(guide)
                self.assertEqual(help_page.status_code, 200)
                self.assertEqual(url in help_page.content.decode(), on_guide)

    def test_guide_requires_the_tenant_owner(self):
        url = reverse("style_guide")
        self.assertEqual(self.client.get(url).status_code, 302)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 404)

        self.client.force_login(self.owner)
        response = self.client.get(url)
        for tone in ("info", "positive", "warning", "negative", "neutral", "prominent"):
            self.assertContains(response, f"callout--{tone}")
        self.assertContains(response, "The Analytics composer row follows this guide.")
        self.assertContains(response, "API | Connected")
        self.assertContains(response, "API | Broken")
        self.assertContains(response, "Example API interruption")
        self.assertContains(response, "Email is read-only in this example.")
        self.assertContains(response, "commits on change through HTMX")
        self.assertContains(response, "Deliberate exception")
        self.assertContains(response, ">Enable</button>")
        self.assertNotContains(response, "Apply credential")
        self.assertNotContains(response, "Apply and enable")
        self.assertContains(response, 'id="credential-guide-vault-setup"')
        self.assertContains(response, 'id="credential-guide-setup"')
        for state, checked in (("on", "true"), ("off", "false")):
            switch_id = f"example-switch-{state}"
            self.assertContains(response, f'<span id="{switch_id}-label">Enabled</span>', html=True)
            self.assertContains(response, f'aria-labelledby="{switch_id}-label" aria-checked="{checked}"')
        self.assertContains(self.client.get(url, {"page": "2"}), "Example API recovery")
        self.assertEqual(self.client.post(url).status_code, 405)
        example = html.fromstring(response.content).xpath('//button[@data-delete-name="Example integration"]')
        self.assertEqual(len(example), 1)
        self.assertEqual(example[0].get("data-delete-kind"), "integration")
        self.assertEqual(example[0].get("data-delete-consequence"), "This example represents a permanent deletion.")
        self.assertIsNone(example[0].get("hx-confirm"))
        self.assertNotContains(response, "hx-confirm")

    def test_vault_setup_example_cannot_implicitly_submit_on_enter(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("style_guide"))
        page = html.fromstring(response.content)
        field, = page.xpath('//*[@id="credential-guide-vault-setup"]//input[@type="password"]')

        # Enter can only implicitly submit a form if the field has a form owner.
        self.assertFalse(field.xpath('ancestor::form'))
        self.assertIsNone(field.get("form"))
        self.assertIsNone(field.get("name"))

    def test_client_deployments_do_not_mount_the_guide(self):
        url = reverse("style_guide")
        self.client.force_login(self.owner)
        with self.settings(ROOT_URLCONF="config.client_urls"):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertNotContains(self.client.get(reverse("console:home")), url)

    def test_guides_pin_the_stock_palette_even_for_a_branded_tenant(self):
        self.client.force_login(self.owner)
        url = reverse("style_guide")
        with patch("apps.console.context_processors.core.resolve_tenant_theme", return_value="signal"):
            self.assertContains(self.client.get(reverse("console:home")), 'data-palette="signal"')
            for query in ({}, {"example": "sign-in"}):
                response = self.client.get(url, query)
                self.assertContains(response, 'data-palette="standard"')
                self.assertNotContains(response, 'data-theme-lock="default"')
                if query:
                    self.assertContains(response, 'class="login" inert')
