"""Analytics joins the shell's route-keyed section cache."""
import json
import re
from importlib.util import find_spec
from shutil import which
from urllib.parse import parse_qs
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connections
from django.test import TestCase, override_settings
from django.urls import reverse

from config.testkit import PASSWORD, RealCommitTestCase, World

HELD_BOARD = {
    "source": "composer",
    "feedback_token": "tok",
    "board": {"title": "Held status board", "description": "613 cache marker"},
    "interpretation": {
        "integration": {"key": "github", "display_name": "GitHub", "kind": "integration"},
        "summary": "Held status board",
        "queries": [{"entity": "status", "select": ["state"], "where": [], "order_by": []}],
    },
}


class AnalyticsSectionFragmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()

    def setUp(self):
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, verbosity=0)
        self.client.force_login(self.world.olive)

    def test_the_analytics_fragment_uses_the_shared_section_cache(self):
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_X_ABOS_SECTION": "true"}
        page = self.client.get("/monitor/analytics/")
        self.assertContains(page, 'title="Analytics" data-section-link')
        fragment = self.client.get("/monitor/analytics/", **headers)
        self.assertEqual(fragment.status_code, 200)
        body = fragment.content.decode()
        self.assertIn("data-section-cache", body)
        self.assertIn('data-section-class="analytics-page"', body)
        self.assertIn('id="question" name="question"', body)
        self.assertIn("data-section-draft", body)
        self.assertIn('id="board-view"', body)
        self.assertIn('id="board-view-canvas"', body)
        self.assertIn('id="rotation-seconds"', body)
        self.assertIn("data-section-selection", body)
        title = re.search(r'<input id="template-title"[^>]*>', body)
        self.assertIsNotNone(title)
        self.assertNotIn("data-section", title.group(0))
        self.assertIn("shell/shell.js", body)
        self.assertNotIn("<main", body)
        self.assertNotIn("<script src=", body)
        self.assertIn("X-ABOS-Section", fragment.headers["Vary"])
        self.assertIn("no-store", fragment.headers["Cache-Control"])
        scope = re.search(r'data-section-scope="([^"]+)"', body).group(1)
        refresh = self.client.get("/monitor/analytics/scope/", HTTP_HX_REQUEST="true")
        self.assertEqual(refresh.headers["X-ABOS-Section-Scope"], scope)
        health = self.client.get(reverse("console:integration_health"), **headers)
        self.assertContains(health, f'data-section-scope="{scope}"')
        home = self.client.get(reverse("console:home"), **headers)
        self.assertContains(home, "data-shell-section")
        self.assertNotContains(home, "data-section-cache")


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the section cache")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class AnalyticsSectionCacheBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_return_restores_the_board_without_holding_a_draft_or_a_cleared_board(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        analytics = self.live_server_url + "/monitor/analytics/"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(analytics)
            page.evaluate("""() => {
                window.__sectionPaints = 0;
                document.addEventListener("abos:section-painted", () => { window.__sectionPaints += 1; });
            }""")
            sidebar = page.get_by_role("navigation", name="Primary")
            home = sidebar.get_by_role("link", name="Home", exact=True)
            back = sidebar.get_by_role("link", name="Analytics", exact=True)
            github = page.locator('#selector-integrations .src[data-key="github"]')
            question = page.locator("#question")
            title = page.locator("h3.board-title", has_text="Held status board")

            page.locator("#open-scope").click()
            expect(page.locator("#scope-card")).to_be_visible()
            with page.expect_response(lambda response: response.url.endswith("/monitor/analytics/context") and response.request.method == "POST") as saved:
                github.click()
            self.assertEqual(saved.value.status, 200)
            expect(github).to_have_attribute("aria-pressed", "true")
            page.locator('#scope-card button[aria-label="Back to Analytics"]').click()
            expect(page.locator("#scope-card")).to_be_hidden()

            page.evaluate("""(payload) => {
                window.__askPayload = payload;
                window.__askCount = 0;
                const real = window.fetch.bind(window);
                window.fetch = async (input, init) => {
                    const url = typeof input === "string" ? input : (input && input.url) || "";
                    const method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
                    if (url.includes("/ask/query") && method === "POST") {
                        window.__askCount += 1;
                        await new Promise((resolve) => { window.__releaseAsk = resolve; });
                        return new Response(JSON.stringify(window.__askPayload), {
                            status: 200,
                            headers: {"Content-Type": "application/json"},
                        });
                    }
                    return real(input, init);
                };
            }""", HELD_BOARD)
            question.fill("What is the status?")
            cold_start = page.evaluate("performance.now()")
            question.press("Enter")
            page.wait_for_function("() => typeof window.__releaseAsk === 'function'")
            page.wait_for_timeout(1500)
            page.evaluate("() => { const release = window.__releaseAsk; window.__releaseAsk = null; release(); }")
            expect(title).to_be_visible()
            cold_ms = page.evaluate("(start) => performance.now() - start", cold_start)
            held_bytes = page.evaluate("() => new TextEncoder().encode(document.querySelector('[data-shell-section]').outerHTML).length")

            question.fill("half a ques")
            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            section_requests = []
            page.on("request", lambda request: section_requests.append(request.url.split("?", 1)[0]))
            return_start = page.evaluate("performance.now()")
            if not back.is_visible():
                sidebar.get_by_text("Monitor & Manage").click()
            back.click()
            expect(title).to_be_visible()
            return_ms = page.evaluate("(start) => performance.now() - start", return_start)
            page.wait_for_function("() => window.__sectionPaints >= 1")
            expect(title).to_be_visible()
            expect(question).to_have_value("")
            expect(github).to_have_attribute("aria-pressed", "true")
            self.assertEqual(page.evaluate("window.__askCount"), 1)
            self.assertFalse(any(url.rstrip("/").endswith("/monitor/analytics") for url in section_requests))
            self.assertGreater(cold_ms, 1500)
            self.assertLess(return_ms, cold_ms)
            print(f"Analytics cold ask {cold_ms:.0f} ms; cached return {return_ms:.0f} ms; section {held_bytes:,} UTF-8 bytes")

            page.locator("#clear-board").click()
            expect(title).to_have_count(0)
            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            if not back.is_visible():
                sidebar.get_by_text("Monitor & Manage").click()
            back.click()
            page.wait_for_function("() => window.__sectionPaints >= 2")
            expect(page.locator("h3.board-title")).to_have_count(0)
            expect(github).to_have_attribute("aria-pressed", "true")
            self.assertEqual(page.evaluate("window.__askCount"), 1)

            page.locator(".shell-account summary").click()
            page.locator(".shell-account form button[type=submit]").click()
            expect(page.get_by_label("Email")).to_be_visible()
            page.get_by_label("Email").fill(world.olive.email)
            page.get_by_label("Password").fill(PASSWORD)
            page.locator("form.login button[type=submit]").click()
            expect(page).to_have_url(self.live_server_url + "/")
            page.goto(analytics)
            expect(page.locator("h3.board-title")).to_have_count(0)
            expect(page.locator("#question")).to_have_value("")
            browser.close()

    def test_a_returned_board_keeps_its_filter_actions_and_overlay_but_not_an_editor_draft(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.descriptors import load

        registry = load()
        names = {"Column", "Table", "PeriodPicker", "Card", "Row", "Section", "FilterBar", "Dashboard"}
        lang = "\n".join([
            "root = Dashboard([bar, section])",
            "bar = FilterBar([period])",
            'period = PeriodPicker("status", "observed", "Period")',
            'section = Section("Held status board", [row])',
            "row = Row([card])",
            'card = Card("Status", [table], "full")',
            'table = Table("status", [state])',
            'state = Column("state", "State")',
        ])
        board = {
            "shape": "board",
            "outcome": "matched",
            "source": "composer",
            "feedback_token": "tok",
            "lang": lang,
            "manifest": {
                "version": registry["version"],
                "structure": registry["structure"],
                "components": [item for item in registry["components"] if item["name"] in names],
            },
            "datasets": {"status": {
                "fields": [
                    {"name": "state", "type": "text"},
                    {"name": "observed", "type": "date"},
                ],
                "rows": [{"state": "open", "observed": "2026-12-01"}],
                "total": 1,
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
            "controls": {"params": {}, "options": {}},
        }
        accepted = {"params": {}}
        scope_header = {"value": ""}

        def posted(request):
            raw = request.post_data or ""
            if raw[:1] in "{[":
                return json.loads(raw)
            payload = parse_qs(raw).get("payload", ["{}"])[0]
            return json.loads(payload)

        def fulfill_rerun(route):
            request = route.request
            if request.method != "POST":
                route.continue_()
                return
            body = posted(request)
            params = body.get("params")
            if params is None:
                params = accepted["params"]
            else:
                accepted["params"] = params
            fresh = {**board, "controls": {"params": params, "options": {}}}
            route.fulfill(json=fresh, headers={
                "Content-Type": "application/json",
                "X-ABOS-Section-Scope": scope_header["value"],
            })

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        analytics = self.live_server_url + "/monitor/analytics/"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route("**/monitor/analytics/ask/query", lambda route: route.fulfill(json=board) if route.request.method == "POST" else route.continue_())
            page.route("**/monitor/analytics/rerun", fulfill_rerun)
            page.goto(analytics)
            scope_header["value"] = page.locator("[data-shell-section]").get_attribute("data-section-scope")
            page.evaluate("""() => {
                window.__sectionPaints = 0;
                document.addEventListener("abos:section-painted", () => { window.__sectionPaints += 1; });
            }""")
            sidebar = page.get_by_role("navigation", name="Primary")
            home = sidebar.get_by_role("link", name="Home", exact=True)
            back = sidebar.get_by_role("link", name="Analytics", exact=True)

            def follow(link):
                # The open board is fixed over the rail. A covered link still uses the
                # section-navigation click handler.
                try:
                    link.click(timeout=1500)
                except PlaywrightTimeout:
                    link.evaluate("(el) => el.click()")

            def release_follow():
                # Follow-latest pins the results to the bottom, which fights a click
                # on an action under the board. Scrolling up releases it.
                page.evaluate("""() => {
                    const results = document.getElementById("analytics-results");
                    if (results) results.scrollTop = 0;
                }""")

            def leave_for(link):
                follow(link)
                expect(page).to_have_url(self.live_server_url + "/")
                # A cached section paints on the next frame. Read the count after that.
                page.wait_for_timeout(200)

            def return_to_analytics():
                paints = page.evaluate("window.__sectionPaints")
                if not back.is_visible():
                    sidebar.get_by_text("Monitor & Manage").click()
                section_requests = []
                page.on("request", lambda request: section_requests.append(request.url.split("?", 1)[0]))
                follow(back)
                page.wait_for_function("(n) => window.__sectionPaints > n", arg=paints)
                self.assertFalse(any(url.rstrip("/").endswith("/monitor/analytics") for url in section_requests))

            page.locator("#open-scope").click()
            expect(page.locator("#scope-card")).to_be_visible()
            github = page.locator('#selector-integrations .src[data-key="github"]')
            with page.expect_response(lambda response: response.url.endswith("/monitor/analytics/context") and response.request.method == "POST") as saved:
                github.click()
            self.assertEqual(saved.value.status, 200)
            page.locator('#scope-card button[aria-label="Back to Analytics"]').click()
            expect(page.locator("#scope-card")).to_be_hidden()

            question = page.locator("#question")
            question.fill("What is the status?")
            question.press("Enter")
            period = page.locator('#thread [aria-label="Period"]')
            week = period.get_by_role("button", name="Week", exact=True)
            expect(week).to_be_visible()
            expect(week).to_have_attribute("aria-pressed", "false")
            week.click()
            expect(week).to_have_attribute("aria-pressed", "true")
            held_period = page.evaluate("""() => {
                const slot = document.querySelector("#thread .canvas + pre.board-held");
                return slot ? JSON.parse(slot.textContent).controls.params.period : null;
            }""")
            self.assertEqual(held_period, {"status": "week"})

            leave_for(home)
            return_to_analytics()
            expect(week).to_have_attribute("aria-pressed", "true", timeout=10000)
            page.wait_for_function("() => document.querySelector('#thread .canvas [hx-post]')")
            with page.expect_request(
                lambda request: "/monitor/analytics/rerun" in request.url and request.headers.get("hx-request") == "true",
                timeout=5000,
            ) as refreshed:
                page.evaluate("""() => {
                    const driver = document.querySelector("#thread .canvas [hx-post]");
                    window.htmx.trigger(driver, "abos:refocus");
                }""")
            self.assertEqual(posted(refreshed.value).get("params", {}).get("period"), {"status": "week"})

            release_follow()
            page.get_by_role("button", name="Save as template").click()
            expect(page.locator("#scope-card")).to_be_visible()
            title = page.locator("#template-title")
            title.fill("Half a template")
            expect(title).to_have_value("Half a template")
            page.locator('#scope-card button[aria-label="Back to Analytics"]').click()
            expect(page.locator("#scope-card")).to_be_hidden()
            self.assertEqual(title.input_value(), "Half a template")

            leave_for(home)
            return_to_analytics()
            expect(week).to_have_attribute("aria-pressed", "true", timeout=10000)
            expect(github).to_have_attribute("aria-pressed", "true")
            self.assertEqual(page.locator("#template-title").input_value(), "")

            release_follow()
            page.get_by_role("button", name="Open this answer as a board").click()
            expect(page.locator("#board-view")).to_be_visible()
            page.wait_for_function("() => document.body.classList.contains('board-open') && document.getElementById('dock')?.hasAttribute('inert')")
            self.assertTrue(page.locator("#dock").evaluate("el => el.hasAttribute('inert')"))
            overlay_week = page.locator('#board-view [aria-label="Period"]').get_by_role("button", name="Week", exact=True)
            expect(overlay_week).to_have_attribute("aria-pressed", "true")

            leave_for(home)
            self.assertFalse(page.evaluate("() => document.body.classList.contains('board-open')"))
            return_to_analytics()
            expect(page.locator("#board-view")).to_be_visible()
            page.wait_for_function("() => document.body.classList.contains('board-open') && window.MoabBoardView.isOpen()")
            page.keyboard.press("Escape")
            expect(page.locator("#board-view")).to_be_hidden()
            self.assertFalse(page.locator("#dock").evaluate("el => el.hasAttribute('inert')"))
            page.locator("#clear-board").click()
            expect(period).to_have_count(0)
            expect(page.locator("#board-view")).to_be_hidden()
            browser.close()
