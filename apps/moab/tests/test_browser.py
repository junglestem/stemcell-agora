"""Signed-in shell route and interaction regression."""
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import override_settings

from apps.canopy import services as canopy
from config.testkit import PASSWORD, RealCommitTestCase, World


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class ShellBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_signed_in_navigation_search_and_documents(self):
        from playwright.sync_api import expect, sync_playwright

        fixture = World()
        call_command("seed_collector_config", org_node_id=fixture.acme_root.pk, verbosity=0)
        canopy.create_gateway(fixture.olive, location_id=fixture.loc_north.pk, identifier="shell-gateway", name="shell-gateway")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            errors = []
            account.on("pageerror", lambda error: errors.append(str(error)))
            account.goto(self.live_server_url)
            expect(account).to_have_url(f"{self.live_server_url}/login/?next=/")
            account.get_by_role("textbox", name="Email").fill(fixture.olive.email)
            account.locator('input[name="password"]').fill(PASSWORD)
            account.get_by_role("button", name="Sign in", exact=True).click()
            expect(account.locator(".shell-sidebar")).to_be_visible()

            account.locator(".shell-account summary").click()
            for label in ("Account", "Security"):
                expect(account.locator(".shell-profile").get_by_role("link", name=label)).to_be_visible()
            expect(account.locator(".shell-profile").get_by_role("button", name="Log out")).to_be_visible()
            expect(account.locator(".shell-profile").get_by_text("Teams", exact=True)).to_have_count(0)
            account.keyboard.press("Escape")
            expect(account.locator(".shell-profile")).not_to_be_visible()

            account.get_by_role("button", name="Search", exact=True).click()
            search = account.get_by_role("searchbox", name="Search navigation")
            search.fill("Devices")
            expect(account.locator("#shell-search").get_by_role("link", name="Devices", exact=False)).to_be_visible()
            search.press("Enter")
            expect(account.locator("h1")).to_contain_text("Devices")
            account.get_by_role("navigation", name="Device catalog").get_by_role("link", name="Gateways", exact=True).click()
            expect(account.locator("h1")).to_contain_text("Gateways")
            account.wait_for_load_state()
            account.get_by_role("link", name="View shell-gateway").click()
            detail = account.get_by_role("dialog", name="Gateways details")
            expect(detail).to_be_visible()
            expect(detail).to_contain_text("shell-gateway")
            expect(account.locator(".registry-table")).to_be_visible()
            detail.get_by_role("button", name="Close detail").click()
            expect(detail).not_to_be_visible()
            account.keyboard.press("Control+k")
            expect(search).to_be_focused()
            search.press("Escape")
            expect(account.locator("#shell-search")).not_to_be_visible()

            links = set(account.locator(".shell-sidebar a[href], #shell-search a[href]").evaluate_all(
                "(links) => links.map(link => link.getAttribute('href'))"
            ))
            self.assertIn("/system/audit/", links)
            self.assertIn("/observe/connections/mqtt/", links)
            self.assertIn("/help/schema/", links)
            self.assertIn("/help/runbooks/", links)
            self.assertNotIn("/observe/connections/broker/", links)
            self.assertGreaterEqual(len(links), 18)
            for path in sorted(links):
                if not path.startswith("/"):
                    continue
                with self.subTest(route=path):
                    self.assertEqual(account.goto(f"{self.live_server_url}{path}").status, 200)
                    expect(account.locator(".shell-sidebar")).to_be_visible()
                    expect(account.locator(".topbar, .app-switcher, .rightbar, #eraser")).to_have_count(0)

            account.goto(f"{self.live_server_url}/settings/")
            with account.expect_response(lambda response: response.url.endswith("/settings/moab/preferences")
                                         and response.request.method == "POST") as saved:
                account.get_by_label("Appearance").select_option("dark")
            self.assertEqual(saved.value.status, 200)
            expect(account.locator("html")).to_have_attribute("data-theme", "dark")

            account.goto(f"{self.live_server_url}/orient/sources/documents/")
            csrf = account.locator('meta[name="csrf-token"]').get_attribute("content")
            uploaded = account.request.post(
                f"{self.live_server_url}/orient/sources/documents/upload",
                headers={"X-CSRFToken": csrf},
                multipart={"file": {"name": "private.csv", "mimeType": "text/csv", "buffer": b"region,total\nNorth,10\n"}},
            )
            self.assertEqual(uploaded.status, 201)
            account.reload()
            expect(account.locator("#documents-files")).to_contain_text("private.csv")
            guest = browser.new_page()
            for path in ("/", "/observe/registry/gateways/view", "/orient/boards/", "/settings/"):
                guest.goto(f"{self.live_server_url}{path}")
                expect(guest.locator('input[name="password"]')).to_be_visible()
                expect(guest.locator(".shell-sidebar")).to_have_count(0)
            self.assertEqual(errors, [])
            browser.close()

    def test_plaid_metrics_preserve_moab_components(self):
        from playwright.sync_api import expect, sync_playwright

        self.client.force_login(World().olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            account.context.add_cookies([
                {"name": session.key, "value": session.value, "url": self.live_server_url},
            ])
            account.goto(f"{self.live_server_url}/orient/boards/")

            account.get_by_role("button", name="Search", exact=True).click()
            search = account.get_by_role("searchbox", name="Search navigation")
            expect(search).to_have_css("min-height", "48px")
            expect(search).to_have_css("border-top-left-radius", "6px")
            expect(search).to_have_css("padding-left", "12px")
            search.press("Escape")

            title = account.locator("main.page h1")
            expect(title).to_have_css("font-weight", "650")
            self.assertTrue(title.evaluate("""async title => {
                const style = getComputedStyle(title);
                const faces = await document.fonts.load(`650 ${style.fontSize} Inter`, title.textContent);
                return style.fontFamily.startsWith("Inter,") &&
                    faces.some(face => face.status === "loaded" && face.weight === "100 900");
            }"""))

            # Render representative board markup under the real sibling stylesheet links.
            account.locator("main.page").evaluate("""page => {
                page.insertAdjacentHTML("beforeend", `
                    <section id="board-cascade-fixture">
                        <header class="moab-b-section-head"><h2>Board section</h2></header>
                        <select class="moab-b-select"><option>All sites</option></select>
                        <table class="moab-table"><thead><tr><th>Site</th></tr></thead></table>
                        <details class="moab-chart-table" open>
                            <summary>Figures</summary>
                            <table><thead><tr><th>Site</th></tr></thead></table>
                        </details>
                    </section>
                `);
            }""")
            board = account.locator("#board-cascade-fixture")
            expect(board.locator(".moab-b-select")).to_have_css("border-top-left-radius", "999px")
            expect(board.locator(".moab-b-select")).to_have_css("min-height", "0px")
            expect(board.locator(".moab-table th")).to_have_css("font-feature-settings", '"tnum"')
            expect(board.locator(".moab-table th")).to_have_css("padding-top", "4.8px")
            expect(board.locator(".moab-table th")).to_have_css("text-transform", "capitalize")
            expect(board.locator(".moab-chart-table table")).to_have_css("font-size", "14.4px")
            expect(board.locator(".moab-chart-table th")).to_have_css("padding-top", "1.6px")
            expect(board.locator("h2")).to_have_css("font-size", "19.2px")
            browser.close()
