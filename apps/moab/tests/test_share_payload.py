"""A public share publishes the figures and fields the board draws, not the staged records behind them."""
from pathlib import Path

from django.test import SimpleTestCase

from apps.moab.share_payload import present_datasets

ROW = "zz-private-row-9f3c"
NOTE = "zz-private-note-9f3c"
ROOT = Path(__file__).resolve().parents[3]


def _dataset(rows, fields, **extra):
    return {
        "entity": "repository",
        "fields": fields,
        "currency_field": "",
        "rows": rows,
        "total": len(rows),
        "truncated": True,
        "source": {"ref": "github.repository", "system": "github"},
        **extra,
    }


def _text(shaped):
    return str(shaped)


class SharePayloadTests(SimpleTestCase):
    def _rows(self):
        return [
            {"name": f"{ROW}-a", "description": f"{NOTE}-a", "bucket": "late", "balance": "9.91"},
            {"name": f"{ROW}-b", "description": f"{NOTE}-b", "bucket": "late", "balance": "8.88"},
            {"name": f"{ROW}-c", "description": f"{NOTE}-c", "bucket": "current", "balance": "1.00"},
        ]

    def _fields(self):
        return [
            {"name": "name", "type": "string", "description": "the repository name"},
            {"name": "description", "type": "string", "description": "the repository note"},
            {"name": "bucket", "type": "string", "description": "age bucket"},
            {"name": "balance", "type": "decimal", "description": "amount outstanding"},
        ]

    def test_a_count_tile_keeps_the_count_and_omits_the_records(self):
        lang = 'root = Stack([s])\ns = StatTile("Repositories", "repos", "count")'
        shaped = present_datasets(lang, {"repos": _dataset(self._rows(), self._fields()), "unused": _dataset(self._rows(), self._fields())})
        self.assertEqual(set(shaped), {"repos"})
        data = shaped["repos"]
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["figures"]["count|"], [{"currency": "", "value": "3", "rows": 3}])
        self.assertEqual(data["total"], 3)
        self.assertIs(data["truncated"], False)
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn(NOTE, _text(shaped))
        self.assertNotIn("9.91", _text(shaped))

    def test_a_graduated_count_kpi_keeps_the_count_and_omits_the_records(self):
        lang = '\n'.join([
            'root = Dashboard([section])',
            'section = Section("Repositories", [strip])',
            'strip = Kpis([tile])',
            'tile = Kpi("Repositories", "repos", "count")',
        ])
        shaped = present_datasets(lang, {"repos": _dataset(self._rows(), self._fields()), "repos|name": _dataset(self._rows(), self._fields())})
        for key in ("repos", "repos|name"):
            self.assertEqual(shaped[key]["rows"], [])
            self.assertEqual(shaped[key]["figures"]["count|"][0]["value"], "3")
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn(NOTE, _text(shaped))

    def test_a_sum_tile_publishes_the_total_and_not_the_amounts(self):
        lang = 'root = Stack([s])\ns = StatTile("Outstanding", "invoices", "sum", "balance")'
        shaped = present_datasets(lang, {"invoices": _dataset(self._rows(), self._fields())})
        data = shaped["invoices"]
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["figures"]["sum|balance"], [{"currency": "", "value": "19.79", "rows": 0, "scaled": "19790000"}])
        self.assertEqual(data["total"], 0)
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn("9.91", _text(shaped))
        self.assertNotIn("8.88", _text(shaped))
        self.assertEqual([spec["name"] for spec in data["fields"]], ["balance"])

    def test_a_sum_chart_collapses_to_the_group_totals(self):
        lang = 'root = Stack([b])\nb = BarChart("Outstanding by age", "invoices", "bucket", "sum", "balance")'
        shaped = present_datasets(lang, {"invoices": _dataset(self._rows(), self._fields())})
        data = shaped["invoices"]
        self.assertEqual(data["rows"], [
            {"bucket": "late", "balance": "18.79"},
            {"bucket": "current", "balance": "1"},
        ])
        self.assertEqual(data["total"], 0)
        self.assertIs(data["truncated"], False)
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn("9.91", _text(shaped))
        self.assertNotIn("8.88", _text(shaped))

    def test_a_count_chart_keeps_one_row_per_record_and_drops_hidden_columns(self):
        lang = 'root = Stack([b])\nb = BarChart("Repos", "repos", "bucket", "count")'
        shaped = present_datasets(lang, {"repos": _dataset(self._rows(), self._fields())})
        self.assertEqual(shaped["repos"]["rows"], [{"bucket": "late"}, {"bucket": "late"}, {"bucket": "current"}])
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn("9.91", _text(shaped))

    def test_a_table_keeps_only_the_columns_it_shows(self):
        lang = 'root = Stack([d])\nd = DataTable("Repositories", "repos", ["name"])'
        shaped = present_datasets(lang, {"repos": _dataset(self._rows(), self._fields())})
        self.assertEqual(shaped["repos"]["rows"], [{"name": f"{ROW}-a"}, {"name": f"{ROW}-b"}, {"name": f"{ROW}-c"}])
        self.assertNotIn(NOTE, _text(shaped))
        self.assertNotIn("9.91", _text(shaped))
        self.assertEqual(shaped["repos"]["total"], 3)

    def test_a_lang_that_does_not_parse_publishes_nothing(self):
        self.assertEqual(present_datasets("root = ", {"repos": _dataset(self._rows(), self._fields())}), {})

    def test_the_canvas_bundle_reads_prepared_figures(self):
        bundle = (ROOT / "apps/moab/static/shell/canvas.js").read_text()
        self.assertIn(".figures", bundle)
        self.assertIn(".trends", bundle)
