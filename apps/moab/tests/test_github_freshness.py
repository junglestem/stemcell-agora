import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.moab import integrations
from apps.moab.composer_client import Completion
from apps.moab.integrations.query import MAX_LIMIT
from apps.moab.read_models import staged
from apps.moab.scope import Scope


class GitHubFreshnessTests(SimpleTestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 14, 15, tzinfo=timezone.utc)
        self.scope = Scope("owner", frozenset({"devops"}), integration_keys=frozenset({"github"}))
        self.enterContext(patch.object(staged, "utcnow", return_value=self.now))
        self.enterContext(patch.object(staged, "connections", {"moab_ro": object()}))
        self.enterContext(patch.object(staged.shared, "moab_publication", return_value={"cadence_seconds": 300}))
        self.stored = self.enterContext(patch.object(staged, "_stored"))

    def test_quiet_pull_uses_latest_stage_for_freshness(self):
        self.assert_pull_age(240)

    def test_pull_past_twice_its_cadence_carries_only_source_facts(self):
        source = self.assert_pull_age(601)
        self.assertEqual(set(source), {
            "ref", "system", "mode", "state", "outcome", "error",
            "observed_at", "staged_at", "age_seconds", "cadence_seconds",
        })

    def assert_pull_age(self, age):
        verified = self.now - timedelta(seconds=age)
        self.stored.return_value = [
            ("jstem-devops#42", self.now - timedelta(days=400), self.now - timedelta(days=30),
             {"number": 42, "state": "closed"}),
            ("jstem-devops#55", self.now - timedelta(days=365), verified, {"number": 55, "state": "open"}),
        ]
        source = integrations.get("github").read("pull", self.scope).source
        self.assertEqual(source["observed_at"], verified.isoformat())
        self.assertEqual(source["age_seconds"], age)
        self.assertEqual(source["mode"], "polled")
        self.assertEqual(source["cadence_seconds"], 300)
        self.assertNotIn("stale", source)
        return source

    def test_count_cards_read_the_staged_metric_for_the_requested_repo(self):
        for entity, field, value in (("open_count", "number", 1), ("merges", "count", 7)):
            with self.subTest(entity=entity):
                self.assert_count_card(entity, field, value)

    def assert_count_card(self, entity, field, value):
        records = [
            ("jstem-devops", self.now - timedelta(days=1), self.now, {field: value}),
            ("stemcell-moab", self.now, self.now, {field: 0}),
        ]

        def complete(messages, **kwargs):
            self.assertIn("Filter source_record by the repository slug", messages[0]["content"])
            self.assertIn(f"display its staged {field}", messages[0]["content"])
            return Completion(json.dumps({
                "interpretation": "The staged PR count for jstem-devops.",
                "queries": [{
                    "id": "prs", "entity": entity, "select": [field],
                    "where": [{"field": "source_record", "op": "eq", "value": "jstem-devops"}],
                }],
                "lang": 'root = Stack([title, stat])\ntitle = SectionTitle("Pull requests")\n'
                        f'stat = StatTile("Pull requests", "prs", "sum", "{field}")',
            }), "test/model", 0, 0, 0, None)

        with (
            patch("apps.moab.composer_client.configured", return_value=True),
            patch("apps.moab.composer_client.complete", side_effect=complete),
            patch.object(staged.shared, "moab_staged_page", return_value=(records, len(records), self.now)) as page,
        ):
            answer = integrations.generate(f"Show the {entity} for jstem-devops", "github", self.scope)

        self.assertTrue(answer.ok, answer.refusal)
        page.assert_called_once_with(
            integration="github", dataset=entity, domain="operations", grants=self.scope.fact_grants,
            fields=[field], limit=MAX_LIMIT,
        )
        self.assertEqual(answer.datasets["prs"]["rows"], [{field: value}])
        source = answer.datasets["prs"]["source"]
        self.assertEqual(source["age_seconds"], 0)
        self.assertEqual(source["mode"], "polled")
        self.assertNotIn("stale", source)
