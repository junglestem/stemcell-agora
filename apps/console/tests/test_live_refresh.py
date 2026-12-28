"""Periodic HTMX refresh of dynamic regions. The interval is the stored system beat, or 30s for event streams."""
import os
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from shutil import which
from unittest import skipUnless
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.sessions.models import Session
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, override_settings
from django.utils import timezone

from apps.commondata.services import system_beat_seconds
from apps.logs import services as logs
from apps.tenancy import services as tenancy
from apps.tenancy.setting_seeds import SYSTEM_HEARTBEAT
from config.testkit import PASSWORD, RealCommitTestCase, World

from .test_console import ConsoleBase, HX


class LiveRefreshTests(ConsoleBase):
    def setUp(self):
        super().setUp()
        call_command("seed_collector_config", org_node_id=self.w.north.pk, verbosity=0)

    def test_anonymous_polls_redirect_to_login(self):
        for path in (
            "/health/integration-health/",
            "/monitor/analytics/",
            "/monitor/logs/audit/",
            "/configure/partner-integrations/github/?refresh=status",
        ):
            with self.subTest(path=path):
                client = Client()
                plain = client.get(path)
                self.assertEqual(plain.status_code, 302)
                login = urlsplit(plain["Location"])
                self.assertEqual(login.path, "/login/")
                self.assertEqual(parse_qs(login.query), {"next": [path]})

                poll = client.get(path, **HX)
                self.assertEqual(poll.status_code, 200)
                self.assertEqual(poll["HX-Redirect"], plain["Location"])
                self.assertEqual(poll.content, b"")

    def test_beat_surfaces_follow_the_stored_heartbeat(self):
        beat = system_beat_seconds()
        trigger = f"every {beat}s"
        pages = {
            "/configure/partner-integrations/": "partner-integration-cards",
            "/health/integration-health/": 'hx-swap="none"',
            "/monitor/analytics/": 'id="analytics-refresh"',
        }
        for path, marker in pages.items():
            body = self.html(self.olive_c, path)
            self.assertIn(trigger, body, path)
            self.assertIn(marker, body, path)
        tenancy.save_setting(self.w.acme, SYSTEM_HEARTBEAT, "90", actor_id=self.w.olive.pk)
        self.assertEqual(system_beat_seconds(), 90)
        for path in pages:
            body = self.html(self.olive_c, path)
            self.assertIn("every 90s", body, path)
            self.assertNotIn(trigger, body, path)
        detail = self.html(self.olive_c, "/configure/partner-integrations/github/")
        self.assertIn("every 90s", detail)
        self.assertNotIn('name="system_beat_seconds"', detail)
        health = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn("every 90s", health)
        self.assertNotIn('name="system_beat_seconds"', health)

    def test_health_and_partner_polls_leave_the_forms(self):
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        health_page = self.html(self.olive_c, "/health/integration-health/")
        self.assertIn('hx-get="/health/integration-health/refresh/"', health_page)
        self.assertNotIn('hx-get="/health/integration-health/"', health_page)
        health = self.olive_c.get("/health/integration-health/refresh/", **HX)
        body = health.content.decode()
        self.assertIn('id="capture-badges-github"', body)
        self.assertIn('id="capture-totals-body"', body)
        self.assertIn('id="capture-total-captures"', body)
        self.assertIn('hx-swap-oob="innerHTML"', body)
        self.assertNotIn('name="capture_reason"', body)
        self.assertNotIn("<form", body)
        self.assertNotIn('id="system-beat-seconds"', body)
        detail = self.html(self.olive_c, "/configure/partner-integrations/github/")
        self.assertIn('hx-get="/configure/partner-integrations/github/status/"', detail)
        self.assertNotIn("refresh=status", detail)
        partner = self.olive_c.get("/configure/partner-integrations/github/status/", **HX)
        live = partner.content.decode()
        self.assertIn('id="partner-live-badges"', live)
        self.assertIn('id="partner-live-tune"', live)
        self.assertIn('hx-swap-oob="innerHTML"', live)
        self.assertNotIn('name="system_beat_seconds"', live)
        self.assertNotIn('name="cadence_seconds"', live)
        self.assertNotIn("<form", live)

    def test_event_streams_refresh_the_table_and_keep_their_controls(self):
        quiet = "[!this.contains(document.activeElement)]"
        streams = {
            "/monitor/logs/audit/": "/monitor/logs/audit/refresh/",
            "/monitor/logs/application-logs/": "/monitor/logs/application-logs/refresh/",
        }
        for path, refresh in streams.items():
            page = self.html(self.olive_c, path)
            self.assertIn(f"every 30s {quiet}", page, path)
            self.assertIn(f'hx-get="{refresh}"', page, path)
            self.assertNotIn(f'hx-get="{path}"', page, path)
            full = self.olive_c.get(path, **HX).content.decode()
            self.assertIn(f'hx-get="{refresh}"', full, path)
            fragment = self.olive_c.get(refresh, **HX).content.decode()
            self.assertNotIn("hx-trigger", fragment, path)
            self.assertNotIn("<form", fragment, path)
        events = self.html(self.olive_c, "/health/business-events/")
        self.assertIn(f"every 30s {quiet}", events)
        self.assertIn('hx-get="/health/business-events/refresh/"', events)
        self.assertNotIn('hx-get="/health/business-events/"', events)
        self.assertIn('id="event-range"', events)
        self.assertIn('id="stat-live-values"', events)
        self.assertNotIn("hx-swap-oob", events)
        refreshed = self.olive_c.get("/health/business-events/refresh/?range=today", **HX).content.decode()
        self.assertIn('hx-swap-oob="outerHTML"', refreshed)
        self.assertIn('id="stat-live-values"', refreshed)
        self.assertNotIn('id="event-range"', refreshed)
        self.assertNotIn("hx-trigger", refreshed)

    def test_sidecar_poll_is_started_by_the_shell_and_lists_skip_focused_work(self):
        shell = Path("apps/core/static/core/shell.js").read_text()
        self.assertIn("[hx-trigger*='every']", shell)
        self.assertIn("window.htmx?.process(node)", shell)
        self.assertIn('document.addEventListener("htmx:beforeSwap"', shell)
        self.assertIn('document.addEventListener("htmx:oobBeforeSwap"', shell)
        self.assertIn('document.addEventListener("htmx:oobAfterSwap"', shell)
        self.assertIn("event.detail.shouldSwap = false", shell)
        cards = self.html(self.olive_c, "/configure/partner-integrations/")
        self.assertIn("#partner-integration-cards :focus", cards)
        self.assertIn("#partner-integration-cards .is-dragging", cards)
        self.assertIn('hx-get="/configure/partner-integrations/refresh/"', cards)
        self.assertNotIn('hx-get="/configure/partner-integrations/"', cards)
        self.assertIn('data-detail-refresh="/configure/partner-integrations/refresh/"', cards)
        address = shell.split("function listAddress()", 1)[1].split("async function refreshList", 1)[0]
        self.assertIn("const base = detail.dataset.detailRefresh || location.pathname;", address)
        self.assertIn("return query ? `${base}?${query}` : base;", address)
        self.assertNotIn("return detail.dataset.detailRefresh;", address)
        self.assertNotIn("detail.dataset.detailList", address)
        for field in ("q", "sort", "dir", "per_page", "page"):
            self.assertIn(f'params.set("{field}"', address)
        fragment = self.olive_c.get("/configure/partner-integrations/refresh/", **HX).content.decode()
        self.assertNotIn("hx-trigger", fragment)
        self.assertNotIn('id="shell-detail"', fragment)
        self.assertNotIn("<html", fragment)

    def test_anonymous_fragment_poll_redirects_to_the_login_screen(self):
        """An expired poll navigates to login and comes back to the page, not the fragment URL."""
        anonymous = Client()
        pages = {
            "/monitor/logs/audit/refresh/": "/monitor/logs/audit/",
            "/monitor/logs/application-logs/refresh/": "/monitor/logs/application-logs/",
            "/health/integration-health/refresh/": "/health/integration-health/",
            "/configure/partner-integrations/refresh/": "/configure/partner-integrations/",
            "/configure/partner-integrations/github/status/": "/configure/partner-integrations/github/",
            "/configure/partner-integrations/github/tune/": "/configure/partner-integrations/github/",
            "/monitor/analytics/scope/": "/monitor/analytics/",
            "/health/business-events/refresh/": "/health/business-events/",
            "/health/business-events/refresh/?range=today": "/health/business-events/?range=today",
            "/monitor/telemetry/gateways/refresh/": "/monitor/telemetry/gateways/",
        }
        for path, page in pages.items():
            with self.subTest(path=path):
                response = anonymous.get(path, HTTP_HX_CURRENT_URL=f"http://testserver{page}", **HX)
                login = urlsplit(response["HX-Redirect"])
                self.assertEqual(response.status_code, 200, path)
                self.assertEqual(login.path, "/login/")
                self.assertEqual(parse_qs(login.query), {"next": [page]})
                self.assertNotEqual(parse_qs(login.query)["next"], [path])
                self.assertEqual(response.content, b"")

        foreign = anonymous.get(
            "/health/integration-health/refresh/",
            HTTP_HX_CURRENT_URL="https://evil.example/phish",
            **HX,
        )
        self.assertEqual(foreign.status_code, 200)
        self.assertEqual(
            parse_qs(urlsplit(foreign["HX-Redirect"]).query),
            {"next": ["/health/integration-health/refresh/"]},
        )
        self.assertEqual(foreign.content, b"")


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome exercise the in-flight poll")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class InFlightPollTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Browser behavior while a live page polls."""

    def test_refresh_pauses_across_beats_and_catches_up_inline_on_focus(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        tenancy.save_setting(world.acme, SYSTEM_HEARTBEAT, "3", actor_id=world.olive.pk)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        surfaces = [
            ("/health/integration-health/", 3_000, None),
            ("/configure/partner-integrations/", 3_000, None),
            ("/monitor/logs/application-logs/", 30_000, "Recorded while away"),
        ]

        with sync_playwright() as playwright, playwright.chromium.launch(
            executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
        ) as browser:
            context = browser.new_context()
            context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            for path, beat, new_entry in surfaces:
                with self.subTest(path=path):
                    page = context.new_page()
                    page.clock.install()
                    # Headless Chrome keeps separate tabs focused. Drive the browser
                    # states explicitly while observing real requests to Django.
                    page.add_init_script("""(() => {
                        window.refreshHidden = false;
                        window.refreshFocused = true;
                        Object.defineProperty(document, "hidden", {get: () => window.refreshHidden});
                        document.hasFocus = () => window.refreshFocused;
                    })()""")
                    requests, navigations = [], []
                    fragment = path + "refresh/"
                    is_fragment = lambda item: urlsplit(item.url).path == fragment
                    page.on("request", lambda request: requests.append(request) if is_fragment(request) else None)
                    page.on("framenavigated", lambda frame: navigations.append(frame.url))
                    self._open(page, path)
                    with page.expect_response(is_fragment):
                        page.clock.run_for(beat)
                    self.assertEqual(len(requests), 1)

                    page.evaluate("""() => {
                        window.refreshFocused = false;
                        window.dispatchEvent(new Event("blur"));
                    }""")
                    page.clock.run_for(3 * beat)
                    self.assertEqual(len(requests), 1)
                    if path == "/configure/partner-integrations/":
                        with page.expect_response(lambda response: response.request.method == "POST") as saved:
                            page.locator("form:has(#system-beat-seconds)").dispatch_event("submit")
                        self.assertEqual(saved.value.status, 200)
                    page.evaluate("""() => {
                        window.refreshHidden = true;
                        window.refreshFocused = true;
                        document.dispatchEvent(new Event("visibilitychange"));
                    }""")
                    page.clock.run_for(3 * beat)
                    self.assertEqual(len(requests), 1)

                    if new_entry:
                        def record():
                            try:
                                logs.record(world.acme, "system", new_entry)
                            finally:
                                connections.close_all()

                        with ThreadPoolExecutor(max_workers=1) as pool:
                            pool.submit(record).result()
                        expect(page.get_by_text(new_entry)).to_have_count(0)

                    with page.expect_response(is_fragment):
                        page.evaluate("""() => {
                            window.refreshHidden = false;
                            window.refreshFocused = false;
                            document.dispatchEvent(new Event("visibilitychange"));
                            window.refreshFocused = true;
                            window.dispatchEvent(new Event("focus"));
                            document.dispatchEvent(new Event("visibilitychange"));
                        }""")
                    self.assertEqual(len(requests), 2)
                    if new_entry:
                        expect(page.get_by_text(new_entry)).to_be_visible()
                    self.assertEqual(navigations, [self.live_server_url + path])

                    with page.expect_response(is_fragment):
                        page.clock.run_for(beat)
                    self.assertEqual(len(requests), 3)

                    if new_entry:
                        page.evaluate("window.dispatchEvent(new Event('blur'))")
                        with ThreadPoolExecutor(max_workers=1) as pool:
                            self.assertEqual(pool.submit(self._expire_session, session.value).result(), 1)
                        with page.expect_response(is_fragment) as expired:
                            page.evaluate("window.dispatchEvent(new Event('focus'))")
                        self.assertIn("hx-redirect", expired.value.headers)
                        page.wait_for_url(lambda url: urlsplit(url).path == "/login/")
                        self.assertEqual(page.locator('form.login input[name="next"]').input_value(), path)
                        page.clock.run_for(3 * beat)
                        self.assertEqual(len(requests), 4)
                    page.close()

    def test_expired_session_navigates_to_login_on_the_next_poll(self):
        from playwright.sync_api import sync_playwright

        world = World()
        tenancy.save_setting(world.acme, SYSTEM_HEARTBEAT, "3", actor_id=world.olive.pk)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        path = "/health/integration-health/"
        fragment = "/health/integration-health/refresh/"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context()
                context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page = context.new_page()
                self._open(page, path)
                refresh = page.locator("#health-refresh")
                self.assertEqual(refresh.get_attribute("hx-trigger"), "every 3s, abos:refocus")
                self.assertEqual(refresh.get_attribute("hx-get"), fragment)

                with ThreadPoolExecutor(max_workers=1) as pool:
                    self.assertEqual(pool.submit(self._expire_session, session.value).result(), 1)
                page.wait_for_url(lambda url: urlsplit(url).path == "/login/", timeout=10_000)
                self.assertEqual(page.locator('form.login input[name="next"]').input_value(), path)
                self.assertNotEqual(page.locator('form.login input[name="next"]').input_value(), fragment)
                self.assertEqual(page.locator("#shell-search-trigger").count(), 0)
                page.locator('form.login input[name="email"]').fill(world.olive.email)
                page.locator('form.login input[name="password"]').fill(PASSWORD)
                page.locator('form.login button[type="submit"]').click()
                page.wait_for_url(lambda url: urlsplit(url).path == path, timeout=10_000)
                self.assertNotIn(fragment, page.url)
                self.assertEqual(page.locator("#health-refresh").get_attribute("hx-get"), fragment)
            finally:
                browser.close()

    @staticmethod
    def _expire_session(session_key):
        # Playwright runs an event loop on the browser test thread.
        try:
            return Session.objects.filter(session_key=session_key).update(expire_date=timezone.now())
        finally:
            connections.close_all()

    def test_a_delayed_poll_leaves_the_control_focused_during_the_response(self):
        from playwright.sync_api import sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.acme_root.pk, stdout=StringIO(), verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        os.environ.setdefault("TMPDIR", "/home/charlie/tmp")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=which("google-chrome"), args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                context = browser.new_context()
                context.add_cookies([{
                    "name": session.key, "value": session.value, "url": self.live_server_url,
                }])
                page = context.new_page()
                self._open(page, "/monitor/telemetry/gateways/")
                registry = self._hold_poll(page, "/monitor/telemetry/gateways", "#registry-refresh")
                self.assertTrue(registry["idless"])
                self.assertFalse(registry["swapped"])
                self.assertTrue(registry["connected"])
                self.assertTrue(registry["focused"])
                page.evaluate(
                    """() => {
                      const link = window.__pollFocus;
                      window.htmx.ajax("GET", link.getAttribute("hx-get"), {
                        source: link, target: document.getElementById("registry-results"),
                      });
                    }"""
                )
                page.wait_for_function("() => !window.__pollFocus.isConnected")
                self._open(page, "/configure/partner-integrations/")
                cards = self._hold_poll(page, "/configure/partner-integrations", "#partner-integration-poll", "#enable-github")
                self.assertFalse(cards["idless"])
                self.assertFalse(cards["swapped"])
                self.assertTrue(cards["connected"])
                self.assertTrue(cards["focused"])
            finally:
                browser.close()

    def _open(self, page, path):
        page.goto(self.live_server_url + path)
        page.wait_for_function("() => window.htmx && document.getElementById('shell-search-trigger')")

    def _hold_poll(self, page, fragment, source, focus="#registry-results a.list-sort"):
        page.evaluate(
            """(fragment) => {
              window.__holdPoll = fragment;
              window.__releasePoll = null;
              window.__lastShouldSwap = null;
              if (window.__pollPatched) return;
              window.__pollPatched = true;
              const open = XMLHttpRequest.prototype.open;
              const send = XMLHttpRequest.prototype.send;
              XMLHttpRequest.prototype.open = function(method, url, ...rest) {
                this.__agoraUrl = String(url);
                return open.call(this, method, url, ...rest);
              };
              XMLHttpRequest.prototype.send = function(body) {
                if (window.__holdPoll && String(this.__agoraUrl).includes(window.__holdPoll)) {
                  const xhr = this;
                  window.__releasePoll = () => {
                    window.__holdPoll = "";
                    send.call(xhr, body);
                  };
                  return;
                }
                return send.call(this, body);
              };
              document.addEventListener("htmx:beforeSwap", (event) => {
                window.__lastShouldSwap = event.detail.shouldSwap;
              });
            }""",
            fragment,
        )
        page.evaluate(
            """(selector) => {
              const source = document.querySelector(selector);
              const targetSelector = source.getAttribute("hx-target");
              const target = targetSelector ? document.querySelector(targetSelector) : source;
              window.htmx.ajax("GET", source.getAttribute("hx-get"), {source, target});
            }""",
            source,
        )
        page.wait_for_function("() => typeof window.__releasePoll === 'function'")
        mark = page.evaluate(
            """(selector) => {
              const node = document.querySelector(selector);
              node.focus();
              window.__pollFocus = node;
              return node.id;
            }""",
            focus,
        )
        swapped = page.evaluate(
            """() => new Promise((resolve) => {
              document.addEventListener("htmx:afterRequest", () => resolve(window.__lastShouldSwap), {once: true});
              window.__releasePoll();
            })"""
        )
        kept = page.evaluate(
            """() => ({
              connected: window.__pollFocus.isConnected,
              focused: document.activeElement === window.__pollFocus,
            })"""
        )
        kept["idless"] = mark == ""
        kept["swapped"] = swapped is not False
        return kept
