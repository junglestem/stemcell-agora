"""The cache-side contract in docs/sync-feed.md is executable: its JSON example has exactly the keys the live feed returns, and the
documented error and scope behaviour holds. If the feed changes shape, the doc (and the cutover work built on it) must change with it."""
import json
import re
from pathlib import Path

from . import test_feed  # the fixture (a world, a sync client, a token); imported as a module so its tests are not collected twice

DOC = (Path(__file__).resolve().parents[3] / "docs" / "sync-feed.md").read_text()


def documented_example() -> dict:
    block = DOC.split("<!-- feed-example -->", 1)[1]
    return json.loads(re.search(r"```json\n(.*?)\n```", block, re.S).group(1).replace("…", ""))


PUSH_DOC = (Path(__file__).resolve().parents[3] / "docs" / "sync-push.md").read_text()


def documented_push_example() -> dict:
    block = PUSH_DOC.split("<!-- push-example -->", 1)[1]
    return json.loads(re.search(r"```json\n(.*?)\n```", block, re.S).group(1).replace("…", ""))


class SyncFeedDocTests(test_feed.FeedTestCase):
    def test_the_example_has_the_live_feeds_shape(self):
        example = documented_example()
        live = self.feed(after=0).json()
        self.assertEqual(set(example), set(live))
        for table in ("tenants", "nodes", "users"):
            self.assertTrue(live[table], table)
            self.assertEqual(set(example[table][0]), set(live[table][0]), table)
        self.assertEqual(example["version"], live["version"])

    def test_the_push_example_has_the_live_pushes_claims_and_the_feeds_page(self):
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        from apps.oidc import push
        from apps.oidc.models import PushEndpoint
        from apps.oidc.tests.test_push import claims_of

        example = documented_push_example()
        sent = []
        sub = PushEndpoint.objects.select_related("profile__application").get(profile__application__client_id="moab-sync")
        with mock.patch("apps.oidc.push.post", side_effect=lambda url, body, timeout: (sent.append(body), (200, {"cursor": 0}))[1]):
            sub.acked_seq = 0
            sub.save()
            push.deliver(sub, timezone.now() + timedelta(seconds=1))
        live = claims_of(sent[0])
        self.assertEqual(set(example), set(live))
        self.assertEqual(set(example["page"]), set(live["page"]))
        self.assertEqual(set(example["page"]["users"][0]), set(live["page"]["users"][0]))
        self.assertEqual(set(documented_example()), set(live["page"]))  # the feed example and the push page are one shape
        self.assertEqual(example["page"]["version"], live["page"]["version"])

    def test_the_push_page_documents_every_setting_it_has_and_the_defaults_match(self):
        from django.conf import settings

        for name in ("CACHED_LOGIN_MAX_AGE_SECONDS", "PUSH_HEARTBEAT_SECONDS", "PUSH_MIN_INTERVAL_SECONDS", "PUSH_BACKOFF_MAX_SECONDS", "PUSH_TIMEOUT_SECONDS", "PUSH_PAGE_LIMIT", "PUSH_JWT_SECONDS"):
            row = next((line for line in PUSH_DOC.splitlines() if line.startswith(f"  | `{name}` |")), None)
            self.assertIsNotNone(row, name)
            self.assertEqual(float(row.split("|")[2].strip()), float(getattr(settings, name)), name)  # the default in the table is the default in the code

    def test_every_documented_error_and_scope_is_real(self):
        for text in ("`401`", "`403`", "`400`", "`sync:read`", "`sync:credentials`", "1..500"):
            self.assertIn(text, DOC)
        self.assertEqual(self.client.get("/sync/v1/feed").status_code, 401)
        self.assertEqual(self.feed(after=-1).status_code, 400)
        self.assertEqual(self.feed(limit="x").status_code, 400)
        self.assertEqual(self.feed(limit=100000).status_code, 200)

    def test_the_documented_hash_format_is_what_agora_issues(self):
        live = self.feed(after=0).json()
        hashes = [u["password_hash"] for u in live["users"] if u["password_hash"]]
        self.assertTrue(hashes)
        self.assertTrue(all(h.startswith("pbkdf2_sha256$") for h in hashes))
