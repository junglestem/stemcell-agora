"""The shared section cache restores query-backed selection and catches up live."""
from importlib.util import find_spec
from shutil import which
from unittest import skipUnless
from uuid import uuid4

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.intake.models import ClientRecord
from config.testkit import RealCommitTestCase, World


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome render the section cache")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class QuerySectionCacheBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_sidebar_and_history_restore_query_views_in_the_same_document(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        ClientRecord.objects.bulk_create([
            ClientRecord(
                organization_name=f"Archived intake {number}", source=ClientRecord.OWNER,
                token=uuid4().hex, archived_at=timezone.now(),
            )
            for number in range(26)
        ])
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        events = self.live_server_url + reverse("notifications:events")
        events_refresh = self.live_server_url + reverse("notifications:events_refresh")
        intakes = self.live_server_url + reverse("intake:admin_list")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(self.live_server_url)
            page.evaluate("window.sectionDocument = true")
            sidebar = page.get_by_role("navigation", name="Primary")
            sidebar.get_by_text("Health & Events").click()
            events_link = sidebar.get_by_role("link", name="Business events")
            events_link.click()
            page.locator("#event-range").select_option("7d")
            expect(page).to_have_url(events + "?range=7d")
            page.get_by_role("link", name="Type", exact=True).click()
            sorted_events = events + "?range=7d&sort=type&dir=asc"
            expect(page).to_have_url(sorted_events)

            sidebar.get_by_text("Configure", exact=True).click()
            intake_link = sidebar.get_by_role("link", name="Client intakes")
            intake_link.click()
            page.get_by_role("link", name="Archived", exact=True).click()
            expect(page).to_have_url(intakes + "?tab=archived")
            page.get_by_role("link", name="Next").click()
            archived_page = intakes + "?tab=archived&page=2"
            expect(page).to_have_url(archived_page)

            requests = []
            page.on("request", lambda request: requests.append(request.url))
            with page.expect_response(events_refresh + "?range=7d&sort=type&dir=asc"):
                events_link.click()
            expect(page).to_have_url(sorted_events)
            expect(page.locator("#event-range")).to_have_value("7d")
            expect(page.get_by_role("combobox", name="Dates")).to_have_count(1)
            expect(page.get_by_role("columnheader", name="Type")).to_have_attribute("aria-sort", "ascending")
            self.assertNotIn(sorted_events, requests)

            page.go_back()
            expect(page).to_have_url(archived_page)
            expect(page.get_by_role("link", name="Archived", exact=True)).to_have_attribute("aria-current", "page")
            expect(page.get_by_role("navigation", name="Pages").get_by_text("2")).to_have_attribute("aria-current", "page")
            expect(page.locator("form#start-intake")).to_be_attached()
            page.go_forward()
            expect(page).to_have_url(sorted_events)
            self.assertTrue(page.evaluate("window.sectionDocument"))
            browser.close()
