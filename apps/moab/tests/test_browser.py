"""Signed-in shell route and interaction regression."""
import json
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connections
from django.test import override_settings

from apps.canopy import services as canopy
from config.testkit import PASSWORD, RealCommitTestCase, World


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class ShellBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_signed_in_navigation_search_and_documents(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.composer_client import Completion

        fixture = World()
        call_command("seed_collector_config", org_node_id=fixture.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute(
                "UPDATE public.collector_integration SET enabled = true WHERE integration_key = ANY(%s)",
                [["websites", "github", "godaddy", "plaid"]],
            )
        canopy.create_gateway(fixture.olive, location_id=fixture.loc_north.pk, identifier="shell-gateway", name="shell-gateway")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            def plain_glyph(button):
                button.hover()
                expect(button).to_have_css("border-top-width", "0px")
                expect(button).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                expect(button).to_have_css("box-shadow", "none")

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
            device_add = account.locator("main .registry-add > summary")
            expect(device_add).to_have_text("Add device")
            device_style = device_add.evaluate("""el => {
                const style = getComputedStyle(el);
                return {
                    fontWeight: style.fontWeight, cursor: style.cursor,
                    backgroundColor: style.backgroundColor, borderTopWidth: style.borderTopWidth,
                    paddingTop: style.paddingTop, paddingLeft: style.paddingLeft, fontSize: style.fontSize,
                };
            }""")
            account.locator(".shell-navigation").get_by_role("link", name="Gateways", exact=True).click()
            expect(account.locator("h1")).to_contain_text("Gateways")
            account.wait_for_load_state()
            account.get_by_role("link", name="View shell-gateway").click()
            detail = account.get_by_role("dialog", name="Gateways details")
            expect(detail).to_be_visible()
            expect(detail).to_contain_text("shell-gateway")
            expect(account.locator(".registry-table")).to_be_visible()
            close_detail = detail.get_by_role("button", name="Close detail")
            plain_glyph(close_detail)
            close_detail.click()
            expect(detail).not_to_be_visible()
            account.keyboard.press("Control+k")
            expect(search).to_be_focused()
            search.press("Escape")
            expect(account.locator("#shell-search")).not_to_be_visible()

            links = set(account.locator(".shell-sidebar a[href], #shell-search a[href]").evaluate_all(
                "(links) => links.map(link => link.getAttribute('href'))"
            ))
            self.assertIn("/monitor/logs/audit/", links)
            self.assertIn("/configure/conduits/mqtt/", links)
            self.assertIn("/help/data-dictionary/", links)
            self.assertIn("/help/runbooks/", links)
            self.assertNotIn("/observe/connections/broker/", links)
            self.assertNotIn("/orient/sources/documents/", links)
            self.assertGreaterEqual(len(links), 18)
            for path in sorted(links):
                if not path.startswith("/"):
                    continue
                with self.subTest(route=path):
                    self.assertEqual(account.goto(f"{self.live_server_url}{path}").status, 200)
                    expect(account.locator(".shell-sidebar")).to_be_visible()
                    expect(account.locator(".topbar, .app-switcher, .rightbar, #eraser")).to_have_count(0)

            metrics_url = f"{self.live_server_url}/configure/telemetry/metrics/"
            for old in ("/monitor/telemetry/metrics/", "/observe/telemetry/metrics/"):
                account.goto(f"{self.live_server_url}{old}")
                expect(account).to_have_url(metrics_url)
                expect(account.get_by_role("navigation", name="Breadcrumb")).to_have_text(
                    "Home / Configure / Telemetry / Metrics"
                )
            rail = account.locator(".shell-navigation")
            expect(rail.get_by_role("link", name="Metrics", exact=True)).to_have_attribute("aria-current", "page")

            account.goto(f"{self.live_server_url}/settings/")
            with account.expect_response(lambda response: response.url.endswith("/settings/moab/preferences")
                                         and response.request.method == "POST") as saved:
                account.get_by_label("Appearance").select_option("dark")
            self.assertEqual(saved.value.status, 200)
            expect(account.locator("html")).to_have_attribute("data-theme", "dark")

            for path in ("/orient/sources/documents/", "/orient/ask/documents/"):
                self.assertEqual(account.goto(f"{self.live_server_url}{path}").status, 404)
            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.get_by_role("button", name="Scope", exact=True).click()
            scope = account.get_by_role("dialog", name="Scope")
            integrations = scope.locator("#selector-integrations")
            expect(integrations.get_by_role("button")).to_have_count(4)
            websites = integrations.locator('[data-key="websites"]')
            expect(websites.locator("img")).to_have_css("filter", "none")
            expect(websites).to_have_css("opacity", "0.45")
            account.evaluate("document.documentElement.dataset.theme = 'light'")
            for key in ("github", "godaddy", "plaid"):
                row = integrations.locator(f'[data-key="{key}"]')
                expect(row).to_have_attribute("aria-pressed", "false")
                expect(row.locator("img")).to_have_css("filter", "brightness(0.3)")
            for key in ("github", "godaddy", "plaid"):
                account.goto(f"{self.live_server_url}/monitor/analytics/sources/{key}/")
                expect(scope).to_be_visible()
                account.evaluate("document.documentElement.dataset.theme = 'light'")
                row = integrations.locator(f'[data-key="{key}"]')
                expect(row).to_have_attribute("aria-pressed", "true")
                expect(row.locator("img")).to_have_css("filter", "brightness(0.3)")
            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.get_by_role("button", name="Scope", exact=True).click()
            expect(integrations.locator('[data-key="github"] img')).to_have_css("filter", "none")
            close_scope = scope.get_by_role("button", name="Close scope")
            plain_glyph(close_scope)
            close_scope.click()
            expect(scope).not_to_be_visible()
            account.get_by_role("button", name="Scope", exact=True).click()
            self.assertTrue(scope.locator("#selector").evaluate(
                "integrations => integrations.nextElementSibling.id === 'documents'"
            ))
            csrf = account.locator('meta[name="csrf-token"]').get_attribute("content")
            add_document = account.get_by_role("button", name="Add document", exact=True)
            document_style = add_document.evaluate("""el => {
                const style = getComputedStyle(el);
                return {
                    fontWeight: style.fontWeight, cursor: style.cursor,
                    backgroundColor: style.backgroundColor, borderTopWidth: style.borderTopWidth,
                    paddingTop: style.paddingTop, paddingLeft: style.paddingLeft, fontSize: style.fontSize,
                    tag: el.tagName, className: el.className,
                };
            }""")
            self.assertEqual(document_style.pop("tag"), "BUTTON")
            self.assertIn("registry-add", document_style.pop("className"))
            self.assertEqual(document_style, device_style)
            add_document.click()
            upload_dialog = account.get_by_role("dialog", name="Add documents")
            expect(upload_dialog).to_be_visible()
            with account.expect_response(lambda response: response.url.endswith("/sources/documents/upload")) as upload:
                upload_dialog.locator("#upload-input").set_input_files(
                    {"name": "private.csv", "mimeType": "text/csv", "buffer": b"region,total\nNorth,10\n"}
                )
            uploaded = upload.value
            self.assertEqual(uploaded.status, 201)
            document_key = uploaded.json()["uploaded"]["key"]
            close_upload = upload_dialog.get_by_role("button", name="Close", exact=True)
            plain_glyph(close_upload)
            close_upload.click()
            expect(account.locator("#documents-files")).to_contain_text("private.csv")
            expect(account.get_by_role("meter", name="Free storage space")).to_be_visible()

            account.goto(f"{self.live_server_url}/monitor/pinned-views/")
            expect(account.locator("h1")).to_have_text("Pinned views")
            expect(account.locator("#ask, #thread")).to_have_count(0)
            account.get_by_role("button", name="Scope", exact=True).click()
            shelf = account.get_by_role("dialog", name="Pinned views")
            expect(shelf.get_by_text("No saved views")).to_be_visible()
            expect(shelf.get_by_text("ABOS data")).to_have_count(0)
            plain_glyph(shelf.get_by_role("button", name="Close scope"))

            interaction = "browser-pin"
            completion = Completion(json.dumps({
                "interpretation": "Revenue by region.",
                "queries": [{"id": "sales", "entity": "data", "select": ["region", "total"]}],
                "lang": 'root = Stack([d])\nd = DataTable("Sales", "sales", ["region", "total"])',
            }), "test/model", 0, 0, 0, None)
            with patch("apps.moab.composer_client.complete", return_value=completion) as model:
                answer = account.request.post(
                    f"{self.live_server_url}/monitor/analytics/ask/query", headers={"X-CSRFToken": csrf},
                    data={"question": "Show revenue by region.", "interaction": interaction,
                          "integration": document_key},
                )
                self.assertEqual(answer.status, 200)
                pin = account.request.post(
                    f"{self.live_server_url}/monitor/pinned-views/pins", headers={"X-CSRFToken": csrf},
                    data={"answer": answer.json()["feedback_token"], "interaction": interaction},
                )
                self.assertEqual(pin.status, 201)
                account.reload()
                account.get_by_role("button", name="Scope", exact=True).click()
                shelf.get_by_role("button", name="Show revenue by region.", exact=True).click()
                result = account.locator("#pinned-result")
                expect(result.get_by_role("cell", name="North")).to_be_visible()
                account.get_by_role("button", name="Scope", exact=True).click()
                remove_pin = shelf.get_by_role("button", name="Remove saved view: Show revenue by region.")
                plain_glyph(remove_pin)
                remove_pin.click()
                expect(result).to_be_hidden()
                expect(account.get_by_text("No saved views")).to_be_visible()
                model.assert_called_once()


            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.get_by_role("button", name="Scope", exact=True).click()
            with account.expect_response(lambda response: response.url.endswith("/remove")) as removal:
                remove = scope.get_by_role("button", name="Delete document: private.csv", exact=True)
                remove.hover()
                expect(remove).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                expect(remove).to_have_css("border-top-width", "0px")
                expect(remove).to_have_css("box-shadow", "none")
                remove.click()
            self.assertEqual(removal.value.status, 200)
            expect(scope.get_by_text("private.csv")).to_have_count(0)

            guest = browser.new_page()
            for path in ("/", "/monitor/telemetry/gateways/", "/monitor/analytics/", "/settings/"):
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
            account.goto(f"{self.live_server_url}/monitor/analytics/")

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

            scope = account.locator("#scope-card")
            account.get_by_role("button", name="Scope", exact=True).click()
            width, previous_width = scope.evaluate("""card => [
                card.getBoundingClientRect().width,
                Math.min(innerWidth, Math.max(30 * parseFloat(getComputedStyle(document.documentElement).fontSize), innerWidth * 0.42)),
            ]""")
            self.assertAlmostEqual(width, previous_width / 2, delta=1)
            baseline = scope.get_by_role("button", name="ABOS data")
            expect(baseline).to_have_attribute("aria-current", "true")
            expect(baseline.locator("svg, img")).to_have_count(0)
            expect(scope.get_by_text("App Integrations")).to_be_visible()
            expect(scope.get_by_text("Documents", exact=True)).to_be_visible()
            expect(scope.get_by_text("Pinned views", exact=True)).to_have_count(0)
            expect(scope.get_by_role("button", name="Add document", exact=True)).to_be_visible()
            gauge = scope.evaluate("""card => {
                const list = card.querySelector("#documents-files");
                const gauge = card.querySelector("#upload-gauge");
                const bottom = gauge.getBoundingClientRect().bottom;
                for (let i = 0; i < 50; i++) {
                    const row = document.createElement("div");
                    row.className = "src doc";
                    row.textContent = "Document " + i;
                    list.append(row);
                }
                list.scrollTop = list.scrollHeight;
                return {scrollTop: list.scrollTop, before: bottom, after: gauge.getBoundingClientRect().bottom,
                    listBottom: list.getBoundingClientRect().bottom, gaugeTop: gauge.getBoundingClientRect().top};
            }""")
            self.assertGreater(gauge["scrollTop"], 0, gauge)
            self.assertAlmostEqual(gauge["before"], gauge["after"], delta=1)
            self.assertGreaterEqual(gauge["gaugeTop"], gauge["listBottom"])
            account.keyboard.press("Escape")
            self.assertTrue(account.locator("#dock").evaluate("""dock => {
                const page = dock.closest("main");
                const bottom = innerHeight - parseFloat(getComputedStyle(page).paddingBottom);
                return Math.abs(dock.getBoundingClientRect().bottom - bottom) < 1;
            }"""))

            question = account.locator("#dock .ask #question")
            expect(question).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            expect(question).to_have_css("padding-top", "8px")
            expect(question).to_have_css("padding-left", "0px")
            expect(question).to_have_css("font-size", "16px")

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

    def test_nav_weights_glyphs_and_full_width_bands(self):
        from playwright.sync_api import sync_playwright

        self.client.force_login(World().olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            account.context.add_cookies([
                {"name": session.key, "value": session.value, "url": self.live_server_url},
            ])

            def measure():
                return account.evaluate("""() => {
                    const sidebar = document.querySelector(".shell-sidebar");
                    const side = sidebar.getBoundingClientRect();
                    const innerRight = side.right - parseFloat(getComputedStyle(sidebar).borderRightWidth);
                    const nav = document.querySelector(".shell-navigation");
                    const links = [...nav.querySelectorAll(".shell-link")];
                    const paint = (el) => {
                        const style = getComputedStyle(el);
                        const box = el.getBoundingClientRect();
                        return {
                            title: el.getAttribute("title"),
                            tag: el.tagName,
                            bg: style.backgroundColor,
                            color: style.color,
                            weight: style.fontWeight,
                            radius: style.borderTopLeftRadius,
                            left: box.left,
                            right: box.right,
                            glyphs: [...el.children].filter(node => node.tagName.toLowerCase() === "svg").length,
                            chevron: !!el.querySelector(".shell-chevron"),
                        };
                    };
                    const rows = links.map(el => ({...paint(el), top: !el.closest("li").parentElement.closest("li")}));
                    const opaque = rows.filter(row => row.bg !== "rgba(0, 0, 0, 0)");
                    const current = document.querySelector('.shell-navigation a[aria-current="page"]');
                    const rule = document.querySelector(".shell-bottom").getBoundingClientRect();
                    return {
                        sideLeft: side.left,
                        sideRight: innerRight,
                        ruleWidth: rule.width,
                        sideWidth: sidebar.clientWidth,
                        current: current ? current.getAttribute("title") : null,
                        opaque,
                        rows,
                    };
                }""")

            def full_width(row, snapshot):
                self.assertAlmostEqual(row["left"], snapshot["sideLeft"], delta=1, msg=row["title"])
                self.assertAlmostEqual(row["right"], snapshot["sideRight"], delta=1, msg=row["title"])
                self.assertEqual(row["radius"], "0px", row["title"])

            account.goto(f"{self.live_server_url}/")
            home = measure()
            self.assertEqual(home["current"], "Home")
            self.assertEqual([row["title"] for row in home["opaque"]], ["Home"])
            full_width(home["opaque"][0], home)
            self.assertEqual(home["opaque"][0]["weight"], "700")
            self.assertAlmostEqual(home["ruleWidth"], home["sideWidth"], delta=1)
            parents = [row for row in home["rows"] if row["top"]]
            child_rows = [row for row in home["rows"] if not row["top"]]
            self.assertTrue(all(row["glyphs"] == 1 for row in parents), parents)
            self.assertTrue(child_rows)
            self.assertEqual([row["title"] for row in child_rows if row["glyphs"]], ["Departments"])

            account.goto(f"{self.live_server_url}/health/business-events/")
            events = measure()
            self.assertEqual(events["current"], "Business events")
            self.assertEqual([row["title"] for row in events["opaque"]], ["Business events"])
            full_width(events["opaque"][0], events)
            health = next(row for row in events["rows"] if row["title"] == "Health & Events")
            idle = next(row for row in events["rows"] if row["title"] == "Configure")
            self.assertEqual(health["bg"], "rgba(0, 0, 0, 0)")
            self.assertEqual(health["color"], idle["color"])
            self.assertEqual(health["weight"], "400")
            self.assertEqual(health["glyphs"], 1)
            self.assertEqual(next(row["glyphs"] for row in events["rows"] if row["title"] == "Business events"), 0)
            self.assertEqual(next(row["glyphs"] for row in events["rows"] if row["title"] == "Notifications"), 0)

            account.locator('.shell-navigation summary[title="Configure"]').hover()
            hovered = measure()
            configure = next(row for row in hovered["opaque"] if row["title"] == "Configure")
            selected = next(row for row in hovered["opaque"] if row["title"] == "Business events")
            full_width(configure, hovered)
            self.assertEqual(configure["weight"], "400")
            self.assertEqual(configure["color"], idle["color"])
            self.assertNotEqual(configure["bg"], selected["bg"])
            self.assertEqual(selected["color"], events["opaque"][0]["color"])

            account.locator("main").hover()
            account.evaluate("""() => {
                document.documentElement.dataset.theme = "dark";
                document.documentElement.dataset.palette = "editorial";
            }""")
            themed = measure()
            self.assertEqual([row["title"] for row in themed["opaque"]], ["Business events"])
            self.assertNotEqual(themed["opaque"][0]["bg"], events["opaque"][0]["bg"])
            self.assertNotEqual(themed["opaque"][0]["color"], events["opaque"][0]["color"])
            full_width(themed["opaque"][0], themed)
            themed_health = next(row for row in themed["rows"] if row["title"] == "Health & Events")
            self.assertEqual(themed_health["bg"], "rgba(0, 0, 0, 0)")
            self.assertNotEqual(themed_health["color"], themed["opaque"][0]["color"])

            account.goto(f"{self.live_server_url}/settings/")
            settings_page = measure()
            self.assertEqual([row["title"] for row in settings_page["opaque"]], ["Settings"])
            full_width(settings_page["opaque"][0], settings_page)
            self.assertEqual(settings_page["opaque"][0]["glyphs"], 1)
            help_row = next(row for row in settings_page["rows"] if row["title"] == "Get Help")
            self.assertEqual(help_row["bg"], "rgba(0, 0, 0, 0)")
            self.assertEqual(help_row["glyphs"], 1)
            account.locator('.shell-navigation summary[title="Get Help"]').hover()
            help_hover = measure()
            help_band = next(row for row in help_hover["opaque"] if row["title"] == "Get Help")
            full_width(help_band, help_hover)
            covered = account.evaluate("""() => {
                const row = document.querySelector('.shell-navigation summary[title="Get Help"]');
                const box = row.getBoundingClientRect();
                const hit = document.elementFromPoint(box.left + 4, box.top - 4);
                return hit === row;
            }""")
            self.assertTrue(covered)
            browser.close()
