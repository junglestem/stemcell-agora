from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from lxml import html

from config.testkit import World, member


class StyleGuideTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["slug"])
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

        self.client.force_login(self.owner)
        response = self.client.get(url)
        for tone in ("info", "positive", "warning", "negative", "neutral", "prominent"):
            self.assertContains(response, f"callout--{tone}")
        self.assertContains(response, "The Analytics composer row and template star follow this guide.")
        self.assertContains(response, "Saving a template from Analytics records that label.")
        self.assertContains(response, "A fresh QuickBooks context opens QBO-01, with that star filled, until the viewer stars a template of their own.")
        self.assertContains(response, "Pressing the filled star clears the default, and the next visit stays clear.")
        self.assertContains(response, 'id="analytics-print-guide"')
        self.assertContains(response, "Include every table row, the selected period, date range, and applied filters.")
        self.assertContains(response, "API | Connected")
        self.assertContains(response, "API | Broken")
        self.assertContains(response, 'aria-label="Payload | No data yet upstream"')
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
        self.assertContains(response, "The order is fixed, and the layout does not shift between Cache, Local, and Remote.")
        self.assertContains(response, "It is not a Cache badge.")
        self.assertNotContains(response, "beside each query in the Analytics provenance header")
        page = html.fromstring(response.content)
        lines = page.xpath('//div[@class="query-response-examples"]/div[@class="query-response-info"]')
        self.assertEqual(len(lines), 3)
        routes = []
        for line in lines:
            children = line.xpath('./*')
            self.assertEqual(len(children), 3)
            self.assertTrue(children[0].get("class", "").startswith("badge query-provenance--"))
            self.assertEqual(children[1].get("class"), "query-response-model")
            self.assertEqual(children[2].get("class"), "query-response-observed")
            self.assertEqual(children[0].xpath('./span[@class="query-response-sizer"]/text()'), ["Remote"])
            self.assertGreaterEqual(len(children[1].xpath('./span[@class="query-response-sizer"]')), 1)
            routes.append(children[0].xpath('./span[@class="query-response-copy"]/text()')[0])
        self.assertEqual(routes, ["Cache", "Local", "Remote"])
        self.assertEqual(lines[0].xpath('./span[@class="query-response-model"]/span[@class="query-response-copy"]'), [])
        local_model = lines[1].xpath('./span[@class="query-response-model"]/span[@class="query-response-copy"]/text()')
        remote_model = lines[2].xpath('./span[@class="query-response-model"]/span[@class="query-response-copy"]/text()')
        self.assertEqual(local_model, remote_model)
        self.assertTrue(local_model and local_model[0].strip())
        self.assertEqual(
            [line.xpath('./span[@class="query-response-observed"]/text()')[0] for line in lines],
            ["observed 2h ago", "observed 57m ago", "observed just now"],
        )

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
