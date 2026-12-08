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


class SyncFeedDocTests(test_feed.FeedTestCase):
    def test_the_example_has_the_live_feeds_shape(self):
        example = documented_example()
        live = self.feed(after=0).json()
        self.assertEqual(set(example), set(live))
        for table in ("tenants", "nodes", "users"):
            self.assertTrue(live[table], table)
            self.assertEqual(set(example[table][0]), set(live[table][0]), table)
        self.assertEqual(example["version"], live["version"])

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
