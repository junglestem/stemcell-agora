"""Clear drops the saved board state the next identical question would redraw, and leaves the selected context."""
import json
import os
import subprocess
import time
from io import StringIO
from pathlib import Path
from shutil import which
from unittest.mock import patch

from django.core import signing
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings

from apps.moab.boards import services
from apps.moab.boards.models import Pin
from apps.moab.integrations.generation import Generation
from apps.moab.integrations.query import Query
from apps.moab.integrations.steering import Steered
from apps.moab.models import SavedBoardState, SelectedContext
from apps.moab.query_views import BOARD_REF_SALT, CLEAR_BOARD_LIMIT, CLEAR_BODY_BYTES, SALT, _board_identity
from config.testkit import PASSWORD, World

HOST = "agora.junglestem.jstem.io"
ASK = "/monitor/analytics/ask/query"
CLEAR = "/monitor/analytics/ask/clear"
CONTEXT = "/monitor/analytics/context"
LANG = 'root = Dashboard([section])\nsection = Section("Nodes", [row])\n'
QUERY = Query(id="hosts", entity="node", select=("name",))
FILTERED = {"filters": {"hosts": {"name": "a"}}}
LAYOUT = [{"op": "remove", "id": "donut"}]


def fresh():
    return Generation(ok=True, lang=LANG, summary="Nodes", queries=[QUERY])


def fake_payload(generation, scope):
    params = getattr(generation, "applied_params", None)
    rows = [{"name": "a"}] if params else [{"name": "a"}, {"name": "b"}]
    body = {
        "shape": "board", "source": "integration", "lang": generation.lang, "title": "Home Assistant",
        "datasets": {"hosts": {"rows": rows}},
    }
    words = getattr(generation, "layout_words", None)
    if words:
        body["board_state"] = {"layout": words, "note": ""}
    return body


def fake_rerun(key, raw_queries, lang, summary, params, scope, layout=None, board=False):
    gen = fresh()
    if params or layout:
        gen.applied_params = params or {}
        if layout:
            gen.layout_words = ["Removed Donut"]
    return gen, params or {}


def fake_steer(utterance, key, raw_queries, lang, summary, params, layout, scope):
    gen = fresh()
    gen.applied_params = FILTERED
    gen.layout_words = ["Removed Donut"]
    return Steered(
        "steered", reply="Showing only name: a", changes=["Showing only name: a"],
        generation=gen, accepted=dict(FILTERED), layout=list(LAYOUT),
    )


@override_settings(ALLOWED_HOSTS=[HOST])
class ClearBoardTests(TestCase):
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
        ready = [{"key": "homeassistant", "description": "Test integration"}]
        self.enterContext(patch("apps.moab.integrations.available", return_value=ready))
        self.enterContext(patch("apps.moab.query_views.integrations.generate", return_value=fresh()))
        self.enterContext(patch("apps.moab.query_views.integrations.payload", side_effect=fake_payload))
        self.enterContext(patch("apps.moab.query_views.integrations.rerun", side_effect=fake_rerun))
        self.enterContext(patch("apps.moab.query_views.integrations.steer", side_effect=fake_steer))

    def ask(self, **extra):
        body = {"question": "Show nodes", "integration": "homeassistant", "interaction": "board-1", **extra}
        return self.client.post(ASK, body, content_type="application/json", HTTP_HOST=HOST)

    def clear(self, boards, write_seq=None):
        body = {"boards": boards}
        if write_seq is not None:
            body["write_seq"] = write_seq
        return self.client.post(CLEAR, body, content_type="application/json", HTTP_HOST=HOST)

    def test_the_board_offers_clear_of_saved_state(self):
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        self.assertContains(page, 'data-clear="/monitor/analytics/ask/clear"')
        self.assertContains(page, f'data-clear-limit="{CLEAR_BOARD_LIMIT}"')
        self.assertContains(page, f'data-clear-bytes="{CLEAR_BODY_BYTES}"')

    def test_steer_then_clear_then_reask_draws_the_unsteered_board(self):
        self.assertEqual(self.client.post(CONTEXT, {"sources": ["homeassistant"]}, content_type="application/json", HTTP_HOST=HOST).status_code, 200)
        first = self.ask()
        self.assertEqual(first.status_code, 200, first.content)
        payload = first.json()
        self.assertEqual(payload["datasets"]["hosts"]["rows"], [{"name": "a"}, {"name": "b"}])
        token = payload["feedback_token"]
        steered = self.ask(steer={"answer": token, "interaction": "board-1"})
        self.assertEqual(steered.status_code, 200, steered.content)
        self.assertEqual(steered.json()["steer"]["status"], "steered")
        self.assertEqual(steered.json()["datasets"]["hosts"]["rows"], [{"name": "a"}])
        owner = str(self.owner.pk)
        kept = SavedBoardState.objects.get(owner_sub=owner)
        self.assertEqual(kept.params, FILTERED)
        self.assertEqual(kept.layout, LAYOUT)
        services.save_board_state(owner, "other-board", {"period": {"hosts": "today"}}, [])
        services.save_board_state("someone-else", kept.key, FILTERED, LAYOUT)
        carried = self.ask()
        self.assertEqual(carried.json()["datasets"]["hosts"]["rows"], [{"name": "a"}])
        self.assertEqual(carried.json()["controls"]["params"], FILTERED)
        self.assertEqual(carried.json()["board_state"]["layout"], ["Removed Donut"])
        spec = signing.loads(token, salt=SALT)["spec"]
        foreign = signing.dumps(
            {"sub": "someone-else", "interaction": "board-1", "spec": spec, "question": "Show nodes"},
            salt=SALT, compress=True,
        )
        ignored = self.clear([{"answer": foreign, "interaction": "board-1"}])
        self.assertEqual(ignored.json(), {"cleared": 0})
        self.assertEqual(self.clear(["nope"]).status_code, 400)
        self.assertEqual(services.board_state(owner, kept.key), (FILTERED, LAYOUT))
        dropped = self.clear([{"answer": token, "interaction": "board-1"}])
        self.assertEqual(dropped.json(), {"cleared": 1})
        self.assertEqual(services.board_state(owner, kept.key), ({}, []))
        self.assertEqual(services.board_state(owner, "other-board"), ({"period": {"hosts": "today"}}, []))
        self.assertEqual(services.board_state("someone-else", kept.key), (FILTERED, LAYOUT))
        self.assertEqual(SelectedContext.objects.get(owner_sub=owner).sources, ["homeassistant"])
        self.client.post("/logout/", HTTP_HOST=HOST)
        logged = self.client.post(
            "/login/",
            {"email": self.owner.email, "password": PASSWORD, "next": "/monitor/analytics/"},
            HTTP_HOST=HOST,
        )
        self.assertEqual(logged["Location"], "/monitor/analytics/")
        page = self.client.get("/monitor/analytics/", HTTP_HOST=HOST)
        selected = [tile["key"] for tile in page.context["selector"]["integrations"] if tile["selected"]]
        self.assertEqual(selected, ["homeassistant"])
        self.assertFalse(page.context["scope_baseline"])
        fresh_answer = self.ask()
        self.assertEqual(fresh_answer.json()["datasets"]["hosts"]["rows"], [{"name": "a"}, {"name": "b"}])
        self.assertNotIn("controls", fresh_answer.json())
        self.assertNotIn("board_state", fresh_answer.json())
        self.assertEqual(services.board_state(owner, _board_identity(spec)), ({}, []))

    def test_clearing_a_pinned_board_drops_its_state_and_keeps_the_pin(self):
        spec = {"keys": "homeassistant", "queries": [QUERY.describe()], "lang": LANG, "summary": "Nodes"}
        pin = Pin.objects.create(
            owner_sub=str(self.owner.pk), title="Nodes", kind=Pin.INTEGRATION, spec=spec, spec_key="pinned-nodes",
        )
        key = _board_identity(spec)
        services.save_board_state(str(self.owner.pk), key, FILTERED, LAYOUT)
        dropped = self.clear([{"pin": pin.pk}])
        self.assertEqual(dropped.json(), {"cleared": 1})
        self.assertEqual(services.board_state(str(self.owner.pk), key), ({}, []))
        self.assertTrue(Pin.objects.filter(pk=pin.pk).exists())

    def test_clear_posts_the_drawn_boards_and_leaves_the_selection(self):
        if which("node") is None:
            self.skipTest("node is required to run the clear writer")
        script = Path(__file__).resolve().parent / "clear_board.mjs"
        env = os.environ.copy()
        env.pop("FORCE_COLOR", None)
        env.pop("NO_COLOR", None)
        completed = subprocess.run(["node", str(script)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        saved = json.loads(completed.stdout)
        self.assertEqual(saved["clearedBoards"], ["ref-signed-a", "ref-signed-b"])
        self.assertTrue(saved["steerSeqs"])
        self.assertTrue(all(saved["clearSeq"] > seq for seq in saved["steerSeqs"]))
        self.assertEqual(saved["contextPosts"], 0)
        self.assertEqual(saved["selection"], ["homeassistant"])
        self.assertTrue(saved["keepalive"])
        self.assertTrue(saved["askedWhileClearing"])

    def _steered_board(self):
        first = self.ask()
        self.assertEqual(first.status_code, 200, first.content)
        token = first.json()["feedback_token"]
        ref = first.json()["board_ref"]
        owner = str(self.owner.pk)
        key = _board_identity(signing.loads(token, salt=SALT)["spec"])
        steered = self.ask(steer={"answer": token, "interaction": "board-1"}, write_seq=3)
        self.assertEqual(steered.status_code, 200, steered.content)
        self.assertEqual(services.board_state(owner, key), (FILTERED, LAYOUT))
        return owner, key, token, ref

    def test_a_delayed_steer_does_not_restore_cleared_state(self):
        first = self.ask()
        token = first.json()["feedback_token"]
        ref = first.json()["board_ref"]
        owner = str(self.owner.pk)
        key = _board_identity(signing.loads(token, salt=SALT)["spec"])

        def clear_while_steering(*args, **kwargs):
            dropped = self.clear([{"board": ref}], write_seq=6)
            self.assertEqual(dropped.status_code, 200, dropped.content)
            self.assertEqual(dropped.json()["cleared"], 0)
            return fake_steer(*args, **kwargs)

        with patch("apps.moab.query_views.integrations.steer", side_effect=clear_while_steering):
            steered = self.ask(steer={"answer": token, "interaction": "board-1"}, write_seq=5)
        self.assertEqual(steered.status_code, 200, steered.content)
        self.assertEqual(steered.json()["steer"]["status"], "steered")
        self.assertEqual(services.board_state(owner, key), ({}, []))
        self.assertEqual(SavedBoardState.objects.get(owner_sub=owner, key=key).revision, 6)

    def test_a_delayed_filter_change_does_not_restore_cleared_state(self):
        owner, key, token, ref = self._steered_board()

        def clear_while_rerunning(*args, **kwargs):
            dropped = self.clear([{"board": ref}], write_seq=8)
            self.assertEqual(dropped.json()["cleared"], 1)
            generation, accepted = fake_rerun(*args, **kwargs)
            generation.integration = object()
            return generation, accepted

        with patch("apps.moab.query_views.integrations.rerun", side_effect=clear_while_rerunning):
            changed = self.client.post(
                "/monitor/analytics/rerun",
                {
                    "answer": token, "interaction": "board-1", "write_seq": 4,
                    "params": {"filters": {"hosts": {"name": "z"}}},
                },
                content_type="application/json", HTTP_HOST=HOST,
            )
        self.assertEqual(changed.status_code, 200, changed.content)
        self.assertEqual(services.board_state(owner, key), ({}, []))
        self.assertEqual(SavedBoardState.objects.get(owner_sub=owner, key=key).revision, 8)

    def test_clear_still_drops_a_board_after_the_answer_handle_expires(self):
        owner, key, token, ref = self._steered_board()
        foreign = signing.dumps({"sub": "someone-else", "key": key}, salt=BOARD_REF_SALT)
        later = time.time() + 7200
        with patch("django.core.signing.time.time", return_value=later):
            expired = self.clear([{"answer": token, "interaction": "board-1"}])
            self.assertEqual(expired.status_code, 200, expired.content)
            self.assertEqual(expired.json()["cleared"], 0)
            self.assertEqual(services.board_state(owner, key), (FILTERED, LAYOUT))
            ignored = self.clear([{"board": foreign}], write_seq=4)
            self.assertEqual(ignored.json()["cleared"], 0)
            self.assertEqual(services.board_state(owner, key), (FILTERED, LAYOUT))
            dropped = self.clear([{"board": ref}], write_seq=5)
        self.assertEqual(dropped.status_code, 200, dropped.content)
        self.assertEqual(dropped.json()["cleared"], 1)
        self.assertEqual(services.board_state(owner, key), ({}, []))

    def test_clear_rejects_a_batch_the_endpoint_cannot_read(self):
        owner, key, _token, _ref = self._steered_board()
        rejected = self.clear([{"board": "x"}] * (CLEAR_BOARD_LIMIT + 1))
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(services.board_state(owner, key), (FILTERED, LAYOUT))
        raw = json.dumps({"boards": [{"board": "y" * CLEAR_BODY_BYTES}], "write_seq": 9}).encode()
        self.assertGreater(len(raw), CLEAR_BODY_BYTES)
        oversized = self.client.post(CLEAR, raw, content_type="application/json", HTTP_HOST=HOST)
        self.assertEqual(oversized.status_code, 400)
        self.assertEqual(services.board_state(owner, key), (FILTERED, LAYOUT))

    def test_clear_posts_within_the_server_limits_and_a_failure_is_not_success(self):
        if which("node") is None:
            self.skipTest("node is required to run the clear writer")
        script = Path(__file__).resolve().parent / "clear_board_followups.mjs"
        env = os.environ.copy()
        env.pop("FORCE_COLOR", None)
        env.pop("NO_COLOR", None)
        completed = subprocess.run(["node", str(script)], check=False, capture_output=True, text=True, env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        saved = json.loads(completed.stdout)
        self.assertEqual(saved["counted"]["sizes"], [2, 1])
        self.assertTrue(all(size <= 2 for size in saved["counted"]["sizes"]))
        self.assertTrue(all(nbytes <= saved["counted"]["byteBudget"] for nbytes in saved["counted"]["bytes"]))
        self.assertTrue(saved["counted"]["questionAfter"])
        self.assertGreater(saved["counted"]["removed"], 0)
        self.assertEqual(saved["split"]["sizes"], [1, 1])
        self.assertTrue(all(nbytes <= saved["split"]["byteBudget"] for nbytes in saved["split"]["bytes"]))
        self.assertEqual(saved["failure"]["posts"], 1)
        self.assertGreater(saved["failure"]["remaining"], 0)
        self.assertIn("could not be cleared", saved["failure"]["status"])
        self.assertFalse(saved["failure"]["questionAfter"])
        self.assertEqual(saved["delayed"]["adopted"], 0)
        self.assertEqual(saved["delayed"]["cleared"], ["ref-a"])
        self.assertGreater(saved["delayed"]["clearSeq"], saved["delayed"]["steerSeq"])
