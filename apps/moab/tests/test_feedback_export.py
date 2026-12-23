"""Signed-in thumbs and miss explanations, and the read-only export the daily docs sweep pulls (#362)."""
from datetime import timedelta
from unittest import mock

from django.core import signing
from django.test import Client, TestCase, override_settings

from apps.moab import feedback_export as export_module
from apps.moab.models import AnswerVote
from apps.moab.query_views import SALT
from config.testkit import World

HOST = "agora.junglestem.jstem.io"
TOKEN = "export-token-fixture"
URL = "/feedback/export"
VOTE_URL = "/monitor/analytics/ask/vote"
QUESTION = "Show the Rome repositories and nothing else"


def handle(user, interaction, question=QUESTION, queries=("repositories",)):
    spec = {"keys": ["github"], "queries": [{"id": query} for query in queries], "lang": "root = NoteCard('hidden')", "summary": ""}
    return signing.dumps(
        {"sub": str(user.pk), "interaction": interaction, "spec": spec, "question": question},
        salt=SALT, compress=True,
    )


def post_vote(client, user, interaction, vote, question=QUESTION, queries=("repositories",), **extra):
    body = {
        "answer": handle(user, interaction, question, queries), "interaction": interaction,
        **({} if vote is None else {"vote": vote}), **extra,
    }
    return client.post(VOTE_URL, body, content_type="application/json", HTTP_HOST=HOST)


def pull(client=None, token=TOKEN, **params):
    client = client or Client()
    extra = {"HTTP_AUTHORIZATION": f"Bearer {token}", "HTTP_HOST": HOST} if token is not None else {"HTTP_HOST": HOST}
    return client.get(URL, params, **extra)


@override_settings(FEEDBACK_EXPORT_TOKEN=TOKEN, ALLOWED_HOSTS=[HOST])
class FeedbackExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive

    def setUp(self):
        self.client.force_login(self.owner)
        self.enterContext(mock.patch("apps.moab.feedback_export.SETTLE_SECONDS", 0))

    def records(self, **params):
        response = pull(**params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_a_signed_in_downvote_records_the_miss_and_exports_it(self):
        sent = post_vote(
            self.client, self.owner, "board-362", "down",
            categories=["data_missing", "wrong_scope"], text="I wanted Rome only",
        )
        self.assertEqual(sent.status_code, 200, sent.content)
        self.assertEqual(sent.json(), {"vote": "down"})
        page = self.records()
        self.assertEqual((page["schema"], page["count"], page["more"]), (1, 1, False))
        record, = page["records"]
        self.assertEqual(record["vote"]["current"], "down")
        self.assertEqual([(event["from"], event["vote"]) for event in record["vote"]["events"]], [("", "down")])
        self.assertEqual(record["miss"]["categories"], ["wrong_scope", "data_missing"])
        self.assertEqual(record["miss"]["explanation"], "I wanted Rome only")
        self.assertEqual(record["interaction"], "board-362")
        self.assertEqual(record["revision"], 2)
        self.assertIsNone(record["cache"])
        self.assertEqual(record["integration"], {
            "key": "github", "queries": ["repositories"], "model": None, "valid": True,
        })
        self.assertEqual(record["answer"]["source"], "integration")
        self.assertEqual(record["answer"]["usage_id"], AnswerVote.objects.get().answer_key)
        self.assertEqual(page["next"], f"{record['changed_at']}_{record['id']}")
        raw = pull().content.decode()
        self.assertNotIn(QUESTION, raw)
        self.assertNotIn("NoteCard", raw)
        self.assertNotIn(self.owner.email, raw)
        self.assertNotIn(str(self.owner.pk), raw)

    def test_an_upvote_exports_with_no_miss(self):
        self.assertEqual(post_vote(self.client, self.owner, "board-up", "up").json()["vote"], "up")
        record, = self.records()["records"]
        self.assertEqual(record["vote"]["current"], "up")
        self.assertEqual(record["miss"], {"categories": [], "explanation": "", "explanations": []})

    def test_a_down_then_up_keeps_the_explanation(self):
        post_vote(self.client, self.owner, "board-trail", "down", categories=["wrong_data"], text="Rome looked wrong")
        post_vote(self.client, self.owner, "board-trail", "up")
        record, = self.records()["records"]
        self.assertEqual(record["vote"]["current"], "up")
        self.assertEqual([(event["from"], event["vote"]) for event in record["vote"]["events"]], [("", "down"), ("down", "up")])
        self.assertEqual(record["miss"]["explanation"], "Rome looked wrong")
        self.assertEqual(record["revision"], 3)

    def test_a_withdrawn_vote_stays_in_the_export_with_no_current_vote(self):
        post_vote(self.client, self.owner, "board-none", "up")
        self.assertEqual(post_vote(self.client, self.owner, "board-none", "").json(), {"vote": ""})
        self.assertEqual(AnswerVote.objects.count(), 1)
        self.assertEqual(AnswerVote.objects.get().vote, "")
        self.assertEqual(post_vote(self.client, self.owner, "board-none", None).json(), {"vote": ""})
        record, = self.records()["records"]
        self.assertEqual(record["vote"]["current"], "")
        self.assertEqual([event["vote"] for event in record["vote"]["events"]], ["up", ""])

    def test_each_answer_is_its_own_record(self):
        post_vote(self.client, self.owner, "board-two", "up", question="first question")
        post_vote(self.client, self.owner, "board-two", "down", question="second question", categories=["wrong_presentation"])
        records = self.records()["records"]
        self.assertEqual(len(records), 2)
        self.assertEqual({record["interaction"] for record in records}, {"board-two"})
        self.assertEqual(sorted(record["vote"]["current"] for record in records), ["down", "up"])

    def test_the_cursor_returns_each_revision_once_and_a_later_pull_is_empty(self):
        post_vote(self.client, self.owner, "board-page", "up", question="older")
        post_vote(self.client, self.owner, "board-page", "down", question="newer", text="missed the list")
        first = self.records(limit=1)
        self.assertEqual((first["count"], first["more"]), (1, True))
        second = self.records(after=first["next"])
        self.assertEqual(second["count"], 1)
        self.assertNotEqual(second["records"][0]["id"], first["records"][0]["id"])
        done = self.records(after=second["next"])
        self.assertEqual(done["records"], [])
        self.assertEqual(done["next"], second["next"])
        self.assertFalse(done["more"])

    def test_since_is_exclusive_and_cannot_be_combined_with_after(self):
        post_vote(self.client, self.owner, "board-since", "up")
        changed = self.records()["records"][0]["changed_at"]
        self.assertEqual(self.records(since=changed)["records"], [])
        both = pull(after="2026-12-01T00:00:00Z_1", since="2026-12-01T00:00:00Z")
        self.assertEqual(both.status_code, 400)
        self.assertEqual(pull(limit=0).status_code, 400)
        self.assertEqual(pull(limit="many").status_code, 400)
        self.assertEqual(pull(after="not-a-cursor").status_code, 400)
        self.assertEqual(pull(since="2026-12-07").status_code, 400)

    def test_a_record_inside_the_settle_window_is_held_back(self):
        with mock.patch("apps.moab.feedback_export.SETTLE_SECONDS", 5):
            post_vote(self.client, self.owner, "board-settle", "down", text="not yet")
            self.assertEqual(pull().json()["records"], [])
            later = AnswerVote.objects.get().changed_at + timedelta(seconds=6)
            with mock.patch("apps.moab.feedback_export.timezone.now", return_value=later):
                held = pull().json()
            self.assertEqual(held["count"], 1)
            self.assertEqual(held["records"][0]["miss"]["explanation"], "not yet")

    def test_a_digest_run_reads_new_feedback_since_the_cursor(self):
        """The sweep's step: pull since the cursor, keep id / vote / integration / miss, advance to next."""
        post_vote(self.client, self.owner, "board-digest", "up", question="quiet")
        cursor = self.records()["next"]
        post_vote(
            self.client, self.owner, "board-digest", "down", question="the devices question",
            queries=("online_devices",), categories=["wrong_data"], text="It listed the offline ones",
        )
        page = self.records(after=cursor)
        self.assertEqual(page["count"], 1)
        record = page["records"][0]
        digest_row = {
            "id": record["id"],
            "vote": record["vote"]["current"],
            "integration": record["integration"]["key"],
            "query": record["integration"]["queries"][0],
            "explanation": record["miss"]["explanation"],
            "categories": record["miss"]["categories"],
        }
        self.assertEqual(digest_row, {
            "id": record["id"], "vote": "down", "integration": "github", "query": "online_devices",
            "explanation": "It listed the offline ones", "categories": ["wrong_data"],
        })
        self.assertNotIn("the devices question", pull(after=cursor).content.decode())
        follow = self.records(after=page["next"])
        self.assertEqual(follow["records"], [])
        self.assertEqual(follow["next"], page["next"])


@override_settings(ALLOWED_HOSTS=[HOST])
class FeedbackAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.world = World()
        cls.owner = cls.world.olive

    def setUp(self):
        self.enterContext(mock.patch("apps.moab.feedback_export.SETTLE_SECONDS", 0))

    def test_an_anonymous_post_does_not_record_a_vote(self):
        response = Client().post(
            VOTE_URL, {"vote": "down", "text": "a miss", "interaction": "board-anon"},
            content_type="application/json", HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(AnswerVote.objects.count(), 0)
        self.assertNotIn(b"a miss", response.content)

    def test_an_explanation_on_anything_but_a_downvote_is_refused(self):
        self.client.force_login(self.owner)
        response = post_vote(self.client, self.owner, "board-up-miss", "up", text="no")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(AnswerVote.objects.count(), 0)
        unknown = post_vote(self.client, self.owner, "board-up-miss", "down", categories=["not_a_category"])
        self.assertEqual(unknown.status_code, 400)

    def refused(self, response):
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["WWW-Authenticate"], "Bearer")
        self.assertEqual(response.json(), {"error": "unauthorized"})

    @override_settings(FEEDBACK_EXPORT_TOKEN=TOKEN)
    def test_no_session_authorizes_the_export(self):
        self.client.force_login(self.owner)
        post_vote(self.client, self.owner, "board-lock", "down", text="a miss")
        self.refused(self.client.get(URL, HTTP_HOST=HOST))
        self.refused(Client().get(URL, HTTP_HOST=HOST))
        self.refused(pull(token=None))
        self.refused(pull(token="wrong"))
        self.refused(Client().get(URL, {"token": TOKEN}, HTTP_HOST=HOST))
        ok = pull()
        self.assertEqual(ok.status_code, 200)
        self.assertIn("no-store", ok["Cache-Control"])
        self.assertIn(b"a miss", ok.content)
        self.assertNotIn("Set-Cookie", ok)
        self.assertEqual(Client().post(URL, HTTP_AUTHORIZATION=f"Bearer {TOKEN}", HTTP_HOST=HOST).status_code, 405)

    @override_settings(FEEDBACK_EXPORT_TOKEN="")
    def test_with_no_token_configured_the_export_is_closed(self):
        export_module._closed_warned = False
        self.refused(Client().get(URL, HTTP_AUTHORIZATION=f"Bearer {TOKEN}", HTTP_HOST=HOST))
        export_module._closed_warned = False
        with self.assertLogs("apps.moab.feedback_export", level="WARNING") as logs:
            self.refused(Client().get(URL, HTTP_HOST=HOST))
        self.assertIn("FEEDBACK_EXPORT_TOKEN is not set", logs.output[0])
