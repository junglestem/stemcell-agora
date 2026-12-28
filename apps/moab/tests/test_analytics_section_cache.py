"""Analytics joins the shell's route-keyed section cache."""
import re
from importlib.util import find_spec
from shutil import which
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
            page.locator('#scope-card button[aria-label="Close scope"]').click()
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
