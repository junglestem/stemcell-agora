"""Analytics admission across database sessions and recovery after cancellation."""
import json
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from shutil import which
from threading import Event
from unittest import skipUnless
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection, connections
from django.http import JsonResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from psycopg import sql

from apps.moab import query_views
from config.testkit import RealCommitTestCase, World

OWNER = SimpleNamespace(owner_sub="42")


def binding(summary="Example"):
    spec = {"keys": ["github"], "queries": [], "lang": "", "summary": summary}
    return {"answer": query_views.answer_token(OWNER, spec, summary, "board"), "interaction": "board"}


def rerun(body):
    request = RequestFactory().post("/rerun", body, content_type="application/json")
    request.user = None
    return query_views.rerun(request)


def rendered(*args, **kwargs):
    return SimpleNamespace(ok=True, integration="github"), {"shape": "stack"}, {}


class QueryProtectionTests(TestCase):
    def setUp(self):
        self.enterContext(patch("apps.moab.query_views.scope_for", return_value=OWNER))
        self.enterContext(patch("apps.moab.query_views.boards.board_state", return_value=({}, [])))
        self.enterContext(patch("apps.moab.query_views.console.section_scope", return_value="scope"))

    def test_duplicate_reports_running_while_another_board_can_run(self):
        entered, finish = Event(), Event()
        original = binding()

        def render(spec, *args, **kwargs):
            if spec["summary"] == "Example":
                entered.set()
                if not finish.wait(10):
                    raise AssertionError("test did not release rerun")
            return rendered()

        def first_request():
            try:
                return rerun(original)
            finally:
                connections.close_all()

        with patch("apps.moab.query_views._render", side_effect=render) as execute:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(first_request)
                try:
                    self.assertTrue(entered.wait(10))
                    duplicate = rerun(original)
                    self.assertEqual(duplicate.status_code, 202)
                    self.assertEqual(json.loads(duplicate.content), {"state": "running"})
                    self.assertEqual(execute.call_count, 1)
                    self.assertEqual(rerun(binding("Another board")).status_code, 200)
                finally:
                    finish.set()
                self.assertEqual(first.result().status_code, 200)
            idle = rerun({**original, "status_only": True})
            self.assertEqual(json.loads(idle.content), {"state": "idle"})
            self.assertEqual(execute.call_count, 2)

    def test_postgres_cancels_and_the_same_connection_serves_the_next_request(self):
        original = binding()
        backend_pids = []
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            original_timeout, = cursor.fetchone()

        def render(*args, **kwargs):
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend_pids.append(cursor.fetchone()[0])
                if len(backend_pids) == 1:
                    cursor.execute(sql.SQL("SELECT pg_sleep(5)"))
                cursor.execute("SELECT 42")
                self.assertEqual(cursor.fetchone(), (42,))
            return rendered()

        with patch("apps.moab.query_protection.QUERY_SECONDS", 0.15), patch(
            "apps.moab.query_views._render", side_effect=render,
        ):
            expired = rerun(original)
            self.assertEqual(expired.status_code, 504)
            self.assertEqual(json.loads(expired.content), {
                "state": "timed_out", "error": "The query reached its time limit.",
            })
            self.assertEqual(rerun(original).status_code, 200)
        self.assertEqual(len(set(backend_pids)), 1)
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            self.assertEqual(cursor.fetchone(), (original_timeout,))


@skipUnless(find_spec("playwright") and which("google-chrome"), "Playwright and Chrome exercise the submit control")
@override_settings(ALLOWED_HOSTS=["localhost"], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class QueryProtectionBrowserTests(StaticLiveServerTestCase, RealCommitTestCase):
    def test_submit_control_stays_disabled_during_rerun_and_recovers(self):
        from playwright.sync_api import expect, sync_playwright

        world = World()
        owner = SimpleNamespace(owner_sub=str(world.olive.pk))
        spec = {"keys": ["github"], "queries": [], "lang": "", "summary": "Example"}
        started, finish = Event(), Event()
        self.client.force_login(world.olive)
        session = self.client.cookies[settings.SESSION_COOKIE_NAME]

        def first_answer(request, body, scope):
            return JsonResponse({
                "shape": "board", "lang": "test", "source": "integration",
                "feedback_token": query_views.answer_token(owner, spec, "Example", body["interaction"]),
            })

        def render(*args, **kwargs):
            started.set()
            if not finish.wait(10):
                raise AssertionError("test did not release rerun")
            return rendered()

        with patch("apps.moab.query_views._ask", side_effect=first_answer), patch(
            "apps.moab.query_views._render", side_effect=render,
        ) as execute, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=which("google-chrome"), args=["--no-sandbox"])
            page = browser.new_page()
            page.context.add_cookies([{"name": session.key, "value": session.value, "url": self.live_server_url}])
            page.goto(self.live_server_url + reverse("shell:index"))
            page.wait_for_function("Boolean(window.MoabCanvas && window.MoabShell)")
            page.evaluate("() => { window.MoabCanvas.mount = (_, payload, options) => { window.testRerun = options.rerun; }; }")
            box = page.locator("#question")
            box.fill("Example")
            box.press("Enter")
            page.wait_for_function("typeof window.testRerun === 'function'")
            acknowledged = page.evaluate("""() => {
                const start = performance.now();
                window.testRerun(null);
                const send = document.querySelector("#ask .send");
                return send.disabled ? performance.now() - start : null;
            }""")
            try:
                self.assertIsNotNone(acknowledged)
                self.assertLess(acknowledged, 400)
                self.assertTrue(started.wait(5))
                expect(page.get_by_role("button", name="Query running")).to_be_disabled()
                expect(box).to_be_enabled()
                # A second adapter call sends another HTTP request despite the
                # disabled composer, as a different tab would.
                with page.expect_response(lambda response: response.status == 202) as duplicate:
                    page.evaluate("() => { window.testRerun(null); }")
                self.assertEqual(duplicate.value.json(), {"state": "running"})
                self.assertEqual(execute.call_count, 1)
                expect(page.get_by_role("button", name="Query running")).to_be_disabled()
            finally:
                finish.set()
            expect(page.get_by_role("button", name="Ask", exact=True)).to_be_enabled()
            browser.close()
