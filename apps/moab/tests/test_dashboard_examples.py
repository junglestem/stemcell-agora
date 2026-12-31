"""The dashboard examples page cannot rot: every prompt is a Websites generation."""
import html
import json
import re
from dataclasses import replace
from unittest.mock import Mock, patch

from django.test import TestCase
from django.urls import reverse

from apps.moab import help_examples, integrations
from apps.moab.components import composition, lang
from apps.moab.composer_client import Completion
from apps.moab.integrations import generation, prompt
from apps.moab.integrations.generation import MAX_QUESTION
from apps.moab.read_models.website_sample import SAMPLE
from apps.moab.scope import Scope
from config.testkit import World

_LANG_BLOCK = re.compile(r"<h3>Lang</h3>\s*<pre>(.*?)</pre>", re.S)
_COVERAGE = ("kpi-table", "chart-table", "filter-bar", "multi-section", "leaderboard-donut", "column-cap")
_SCOPE = Scope("owner", frozenset({"devops"}))


def _page_langs(content: str) -> list[str]:
    return [html.unescape(block).strip() + "\n" for block in _LANG_BLOCK.findall(content)]


def _reply(example: dict) -> dict:
    return {"interpretation": example["goal"], "queries": [example["query"]], "lang": example["lang"]}


def _problems(example: dict) -> list[str]:
    _, _, problems = generation._check(_reply(example), integrations.get("websites"), _SCOPE)
    return problems


def _calls(source: str):
    program = lang.parse(source)
    found = []
    for statement in program.statements:
        for node in lang.walk(statement.expr):
            if isinstance(node, lang.Call):
                found.append(node)
    return found


class DashboardExampleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        world = World()
        world.acme.slug = "junglestem"
        world.acme.save(update_fields=["slug"])
        cls.owner = world.olive

    def test_guide_and_library_link_the_signed_in_page(self):
        url = reverse("dashboard_examples")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.owner)
        guide = self.client.get(reverse("core:wiki_index")).content.decode()
        library = self.client.get(reverse("component_library")).content.decode()
        self.assertIn(f'href="{url}"', guide)
        self.assertIn(f'href="{url}"', library)
        self.assertIn("Websites", library)
        page = self.client.get(url)
        text = html.unescape(page.content.decode())
        self.assertIn("dashboard template", text)
        self.assertIn("Smart Board off", text)
        self.assertIn("Websites", text)
        self.assertIn("http_status", text)
        self.assertIn("verdict", text)
        self.assertNotIn("orders", text)
        self.assertIn(reverse("component_library"), text)
        for example in help_examples.EXAMPLES:
            self.assertIn(example["goal"], text)
            self.assertIn(example["prompt"], text)
            self.assertIn(example["why"], text)
            self.assertLessEqual(len(example["prompt"]), MAX_QUESTION, example["id"])

    def test_every_lang_block_passes_generation_against_the_websites_schema(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("dashboard_examples"))
        blocks = _page_langs(page.content.decode())
        examples = sorted(help_examples.EXAMPLES, key=lambda example: example["goal"].casefold())
        self.assertEqual(blocks, [example["lang"] for example in examples])
        self.assertEqual(tuple(example["id"] for example in help_examples.EXAMPLES), _COVERAGE)
        schema = integrations.get("websites").schema
        for example, source in zip(examples, blocks, strict=True):
            self.assertEqual(_problems(example), [], example["id"])
            entity = schema.entity(example["query"]["entity"])
            self.assertIsNotNone(entity, example["id"])
            self.assertTrue(set(example["query"]["select"]) <= {field.name for field in entity.fields})
            for text in (example["goal"], example["prompt"], example["why"], example["lang"]):
                self.assertIsNone(re.search(r"\d", text), example["id"])

    def test_smart_board_off_sends_each_prompt_through_generation(self):
        """policy=None is Smart Board off: the literal policy, then the Websites schema."""
        base = integrations.get("websites")
        reader = Mock(side_effect=lambda entity, scope: integrations.EntityRead(list(SAMPLE[entity]), None))
        integration = replace(base, read=reader, can_read=None)

        def complete(messages, **kwargs):
            example = next(item for item in help_examples.EXAMPLES if item["prompt"] == messages[1]["content"])
            self.assertIn(prompt.LITERAL_POLICY, messages[0]["content"])
            self.assertIn(example["query"]["entity"], messages[0]["content"])
            return Completion(json.dumps(_reply(example)), "test/model", 0, 0, 0, None)

        with (
            patch("apps.moab.integrations.get", return_value=integration),
            patch("apps.moab.composer_client.configured", return_value=True),
            patch("apps.moab.composer_client.complete", side_effect=complete) as model,
        ):
            for example in help_examples.EXAMPLES:
                with self.subTest(example=example["id"]):
                    answer = integrations.generate(example["prompt"], "websites", _SCOPE, policy=None)
                    self.assertTrue(answer.ok, answer.refusal)
                    self.assertEqual(answer.lang, example["lang"])
                    self.assertEqual(answer.queries[0].entity, example["query"]["entity"])
                    self.assertEqual(list(answer.queries[0].select), example["query"]["select"])
        self.assertEqual(model.call_count, len(help_examples.EXAMPLES))

    def test_an_orders_question_is_declined_by_the_websites_schema(self):
        reply = {
            "queries": [{"id": "orders", "entity": "orders", "select": ["customer"], "where": [], "order_by": [], "limit": 20}],
            "lang": help_examples.EXAMPLES[0]["lang"].replace("http_status", "orders"),
        }
        _, _, problems = generation._check(reply, integrations.get("websites"), _SCOPE)
        self.assertTrue(problems)
        self.assertTrue(any("orders" in problem for problem in problems))

    def test_a_period_picker_on_the_probe_timestamp_is_declined(self):
        source = (
            "root = Dashboard([bar, section])\n"
            "bar = FilterBar([period])\n"
            'period = PeriodPicker("history", "observed_at", "Period")\n'
            'section = Section("", [row])\n'
            "row = Row([card])\n"
            'card = Card("History", [table], "full")\n'
            'table = Table("history", [state])\n'
            'state = Column("state", "State", "badge")\n'
        )
        reply = {
            "queries": [{"id": "history", "entity": "http_latency_history", "select": ["observed_at", "state"], "where": [], "order_by": [], "limit": 100}],
            "lang": source,
        }
        _, _, problems = generation._check(reply, integrations.get("websites"), _SCOPE)
        self.assertTrue(any("observed_at" in problem and "date" in problem for problem in problems), problems)

    def test_examples_cover_the_layouts_the_guide_promises(self):
        by_id = {example["id"]: example["lang"] for example in help_examples.EXAMPLES}

        kpi = _calls(by_id["kpi-table"])
        self.assertIn("Kpis", [call.name for call in kpi])
        self.assertLess(
            next(i for i, call in enumerate(kpi) if call.name == "Kpis"),
            next(i for i, call in enumerate(kpi) if call.name == "Table"),
        )

        chart = lang.parse(by_id["chart-table"])
        row = next(statement.expr for statement in chart.statements if statement.name == "row")
        self.assertEqual([item.name for item in row.args[0].items], ["site_card", "sites_card"])
        names = {call.name for call in _calls(by_id["chart-table"])}
        self.assertTrue({"Bars", "Table"} <= names)

        filters = {call.name for call in _calls(by_id["filter-bar"])}
        self.assertTrue({"FilterBar", "SelectFilter", "Table"} <= filters)
        self.assertNotIn("PeriodPicker", filters)
        root = lang.parse(by_id["filter-bar"]).by_name()["root"].expr
        self.assertEqual(root.args[0].items[0].name, "bar")

        sections = [call for call in _calls(by_id["multi-section"]) if call.name == "Section"]
        self.assertEqual(len(sections), 2)
        self.assertEqual(sum(1 for call in _calls(by_id["multi-section"]) if call.name == "Kpi"), 1)
        self.assertNotIn("TimeSeries", {call.name for call in _calls(by_id["multi-section"])})
        second = lang.parse(by_id["multi-section"]).by_name()["latency_section"].expr
        self.assertEqual([item.name for item in second.args[1].items], ["chart_row", "table_row"])

        board = {call.name for call in _calls(by_id["leaderboard-donut"])}
        self.assertTrue({"Leaderboard", "Donut"} <= board)

        table = next(call for call in _calls(by_id["column-cap"]) if call.name == "Table")
        self.assertEqual(len(table.args[1].items), composition.caps()["columns"])
        self.assertNotIn("app_state", by_id["column-cap"])
        verdict = integrations.get("websites").schema.entity("verdict")
        self.assertIsNotNone(verdict.field("app_state"))
        self.assertIsNone(verdict.field("ordered_on"))

    def test_one_more_column_than_the_cap_fails_validation(self):
        source = next(example["lang"] for example in help_examples.EXAMPLES if example["id"] == "column-cap")
        over = source.replace(
            "[state, site, failing, latency, disagreement, dns, tls, http]",
            "[state, site, failing, latency, disagreement, dns, tls, http, app]",
        ) + 'app = Column("app_state", "App")\n'
        example = next(item for item in help_examples.EXAMPLES if item["id"] == "column-cap")
        query = {**example["query"], "select": [*example["query"]["select"], "app_state"]}
        _, _, problems = generation._check(
            {"queries": [query], "lang": over}, integrations.get("websites"), _SCOPE,
        )
        self.assertTrue(any("tables-stay-readable" in error for error in problems), problems)
