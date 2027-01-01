"""Pin open and public share follow the live Analytics ask (#391, #392).

The sibling this follows is the websites ask in ``test_door`` plus the pin reopen in
``test_profiles`` and the opt-in share in ``test_shared_pin``. Those cover a hand-built
pin or a pin open with no public GET. This one creates the pin the ask control creates
(``pin_create`` → ``fixed_spec``) and then opens it and shares it.
"""
import json
from contextlib import ExitStack
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from django.db import connections
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.commondata.services import assign_integration_department, configure_disabled_integration
from apps.moab.boards.models import Pin, PinnedViewShare
from apps.moab.composer_client import Completion

HOST = "agora.junglestem.jstem.io"
LANG = (
    'root = Stack([t, d])\n'
    't = SectionTitle("Websites that are up")\n'
    'd = DataTable("Up", "status", ["site", "state"])\n'
)
# The assisted ask (#310) keeps the records first and appends the chart. That order is accepted on
# the ask and refused when a stored pin is re-checked with the literal composition rules (#391, #392).
ASSISTED_LANG = (
    'root = Stack([t, d, c])\n'
    't = SectionTitle("Websites that are up")\n'
    'd = DataTable("Up", "status", ["site", "state"])\n'
    'c = BarChart("Sites", "status", "site", "count")\n'
)
POLICY = "/monitor/analytics/smart-board-policy"


@override_settings(ALLOWED_HOSTS=[HOST], COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
class LiveAskPinShareTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from config.testkit import World

        cls.world = World()
        cls.owner = cls.world.olive
        configure_disabled_integration(
            actor=cls.owner, node=cls.world.north, integration_key="websites",
            rbac_domain="operations", target_scope={}, credential_env=None,
        )
        assign_integration_department(
            actor=cls.owner, tenant=cls.world.acme, integration_key="websites", code="operations",
        )

    def setUp(self):
        self.owner_client = Client(HTTP_HOST=HOST)
        self.owner_client.force_login(self.owner)
        self.anonymous = Client(HTTP_HOST=HOST)

    def _rows(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        cursor.fetchall.return_value = [
            ("junglestem-com", now, now, {"state": "up", "latency_ms": 40, "detail": "status 200", "status_code": 200}),
            ("peachcounty-gov", now, now, {"state": "down", "latency_ms": 3000, "detail": "timeout", "status_code": None}),
        ]
        stack = ExitStack()
        stack.enter_context(patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}))
        stack.enter_context(patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}))
        stack.enter_context(patch("apps.commondata.services.transaction"))
        return stack

    def _ask_and_pin(self, lang, interaction):
        reply = {
            "interpretation": "Websites whose HTTP state is up.",
            "queries": [{
                "id": "status",
                "entity": "http_status",
                "select": ["site", "state"],
                "where": [{"field": "up", "op": "eq", "value": True}],
            }],
            "lang": lang,
        }
        with patch(
            "apps.moab.composer_client.complete",
            return_value=Completion(json.dumps(reply), "test/model", 0, 0, 0, None),
        ):
            asked = self.owner_client.post(
                "/monitor/analytics/ask/query",
                {"question": "Show websites that are up", "integration": "websites", "interaction": interaction},
                content_type="application/json",
            )
        self.assertEqual(asked.status_code, 200, asked.content)
        answer = asked.json()
        self.assertEqual(answer["outcome"], "matched", answer)
        self.assertEqual(answer["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        pinned = self.owner_client.post(
            "/monitor/pinned-views/pins",
            {"answer": answer["feedback_token"], "interaction": interaction},
            content_type="application/json",
        )
        self.assertEqual(pinned.status_code, 201, pinned.content)
        pin = Pin.objects.get(pk=pinned.json()["pin"]["id"])
        self.assertEqual(pin.kind, Pin.INTEGRATION)
        self.assertEqual(pin.spec["keys"], ["websites"])
        self.assertEqual(pin.spec["queries"][0]["where"], [{"field": "up", "op": "eq", "value": True}])
        return pin

    def _assert_public_share(self, pin):
        manage = reverse("shell:pin_share", args=[pin.pk])
        enabled = self.owner_client.post(manage, {"action": "enable", "acknowledgement": "yes"}, secure=True)
        self.assertContains(enabled, "Turn off sharing")
        path = urlsplit(enabled.context["url"]).path
        self.assertRegex(path, r"^/s/[A-Za-z0-9_-]{43}/$")
        token = PinnedViewShare.objects.get(pin_id=pin.pk).token
        self.assertEqual(len(token), 43)

        page = self.anonymous.get(path)
        self.assertEqual(page.status_code, 200, page.content)
        self.assertContains(page, "junglestem.com")
        self.assertNotContains(page, "peachcounty.gov")
        self.assertNotContains(page, 'id="ask"')

        self.owner_client.post(manage, {"action": "revoke"})
        revoked = self.anonymous.get(path)
        self.assertEqual(revoked.status_code, 404)
        self.assertEqual(revoked.content, b"This shared view is unavailable.")

    def test_owner_pins_an_up_websites_ask_and_the_public_link_shows_it(self):
        with self._rows():
            pin = self._ask_and_pin(LANG, "board-391")
            opened = self.owner_client.get(f"/monitor/pinned-views/pins/{pin.pk}")
            self.assertEqual(opened.status_code, 200, opened.content)
            body = opened.json()
            self.assertNotIn("error", body)
            self.assertEqual(body["sources"], ["websites"])
            self.assertEqual(body["outcome"], "matched", body)
            self.assertEqual(body["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
            self._assert_public_share(pin)

    def test_assisted_chart_after_the_records_opens_and_shares(self):
        saved = self.owner_client.post(POLICY, {"text": "Prefer a chart after the records.", "department": "operations"})
        self.assertContains(saved, "Saved version")
        with self._rows():
            pin = self._ask_and_pin(ASSISTED_LANG, "board-392")
            self.assertLess(pin.spec["lang"].index("DataTable"), pin.spec["lang"].index("BarChart"))
            opened = self.owner_client.get(f"/monitor/pinned-views/pins/{pin.pk}")
            self.assertEqual(opened.status_code, 200, opened.content)
            body = opened.json()
            self.assertEqual(body["outcome"], "matched", body)
            self.assertEqual(body["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
            self.assertIn("BarChart", body["lang"])
            self._assert_public_share(pin)
