import json
from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from apps.moab import integrations
from apps.moab.integrations import prompt
from apps.moab.scope import Scope


@override_settings(COMPOSER_API_KEY="test", COMPOSER_MODEL="test/model")
class AssistedCompletionTests(SimpleTestCase):
    policy = "Add a distinct breakdown of items where the schema supports it."
    scope = Scope("owner", frozenset({"finance", "devops"}))
    board = {
        "queries": [{"id": "items", "entity": "item", "select": ["item_id"]}],
        "lang": (
            'root = Stack([title, items, count])\n'
            'title = SectionTitle("Plaid data")\n'
            'items = DataTable("Items", "items", ["item_id"])\n'
            'count = PieChart("By item", "items", "item_id", "count")'
        ),
    }

    def ask(self, respond, *, question="Show data", rows=None):
        plaid = integrations.get("plaid")
        reader = Mock(return_value=integrations.EntityRead([{"item_id": "item-one"}] if rows is None else rows, None))
        plaid = replace(plaid, can_read=None, read=reader, read_query=None)
        with patch("apps.moab.integrations.get", return_value=plaid), patch(
            "apps.moab.composer_client.requests.post", side_effect=respond,
        ):
            return integrations.generate(question, "plaid", self.scope, policy=self.policy)

    def response(self, content, *, finish="stop", tokens=500):
        response = Mock()
        response.json.return_value = {
            "choices": [{"finish_reason": finish, "message": {"content": content}}],
            "usage": {"completion_tokens": tokens},
        }
        return response

    def test_assisted_budget_leaves_room_for_visible_json(self):
        def respond(*args, **kwargs):
            if kwargs["json"]["max_tokens"] <= 2000:
                return self.response(None, finish="length", tokens=2000)
            return self.response([{"type": "text", "text": json.dumps(self.board)}])

        result = self.ask(respond)
        self.assertTrue(result.ok, result.refusal)
        self.assertTrue(result.assist_applied)
        self.assertTrue(result.datasets["items"]["rows"])
        self.assertIn('PieChart("By item"', result.lang)
        self.assertEqual(result.usage["calls"], 1)

    def test_repair_moves_kpis_out_of_card_for_december_transactions(self):
        dashboard = (
            'root = Dashboard([section])\n'
            'section = Section("Checking transactions", [strip, row])\n'
            'strip = Kpis([count])\n'
            'count = Kpi("Transactions", "transactions", "count")\n'
            'row = Row([card])\n'
            'card = Card("Transactions", [table], "full")\n'
            'table = Table("transactions", [Column("date")])'
        )
        invalid = dashboard.replace("[strip, row]", "[row]").replace("[table]", "[strip, table]")
        queries = [{
            "id": "transactions", "entity": "transaction", "select": ["date"], "limit": 10,
            "where": [
                {"field": "account_id", "op": "eq", "value": "checking"},
                {"field": "date", "op": "gte", "value": "2026-12-01"},
                {"field": "date", "op": "lte", "value": "2026-12-31"},
            ],
        }]

        def respond(*args, **kwargs):
            messages = kwargs["json"]["messages"]
            self.assertIn("Put Kpis directly in the Section children list", messages[0]["content"])
            if len(messages) == 2:
                return self.response(json.dumps({"lang": invalid, "queries": queries}))
            repair = messages[-1]["content"]
            self.assertIn("Card's `content` holds", repair)
            self.assertIn("Move the Kpis strip out of Card.content", repair)
            self.assertIn("Keep the query filters and requested records", repair)
            return self.response(json.dumps({"lang": dashboard, "queries": queries}))

        result = self.ask(
            respond, question="Show checking transactions for December 2026",
            rows=[
                {"date": "2026-12-01", "account_id": "checking"},
                {"date": "2026-11-30", "account_id": "checking"},
                {"date": "2026-12-01", "account_id": "savings"},
            ],
        )
        self.assertTrue(result.ok, result.refusal)
        self.assertEqual(result.usage["calls"], 2)
        self.assertEqual(result.lang, dashboard + "\n")
        self.assertEqual(result.datasets["transactions"]["rows"], [{"date": "2026-12-01"}])

    def test_reported_cost_stays_on_this_generation(self):
        def respond(*args, **kwargs):
            response = self.response([{"type": "text", "text": json.dumps(self.board)}])
            response.json.return_value["usage"]["cost"] = 0.04
            response.json.return_value["usage"]["prompt_tokens"] = 3
            return response

        result = self.ask(respond)
        self.assertTrue(result.ok, result.refusal)
        self.assertEqual(result.usage["calls"], 1)
        self.assertEqual(result.usage["cost"], 0.04)
        self.assertTrue(result.usage["cost_known"])

    def test_a_completion_without_cost_leaves_the_generation_unknown(self):
        result = self.ask(lambda *args, **kwargs: self.response(json.dumps(self.board)))
        self.assertTrue(result.ok, result.refusal)
        self.assertIsNone(result.usage["cost"])
        self.assertFalse(result.usage["cost_known"])

    def test_output_retry_preserves_the_transcript_and_validation_repair(self):
        for fragment in ("", '{"queries": ['):
            with self.subTest(fragment=fragment):
                requests = []
                responses = iter([
                    self.response(fragment, finish="length"),
                    self.response(json.dumps({**self.board, "queries": []})),
                    self.response(json.dumps(self.board)),
                ])

                def respond(*args, **kwargs):
                    requests.append(list(kwargs["json"]["messages"]))
                    return next(responses)

                result = self.ask(respond)
                self.assertTrue(result.ok, result.refusal)
                self.assertEqual(result.usage["calls"], 3)
                first, retried, repaired = requests
                self.assertEqual(first, retried)
                self.assertEqual(repaired[:2], first)
                self.assertIn("That reply could not be used", repaired[-1]["content"])
                system = first[0]["content"]
                self.assertLess(system.index("Show data"), system.index(prompt.ASSIST_DIVIDER))
                self.assertLess(system.index(prompt.ASSIST_DIVIDER), system.index(self.policy))


    def test_repeated_empty_output_is_unavailable_and_logged(self):
        respond = Mock(return_value=self.response(None, finish="length", tokens=8000))
        with self.assertLogs("apps.moab.integrations.generation", level="WARNING") as logs:
            result = self.ask(respond)
        self.assertEqual(result.outcome, "unavailable")
        self.assertEqual(result.usage["calls"], 2)
        self.assertEqual(result.usage["tokens_out"], 16000)
        self.assertEqual(respond.call_count, 2)
        self.assertEqual(len(logs.output), 2)
        for call, entry in enumerate(logs.output, start=1):
            self.assertIn(f"call={call} finish_reason=length reply_chars=0 tokens_out=8000", entry)
