"""The dashboard examples page cannot rot: every Lang block on it must build."""
import html
import re

from django.test import TestCase
from django.urls import reverse

from apps.moab import help_examples
from apps.moab.components import composition, lang
from apps.moab.components.services import validate
from config.testkit import World

_LANG_BLOCK = re.compile(r"<h3>Lang</h3>\s*<pre>(.*?)</pre>", re.S)
_COVERAGE = ("kpi-table", "chart-table", "filter-bar", "multi-section", "leaderboard-donut", "column-cap")


def _page_langs(content: str) -> list[str]:
    return [html.unescape(block).strip() + "\n" for block in _LANG_BLOCK.findall(content)]


def _check(source: str):
    return validate(
        source.strip() + "\n",
        scope=None,
        surface="integration",
        datasets=help_examples.DATASETS,
        compose=True,
        row_limits={"orders": composition.caps()["rows"]},
    )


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
        cls.owner = World().olive

    def test_guide_and_library_link_the_signed_in_page(self):
        url = reverse("dashboard_examples")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("core:app_help_view")), f'href="{url}"')
        self.assertContains(self.client.get(reverse("component_library")), f'href="{url}"')
        page = self.client.get(url)
        text = html.unescape(page.content.decode())
        self.assertIn("dashboard template", text)
        self.assertIn("Smart Board off", text)
        self.assertIn(reverse("component_library"), text)
        for example in help_examples.EXAMPLES:
            self.assertIn(example["goal"], text)
            self.assertIn(example["prompt"], text)
            self.assertIn(example["why"], text)

    def test_every_lang_block_on_the_page_validates_against_the_registry(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("dashboard_examples"))
        blocks = _page_langs(page.content.decode())
        self.assertEqual(blocks, [example["lang"] for example in help_examples.EXAMPLES])
        self.assertEqual(tuple(example["id"] for example in help_examples.EXAMPLES), _COVERAGE)
        for example, source in zip(help_examples.EXAMPLES, blocks, strict=True):
            result = _check(source)
            self.assertTrue(result.ok, f"{example['id']}: {result.errors}")
            self.assertLessEqual(set(result.datasets), set(help_examples.DATASETS))
            for text in (example["goal"], example["prompt"], example["why"], example["lang"]):
                self.assertIsNone(re.search(r"\d", text), example["id"])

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
        self.assertEqual([item.name for item in row.args[0].items], ["region_card", "orders_card"])
        names = {call.name for call in _calls(by_id["chart-table"])}
        self.assertTrue({"Bars", "Table"} <= names)

        filters = {call.name for call in _calls(by_id["filter-bar"])}
        self.assertTrue({"FilterBar", "PeriodPicker", "SelectFilter", "Table"} <= filters)
        root = lang.parse(by_id["filter-bar"]).by_name()["root"].expr
        self.assertEqual(root.args[0].items[0].name, "bar")

        sections = [call for call in _calls(by_id["multi-section"]) if call.name == "Section"]
        self.assertEqual(len(sections), 2)
        self.assertEqual(sum(1 for call in _calls(by_id["multi-section"]) if call.name == "Kpi"), 1)
        second = lang.parse(by_id["multi-section"]).by_name()["region_section"].expr
        self.assertEqual([item.name for item in second.args[1].items], ["chart_row", "table_row"])

        board = {call.name for call in _calls(by_id["leaderboard-donut"])}
        self.assertTrue({"Leaderboard", "Donut"} <= board)

        table = next(call for call in _calls(by_id["column-cap"]) if call.name == "Table")
        self.assertEqual(len(table.args[1].items), composition.caps()["columns"])
        self.assertNotIn("note", by_id["column-cap"])
        self.assertNotIn("owner", by_id["column-cap"])
        self.assertIn("note", help_examples.DATASETS["orders"])
        self.assertIn("owner", help_examples.DATASETS["orders"])

    def test_one_more_column_than_the_cap_fails_validation(self):
        source = next(example["lang"] for example in help_examples.EXAMPLES if example["id"] == "column-cap")
        over = source.replace(
            "[status, customer, region, channel, ordered, number, amount, tax]",
            "[status, customer, region, channel, ordered, number, amount, tax, note]",
        ) + 'note = Column("note")\n'
        result = _check(over)
        self.assertFalse(result.ok)
        self.assertTrue(any("tables-stay-readable" in error for error in result.errors))
