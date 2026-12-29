import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import TestCase, override_settings

from apps.commondata.services import assign_integration_department, configure_disabled_integration
from config.testkit import PASSWORD, World, user

AGORA = "agora.junglestem.jstem.io"


@override_settings(ALLOWED_HOSTS=[AGORA])
class DoorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.guest = user("guest@example.test")

    def get(self, path, host=AGORA):
        return self.client.get(path, HTTP_HOST=host)

    def post(self, path, value=None, host=AGORA, **kwargs):
        return self.client.post(path, value or {}, HTTP_HOST=host, **kwargs)

    def sign_in(self):
        return self.post("/login/", {"email": self.world.olive.email, "password": PASSWORD})

    def test_guest_uses_the_single_login_and_retired_routes_are_absent(self):
        for path in ("/", "/monitor/analytics/", "/settings/", "/settings/moab/preferences"):
            response = self.get(path)
            self.assertEqual((response.status_code, response["Location"].split("?")[0]), (302, "/login/"))
        self.assertContains(self.get("/login/"), "Sign in")
        for path in ("/kiosk", "/kiosk/state", "/kiosk/enter", "/kiosk/exit",
                     "/mentalbreak/content/games/snake/index.html", "/arcade/top", "/arcade/score"):
            self.assertEqual(self.get(path).status_code, 404, path)
            self.assertEqual(self.post(path).status_code, 404, path)

    def test_signing_in_opens_the_analytics_board(self):
        self.assertEqual(self.sign_in()["Location"], "/")
        response = self.get("/monitor/analytics/")
        self.assertContains(response, "Analytics")
        self.assertContains(response, "shell-sidebar")

    def test_signed_in_user_without_access_cannot_enter(self):
        self.client.force_login(self.guest)
        self.assertEqual(self.get("/monitor/analytics/").status_code, 403)

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_document_board_reopens_without_a_second_provider_call(self):
        import json
        from unittest.mock import patch

        from apps.moab.composer_client import Completion

        self.sign_in()
        uploaded = self.post("/monitor/analytics/sources/documents/upload", {"file": SimpleUploadedFile("numbers.csv", b"region,total\nNorth,10\n")})
        key = uploaded.json()["uploaded"]["key"]
        interaction = "test-board"
        reply = {
            "interpretation": "Revenue by region.",
            "queries": [{"id": "sales", "entity": "data", "select": ["region", "total"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Revenue by region")\nd = DataTable("Sales", "sales", ["region", "total"])',
        }
        with patch("apps.moab.composer_client.complete", return_value=Completion(
                json.dumps(reply), "test/model", 0, 0, 0, None)) as model:
            answer = self.post("/monitor/analytics/ask/query", {"question": "Show revenue by region.", "integration": key,
                                       "interaction": interaction}, content_type="application/json")
            self.assertEqual(answer.status_code, 200)
            payload = answer.json()
            self.assertIn("sales", payload["datasets"], payload)
            self.assertEqual(payload["datasets"]["sales"]["rows"], [{"region": "North", "total": 10}])
            token = payload["feedback_token"]
            pinned = self.post("/monitor/pinned-views/pins", {"answer": token, "interaction": interaction}, content_type="application/json")
            self.assertEqual(pinned.status_code, 201)
            pin_id = pinned.json()["pin"]["id"]
            self.assertEqual(model.call_count, 1)
            self.assertEqual(self.get(f"/monitor/pinned-views/pins/{pin_id}").json()["datasets"]["sales"]["rows"],
                             [{"region": "North", "total": 10}])
            self.assertEqual(model.call_count, 1)

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_websites_answer_binds_the_signed_in_viewers_operations_grant(self):
        import json
        from unittest.mock import MagicMock, patch

        from django.utils import timezone

        from apps.moab.composer_client import Completion
        from config.testkit import member

        w = self.world
        viewer = member(w.olive, w.acme, "operations@example.test",
                        (w.north, "agora.site_user"), (w.north, "department.operations.view"))
        configure_disabled_integration(actor=w.olive, node=w.north, integration_key="websites", rbac_domain="operations",
                                       target_scope={}, credential_env=None)
        assign_integration_department(actor=w.olive, tenant=w.acme, integration_key="websites", code="operations")
        self.client.force_login(viewer)
        reply = {
            "interpretation": "Website status.",
            "queries": [{"id": "status", "entity": "http_status", "select": ["site", "state"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Website status")\nd = DataTable("Status", "status", ["site", "state"])',
        }
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        now = timezone.now()
        cursor.fetchall.return_value = [("junglestem-com", now, now, {"state": "up"})]
        with (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.commondata.services.transaction") as transaction,
            patch("apps.moab.composer_client.complete", return_value=Completion(
                json.dumps(reply), "test/model", 0, 0, 0, None)),
        ):
            response = self.post("/monitor/analytics/ask/query", {"question": "Which websites are up?", "integration": "websites"},
                                 content_type="application/json")
        payload = response.json()
        self.assertEqual(payload["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        transaction.atomic.assert_called_once_with(using="moab_ro")
        binding, query = cursor.execute.call_args_list
        self.assertIn("app.department_grants", binding.args[0])
        self.assertEqual(json.loads(binding.args[1][0]), {"operations": {"read": [str(w.north.pk)]}})
        statement = query.args[0]
        text = statement if isinstance(statement, str) else statement.as_string(None)
        self.assertIn("public.v_shared_facts", text)
        self.assertEqual(query.args[1][1], [w.north.pk])

    def test_websites_denies_signed_in_viewer_without_operations_read(self):
        from unittest.mock import MagicMock, patch

        from config.testkit import member

        w = self.world
        viewer = member(w.olive, w.acme, "ordinary@example.test", (w.north, "agora.site_user"))
        self.client.force_login(viewer)
        self.assertEqual(self.get("/").status_code, 200)
        connection = MagicMock()
        with (
            patch("apps.moab.read_models.websites.connections", {"moab_ro": connection}),
            patch("apps.commondata.services.connections", {"default": connections["default"], "moab_ro": connection}),
            patch("apps.moab.composer_client.complete") as complete,
        ):
            response = self.post("/monitor/analytics/ask/query", {"question": "Which websites are up?", "integration": "websites"},
                                 content_type="application/json")
        self.assertEqual(response.json()["datasets"], {})
        self.assertTrue(response.json()["refusal_text"])
        complete.assert_not_called()
        connection.cursor.assert_not_called()
