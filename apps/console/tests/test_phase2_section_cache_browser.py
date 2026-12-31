"""Real browser coverage for the page-state cache rollout."""
import os
import re
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.canopy import services as canopy
from apps.commondata.collector.vault import KEY_ENV
from apps.intake import services as intake
from config.testkit import RealCommitTestCase, World

DRAFT = "draft-only-phase-two"
STORED_VALUE = "stored-browser-fixture"


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render these surfaces")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class PhaseTwoCacheBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def setUp(self):
        from playwright.sync_api import expect

        self.expect = expect
        self.world = World()
        self.client.force_login(self.world.olive)
        self.browser = None

    def open(self, path="/"):
        from playwright.sync_api import sync_playwright

        if self.browser is None:
            playwright = self.enterContext(sync_playwright())
            self.browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            self.addCleanup(self.browser.close)
        page = self.browser.new_page()
        page.set_default_timeout(8000)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
        page.goto(self.live_server_url + path)
        page.evaluate("window.phaseTwoDocument = true")
        return page

    def sidebar(self, page, label):
        link = page.get_by_role("navigation", name="Primary").get_by_role("link", name=label, exact=True, include_hidden=True)
        # Open the disclosure ancestors as a user would before choosing the link.
        link.evaluate("link => { for (let d = link.closest('details'); d; d = d.parentElement.closest('details')) d.open = true; }")
        return link

    def expect_home(self, page):
        self.expect(page).to_have_url(self.live_server_url + "/")
        self.expect(page.locator('#main > [data-section-title="Home · Agora"]')).to_be_visible()

    def home(self, page):
        self.sidebar(page, "Home").click()
        self.expect_home(page)

    def warm(self, page, action, path, refresh, check):
        """Hold the one catch-up request while inspecting the actual warm paint."""
        blocked = []

        def catch_up(route):
            blocked.append(route)

        match = re.compile(rf"^{re.escape(self.live_server_url + refresh)}(?:\?|$)")
        page.route(match, catch_up)
        action()
        self.expect(page).to_have_url(self.live_server_url + path)
        self.assertTrue(page.evaluate("window.phaseTwoDocument"))
        section = page.locator("#main > [data-section-cache]")
        self.expect(section).to_be_visible()
        html = section.evaluate("(section) => section.outerHTML")
        for forbidden in (DRAFT, STORED_VALUE, "csrfmiddlewaretoken", "data-reveal", "data-credential",
                          'method="post"', "hx-post", "hx-put", "hx-patch", "hx-delete", "scrollTop", "scrollLeft"):
            self.assertFalse(forbidden in html, "Warm paint contained excluded markup or values")
        self.assertEqual(page.evaluate("document.getElementById('main').scrollTop"), 0)
        check(section)
        with page.expect_response(match):
            page.wait_for_function("() => document.querySelector('#main .htmx-request')")
            self.assertEqual(len(blocked), 1)
            query = parse_qs(urlsplit(blocked[0].request.url).query)
            blocked[0].continue_()
        page.unroute(match, catch_up)
        return query

    def test_integrations_reloads_controls_and_selected_sidecar_without_secret_or_draft(self):
        path = reverse("console:partner_integrations")
        detail = reverse("console:partner_integration_detail", args=["github"])
        with patch.dict(os.environ, {KEY_ENV: Fernet.generate_key().decode()}):
            call_command("seed_collector_config", org_node_id=self.world.north.pk, verbosity=0)
            response = self.client.post(detail, {
                "action": "save", "department": "operations", "GITHUB_TOKEN": STORED_VALUE,
            }, HTTP_HOST="localhost")
            self.assertEqual(response.status_code, 302, response.context["error"] if response.context else "")
            page = self.open()
            self.sidebar(page, "Integrations").click()
            page.locator("#edit-github").click()
            dialog = page.locator("#shell-detail")
            self.expect(dialog).to_be_visible()
            dialog.get_by_role("button", name="Reveal", exact=True).first.click()
            self.expect(dialog.locator("input[readonly][type=text]")).to_have_value(STORED_VALUE)
            dialog.locator("[data-credential-rotate]").first.click()
            dialog.locator("#replacement-GITHUB_TOKEN .code-value").fill(DRAFT)
            # Browser Back can leave a modal; it also exercises the history entry.
            page.go_back()
            self.expect_home(page)

            def check(section):
                self.expect(section.locator("#edit-github")).to_be_visible()
                self.expect(section.locator("#system-beat-seconds")).to_have_count(0)

            self.warm(page, page.go_forward, path, path, check)
            self.expect(dialog).to_be_visible()
            self.expect(dialog.locator("input[readonly][type=password]")).to_be_visible()
            self.expect(dialog.locator("#replacement-GITHUB_TOKEN .code-value")).to_have_value("")
            self.expect(page.locator("#system-beat-seconds")).to_be_attached()
            page.keyboard.press("Escape")
            self.home(page)
            self.warm(page, self.sidebar(page, "Integrations").click, path, path, check)
            self.expect(dialog).not_to_be_visible()

    def test_endpoint_registries_restore_search_shape_and_selection(self):
        owner, location = self.world.olive, self.world.loc_north
        device_type = f"meter_{uuid4().hex[:8]}"
        canopy.create_device_type(owner, key=device_type, label="Meter")
        gateway = canopy.create_gateway(owner, location_id=location.pk, identifier="gw-phase-two")
        device = canopy.create_device(owner, device_type_key=device_type, gateway_id=gateway.pk, identifier="dev-phase-two")
        twin = canopy.create_twin(owner, location_id=location.pk, label="Twin phase two")
        canopy.create_sensor(owner, device_id=device.pk, twin_id=twin.pk, key="sensor_phase_two")
        for number in range(25):
            canopy.create_gateway(owner, location_id=location.pk, identifier=f"gw-phase-{number:02}")
        for label, search in (
            ("Twins", "Twin phase"), ("Gateways", "gw-phase"), ("Sensors", "sensor_phase"), ("Devices", "dev-phase"),
        ):
            with self.subTest(registry=label):
                page = self.open()
                section = label.lower()
                if section == "gateways":
                    path, refresh = reverse("admin_gateways_view"), reverse("admin_gateways_refresh")
                else:
                    path = reverse("canopy_registry", args=[section])
                    refresh = reverse("canopy_registry_refresh", args=[section])
                self.sidebar(page, label).click()
                page.locator("#registry-create summary").click()
                page.locator("#registry-add-fields input:not([type=hidden])").first.fill(DRAFT)
                with page.expect_response(lambda response: urlsplit(response.url).path == path):
                    page.locator("#registry-search").fill(search)
                if section == "gateways":
                    self.expect(page.locator("#registry-results").get_by_role("link", name="Next")).to_be_visible()
                    page.locator("#registry-results").get_by_role("link", name="Hostname").click()
                    self.expect(page.locator('#registry-results th[aria-sort="ascending"]')).to_contain_text("Hostname")
                    page.locator("#registry-results").get_by_role("link", name="Next").click()
                    self.expect(page.locator("#registry-table-page")).to_have_value("2")
                page.locator("#registry-results [data-shell-detail]").first.click()
                self.expect(page.locator("#shell-detail")).to_be_visible()
                page.go_back()
                self.expect_home(page)

                def check(warm):
                    self.expect(warm.locator("#registry-search")).to_have_value(search)
                    self.expect(warm.locator("#registry-create")).to_have_attribute("open", "")
                    self.expect(warm.locator("#registry-add-fields form")).to_have_count(0)

                query = self.warm(page, page.go_forward, path, refresh, check)
                self.assertEqual(query["q"], [search])
                if section == "gateways":
                    self.assertEqual((query["sort"], query["page"]), (["hostname"], ["2"]))
                self.expect(page.locator("#shell-detail")).to_be_visible()
                self.expect(page.locator("#registry-add-fields form")).to_be_attached()
                page.keyboard.press("Escape")
                self.home(page)
                self.warm(page, self.sidebar(page, label).click, path, refresh, check)
                page.close()

    def test_thresholds_targets_and_routing_rehydrate_forms_and_keep_list_queries(self):
        for label, name, query, form in (
            ("Thresholds", "canopy_thresholds", "", "#set-threshold"),
            ("Targets", "canopy_targets", "?target_sort=address&target_sort_dir=desc", "#add-target"),
            ("Routing", "canopy_routing", "?route_sort=metric&route_sort_dir=asc", "#route-threshold"),
        ):
            with self.subTest(panel=label):
                path = reverse(name)
                page = self.open(path + query)
                self.expect(page.locator(form)).to_be_visible()
                if label != "Routing":
                    page.locator(f"{form} input:not([type=hidden])").first.fill(DRAFT)
                else:
                    page.locator(form).evaluate(
                        "(form, value) => form.querySelector('select').append(new Option(value, value, true, true))",
                        DRAFT,
                    )
                self.home(page)

                def check(section):
                    self.expect(section.locator("table")).to_be_visible()
                    self.expect(section.locator(form)).to_have_count(0)

                self.warm(page, page.go_back, path + query, path, check)
                self.expect(page.locator(form)).to_be_visible()
                page.go_forward()
                self.expect_home(page)
                self.warm(page, self.sidebar(page, label).click, path + query, path, check)
                self.expect(page.locator(form)).to_be_visible()
                page.close()

    def test_hydration_waits_until_focus_returns(self):
        path = reverse("canopy_thresholds")
        page = self.open(path)
        self.home(page)
        page.evaluate("""() => {
            window.realHasFocus = document.hasFocus;
            document.hasFocus = () => false;
            window.dispatchEvent(new Event("blur"));
        }""")

        def return_to_thresholds():
            self.sidebar(page, "Thresholds").click()
            driver = page.locator("[data-section-hydrator]")
            self.expect(driver).to_be_attached()
            self.expect(driver).not_to_have_attribute("data-section-wait", "")
            self.expect(driver).not_to_have_class(re.compile(r"htmx-request"))
            page.evaluate("""() => {
                document.hasFocus = window.realHasFocus;
                window.dispatchEvent(new Event("focus"));
            }""")

        self.warm(page, return_to_thresholds, path, path,
                  lambda section: self.expect(section.locator("#set-threshold")).to_have_count(0))
        self.expect(page.locator("#set-threshold")).to_be_visible()

    def test_business_events_retains_date_range_and_sort(self):
        path = reverse("notifications:events")
        query = "?range=7d&sort=type&dir=asc"
        refresh = reverse("notifications:events_refresh")
        page = self.open(path + query)
        page.add_style_tag(content="#main { max-height: 100px; overflow: auto }")
        scroll = page.locator("#main").evaluate("(main) => { main.scrollTop = 60; return main.scrollTop; }")
        self.assertGreater(scroll, 0)
        self.home(page)

        def check(section):
            self.expect(section.locator("#event-range")).to_have_value("7d")
            self.expect(section.locator("th[aria-sort=ascending]")).to_contain_text("Type")

        self.warm(page, page.go_back, path + query, refresh, check)
        page.go_forward()
        self.warm(page, self.sidebar(page, "Business events").click, path + query, refresh, check)

    def test_client_intakes_retains_archived_tab_and_page(self):
        intake.ClientRecord.objects.bulk_create([
            intake.ClientRecord(organization_name=f"Archived intake {i}", token=f"intake-fixture-{i}",
                                source=intake.ClientRecord.OWNER, archived_at=timezone.now())
            for i in range(26)
        ])
        path = reverse("intake:admin_list")
        query = "?tab=archived&page=2"
        page = self.open(path + query)
        self.home(page)

        def check(section):
            self.expect(section.get_by_role("link", name="Archived", exact=True)).to_have_attribute("aria-current", "page")
            self.expect(section.get_by_role("navigation", name="Pages").locator("[aria-current]")).to_have_text("2")
            self.expect(section.get_by_role("button", name="Start intake")).to_have_count(0)
            self.assertNotIn("intake-fixture-", section.inner_html())

        self.warm(page, page.go_back, path + query, path, check)
        self.expect(page.get_by_role("button", name="Start intake")).to_be_visible()
        page.go_forward()
        self.warm(page, self.sidebar(page, "Client intakes").click, path + query, path, check)
