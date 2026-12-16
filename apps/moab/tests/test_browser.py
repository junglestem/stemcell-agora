"""Run with Playwright and Chromium installed to exercise the actual Moab door."""
from importlib.util import find_spec
from unittest import skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings

from config.testkit import PASSWORD, RealCommitTestCase, World


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(MOAB_HOST="localhost", ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False)
class MoabBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_sign_in_game_and_kiosk_document_isolation(self):
        from playwright.sync_api import expect, sync_playwright

        fixture = World()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-sandbox"])
            account = browser.new_page()
            account.goto(self.live_server_url)
            expect(account).to_have_url(f"{self.live_server_url}/login")
            account.get_by_role("textbox", name="Email").fill(fixture.olive.email)
            account.locator('input[name="password"]').fill(PASSWORD)
            account.get_by_role("button", name="Sign in", exact=True).click()
            account.get_by_role("button", name="Account menu").click()
            account.get_by_role("menuitemcheckbox", name="Party Mode").click()
            account.get_by_role("button", name="Mental Break").click()
            account.get_by_role("button", name="Play Snake", exact=True).click()
            expect(account.locator("#mb-frame")).to_have_attribute("src", "/mentalbreak/content/games/snake/index.html")

            csrf = account.locator('meta[name="csrf-token"]').get_attribute("content")
            uploaded = account.request.post(f"{self.live_server_url}/documents", headers={"X-CSRFToken": csrf},
                multipart={"file": {"name": "private.csv", "mimeType": "text/csv", "buffer": b"region,total\nNorth,10\n"}})
            self.assertEqual(uploaded.status, 201)
            account.reload()
            expect(account.locator("#documents-files")).to_contain_text("private.csv")
            account.get_by_role("button", name="Account menu").click()
            account.get_by_role("menuitemcheckbox", name="Kiosk mode").click()
            expect(account.get_by_role("menuitemcheckbox", name="Kiosk mode")).to_have_attribute("aria-checked", "true")
            kiosk = browser.new_page()
            kiosk.goto(self.live_server_url)
            kiosk.get_by_role("button", name="Enter kiosk mode", exact=False).click()
            expect(kiosk).to_have_url(f"{self.live_server_url}/")
            expect(kiosk.locator("#documents-files")).not_to_contain_text("private.csv")
            browser.close()
