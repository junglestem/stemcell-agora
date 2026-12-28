"""Rendered integration cards and the All integrations summary on Integration health."""
import os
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
    def test_mode_persists_across_reload_in_light_and_dark(self):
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
                INSERT INTO collector_state (integration_key, consecutive_failures)
                VALUES ('github', 0)
            """)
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
                        warn: read("var(--warn)"),
                        warningSurface: read("var(--warning-surface)"),
                        muted: read("var(--muted)"),
                        bubble: read("var(--bubble)"),
                    };
                }""")

            account.goto(f"{self.live_server_url}/health/integration-health/")
            theme("light")
            expect(account.locator("h1")).to_have_text("Integration health")
            expect(account.locator("#capture-mode-github")).to_have_value("off")
            expect(account.locator("#capture-dittos-github")).to_have_text("Not active")
            expect(account.locator("#capture-volatile-github")).to_have_text("Not active")
            expect(account.locator("#capture-captures-github")).to_have_text("0")
            expect(account.locator("#capture-latency-github")).to_have_text("12 ms")
            expect(account.locator("#capture-provenance-github")).to_contain_text("No switch recorded yet")
            expect(account.locator('#github [aria-label="API | Connected"]')).to_be_visible()
            expect(account.locator('#github [aria-label="Mode | Off"]')).to_be_visible()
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
            off = badge_paint('#github [aria-label="Mode | Off"]')
            self.assertEqual(off["valueColor"], off["muted"])
            self.assertEqual(off["valueBg"], off["bubble"])
            light = ink("h1")
            self.assertEqual(light["theme"], "light")
            self.assertNotEqual(light["color"], light["card"])

            card = account.locator("#github")
            mode = card.locator("abos-dropdown:has(#capture-mode-github)")
            expect(account.locator("#capture-save-github")).to_have_count(0)
            expect(account.get_by_role("button", name="Save system beat")).to_have_count(0)
            mode.locator(".abos-dropdown-trigger").click()
            # The open menu is moved onto the signed-in layer, outside the card.
            with account.expect_response(lambda response: response.request.method == "POST") as posted:
                account.locator(".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text="Shadow").click()
            self.assertEqual(posted.value.status, 200)
            expect(account.locator("#capture-hold-github")).to_have_value("pinned")
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            expect(account.locator('#github [aria-label="Mode | Shadow"]')).to_be_visible()
            account.locator("#capture-reason-github").fill("Checked the row.")
            with account.expect_response(lambda response: response.request.method == "POST") as noted:
                account.locator("#capture-reason-github").blur()
            self.assertEqual(noted.value.status, 200)
            expect(account.locator("#capture-provenance-github")).to_contain_text("Pinned by olive@acme.example.")
            expect(account.locator("#capture-provenance-github")).to_contain_text("Checked the row.")
            shadow = badge_paint('#github [aria-label="Mode | Shadow"]')
            self.assertEqual(shadow["valueColor"], shadow["warn"])
            self.assertEqual(shadow["valueBg"], shadow["warningSurface"])
            account.reload()
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            expect(account.locator('#github [aria-label="Mode | Shadow"]')).to_be_visible()
            expect(account.locator("#capture-hold-github")).to_have_value("pinned")
            expect(account.locator("#capture-provenance-github")).to_contain_text("Pinned by olive@acme.example.")

            theme("dark")
            dark = ink("h1")
            self.assertEqual(dark["theme"], "dark")
            self.assertNotEqual(dark["color"], dark["card"])
            self.assertNotEqual(dark["color"], light["color"])
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            expect(account.locator("#capture-dittos-github")).to_have_text("Not active")
            dark_broken = badge_paint('#godaddy [aria-label="API | Broken"]')
            self.assertEqual(dark_broken["valueColor"], dark_broken["danger"])
            self.assertEqual(dark_broken["valueBg"], dark_broken["dangerSurface"])
            self.assertNotEqual(dark_broken["valueColor"], broken["valueColor"])
            dark_ratio = badge_paint('#github [aria-label="Compression | 1:1"]')
            self.assertEqual(dark_ratio["valueColor"], dark_ratio["info"])
            self.assertEqual(dark_ratio["valueBg"], dark_ratio["infoSurface"])
            self.assertNotEqual(dark_ratio["valueBg"], ratio["valueBg"])
            expect(mode.locator(".abos-dropdown-trigger")).to_be_visible()

            expect(account.locator("h1")).to_have_text("Integration health")
            expect(account.locator("#capture-totals h2")).to_have_text("All integrations")
            expect(account.locator(".capture-card").first).to_have_id("capture-totals")
            expect(account.locator("#capture-totals .lv-badge")).to_have_count(0)
            expect(account.locator("#capture-totals dt", has_text="Compression")).to_have_count(1)
            expect(account.locator('a[title="Collector state"]')).to_have_count(0)
            expect(account.locator("#capture-total-dittos")).to_have_text("Not active")
            expect(account.locator("#capture-total-volatile")).to_have_text("Not active")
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
            expect(account.locator("#capture-total-dittos")).to_have_text("Not active")
            missing = account.goto(f"{self.live_server_url}/health/collector-state/")
            self.assertEqual(missing.status, 404)
            self.assertEqual(errors, [])
            browser.close()

    def test_choosing_automatic_posts_and_clears_the_pin(self):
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
            page.goto(f"{self.live_server_url}/health/integration-health/")
            mode = page.locator("abos-dropdown:has(#capture-mode-github)")
            mode.locator(".abos-dropdown-trigger").click()
            with page.expect_response(lambda response: response.request.method == "POST") as pinned:
                page.locator(".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text="Shadow").click()
            self.assertEqual(pinned.value.status, 200)
            self.assertIn("changed=capture_mode", pinned.value.request.post_data or "")
            expect(page.locator("#capture-mode-github")).to_have_value("shadow")
            expect(page.locator("#capture-hold-github")).to_have_value("pinned")

            hold = page.locator("abos-dropdown:has(#capture-hold-github)")
            hold.locator(".abos-dropdown-trigger").click()
            with page.expect_response(lambda response: response.request.method == "POST") as released:
                page.locator(
                    ".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text="Automatic",
                ).click()
            self.assertEqual(released.value.status, 200)
            posted = released.value.request.post_data or ""
            self.assertIn("changed=capture_hold", posted)
            self.assertIn("capture_hold=automatic", posted)
            expect(page.locator("#capture-hold-github")).to_have_value("automatic")
            expect(page.locator("#capture-mode-github")).to_have_value("shadow")
            expect(page.locator("#capture-provenance-github")).to_contain_text("Handed back by olive@acme.example.")
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned, capture_reason
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), ("shadow", False, "Handed back to the promotion worker."))

    def test_scheduler_changes_apply_on_blur_and_drop(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page(viewport={"width": 1440, "height": 1140}, reduced_motion="reduce")
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(f"{self.live_server_url}/health/integration-health/")
            field = page.get_by_label("Max threads")
            order = page.locator(".collector-run-order li")
            expect(field).to_have_value("16")
            expect(order.first).to_have_text("⠿ Websites")
            field.fill("2")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                field.blur()
            self.assertEqual(applied.value.status, 200)
            expect(field).to_be_enabled()
            expect(field).to_have_value("2")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                order.nth(1).drag_to(order.first, target_position={"x": 20, "y": 5})
            self.assertEqual(applied.value.status, 200)
            page.reload()
            expect(field).to_have_value("2")
            expect(order.first).to_have_text("⠿ Google Analytics")
            expect(order.nth(1)).to_have_text("⠿ Websites")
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
            page.goto(f"{self.live_server_url}/health/integration-health/")
            beat = page.locator("#system-beat-seconds")
            expect(beat).to_have_value("300")
            expect(page.get_by_role("button", name="Save system beat")).to_have_count(0)
            beat.fill("90")
            with page.expect_response(lambda response: response.request.method == "POST") as applied:
                beat.blur()
            self.assertEqual(applied.value.status, 200)
            expect(beat).to_have_value("90")
            # min/max stops the post. The field keeps the typed value until the page's refresh
            # puts the stored beat back.
            beat.fill("0")
            beat.blur()
            expect(beat).to_have_value("0")
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
            )):
                page.evaluate("""() => {
                  const node = document.getElementById("health-refresh");
                  window.htmx.ajax("GET", node.getAttribute("hx-get"), {source: node, target: node});
                }""")
            expect(page.locator("#system-beat-seconds")).to_have_value("90")
            page.reload()
            expect(page.locator("#system-beat-seconds")).to_have_value("90")
            browser.close()

    def test_a_slow_save_keeps_the_next_edit(self):
        """The first response swaps before the queued post is read. The second edit is what persists."""
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(f"{self.live_server_url}/health/integration-health/")
            # HTMX posts with XHR. Holding send() leaves the first request queued
            # inside htmx until the next edit is in, which is the slow response.
            page.evaluate("""() => {
              const origOpen = XMLHttpRequest.prototype.open;
              const origSend = XMLHttpRequest.prototype.send;
              window.__postBodies = [];
              window.__completedPosts = 0;
              window.__releasePosts = [];
              window.__holdNextPost = true;
              XMLHttpRequest.prototype.open = function (method, url) {
                this.__agoraMethod = String(method || "GET").toUpperCase();
                this.__agoraUrl = String(url || "");
                return origOpen.apply(this, arguments);
              };
              XMLHttpRequest.prototype.send = function (body) {
                const track = this.__agoraMethod === "POST" && this.__agoraUrl.indexOf("integration-health") !== -1;
                if (track) {
                  window.__postBodies.push(String(body == null ? "" : body));
                  this.addEventListener("loadend", () => { window.__completedPosts += 1; });
                }
                if (track && window.__holdNextPost) {
                  window.__holdNextPost = false;
                  const xhr = this;
                  window.__releasePosts.push(() => origSend.call(xhr, body));
                  return;
                }
                return origSend.apply(this, arguments);
              };
            }""")

            def choose(label):
                page.locator("abos-dropdown:has(#capture-mode-github) .abos-dropdown-trigger").click()
                page.locator(
                    ".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text=label,
                ).click()

            def release_and_settle():
                page.evaluate("() => window.__releasePosts.shift()()")
                page.wait_for_function("() => window.__postBodies.length >= 2 && window.__completedPosts >= 2")

            choose("Shadow")
            page.wait_for_function("() => window.__releasePosts.length === 1")
            choose("On")
            self.assertEqual(page.evaluate("() => window.__postBodies.length"), 1)
            release_and_settle()
            bodies = page.evaluate("() => window.__postBodies.slice()")
            self.assertIn("capture_mode=shadow", bodies[0])
            self.assertIn("changed=capture_mode", bodies[0])
            self.assertIn("capture_mode=on", bodies[1])
            self.assertIn("changed=capture_mode", bodies[1])
            expect(page.locator("#capture-mode-github")).to_have_value("on")
            expect(page.locator("abos-dropdown:has(#capture-mode-github) .abos-dropdown-value")).to_have_text("On")
            expect(page.locator("#capture-hold-github")).to_have_value("pinned")

            page.evaluate("""() => {
              window.__postBodies = [];
              window.__completedPosts = 0;
              window.__holdNextPost = true;
            }""")
            beat = page.locator("#system-beat-seconds")
            expect(beat).to_have_value("300")
            beat.fill("90")
            beat.blur()
            page.wait_for_function("() => window.__releasePosts.length === 1")
            beat.fill("120")
            beat.blur()
            self.assertEqual(page.evaluate("() => window.__postBodies.length"), 1)
            release_and_settle()
            beat_bodies = page.evaluate("() => window.__postBodies.slice()")
            self.assertIn("system_beat_seconds=90", beat_bodies[0])
            self.assertIn("system_beat_seconds=120", beat_bodies[1])
            expect(page.locator("#system-beat-seconds")).to_have_value("120")
            expect(page.locator("#capture-mode-github")).to_have_value("on")
            self.assertEqual(errors, [])
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), ("on", True))
        self.assertEqual(system_beat_seconds(), 120)

    def test_a_queued_beat_survives_a_capture_mode_edit(self):
        """A capture change uses another hx-sync queue, so it must not drop a beat edit still waiting.

        Hold the 90 response, queue 120, and change Capture mode before that first
        response is released. The capture post starts immediately. The beat response
        must leave 120 in the field, and the queued beat post must send 120.
        """
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(f"{self.live_server_url}/health/integration-health/")
            page.evaluate("""() => {
              const origOpen = XMLHttpRequest.prototype.open;
              const origSend = XMLHttpRequest.prototype.send;
              window.__postBodies = [];
              window.__completedPosts = 0;
              window.__releasePosts = [];
              window.__holdNextPost = true;
              XMLHttpRequest.prototype.open = function (method, url) {
                this.__agoraMethod = String(method || "GET").toUpperCase();
                this.__agoraUrl = String(url || "");
                return origOpen.apply(this, arguments);
              };
              XMLHttpRequest.prototype.send = function (body) {
                const track = this.__agoraMethod === "POST" && this.__agoraUrl.indexOf("integration-health") !== -1;
                if (track) {
                  window.__postBodies.push(String(body == null ? "" : body));
                  this.addEventListener("loadend", () => { window.__completedPosts += 1; });
                }
                if (track && window.__holdNextPost) {
                  window.__holdNextPost = false;
                  const xhr = this;
                  window.__releasePosts.push(() => origSend.call(xhr, body));
                  return;
                }
                return origSend.apply(this, arguments);
              };
            }""")

            beat = page.locator("#system-beat-seconds")
            expect(beat).to_have_value("300")
            expect(page.locator("#capture-mode-github")).to_have_value("off")
            beat.fill("90")
            beat.blur()
            page.wait_for_function("() => window.__releasePosts.length === 1")
            beat.fill("120")
            beat.blur()
            self.assertEqual(page.evaluate("() => window.__postBodies.length"), 1)
            page.locator("abos-dropdown:has(#capture-mode-github) .abos-dropdown-trigger").click()
            page.locator(
                ".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text="On",
            ).click()
            # The capture post is on its own queue, so it is sent and swapped
            # while the first beat response is still held.
            page.wait_for_function(
                "() => window.__postBodies.length === 2 && window.__completedPosts >= 1"
            )
            self.assertEqual(page.evaluate("() => window.__releasePosts.length"), 1)
            expect(beat).to_have_value("120")
            page.evaluate("() => window.__releasePosts.shift()()")
            page.wait_for_function("() => window.__postBodies.length >= 3 && window.__completedPosts >= 3")
            bodies = page.evaluate("() => window.__postBodies.slice()")
            self.assertGreaterEqual(len(bodies), 3)
            self.assertIn("system_beat_seconds=90", bodies[0])
            self.assertNotIn("system_beat_seconds=120", bodies[0])
            self.assertIn("capture_mode=on", bodies[1])
            self.assertIn("changed=capture_mode", bodies[1])
            self.assertIn("system_beat_seconds=120", bodies[2])
            self.assertNotIn("system_beat_seconds=90", bodies[2])
            expect(page.locator("#system-beat-seconds")).to_have_value("120")
            expect(page.locator("#capture-mode-github")).to_have_value("on")
            expect(page.locator("abos-dropdown:has(#capture-mode-github) .abos-dropdown-value")).to_have_text("On")
            expect(page.locator("#capture-hold-github")).to_have_value("pinned")
            self.assertEqual(errors, [])
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), ("on", True))
        self.assertEqual(system_beat_seconds(), 120)

    def test_distinct_fields_keep_their_edits_while_a_reason_post_is_in_flight(self):
        """Reason, Capture mode, and Stewardship share one card queue.

        Hold the Reason response, then choose On and Pinned before it returns.
        queue all must send those edits after the reason, in that order. The
        stored row ends On and pinned. A queue that keeps only the last request
        would leave the card pinned in Shadow.
        """
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.context.add_cookies([{
                "name": session.key, "value": session.value, "url": self.live_server_url,
            }])
            page.goto(f"{self.live_server_url}/health/integration-health/")

            def choose(kind, label):
                control = "#capture-mode-github" if kind == "mode" else "#capture-hold-github"
                page.locator(f"abos-dropdown:has({control}) .abos-dropdown-trigger").click()
                page.locator(
                    ".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text=label,
                ).click()

            with page.expect_response(lambda response: response.request.method == "POST") as shadowed:
                choose("mode", "Shadow")
            self.assertEqual(shadowed.value.status, 200)
            with page.expect_response(lambda response: response.request.method == "POST") as released:
                choose("hold", "Automatic")
            self.assertEqual(released.value.status, 200)
            expect(page.locator("#capture-mode-github")).to_have_value("shadow")
            expect(page.locator("#capture-hold-github")).to_have_value("automatic")

            page.evaluate("""() => {
              const origOpen = XMLHttpRequest.prototype.open;
              const origSend = XMLHttpRequest.prototype.send;
              window.__postBodies = [];
              window.__completedPosts = 0;
              window.__releasePosts = [];
              window.__holdNextPost = true;
              XMLHttpRequest.prototype.open = function (method, url) {
                this.__agoraMethod = String(method || "GET").toUpperCase();
                this.__agoraUrl = String(url || "");
                return origOpen.apply(this, arguments);
              };
              XMLHttpRequest.prototype.send = function (body) {
                const track = this.__agoraMethod === "POST" && this.__agoraUrl.indexOf("integration-health") !== -1;
                if (track) {
                  window.__postBodies.push(String(body == null ? "" : body));
                  this.addEventListener("loadend", () => { window.__completedPosts += 1; });
                }
                if (track && window.__holdNextPost) {
                  window.__holdNextPost = false;
                  const xhr = this;
                  window.__releasePosts.push(() => origSend.call(xhr, body));
                  return;
                }
                return origSend.apply(this, arguments);
              };
            }""")

            reason = page.locator("#capture-reason-github")
            reason.fill("Checked the row.")
            reason.blur()
            page.wait_for_function("() => window.__releasePosts.length === 1")
            choose("mode", "On")
            choose("hold", "Pinned")
            self.assertEqual(page.evaluate("() => window.__postBodies.length"), 1)
            self.assertEqual(page.evaluate("() => window.__releasePosts.length"), 1)
            page.evaluate("() => window.__releasePosts.shift()()")
            page.wait_for_function("() => window.__postBodies.length >= 3 && window.__completedPosts >= 3")
            bodies = page.evaluate("() => window.__postBodies.slice()")
            self.assertEqual(len(bodies), 3)
            self.assertIn("changed=capture_reason", bodies[0])
            self.assertIn("capture_reason=Checked%20the%20row.", bodies[0])
            self.assertIn("changed=capture_mode", bodies[1])
            self.assertIn("capture_mode=on", bodies[1])
            self.assertNotIn("capture_mode=shadow", bodies[1])
            self.assertIn("changed=capture_hold", bodies[2])
            self.assertIn("capture_hold=pinned", bodies[2])
            expect(page.locator("#capture-mode-github")).to_have_value("on")
            expect(page.locator("abos-dropdown:has(#capture-mode-github) .abos-dropdown-value")).to_have_text("On")
            expect(page.locator("#capture-hold-github")).to_have_value("pinned")
            expect(page.locator("abos-dropdown:has(#capture-hold-github) .abos-dropdown-value")).to_have_text("Pinned")
            self.assertEqual(errors, [])
            browser.close()

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_mode, capture_pinned, capture_reason
                FROM collector_integration WHERE integration_key = 'github'
            """)
            self.assertEqual(cursor.fetchone(), ("on", True, "Checked the row."))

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
            expect(page.locator("#nodered").get_by_role("switch", name="Enabled")).to_have_attribute("aria-checked", "false")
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
            expect(sidecar.get_by_role("button", name="Save")).to_be_visible()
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
            sidecar.get_by_role("button", name="Save").click()
            expect(sidecar).to_be_hidden()
            expect(toggle).to_have_attribute("aria-checked", "true")
            expect(websites.locator('[aria-label="API | 300s (auto) | Claude Sonnet 4.6"]')).to_be_visible()
            expect(page).to_have_url(url)
            self.assertTrue(page.evaluate("window.partnerListLoaded"))
            toggle.click()
            expect(toggle).to_have_attribute("aria-checked", "false")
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
                opened.get_by_role("button", name="Save").click()
                page.wait_for_function("() => window.__releaseMutations.length > 0")

            def release():
                with page.expect_response(lambda response: (
                    response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
                    and response.url.split("?")[0] == url
                )):
                    page.evaluate("() => window.__releaseMutations.splice(0).forEach(resume => resume())")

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
            expect(sidecar.locator('select[name="department"]')).to_be_visible()
            release()
            expect(sidecar.locator("h2")).to_have_text("Websites")
            expect(sidecar.locator('[name="GITHUB_TOKEN"]')).to_have_count(0)
            expect(page).to_have_url(url)

            sidecar.locator('abos-dropdown:has(select[name="department"])').get_by_role("combobox").click()
            sidecar.get_by_role("option", name="Operations", exact=True).click()
            sidecar.get_by_role("button", name="Save").click()
            page.wait_for_function("() => window.__releaseMutations.length > 0")
            back.click()
            expect(sidecar).to_be_hidden()
            open_card("github")
            expect(sidecar.locator("h2")).to_have_text("GitHub")
            release()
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
                opened.get_by_role("button", name="Save").click()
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
            with page.expect_response(lambda response: (
                response.request.method == "GET" and response.request.headers.get("hx-request") == "true"
                and response.url.split("?")[0] == url
            )):
                back.click()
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
            expect(page.locator('#shell-detail [aria-label="API | Broken | Claude Sonnet 4.6"]')).to_be_visible()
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
