"""Rendered Integration health and Collector state, light and dark."""
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import override_settings

from apps.commondata.capture_health import note_staged_read, refresh_capture_stats
from apps.core.services import utcnow
from config.testkit import PASSWORD, RealCommitTestCase, World


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render these surfaces")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class CaptureHealthBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_mode_persists_across_reload_in_light_and_dark(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        call_command("seed_collector_config", org_node_id=world.north.pk, verbosity=0)
        now = utcnow()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'quickbooks'")
            cursor.execute("""
                INSERT INTO collector_run (integration_key, started_at, finished_at, outcome)
                VALUES ('quickbooks', %s, %s, 'settled')
            """, [now, now])
            cursor.execute("""
                INSERT INTO collector_state (integration_key, consecutive_failures, last_error_class)
                VALUES ('godaddy', 797, 'HTTP_429')
            """)
        refresh_capture_stats(connection, now)
        note_staged_read("github", 12)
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

            account.goto(f"{self.live_server_url}/health/integration-health/")
            theme("light")
            expect(account.locator("h1")).to_have_text("Integration health")
            expect(account.locator("#capture-mode-github")).to_have_value("off")
            expect(account.locator("#capture-dittos-github")).to_have_text("Not active")
            expect(account.locator("#capture-volatile-github")).to_have_text("Not active")
            expect(account.locator("#capture-captures-github")).to_have_text("0")
            expect(account.locator("#capture-latency-github")).to_have_text("12 ms")
            expect(account.locator("#capture-provenance-github")).to_contain_text("No switch recorded yet")
            expect(account.locator("#capture-staging-quickbooks")).to_have_text("Settled, staging nothing")
            expect(account.locator("#capture-failures-godaddy")).to_have_text("797 · HTTP_429")
            expect(account.locator("#capture-success-godaddy")).to_have_text("None")
            self.assertIn("capture-warn", account.locator("#capture-staging-quickbooks").get_attribute("class"))
            light = ink("h1")
            self.assertEqual(light["theme"], "light")
            self.assertNotEqual(light["color"], light["card"])

            card = account.locator("#github")
            mode = card.locator("abos-dropdown:has(#capture-mode-github)")
            mode.locator(".abos-dropdown-trigger").click()
            # The open menu is moved onto the signed-in layer, outside the card.
            account.locator(".abos-dropdown-menu:not([hidden]) .abos-dropdown-option", has_text="Shadow").click()
            account.locator("#capture-reason-github").fill("Checked the row.")
            account.locator("#capture-save-github").click()
            expect(account.locator("#capture-provenance-github")).to_contain_text("Pinned by olive@acme.example.")
            expect(account.locator("#capture-provenance-github")).to_contain_text("Checked the row.")
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            account.reload()
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            expect(account.locator("#capture-hold-github")).to_have_value("pinned")
            expect(account.locator("#capture-provenance-github")).to_contain_text("Pinned by olive@acme.example.")

            theme("dark")
            dark = ink("h1")
            self.assertEqual(dark["theme"], "dark")
            self.assertNotEqual(dark["color"], dark["card"])
            self.assertNotEqual(dark["color"], light["color"])
            expect(account.locator("#capture-mode-github")).to_have_value("shadow")
            expect(account.locator("#capture-dittos-github")).to_have_text("Not active")
            expect(mode.locator(".abos-dropdown-trigger")).to_be_visible()

            account.goto(f"{self.live_server_url}/health/collector-state/")
            expect(account.locator("h1")).to_have_text("Collector state")
            expect(account.locator("#capture-total-dittos")).to_have_text("Not active")
            expect(account.locator("#capture-total-volatile")).to_have_text("Not active")
            expect(account.locator("#capture-total-captures")).to_have_text("1")
            expect(account.locator("#capture-total-latency")).to_contain_text("12 ms")
            expect(account.locator("#capture-total-staging")).to_have_text("1")
            expect(account.locator("#capture-total-failures")).to_have_text("797 · HTTP_429")
            dark_state = ink("h1")
            self.assertEqual(dark_state["theme"], "dark")
            self.assertNotEqual(dark_state["color"], dark_state["card"])
            theme("light")
            light_state = ink("h1")
            self.assertEqual(light_state["theme"], "light")
            self.assertNotEqual(light_state["color"], light_state["card"])
            self.assertNotEqual(light_state["color"], dark_state["color"])
            expect(account.locator("#capture-total-dittos")).to_have_text("Not active")
            self.assertEqual(errors, [])
            browser.close()
