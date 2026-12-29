"""The Analytics context is one row per viewer, the same owner_sub key as QueryHistory."""
import json
import os
import subprocess
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from shutil import which
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, override_settings

from apps.moab.boards import services as boards
from apps.moab.boards.models import Pin, SavedBoardState
from apps.moab.documents.services import key_of, upload
from apps.moab.integrations.generation import Generation
from apps.moab.integrations.steering import Steered
from apps.moab.models import SelectedContext
from apps.moab.query_views import answer_token, scope_for
from config.testkit import PASSWORD, RealCommitTestCase, World, member

HOST = "agora.junglestem.jstem.io"
MOAB = "moab.junglestem.jstem.io"
CANOPY = "canopy.junglestem.jstem.io"
CONTEXT = "/monitor/analytics/context"


@override_settings(ALLOWED_HOSTS=[HOST, MOAB, CANOPY])
class SelectedContextTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive
        call_command("seed_collector_config", org_node_id=cls.world.acme_root.pk, stdout=StringIO())
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET enabled = true WHERE integration_key = 'homeassistant'",
            )

    def setUp(self):
        self.client.force_login(self.owner)
        # The board only offers an integration the reader can open. This database has no moab_ro login,
        # so the test says Home Assistant is ready the same way the history tests do.
        ready = [{"key": "homeassistant", "description": "Test integration"}]
        self.enterContext(patch("apps.moab.integrations.available", return_value=ready))

    def post_context(self, sources, **extra):
        return self.client.post(CONTEXT, {"sources": sources, **extra}, content_type="application/json", HTTP_HOST=HOST)

    def open_board(self, path="/monitor/analytics/"):
        response = self.client.get(path, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response

    def assert_open(self, response, *keys):
        selected = [tile["key"] for tile in response.context["selector"]["integrations"] if tile["selected"]]
        selected += [document["key"] for document in response.context["documents"]["documents"] if document["selected"]]
        self.assertEqual(selected, list(keys))
        self.assertEqual(response.context["scope_baseline"], not keys)
        self.assertEqual(response.context["selected_context"], list(keys) or ["abos"])
        html = response.content.decode()
        if keys:
            self.assertIn('id="scope-baseline"', html)
            self.assertIn('class="src scope-baseline" aria-pressed="false"', html)
            for key in keys:
                if key.startswith("doc-"):
                    self.assertIn(f'data-key="{key}"', html)
                    self.assertIn('aria-pressed="true"', html[html.index(f'data-key="{key}"'):html.index(f'data-key="{key}"') + 500])
                else:
                    start = html.index(f'data-key="{key}"')
                    self.assertIn('aria-pressed="true"', html[start:start + 500])
        else:
            self.assertIn('id="scope-baseline"', html)
            self.assertIn('class="src scope-baseline" aria-current="true" aria-pressed="true"', html)

    def test_no_cached_context_opens_abos(self):
        self.assert_open(self.open_board())
        self.assert_open(self.open_board("/monitor/analytics/ask/"))
        self.assertFalse(SelectedContext.objects.filter(owner_sub=str(self.owner.pk)).exists())

    def test_login_reopens_the_selected_integration(self):
        self.assertEqual(self.post_context(["homeassistant"]).json(), {"sources": ["homeassistant"]})
        self.assertEqual(SelectedContext.objects.get().owner_sub, str(self.owner.pk))
        self.assertEqual(self.client.post("/logout/", HTTP_HOST=HOST).status_code, 302)
        logged = self.client.post(
            "/login/",
            {"email": self.owner.email, "password": PASSWORD, "next": "/monitor/analytics/"},
            HTTP_HOST=HOST,
        )
        self.assertEqual(logged["Location"], "/monitor/analytics/")
        self.assert_open(self.open_board(), "homeassistant")
        self.assert_open(self.open_board("/monitor/analytics/ask/"), "homeassistant")

    def test_closed_door_redirect_reopens_the_selected_integration(self):
        self.post_context(["homeassistant"])
        for host in (MOAB, CANOPY):
            redirected = self.client.get("/monitor/analytics/", HTTP_HOST=host, secure=True)
            self.assertEqual(redirected.status_code, 301)
            self.assertEqual(redirected["Location"], f"https://{HOST}/monitor/analytics/")
        self.assert_open(self.open_board(), "homeassistant")
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.post("/login/", {"email": self.owner.email, "password": PASSWORD}, HTTP_HOST=HOST)
        for host in (MOAB, CANOPY):
            redirected = self.client.get("/monitor/analytics/ask/", HTTP_HOST=host, secure=True)
            self.assertEqual(redirected["Location"], f"https://{HOST}/monitor/analytics/ask/")
        self.assert_open(self.open_board("/monitor/analytics/ask/"), "homeassistant")

    def test_navigation_keeps_the_selected_integration(self):
        stored = upload(str(self.owner.pk), "notes.csv", b"name,total\nA,1\n")
        key = key_of(stored.pk)
        self.post_context([key])
        self.assertEqual(self.client.get("/settings/", HTTP_HOST=HOST).status_code, 200)
        self.assertEqual(self.client.get("/", HTTP_HOST=HOST).status_code, 200)
        self.assert_open(self.open_board(), key)
        self.assert_open(self.open_board("/monitor/analytics/ask/"), key)
        # A source address shows that source for this response and does not replace the stored context.
        self.assert_open(self.open_board("/monitor/analytics/sources/homeassistant/"), "homeassistant")
        self.assertEqual(SelectedContext.objects.get().sources, [key])
        self.assert_open(self.open_board(), key)

    def test_explicit_abos_is_what_comes_back(self):
        self.post_context(["homeassistant"])
        self.assertEqual(self.post_context(["abos"]).json(), {"sources": ["abos"]})
        self.assertEqual(SelectedContext.objects.get().sources, ["abos"])
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board())

    def test_ask_steers_only_when_the_selected_sources_match_the_board(self):
        scope = scope_for(self.owner)
        for board_keys, selection, should_steer in (
            ("homeassistant", {"integration": "homeassistant"}, True),
            (["homeassistant", "github"], {"integrations": ["github", "homeassistant"]}, True),
            ("homeassistant", {"integration": "proxmox"}, False),
            (["homeassistant", "github"], {"integration": "homeassistant"}, False),
        ):
            with self.subTest(board_keys=board_keys, selection=selection):
                spec = {"keys": board_keys, "queries": [], "lang": "", "summary": ""}
                binding = {"answer": answer_token(scope, spec, "First question")}
                with (
                    patch("apps.moab.integrations.steer", return_value=Steered("read", "Board state")) as steer,
                    patch("apps.moab.integrations.generate", return_value=Generation()) as generate,
                ):
                    response = self.client.post(
                        "/monitor/analytics/ask/query",
                        {"question": "Show status", "steer": binding, **selection},
                        content_type="application/json",
                        HTTP_HOST=HOST,
                    )
                self.assertEqual(response.status_code, 200)
                if should_steer:
                    steer.assert_called_once()
                    generate.assert_not_called()
                    self.assertEqual(response.json()["steer"]["reply"], "Board state")
                else:
                    steer.assert_not_called()
                    generate.assert_called_once()
                    self.assertEqual(generate.call_args.args[1], selection["integration"])

    def test_clear_removes_only_the_bound_board_state_before_reasking(self):
        selection = {"integration": "homeassistant"}
        self.post_context(["homeassistant"])
        context_before = SelectedContext.objects.values().get()
        sub = str(self.owner.pk)
        ask_url = "/monitor/analytics/ask/query"
        question = {"question": "Show status", **selection}
        generated = Generation(ok=True, lang="original board")
        layout = [{"op": "remove", "target": "status"}]
        params = {"status": "open"}

        def post(url, body):
            response = self.client.post(url, body, content_type="application/json", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        with (
            patch("apps.moab.integrations.generate", return_value=generated),
            patch("apps.moab.integrations.payload", return_value={"shape": "board", "lang": generated.lang}),
            patch("apps.moab.integrations.steer", return_value=Steered(
                "steered", "Updated board", accepted=params, layout=layout, generation=generated,
            )),
            patch("apps.moab.query_views._render", return_value=(
                generated, {"shape": "board", "lang": "edited board", "controls": {"params": params}}, params,
            )) as render,
        ):
            original = post(ask_url, question)
            binding = {"answer": original["feedback_token"]}
            post(ask_url, {"question": "Filter and remove the status widget", "steer": binding, **selection})
            key = SavedBoardState.objects.get(owner_sub=sub).key
            pin = Pin.objects.create(owner_sub=sub, spec_key=key, title="Status", kind=Pin.INTEGRATION)
            boards.save_board_state(sub, "other board", params, layout)

            edited = post(ask_url, question)
            self.assertEqual(edited["lang"], "edited board")
            self.assertEqual(render.call_args.kwargs, {"params": params, "layout": layout})

            post("/monitor/analytics/ask/clear", binding)
            render.reset_mock()
            reopened = post(ask_url, question)
            self.assertEqual(reopened["lang"], original["lang"])
            render.assert_not_called()

        self.assertFalse(SavedBoardState.objects.filter(owner_sub=sub, key=key).exists())
        self.assertEqual(boards.board_state(sub, "other board"), (params, layout))
        self.assertTrue(Pin.objects.filter(pk=pin.pk).exists())
        self.assertEqual(SelectedContext.objects.values().get(), context_before)

    def test_a_document_context_reopens_after_login(self):
        stored = upload(str(self.owner.pk), "notes.csv", b"name,total\nA,1\n")
        key = key_of(stored.pk)
        self.assertEqual(self.post_context([key]).json(), {"sources": [key]})
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board(), key)

    def test_another_viewer_does_not_inherit_the_context(self):
        self.post_context(["homeassistant"])
        other = member(self.owner, self.world.acme, "context-viewer@example.test", (self.world.north, "agora.site_user"))
        self.client.force_login(other)
        self.assert_open(self.open_board())
        self.assertFalse(SelectedContext.objects.filter(owner_sub=str(other.pk)).exists())
        self.assertEqual(self.post_context(["homeassistant"]).status_code, 400)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board(), "homeassistant")

    def test_unknown_and_mixed_sources_are_rejected(self):
        self.post_context(["homeassistant"])
        for sources in (["nope"], ["homeassistant", "abos"], "homeassistant", [""], ["x" * 65]):
            response = self.post_context(sources)
            self.assertEqual(response.status_code, 400, sources)
        self.assertEqual(SelectedContext.objects.get().sources, ["homeassistant"])
        self.assertEqual(self.client.get(CONTEXT, HTTP_HOST=HOST).status_code, 405)
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.assertEqual(self.client.post(CONTEXT, {"sources": ["abos"]}, content_type="application/json", HTTP_HOST=HOST).status_code, 302)

    def test_a_source_the_viewer_can_no_longer_open_falls_back_to_abos(self):
        self.post_context(["homeassistant"])
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = false WHERE integration_key = 'homeassistant'")
        self.assert_open(self.open_board())
        self.assertEqual(SelectedContext.objects.get().sources, ["homeassistant"])
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'homeassistant'")
        self.assert_open(self.open_board(), "homeassistant")

    def test_rapid_selections_reopen_on_a_fresh_board_in_selection_order(self):
        # shell.js posts one save at a time. This runs that writer with the later response arriving first
        # whenever two saves are in flight, then replays the committed sources and reopens the board.
        if which("node") is None:
            self.skipTest("node is required to run the context writer")
        script = Path(__file__).resolve().parent / "context_writer_race.mjs"
        env = os.environ.copy()
        env.pop("FORCE_COLOR", None)
        env.pop("NO_COLOR", None)
        completed = subprocess.run(["node", str(script)], check=True, capture_output=True, text=True, env=env)
        saved = json.loads(completed.stdout)
        self.assertEqual(saved["ordering"], [["homeassistant"], ["abos"]])
        self.assertEqual(saved["failedOlder"], [["github"], ["abos"]])
        for sources in saved["ordering"]:
            self.assertEqual(self.post_context(sources).status_code, 200, sources)
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board())
        with connection.cursor() as cursor:
            cursor.execute("UPDATE collector_integration SET enabled = true WHERE integration_key = 'github'")
        ready = [
            {"key": "homeassistant", "description": "Test integration"},
            {"key": "github", "description": "Test integration"},
        ]
        with patch("apps.moab.integrations.available", return_value=ready):
            for sources in saved["failedOlder"]:
                self.assertEqual(self.post_context(sources).status_code, 200, sources)
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board())
        # The writer sends the later selection on the way out, then the earlier response can still arrive.
        issued = saved["leftWhileSaving"]
        self.assertEqual([body["sources"] for body in issued], [["homeassistant"], ["abos"]])
        self.assertGreater(issued[1]["seq"], issued[0]["seq"])
        self.assertEqual(self.post_context(issued[1]["sources"], seq=issued[1]["seq"]).json(), {"sources": ["abos"]})
        self.assertEqual(self.post_context(issued[0]["sources"], seq=issued[0]["seq"]).json(), {"sources": ["abos"]})
        self.assertEqual(saved["signedOutWhileSaving"][1]["sources"], ["abos"])
        self.assertGreater(saved["signedOutWhileSaving"][1]["seq"], saved["signedOutWhileSaving"][0]["seq"])
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board())
        # One selection, already on the wire. Logout and a board link wait for it; pagehide resends it.
        single = saved["singleSaveWhileLeaving"]
        self.assertEqual(single["signOut"]["sources"], ["homeassistant"])
        self.assertEqual(single["navigate"]["sources"], ["homeassistant"])
        self.assertFalse(single["signOut"]["keepalive"])
        self.assertFalse(single["navigate"]["keepalive"])
        self.assertEqual(single["pagehide"]["sources"], ["homeassistant"])
        self.assertTrue(single["pagehide"]["keepalive"])
        self.assertGreater(single["signOut"]["seq"], 0)
        self.assertGreater(single["pagehide"]["seq"], 0)
        SelectedContext.objects.filter(owner_sub=str(self.owner.pk)).delete()
        kept = single["signOut"]
        self.assertEqual(self.post_context(kept["sources"], seq=kept["seq"]).json(), {"sources": ["homeassistant"]})
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board(), "homeassistant")
        self.assert_open(self.open_board("/monitor/analytics/ask/"), "homeassistant")

    def test_an_older_save_does_not_replace_the_selection_made_while_leaving(self):
        self.assertEqual(self.post_context(["abos"], seq=20).json(), {"sources": ["abos"]})
        stale = self.post_context(["homeassistant"], seq=10)
        self.assertEqual(stale.status_code, 200)
        self.assertEqual(stale.json(), {"sources": ["abos"]})
        self.assertEqual(SelectedContext.objects.get().revision, 20)
        # A save that never carried an order is older than one that did, and a later order still replaces it.
        self.assertEqual(self.post_context(["homeassistant"]).json(), {"sources": ["abos"]})
        self.assertEqual(self.post_context(["homeassistant"], seq=30).json(), {"sources": ["homeassistant"]})
        self.client.post("/logout/", HTTP_HOST=HOST)
        self.client.force_login(self.owner)
        self.assert_open(self.open_board(), "homeassistant")

    def test_a_bad_sequence_is_rejected(self):
        self.post_context(["homeassistant"])
        for seq in (-1, True, 1.5, "10", None):
            self.assertEqual(self.post_context(["abos"], seq=seq).status_code, 400, seq)
        self.assertEqual(SelectedContext.objects.get().sources, ["homeassistant"])
        self.assertEqual(SelectedContext.objects.get().revision, 0)


@skipUnless(find_spec("playwright"), "Playwright is required for the browser regression")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class SelectedContextBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    """Rapid scope clicks on the real page. A later save must be what a fresh board reopens."""

    def setUp(self):
        super().setUp()
        self.world = World()
        call_command("seed_collector_config", org_node_id=self.world.acme_root.pk, verbosity=0)
        with connections[settings.AGORA_DB_ALIAS].cursor() as cursor:
            cursor.execute(
                "UPDATE collector_integration SET enabled = true WHERE integration_key IN ('homeassistant', 'github')",
            )
        ready = [
            {"key": "homeassistant", "description": "Test integration"},
            {"key": "github", "description": "Test integration"},
        ]
        self.enterContext(patch("apps.moab.integrations.available", return_value=ready))
        self.client.force_login(self.world.olive)

    def tearDown(self):
        # This table lives in moab_local, which the test flush does not empty, so a committed row would leak into the next run.
        SelectedContext.objects.filter(owner_sub=str(self.world.olive.pk)).delete()
        super().tearDown()

    def open_analytics(self, playwright):
        from playwright.sync_api import expect

        session = self.client.cookies[settings.SESSION_COOKIE_NAME]
        browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
        page = browser.new_page()
        page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
        pending = []

        def hold(route):
            if route.request.method != "POST":
                route.continue_()
                return
            pending.append(route)

        page.route("**/monitor/analytics/context", hold)
        page.goto(f"{self.live_server_url}/monitor/analytics/")
        page.wait_for_timeout(300)
        self.assertEqual(pending, [])
        return browser, page, pending, expect

    def wait_posts(self, page, pending, count):
        waited = 0
        while len(pending) < count and waited < 3000:
            page.wait_for_timeout(50)
            waited += 50
        return len(pending)

    def complete(self, route):
        response = route.fetch()
        route.fulfill(response=response)
        self.assertLess(response.status, 400)
        return response.status

    def test_a_slow_earlier_selection_does_not_replace_the_later_one(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                page.locator("#open-scope").click()
                page.locator("#selector-integrations [data-key='homeassistant']").click()
                self.assertEqual(self.wait_posts(page, pending, 1), 1)
                page.locator("#scope-baseline").click()
                page.wait_for_timeout(300)
                if len(pending) >= 2:
                    # The later ABOS save is already on the wire. Deliver it first, then the earlier one.
                    self.complete(pending[1])
                    self.complete(pending[0])
                else:
                    self.complete(pending[0])
                    self.assertEqual(self.wait_posts(page, pending, 2), 2)
                    self.complete(pending[1])
                page.wait_for_timeout(200)
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("ABOS")
                expect(page.locator("#scope-baseline")).to_have_attribute("aria-pressed", "true")
                expect(page.locator("#selector-integrations [data-key='homeassistant']")).to_have_attribute("aria-pressed", "false")
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["abos"])

    def test_a_failed_earlier_save_does_not_drop_the_later_selection(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                page.locator("#open-scope").click()
                page.locator("#selector-integrations [data-key='homeassistant']").click()
                self.assertEqual(self.wait_posts(page, pending, 1), 1)
                page.locator("#selector-integrations [data-key='github']").click()
                page.wait_for_timeout(300)
                if len(pending) >= 2:
                    pending[0].fulfill(status=500, content_type="application/json", body="{}")
                    self.complete(pending[1])
                else:
                    pending[0].fulfill(status=500, content_type="application/json", body="{}")
                    self.assertEqual(self.wait_posts(page, pending, 2), 2)
                    self.complete(pending[1])
                page.wait_for_timeout(200)
                sent = len(pending)
                page.locator("#scope-baseline").click()
                page.wait_for_timeout(300)
                self.assertGreater(len(pending), sent)
                self.complete(pending[-1])
                page.wait_for_timeout(200)
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                expect(page.locator("#context-tiles .ctx-tile")).to_have_count(1)
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("ABOS")
                expect(page.locator("#scope-baseline")).to_have_attribute("aria-pressed", "true")
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["abos"])

    def test_leaving_with_a_save_in_flight_reopens_the_latest_selection(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                self.queue_abos_over_home_assistant(page, pending)
                page.locator(".shell-account > summary").click()
                account = page.locator(".shell-account").get_by_role("link", name="Account", exact=True)
                account_url = account.get_attribute("href")
                account.click(no_wait_after=True)
                self.assertEqual(self.wait_posts(page, pending, 2), 2)
                self.assert_leave_order(pending)
                # The earlier Home Assistant save is delivered after ABOS. It must not be what comes back.
                self.commit_newest_first(pending)
                page.wait_for_url(f"{self.live_server_url}{account_url}")
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                self.expect_abos(page, expect)
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["abos"])

    def test_signing_out_while_the_only_save_is_pending_reopens_it(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                self.select_home_assistant(page, pending)
                page.locator(".shell-account > summary").click()
                page.locator("form[action='/logout/'] button").click(no_wait_after=True)
                page.wait_for_timeout(300)
                self.assertEqual(len(pending), 1)
                self.assertEqual(json.loads(pending[0].request.post_data)["sources"], ["homeassistant"])
                self.assertIn("/monitor/analytics", page.url)
                self.complete(pending[0])
                page.wait_for_url("**/login/**")
                page.locator("input[name=email]").fill(self.world.olive.email)
                page.locator("input[name=password]").fill(PASSWORD)
                page.locator("form.login button[type=submit]").click()
                page.wait_for_function("() => location.pathname === '/'")
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                self.expect_home_assistant(page, expect)
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["homeassistant"])

    def test_opening_the_board_while_the_only_save_is_pending_reopens_it(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                self.select_home_assistant(page, pending)
                page.locator("a.shell-link[href='/monitor/analytics/']").click(no_wait_after=True)
                page.wait_for_timeout(300)
                self.assertEqual(len(pending), 1)
                self.assertEqual(json.loads(pending[0].request.post_data)["sources"], ["homeassistant"])
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("Home Assistant")
                with page.expect_navigation():
                    self.complete(pending[0])
                self.expect_home_assistant(page, expect)
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["homeassistant"])

    def test_signing_out_with_a_save_in_flight_reopens_the_latest_selection(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                self.queue_abos_over_home_assistant(page, pending)
                page.locator(".shell-account > summary").click()
                page.locator("form[action='/logout/'] button").click(no_wait_after=True)
                self.assertEqual(self.wait_posts(page, pending, 2), 2)
                self.assert_leave_order(pending)
                self.assertIn("/monitor/analytics", page.url)
                self.commit_newest_first(pending)
                page.wait_for_url("**/login/**")
                page.locator("input[name=email]").fill(self.world.olive.email)
                page.locator("input[name=password]").fill(PASSWORD)
                page.locator("form.login button[type=submit]").click()
                page.wait_for_function("() => location.pathname === '/'")
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                self.expect_abos(page, expect)
            finally:
                browser.close()
        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["abos"])

    def test_switch_drops_steering_and_clear_keeps_github_after_reload_and_login(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser, page, pending, expect = self.open_analytics(playwright)
            try:
                self.select_home_assistant(page, pending)
                self.complete(pending[0])
                asks = []

                def answer(route):
                    asks.append(route.request.post_data_json)
                    if "steer" in asks[-1]:
                        route.fulfill(json={"steer": {"status": "read", "reply": "Board state"}})
                    else:
                        route.fulfill(json={"shape": "board", "lang": "test", "feedback_token": "answer"})

                page.route("**/ask/query", answer)
                page.route("**/ask/clear", lambda route: route.fulfill(json={"cleared": True}))
                page.evaluate("""() => {
                    window.MoabCanvas.mount = (canvas) => { canvas.textContent = "Test board"; };
                }""")
                question = page.locator("#question")
                question.fill("First question")
                question.press("Enter")
                expect(page.get_by_text("Test board", exact=True)).to_be_visible()
                question.fill("What is filtered?")
                question.press("Enter")
                expect(page.get_by_text("Board state", exact=True)).to_be_visible()
                self.assertEqual(asks[1]["steer"]["answer"], "answer")

                page.locator("#open-scope").click()
                page.locator("#scope-baseline").click()
                page.locator("#selector-integrations [data-key='github']").click()
                page.locator("#scope-card button[aria-label='Back to Analytics']").click()
                question.fill("Show status")
                question.press("Enter")
                expect(page.get_by_text("Test board", exact=True)).to_have_count(2)
                self.assertEqual(asks[2]["integration"], "github")
                self.assertNotIn("steer", asks[2])
                self.assertEqual(self.wait_posts(page, pending, 2), 2)
                self.complete(pending[1])
                self.assertEqual(self.wait_posts(page, pending, 3), 3)
                self.assertEqual(pending[2].request.post_data_json["sources"], ["github"])
                self.complete(pending[2])

                with page.expect_request("**/ask/clear") as cleared:
                    page.locator("#clear-board").click()
                self.assertEqual(cleared.value.post_data_json["answer"], "answer")
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("GitHub")
                expect(page.locator("#thread .msg")).to_have_count(0)
                question.fill("Show status")
                question.press("Enter")
                expect(page.get_by_text("Test board", exact=True)).to_have_count(1)
                self.assertEqual(asks[3]["integration"], "github")
                self.assertNotIn("steer", asks[3])
                page.reload()
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("GitHub")

                page.locator(".shell-account > summary").click()
                page.locator("form[action='/logout/'] button").click()
                page.wait_for_url("**/login/**")
                page.locator("input[name=email]").fill(self.world.olive.email)
                page.locator("input[name=password]").fill(PASSWORD)
                page.locator("form.login button[type=submit]").click()
                page.wait_for_function("() => location.pathname === '/'")
                page.goto(f"{self.live_server_url}/monitor/analytics/")
                expect(page.locator("#context-tiles .ctx-label")).to_have_text("GitHub")
                self.assertEqual(len(pending), 3)
            finally:
                browser.close()

        self.assertEqual(SelectedContext.objects.get(owner_sub=str(self.world.olive.pk)).sources, ["github"])

    def select_home_assistant(self, page, pending):
        page.locator("#open-scope").click()
        page.locator("#selector-integrations [data-key='homeassistant']").click()
        self.assertEqual(self.wait_posts(page, pending, 1), 1)
        page.locator("#scope-card button[aria-label='Back to Analytics']").click()

    def queue_abos_over_home_assistant(self, page, pending):
        page.locator("#open-scope").click()
        page.locator("#selector-integrations [data-key='homeassistant']").click()
        self.assertEqual(self.wait_posts(page, pending, 1), 1)
        page.locator("#scope-baseline").click()
        page.wait_for_timeout(200)
        self.assertEqual(len(pending), 1)
        page.locator("#scope-card button[aria-label='Back to Analytics']").click()

    def assert_leave_order(self, pending):
        earlier = json.loads(pending[0].request.post_data)
        later = json.loads(pending[1].request.post_data)
        self.assertEqual(earlier["sources"], ["homeassistant"])
        self.assertEqual(later["sources"], ["abos"])
        self.assertGreater(later["seq"], earlier["seq"])

    def commit_newest_first(self, pending):
        # Fetch runs the request on the server before the browser is allowed to navigate or sign out.
        newer = pending[1].fetch()
        older = pending[0].fetch()
        self.assertLess(newer.status, 400)
        self.assertLess(older.status, 400)
        pending[1].fulfill(response=newer)
        pending[0].fulfill(response=older)

    def expect_abos(self, page, expect):
        expect(page.locator("#context-tiles .ctx-label")).to_have_text("ABOS")
        expect(page.locator("#scope-baseline")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#selector-integrations [data-key='homeassistant']")).to_have_attribute("aria-pressed", "false")

    def expect_home_assistant(self, page, expect):
        expect(page.locator("#context-tiles .ctx-label")).to_have_text("Home Assistant")
        expect(page.locator("#scope-baseline")).to_have_attribute("aria-pressed", "false")
        expect(page.locator("#selector-integrations [data-key='homeassistant']")).to_have_attribute("aria-pressed", "true")
