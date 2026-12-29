"""Rendered cards and the summary on Integration Health."""
import os
import re
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse

from apps.commondata.capture_health import note_staged_read, refresh_capture_stats
from apps.commondata.services import system_beat_seconds
from apps.commondata.collector.pollers import github
from apps.commondata.collector.stage import Record, stage_records
from apps.commondata.collector.vault import KEY_ENV
from apps.core.services import utcnow
from config.testkit import PASSWORD, RealCommitTestCase, World

SONNET = "anthropic/claude-sonnet-4.6"
MUSE = "meta/muse-wonder"


def _store_tuned_model(*rows, enabled=()):
    """Paint the model stored on the integration record.

    A fresh seed leaves tuned_model and model_override empty, so every card
    would resolve the same global default.
    """
    enabled = set(enabled)
    with connection.cursor() as cursor:
        for key, model in rows:
            cursor.execute(
                """
                UPDATE collector_integration
                SET tuned_model = %s, tune_state = 'tuned', model_override = NULL,
                    enabled = CASE WHEN %s THEN true ELSE enabled END
                WHERE integration_key = %s
                """,
                [model, key in enabled, key],
            )


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render these surfaces")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class CaptureHealthBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_health_sidebar_and_history_restore_in_the_same_document(self):
        from unittest.mock import patch

        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('github', 'websites')")
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        health = self.live_server_url + reverse("console:integration_health")
        refresh = self.live_server_url + reverse("console:integration_health_refresh")

        with patch("apps.console.views.system_beat_seconds", return_value=1), sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(self.live_server_url)
            page.evaluate("window.pilotDocument = true")
            sidebar = page.get_by_role("navigation", name="Primary")
            sidebar.get_by_text("Health & Events").click()
            health_link = sidebar.get_by_role("link", name="Integration health")
            home = sidebar.get_by_role("link", name="Home")
            filter_control = page.locator("#health-integration-filter")
            requests = []
            page.on("request", lambda request: requests.append(request.url))
            health_link.click()
            expect(filter_control).to_be_visible()
            self.assertEqual(requests.count(health), 1)
            filter_control.select_option("github")
            expect(page.locator("#websites")).to_be_hidden()

            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            requests.clear()
            page.wait_for_timeout(2200)
            self.assertNotIn(refresh, requests)

            blocked = []
            page.route(refresh, lambda route: blocked.append(route))
            paint_start = page.evaluate("performance.now()")
            health_link.click()
            expect(filter_control).to_have_value("github")
            expect(page.locator("#websites")).to_be_hidden()
            paint_ms, html_bytes = page.evaluate("""start => [
                performance.now() - start,
                new TextEncoder().encode(document.querySelector('[data-shell-section]').outerHTML).length
            ]""", paint_start)
            print(f"Health held paint observed within {paint_ms:.0f} ms ({html_bytes:,} UTF-8 bytes)")
            self.assertTrue(page.evaluate("window.pilotDocument"))
            expect(page).to_have_url(health)
            self.assertNotIn(health, requests)
            with page.expect_response(refresh):
                # Pump Playwright events while holding the response until after the DOM assertions.
                page.wait_for_function(
                    "() => document.querySelector('#health-refresh').classList.contains('htmx-request')"
                )
                blocked[0].continue_()
            self.assertEqual(requests.count(refresh), 1)
            page.unroute(refresh)
            expect(filter_control).to_have_value("github")
            page.evaluate("""() => {
                Object.defineProperty(document, "hasFocus", {configurable: true, value: () => false});
                window.dispatchEvent(new Event("blur"));
            }""")
            requests.clear()
            page.wait_for_timeout(2200)
            self.assertNotIn(refresh, requests)
            page.evaluate("""() => {
                delete document.hasFocus;
                window.dispatchEvent(new Event("focus"));
            }""")

            filter_control.select_option("websites")
            page.go_back()
            expect(page).to_have_url(self.live_server_url + "/")
            page.go_back()
            expect(filter_control).to_have_value("github")
            page.go_forward()
            expect(page).to_have_url(self.live_server_url + "/")
            page.go_forward()
            expect(filter_control).to_have_value("websites")

            query_url = health + "?test=other-route"
            health_link.evaluate("(link, url) => link.href = url", query_url)
            with page.expect_request(query_url):
                health_link.click()
            expect(page).to_have_url(query_url)
            expect(filter_control).to_have_value("")
            health_link.evaluate("(link, url) => link.href = url", health)

            slow_url = health + "?test=slow"
            page.evaluate("""() => {
                const ajax = window.htmx.ajax;
                window.htmx.ajax = (method, url, options) => ajax(method, url, url.endsWith("?test=slow")
                    ? {...options, handler: (...args) => { window.releaseSlow = () => options.handler(...args); }}
                    : options);
            }""")
            health_link.evaluate("(link, url) => link.href = url", slow_url)
            health_link.click()
            page.wait_for_function("() => typeof window.releaseSlow === 'function'")
            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            page.evaluate("window.releaseSlow()")
            expect(page).to_have_url(self.live_server_url + "/")
            health_link.evaluate("(link, url) => link.href = url", health)
            health_link.click()
            expect(page).to_have_url(health)
            expect(filter_control).to_have_value("websites")

            page.reload()
            expect(filter_control).to_have_value("")
            self.assertIsNone(page.evaluate("window.pilotDocument"))

            filter_control.select_option("github")
            home.click()
            expect(page).to_have_url(self.live_server_url + "/")
            page.context.clear_cookies(name=settings.SESSION_COOKIE_NAME)
            health_link.click()
            login = page.locator("form.login")
            expect(login).to_be_visible()
            login.get_by_label("Email").fill(world.olive.email)
            login.get_by_label("Password").fill(PASSWORD)
            login.get_by_role("button", name="Sign in").click()
            expect(page).to_have_url(health)
            expect(filter_control).to_have_value("")
            browser.close()

    def test_health_figures_and_badges_in_light_and_dark(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('quickbooks', 'godaddy')")
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('quickbooks', %s, %s, 'settled')
            """, [now, now])
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures, last_error_class)
                VALUES ('godaddy', 797, 'HTTP_429')
            """)
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
            integration = {"key": "github", "org_node_id": world.north.pk, "rbac_domain": "operations",
                           "target_scope": {"account": ["junglestem"]}, "public": False}
            stage_records(cursor, integration, [
                Record(dataset, "one", {"ok": True}, scope={"account": "junglestem"})
                for dataset in github.DATASETS
            ], now)
            cursor.execute("""
                INSERT INTO collector_state (integration_key, last_success_at)
                VALUES ('github', %s)
            """, [now])
        refresh_capture_stats(connection, now)
        note_staged_read("github", 12)
        with connection.cursor() as cursor:
            cursor.execute("""
                UPDATE collector_capture_stat
                SET records = 1, history_rows = 10, changes = 1
                WHERE integration_key = 'github'
            """)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            account = browser.new_page()
            errors = []
            account.on("pageerror", lambda error: errors.append(str(error)))
            account.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])

            def ink(selector):
                return account.locator(selector).evaluate("""el => {
                    const style = getComputedStyle(el);
                    const card = getComputedStyle(el.closest(".capture-card") || el);
                    return {
                        color: style.color,
                        card: card.backgroundColor,
                        theme: document.documentElement.dataset.theme,
                    };
                }""")

            def theme(choice):
                account.evaluate("(choice) => window.AgoraTheme.set(choice)", choice)

            def badge_paint(selector):
                return account.locator(selector).evaluate("""el => {
                    const root = el.closest(".app-signed-in");
                    const read = (token) => {
                        const probe = document.createElement("span");
                        probe.style.color = token;
                        root.appendChild(probe);
                        const color = getComputedStyle(probe).color;
                        probe.remove();
                        return color;
                    };
                    const value = getComputedStyle(el.querySelector(".lv-badge-value"));
                    const label = getComputedStyle(el.querySelector(".lv-badge-label"));
                    const badge = getComputedStyle(el);
                    return {
                        tag: el.tagName,
                        inForm: Boolean(el.closest("form")),
                        cursor: badge.cursor,
                        radius: badge.borderRadius,
                        valueColor: value.color,
                        valueBg: value.backgroundColor,
                        labelBg: label.backgroundColor,
                        ok: read("var(--ok)"),
                        success: read("var(--success-surface)"),
                        danger: read("var(--danger)"),
                        dangerSurface: read("var(--danger-surface)"),
                        info: read("var(--info-text)"),
                        infoSurface: read("var(--info-surface)"),
                    };
                }""")

            account.goto(f"{self.live_server_url}/health/integration-health/")
            theme("light")
            expect(account.locator("h1")).to_have_text("Integration health")
            expect(account.locator("#capture-dittos-github")).to_have_text("Not measured")
            expect(account.locator("#capture-volatile-github")).to_have_text("Not measured")
            expect(account.locator("#capture-captures-github")).to_have_text("0")
            expect(account.locator("#capture-latency-github")).to_have_text("12 ms")
            expect(account.locator('#github [aria-label="API | Connected"]')).to_be_visible()
            expect(account.locator('#github [aria-label="Compression | 1:1"]')).to_be_visible()
            expect(account.locator("#github dt", has_text="History per record")).to_have_count(0)
            expect(account.locator('#godaddy [aria-label="API | Broken"]')).to_be_visible()
            expect(account.locator("#capture-staging-quickbooks")).to_have_text("Settled, staging nothing")
            expect(account.locator("#capture-failures-godaddy")).to_have_text("797 · HTTP_429")
            expect(account.locator("#capture-success-godaddy")).to_have_text("None")
            self.assertIn("capture-warn", account.locator("#capture-staging-quickbooks").get_attribute("class"))
            connected = badge_paint('#github [aria-label="API | Connected"]')
            self.assertEqual(connected["tag"], "SPAN")
            self.assertFalse(connected["inForm"])
            self.assertEqual(connected["cursor"], "default")
            self.assertEqual(connected["radius"], "999px")
            self.assertEqual(connected["valueColor"], connected["ok"])
            self.assertEqual(connected["valueBg"], connected["success"])
            self.assertNotEqual(connected["labelBg"], connected["valueBg"])
            broken = badge_paint('#godaddy [aria-label="API | Broken"]')
            self.assertEqual(broken["valueColor"], broken["danger"])
            self.assertEqual(broken["valueBg"], broken["dangerSurface"])
            self.assertNotEqual(broken["valueBg"], connected["valueBg"])
            ratio = badge_paint('#github [aria-label="Compression | 1:1"]')
            self.assertEqual(ratio["valueColor"], ratio["info"])
            self.assertEqual(ratio["valueBg"], ratio["infoSurface"])
            light = ink("h1")
            self.assertEqual(light["theme"], "light")
            self.assertNotEqual(light["color"], light["card"])

            theme("dark")
            dark = ink("h1")
            self.assertEqual(dark["theme"], "dark")
            self.assertNotEqual(dark["color"], dark["card"])
            self.assertNotEqual(dark["color"], light["color"])
            expect(account.locator("#capture-dittos-github")).to_have_text("Not measured")
            dark_broken = badge_paint('#godaddy [aria-label="API | Broken"]')
            self.assertEqual(dark_broken["valueColor"], dark_broken["danger"])
            self.assertEqual(dark_broken["valueBg"], dark_broken["dangerSurface"])
            self.assertNotEqual(dark_broken["valueColor"], broken["valueColor"])
            dark_ratio = badge_paint('#github [aria-label="Compression | 1:1"]')
            self.assertEqual(dark_ratio["valueColor"], dark_ratio["info"])
            self.assertEqual(dark_ratio["valueBg"], dark_ratio["infoSurface"])
            self.assertNotEqual(dark_ratio["valueBg"], ratio["valueBg"])

            expect(account.locator("h1")).to_have_text("Integration health")
            expect(account.locator("#capture-totals h2")).to_have_text("Enabled integrations")
            expect(account.locator(".capture-card").first).to_have_id("capture-totals")
            expect(account.locator("#capture-totals .lv-badge")).to_have_count(0)
            expect(account.locator("#capture-totals dt", has_text="Compression")).to_have_count(1)
            expect(account.locator('a[title="Collector state"]')).to_have_count(0)
            expect(account.locator("#capture-total-dittos")).to_have_text("Not measured")
            expect(account.locator("#capture-total-volatile")).to_have_text("Not measured")
            expect(account.locator("#capture-total-captures")).to_have_text("1")
            expect(account.locator("#capture-total-latency")).to_contain_text("12 ms")
            expect(account.locator("#capture-total-staging")).to_have_text("1")
            expect(account.locator("#capture-total-failures")).to_have_text("797 · HTTP_429")
            dark_state = ink("#capture-totals h2")
            self.assertEqual(dark_state["theme"], "dark")
            self.assertNotEqual(dark_state["color"], dark_state["card"])
            theme("light")
            light_state = ink("#capture-totals h2")
            self.assertEqual(light_state["theme"], "light")
            self.assertNotEqual(light_state["color"], light_state["card"])
            self.assertNotEqual(light_state["color"], dark_state["color"])
            expect(account.locator("#capture-total-dittos")).to_have_text("Not measured")

            def disable_godaddy():
                try:
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key = 'godaddy'")
                finally:
                    connection.close()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(disable_godaddy).result()
            account.locator("#health-refresh").dispatch_event("abos:refocus")
            expect(account.locator("#godaddy")).to_have_count(0)
            expect(account.locator("#capture-total-failures")).not_to_contain_text("797")

            missing = account.goto(f"{self.live_server_url}/health/collector-state/")
            self.assertEqual(missing.status, 404)
            self.assertEqual(errors, [])
            browser.close()

    def test_scheduler_changes_apply_on_blur_and_drop(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key IN ('websites', 'analytics')")
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1140}, reduced_motion="reduce")
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            field = page.get_by_label("Max threads")
            order = page.locator("[data-run-card]")
            expect(field).to_have_value("16")
            expect(order.first).to_have_id("websites")
            field.fill("2")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                field.blur()
            self.assertEqual(applied.value.status, 200)
            expect(field).to_be_enabled()
            expect(field).to_have_value("2")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                order.nth(1).locator(".collector-run-handle").drag_to(order.first, target_position={"x": 20, "y": 5})
            self.assertEqual(applied.value.status, 200)
            page.reload()
            expect(field).to_have_value("2")
            expect(order.first).to_have_id("analytics")
            expect(order.nth(1)).to_have_id("websites")
            browser.close()

    def test_the_system_beat_applies_when_the_field_changes(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            beat = page.locator("#system-beat-seconds")
            expect(beat).to_have_value("300")
            expect(page.get_by_role("button", name="Save system beat")).to_have_count(0)
            beat.fill("90")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                beat.blur()
            self.assertEqual(applied.value.status, 200)
            expect(beat).to_have_value("90")
            expect(page.locator("#partner-integration-poll")).to_have_attribute("hx-trigger", re.compile("every 90s"))
            page.reload()
            expect(page.locator("#system-beat-seconds")).to_have_value("90")
            browser.close()

    def test_snapshot_daily_checks_and_disables_days_until_released(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        def reset_schedule():
            with connection.cursor() as cursor:
                cursor.execute("""
                    UPDATE collector_snapshot_schedule SET daily = true, anchor_utc = NULL,
                        zone_name = NULL, weekdays = ARRAY[0,1,2,3,4,5,6]::smallint[], next_due = NULL
                """)

        self.addCleanup(reset_schedule)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            daily = page.get_by_role("checkbox", name="Daily", exact=True)
            monday = page.get_by_role("checkbox", name="Monday", exact=True)
            sunday = page.get_by_role("checkbox", name="Sunday", exact=True)
            expect(daily).to_be_checked()
            expect(monday).to_be_disabled()
            with page.expect_response(lambda response: response.request.method == "POST"):
                daily.uncheck()
            expect(monday).to_be_checked()
            expect(monday).to_be_enabled()
            with page.expect_response(lambda response: response.request.method == "POST"):
                monday.uncheck()
            expect(sunday).to_be_checked()
            page.reload()
            expect(monday).not_to_be_checked()
            with page.expect_response(lambda response: response.request.method == "POST"):
                daily.check()
            expect(monday).to_be_checked()
            expect(monday).to_be_disabled()
            browser.close()

    def test_partner_card_layout_across_themes(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        _store_tuned_model(("github", SONNET), enabled={"github"})
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            cards = page.locator("article.capture-card")
            expect(cards).to_have_count(15)
            expect(page.locator("#godaddy .list-heading img")).to_have_attribute(
                "src", "/static/shell/img/integrations/domains.svg",
            )
            expect(page.locator('#github .list-heading [aria-label="API | 300s (auto) | Claude Sonnet 4.6"]')).to_be_visible()
            expect(page.locator("#github").get_by_role("switch", name="Enabled")).to_have_attribute("aria-checked", "true")
            expect(page.locator("#analytics").get_by_role("switch", name="Enabled")).to_have_attribute("aria-checked", "false")
            for choice, scheme in (("system", "light"), ("system", "dark"), ("light", "light"), ("dark", "dark")):
                page.emulate_media(color_scheme=scheme)
                page.evaluate("(choice) => window.AgoraTheme.set(choice)", choice)
                expect(page.locator("html")).to_have_attribute("data-theme", scheme)
                for card in cards.all():
                    with self.subTest(theme=choice, scheme=scheme, card=card.get_attribute("id")):
                        header = card.locator(".list-heading")
                        logo = header.locator("h2 img")
                        expect(logo).to_be_visible()
                        self.assertTrue(logo.evaluate("(img) => img.complete && img.naturalWidth > 0"))
                        heading = header.locator("h2").bounding_box()
                        logo_box = logo.bounding_box()
                        header_box = header.bounding_box()
                        self.assertAlmostEqual(logo_box["y"], heading["y"], delta=1)
                        toggle = card.get_by_role("switch", name="Enabled").bounding_box()
                        label = card.get_by_text("Enabled", exact=True).bounding_box()
                        self.assertLess(heading["x"] + heading["width"], label["x"])
                        self.assertAlmostEqual(label["y"] + label["height"] / 2, heading["y"] + heading["height"] / 2, delta=1)
                        self.assertAlmostEqual(toggle["y"] + toggle["height"] / 2, label["y"] + label["height"] / 2, delta=1)
                        self.assertLessEqual(toggle["x"] - (label["x"] + label["width"]), 10)
                        self.assertGreaterEqual(toggle["x"], label["x"] + label["width"])
                        self.assertAlmostEqual(toggle["x"] + toggle["width"], header_box["x"] + header_box["width"], delta=1)
                        badge = header.locator(".lv-badge")
                        if badge.count():
                            status = badge.bounding_box()
                            self.assertLess(heading["x"] + heading["width"], status["x"])
                            self.assertGreaterEqual(label["x"], status["x"] + status["width"])
                            self.assertLessEqual(label["x"] - (status["x"] + status["width"]), 12)
                            self.assertAlmostEqual(status["y"] + status["height"] / 2, heading["y"] + heading["height"] / 2, delta=1)
                        slack = card.evaluate("""(el) => {
                            const header = el.querySelector(".list-heading");
                            const style = getComputedStyle(el);
                            const pad = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
                            const border = parseFloat(style.borderTopWidth) + parseFloat(style.borderBottomWidth);
                            return el.getBoundingClientRect().height - header.getBoundingClientRect().height - pad - border;
                        }""")
                        self.assertAlmostEqual(slack, 0, delta=1)
            browser.close()

    def test_partner_edit_saves_and_discards_in_the_sidecar(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        _store_tuned_model(("websites", SONNET))
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            url = self.live_server_url + reverse("console:partner_integrations")
            page.goto(url)
            page.evaluate("window.partnerListLoaded = true")
            sidecar = page.locator("dialog.shell-detail")
            back = sidecar.get_by_role("button", name="Back to integrations")
            unifi = page.locator("#unifi_home")
            unifi.get_by_role("link", name="UniFi").click()
            expect(sidecar).to_be_visible()
            expect(sidecar.locator('[name="UNIFI_HOME_API_KEY"]')).to_be_visible()
            expect(sidecar.get_by_role("switch", name="Enabled")).to_be_visible()
            expect(page).to_have_url(url)
            back.click()
            expect(sidecar).to_be_hidden()

            websites = page.locator("#websites")
            toggle = websites.get_by_role("switch", name="Enabled")
            department = sidecar.locator('select[name="department"]')

            def choose_department(name):
                sidecar.locator('abos-dropdown:has(select[name="department"])').get_by_role("combobox").click()
                sidecar.get_by_role("option", name=name, exact=True).click()

            toggle.click()
            expect(sidecar).to_be_visible()
            choose_department("Operations")
            back.click()
            expect(sidecar).to_be_hidden()
            expect(toggle).to_be_focused()

            websites.get_by_role("link").click()
            expect(department).to_have_value("")
            choose_department("Operations")
            sidecar.get_by_role("switch", name="Enabled").click()
            expect(sidecar).to_be_hidden()
            expect(toggle).to_have_attribute("aria-checked", "true")
            expect(page.locator("[data-run-card]").last).to_have_id("websites")
            expect(websites.locator('[aria-label="API | 300s (auto) | Claude Sonnet 4.6"]')).to_be_visible()
            expect(page).to_have_url(url)
            self.assertTrue(page.evaluate("window.partnerListLoaded"))
            toggle.click()
            expect(toggle).to_have_attribute("aria-checked", "false")
            expect(page.locator("hr + div #websites")).to_be_visible()
            expect(sidecar).to_be_hidden()
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("SELECT department_code FROM collector_integration WHERE integration_key = 'websites'")
            self.assertEqual(cursor.fetchone(), ("operations",))

    def test_a_late_mutation_stays_with_the_edit_that_submitted_it(self):
        """Back or a newer card ends the edit. A committed save still refreshes the cards."""
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        os.environ[KEY_ENV] = Fernet.generate_key().decode()
        self.addCleanup(os.environ.pop, KEY_ENV, None)
        self.client.force_login(world.olive)
        # This class allows only localhost. The test client would otherwise call itself testserver.
        saved = self.client.post(reverse("console:partner_integration_detail", args=["github"]), {
            "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-original",
        }, HTTP_HOST="localhost")
        self.assertEqual(saved.status_code, 302, saved.content.decode())
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            url = self.live_server_url + reverse("console:partner_integrations")
            page.goto(url)
            page.evaluate("""() => {
              const orig = window.fetch.bind(window);
              window.__releaseMutations = [];
              window.fetch = (input, init) => {
                const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
                const pending = orig(input, init);
                if (method !== "POST") return pending;
                return pending.then(response => new Promise(resolve => {
                  window.__releaseMutations.push(() => resolve(response));
                }));
              };
            }""")
            sidecar = page.locator("dialog.shell-detail")
            back = sidecar.get_by_role("button", name="Back to integrations")

            def open_card(key):
                page.locator(f"#{key}").get_by_role("link").click()
                expect(sidecar).to_be_visible()

            def rotate(value):
                opened = sidecar.locator("details").filter(has_text="Rotate")
                opened.locator("summary").click()
                opened.locator('input[name="GITHUB_TOKEN"]').fill(value)
                opened.locator("form").evaluate("""form => {
                    form.removeAttribute("hx-post");
                    form.removeAttribute("hx-trigger");
                    htmx.process(form);
                    form.requestSubmit();
                }""")
                page.wait_for_function("() => window.__releaseMutations.length > 0")

            def release(key="github"):
                page.evaluate("""key => {
                    window.__beforeMutation = document.getElementById(key);
                    window.__releaseMutations.splice(0).forEach(resume => resume());
                }""", key)
                page.wait_for_function("key => window.__beforeMutation !== document.getElementById(key)", arg=key)

            open_card("github")
            rotate("fixture-replacement")
            back.click()
            expect(sidecar).to_be_hidden()
            release()
            expect(sidecar).to_be_hidden()
            expect(page).to_have_url(url)

            open_card("github")
            rotate("fixture-next")
            back.click()
            expect(sidecar).to_be_hidden()
            open_card("websites")
            expect(sidecar.locator('abos-dropdown:has(select[name="department"])').get_by_role("combobox")).to_be_visible()
            release()
            expect(sidecar.get_by_role("heading", name="Websites", exact=True)).to_be_visible()
            expect(sidecar.locator('[name="GITHUB_TOKEN"]')).to_have_count(0)
            expect(page).to_have_url(url)

            sidecar.locator('abos-dropdown:has(select[name="department"])').get_by_role("combobox").click()
            sidecar.get_by_role("option", name="Operations", exact=True).click()
            sidecar.get_by_role("switch", name="Enabled").click()
            page.wait_for_function("() => window.__releaseMutations.length > 0")
            back.click()
            expect(sidecar).to_be_hidden()
            open_card("github")
            expect(sidecar.locator("h2")).to_have_text("GitHub")
            release("websites")
            expect(sidecar).to_be_visible()
            expect(sidecar.locator("h2")).to_have_text("GitHub")
            expect(page.locator("#websites").get_by_role("switch", name="Enabled")).to_have_attribute(
                "aria-checked", "true",
            )
            expect(page).to_have_url(url)
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT ciphertext FROM collector_credential
                WHERE integration_key = 'github' AND name = 'GITHUB_TOKEN'
            """)
            ciphertext = bytes(cursor.fetchone()[0])
            cursor.execute("SELECT department_code FROM collector_integration WHERE integration_key = 'websites'")
            department = cursor.fetchone()
        self.assertEqual(Fernet(os.environ[KEY_ENV].encode()).decrypt(ciphertext), b"fixture-next")
        self.assertEqual(department, ("operations",))

    def test_a_mutation_finishing_before_the_close_event_does_not_reopen(self):
        """method=dialog removes open before it fires close. A response in that gap must not showModal."""
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        os.environ[KEY_ENV] = Fernet.generate_key().decode()
        self.addCleanup(os.environ.pop, KEY_ENV, None)
        self.client.force_login(world.olive)
        saved = self.client.post(reverse("console:partner_integration_detail", args=["github"]), {
            "action": "save", "department": "operations", "GITHUB_TOKEN": "fixture-original",
        }, HTTP_HOST="localhost")
        self.assertEqual(saved.status_code, 302, saved.content.decode())
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            url = self.live_server_url + reverse("console:partner_integrations")
            page.goto(url)
            page.evaluate("""() => {
              const orig = window.fetch.bind(window);
              window.__releaseMutations = [];
              window.fetch = (input, init) => {
                const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
                const pending = orig(input, init);
                if (method !== "POST") return pending;
                // A native body read can settle after close, which the session check already
                // covers. Promise.resolve stays in the microtask gap before close is dispatched.
                return pending.then(async response => {
                  const body = await response.text();
                  const ok = response.ok;
                  return new Promise(resolve => {
                    window.__releaseMutations.push(() => resolve({
                      ok,
                      text: () => Promise.resolve(body),
                    }));
                  });
                });
              };
            }""")
            sidecar = page.locator("dialog.shell-detail")
            back = sidecar.get_by_role("button", name="Back to integrations")

            def open_card():
                page.locator("#github").get_by_role("link").click()
                expect(sidecar).to_be_visible()

            def rotate(value):
                opened = sidecar.locator("details").filter(has_text="Rotate")
                opened.locator("summary").click()
                opened.locator('input[name="GITHUB_TOKEN"]').fill(value)
                opened.locator("form").evaluate("""form => {
                    form.removeAttribute("hx-post");
                    form.removeAttribute("hx-trigger");
                    htmx.process(form);
                    form.requestSubmit();
                }""")
                page.wait_for_function("() => window.__releaseMutations.length > 0")

            def arm_gap_release():
                page.evaluate("""() => {
                  const dialog = document.getElementById("shell-detail");
                  window.__releasedBeforeClose = false;
                  window.__showModalBeforeClose = false;
                  let closeSeen = false;
                  const showModal = dialog.showModal.bind(dialog);
                  dialog.showModal = (...args) => {
                    if (!closeSeen) window.__showModalBeforeClose = true;
                    return showModal(...args);
                  };
                  dialog.addEventListener("close", () => { closeSeen = true; }, { once: true });
                  const observer = new MutationObserver(() => {
                    if (dialog.open || closeSeen || !window.__releaseMutations.length) return;
                    observer.disconnect();
                    window.__releasedBeforeClose = true;
                    window.__releaseMutations.splice(0).forEach(resume => resume());
                  });
                  observer.observe(dialog, { attributes: true, attributeFilter: ["open"] });
                }""")

            def assert_gap_stayed_closed():
                expect(sidecar).to_be_hidden()
                self.assertTrue(page.evaluate("() => window.__releasedBeforeClose"))
                self.assertFalse(page.evaluate("() => window.__showModalBeforeClose"))

            open_card()
            rotate("fixture-gap")
            arm_gap_release()
            page.evaluate("window.__beforeMutation = document.getElementById('github')")
            back.click()
            page.wait_for_function("window.__beforeMutation !== document.getElementById('github')")
            assert_gap_stayed_closed()
            expect(page).to_have_url(url)

            open_card()
            rotate("   ")
            arm_gap_release()
            back.click()
            assert_gap_stayed_closed()
            expect(sidecar.locator(".errorlist")).to_have_count(0)
            expect(page).to_have_url(url)
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT ciphertext FROM collector_credential
                WHERE integration_key = 'github' AND name = 'GITHUB_TOKEN'
            """)
            ciphertext = bytes(cursor.fetchone()[0])
        self.assertEqual(Fernet(os.environ[KEY_ENV].encode()).decrypt(ciphertext), b"fixture-gap")

    def test_model_half_contrast_is_the_rendered_color(self):
        import re
        from playwright.sync_api import expect, sync_playwright

        from apps.core.logo_color import contrast

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        _store_tuned_model(
            ("github", SONNET), ("homeassistant", MUSE),
            enabled={"github", "homeassistant"},
        )
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        measured = []

        def channels(color):
            parts = [int(round(float(part))) for part in re.findall(r"[\d.]+", color)[:3]]
            self.assertEqual(len(parts), 3, color)
            return tuple(parts)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("console:partner_integrations"))
            expect(page.locator('#github [aria-label="API | 300s (auto) | Claude Sonnet 4.6"]')).to_be_visible()
            expect(page.locator('#homeassistant [aria-label="API | 300s (auto) | Muse Wonder"]')).to_be_visible()
            expect(page.locator("#model-legend")).to_have_count(0)

            def paint(selector):
                return page.locator(selector).evaluate("""el => {
                    const root = el.closest(".app-signed-in");
                    // Chrome serializes oklch() unchanged. Contrast needs the sRGB
                    // the browser paints, which a 1x1 canvas resolves (#284).
                    const canvas = document.createElement("canvas");
                    canvas.width = 1;
                    canvas.height = 1;
                    const ctx = canvas.getContext("2d");
                    const painted = (color) => {
                        ctx.clearRect(0, 0, 1, 1);
                        ctx.fillStyle = "#000";
                        ctx.fillStyle = color;
                        ctx.fillRect(0, 0, 1, 1);
                        const [red, green, blue] = ctx.getImageData(0, 0, 1, 1).data;
                        return `rgb(${red}, ${green}, ${blue})`;
                    };
                    const read = (token) => {
                        const probe = document.createElement("span");
                        probe.style.color = token;
                        root.appendChild(probe);
                        const color = getComputedStyle(probe).color;
                        probe.remove();
                        return painted(color);
                    };
                    const badge = el.closest(".lv-badge");
                    const title = (badge && badge.closest("article, section"))
                        ? badge.closest("article, section").querySelector("h1, h2 a, h2")
                        : document.querySelector("h1");
                    const model = getComputedStyle(el);
                    return {
                        modelColor: painted(model.color),
                        modelBg: painted(model.backgroundColor),
                        valueColor: badge ? painted(getComputedStyle(badge.querySelector(".lv-badge-value")).color) : "",
                        titleColor: painted(getComputedStyle(title).color),
                        parentBg: badge ? painted(getComputedStyle(badge).backgroundColor) : "",
                        danger: read("var(--danger)"),
                        ok: read("var(--ok)"),
                        warn: read("var(--warn)"),
                        theme: document.documentElement.dataset.theme || "",
                    };
                }""")

            def check(selector, fill):
                sample = paint(selector)
                self.assertEqual(channels(sample["modelBg"]), fill, sample)
                ink_fill = contrast(channels(sample["modelColor"]), channels(sample["modelBg"]))
                fill_title = contrast(channels(sample["modelBg"]), channels(sample["titleColor"]))
                fill_value = None
                if sample["valueColor"]:
                    self.assertNotEqual(channels(sample["modelBg"]), channels(sample["parentBg"]))
                    self.assertNotIn(channels(sample["modelBg"]), {
                        channels(sample["danger"]), channels(sample["ok"]), channels(sample["warn"]),
                    })
                    fill_value = contrast(channels(sample["modelBg"]), channels(sample["valueColor"]))
                    self.assertGreaterEqual(fill_value, 4.5, sample)
                self.assertGreaterEqual(ink_fill, 4.5)
                self.assertGreaterEqual(fill_title, 4.5)
                measured.append(
                    f"{selector} {sample['theme']}: ink/fill={ink_fill:.2f} "
                    f"fill/value={fill_value if fill_value is None else round(fill_value, 2)} "
                    f"fill/title={fill_title:.2f} fill={sample['modelBg']}"
                )

            page.evaluate("() => window.AgoraTheme.set('light')")
            expect(page.locator("html")).to_have_attribute("data-theme", "light")
            check("#github .lv-badge-model", (232, 234, 246))
            check("#homeassistant .lv-badge-model", (243, 229, 245))
            page.locator("#github").screenshot(path="/tmp/model-indicator-github-light.png")
            page.locator("#github").get_by_role("link", name="GitHub").click()
            expect(page.locator("dialog.shell-detail")).to_be_visible()
            expect(page.locator('#shell-detail [aria-label="API | — | Claude Sonnet 4.6"]')).to_be_visible()
            check("#shell-detail .lv-badge-model", (232, 234, 246))
            page.locator("#shell-detail #partner-api-badge").screenshot(path="/tmp/model-indicator-detail-light.png")

            page.evaluate("() => window.AgoraTheme.set('dark')")
            expect(page.locator("html")).to_have_attribute("data-theme", "dark")
            check("#shell-detail .lv-badge-model", (26, 35, 126))
            page.locator("#shell-detail #partner-api-badge").screenshot(path="/tmp/model-indicator-detail-dark.png")
            page.locator("dialog.shell-detail").get_by_role("button", name="Back to integrations").click()
            expect(page.locator("dialog.shell-detail")).to_be_hidden()
            check("#github .lv-badge-model", (26, 35, 126))
            check("#homeassistant .lv-badge-model", (74, 20, 140))
            page.locator("#homeassistant").screenshot(path="/tmp/model-indicator-muse-dark.png")
            browser.close()
        print("\n".join(measured))
