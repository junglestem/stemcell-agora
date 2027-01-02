"""Signed-in shell route and interaction regression."""
import json
import re
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connections
from django.test import SimpleTestCase, TestCase, override_settings

from apps.canopy import services as canopy
from apps.moab.boards.models import UserPreference
from config.testkit import PASSWORD, RealCommitTestCase, World


class AppsOrderPreferenceTests(TestCase):
    """An Apps order that left the page later still wins when the earlier POST arrives afterwards."""

    @classmethod
    def setUpTestData(cls):
        cls.world = World()

    def setUp(self):
        self.client.force_login(self.world.olive)

    def post(self, body):
        return self.client.post("/settings/moab/preferences", json.dumps(body), content_type="application/json")

    def stored(self):
        return UserPreference.objects.get(user_sub=str(self.world.olive.pk)).values

    def test_an_older_order_does_not_replace_the_order_saved_while_leaving(self):
        later = self.post({"values": {"apps_order": ["github", "godaddy"]}, "seq": 20})
        self.assertEqual(later.status_code, 200)
        self.assertEqual(later.json()["preferences"]["apps_order"], ["github", "godaddy"])
        earlier = self.post({"values": {"apps_order": ["godaddy", "github"]}, "seq": 10})
        self.assertEqual(earlier.status_code, 200)
        self.assertEqual(earlier.json()["preferences"]["apps_order"], ["github", "godaddy"])
        self.assertEqual(self.stored()["apps_order"], ["github", "godaddy"])
        self.assertEqual(self.stored()["apps_order_seq"], 20)
        self.assertEqual(
            self.post({"values": {"apps_order": ["godaddy", "github"]}}).json()["preferences"]["apps_order"],
            ["github", "godaddy"],
        )
        replaced = self.post({"values": {"apps_order": ["godaddy", "github"]}, "seq": 30})
        self.assertEqual(replaced.json()["preferences"]["apps_order"], ["godaddy", "github"])
        theme = self.post({"values": {"theme": "dark"}})
        self.assertEqual(theme.json()["preferences"]["theme"], "dark")
        self.assertEqual(theme.json()["preferences"]["apps_order"], ["godaddy", "github"])
        for seq in (-1, True, 1.5, "10", None):
            self.assertEqual(
                self.post({"values": {"apps_order": ["github", "godaddy"]}, "seq": seq}).status_code, 400, seq,
            )
        self.assertEqual(self.stored()["apps_order"], ["godaddy", "github"])
        self.assertEqual(self.stored()["apps_order_seq"], 30)


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class ShellBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_answer_header_names_the_served_read_route(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.validate import manifest_for

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        payload = {
            "shape": "stack",
            "outcome": "matched",
            "lang": 'root = Stack([table])\ntable = Table("sales", [name])\nname = Column("name", "Name")\n',
            "manifest": manifest_for(None, surface="integration"),
            "interpretation": {
                "integration": {"key": "quickbooks", "display_name": "QuickBooks"},
                "queries": [{"id": "sales", "entity": "sale", "select": ["name"], "where": [], "order_by": []}],
            },
        }
        cases = [
            ("In-window sales", "polled", "matched", "", "read-only, from the staged QuickBooks data"),
            ("Older sales", "source", "matched", "Read from QuickBooks.", "read-only, from QuickBooks directly"),
            ("Out-of-range sales", "source", "stated", "QuickBooks cannot read that date range.",
             "read-only, from a source statement by QuickBooks"),
        ]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route("**/ask/query", lambda route: route.fulfill(json=payload))
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            question = page.locator("#question")
            for asked, mode, outcome, statement, expected in cases:
                with self.subTest(asked=asked):
                    rows = [] if outcome == "stated" else [{"name": "Sale"}]
                    payload["served_model"] = "Claude Sonnet 4.6"
                    payload["datasets"] = {"sales": {
                        "fields": [{"name": "name", "type": "text"}], "rows": rows, "total": len(rows),
                        "source": {
                            "mode": mode, "state": "settled", "outcome": outcome, "statement": statement,
                            "age_seconds": 3420,
                        },
                    }}
                    question.fill(asked)
                    question.press("Enter")
                    answer = page.locator("#thread article").last
                    expect(answer.locator(".interp-head .meta")).to_have_text(expected)
                    line = answer.locator(".query-response-info")
                    expect(line.locator(".badge .query-response-copy")).to_have_text("Remote" if mode == "source" else "Local")
                    expect(line.locator(".query-response-model .query-response-copy")).to_have_text("Claude Sonnet 4.6")
                    expect(line.locator(".query-response-observed")).to_have_text("observed 57m ago")
                    expect(line.locator(":scope > *").nth(0)).to_have_class(re.compile(r"\bbadge\b"))
                    expect(line.locator(":scope > *").nth(1)).to_have_class("query-response-model")
                    expect(line.locator(":scope > *").nth(2)).to_have_class("query-response-observed")

            payload["interpretation"]["queries"].append({
                "id": "recent", "entity": "sale", "select": ["name"], "where": [], "order_by": [],
            })
            payload["datasets"]["recent"] = {
                **payload["datasets"]["sales"],
                "source": {"mode": "polled", "outcome": "matched", "age_seconds": 3420},
                "rows": [{"name": "Recent sale"}], "total": 1,
            }
            question.fill("Older and recent sales")
            question.press("Enter")
            copies = page.locator("#thread article").last.locator(".query-response-info .badge .query-response-copy")
            expect(copies).to_have_text(["Remote", "Local"])
            expect(page.locator("#thread article").last.locator(".query-response-model .query-response-copy")).to_have_text(["Claude Sonnet 4.6", "Claude Sonnet 4.6"])

            payload["from_cache"] = True
            payload["served_model"] = None
            payload["provenance"] = "served in 0.2s from cache"
            answers = page.locator("#thread article")
            answer_count = answers.count()
            question.fill("Repeat sales")
            question.press("Enter")
            expect(answers).to_have_count(answer_count + 1)
            replay = answers.last
            expect(replay.locator(".query-response-info .badge .query-response-copy")).to_have_text(["Remote", "Local"])
            expect(replay.locator(".query-response-model .query-response-copy")).to_have_count(0)
            expect(replay.locator(".query-response-observed")).to_have_text(["observed 57m ago", "observed 57m ago"])
            expect(replay.locator(".response-provenance")).to_have_text("served in 0.2s from cache")
            served = page.locator("#thread article").first.locator(".query-response-info").first
            replayed = replay.locator(".query-response-info").first

            def edge(locator, key):
                return round(locator.bounding_box()[key], 1)

            self.assertEqual(edge(served.locator(".badge"), "width"), edge(replayed.locator(".badge"), "width"))
            self.assertEqual(edge(served.locator(".query-response-model"), "width"), edge(replayed.locator(".query-response-model"), "width"))
            self.assertEqual(edge(served.locator(".query-response-observed"), "x"), edge(replayed.locator(".query-response-observed"), "x"))

            payload.pop("from_cache")
            payload.pop("served_model")
            payload.pop("provenance")
            page.route("**/pinned-views/pins/889*", lambda route: route.fulfill(json={**payload, "source": "pin"}))
            page.evaluate("window.MoabShell.openPin(889, 'Saved sales')")
            pinned = page.locator("#pinned-result")
            expect(pinned.locator(".query-response-info .badge .query-response-copy")).to_have_text(["Remote", "Local"])
            expect(pinned.locator(".query-response-model .query-response-copy")).to_have_count(0)
            expect(pinned.locator(".query-response-observed")).to_have_text(["observed 57m ago", "observed 57m ago"])

    def test_analytics_print_includes_all_table_rows_and_applied_filters(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.validate import manifest_for

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        payload = {
            "lang": "\n".join([
                "root = Dashboard([filters, section])",
                "filters = FilterBar([period, dates, branch])",
                'period = PeriodPicker("repos", "created")',
                'dates = DateRangeFilter("repos", "updated", "Updated")',
                'branch = SelectFilter("repos", "branch", "Branch")',
                'section = Section("GitHub", [row])',
                'row = Row([card])',
                'card = Card("Repositories", [table], "full")',
                'table = Table("repos", [name])',
                'name = Column("name", "Repository")',
            ]),
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"repos": {
                "fields": [{"name": "name", "type": "text"}, {"name": "branch", "type": "text"}],
                "rows": [{"name": f"repo-{i:02}", "branch": "main"} for i in range(17)],
                "total": 17,
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
            "controls": {"params": {
                "period": {"repos": "month"},
                "range": {"repos": {"from": "2026-12-01", "to": "2026-12-31"}},
                "filters": {"repos": {"branch": "main"}},
                "select": {"repos": {"status": "Active"}},
            }},
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(locale="en-US")
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            page.wait_for_function("window.MoabCanvas !== undefined")
            page.evaluate("""payload => {
                const mount = document.createElement("div");
                document.querySelector("#thread").append(mount);
                window.MoabCanvas.mount(mount, payload, { rerun: async () => payload });
                window.print = () => window.dispatchEvent(new Event("beforeprint"));
            }""", payload)

            rows = page.locator("#thread .moab-b-table tbody tr")
            expect(rows).to_have_count(10)
            page.get_by_role("navigation", name="Table pages").get_by_role("button", name="Next").click()
            expect(rows).to_have_count(7)
            expect(rows.first).to_have_text("repo-10")
            page.get_by_role("button", name="Download", exact=True).click()
            page.emulate_media(media="print")

            expect(rows).to_have_count(17)
            card = page.locator("#thread .moab-b-card")
            expect(card).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            expect(rows.first.locator("td").first).to_have_css("color", "rgb(0, 0, 0)")
            expect(rows.first).to_have_text("repo-00")
            expect(rows.last).to_have_text("repo-16")
            filters = page.get_by_role("toolbar", name="Board filters")
            for label, value in (
                ("Period", "Month"), ("Branch", "main"), ("Updated", "From Dec 1, 2026 To Dec 31, 2026"),
            ):
                printed = filters.get_by_role("group", name=label).locator(".moab-b-print-value")
                expect(printed).to_be_visible()
                expect(printed).to_have_text(value)
            expect(page.get_by_text("status: Active")).to_be_visible()
            for selector in (".analytics-heading", ".shell-crumbs", "#dock", ".moab-b-pager"):
                expect(page.locator(selector)).to_be_hidden()

            page.evaluate('window.dispatchEvent(new Event("afterprint"))')
            page.emulate_media(media="screen")
            expect(rows).to_have_count(7)
            expect(rows.first).to_have_text("repo-10")

    def test_analytics_print_chart_paint_in_dark_theme(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            # Use the chart renderers' markup so the print cascade can be checked independently of data.
            page.locator("#thread").evaluate("""thread => {
                document.documentElement.dataset.theme = "dark";
                thread.insertAdjacentHTML("beforeend", `
                    <svg class="moab-chart-svg">
                        <defs><linearGradient><stop class="moab-chart-area-stop"/></linearGradient></defs>
                        <path class="moab-chart-line"/>
                        <text class="moab-chart-text">Date</text>
                        <rect class="moab-b-tsbar"/>
                        <path class="moab-slice moab-c0"/>
                        <circle class="moab-slice moab-c0" style="fill: none; stroke-width: 28"/>
                        <path class="moab-gauge-value"/>
                        <text class="moab-gauge-text">42</text>
                        <path class="moab-spark-line"/>
                    </svg>
                    <section class="moab-stacked">
                        <span class="moab-swatch moab-c0"></span>
                        <span class="moab-swatch moab-c1"></span>
                        <span class="moab-stack-track">
                            <span class="moab-stack-seg moab-c0" style="width: 50%"></span>
                            <span class="moab-stack-seg moab-c1" style="width: 50%"></span>
                        </span>
                    </section>
                    <span class="moab-bar"><span style="width: 50%"></span></span>
                `);
            }""")
            page.emulate_media(media="print")

            results = page.locator("#analytics-results")
            black = "rgb(0, 0, 0)"
            white = "rgb(255, 255, 255)"
            for selector, prop in (
                (".moab-chart-line", "stroke"), (".moab-chart-text", "fill"),
                (".moab-chart-area-stop", "stop-color"), (".moab-b-tsbar", "fill"),
                ("path.moab-slice", "fill"), ("circle.moab-slice", "stroke"),
                (".moab-gauge-value", "stroke"), (".moab-gauge-text", "fill"),
                (".moab-spark-line", "stroke"), (".moab-bar > span", "background-color"),
            ):
                expect(results.locator(selector)).to_have_css(prop, black)
            expect(results.locator("circle.moab-slice")).to_have_css("fill", "none")
            expect(results.locator("path.moab-slice")).to_have_css("stroke", white)
            for series, ink in (("moab-c0", black), ("moab-c1", "rgb(102, 102, 102)")):
                segment = results.locator(f".moab-stack-seg.{series}")
                expect(segment).to_have_css("background-color", ink)
                expect(segment).to_have_css("border-right-color", white)
                expect(results.locator(f".moab-swatch.{series}")).to_have_css("background-color", ink)

    def test_owner_saves_the_current_analytics_board_as_a_template(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab import dashboard_templates
        from apps.moab.components.validate import manifest_for
        from apps.moab.integrations import generation, query

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'websites'")
        question = "Show website status"
        title = "Website status"
        lang = ('root = Dashboard([section])\nsection = Section("Website status", [row])\n'
                'row = Row([card])\ncard = Card("Website status", [table], "full")\n'
                'table = Table("status", [column])\ncolumn = Column("site", "Site")\n')
        generated = generation.Generation(
            ok=True, lang=lang, queries=[query.Query("status", "http_status", ("site", "state"))],
        )
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "websites", "description": "Website status"},
        ]))
        self.enterContext(patch("apps.moab.query_views.integrations.generate", return_value=generated))
        self.enterContext(patch("apps.moab.query_views.integrations.payload", return_value={
            "shape": "board", "lang": lang, "datasets": {}, "manifest": manifest_for(None, surface="integration"),
        }))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        url = f"{self.live_server_url}/monitor/analytics/"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(url)
            page.get_by_role("button", name="Scope", exact=True).click()
            scope = page.get_by_role("dialog", name="Scope")
            scope.locator('#selector-integrations [data-key="websites"]').click()
            scope.get_by_role("button", name="Back to Analytics").click()
            page.get_by_role("textbox", name="Question").fill(question)
            page.get_by_role("button", name="Ask", exact=True).click()
            expect(page.locator("#thread .moab-board").get_by_role("heading", name=title, level=2)).to_be_visible()
            page.get_by_role("button", name="Save as template").click()
            expect(scope.get_by_role("textbox", name="Title")).to_have_value(title)
            scope.get_by_role("combobox", name="Dataset binding, Exact dataset").click()
            scope.get_by_role("option", name="Open binding").click()
            scope.get_by_role("button", name="North", exact=True).click()
            scope.get_by_role("button", name="South", exact=True).click()
            with page.expect_response(lambda response: response.url == url + "templates") as saved:
                scope.get_by_role("button", name="Save", exact=True).click()
            self.assertEqual(saved.value.status, 201)
            template_id = saved.value.json()["template"]["id"]
            expect(scope.get_by_text("Saved as a template.")).to_be_visible()
            expect(scope.get_by_role("button", name=title, exact=True)).to_be_visible()
            page.reload()
            page.get_by_role("button", name="Scope", exact=True).click()
            scope.locator("#scope-templates summary").click()
            expect(scope.get_by_role("button", name=title, exact=True)).to_be_visible()
            browser.close()

        pin = dashboard_templates.current(template_id)
        self.assertEqual(set(pin.audience), {str(world.north.pk), str(world.south.pk)})
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual(pin.spec["lang"], lang)

    def test_analytics_apps_order_defaults_to_display_name_and_persists(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'godaddy')")
        self.enterContext(patch("apps.moab.entry.INTEGRATION_NAMES", {"godaddy": "GoDaddy", "github": "GitHub"}))
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": key, "description": "Test integration"} for key in ("github", "godaddy")
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        url = f"{self.live_server_url}/monitor/analytics/"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(url)
            apps = page.locator("#selector-integrations")
            labels = apps.locator(".src-label")
            expect(labels).to_have_text(["ABOS", "GitHub", "GoDaddy"])
            page.locator("#open-scope").click()
            preferences_url = self.live_server_url + apps.get_attribute("data-order-url")
            with page.expect_response(preferences_url) as saved:
                apps.get_by_role("button", name="GoDaddy").press("Alt+ArrowLeft")
            self.assertTrue(saved.value.ok)
            page.reload()
            expect(labels).to_have_text(["ABOS", "GoDaddy", "GitHub"])

            fresh_page = browser.new_page()
            fresh_page.context.add_cookies([
                {"name": session.key, "value": session.value, "url": self.live_server_url},
            ])
            fresh_page.goto(url)
            expect(fresh_page.locator("#selector-integrations .src-label")).to_have_text(["ABOS", "GoDaddy", "GitHub"])
            browser.close()

    def test_a_second_reorder_survives_navigation_while_the_first_save_is_pending(self):
        # The first preference response stays out across a second Alt+Arrow and a link to Analytics.
        # The later order has to leave on its own request, and that page must not render Apps until
        # the server has accepted it. Releasing both writes before the next Apps render hides the race:
        # the destination would still be drawn from the previous preference for the whole visit.
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET enabled = true WHERE integration_key IN ('homeassistant', 'github', 'godaddy')",
            )
        self.enterContext(patch("apps.moab.entry.INTEGRATION_NAMES", {
            "homeassistant": "Automation", "github": "GitHub", "godaddy": "GoDaddy",
        }))
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": key, "description": "Test integration"} for key in ("homeassistant", "github", "godaddy")
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        url = f"{self.live_server_url}/monitor/analytics/"
        latest = ["ABOS", "GoDaddy", "Automation", "GitHub"]

        def rendered_keys(html):
            grid = re.search(r'id="selector-integrations"[^>]*>(.*?)</div>', html, re.S)
            self.assertIsNotNone(grid)
            return re.findall(r'data-key="([^"]+)"', grid.group(1))

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                pending = []

                def hold(route):
                    if route.request.method != "POST" or "apps_order" not in (route.request.post_data or ""):
                        route.continue_()
                        return
                    pending.append(route)

                page.route("**/settings/moab/preferences", hold)
                page.goto(url)
                apps = page.locator("#selector-integrations")
                labels = apps.locator(".src-label")
                expect(labels).to_have_text(["ABOS", "Automation", "GitHub", "GoDaddy"])
                page.locator("#open-scope").click()
                apps.get_by_role("button", name="GoDaddy").press("Alt+ArrowLeft")
                waited = 0
                while len(pending) < 1 and waited < 3000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(pending), 1)
                expect(labels).to_have_text(["ABOS", "Automation", "GoDaddy", "GitHub"])
                apps.get_by_role("button", name="GoDaddy").press("Alt+ArrowLeft")
                page.wait_for_timeout(200)
                expect(labels).to_have_text(latest)
                page.evaluate("() => { window.__appsDocument = 1 }")
                page.locator("#scope-card button[aria-label='Back to Analytics']").click()
                page.locator("a.shell-link[title='Analytics']").click(no_wait_after=True)
                waited = 0
                while len(pending) < 2 and waited < 3000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(pending), 2)
                earlier = json.loads(pending[0].request.post_data)
                later = json.loads(pending[1].request.post_data)
                self.assertEqual(earlier["values"]["apps_order"], ["homeassistant", "godaddy", "github"])
                self.assertEqual(later["values"]["apps_order"], ["godaddy", "homeassistant", "github"])
                self.assertGreater(later["seq"], earlier["seq"])
                # The latest save is still held. Analytics rendered now is the previous order, and
                # the browser must still be on the page that made the change.
                page.wait_for_timeout(400)
                self.assertEqual(page.evaluate("() => window.__appsDocument || 0"), 1)
                held = page.request.get(url)
                self.assertEqual(held.status, 200)
                self.assertEqual(rendered_keys(held.text()), ["homeassistant", "github", "godaddy"])
                self.assertEqual(page.evaluate("() => window.__appsDocument || 0"), 1)
                newer = pending[1].fetch()
                older = pending[0].fetch()
                self.assertLess(newer.status, 400)
                self.assertLess(older.status, 400)
                # The server has both bodies. The browser still has not been told, so it must not
                # have opened the Apps page that would have been drawn from the previous row.
                self.assertEqual(page.evaluate("() => window.__appsDocument || 0"), 1)
                pending[0].fulfill(response=older)
                self.assertEqual(page.evaluate("() => window.__appsDocument || 0"), 1)
                pending[1].fulfill(response=newer)
                page.wait_for_function("() => !window.__appsDocument")
                expect(labels).to_have_text(latest)
                page.reload()
                expect(labels).to_have_text(latest)
            finally:
                browser.close()
        stored = UserPreference.objects.get(user_sub=str(world.olive.pk)).values
        self.assertEqual(stored["apps_order"], ["godaddy", "homeassistant", "github"])
        self.assertGreater(stored["apps_order_seq"], earlier["seq"])

    def test_navigation_waits_for_the_selection_after_the_apps_order_is_saved(self):
        # selector.js loads before shell.js. A separate Apps listener that stops the click and then
        # assigns the location leaves while the selection POST is still pending, so Analytics renders
        # the previous selection. Releasing the Apps save first has to keep this page; the next page
        # renders only after the selection save, with the new selection and the new order.
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.models import SelectedContext

        world = World()
        UserPreference.objects.filter(user_sub=str(world.olive.pk)).delete()
        SelectedContext.objects.filter(owner_sub=str(world.olive.pk)).delete()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'godaddy')")
        self.enterContext(patch("apps.moab.entry.INTEGRATION_NAMES", {"godaddy": "GoDaddy", "github": "GitHub"}))
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": key, "description": "Test integration"} for key in ("github", "godaddy")
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        url = f"{self.live_server_url}/monitor/analytics/"

        def rendered_keys(html):
            grid = re.search(r'id="selector-integrations"[^>]*>(.*?)</div>', html, re.S)
            self.assertIsNotNone(grid)
            return re.findall(r'data-key="([^"]+)"', grid.group(1))

        def pressed(html, marker):
            tag = re.search(marker + r'[^>]*>', html)
            self.assertIsNotNone(tag, marker)
            return 'aria-pressed="true"' in tag.group(0)

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
                try:
                    page = browser.new_page()
                    page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                    context_pending = []
                    order_pending = []

                    def hold_context(route):
                        if route.request.method != "POST":
                            route.continue_()
                            return
                        context_pending.append(route)

                    def hold_order(route):
                        if route.request.method != "POST" or "apps_order" not in (route.request.post_data or ""):
                            route.continue_()
                            return
                        order_pending.append(route)

                    page.route("**/monitor/analytics/context", hold_context)
                    page.route("**/settings/moab/preferences", hold_order)
                    page.goto(url)
                    apps = page.locator("#selector-integrations")
                    labels = apps.locator(".src-label")
                    expect(labels).to_have_text(["ABOS", "GitHub", "GoDaddy"])
                    page.locator("#open-scope").click()
                    apps.locator("[data-key='github']").click()
                    waited = 0
                    while len(context_pending) < 1 and waited < 3000:
                        page.wait_for_timeout(50)
                        waited += 50
                    self.assertEqual(len(context_pending), 1)
                    self.assertEqual(json.loads(context_pending[0].request.post_data)["sources"], ["github"])
                    apps.get_by_role("button", name="GoDaddy").press("Alt+ArrowLeft")
                    waited = 0
                    while len(order_pending) < 1 and waited < 3000:
                        page.wait_for_timeout(50)
                        waited += 50
                    self.assertEqual(len(order_pending), 1)
                    self.assertEqual(json.loads(order_pending[0].request.post_data)["values"]["apps_order"], ["godaddy", "github"])
                    expect(labels).to_have_text(["ABOS", "GoDaddy", "GitHub"])
                    page.evaluate("() => { window.__boardDocument = 1 }")
                    page.locator("#scope-card button[aria-label='Back to Analytics']").click()
                    page.locator("a.shell-link[title='Analytics']").click(no_wait_after=True)
                    page.wait_for_timeout(400)
                    self.assertEqual(len(context_pending), 1)
                    self.assertEqual(len(order_pending), 1)
                    self.assertEqual(page.evaluate("() => window.__boardDocument || 0"), 1)
                    saved_order = order_pending[0].fetch()
                    self.assertLess(saved_order.status, 400)
                    order_pending[0].fulfill(response=saved_order)
                    # The Apps preference has landed. The selection POST is still held, so Analytics
                    # rendered now would show the new order and the previous selection.
                    page.wait_for_timeout(400)
                    self.assertEqual(page.evaluate("() => window.__boardDocument || 0"), 1)
                    held = page.request.get(url)
                    self.assertEqual(held.status, 200)
                    self.assertEqual(rendered_keys(held.text()), ["godaddy", "github"])
                    self.assertTrue(pressed(held.text(), r'id="scope-baseline"'))
                    self.assertFalse(pressed(held.text(), r'data-key="github"'))
                    saved_context = context_pending[0].fetch()
                    self.assertLess(saved_context.status, 400)
                    context_pending[0].fulfill(response=saved_context)
                    page.wait_for_function("() => !window.__boardDocument")
                    expect(labels).to_have_text(["ABOS", "GoDaddy", "GitHub"])
                    expect(page.locator("#context-tiles .ctx-label")).to_have_text("GitHub")
                    expect(page.locator("#scope-baseline")).to_have_attribute("aria-pressed", "false")
                    expect(apps.locator("[data-key='github']")).to_have_attribute("aria-pressed", "true")
                    page.reload()
                    expect(labels).to_have_text(["ABOS", "GoDaddy", "GitHub"])
                    expect(page.locator("#context-tiles .ctx-label")).to_have_text("GitHub")
                finally:
                    browser.close()
            self.assertEqual(SelectedContext.objects.get(owner_sub=str(world.olive.pk)).sources, ["github"])
            self.assertEqual(
                UserPreference.objects.get(user_sub=str(world.olive.pk)).values["apps_order"],
                ["godaddy", "github"],
            )
        finally:
            SelectedContext.objects.filter(owner_sub=str(world.olive.pk)).delete()
            UserPreference.objects.filter(user_sub=str(world.olive.pk)).delete()

    def test_pinned_views_reuse_scope_icons(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.boards.models import Pin

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        pins = [
            Pin.objects.create(owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION,
                               title=title, spec_key=title, sources=sources)
            for title, sources in (("GitHub view", ["github"]), ("ABOS view", []))
        ]
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            page.locator("#open-scope").click()
            page.locator("#scope-pins summary").click()

            def check_icons():
                for pin, selector in zip(pins, ('#selector-integrations [data-key="github"]', '#scope-baseline')):
                    source = page.locator(f"{selector} img")
                    icon = page.locator(f'#pinned-views [data-key="{pin.pk}"] img')
                    expect(icon).to_have_attribute("src", source.get_attribute("src"))
                    expect(icon).to_have_css("width", "24px")
                    expect(icon).to_have_css("height", "24px")
                    expect(icon).to_have_css("filter", source.evaluate("(img) => getComputedStyle(img).filter"))
                    expect(icon).to_have_js_property("complete", True)
                    self.assertGreater(icon.evaluate("(img) => img.naturalWidth"), 0)

            check_icons()
            page.locator("#pinned-views .view").evaluate_all("(views) => views.forEach((view) => view.remove())")
            page.evaluate("(pins) => MoabPins.sync(pins)", [
                {"id": pin.pk, "title": pin.title, "sources": pin.sources, "state": "ready"} for pin in pins
            ])
            check_icons()

            toast = page.locator(".abos-undo-toast")
            first, second = (page.locator(f'#pinned-views [data-key="{pin.pk}"]') for pin in pins)
            first.locator(".view-x").click()
            expect(first).to_have_count(0)
            toast.get_by_role("button", name="Undo").click()
            expect(first).to_be_visible()
            expect(toast).to_have_count(0)

            first.locator(".view-x").click()
            expect(toast).to_be_visible()
            page.locator("#scope-card-title").click()
            expect(toast).to_have_count(0, timeout=750)
            expect(first).to_have_count(0)

            second.locator(".view-x").click()
            expect(toast).to_be_visible()
            expect(toast).to_have_count(0, timeout=4000)
            expect(second).to_have_count(0)
            browser.close()

    def test_analytics_arrows_follow_scope_and_recall_submitted_questions(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.documents.services import upload

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'godaddy')")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": key, "description": "Test integration"} for key in ("github", "godaddy")
        ]))
        upload(str(world.olive.pk), "history.csv", b"name,total\nAlice,2\n")
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            question = page.locator("#question")
            tile = page.locator("#context-tiles .ctx-tile")
            tag = tile.locator(".ctx-label")
            page.locator("#clear-board").focus()
            page.keyboard.press("ArrowRight")
            expect(tag).to_have_text("ABOS")
            tile_width = tile.evaluate("(tile) => tile.getBoundingClientRect().width")
            question.press("ArrowLeft")
            expect(tag).to_have_text("history.csv")
            self.assertEqual(tile.evaluate("(tile) => tile.getBoundingClientRect().width"), tile_width)
            question.press("ArrowRight")
            expect(tag).to_have_text("ABOS")

            def submit(text):
                question.fill(text)
                with page.expect_response(lambda response: response.url.endswith("/ask/query")):
                    question.press("Enter")

            submit("ABOS history")
            expect(question).to_have_value("")
            question.press("ArrowRight")
            expect(tag).to_have_text("GitHub")
            self.assertEqual(tile.evaluate("(tile) => tile.getBoundingClientRect().width"), tile_width)
            with patch("apps.moab.integrations.generate", side_effect=RuntimeError("reader failed")), patch(
                "apps.moab.query_views.logger.exception",
            ):
                submit("Integration history")

            page.reload()
            question.fill("draft")
            question.press("ArrowUp")
            expect(question).to_have_value("ABOS history")
            question.press("Home")
            question.press("ArrowRight")
            self.assertEqual(question.evaluate("(input) => input.selectionStart"), 1)
            expect(tag).to_have_text("ABOS")
            question.press("ArrowDown")
            expect(question).to_have_value("draft")
            question.press("End")
            question.press("ArrowLeft")
            self.assertEqual(question.evaluate("(input) => input.selectionStart"), 4)
            expect(tag).to_have_text("ABOS")
            question.fill("")
            question.press("ArrowRight")
            expect(tag).to_have_text("GitHub")
            question.fill("integration draft")
            question.press("ArrowUp")
            expect(question).to_have_value("Integration history")
            question.press("ArrowDown")
            expect(question).to_have_value("integration draft")
            question.fill("")
            question.press("ArrowRight")
            expect(tag).to_have_text("GoDaddy")
            question.press("ArrowRight")
            expect(tag).to_have_text("history.csv")
            question.press("ArrowRight")
            expect(tag).to_have_text("ABOS")
            expect(question).to_be_focused()
            browser.close()

    def test_the_integration_tile_fill_is_gold_in_both_themes(self):
        # #284: computed backgroundColor of the painted pill. A token literal can stay gold
        # while a broken background binding or a later rule leaves the visible fill mustard.
        from playwright.sync_api import expect, sync_playwright

        from apps.core.logo_color import _srgb_oklch

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        def near_hue(hue, target=95, window=8):
            return abs((hue - target + 180) % 360 - 180) <= window

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/sources/github/")
            tile = page.locator('#context-tiles .ctx-tile[data-cat="app"]')
            expect(tile).to_be_visible()
            expect(tile.locator(".ctx-label")).to_have_text("GitHub")

            def painted(theme):
                page.evaluate("(theme) => { document.documentElement.dataset.theme = theme; }", theme)
                sample = tile.evaluate("""el => {
                    const color = getComputedStyle(el).backgroundColor;
                    const canvas = document.createElement("canvas");
                    canvas.width = canvas.height = 1;
                    const ctx = canvas.getContext("2d", {willReadFrequently: true});
                    ctx.fillStyle = color;
                    ctx.fillRect(0, 0, 1, 1);
                    const [red, green, blue, alpha] = ctx.getImageData(0, 0, 1, 1).data;
                    return {color, red, green, blue, alpha};
                }""")
                lightness, chroma, hue = _srgb_oklch(sample["red"], sample["green"], sample["blue"])
                return sample, lightness, chroma, hue

            light, light_l, light_c, light_h = painted("light")
            self.assertEqual(light["alpha"], 255, light)
            self.assertTrue(near_hue(light_h), (light, light_l, light_c, light_h))
            self.assertGreaterEqual(light_l, 0.90, (light, light_l, light_c, light_h))
            self.assertLess(light_c, 0.08, (light, light_l, light_c, light_h))

            dark, dark_l, dark_c, dark_h = painted("dark")
            self.assertEqual(dark["alpha"], 255, dark)
            self.assertTrue(near_hue(dark_h), (dark, dark_l, dark_c, dark_h))
            self.assertGreaterEqual(dark_l, 0.77, (dark, dark_l, dark_c, dark_h))
            self.assertLessEqual(dark_l, 0.85, (dark, dark_l, dark_c, dark_h))
            self.assertGreaterEqual(dark_c, 0.12, (dark, dark_l, dark_c, dark_h))
            browser.close()

    def test_new_query_results_scroll_only_the_analytics_thread(self):
        from playwright.sync_api import expect, sync_playwright

        self.client.force_login(World().olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1024, "height": 800})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            for enabled in (True, False):
                with self.subTest(smart_board=enabled):
                    page.goto(f"{self.live_server_url}/monitor/analytics/")
                    toggle = page.locator("#smart-board")
                    if not enabled:
                        page.locator("#open-scope").click()
                        toggle.click()
                        page.locator("#scope-card").get_by_role("button", name="Back to Analytics").click()
                    expect(toggle).to_have_attribute("aria-checked", str(enabled).lower())
                    def submit(title):
                        page.route(
                            "**/ask/query",
                            lambda route: route.fulfill(json={"board": {"title": title}}),
                            times=1,
                        )
                        question = page.locator("#question")
                        question.fill(title)
                        question.press("Enter")
                        result = page.get_by_role("heading", name=title, exact=True)
                        expect(result).to_be_visible()
                        return result

                    region = page.locator("#analytics-results")
                    submit("Earlier result")
                    page.locator("#thread article").evaluate("el => el.style.minHeight = '150vh'")
                    page.wait_for_function("""() => {
                        const region = document.querySelector("#analytics-results");
                        return region.scrollTop > 0 &&
                            region.scrollHeight - region.clientHeight - region.scrollTop <= 1;
                    }""")
                    dock = page.locator("#dock").bounding_box()
                    sidebar = page.locator(".shell-sidebar").bounding_box()
                    first = submit("First result")
                    expect(first).to_be_in_viewport()
                    self.assertGreater(region.evaluate("el => el.scrollTop"), 0)
                    region.evaluate("el => el.scrollTop = 100")
                    released = submit("Released result")
                    expect(released).not_to_be_in_viewport()
                    self.assertEqual(region.evaluate("el => el.scrollTop"), 100)
                    region.evaluate("el => el.scrollTop = el.scrollHeight")
                    expect(submit("Followed result")).to_be_in_viewport()
                    self.assertEqual(page.evaluate("window.scrollY"), 0)
                    self.assertEqual(page.locator("#dock").bounding_box(), dock)
                    self.assertEqual(page.locator(".shell-sidebar").bounding_box(), sidebar)
            browser.close()

    def test_analytics_failures_and_empty_results_share_the_chart_empty_state(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.validate import manifest_for

        self.client.force_login(World().olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        payload = {
            "source": "integration",
            "manifest": manifest_for(None, surface="integration"),
            "lang": 'root = Stack([note])\nnote = SectionTitle("Repositories")',
        }
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            question = page.locator("#question")

            def ask(answer, status=200):
                answers = page.locator("#thread article.a")
                count = answers.count()
                page.route("**/ask/query", lambda route: route.fulfill(status=status, json=answer), times=1)
                question.fill("Show the repositories.")
                question.press("Enter")
                expect(answers).to_have_count(count + 1)
                return answers.last

            states = []
            for response, status in (
                ({
                    **payload,
                    "outcome": "unavailable",
                    "lang": 'root = Stack([note])\nnote = SectionTitle("Read timed out")',
                }, 200),
                ({**payload, "outcome": "zero"}, 200),
                ({**payload, "outcome": "unsupported", "refusal_text": "Could not build a dashboard"}, 200),
                ({"error": "Gateway timeout"}, 504),
            ):
                answer = ask(response, status)
                empty = answer.locator(".empty-state")
                expect(empty.get_by_role("heading", name="No data", exact=True)).to_be_visible()
                expect(empty.locator(".empty-state-badge svg")).to_be_visible()
                expect(answer).to_have_text("No data")
                states.append(empty.evaluate("(node) => node.outerHTML"))
            self.assertTrue(all(state == states[0] for state in states))
            answer = ask({**payload, "outcome": "matched"})
            expect(answer.get_by_text("Repositories", exact=True)).to_be_visible()
            expect(answer.locator(".empty-state")).to_have_count(0)
            validation = ask({"error": "Choose a data source to ask about."}, 400)
            expect(validation).to_have_text("Choose a data source to ask about.")
            browser.close()

    def test_smart_board_wide_answer_stays_inside_analytics_column(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.validate import manifest_for

        columns = {f"column_{index}": f"Value {index}" for index in range(8)}
        lang = [
            "root = Dashboard([section])",
            'section = Section("Sales", [row])',
            "row = Row([card])",
            'card = Card("Sales details", [table], "full")',
            f'table = Table("sales", [{", ".join(columns)}])',
            *(f'{key} = Column("{key}", "Sales breakdown by reporting dimension {index}")'
              for index, key in enumerate(columns)),
        ]
        payload = {
            "shape": "board",
            "outcome": "matched",
            "feedback_token": "test-board-token",
            "lang": "\n".join(lang),
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"sales": {
                "fields": [{"name": key, "type": "text"} for key in columns],
                "rows": [columns],
                "total": 1,
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }, "other": {"source": {"outcome": "unavailable"}}},
        }
        self.client.force_login(World().olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1024, "height": 800})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route("**/ask/query", lambda route: route.fulfill(json=payload), times=1)
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            expect(page.locator("#smart-board")).to_have_attribute("aria-checked", "true")
            question = page.locator("#question")
            question.fill("Show the sales breakdown.")
            question.press("Enter")

            answer = page.locator("#thread article.board")
            table_wrap = answer.locator(".moab-table-wrap")
            expect(table_wrap.get_by_role("cell", name="Value 7")).to_be_visible()

            scroll_width, client_width = page.evaluate("""() => {
                const root = document.documentElement;
                return [root.scrollWidth, root.clientWidth];
            }""")
            self.assertEqual(scroll_width, client_width)
            self.assertTrue(table_wrap.evaluate("(el) => el.scrollWidth > el.clientWidth"))
            self.assertTrue(answer.evaluate("""el => {
                const answer = el.getBoundingClientRect();
                const column = el.parentElement.getBoundingClientRect();
                return answer.left >= column.left && answer.right <= column.right;
            }"""))
            browser.close()

    def test_pin_load_restores_saved_source(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.boards import services as boards
        from apps.moab.boards.models import Pin
        from apps.moab.components.validate import manifest_for
        from apps.moab.models import SelectedContext
        from apps.moab.selected_context import read

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('render', 'unifi_home')")
        self.enterContext(patch("apps.moab.integrations.available", return_value=[
            {"key": "render", "description": "Render services"},
            {"key": "unifi_home", "description": "UniFi networks"},
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        owner = str(world.olive.pk)
        self.addCleanup(SelectedContext.objects.filter(owner_sub=owner).delete)
        lang = (
            'root = Dashboard([section])\nsection = Section("Networks", [row])\n'
            'row = Row([card])\ncard = Card("VLANs", [table], "full")\n'
            'table = Table("vlans", [name])\nname = Column("name", "Network")\n'
        )
        pin = Pin.objects.create(
            title="Show VLANs", owner_sub=owner, kind=Pin.INTEGRATION, spec_key="show-vlans",
            spec={"keys": ["unifi_home"], "lang": lang}, sources=["unifi_home"], lang=lang, question="Show VLANs",
        )
        boards.save_board_state(owner, pin.spec_key, {"site": "office"}, [])
        payload = {
            "shape": "board", "source": "pin", "sources": pin.spec["keys"],
            "pin": {"pinnable": True, "id": pin.pk}, "lang": lang,
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"vlans": {
                "fields": [{"name": "name", "type": "text"}],
                "rows": [{"name": "Guest VLAN"}, {"name": "Office VLAN"}],
                "total": 2, "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route(f"**/pinned-views/pins/{pin.pk}*", lambda route: route.fulfill(json=payload))
            page.route("**/ask/query", lambda route: route.fulfill(json={"board": {"title": "Follow-up"}}))
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            scope = page.locator("#scope-card")
            chip = page.locator("#context-tiles .ctx-label")
            result = page.locator("#pinned-result")

            page.evaluate("""() => {
                const mount = window.MoabCanvas.mount;
                window.MoabCanvas.mount = (canvas, ...args) => {
                    if (canvas.closest("#pinned-result")) {
                        canvas.dataset.contextAtMount = document.querySelector("#context-tiles .ctx-label").textContent;
                    }
                    return mount.call(window.MoabCanvas, canvas, ...args);
                };
            }""")

            def open_pin():
                page.locator("#open-scope").click()
                section = scope.locator("#scope-pins")
                if section.get_attribute("open") is None:
                    section.locator("summary").click()
                section.get_by_role("button", name="Show VLANs", exact=True).click()
                expect(result.locator(".board-view")).to_have_attribute("data-context-at-mount", "UniFi")
                for row in ("Guest VLAN", "Office VLAN"):
                    expect(result.get_by_text(row, exact=True)).to_be_visible()

            page.locator("#open-scope").click()
            with page.expect_response("**/analytics/context"):
                scope.locator('.src[data-key="render"]').click()
            scope.get_by_role("button", name="Back to Analytics").click()
            expect(chip).to_have_text("Render")

            open_pin()
            expect(chip).to_have_text("UniFi")
            question = page.locator("#question")
            question.fill("List the networks")
            with page.expect_request("**/ask/query") as follow_up:
                question.press("Enter")
            self.assertEqual(follow_up.value.post_data_json["integration"], "unifi_home")
            self.assertNotIn("steer", follow_up.value.post_data_json)
            expect(page.get_by_role("heading", name="Follow-up")).to_be_visible()

            # Reopening in the same context keeps the source and renders the same rows.
            open_pin()
            expect(chip).to_have_text("UniFi")

            page.locator("#clear-board").click()
            expect(result).to_be_hidden()
            expect(page.locator("#thread .msg")).to_have_count(0)
            expect(chip).to_have_text("UniFi")
            browser.close()
        self.assertEqual(boards.board_state(owner, pin.spec_key), ({"site": "office"}, []))
        self.assertEqual(read(owner), ["unifi_home"])

    def test_chat_board_is_its_natural_height_and_fullscreen_still_pages(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.boards.models import Pin
        from apps.moab.components.validate import manifest_for

        world = World()
        self.client.force_login(world.olive)
        Pin.objects.create(
            title="Wallboard", owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION,
            spec_key="wallboard", spec={}, lang="", question="Wallboard",
        )
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        def dashboard(rows, interpretation=False):
            names = ", ".join(f"row_{index}" for index in range(rows))
            lines = ["root = Dashboard([section])", f'section = Section("Sales", [{names}])']
            for index in range(rows):
                lines += [
                    f"row_{index} = Row([card_{index}])",
                    f'card_{index} = Card("Card {index}", [table_{index}], "full")',
                    f'table_{index} = Table("sales", [name])',
                ]
            lines.append('name = Column("name", "Name")')
            payload = {
                "shape": "board",
                "lang": "\n".join(lines),
                "manifest": manifest_for(None, surface="integration"),
                "datasets": {"sales": {
                    "fields": [{"name": "name", "type": "text"}],
                    "rows": [{"name": "Ada"}],
                    "total": 1,
                    "source": {"mode": "live", "state": "ok", "outcome": "matched"},
                }},
            }
            if interpretation:
                payload["interpretation"] = {
                    "integration": {"key": "websites", "display_name": "Websites"},
                    "summary": "Website status, the slowest pages, and the detail table.",
                    "queries": [{
                        "entity": "sites", "select": ["name"], "where": [], "order_by": [],
                    }],
                }
            return payload

        served = {"ask": {"board": {"title": "Earlier result"}}, "pin": dashboard(8)}

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1600, "height": 640})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route("**/ask/query", lambda route: route.fulfill(json=served["ask"]))
            page.route("**/pinned-views/pins/**", lambda route: route.fulfill(json=served["pin"]) if route.request.method == "GET" else route.continue_())
            page.goto(f"{self.live_server_url}/monitor/analytics/")

            # Smart Board off: a non-dashboard answer still scrolls inside the results pane.
            page.locator("#open-scope").click()
            page.locator("#smart-board").click()
            page.locator("#scope-card").get_by_role("button", name="Back to Analytics").click()
            expect(page.locator("#smart-board")).to_have_attribute("aria-checked", "false")
            question = page.locator("#question")
            question.fill("Earlier result")
            question.press("Enter")
            earlier = page.get_by_role("heading", name="Earlier result", exact=True)
            expect(earlier).to_be_visible()
            page.locator("#thread article").evaluate("el => el.style.minHeight = '150vh'")
            page.wait_for_function("""() => {
                const region = document.querySelector("#analytics-results");
                return region.scrollHeight > region.clientHeight + 8 && window.scrollY === 0;
            }""")
            self.assertEqual(page.locator(".board-stage").count(), 0)

            # Smart Board on: a short chat board stays inside the results pane. It is not a 16:9 stage.
            page.locator("#clear-board").click()
            page.locator("#open-scope").click()
            page.locator("#smart-board").click()
            page.locator("#scope-card").get_by_role("button", name="Back to Analytics").click()
            expect(page.locator("#smart-board")).to_have_attribute("aria-checked", "true")
            served["ask"] = dashboard(1)
            question.fill("One card")
            question.press("Enter")
            board = page.locator(".moab-board")
            expect(board).to_be_visible()
            expect(page.get_by_role("navigation", name="Board pages")).to_have_count(0)
            fit = page.evaluate("""() => {
                const region = document.querySelector("#analytics-results");
                const shown = document.querySelector(".moab-board");
                const regionBox = region.getBoundingClientRect();
                const boardBox = shown.getBoundingClientRect();
                return {
                    scroll: region.scrollHeight - region.clientHeight,
                    overflow: getComputedStyle(region).overflowY,
                    inside: boardBox.top >= regionBox.top - 1 && boardBox.bottom <= regionBox.bottom + 1,
                    wide: boardBox.width >= regionBox.width - 32,
                    aspect: boardBox.width / boardBox.height,
                };
            }""")
            self.assertLessEqual(fit["scroll"], 1)
            self.assertEqual(fit["overflow"], "auto")
            self.assertTrue(fit["inside"])
            self.assertTrue(fit["wide"])
            self.assertGreater(abs(fit["aspect"] - (16 / 9)), 0.25)

            page.locator("#clear-board").click()
            served["ask"] = dashboard(8, interpretation=True)
            question.fill("Many cards")
            question.press("Enter")
            expect(board).to_have_attribute("data-pages", "1")
            expect(page.get_by_role("navigation", name="Board pages")).to_have_count(0)
            expect(page.get_by_role("heading", name="Card 0", exact=True)).to_be_visible()
            correction = page.get_by_role("textbox", name="Correct this interpretation")
            expect(correction).to_have_attribute("placeholder", "Not what you meant? Say what to change")
            reached = page.evaluate("""() => {
                const region = document.querySelector("#analytics-results");
                const card = [...document.querySelectorAll("h3")].find((node) => node.textContent === "Card 7")?.closest(".moab-b-card");
                const fix = document.querySelector(".interp-fix");
                if (!card || !fix) return { missing: true };
                const clip = (node) => {
                    for (let el = node.parentElement; el && el !== region; el = el.parentElement) {
                        const style = getComputedStyle(el);
                        if ((style.overflowY === "hidden" || style.overflowY === "clip") && el.scrollHeight > el.clientHeight + 1) return el.className || el.id;
                    }
                    return "";
                };
                region.scrollTop = 0;
                const fixDelta = fix.getBoundingClientRect().top - region.getBoundingClientRect().top;
                region.scrollTop += fixDelta;
                const fixBox = fix.getBoundingClientRect();
                const pane = region.getBoundingClientRect();
                const fixSeen = fixBox.top >= pane.top - 1 && fixBox.bottom <= pane.bottom + 1;
                card.scrollIntoView({ block: "center" });
                const cardBox = card.getBoundingClientRect();
                const after = region.getBoundingClientRect();
                const cardInside = cardBox.height <= after.height + 1
                    ? cardBox.top >= after.top - 1 && cardBox.bottom <= after.bottom + 1
                    : cardBox.top < after.bottom && cardBox.bottom > after.top;
                return {
                    overflow: getComputedStyle(region).overflowY,
                    taller: region.scrollHeight > region.clientHeight + 8,
                    scrolled: region.scrollTop > 0,
                    clip: clip(card),
                    fixSeen,
                    cardInside,
                    cardTall: cardBox.height > 40,
                };
            }""")
            self.assertFalse(reached.get("missing"), reached)
            self.assertEqual(reached["overflow"], "auto")
            self.assertTrue(reached["taller"], reached)
            self.assertTrue(reached["scrolled"], reached)
            self.assertEqual(reached["clip"], "", reached)
            self.assertTrue(reached["fixSeen"], reached)
            self.assertTrue(reached["cardInside"], reached)
            self.assertTrue(reached["cardTall"], reached)
            expect(page.get_by_role("heading", name="Card 7", exact=True)).to_be_visible()
            expect(page.locator("#dock #question")).to_be_visible()

            page.get_by_role("button", name="Present full screen").click()
            page.wait_for_function("""() => {
                const stage = document.fullscreenElement || document.querySelector(".board-stage.board-stage-present");
                const frame = stage?.querySelector(".board-stage-frame");
                if (!frame) return false;
                const box = frame.getBoundingClientRect();
                return box.x === 0 && box.y === 0
                    && box.width === window.innerWidth && box.height === window.innerHeight;
            }""")
            expect(page.get_by_role("cell", name="Ada", exact=True).first).to_be_in_viewport()
            expect(page.get_by_role("switch", name="Rotate pages")).to_have_count(0)
            expect(board).to_have_attribute("data-pages", re.compile(r"^[2-9]"))
            expect(page.get_by_role("navigation", name="Board pages")).to_be_visible()
            expect(page.get_by_role("heading", name="Card 0", exact=True)).to_be_visible()
            expect(page.get_by_role("heading", name="Card 7", exact=True)).to_have_count(0)
            page.locator(".board-stage").focus()
            page.keyboard.press("ArrowRight")
            expect(board).to_have_attribute("data-page", "2")
            expect(page.get_by_role("heading", name="Card 0", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Previous page").click()
            expect(board).to_have_attribute("data-page", "1")
            expect(page.get_by_role("heading", name="Card 0", exact=True)).to_be_visible()
            page.locator(".board-close").click()
            page.wait_for_function("() => !document.fullscreenElement && !document.querySelector('.board-stage-present')")
            expect(board).to_have_attribute("data-pages", "1")
            expect(page.get_by_role("heading", name="Card 7", exact=True)).to_be_attached()
            contained = page.evaluate("""() => {
                const shown = document.querySelector(".moab-board");
                const box = shown.getBoundingClientRect();
                return Math.abs(box.width / box.height - 16 / 9);
            }""")
            self.assertGreater(contained, 0.25)

            # A later ordinary answer scrolls, even though the earlier stage stays mounted.
            served["ask"] = {"board": {"title": "Follow-up note"}}
            question.fill("Follow-up note")
            question.press("Enter")
            follow = page.get_by_role("heading", name="Follow-up note", exact=True)
            expect(follow).to_be_visible()
            self.assertGreaterEqual(page.locator("#thread .board-stage").count(), 1)
            self.assertEqual(page.locator("#thread .board-stage-active").count(), 0)
            page.locator("#thread .board-stage").evaluate("el => el.style.minHeight = '160vh'")
            scrolled = page.evaluate("""() => {
                const region = document.querySelector("#analytics-results");
                const thread = document.querySelector("#thread");
                const heading = [...region.querySelectorAll("h3")].find((node) => node.textContent === "Follow-up note");
                // Follow-latest may already rest at the bottom. Start at the top so this scroll can move.
                region.scrollTop = 0;
                const before = region.scrollTop;
                const delta = heading.getBoundingClientRect().top - region.getBoundingClientRect().top;
                region.scrollTop += delta;
                const box = heading.getBoundingClientRect();
                const pane = region.getBoundingClientRect();
                return {
                    region: getComputedStyle(region).overflowY,
                    thread: getComputedStyle(thread).overflowY,
                    moved: region.scrollTop !== before,
                    taller: region.scrollHeight > region.clientHeight + 8,
                    seen: box.top >= pane.top - 1 && box.bottom <= pane.bottom + 1,
                };
            }""")
            self.assertEqual(scrolled["region"], "auto")
            self.assertNotEqual(scrolled["thread"], "hidden")
            self.assertTrue(scrolled["taller"])
            self.assertTrue(scrolled["moved"])
            self.assertTrue(scrolled["seen"])
            page.locator("#thread .board-stage").evaluate("el => el.style.minHeight = ''")
            page.locator("#analytics-results").evaluate("el => { el.scrollTop = 0; }")

            # An unavailable follow-up also clears the active stage so overflow returns.
            page.locator("#clear-board").click()
            served["ask"] = dashboard(1)
            question.fill("Board again")
            question.press("Enter")
            expect(page.locator(".moab-board")).to_be_visible()
            self.assertEqual(page.locator("#thread .board-stage-active").count(), 1)
            served["ask"] = {"outcome": "unavailable"}
            question.fill("Unavailable follow-up")
            question.press("Enter")
            empty = page.locator("#thread article.a").last.locator(".empty-state")
            expect(empty.get_by_role("heading", name="No data", exact=True)).to_be_visible()
            self.assertGreaterEqual(page.locator("#thread .board-stage").count(), 1)
            self.assertEqual(page.locator("#thread .board-stage-active").count(), 0)
            page.locator("#thread .board-stage").evaluate("el => el.style.minHeight = '160vh'")
            empty_scroll = page.evaluate("""() => {
                const region = document.querySelector("#analytics-results");
                const thread = document.querySelector("#thread");
                const heading = [...region.querySelectorAll("h2, h3")].find((node) => node.textContent === "No data");
                region.scrollTop = 0;
                const before = region.scrollTop;
                const delta = heading.getBoundingClientRect().top - region.getBoundingClientRect().top;
                region.scrollTop += delta;
                const box = heading.getBoundingClientRect();
                const pane = region.getBoundingClientRect();
                return {
                    region: getComputedStyle(region).overflowY,
                    thread: getComputedStyle(thread).overflowY,
                    moved: region.scrollTop !== before,
                    taller: region.scrollHeight > region.clientHeight + 8,
                    seen: box.top >= pane.top - 1 && box.bottom <= pane.bottom + 1,
                };
            }""")
            self.assertEqual(empty_scroll["region"], "auto")
            self.assertNotEqual(empty_scroll["thread"], "hidden")
            self.assertTrue(empty_scroll["taller"])
            self.assertTrue(empty_scroll["moved"])
            self.assertTrue(empty_scroll["seen"])
            page.locator("#thread .board-stage").evaluate("el => el.style.minHeight = ''")
            page.locator("#analytics-results").evaluate("el => { el.scrollTop = 0; }")

            # A pinned view's present mode is the kiosk: fullscreen, no composer, optional page rotation.
            page.locator("#open-scope").click()
            scope = page.locator("#scope-card")
            scope.locator("#scope-pins summary").click()
            scope.get_by_role("button", name="Wallboard", exact=True).click()
            kiosk = page.locator(".board-stage[data-kiosk]")
            expect(kiosk).to_be_visible()
            expect(kiosk.locator(".board-view")).to_have_css("overflow-y", "hidden")
            expect(page.locator("#thread")).to_be_hidden()
            kiosk.get_by_role("button", name="Present full screen").click()
            expect(page.locator("body")).to_have_class(re.compile(r"board-kiosk"))
            expect(page.locator("#dock")).to_be_hidden()
            expect(page.get_by_role("switch", name="Rotate pages")).to_be_visible()
            kiosk.locator(".board-close").click()
            expect(page.locator("#dock")).to_be_visible()
            expect(page.locator("body")).not_to_have_class(re.compile(r"board-kiosk"))

            # Two titled sections at 365px with 30px headers. Both headers leave room for
            # one row; the header left on screen leaves room for both. The page count has to settle.
            def two_sections():
                lines = [
                    "root = Dashboard([alpha, beta])",
                    'alpha = Section("Alpha", [row_0])',
                    'beta = Section("Beta", [row_1])',
                    "row_0 = Row([card_0])",
                    "row_1 = Row([card_1])",
                    'card_0 = Card("Card 0", [table_0], "full")',
                    'card_1 = Card("Card 1", [table_1], "full")',
                    'table_0 = Table("sales", [name])',
                    'table_1 = Table("sales", [name])',
                    'name = Column("name", "Name")',
                ]
                board = dashboard(1)
                board["lang"] = "\n".join(lines)
                return board

            page.add_style_tag(content="""
                html.board-threshold .moab-board {
                    height: 365px !important; min-height: 365px !important; max-height: 365px !important;
                    flex: 0 0 365px !important;
                }
                html.board-threshold .moab-b-section-head {
                    height: 30px !important; box-sizing: border-box !important; overflow: hidden !important;
                }
            """)
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.locator("#clear-board").click()
            page.evaluate("() => document.documentElement.classList.add('board-threshold')")
            served["ask"] = two_sections()
            question.fill("Two sections")
            question.press("Enter")
            pages = page.locator(".moab-b-pages")
            expect(pages.get_by_role("heading", name="Alpha", exact=True)).to_be_visible()
            expect(pages.get_by_role("heading", name="Beta", exact=True)).to_be_visible()
            expect(board).to_have_attribute("data-pages", "1")
            page.get_by_role("button", name="Present full screen").click()
            page.wait_for_function("""() => {
                const stage = document.fullscreenElement || document.querySelector(".board-stage.board-stage-present");
                const board = stage && stage.querySelector(".moab-board");
                return board && board.dataset.pages === "2" && board.dataset.rowsPerPage === "1";
            }""")
            measured = page.evaluate("""() => {
                const board = document.querySelector(".moab-board");
                const heads = [...document.querySelectorAll(".moab-b-section-head")].map((node) => node.offsetHeight);
                return { height: board.clientHeight, heads, pages: board.dataset.pages, rows: board.dataset.rowsPerPage };
            }""")
            self.assertEqual(measured["height"], 365, measured)
            self.assertTrue(measured["heads"], measured)
            self.assertTrue(all(height == 30 for height in measured["heads"]), measured)
            self.assertEqual(measured["pages"], "2", measured)
            self.assertEqual(measured["rows"], "1", measured)
            settled = page.evaluate("""() => new Promise((resolve) => {
                const read = () => {
                    const board = document.querySelector(".moab-board");
                    return `${board.dataset.pages}:${board.dataset.rowsPerPage}:${board.dataset.page}`;
                };
                const samples = [];
                const take = (left) => {
                    samples.push(read());
                    if (left === 0) resolve(samples);
                    else requestAnimationFrame(() => take(left - 1));
                };
                take(4);
            })""")
            self.assertEqual(set(settled), {"2:1:1"}, settled)
            expect(pages.get_by_role("heading", name="Beta", exact=True)).to_have_count(0)
            page.get_by_role("button", name="Next page").click()
            expect(pages.get_by_role("heading", name="Beta", exact=True)).to_be_visible()
            expect(pages.get_by_role("heading", name="Alpha", exact=True)).to_have_count(0)
            expect(board).to_have_attribute("data-pages", "2")
            expect(board).to_have_attribute("data-rows-per-page", "1")
            self.assertFalse(any("Maximum update depth" in item or "Too many re-renders" in item for item in page_errors), page_errors)
            page.locator(".board-close").click()
            page.wait_for_function("() => !document.fullscreenElement && !document.querySelector('.board-stage-present')")
            page.evaluate("() => document.documentElement.classList.remove('board-threshold')")
            browser.close()

    def test_repository_board_scrolls_inline_and_reflows_in_fullscreen(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.moab.components.validate import manifest_for

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": "github", "description": "Test integration"},
        ]))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        repos = [{"name": f"repo-{i:02}", "branch": "main"} for i in range(17)]
        payload = {
            "shape": "board",
            "source": "integration",
            "feedback_token": "repository-board-test",
            "lang": '\n'.join([
                'root = Dashboard([filters, section])',
                'filters = FilterBar([branch_filter])',
                'branch_filter = SelectFilter("repos", "branch", "Default Branch")',
                'section = Section("GitHub", [row])',
                'row = Row([repositories, branches])',
                'repositories = Card("Repositories", [repo_table], "half", "GitHub repositories staged by the collector")',
                'branches = Card("Branches", [branch_table], "half")',
                'repo_table = Table("repos", [name])',
                'branch_table = Table("repos", [branch])',
                'name = Column("name", "Repository")',
                'branch = Column("branch", "Branch")',
            ]),
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"repos": {
                "fields": [{"name": field, "type": "text"} for field in ("name", "branch")],
                "rows": repos,
                "total": len(repos),
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
        }

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 480})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            page.route("**/ask/query", lambda route: route.fulfill(json=payload))
            page.locator("#open-scope").click()
            scope = page.locator("#scope-card")
            scope.locator('#selector-integrations [data-key="github"]').click()
            scope.get_by_role("button", name="Back to Analytics").click()
            question = page.get_by_role("textbox", name="Question")
            question.fill("Show repos")
            with page.expect_request("**/ask/query") as request:
                question.press("Enter")
            self.assertEqual(request.value.post_data_json["integration"], "github")
            stage = page.get_by_role("region", name="Board", exact=True)
            canvas = stage.locator(".canvas")
            table = stage.get_by_role("region", name="Repositories", exact=True)
            expect(stage.get_by_text("Default Branch", exact=True)).to_be_visible()
            expect(table.get_by_role("cell", name="repo-00")).to_have_count(1)

            rerun = page.locator("#ask").get_attribute("data-rerun")

            def select_branch(label, params):
                trigger = stage.locator("abos-dropdown .abos-dropdown-trigger")
                page.route(f"**{rerun}", lambda route: route.fulfill(json={
                    **payload, "controls": {"params": params},
                }), times=1)
                trigger.click()
                option = page.get_by_role("option", name=label, exact=True)
                expect(option).to_be_visible()
                with page.expect_request(f"**{rerun}") as request:
                    option.click(timeout=3000)
                self.assertEqual(request.value.post_data_json["params"], params)
                expect(trigger).to_have_text(label)

            select_branch("main", {"filters": {"repos": {"branch": "main"}}})

            dock = page.locator("#dock")
            dock_box = dock.bounding_box()
            last_row = table.get_by_role("cell", name="repo-09")
            last_row.scroll_into_view_if_needed()
            expect(last_row).to_be_in_viewport()
            inline_scroll = page.evaluate("""() => {
                const region = document.querySelector("#analytics-results");
                const canvas = document.querySelector(".board-stage .canvas");
                return {
                    region: region.scrollTop > 0 && region.scrollHeight > region.clientHeight + 8,
                    canvas: canvas.scrollTop,
                    overflow: getComputedStyle(region).overflowY,
                };
            }""")
            self.assertEqual(inline_scroll["overflow"], "auto")
            self.assertTrue(inline_scroll["region"], inline_scroll)
            self.assertEqual(inline_scroll["canvas"], 0)
            self.assertEqual(dock.bounding_box(), dock_box)
            table.get_by_role("button", name="Next", exact=True).click()
            table.get_by_role("cell", name="repo-16").scroll_into_view_if_needed()
            expect(table.get_by_role("cell", name="repo-16")).to_be_in_viewport()

            # Use the existing fallback at phone width to exercise both presentation paths.
            for width, height in [(1440, 480), (390, 700)]:
                with self.subTest(width=width):
                    page.set_viewport_size({"width": width, "height": height})
                    if width == 390:
                        stage.evaluate("el => { el.requestFullscreen = undefined; }")
                    stage.get_by_role("button", name="Present full screen").click()
                    back = stage.get_by_role("button", name="Back to Analytics")
                    expect(back).to_have_attribute("data-shell-back", "")
                    expect(back.locator("svg")).to_be_visible()
                    frame = stage.locator(".board-stage-frame")
                    self.assertEqual(frame.bounding_box(), {"x": 0, "y": 0, "width": width, "height": height})
                    last_repo = table.get_by_role("cell", name="repo-16")
                    last_repo.scroll_into_view_if_needed()
                    expect(last_repo).to_be_in_viewport()
                    branches = stage.get_by_role("region", name="Branches", exact=True)
                    repo_box, branch_box = table.bounding_box(), branches.bounding_box()
                    if width == 390:
                        self.assertEqual(repo_box["x"], branch_box["x"])
                        self.assertGreaterEqual(branch_box["y"], repo_box["y"] + repo_box["height"])
                        branches.get_by_role("cell", name="main", exact=True).last.scroll_into_view_if_needed()
                        expect(branches.get_by_role("cell", name="main", exact=True).last).to_be_in_viewport()
                    else:
                        self.assertEqual(repo_box["y"], branch_box["y"])
                        self.assertGreater(branch_box["x"], repo_box["x"])
                    if width == 1440:
                        self.assertTrue(stage.evaluate("el => el === document.fullscreenElement"))
                        select_branch("All", {})
                    else:
                        expect(stage).to_have_class(re.compile(r"\bboard-stage-present\b"))
                        select_branch("main", {"filters": {"repos": {"branch": "main"}}})
                    back.click()
                    expect(back).to_be_hidden()
            browser.close()

    def test_smart_board_editor_back_and_shared_version_dropdown(self):
        from playwright.sync_api import expect, sync_playwright

        from apps.tenancy import services as tenancy

        fixture = World()
        tenancy.save_setting(fixture.acme, tenancy.SMART_BOARD_POLICY, "Current saved policy.", actor_id=fixture.olive.pk)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page(viewport={"width": 1280, "height": 480})
            prompts = []
            def dismiss_prompt(dialog):
                prompts.append(dialog.message)
                dialog.dismiss()

            account.on("dialog", dismiss_prompt)
            account.goto(f"{self.live_server_url}/login/")
            account.get_by_role("textbox", name="Email").fill(fixture.olive.email)
            account.locator('input[name="password"]').fill(PASSWORD)
            account.get_by_role("button", name="Sign in", exact=True).click()
            account.goto(f"{self.live_server_url}/monitor/analytics/")
            scope_button = account.get_by_role("button", name="Scope", exact=True)
            expect(scope_button).to_have_text("")
            expect(scope_button.locator("svg")).to_have_count(1)
            scope_button.click()
            scope = account.get_by_role("dialog", name="Scope")
            switch = scope.get_by_role("switch", name="Smart Board")
            track = switch.locator(".shell-switch-track")
            expect(scope.locator(".moab-seg")).to_have_count(0)
            expect(track).to_have_css("width", "40px")
            expect(track).to_have_css("height", "24px")
            expect(switch).to_have_attribute("aria-checked", "true")
            expect(switch).to_have_text("")
            accents = []
            for palette in ("editorial", "showcase"):
                accent = account.evaluate("""palette => {
                    document.documentElement.dataset.palette = palette;
                    const sample = document.createElement("span");
                    sample.style.backgroundColor = "var(--accent)";
                    document.body.append(sample);
                    const color = getComputedStyle(sample).backgroundColor;
                    sample.remove();
                    return color;
                }""", palette)
                expect(track).to_have_css("background-color", accent)
                accents.append(accent)
            self.assertNotEqual(*accents)
            switch.press("Space")
            expect(switch).to_have_attribute("aria-checked", "false")
            expect(track).to_have_css("background-color", "rgb(199, 212, 223)")
            account.reload()
            account.get_by_role("button", name="Scope", exact=True).click()
            expect(switch).to_have_attribute("aria-checked", "false")
            edit = scope.get_by_role("button", name="Edit policy")
            expect(edit).to_be_disabled()
            expect(edit).to_have_css("opacity", "0.55")
            expect(edit).to_have_css("cursor", "not-allowed")
            self.assertFalse(edit.evaluate("el => { el.focus(); return el.matches(':focus'); }"))
            edit.evaluate("el => el.click()")
            expect(scope.get_by_role("region", name="Smart Board policy")).to_have_count(0)
            switch.click()
            expect(switch).to_have_attribute("aria-checked", "true")
            expect(edit).to_be_enabled()
            edit.click()
            expect(scope.get_by_role("region", name="Smart Board policy")).to_be_visible()
            switch.click()
            expect(switch).to_have_attribute("aria-checked", "false")
            expect(scope.get_by_role("region", name="Smart Board policy")).to_have_count(0)
            expect(edit).to_be_disabled()
            expect(scope.locator("#scope-options")).to_be_visible()
            switch.click()
            expect(switch).to_have_attribute("aria-checked", "true")
            expect(edit).to_be_enabled()
            edit.click()
            editor = scope.get_by_role("region", name="Smart Board policy")
            policy = editor.get_by_role("textbox", name="Generation policy")
            expect(policy).to_have_value("Current saved policy.")
            expect(edit).to_be_hidden()
            expect(scope.get_by_role("button", name="Back to Analytics")).to_be_visible()
            trigger = editor.locator("abos-dropdown:has(#smart-board-version) .abos-dropdown-trigger")
            textarea_x = policy.bounding_box()["x"]
            textarea_width = policy.bounding_box()["width"]
            trigger.click()
            prior = scope.get_by_role("option", name=re.compile(r"^1 ·"))
            expect(prior).to_be_in_viewport()
            self.assertEqual(policy.bounding_box()["x"], textarea_x)
            self.assertEqual(policy.bounding_box()["width"], textarea_width)
            prior.click()
            expect(policy).not_to_have_value("Current saved policy.")
            expect(trigger).to_contain_text(re.compile(r"^1 ·"))
            delete = editor.get_by_role("button", name="Delete Smart Board policy version 1", exact=True)
            expect(delete).to_be_disabled()
            expect(delete).to_have_css("opacity", "0.55")
            self.assertEqual(policy.bounding_box()["x"], textarea_x)
            self.assertEqual(policy.bounding_box()["width"], textarea_width)
            policy.fill("Unsaved draft.")
            back = editor.get_by_role("button", name="Back to scope")
            back.hover()
            expect(back).to_have_css("border-top-width", "0px")
            expect(back).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            account.mouse.move(2, 2)
            back.evaluate("el => el.focus({focusVisible: true})")
            expect(back).to_be_focused()
            self.assertTrue(back.evaluate("el => el.matches(':focus-visible')"))
            expect(back).to_have_css("outline-style", "solid")
            expect(back).to_have_css("outline-width", "2px")
            expect(back).to_have_css("outline-offset", "2px")
            back.click()
            expect(scope).to_be_visible()
            expect(editor).to_have_count(0)
            expect(edit).to_be_focused()
            edit.click()
            expect(policy).not_to_have_value("Current saved policy.")
            expect(trigger).to_contain_text(re.compile(r"^1 ·"))
            expect(delete).to_be_disabled()
            trigger.click()
            scope.get_by_role("option", name=re.compile(r"^2 ")).click()
            expect(policy).to_have_value("Current saved policy.")
            expect(trigger).to_contain_text("2 (current)")
            self.assertEqual(prompts, [])
            delete = editor.get_by_role("button", name="Delete Smart Board policy version 2", exact=True)
            expect(delete).to_be_enabled()
            delete.click()
            confirm = account.get_by_role("dialog", name="Delete Smart Board policy version 2?")
            expect(confirm).to_be_visible()
            expect(confirm).to_contain_text("This cannot be undone.")
            confirm.get_by_role("button", name="Cancel", exact=True).click()
            expect(confirm).to_be_hidden()
            expect(trigger).to_contain_text("2 (current)")
            expect(delete).to_be_enabled()
            self.assertEqual(prompts, [])
            policy.fill("")
            delete.click()
            expect(confirm).to_be_visible()
            confirm.get_by_role("button", name="Delete policy version", exact=True).click()
            expect(editor.get_by_role("status")).to_have_text("Deleted Smart Board policy version 2.")
            expect(trigger).to_contain_text("1 (current)")
            expect(editor.get_by_role("button", name="Delete Smart Board policy version 1", exact=True)).to_be_disabled()
            trigger.click()
            expect(scope.get_by_role("option")).to_have_count(1)
            browser.close()
        self.assertEqual(list(tenancy.setting_versions(fixture.acme, tenancy.SMART_BOARD_POLICY)
                              .values_list("version", flat=True)), [1])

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
        # The isolated browser fixture has no live collectors. Supply three pickable rows
        # while leaving Websites enabled but unavailable.
        self.enterContext(patch("apps.moab.entry.integrations.available", return_value=[
            {"key": key, "description": "Test integration"} for key in ("github", "godaddy", "plaid")
        ]))
        canopy.create_gateway(fixture.olive, location_id=fixture.loc_north.pk, identifier="shell-gateway", name="shell-gateway")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page(locale="en-US", timezone_id="America/Los_Angeles")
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
            menu_box = account.evaluate("""() => {
                const side = document.querySelector(".shell-sidebar").getBoundingClientRect();
                const head = document.querySelector(".shell-heading").getBoundingClientRect();
                const cardEl = document.querySelector(".shell-profile");
                const card = cardEl.getBoundingClientRect();
                return {
                    left: card.left - side.left, right: side.right - card.right,
                    narrower: head.width - card.width,
                    radius: getComputedStyle(cardEl).borderTopLeftRadius,
                    avatar: getComputedStyle(document.querySelector(".shell-avatar-user")).backgroundImage,
                };
            }""")
            self.assertGreater(menu_box["left"], 4)
            self.assertGreater(menu_box["right"], 4)
            self.assertGreater(menu_box["narrower"], 8)
            self.assertEqual(menu_box["radius"], "12px")
            summary = account.locator(".shell-account summary")
            menu_actions = [
                account.locator(".shell-profile").get_by_role("link", name="Account"),
                account.locator(".shell-profile").get_by_role("link", name="Security"),
                account.locator(".shell-profile").get_by_role("button", name="Log out"),
            ]
            theme_before = account.evaluate("""() => ({
                theme: document.documentElement.dataset.theme || "",
                palette: document.documentElement.dataset.palette || "",
            })""")
            account.evaluate("""() => {
                document.documentElement.dataset.theme = "light";
                document.documentElement.dataset.palette = "standard";
            }""")

            def menu_focus():
                return account.evaluate("""() => {
                    const host = document.querySelector(".app-signed-in");
                    const swatch = (color) => {
                        const probe = document.createElement("div");
                        probe.style.background = color;
                        host.append(probe);
                        const value = getComputedStyle(probe).backgroundColor;
                        probe.remove();
                        return value;
                    };
                    const sidebar = document.querySelector(".shell-sidebar");
                    const side = sidebar.getBoundingClientRect();
                    const innerRight = side.right - parseFloat(getComputedStyle(sidebar).borderRightWidth);
                    const heading = document.querySelector(".shell-heading");
                    const summaryEl = document.querySelector(".shell-account summary");
                    const card = document.querySelector(".shell-profile");
                    const cardBox = card.getBoundingClientRect();
                    const border = parseFloat(getComputedStyle(card).borderLeftWidth);
                    const paint = (el) => {
                        const style = getComputedStyle(el);
                        const box = el.getBoundingClientRect();
                        return {
                            background: style.backgroundColor,
                            outline: style.outlineStyle,
                            radius: style.borderTopLeftRadius,
                            left: box.left,
                            right: box.right,
                        };
                    };
                    const head = paint(heading);
                    return {
                        active: document.activeElement === summaryEl
                            ? "trigger"
                            : (document.activeElement.querySelector("span") || document.activeElement).textContent.trim(),
                        selection: swatch("var(--sel-bg)"),
                        triggerFocus: swatch("color-mix(in srgb, var(--accent) 20%, var(--sel-bg))"),
                        heading: head,
                        headingFull: Math.abs(head.left - side.left) < 1 && Math.abs(head.right - innerRight) < 1,
                        summaryOutline: getComputedStyle(summaryEl).outlineStyle,
                        summaryRadius: getComputedStyle(summaryEl).borderTopLeftRadius,
                        actions: [...card.querySelectorAll("a, button")].map(el => {
                            const box = el.getBoundingClientRect();
                            return {
                                name: (el.querySelector("span") || el).textContent.trim(),
                                focused: el === document.activeElement,
                                ...paint(el),
                                full: Math.abs(box.left - (cardBox.left + border)) < 1
                                    && Math.abs(box.right - (cardBox.right - border)) < 1,
                            };
                        }),
                    };
                }""")

            def assert_trigger_focused():
                snap = menu_focus()
                self.assertEqual(snap["active"], "trigger")
                self.assertNotEqual(snap["selection"], snap["triggerFocus"])
                self.assertEqual(snap["heading"]["background"], snap["triggerFocus"])
                self.assertEqual(snap["heading"]["radius"], "0px")
                self.assertTrue(snap["headingFull"])
                self.assertEqual(snap["summaryOutline"], "none")
                self.assertEqual(snap["summaryRadius"], "0px")
                for row in snap["actions"]:
                    self.assertEqual(row["background"], "rgba(0, 0, 0, 0)", row["name"])
                    self.assertFalse(row["focused"])

            def assert_action_focused(name):
                snap = menu_focus()
                self.assertEqual(snap["active"], name)
                self.assertEqual(snap["heading"]["background"], snap["selection"])
                self.assertNotEqual(snap["heading"]["background"], snap["triggerFocus"])
                self.assertEqual(snap["heading"]["radius"], "0px")
                self.assertTrue(snap["headingFull"])
                self.assertEqual(snap["summaryOutline"], "none")
                self.assertEqual(snap["summaryRadius"], "0px")
                matched = [row for row in snap["actions"] if row["name"] == name]
                self.assertEqual(len(matched), 1)
                row = matched[0]
                self.assertTrue(row["focused"])
                self.assertEqual(row["background"], snap["selection"])
                self.assertEqual(row["outline"], "none")
                self.assertEqual(row["radius"], "0px")
                self.assertTrue(row["full"], name)
                for other in snap["actions"]:
                    if other["name"] == name:
                        continue
                    self.assertEqual(other["background"], "rgba(0, 0, 0, 0)", other["name"])
                    self.assertFalse(other["focused"])

            expect(summary).to_be_focused()
            account.keyboard.press("Tab")
            expect(menu_actions[0]).to_be_focused()
            account.keyboard.press("Shift+Tab")
            expect(summary).to_be_focused()
            assert_trigger_focused()
            for action, name in zip(menu_actions, ("Account", "Security", "Log out"), strict=True):
                account.keyboard.press("Tab")
                expect(action).to_be_focused()
                assert_action_focused(name)
            light_trigger = menu_focus()["triggerFocus"]
            account.keyboard.press("Shift+Tab")
            account.keyboard.press("Shift+Tab")
            account.keyboard.press("Shift+Tab")
            expect(summary).to_be_focused()
            account.evaluate("""() => {
                document.documentElement.dataset.theme = "dark";
                document.documentElement.dataset.palette = "editorial";
            }""")
            self.assertNotEqual(menu_focus()["triggerFocus"], light_trigger)
            editorial_avatar = account.evaluate("""() => getComputedStyle(document.querySelector(".shell-avatar-user")).backgroundImage""")
            self.assertNotEqual(editorial_avatar, menu_box["avatar"])
            self.assertIn("gradient", editorial_avatar)
            assert_trigger_focused()
            for action, name in zip(menu_actions, ("Account", "Security", "Log out"), strict=True):
                account.keyboard.press("Tab")
                expect(action).to_be_focused()
                assert_action_focused(name)
            account.evaluate("""previous => {
                const root = document.documentElement;
                if (previous.theme) root.dataset.theme = previous.theme;
                else delete root.dataset.theme;
                if (previous.palette) root.dataset.palette = previous.palette;
                else delete root.dataset.palette;
            }""", theme_before)
            account.keyboard.press("Escape")
            expect(account.locator(".shell-profile")).not_to_be_visible()

            account.get_by_role("button", name="Collapse", exact=True).click()
            expect(account.locator(".app-frame")).to_have_attribute("data-collapsed", "")
            account.locator(".shell-account summary").click()
            expect(account.locator(".shell-profile")).to_be_visible()
            for label in ("Account", "Security"):
                expect(account.locator(".shell-profile").get_by_role("link", name=label)).to_be_visible()
            expect(account.locator(".shell-profile").get_by_role("button", name="Log out")).to_be_visible()
            expect(account.locator(".shell-identity strong")).to_be_visible()
            expect(account.locator(".shell-identity small")).to_be_visible()
            collapsed_menu = account.evaluate("""() => {
                const side = document.querySelector(".shell-sidebar").getBoundingClientRect();
                const cardEl = document.querySelector(".shell-profile");
                const card = cardEl.getBoundingClientRect();
                const boxOf = (el) => {
                    const box = el.getBoundingClientRect();
                    const style = getComputedStyle(el);
                    return {
                        text: el.textContent.trim(),
                        left: box.left, right: box.right, top: box.top, bottom: box.bottom,
                        width: box.width, height: box.height,
                        clientWidth: el.clientWidth, scrollWidth: el.scrollWidth,
                        lineHeight: parseFloat(style.lineHeight) || 0,
                    };
                };
                const identity = cardEl.querySelector(".shell-identity");
                return {
                    sideLeft: side.left, sideRight: side.right, sideWidth: side.width,
                    cardLeft: card.left, cardRight: card.right, cardTop: card.top, cardBottom: card.bottom,
                    cardWidth: card.width,
                    name: boxOf(identity.querySelector("strong")),
                    email: boxOf(identity.querySelector("small")),
                    actions: [...cardEl.querySelectorAll("a span, button span")].map(boxOf),
                };
            }""")
            self.assertGreater(collapsed_menu["cardLeft"], collapsed_menu["sideLeft"])
            self.assertLess(collapsed_menu["cardRight"], collapsed_menu["sideRight"])
            self.assertGreater(collapsed_menu["sideWidth"] - collapsed_menu["cardWidth"], 8)
            self.assertLess(collapsed_menu["cardWidth"], 76)

            def inside_card(row):
                self.assertGreaterEqual(row["left"], collapsed_menu["cardLeft"] - 0.5, row["text"])
                self.assertLessEqual(row["right"], collapsed_menu["cardRight"] + 0.5, row["text"])
                self.assertGreaterEqual(row["top"], collapsed_menu["cardTop"] - 0.5, row["text"])
                self.assertLessEqual(row["bottom"], collapsed_menu["cardBottom"] + 0.5, row["text"])

            inside_card(collapsed_menu["name"])
            inside_card(collapsed_menu["email"])
            self.assertGreaterEqual(collapsed_menu["name"]["width"], 32, collapsed_menu["name"])
            self.assertGreater(collapsed_menu["name"]["lineHeight"], 0)
            self.assertLessEqual(
                collapsed_menu["name"]["height"],
                collapsed_menu["name"]["lineHeight"] * 2.2,
                collapsed_menu["name"],
            )
            self.assertGreaterEqual(collapsed_menu["email"]["width"], 32, collapsed_menu["email"])
            self.assertLessEqual(
                collapsed_menu["email"]["height"],
                collapsed_menu["email"]["lineHeight"] * 1.4,
                collapsed_menu["email"],
            )
            self.assertEqual(
                [row["text"] for row in collapsed_menu["actions"]],
                ["Account", "Security", "Log out"],
            )
            for row in collapsed_menu["actions"]:
                inside_card(row)
                self.assertLessEqual(row["scrollWidth"], row["clientWidth"] + 1, row)
                self.assertGreater(row["width"], 24, row)
            account.keyboard.press("Escape")
            expect(account.locator(".shell-profile")).not_to_be_visible()
            account.get_by_role("button", name="Expand", exact=True).click()
            expect(account.locator(".app-frame")).not_to_have_attribute("data-collapsed", "")

            account.get_by_role("button", name="Search", exact=True).click()
            search = account.get_by_role("searchbox", name="Search navigation")
            search.fill("Devices")
            expect(account.locator("#shell-search").get_by_role("link", name="Devices", exact=False)).to_be_visible()
            search.press("Enter")
            expect(account.locator("h1")).to_contain_text("Devices")
            device_add = account.locator("main .list-create > summary.list-add")
            expect(device_add).to_have_text("Add device")
            device_style = device_add.evaluate("""el => getComputedStyle(el).backgroundColor""")
            self.assertNotEqual(device_style, "rgba(0, 0, 0, 0)")
            account.locator(".shell-navigation").get_by_role("link", name="Gateways", exact=True).click()
            expect(account.locator("h1")).to_contain_text("Gateways")
            account.wait_for_load_state()
            account.get_by_role("link", name="View shell-gateway").click()
            detail = account.get_by_role("dialog", name="Gateways details")
            expect(detail).to_be_visible()
            expect(detail).to_contain_text("shell-gateway")
            expect(account.locator(".registry-table")).to_be_visible()
            close_detail = detail.get_by_role("button", name="Back to Gateways")
            expect(close_detail).to_have_attribute("data-shell-back", "")
            expect(close_detail.locator("svg")).to_be_visible()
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
            self.assertIn("/help/user-guide/", links)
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
                    "/ Configure / Telemetry / Metrics"
                )
            rail = account.locator(".shell-navigation")
            expect(rail.get_by_role("link", name="Metrics", exact=True)).to_have_attribute("aria-current", "page")

            account.goto(f"{self.live_server_url}/settings/")
            with account.expect_response(lambda response: response.url.endswith("/settings/moab/preferences")
                                         and response.request.method == "POST") as saved:
                account.locator("#appearance").select_option("dark")
            self.assertEqual(saved.value.status, 200)
            expect(account.locator("html")).to_have_attribute("data-theme", "dark")

            for path in ("/orient/sources/documents/", "/orient/ask/documents/"):
                self.assertEqual(account.goto(f"{self.live_server_url}{path}").status, 404)
            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.evaluate("document.documentElement.dataset.theme = 'light'")

            expect(account.locator("#scope-select")).to_have_count(0)
            tags = account.locator("#context-tiles")
            def assert_tag_ink(kind, token):
                self.assertTrue(tags.locator(f'[data-cat="{kind}"]').evaluate("""(tag, token) => {
                    const sample = document.createElement("span");
                    sample.style.color = `var(${token})`;
                    tag.append(sample);
                    const matches = getComputedStyle(tag).color === getComputedStyle(sample).color;
                    sample.remove();
                    return matches;
                }""", token))

            expect(tags.locator('[data-cat="suite"]')).to_have_text("ABOS")
            assert_tag_ink("suite", "--ok")
            self.assertLess(
                tags.bounding_box()["x"], account.locator("#ask").bounding_box()["x"]
            )
            baseline = account.locator("#scope-baseline")
            expect(baseline).to_have_attribute("aria-pressed", "true")
            formats = account.evaluate("""() => [
                ABOSLocalTime.format("2027-03-07"),
                ABOSLocalTime.format("2027-03-07T02:18:36.000Z"),
            ]""")
            self.assertEqual(formats[0], "Mar 7, 2027")
            self.assertRegex(formats[1], r"^Mar 6, 2027, 6:18\sPM$")

            account.locator("#open-scope").click()
            scope = account.get_by_role("dialog", name="Scope")
            integrations = scope.locator("#selector-integrations")
            expect(integrations.get_by_role("button")).to_have_count(5)
            expect(integrations.get_by_role("button").first).to_have_text("ABOS")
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
                expect(tags.locator('[data-cat="app"] .ctx-label')).to_have_text(
                    row.locator(".src-label").inner_text()
                )
            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.locator("#open-scope").click()
            expect(integrations.locator('[data-key="github"] img')).to_have_css("filter", "none")
            close_scope = scope.get_by_role("button", name="Back to Analytics")
            expect(close_scope).to_have_attribute("data-shell-back", "")
            expect(close_scope.locator("svg")).to_be_visible()
            close_scope.click()
            expect(scope).not_to_be_visible()
            account.locator("#open-scope").click()
            expect(scope.locator("details.scope-section > summary")).to_have_text(["Apps", "Documents", "Pinned Views", "Templates"])
            expect(scope.locator("details.scope-section[open]")).to_have_attribute("id", "scope-apps")
            upload_documents = account.locator("#ask").get_by_role("button", name="Upload documents", exact=True)
            upload_style = upload_documents.evaluate("""el => {
                const style = getComputedStyle(el);
                return {tag: el.tagName, className: el.className, borderTopWidth: style.borderTopWidth,
                    backgroundColor: style.backgroundColor};
            }""")
            self.assertEqual(upload_style["tag"], "BUTTON")
            self.assertIn("add", upload_style["className"].split())
            self.assertEqual(upload_style["borderTopWidth"], "0px")
            self.assertEqual(upload_style["backgroundColor"], "rgba(0, 0, 0, 0)")
            account.mouse.click(80, 220)
            expect(scope).not_to_be_visible()
            upload_documents.click()
            upload_dialog = account.get_by_role("dialog", name="Add documents")
            expect(upload_dialog).to_be_visible()
            with account.expect_response(lambda response: response.url.endswith("/sources/documents/upload")) as upload:
                upload_dialog.locator("#upload-input").set_input_files(
                    {"name": "private.csv", "mimeType": "text/csv", "buffer": b"region,total,expires\nNorth,10,2027-03-07T02:18:36.000Z\nSouth,20,2027-03-07\n"}
                )
            uploaded = upload.value
            self.assertEqual(uploaded.status, 201)
            close_upload = upload_dialog.get_by_role("button", name="Back to Analytics", exact=True)
            expect(close_upload).to_have_attribute("data-shell-back", "")
            expect(close_upload.locator("svg")).to_be_visible()
            close_upload.click()
            account.locator("#open-scope").click()
            docs_group = scope.locator("#scope-documents")
            expect(docs_group.locator("#documents-files")).to_be_hidden()
            chevron = docs_group.locator(".shell-chevron svg")
            expect(chevron).to_have_css("transform", "none")
            docs_group.locator("summary").press("Enter")
            expect(docs_group.locator("#documents-files")).to_be_visible()
            expect(chevron).to_have_css("transform", "matrix(-1, 0, 0, -1, 0, 0)")
            docs_group.locator("summary").click()
            expect(docs_group.locator("#documents-files")).to_be_hidden()
            docs_group.locator("summary").click()
            expect(account.locator("#documents-files")).to_contain_text("private.csv")
            expect(account.get_by_role("meter", name="Free storage space")).to_be_visible()
            document = account.locator("#documents-files .src.doc")
            expect(document).to_have_attribute("title", re.compile(r"uploaded [A-Z][a-z]{2} \d"))
            document.locator(".src-label").click()
            expect(document).to_have_attribute("aria-pressed", "true")
            expect(baseline).to_have_attribute("aria-pressed", "false")
            account.keyboard.press("Escape")
            account.locator("#open-scope").click()
            expect(scope.locator("details.scope-section[open]")).to_have_attribute("id", "scope-documents")
            scope.locator("#scope-apps summary").click()
            integrations.locator('[data-key="github"]').click()
            expect(tags.locator('[data-cat="app"]')).to_have_count(1)
            expect(tags.locator('[data-cat="doc"] .ctx-label')).to_have_text("private.csv")
            def assert_tag_fill(kind, token):
                self.assertTrue(tags.locator(f'[data-cat="{kind}"]').evaluate("""(tag, token) => {
                    const sample = document.createElement("span");
                    sample.style.backgroundColor = `var(${token})`;
                    tag.append(sample);
                    const matches = getComputedStyle(tag).backgroundColor === getComputedStyle(sample).backgroundColor;
                    sample.remove();
                    return matches;
                }""", token))
            assert_tag_ink("app", "--ctx-app-ink")
            assert_tag_fill("app", "--ctx-app-fill")
            account.evaluate("document.documentElement.dataset.theme = 'dark'")
            assert_tag_ink("app", "--ctx-app-ink")
            assert_tag_fill("app", "--ctx-app-fill")
            assert_tag_ink("doc", "--blue-ink")
            account.evaluate("document.documentElement.dataset.theme = 'light'")
            assert_tag_ink("doc", "--blue-ink")
            account.keyboard.press("Escape")
            expect(scope).not_to_be_visible()
            remove_doc = tags.get_by_role("button", name="Remove private.csv from the selection")
            remove_doc.click()
            expect(tags.locator('[data-cat="doc"]')).to_have_count(0)
            tags.locator('[data-cat="app"] button').click()
            expect(tags.locator('[data-cat="suite"]')).to_have_text("ABOS")
            account.evaluate("document.documentElement.dataset.theme = 'dark'")
            assert_tag_ink("suite", "--ok")
            account.evaluate("document.documentElement.dataset.theme = 'light'")
            self.assertEqual(account.evaluate("MoabSelection.keys()"), [])
            expect(account.locator("#question")).to_be_focused()
            account.locator("#open-scope").click()
            expect(scope).to_be_visible()
            expect(document).to_have_attribute("aria-pressed", "false")
            expect(baseline).to_have_attribute("aria-pressed", "true")
            account.keyboard.press("Escape")
            expect(scope).not_to_be_visible()

            account.goto(f"{self.live_server_url}/monitor/pinned-views/")
            self.assertEqual(account.url, f"{self.live_server_url}/monitor/analytics/")
            account.locator("#open-scope").click()
            scope.locator("#scope-pins summary").click()
            shelf = scope.locator("#pinned-views")
            expect(shelf.get_by_text("No saved views")).to_be_visible()

            scope.locator("#scope-documents summary").click()
            document.click()
            account.keyboard.press("Escape")
            completion = Completion(json.dumps({
                "interpretation": "Revenue by region.",
                "queries": [{"id": "sales", "entity": "data", "select": ["region", "total", "expires"]}],
                "lang": 'root = Stack([d])\nd = DataTable("Sales", "sales", ["region", "total", "expires"])',
            }), "test/model", 0, 0, 0, None)
            with patch("apps.moab.composer_client.complete", return_value=completion) as model:
                question = account.locator("#question")
                question.fill("Show revenue by region.")
                question.press("Enter")
                account.get_by_role("button", name="Pin this view", exact=True).click()
                expect(account.get_by_role("button", name="Remove pin", exact=True)).to_be_enabled()
                account.locator("#open-scope").click()
                scope.locator("#scope-pins summary").click()
                expect(shelf.get_by_role("button", name="Show revenue by region.", exact=True)).to_be_visible()
                account.reload()
                account.locator("#open-scope").click()
                scope.locator("#scope-pins summary").click()
                shelf.get_by_role("button", name="Show revenue by region.", exact=True).click()
                result = account.locator("#pinned-result")
                expect(result.get_by_role("cell", name="North")).to_be_visible()
                expect(result.get_by_role("cell", name=re.compile(r"^Mar 6, 2027, 6:18\sPM$"))).to_be_visible()
                expect(result.get_by_role("cell", name="Mar 7, 2027", exact=True)).to_be_visible()
                account.locator("#open-scope").click()
                expect(scope.locator("details.scope-section[open]")).to_have_attribute("id", "scope-pins")
                expect(shelf.get_by_role("button", name="Show revenue by region.", exact=True)).to_have_attribute("aria-current", "true")
                remove_pin = shelf.get_by_role("button", name="Remove saved view: Show revenue by region.")
                pin_removals = []

                def note_pin_removal(request):
                    if request.method == "POST" and request.url.endswith("/remove"):
                        pin_removals.append(request.url)

                account.on("request", note_pin_removal)
                account.wait_for_timeout(500)
                self.assertEqual(pin_removals, [])
                account.remove_listener("request", note_pin_removal)
                remove_pin.click()
                expect(result).to_be_hidden()
                expect(account.get_by_text("No saved views")).to_be_visible()
                self.assertEqual(model.call_count, 1)


            account.goto(f"{self.live_server_url}/monitor/analytics/")
            account.locator("#open-scope").click()
            documents_section = scope.locator("#scope-documents")
            if not documents_section.evaluate("(section) => section.open"):
                documents_section.locator("summary").click()
            remove = documents_section.get_by_role("button", name="Delete document: private.csv", exact=True)
            remove.click(timeout=5000)
            dialog = account.get_by_role("dialog", name="Delete private.csv?")
            expect(dialog).to_contain_text("This cannot be undone.")
            dialog.get_by_role("button", name="Cancel", exact=True).click()
            expect(remove).to_be_visible()
            remove.click()
            with account.expect_response(lambda response: response.url.endswith("/remove")) as removal:
                expect(remove).to_have_class("abos-delete abos-delete-small")
                expect(remove).to_have_attribute("title", "Delete document: private.csv")
                remove_box = remove.bounding_box()
                self.assertEqual((round(remove_box["width"]), round(remove_box["height"])), (44, 44))
                glyph_box = remove.locator("svg").bounding_box()
                self.assertEqual((round(glyph_box["width"]), round(glyph_box["height"])), (12, 12))
                dialog.get_by_role("button", name="Delete document", exact=True).click()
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
            expect(account.locator(".shell-navigation").get_by_text("Pinned Views", exact=True)).to_have_count(0)
            expect(account.locator(".app-frame")).not_to_contain_text("ABOS data")
            opener = account.locator("#open-scope")
            expect(opener).to_have_text("")
            expect(opener.locator("svg")).to_have_count(1)
            expect(account.locator(".ask-row > #context-tiles + #open-scope + #ask")).to_have_count(1)
            html = account.locator("html")
            initial_theme = html.get_attribute("data-theme")
            for theme in ("light", "dark"):
                html.evaluate("(html, theme) => html.dataset.theme = theme", theme)
                opener.hover()
                expect(opener).to_have_css("background-color", "rgba(0, 0, 0, 0)")
                expect(opener).to_have_css("border-top-width", "0px")
                expect(opener).to_have_css("color", account.locator(".ask-row").evaluate(
                    "row => getComputedStyle(row).color"
                ))
                account.locator("#ask").locator("button, input").first.press("Shift+Tab")
                expect(opener).to_be_focused()
                expect(opener).to_have_css("outline-style", "none")
                self.assertEqual(opener.evaluate(
                    "button => getComputedStyle(button, '::after').borderBottomWidth"
                ), "2px")
                opener.press("Enter")
                expect(scope).to_be_visible()
                account.keyboard.press("Escape")
                expect(scope).to_be_hidden()
            html.evaluate("""(html, theme) => {
                if (theme === null) html.removeAttribute('data-theme');
                else html.dataset.theme = theme;
            }""", initial_theme)
            size = opener.bounding_box()
            self.assertEqual(size["width"], size["height"])
            for viewport in ({"width": 1280, "height": 800}, {"width": 390, "height": 844}):
                account.set_viewport_size(viewport)
                self.assertGreater(account.locator("#question").bounding_box()["width"], 0)
                self.assertTrue(account.locator(".ask-row").evaluate("""row => {
                    const box = row.getBoundingClientRect();
                    const dock = row.parentElement.getBoundingClientRect();
                    return Math.abs(box.left - dock.left - (dock.right - box.right)) < 1 &&
                        Math.abs(box.left - dock.left - (dock.bottom - box.bottom)) < 1;
                }"""))
            account.set_viewport_size({"width": 1280, "height": 800})
            title_before_scope = title.bounding_box()
            account.locator("#open-scope").click()
            self.assertEqual(title.bounding_box(), title_before_scope)
            width, shared_width = scope.evaluate("""card => [
                card.getBoundingClientRect().width,
                Math.min(innerWidth, Math.max(30 * parseFloat(getComputedStyle(document.documentElement).fontSize), innerWidth * 0.42)),
            ]""")
            self.assertAlmostEqual(width, shared_width, delta=1)
            baseline = scope.get_by_role("button", name="ABOS")
            expect(baseline).to_have_attribute("aria-current", "true")
            expect(baseline).to_have_attribute("aria-pressed", "true")
            expect(baseline.locator(".src-label")).to_have_css("font-size", "12px")
            expect(baseline.locator(".src-label")).to_have_css("line-height", "16px")
            tag = account.locator("#context-tiles .ctx-tile")
            expect(tag).to_have_css("font-size", "14px")
            expect(tag).to_have_css("line-height", "20px")
            scope.locator("#scope-pins summary").click()
            scope.locator("#pinned-views").evaluate("""shelf => {
                shelf.insertAdjacentHTML("afterbegin", `
                    <span class="view" data-key="scale" data-state="ok">
                        <span class="view-label" role="button">Saved revenue</span>
                    </span>
                `);
            }""")
            pinned_label = scope.locator("#pinned-views .view-label")
            expect(pinned_label).to_have_css("font-size", "12px")
            expect(pinned_label).to_have_css("line-height", "16px")
            self.assertTrue(baseline.locator("img").get_attribute("src").endswith("suite-agora.png"))
            expect(baseline).to_have_css("opacity", "1")
            expect(scope.get_by_text("Apps", exact=True)).to_be_visible()
            expect(scope.get_by_text("Documents", exact=True)).to_be_visible()
            expect(scope.get_by_text("Pinned Views", exact=True)).to_be_visible()
            scope.locator("#scope-documents summary").click()
            expect(scope.get_by_role("button", name="Add document", exact=True)).to_have_count(0)
            expect(scope.get_by_role("button", name="Upload documents", exact=True)).to_have_count(0)
            gauge = scope.evaluate("""card => {
                const list = card.querySelector("#documents-files");
                const gauge = card.querySelector("#upload-gauge");
                for (let i = 0; i < 50; i++) {
                    const row = document.createElement("div");
                    row.className = "src doc";
                    row.textContent = "Document " + i;
                    list.append(row);
                }
                const bottom = gauge.getBoundingClientRect().bottom;
                list.scrollTop = list.scrollHeight;
                return {scrollTop: list.scrollTop, before: bottom, after: gauge.getBoundingClientRect().bottom,
                    listBottom: list.getBoundingClientRect().bottom, gaugeTop: gauge.getBoundingClientRect().top};
            }""")
            self.assertGreater(gauge["scrollTop"], 0, gauge)
            self.assertAlmostEqual(gauge["before"], gauge["after"], delta=1)
            self.assertGreaterEqual(gauge["gaugeTop"], gauge["listBottom"])
            account.keyboard.press("Escape")
            expect(scope).not_to_be_visible()
            self.assertEqual(title.bounding_box(), title_before_scope)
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
                        <header class="moab-b-card-head"><h3>Card</h3><p>Description</p></header>
                        <p class="board-description">Board copy</p>
                        <section class="guide-system"><h4>Fields</h4></section>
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
            expect(board.locator(".moab-table th")).to_have_css("font-size", "14px")
            expect(board.locator(".moab-table th")).to_have_css("line-height", "20px")
            expect(board.locator(".moab-b-card-head p")).to_have_css("font-size", "12px")
            expect(board.locator(".moab-b-card-head p")).to_have_css("line-height", "16px")
            expect(board.locator(".board-description")).to_have_css("font-size", "14px")
            expect(board.locator(".board-description")).to_have_css("line-height", "20px")
            expect(board.locator(".guide-system h4")).to_have_css("font-size", "12px")
            expect(board.locator(".guide-system h4")).to_have_css("line-height", "16px")
            expect(board.locator(".moab-chart-table table")).to_have_css("font-size", "14px")
            expect(board.locator(".moab-chart-table table")).to_have_css("line-height", "20px")
            expect(board.locator(".moab-chart-table th")).to_have_css("padding-top", "1.6px")
            expect(board.locator("h2")).to_have_css("font-size", "18px")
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
                    const rows = links.map(paint);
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
            for row in home["rows"]:
                self.assertEqual(row["glyphs"], int(row["tag"] == "SUMMARY"), row["title"])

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
            self.assertEqual(next(row["glyphs"] for row in events["rows"] if row["title"] == "Notifications"), 1)

            nav = account.locator(".shell-navigation")
            notifications = nav.locator('summary[title="Notifications"]')
            notifications.click()
            for child, parent in (
                ('a[title="Business events"] > span', 'summary[title="Health & Events"]'),
                ('summary[title="Notifications"] > svg', 'summary[title="Health & Events"]'),
                ('a[title="Targets"] > span', 'summary[title="Notifications"]'),
            ):
                child_box = nav.locator(child).bounding_box()
                parent_label = nav.locator(f"{parent} > span:not(.shell-chevron)").bounding_box()
                self.assertAlmostEqual(child_box["x"] - parent_label["x"], 16, delta=1, msg=child)
            notifications.click()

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
            self.assertEqual(settings_page["opaque"][0]["glyphs"], 0)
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

    def test_the_shared_dropdown_replaces_native_selects(self):
        from playwright.sync_api import expect, sync_playwright

        from config.testkit import member

        fixture = World()
        wes = member(fixture.olive, fixture.acme, "wes-dropdown@acme.example")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            errors = []
            account.on("pageerror", lambda error: errors.append(str(error)))
            account.goto(self.live_server_url)
            account.get_by_role("textbox", name="Email").fill(fixture.olive.email)
            account.locator('input[name="password"]').fill(PASSWORD)
            account.get_by_role("button", name="Sign in", exact=True).click()
            expect(account.locator(".shell-sidebar")).to_be_visible()

            def styles(locator):
                return locator.evaluate("""el => {
                    const style = getComputedStyle(el);
                    return {
                        borderTopWidth: style.borderTopWidth,
                        borderTopColor: style.borderTopColor,
                        radius: style.borderTopLeftRadius,
                        background: style.backgroundColor,
                        color: style.color,
                        shadow: style.boxShadow,
                        outline: style.outlineStyle,
                        font: style.fontFamily,
                        transform: style.transform,
                        minHeight: style.minHeight,
                    };
                }""")

            account.goto(f"{self.live_server_url}/settings/")
            account.evaluate("""() => {
                window.AgoraTheme.set("light");
                document.getElementById("appearance").value = "light";
            }""")
            palette = account.locator("abos-dropdown:has(#appearance)")
            trigger = palette.locator(".abos-dropdown-trigger")
            expect(trigger).to_be_visible()
            expect(palette.locator("select")).to_have_css("opacity", "0")
            expect(palette.locator("select")).to_have_attribute("aria-hidden", "true")
            # Select-only combobox focus model: field name, value, and (when open) active option.
            expect(trigger).to_have_attribute("role", "combobox")
            expect(trigger).to_have_attribute("aria-autocomplete", "none")
            expect(trigger).to_have_attribute("aria-haspopup", "listbox")
            expect(trigger).to_have_attribute("aria-expanded", "false")
            self.assertTrue(trigger.get_attribute("aria-controls"))
            name = trigger.get_attribute("aria-label") or ""
            self.assertIn("Appearance", name)
            self.assertIn("Light", name)
            light = styles(trigger)
            self.assertEqual(light["borderTopWidth"], "1px")
            self.assertEqual(light["borderTopColor"], "rgb(201, 196, 184)")
            self.assertEqual(light["radius"], "6px")
            self.assertEqual(light["background"], "rgb(250, 249, 245)")
            self.assertEqual(light["color"], "rgb(85, 85, 76)")
            self.assertIn("Inter", light["font"])
            # Closed-control typeahead: native select typing selects without opening.
            trigger.focus()
            self.assertEqual(account.locator("#appearance").input_value(), "light")
            account.keyboard.type("d")
            self.assertEqual(account.locator("#appearance").input_value(), "dark")
            expect(trigger).to_contain_text("Dark")
            expect(palette.locator(".abos-dropdown-menu")).to_be_hidden()
            dark_name = trigger.get_attribute("aria-label") or ""
            self.assertIn("Appearance", dark_name)
            self.assertIn("Dark", dark_name)
            account.evaluate("""() => {
                window.AgoraTheme.set("light");
                document.getElementById("appearance").value = "light";
            }""")
            expect(trigger).to_contain_text("Light")
            # Closed Home and End choose the last and first options
            # and run the existing preference change handler. The menu stays closed.
            trigger.focus()
            self.assertEqual(account.locator("#appearance").input_value(), "light")
            expect(account.locator("html")).to_have_attribute("data-theme", "light")
            account.keyboard.press("End")
            self.assertEqual(account.locator("#appearance").input_value(), "dark")
            expect(trigger).to_contain_text("Dark")
            expect(account.locator("html")).to_have_attribute("data-theme", "dark")
            expect(palette.locator(".abos-dropdown-menu")).to_be_hidden()
            expect(trigger).to_have_attribute("aria-expanded", "false")
            account.keyboard.press("Home")
            self.assertEqual(account.locator("#appearance").input_value(), "system")
            expect(trigger).to_contain_text("System")
            expect(palette.locator(".abos-dropdown-menu")).to_be_hidden()
            expect(trigger).to_have_attribute("aria-expanded", "false")
            account.evaluate("""() => {
                window.AgoraTheme.set("light");
                document.getElementById("appearance").value = "light";
            }""")
            trigger.focus()
            account.keyboard.press("ArrowDown")
            menu = account.locator(".abos-dropdown-menu:not([hidden])")
            expect(menu).to_be_visible()
            expect(trigger).to_have_attribute("aria-expanded", "true")
            expect(menu.locator('[role="listbox"]')).to_be_visible()
            expect(menu.locator(".abos-dropdown-check")).to_have_count(0)
            expect(menu.locator(".abos-dropdown-head")).to_be_hidden()
            open_trigger = styles(palette.locator(".abos-dropdown-chevron"))
            self.assertNotEqual(open_trigger["transform"], "none")
            menu_style = styles(menu)
            self.assertEqual(menu_style["radius"], "16px")
            self.assertEqual(menu_style["background"], "rgb(250, 249, 245)")
            self.assertEqual(menu_style["borderTopWidth"], "1px")
            self.assertEqual(menu_style["borderTopColor"], "rgb(227, 223, 213)")
            highlighted = menu.locator(".abos-dropdown-option.is-highlight")
            expect(highlighted).to_have_css("background-color", "rgb(229, 238, 220)")
            active = trigger.get_attribute("aria-activedescendant")
            self.assertTrue(active)
            expect(highlighted).to_have_id(active)
            expect(highlighted).to_have_attribute("role", "option")
            account.keyboard.press("ArrowDown")
            next_active = trigger.get_attribute("aria-activedescendant")
            self.assertTrue(next_active)
            self.assertNotEqual(next_active, active)
            expect(menu.locator(".abos-dropdown-option.is-highlight")).to_have_id(next_active)
            account.keyboard.press("Escape")
            expect(menu).to_be_hidden()
            expect(trigger).to_be_focused()
            expect(trigger).to_have_attribute("aria-expanded", "false")
            expect(trigger).not_to_have_attribute("aria-activedescendant")

            account.evaluate("""() => {
                const host = document.createElement("abos-dropdown");
                host.setAttribute("variant", "filter");
                host.setAttribute("data-variant", "filter");
                host.innerHTML = '<select aria-label="Status"><option value="">All</option><option value="open" selected>Open</option></select>';
                document.querySelector("main").append(host);
            }""")
            filters = account.locator("abos-dropdown[data-variant='filter']")
            expect(filters.locator(".abos-dropdown-trigger")).to_contain_text("Open")
            filters.locator(".abos-dropdown-trigger").click()
            filter_menu = account.locator(".abos-dropdown-menu[data-variant='filter']:not([hidden])")
            expect(filter_menu.locator(".abos-dropdown-title")).to_have_text("Status")
            close = filter_menu.locator(".abos-dropdown-close")
            close_style = styles(close)
            self.assertEqual(close_style["borderTopWidth"], "0px")
            self.assertEqual(close_style["background"], "rgba(0, 0, 0, 0)")
            self.assertEqual(close_style["shadow"], "none")
            self.assertEqual(close_style["outline"], "none")
            close.hover()
            close.evaluate("el => el.focus({focusVisible: true})")
            self.assertTrue(close.evaluate("el => el.matches(':focus-visible')"))
            focused_close = styles(close)
            self.assertEqual(focused_close["borderTopWidth"], "0px")
            self.assertEqual(focused_close["background"], "rgba(0, 0, 0, 0)")
            self.assertEqual(focused_close["shadow"], "none")
            self.assertEqual(focused_close["outline"], "none")
            account.mouse.move(2, 2)
            reset = filter_menu.locator(".abos-dropdown-reset")
            reset_style = styles(reset)
            self.assertEqual(reset_style["borderTopWidth"], "0px")
            self.assertEqual(reset_style["background"], "rgba(0, 0, 0, 0)")
            self.assertEqual(reset_style["shadow"], "none")
            chosen = filter_menu.locator('[role="option"][aria-selected="true"]')
            expect(chosen.locator(".abos-dropdown-check")).to_have_count(1)
            expect(chosen).to_have_css("background-color", "rgb(229, 238, 220)")
            reset.click()
            self.assertEqual(filters.locator("select").input_value(), "")
            close.click()
            expect(filter_menu).to_be_hidden()
            expect(filters.locator(".abos-dropdown-trigger")).to_be_focused()

            appearance = account.locator("abos-dropdown:has(#appearance) .abos-dropdown-trigger")
            appearance.focus()
            account.keyboard.press("ArrowDown")
            account.keyboard.press("ArrowDown")
            account.keyboard.press("Enter")
            expect(account.locator("html")).to_have_attribute("data-theme", "dark")
            dark = styles(account.locator("abos-dropdown:has(#appearance) .abos-dropdown-trigger"))
            self.assertEqual(dark["borderTopWidth"], "1px")
            self.assertEqual(dark["radius"], "6px")
            self.assertNotEqual(dark["borderTopColor"], "rgb(46, 94, 26)")
            self.assertNotEqual(dark["background"], "rgb(250, 249, 245)")
            filters.locator(".abos-dropdown-trigger").click()
            dark_menu = styles(account.locator(".abos-dropdown-menu[data-variant='filter']:not([hidden])"))
            self.assertEqual(dark_menu["radius"], "16px")
            self.assertEqual(dark_menu["borderTopWidth"], "1px")
            self.assertNotEqual(dark_menu["background"], "rgb(255, 255, 255)")
            account.keyboard.press("Escape")

            account.goto(f"{self.live_server_url}/organizations/users/{wes.pk}/")
            grants = account.locator("abos-dropdown:has(select[name='role'])")
            expect(grants).to_be_visible()
            expect(account.locator("abos-dropdown:has(select[name='node'])")).to_be_visible()
            def assert_role_groups(menu):
                native = account.locator("#role-select").evaluate("""select => [...select.children]
                    .filter(node => node.tagName === "OPTGROUP")
                    .map(group => ({
                        name: group.label,
                        options: [...group.children]
                            .filter(node => node.tagName === "OPTION")
                            .map(option => (option.label || option.textContent || "").trim()),
                    }))""")
                exposed = menu.locator("[role='listbox']").evaluate("""listbox => [...listbox.querySelectorAll(':scope > [role="group"]')].map(group => {
                    const label = document.getElementById(group.getAttribute("aria-labelledby") || "");
                    const options = [...group.querySelectorAll(':scope > [role="option"]')];
                    return {
                        name: label ? label.textContent.trim() : "",
                        labelRole: label ? label.getAttribute("role") : "",
                        options: options.map(option => option.textContent.trim()),
                        contained: options.every(option => option.parentElement === group),
                    };
                })""")
                self.assertEqual(exposed, [
                    {
                        "name": group["name"],
                        "labelRole": "presentation",
                        "options": group["options"],
                        "contained": True,
                    }
                    for group in native
                ])
                self.assertEqual(menu.locator("[role='listbox'] > [role='option']").count(), 0)
                for group in native:
                    named = menu.locator("[role='listbox']").get_by_role("group", name=group["name"], exact=True)
                    expect(named).to_have_count(1)
                    expect(named.get_by_role("option")).to_have_count(len(group["options"]))
                return [group["name"] for group in native]

            grants.locator(".abos-dropdown-trigger").click()
            role_menu = account.locator(".abos-dropdown-menu:not([hidden])")
            expect(role_menu.locator(".abos-dropdown-group").first).to_be_visible()
            expect(role_menu.locator(".abos-dropdown-check")).to_have_count(0)
            self.assertEqual(assert_role_groups(role_menu), [
                "Roles",
                "Rights override (adds to the role, at this place)",
            ])
            account.keyboard.press("Escape")
            before = account.locator("#role-select").inner_html()
            node = account.locator("abos-dropdown:has(select[name='node'])")
            node.locator(".abos-dropdown-trigger").click()
            picked = node.locator("select").evaluate("el => el.selectedIndex ? 0 : 1")
            account.locator(".abos-dropdown-menu:not([hidden]) [role='option']").nth(picked).click()
            account.wait_for_function(
                """previous => document.querySelector('#role-select').innerHTML !== previous""",
                arg=before,
            )
            grants.locator(".abos-dropdown-trigger").click()
            swapped = account.locator(".abos-dropdown-menu:not([hidden])")
            self.assertEqual(assert_role_groups(swapped), [
                "Roles",
                "Rights override (adds to the role, at this place)",
            ])
            account.keyboard.press("Escape")

            account.goto(f"{self.live_server_url}/organizations/sites/")
            zone = account.locator("form[action$='/organizations/sites/create/'] abos-dropdown:has(select[name='timezone'])")
            expect(zone).to_be_visible()
            expect(account.locator("abos-dropdown:has(select[name='company'])")).to_be_visible()
            zone.locator(".abos-dropdown-trigger").click()
            account.keyboard.type("ame")
            account.keyboard.press("Enter")
            self.assertTrue(account.locator("select[name='timezone']").input_value().startswith("America"))

            # Fresh control: the prefix session above must not leak into the repeat cycle.
            account.goto(f"{self.live_server_url}/organizations/sites/")
            zone = account.locator("form[action$='/organizations/sites/create/'] abos-dropdown:has(select[name='timezone'])")
            zone_select = account.locator("form[action$='/organizations/sites/create/'] select[name='timezone']")
            zone_trigger = zone.locator(".abos-dropdown-trigger")
            expect(zone_trigger).to_be_visible()
            self.assertEqual(zone_select.input_value(), "UTC")
            zone_trigger.focus()
            account.keyboard.press("a")
            self.assertEqual(zone_select.input_value(), "Africa/Abidjan")
            expect(zone.locator(".abos-dropdown-menu")).to_be_hidden()
            account.keyboard.press("a")
            self.assertEqual(zone_select.input_value(), "Africa/Accra")
            expect(zone.locator(".abos-dropdown-menu")).to_be_hidden()
            zone_select.evaluate("el => { el.value = 'UTC'; }")
            expect(zone_trigger).to_contain_text("UTC")
            zone_trigger.focus()
            account.keyboard.press("ArrowDown")
            open_zone = account.locator(".abos-dropdown-menu:not([hidden])")
            expect(open_zone).to_be_visible()
            account.keyboard.press("a")
            account.keyboard.press("a")
            self.assertEqual(zone_select.input_value(), "UTC")
            expect(open_zone.locator(".abos-dropdown-option.is-highlight")).to_contain_text("Africa/Accra")
            account.keyboard.press("Enter")
            self.assertEqual(zone_select.input_value(), "Africa/Accra")
            expect(open_zone).to_be_hidden()

            account.goto(f"{self.live_server_url}/monitor/telemetry/devices/")
            account.locator("main .list-create > summary.list-add").click()
            device_type = account.locator("abos-dropdown:has(select[name='device_type'])")
            expect(device_type).to_be_visible()
            expect(device_type.locator("select")).to_have_css("opacity", "0")
            self.assertEqual(errors, [])
            browser.close()

    def test_rotation_cycles_checked_boards_and_keeps_pause_off_the_board(self):
        from urllib.parse import urlparse

        from playwright.sync_api import expect, sync_playwright

        from apps.moab.boards.models import Pin
        from apps.moab.components.validate import manifest_for

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        alpha = Pin.objects.create(
            owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION, title="Alpha", spec_key="alpha", question="Alpha",
        )
        beta = Pin.objects.create(
            owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION, title="Beta", spec_key="beta", question="Beta",
        )
        gamma = Pin.objects.create(
            owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION, title="Gamma", spec_key="gamma", question="Gamma",
        )
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        board = {
            "shape": "board",
            "lang": "\n".join([
                "root = Dashboard([section])",
                'section = Section("Sales", [row])',
                "row = Row([card])",
                'card = Card("Card 0", [table], "full")',
                'table = Table("sales", [name])',
                'name = Column("name", "Name")',
            ]),
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"sales": {
                "fields": [{"name": "name", "type": "text"}],
                "rows": [{"name": "Ada"}],
                "total": 1,
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
        }
        hits = {"alpha": 0, "beta": 0, "gamma": 0}

        def fulfill(route):
            if route.request.method != "GET":
                return route.fallback()
            path = urlparse(route.request.url).path.rstrip("/")
            if path.endswith(f"/{beta.pk}"):
                hits["beta"] += 1
                if hits["beta"] == 1:
                    return route.fulfill(status=500, json={"error": "down"})
            elif path.endswith(f"/{gamma.pk}"):
                hits["gamma"] += 1
            else:
                hits["alpha"] += 1
            return route.fulfill(json=board)

        PLAY_PATH = "M8 5v14l11-7z"
        PAUSE_PATH = "M6 5h4v14H6zm8 0h4v14h-4z"

        def assert_same_box(actual, expected, label):
            self.assertIsNotNone(actual, label)
            for key in ("x", "y", "width", "height"):
                self.assertAlmostEqual(actual[key], expected[key], delta=0.5, msg=f"{label}:{key}")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.route("**/pinned-views/pins/**", fulfill)
            page.route("**/ask/query", lambda route: route.fulfill(json=board))
            page.goto(f"{self.live_server_url}/monitor/analytics/")
            expect(page.locator("#rotation-player")).to_be_hidden()

            page.locator("#open-scope").click()
            scope = page.locator("#scope-card")
            pins = scope.locator("#scope-pins")
            if pins.get_attribute("open") is None:
                pins.locator("summary").click()
            scope.get_by_role("checkbox", name="Include Alpha in the rotation").check()
            scope.get_by_role("checkbox", name="Include Beta in the rotation").check()
            expect(scope).to_be_visible()
            expect(page.locator("#pinned-result")).to_be_hidden()
            scope.locator("#rotation-seconds").fill("2")
            scope.locator("#rotation-seconds").blur()
            scope.get_by_role("button", name="Back to Analytics").click()

            toggle = page.locator("#rotation-toggle")
            expect(toggle).to_be_visible()
            expect(toggle).to_have_text("")
            expect(toggle).to_have_attribute("aria-label", "Play")
            expect(toggle.locator("svg")).to_have_count(1)
            expect(toggle.locator("svg path")).to_have_attribute("d", PLAY_PATH)
            expect(toggle).to_have_css("border-top-width", "0px")
            expect(toggle).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            expect(page.locator(".ask-row > #clear-board + #rotation-player > #rotation-toggle")).to_have_count(1)

            clear_box = page.locator("#clear-board").bounding_box()
            chat_box = toggle.bounding_box()
            self.assertEqual(chat_box["width"], chat_box["height"])
            self.assertGreaterEqual(chat_box["x"], clear_box["x"] + clear_box["width"])
            self.assertAlmostEqual(
                chat_box["y"] + chat_box["height"] / 2,
                clear_box["y"] + clear_box["height"] / 2,
                delta=1,
            )

            # Chat view always shows the button while the playlist is non-empty, regardless of chat board.
            page.locator("#question").fill("Sales summary")
            page.locator("#question").press("Enter")
            expect(page.locator("#thread .moab-board")).to_be_visible()
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "chat-with-board")

            # A displayed view NOT in the playlist hides the button, both inline and fullscreen.
            page.locator("#open-scope").click()
            if pins.get_attribute("open") is None:
                pins.locator("summary").click()
            scope.locator("#pinned-views").get_by_role("button", name="Gamma", exact=True).click()
            expect(page.locator("#pinned-result > h2")).to_have_text("Gamma")
            expect(page.locator("#pinned-result .moab-board")).to_be_visible()
            expect(page.locator("#rotation-player")).to_be_hidden()
            page.locator("#pinned-result").get_by_role("button", name="Present full screen").click()
            expect(page.locator("body")).to_have_class(re.compile(r"board-kiosk"))
            expect(page.locator("#rotation-player")).to_be_hidden()
            expect(page.locator("#dock")).to_be_hidden()
            page.locator("#pinned-result .board-close").click()
            expect(page.locator("#rotation-player")).to_be_hidden()

            # Returning to the chat view restores the button at the exact same x/y.
            page.locator("#clear-board").click()
            expect(page.locator("#pinned-result")).to_be_hidden()
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "chat-after-clear")

            # A displayed view IN the playlist shows the button inline AND in fullscreen at the exact same x/y.
            page.locator("#open-scope").click()
            if pins.get_attribute("open") is None:
                pins.locator("summary").click()
            scope.locator("#pinned-views").get_by_role("button", name="Alpha", exact=True).click()
            title = page.locator("#pinned-result > h2")
            expect(title).to_have_text("Alpha")
            expect(page.locator("#pinned-result .moab-board")).to_be_visible()
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "inline-playlist-view")

            def present_member():
                page.locator("#pinned-result").get_by_role("button", name="Present full screen").click()

            def assert_native_member_fullscreen(label):
                page.wait_for_function("""() => {
                    const full = document.fullscreenElement;
                    const dock = document.getElementById("dock");
                    const control = document.getElementById("rotation-toggle");
                    const stage = document.querySelector("#pinned-result .board-stage.board-stage-present");
                    const board = stage && stage.querySelector(".moab-board");
                    if (!full || !full.classList.contains("app-frame") || !dock || !control || !board) return false;
                    if (!full.contains(dock) || !full.contains(control) || !full.contains(stage)) return false;
                    const boardBox = board.getBoundingClientRect();
                    const dockBox = dock.getBoundingClientRect();
                    const controlBox = control.getBoundingClientRect();
                    return boardBox.width > 0 && boardBox.height > 0
                        && dockBox.top >= boardBox.bottom - 1
                        && controlBox.width > 0 && controlBox.height > 0
                        && controlBox.top >= dockBox.top - 1
                        && controlBox.bottom <= dockBox.bottom + 1
                        && controlBox.right <= dockBox.right + 1
                        && controlBox.left >= dockBox.left - 1;
                }""")
                expect(page.locator("body")).to_have_class(re.compile(r"board-kiosk"))
                expect(page.locator("body")).to_have_class(re.compile(r"board-player"))
                expect(toggle).to_be_visible()
                assert_same_box(toggle.bounding_box(), chat_box, label)
                clear = page.locator("#clear-board")
                clear_now = clear.bounding_box()
                glyph = toggle.bounding_box()
                self.assertGreaterEqual(glyph["x"], clear_now["x"] + clear_now["width"] - 1)
                self.assertAlmostEqual(
                    glyph["y"] + glyph["height"] / 2,
                    clear_now["y"] + clear_now["height"] / 2,
                    delta=1,
                )

            def assert_left_fullscreen():
                page.wait_for_function(
                    "() => !document.fullscreenElement && !document.querySelector('.board-stage-present')"
                )
                expect(page.locator("body")).not_to_have_class(re.compile(r"board-player"))

            present_member()
            assert_native_member_fullscreen("fullscreen-playlist-view")
            expect(toggle).to_have_attribute("aria-label", "Play")
            expect(toggle.locator("svg path")).to_have_attribute("d", PLAY_PATH)
            # Escape is the browser's fullscreen exit. The glyph returns to the inline view.
            page.keyboard.press("Escape")
            assert_left_fullscreen()
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "after-fullscreen-escape")

            present_member()
            assert_native_member_fullscreen("fullscreen-playlist-again")
            toggle.click()
            expect(toggle).to_have_attribute("aria-label", "Pause")
            expect(toggle.locator("svg path")).to_have_attribute("d", PAUSE_PATH)
            assert_same_box(toggle.bounding_box(), chat_box, "fullscreen-play-started")
            self.assertIsNotNone(page.evaluate("() => document.fullscreenElement"))
            page.locator("#pinned-result .board-close").click()
            assert_left_fullscreen()
            expect(toggle).to_have_attribute("aria-label", "Play")

            # The same present keeps the glyph when the browser has no fullscreen API.
            page.evaluate("""() => {
                const shell = document.querySelector(".app-frame");
                shell.__requestFullscreen = shell.requestFullscreen;
                shell.requestFullscreen = undefined;
            }""")
            present_member()
            expect(page.locator("body")).to_have_class(re.compile(r"board-kiosk"))
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "css-fallback-playlist-view")
            self.assertIsNone(page.evaluate("() => document.fullscreenElement"))
            placed = page.evaluate("""() => {
                const board = document.querySelector("#pinned-result .moab-board").getBoundingClientRect();
                const dock = document.getElementById("dock").getBoundingClientRect();
                return dock.top >= board.bottom - 1;
            }""")
            self.assertTrue(placed)
            page.locator("#pinned-result .board-close").click()
            assert_left_fullscreen()
            page.evaluate("""() => {
                const shell = document.querySelector(".app-frame");
                if (shell.__requestFullscreen) shell.requestFullscreen = shell.__requestFullscreen;
            }""")
            page.locator("#clear-board").click()
            hits["alpha"] = 0
            hits["beta"] = 0

            # Start rotation from chat mode: glyph swaps to Pause bars and x/y stays unchanged.
            page.get_by_role("button", name="Play", exact=True).click()
            expect(title).to_have_text("Alpha")
            expect(page.locator("#pinned-result .moab-board")).to_be_visible()
            expect(page.get_by_role("button", name="Pause", exact=True)).to_be_visible()
            expect(toggle).to_have_text("")
            expect(toggle.locator("svg path")).to_have_attribute("d", PAUSE_PATH)
            assert_same_box(toggle.bounding_box(), chat_box, "rotation-playing")
            # A failed Beta leaves Alpha mounted. The next pass is the one that replaces it.
            # Board sections add their own h2s inside the canvas; the pin title is the direct child.
            page.wait_for_function("""() => {
                const heading = document.querySelector("#pinned-result > h2");
                return heading && heading.textContent === "Beta" && document.querySelector("#pinned-result .moab-board");
            }""", timeout=15000)
            self.assertGreaterEqual(hits["beta"], 2)
            self.assertGreaterEqual(hits["alpha"], 2)
            page.get_by_role("button", name="Pause", exact=True).click()
            expect(toggle).to_have_attribute("aria-label", "Play")
            expect(toggle.locator("svg path")).to_have_attribute("d", PLAY_PATH)
            assert_same_box(toggle.bounding_box(), chat_box, "rotation-paused")
            page.wait_for_timeout(2500)
            expect(title).to_have_text("Beta")
            placed = page.evaluate("""() => {
                const board = document.querySelector(".moab-board").getBoundingClientRect();
                const control = document.getElementById("rotation-toggle").getBoundingClientRect();
                const dock = document.getElementById("dock").getBoundingClientRect();
                const overlap = !(control.right <= board.left || control.left >= board.right
                    || control.bottom <= board.top || control.top >= board.bottom);
                const probe = document.elementFromPoint(board.left + board.width / 2, board.top + board.height / 2);
                return {
                    overlap,
                    dockBelow: dock.top >= board.bottom - 1,
                    controlInDock: control.top >= dock.top - 1 && control.bottom <= dock.bottom + 1,
                    probeMissesDock: !probe || !probe.closest("#dock, #rotation-toggle"),
                    rotate: document.querySelector(".board-rotate")?.textContent || "",
                };
            }""")
            self.assertFalse(placed["overlap"])
            self.assertTrue(placed["dockBelow"])
            self.assertTrue(placed["controlInDock"])
            self.assertTrue(placed["probeMissesDock"])
            self.assertIn("Rotate pages", placed["rotate"])
            self.assertEqual(page.locator(".moab-board #rotation-toggle").count(), 0)

            page.get_by_role("button", name="Play", exact=True).click()
            expect(toggle.locator("svg path")).to_have_attribute("d", PAUSE_PATH)
            expect(title).to_have_text("Alpha", timeout=10000)
            # Escape leaves fullscreen presentation back to the displayed playlist view, keeping the glyph in place.
            page.keyboard.press("Escape")
            expect(page.locator("body")).not_to_have_class(re.compile(r"board-rotation"))
            expect(page.get_by_role("button", name="Play", exact=True)).to_be_visible()
            expect(toggle.locator("svg path")).to_have_attribute("d", PLAY_PATH)
            assert_same_box(toggle.bounding_box(), chat_box, "after-escape")

            # Unchecking the displayed view hides the control while viewing it, even with Beta still checked.
            page.locator("#open-scope").click()
            if pins.get_attribute("open") is None:
                pins.locator("summary").click()
            scope.get_by_role("checkbox", name="Include Alpha in the rotation").uncheck()
            expect(page.locator("#rotation-player")).to_be_hidden()
            scope.get_by_role("button", name="Back to Analytics").click()
            page.locator("#clear-board").click()
            expect(toggle).to_be_visible()
            assert_same_box(toggle.bounding_box(), chat_box, "chat-with-beta-only")
            page.locator("#open-scope").click()
            if pins.get_attribute("open") is None:
                pins.locator("summary").click()
            scope.get_by_role("checkbox", name="Include Beta in the rotation").uncheck()
            expect(page.locator("#rotation-player")).to_be_hidden()
            expect(page.locator("body")).not_to_have_class(re.compile(r"board-rotation"))
            browser.close()

    def test_rotation_pause_during_load_keeps_the_presented_board(self):
        # Pause while the next pin's response is still out. The board on screen stays presented,
        # the late response must not replace it, and Play resumes at that pending board.
        from urllib.parse import urlparse

        from playwright.sync_api import expect, sync_playwright

        from apps.moab.boards.models import Pin
        from apps.moab.components.validate import manifest_for

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, verbosity=0)
        alpha = Pin.objects.create(
            owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION, title="Alpha", spec_key="alpha", question="Alpha",
        )
        beta = Pin.objects.create(
            owner_sub=str(world.olive.pk), kind=Pin.INTEGRATION, title="Beta", spec_key="beta", question="Beta",
        )
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        board = {
            "shape": "board",
            "lang": "\n".join([
                "root = Dashboard([section])",
                'section = Section("Sales", [row])',
                "row = Row([card])",
                'card = Card("Card 0", [table], "full")',
                'table = Table("sales", [name])',
                'name = Column("name", "Name")',
            ]),
            "manifest": manifest_for(None, surface="integration"),
            "datasets": {"sales": {
                "fields": [{"name": "name", "type": "text"}],
                "rows": [{"name": "Ada"}],
                "total": 1,
                "source": {"mode": "live", "state": "ok", "outcome": "matched"},
            }},
        }
        held = []
        order = []

        def fulfill(route):
            if route.request.method != "GET":
                return route.fallback()
            path = urlparse(route.request.url).path.rstrip("/")
            if path.endswith(f"/{beta.pk}"):
                order.append("beta")
                held.append(route)
                return
            if path.endswith(f"/{alpha.pk}"):
                order.append("alpha")
            return route.fulfill(json=board)

        def presented():
            return page.evaluate("""() => {
                const heading = document.querySelector("#pinned-result > h2");
                const view = document.querySelector("#pinned-result .board-view");
                return {
                    title: heading ? heading.textContent : "",
                    board: Boolean(document.querySelector("#pinned-result .moab-board")),
                    presented: Boolean(document.querySelector("#pinned-result .board-stage.board-stage-present")),
                    rotating: document.body.classList.contains("board-rotation"),
                    opening: Boolean(view && view.textContent.includes("Opening")),
                };
            }""")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
                page.route("**/pinned-views/pins/**", fulfill)
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                page.locator("#open-scope").click()
                scope = page.locator("#scope-card")
                pins = scope.locator("#scope-pins")
                if pins.get_attribute("open") is None:
                    pins.locator("summary").click()
                scope.get_by_role("checkbox", name="Include Alpha in the rotation").check()
                scope.get_by_role("checkbox", name="Include Beta in the rotation").check()
                scope.locator("#rotation-seconds").fill("1")
                scope.locator("#rotation-seconds").blur()
                scope.get_by_role("button", name="Back to Analytics").click()

                page.get_by_role("button", name="Play", exact=True).click()
                expect(page.locator("#pinned-result > h2")).to_have_text("Alpha")
                expect(page.locator("#pinned-result .moab-board")).to_be_visible()
                waited = 0
                while len(held) < 1 and waited < 5000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(len(held), 1)
                # The request is out and Alpha is still the presented board.
                staying = presented()
                self.assertEqual(staying["title"], "Alpha")
                self.assertTrue(staying["board"])
                self.assertTrue(staying["presented"])
                self.assertTrue(staying["rotating"])
                self.assertFalse(staying["opening"])

                page.get_by_role("button", name="Pause", exact=True).click()
                expect(page.get_by_role("button", name="Play", exact=True)).to_be_visible()
                held[0].fulfill(json=board)
                page.wait_for_timeout(1000)
                stayed = presented()
                self.assertEqual(stayed["title"], "Alpha")
                self.assertTrue(stayed["board"])
                self.assertTrue(stayed["presented"])
                self.assertTrue(stayed["rotating"])
                self.assertFalse(stayed["opening"])
                expect(page.get_by_role("button", name="Play", exact=True)).to_be_visible()
                self.assertEqual(order, ["alpha", "beta"])

                # The cancelled Beta request did not consume its turn. Play asks for Beta next.
                page.get_by_role("button", name="Play", exact=True).click()
                waited = 0
                while len(held) < 2 and waited < 8000:
                    page.wait_for_timeout(50)
                    waited += 50
                self.assertEqual(order, ["alpha", "beta", "beta"])
                pending = presented()
                self.assertEqual(pending["title"], "Alpha")
                self.assertTrue(pending["presented"])
                held[1].fulfill(json=board)
                expect(page.locator("#pinned-result > h2")).to_have_text("Beta")
                resumed = presented()
                self.assertEqual(resumed["title"], "Beta")
                self.assertTrue(resumed["board"])
                self.assertTrue(resumed["presented"])
                self.assertTrue(resumed["rotating"])
                self.assertFalse(resumed["opening"])
            finally:
                browser.close()


class DismissGlyphContractTests(SimpleTestCase):
    def test_view_marks_stay_bare_and_documents_use_the_shared_delete(self):
        from pathlib import Path

        from django.conf import settings

        css = Path(settings.BASE_DIR, "apps/moab/static/shell/shell.css").read_text()
        form = Path(settings.BASE_DIR, "apps/intake/static/intake/form.css").read_text()
        shared = Path(settings.BASE_DIR, "apps/core/static/core/shell.css").read_text()
        self.assertNotIn(".doc-x", css)
        self.assertNotIn(".doc-x", form)
        self.assertNotIn("button.intake-delete", form)
        self.assertIn(":is(.abos-delete, .abos-remove).view-x", css)
        view_hit = css.split(":is(.abos-delete, .abos-remove).view-x {", 1)[1].split("}", 1)[0]
        self.assertIn("width: 16px", view_hit)
        self.assertIn("height: 16px", view_hit)
        self.assertIn("min-width: 16px", view_hit)
        self.assertIn("min-height: 16px", view_hit)
        block = css.split(".view-x:is(:hover, :focus-visible, :active) {", 1)[1].split("}", 1)[0]
        self.assertIn("border:0", block)
        self.assertIn("outline:none", block)
        self.assertIn("box-shadow:none", block)
        self.assertIn("background:transparent", block)
        control = shared.split(".abos-delete {", 1)[1].split("}", 1)[0]
        hover = shared.split(".abos-delete:is(:hover, :focus-visible, :active),", 1)[1].split("}", 1)[0]
        self.assertIn("color: var(--muted)", control)
        self.assertIn("background: var(--bubble)", hover)
        self.assertIn(".abos-remove:is(:hover, :focus-visible, :active),", hover)
        self.assertNotIn("--danger", control)
        self.assertNotIn("--danger", hover)
        self.assertIn(".view-x svg { width: 10px; height: 10px; }", css)
        self.assertIn(".abos-delete svg { width: 16px; height: 16px; }", shared)
        self.assertIn(".abos-remove svg { width: 16px; height: 16px; }", shared)
        self.assertIn(".abos-delete.abos-delete-small svg { width: 12px; height: 12px; }", shared)
        self.assertIn(".abos-action-small svg { width: 12px; height: 12px; }", shared)
        self.assertIn(":is(.abos-delete, .abos-remove):focus-visible { outline: 2px solid currentColor; outline-offset: 2px; }", shared)
        self.assertIn("width: 44px;\n  height: 44px;", css)
        self.assertIn(".intake-page .company-logo-preview .abos-delete", form)
        self.assertIn(".intake-documents .abos-delete", form)
        self.assertIn(".intake-admin-list .intake-delete-cell .abos-delete", form)
        self.assertIn("width: 44px;", form)

    def test_shared_action_glyphs_are_neutral_and_have_two_sizes(self):
        from pathlib import Path

        from django.conf import settings

        shared = Path(settings.BASE_DIR, "apps/core/static/core/shell.css").read_text()
        states = shared.split(".abos-delete:is(:hover, :focus-visible, :active),", 1)[1].split("}", 1)[0]
        self.assertIn(".abos-remove:is(:hover, :focus-visible, :active),", states)
        self.assertIn("color: var(--muted)", states)
        self.assertIn("background: var(--bubble)", states)
        self.assertNotIn("--danger", states)
        self.assertIn("svg { width: 16px; height: 16px; }", shared)
        self.assertIn(".abos-action-small svg { width: 12px; height: 12px; }", shared)

    def test_document_tiles_keep_the_shared_hit_area(self):
        from pathlib import Path

        from django.conf import settings

        for path, selector in (
            ("apps/moab/static/shell/shell.css", ".doc-grid:not(.document-list) .src.doc > .abos-delete"),
            ("apps/intake/static/intake/form.css", ".intake-documents .abos-delete"),
        ):
            css = Path(settings.BASE_DIR, path).read_text()
            hit = css.split(selector, 1)[1].split("}", 1)[0]
            self.assertIn("width: 44px", hit)
            self.assertIn("height: 44px", hit)
            self.assertNotIn(".doc-x svg", css)
