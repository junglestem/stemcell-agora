"""The Analytics context is one row per viewer, the same owner_sub key as QueryHistory."""
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings

from apps.moab.documents.services import key_of, upload
from apps.moab.models import SelectedContext
from config.testkit import PASSWORD, World, member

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

    def post_context(self, sources):
        return self.client.post(CONTEXT, {"sources": sources}, content_type="application/json", HTTP_HOST=HOST)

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
            self.assertIn('id="scope-baseline" class="src scope-baseline" aria-pressed="false"', html)
            for key in keys:
                if key.startswith("doc-"):
                    self.assertIn(f'data-key="{key}"', html)
                    self.assertIn('aria-pressed="true"', html[html.index(f'data-key="{key}"'):html.index(f'data-key="{key}"') + 500])
                else:
                    start = html.index(f'data-key="{key}"')
                    self.assertIn('aria-pressed="true"', html[start:start + 500])
        else:
            self.assertIn('id="scope-baseline" class="src scope-baseline" aria-current="true" aria-pressed="true"', html)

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
