import json
import uuid

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import TestCase, override_settings

from apps.moab import mentalbreak
from apps.moab.leaderboard.models import ScoreEvent
from config.testkit import PASSWORD, World, user

MOAB = "moab.ci.jstem.io"
AGORA = "agora.ci.jstem.io"


@override_settings(MOAB_HOST=MOAB, ALLOWED_HOSTS=[MOAB, AGORA])
class DoorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.guest = user("guest@example.test")

    def get(self, path, host=MOAB):
        return self.client.get(path, HTTP_HOST=host)

    def post(self, path, value=None, host=MOAB, **kwargs):
        return self.client.post(path, value or {}, HTTP_HOST=host, **kwargs)

    def sign_in(self):
        return self.post("/login", {"email": self.world.olive.email, "password": PASSWORD})

    def test_guest_has_no_shell_game_or_score_access(self):
        for path in ("/", "/mentalbreak/content/games/snake/index.html", "/arcade/top", "/arcade/score", "/settings", "/preferences"):
            response = self.get(path)
            self.assertEqual((response.status_code, response["Location"]), (302, "/login"), path)
        posted = self.post("/arcade/score", {"game": "snake", "score": 3, "initials": "ACE"})
        self.assertEqual((posted.status_code, posted["Location"]), (302, "/login"))
        login = self.get("/login")
        self.assertContains(login, 'id="moab-login"')
        self.assertNotContains(login, "kiosk-enter")
        self.assertNotContains(login, "See the demo.")
        for path in ("/kiosk", "/kiosk/state", "/kiosk/enter", "/kiosk/exit"):
            self.assertEqual(self.get(path).status_code, 404, path)
            self.assertEqual(self.post(path).status_code, 404, path)
        session = self.client.session
        session["moab_kiosk"] = True
        session.save()
        self.assertEqual(self.get("/")["Location"], "/login")

    def test_a_signed_in_score_is_the_account_and_the_board_has_no_initials_prompt(self):
        self.sign_in()
        board = self.get("/")
        self.assertNotContains(board, 'id="mb-initials"')
        self.assertNotContains(board, "Enter your initials")
        response = self.client.post(
            "/arcade/score",
            json.dumps({"game": "snake", "score": 3, "result": "", "run": str(uuid.uuid4()), "initials": "ACE"}),
            content_type="application/json",
            HTTP_HOST=MOAB,
        )
        self.assertEqual(response.status_code, 200)
        event = ScoreEvent.objects.get()
        self.assertEqual(event.sub, str(self.world.olive.pk))
        self.assertEqual(event.initials, "")

    def test_signing_in_uses_one_instance_session_and_host_routing_isolated(self):
        self.assertEqual(self.sign_in()["Location"], "/")
        self.assertEqual(self.get("/").status_code, 200)
        self.assertEqual(self.get("/login/").status_code, 404)
        self.assertNotContains(self.get("/login/", host=AGORA), 'id="moab-login"', status_code=302)
        self.assertEqual(self.get("/arcade/top", host=AGORA).status_code, 404)

    def test_signed_in_user_without_access_cannot_enter(self):
        self.client.force_login(self.guest)
        self.assertEqual(self.get("/").status_code, 403)

    def test_frozen_registry_is_rendered_and_game_is_same_origin(self):
        self.sign_in()
        self.post("/preferences", {"values": {"party": True}}, content_type="application/json")
        home = self.get("/")
        for game in mentalbreak.GAMES:
            self.assertContains(home, f'data-key="{game.key}"')
        frame = self.get("/mentalbreak/content/games/snake/index.html")
        self.assertEqual(frame.status_code, 200)
        self.assertEqual(frame["X-Frame-Options"], "SAMEORIGIN")

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_document_board_reopens_without_a_second_provider_call(self):
        import json
        from unittest.mock import patch

        from apps.moab.composer_client import Completion

        self.sign_in()
        uploaded = self.post("/documents", {"file": SimpleUploadedFile("numbers.csv", b"region,total\nNorth,10\n")})
        key = uploaded.json()["uploaded"]["key"]
        interaction = "test-board"
        reply = {
            "interpretation": "Revenue by region.",
            "queries": [{"id": "sales", "entity": "data", "select": ["region", "total"]}],
            "lang": 'root = Stack([t, d])\nt = SectionTitle("Revenue by region")\nd = DataTable("Sales", "sales", ["region", "total"])',
        }
        with patch("apps.moab.composer_client.complete", return_value=Completion(
                json.dumps(reply), "test/model", 0, 0, 0, None)) as model:
            answer = self.post("/ask", {"question": "Show revenue by region.", "integration": key,
                                       "interaction": interaction}, content_type="application/json")
            self.assertEqual(answer.status_code, 200)
            payload = answer.json()
            self.assertIn("sales", payload["datasets"], payload)
            self.assertEqual(payload["datasets"]["sales"]["rows"], [{"region": "North", "total": 10}])
            token = payload["feedback_token"]
            pinned = self.post("/pins", {"answer": token, "interaction": interaction}, content_type="application/json")
            self.assertEqual(pinned.status_code, 201)
            pin_id = pinned.json()["pin"]["id"]
            self.assertEqual(self.get(f"/pins/{pin_id}").json()["datasets"]["sales"]["rows"],
                             [{"region": "North", "total": 10}])
            model.assert_called_once()

    @override_settings(COMPOSER_API_KEY="test-key", COMPOSER_MODEL="test/model")
    def test_websites_answer_binds_the_signed_in_viewers_operations_grant(self):
        import json
        from unittest.mock import MagicMock, patch

        from django.utils import timezone

        from apps.moab.composer_client import Completion
        from config.testkit import member

        w = self.world
        viewer = member(w.olive, w.acme, "operations@example.test",
                        (w.north, "agora.site_user"), (w.north, "agora.right_operations_read"))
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
            response = self.post("/ask", {"question": "Which websites are up?", "integration": "websites"},
                                 content_type="application/json")
        payload = response.json()
        self.assertEqual(payload["datasets"]["status"]["rows"], [{"site": "junglestem.com", "state": "up"}])
        transaction.atomic.assert_called_once_with(using="moab_ro")
        binding, query = cursor.execute.call_args_list
        self.assertIn("app.fact_grants", binding.args[0])
        self.assertIn("set_config('app.public_only', 'false', true)", binding.args[0])
        self.assertEqual(json.loads(binding.args[1][0]), {"operations": {"read": [str(w.north.pk)]}})
        self.assertIn("public.v_shared_facts", query.args[0])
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
            response = self.post("/ask", {"question": "Which websites are up?", "integration": "websites"},
                                 content_type="application/json")
        self.assertEqual(response.json()["datasets"], {})
        self.assertTrue(response.json()["refusal_text"])
        complete.assert_not_called()
        connection.cursor.assert_not_called()
