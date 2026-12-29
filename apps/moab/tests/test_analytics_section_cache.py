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
            integrations_url = self.live_server_url + reverse("console:partner_integrations")
            page.goto(analytics)
            page.evaluate("window.__originalDocument = true")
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

            for group, label, destination in (
                ("Health & Events", "Integration health", reverse("console:integration_health")),
                ("Configure", "Integrations", reverse("console:partner_integrations")),
                ("Get Help", "User guide", reverse("core:app_help_view")),
            ):
                with self.subTest(destination=label):
                    paints = page.evaluate("window.__sectionPaints")
                    link = sidebar.get_by_role("link", name=label, exact=True)
                    if not link.is_visible():
                        sidebar.get_by_text(group, exact=True).click()
                    question.fill("discard this draft")
                    link.click()
                    expect(page).to_have_url(self.live_server_url + destination)
                    expect(link).to_have_attribute("aria-current", "page")
                    if label == "Integrations":
                        expect(page.locator("#main [data-section-cache]")).to_have_count(0)
                        expect(page.locator("#snapshot-schedule")).to_be_visible()
                        page.wait_for_function("() => window.Alpine?.$data(document.querySelector('[x-data=collectorRunOrder]')).start")
                        page.go_back()
                    else:
                        back.click()
                    expect(page).to_have_url(analytics)
                    page.wait_for_function("(n) => window.__sectionPaints > n", arg=paints)
                    expect(title).to_be_visible()
                    expect(question).to_have_value("")
                    expect(github).to_have_attribute("aria-pressed", "true")
                    self.assertTrue(page.evaluate("window.__originalDocument"))
            self.assertEqual(page.evaluate("window.__askCount"), 1)
            self.assertFalse(any(url.rstrip("/").endswith("/monitor/analytics") for url in section_requests))

            paints = page.evaluate("window.__sectionPaints")
            page.locator("#clear-board").click()
            expect(title).to_have_count(0)
            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            if not back.is_visible():
                sidebar.get_by_text("Monitor & Manage").click()
            back.click()
            page.wait_for_function("(n) => window.__sectionPaints > n", arg=paints)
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
            page.goto(integrations_url)
            page.evaluate("window.__legacyDocument = true")
            sidebar.get_by_text("Monitor & Manage", exact=True).click()
            back.click()
            expect(page).to_have_url(analytics)
            page.wait_for_function("() => !!window.MoabSelection")
            self.assertTrue(page.evaluate("window.__legacyDocument"))
            expect(page.locator("h3.board-title")).to_have_count(0)
            expect(page.locator("#question")).to_have_value("")
            page.locator("#open-scope").click()
            expect(page.locator("#scope-card")).to_be_visible()
            browser.close()

    def test_a_returned_board_keeps_its_filter_actions_and_overlay_but_not_an_editor_draft(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.descriptors import load
        from apps.moab.integrations import generation, query

        registry = load()
        names = {"Column", "Table", "PeriodPicker", "Card", "Row", "Section", "FilterBar", "Dashboard", "TableFilter"}
        lang = "\n".join([
            "root = Dashboard([bar, section])",
            "bar = FilterBar([period, stateFilter])",
            'period = PeriodPicker("status", "observed", "Period")',
            'stateFilter = TableFilter("State", "status", "state")',
            'section = Section("Held status board", [row])',
            "row = Row([card])",
            'card = Card("Status", [table], "full")',
            'table = Table("status", [state])',
            'state = Column("state", "State")',
        ])
        manifest = {
            "version": registry["version"],
            "structure": registry["structure"],
            "components": [item for item in registry["components"] if item["name"] in names],
        }
        datasets = {"status": {
            "fields": [
                {"name": "state", "type": "text"},
                {"name": "observed", "type": "date"},
            ],
            "rows": [{"state": "open", "observed": "2026-12-01"}],
            "total": 1,
            "source": {"mode": "live", "state": "ok", "outcome": "matched"},
        }}
        generated = generation.Generation(
            ok=True, lang=lang, summary="Held status board",
            queries=[query.Query("status", "status", ("state", "observed"))],
        )

        def posted(request):
            raw = request.post_data or ""
            if raw[:1] in "{[":
                return json.loads(raw)
            payload = parse_qs(raw).get("payload", ["{}"])[0]
            return json.loads(payload)

        def fake_payload(_generated, _scope):
            return {
                "shape": "board", "outcome": "matched", "source": "composer",
                "lang": lang, "manifest": manifest, "datasets": datasets,
                "title": "Held status board",
            }

        def fake_rerun(_key, _queries, lang_text, summary, params, _scope, **_kwargs):
            accepted = params if isinstance(params, dict) else {}
            result = generation.Generation(ok=True, integration=object(), lang=lang_text or lang, summary=summary or "")
            return result, accepted

        # The ask, rerun, vote, clear, and template routes stay on the server.
        # A route that accepts either interaction id would hide a rejected binding.
        self.enterContext(patch("apps.moab.query_views.integrations.generate", return_value=generated))
        self.enterContext(patch("apps.moab.query_views.integrations.payload", side_effect=fake_payload))
        self.enterContext(patch("apps.moab.query_views.integrations.rerun", side_effect=fake_rerun))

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

            def rerun_response(response, *, hx=None, board=None):
                request = response.request
                if request.method != "POST" or "/monitor/analytics/rerun" not in request.url:
                    return False
                if hx is not None and (request.headers.get("hx-request") == "true") != hx:
                    return False
                if board is not None and (posted(request).get("board") is True) != board:
                    return False
                return True

            question = page.locator("#question")
            question.fill("What is the status?")
            with page.expect_response(lambda response: "/monitor/analytics/ask/query" in response.url and response.request.method == "POST") as asked:
                question.press("Enter")
            self.assertEqual(asked.value.status, 200, asked.value.text())
            period = page.locator('#thread [aria-label="Period"]')
            week = period.get_by_role("button", name="Week", exact=True)
            expect(week).to_be_visible()
            expect(week).to_have_attribute("aria-pressed", "false")
            with page.expect_response(lambda response: rerun_response(response, hx=False)) as filtered:
                week.click()
            self.assertEqual(filtered.value.status, 200, filtered.value.text())
            original = posted(filtered.value.request)
            self.assertEqual(original.get("params", {}).get("period"), {"status": "week"})
            interaction = original.get("interaction")
            self.assertTrue(interaction)
            self.assertEqual(page.locator("#ask").get_attribute("data-board-interaction"), interaction)
            expect(week).to_have_attribute("aria-pressed", "true")
            held_period = page.evaluate("""() => {
                const slot = document.querySelector("#thread .canvas + pre.board-held");
                return slot ? JSON.parse(slot.textContent).controls.params.period : null;
            }""")
            self.assertEqual(held_period, {"status": "week"})

            state_filter = page.locator('#thread input[aria-label="State"]')
            state_filter.fill("not-applied")
            expect(state_filter).to_have_value("not-applied")
            held_filters = page.evaluate("""() => {
                const slot = document.querySelector("#thread .canvas + pre.board-held");
                const params = slot ? JSON.parse(slot.textContent).controls.params : {};
                return params.filters || null;
            }""")
            self.assertNotIn("not-applied", json.dumps(held_filters))

            leave_for(home)
            page.evaluate("""() => {
                window.__restoredFilter = "missing";
                document.addEventListener("htmx:afterSwap", (event) => {
                    const input = event.target?.querySelector?.('#thread input[aria-label="State"]');
                    if (!input || window.__restoredFilter !== "missing") return;
                    window.__restoredFilter = input.getAttribute("value");
                });
            }""")
            with page.expect_response(lambda response: rerun_response(response, hx=True, board=False), timeout=8000) as caught_up:
                return_to_analytics()
            self.assertEqual(caught_up.value.status, 200, caught_up.value.text())
            restored = posted(caught_up.value.request)
            self.assertEqual(restored.get("interaction"), interaction)
            self.assertEqual(restored.get("params", {}).get("period"), {"status": "week"})
            self.assertIsNot(restored.get("board"), True)
            restored_filter = page.evaluate("window.__restoredFilter")
            self.assertNotEqual(restored_filter, "missing")
            self.assertNotIn("not-applied", restored_filter or "")
            expect(week).to_have_attribute("aria-pressed", "true", timeout=10000)
            expect(state_filter).to_have_value("")

            release_follow()
            with page.expect_response(lambda response: "/monitor/analytics/ask/vote" in response.url and response.request.method == "POST") as voted:
                page.get_by_role("button", name="Thumbs up").click()
            self.assertEqual(voted.value.status, 200, voted.value.text())
            self.assertEqual(posted(voted.value.request).get("interaction"), interaction)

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
            self.assertEqual(page.locator("#ask").get_attribute("data-board-interaction"), interaction)

            release_follow()
            page.get_by_role("button", name="Save as template").click()
            expect(page.locator("#scope-card")).to_be_visible()
            title.fill("Held status template")
            page.get_by_role("button", name="North", exact=True).click()
            with page.expect_response(lambda response: response.url.rstrip("/").endswith("/monitor/analytics/templates") and response.request.method == "POST") as saved_template:
                page.locator("#template-save").click()
            self.assertEqual(saved_template.value.status, 201, saved_template.value.text())
            self.assertEqual(posted(saved_template.value.request).get("interaction"), interaction)
            page.locator('#scope-card button[aria-label="Back to Analytics"]').click()
            expect(page.locator("#scope-card")).to_be_hidden()

            release_follow()
            with page.expect_response(lambda response: rerun_response(response, hx=False, board=True)) as expanded:
                page.get_by_role("button", name="Open this answer as a board").click()
            self.assertEqual(expanded.value.status, 200, expanded.value.text())
            self.assertEqual(posted(expanded.value.request).get("interaction"), interaction)
            expect(page.locator("#board-view")).to_be_visible()
            page.wait_for_function("() => document.body.classList.contains('board-open') && document.getElementById('dock')?.hasAttribute('inert')")
            self.assertTrue(page.locator("#dock").evaluate("el => el.hasAttribute('inert')"))
            overlay_week = page.locator('#board-view [aria-label="Period"]').get_by_role("button", name="Week", exact=True)
            expect(overlay_week).to_have_attribute("aria-pressed", "true")

            leave_for(home)
            self.assertFalse(page.evaluate("() => document.body.classList.contains('board-open')"))
            with page.expect_response(lambda response: rerun_response(response, hx=True, board=True), timeout=8000) as overlay_catch:
                return_to_analytics()
            self.assertEqual(overlay_catch.value.status, 200, overlay_catch.value.text())
            overlay_body = posted(overlay_catch.value.request)
            self.assertEqual(overlay_body.get("interaction"), interaction)
            self.assertIs(overlay_body.get("board"), True)
            expect(page.locator("#board-view")).to_be_visible()
            page.wait_for_function("() => document.body.classList.contains('board-open') && window.MoabBoardView.isOpen()")
            page.keyboard.press("Escape")
            expect(page.locator("#board-view")).to_be_hidden()
            self.assertFalse(page.locator("#dock").evaluate("el => el.hasAttribute('inert')"))
            self.assertIsNone(page.query_selector("#board-view pre.board-held"))
            with page.expect_response(lambda response: "/monitor/analytics/ask/clear" in response.url and response.request.method == "POST") as cleared:
                page.locator("#clear-board").click()
            self.assertEqual(cleared.value.status, 200, cleared.value.text())
            self.assertEqual(posted(cleared.value.request).get("interaction"), interaction)
            expect(period).to_have_count(0)
            expect(page.locator("#board-view")).to_be_hidden()
            self.assertIsNone(page.query_selector("#board-view pre.board-held"))

            leave_for(home)
            return_to_analytics()
            expect(page.locator("h3.board-title, #thread [aria-label='Period']")).to_have_count(0)
            self.assertIsNone(page.query_selector("#board-view pre.board-held"))
            self.assertIsNone(page.query_selector("pre.board-held"))
            browser.close()
