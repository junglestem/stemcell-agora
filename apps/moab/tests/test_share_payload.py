"""A public share publishes the figures and fields the board draws, not the staged records behind them."""
from pathlib import Path

from django.test import SimpleTestCase

from apps.moab.components.graduate import graduate
from apps.moab.share_payload import present_board, present_datasets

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

    def test_a_count_chart_and_a_sum_chart_keep_both_aggregates_without_the_amounts(self):
        lang = "\n".join([
            "root = Stack([count, total])",
            'count = BarChart("How many", "invoices", "bucket", "count")',
            'total = BarChart("Outstanding", "invoices", "bucket", "sum", "balance")',
        ])
        published, shaped = present_board(lang, {"invoices": _dataset(self._rows(), self._fields())})
        self._assert_count_and_sum_are_separate(published, shaped)
        board = graduate(lang, {"invoices": {"bucket": "string", "balance": "decimal"}})
        self.assertIsNotNone(board)
        published, shaped = present_board(board, {"invoices": _dataset(self._rows(), self._fields())})
        self._assert_count_and_sum_are_separate(published, shaped)

    def test_charts_fold_on_their_own_grouping(self):
        rows = [
            {"bucket": "late", "client": "A", "balance": "9.91"},
            {"bucket": "late", "client": "A", "balance": "8.88"},
            {"bucket": "current", "client": "B", "balance": "1.00"},
        ]
        fields = self._fields() + [{"name": "client", "type": "string", "description": "who owes it"}]
        lang = "\n".join([
            "root = Stack([count, total])",
            'count = BarChart("How many", "invoices", "bucket", "count")',
            'total = BarChart("By client", "invoices", "client", "sum", "balance")',
        ])
        published, shaped = present_board(lang, {"invoices": _dataset(rows, fields)})
        text = _text(shaped)
        self.assertNotIn("9.91", text)
        self.assertNotIn("8.88", text)
        count_rows, sum_rows = self._chart_rows(shaped)
        self.assertEqual(count_rows, [{"bucket": "late"}, {"bucket": "late"}, {"bucket": "current"}])
        self.assertEqual(sum_rows, [
            {"client": "A", "balance": "18.79"},
            {"client": "B", "balance": "1"},
        ])
        self.assertNotIn('"invoices"', published)

    def test_sum_and_max_of_one_field_publish_each_aggregate(self):
        rows = [
            {"bucket": "late", "due": "2026-01-01", "balance": "8.88"},
            {"bucket": "late", "due": "2026-01-01", "balance": "4.32"},
            {"bucket": "late", "due": "2026-01-01", "balance": "9.91"},
        ]
        fields = self._fields() + [{"name": "due", "type": "date", "description": "due date"}]
        charts = (
            "\n".join([
                "root = Stack([bars])",
                'bars = Bars("invoices", "bucket", [total, peak])',
                'total = Series("Total", "sum", "balance")',
                'peak = Series("Peak", "max", "balance")',
            ]),
            "\n".join([
                "root = Stack([trend])",
                'trend = TimeSeries("invoices", "due", [total, peak])',
                'total = Series("Total", "sum", "balance")',
                'peak = Series("Peak", "max", "balance")',
            ]),
        )
        for lang in charts:
            published, shaped = present_board(lang, {"invoices": _dataset(rows, fields)})
            text = _text(shaped)
            self.assertNotIn("8.88", text)
            self.assertNotIn("4.32", text)
            self.assertIn("23.11", text)
            self.assertIn("9.91", text)
            data = next(iter(shaped.values()))
            self.assertEqual(len(data["rows"]), 1)
            self.assertEqual(data["rows"][0]["balance"], "23.11")
            self.assertEqual(data["rows"][0]["balance__max"], "9.91")
            self.assertEqual(data["fields"][-1]["name"], "balance__max")
            self.assertEqual(data["fields"][-1]["type"], "decimal")
            self.assertIn('"balance__max"', published)
            self.assertIn('peak = Series("Peak", "max", "balance")', published)

    def test_two_sums_of_one_field_fold_once(self):
        rows = [
            {"bucket": "late", "due": "2026-01-01", "balance": "8.88"},
            {"bucket": "late", "due": "2026-01-01", "balance": "4.32"},
            {"bucket": "late", "due": "2026-01-01", "balance": "9.91"},
        ]
        fields = self._fields() + [{"name": "due", "type": "date", "description": "due date"}]
        charts = (
            (
                "\n".join([
                    "root = Stack([bars])",
                    'bars = Bars("invoices", "bucket", [total, again])',
                    'total = Series("Total", "sum", "balance")',
                    'again = Series("Again", "sum", "balance")',
                ]),
                {"bucket": "late", "balance": "23.11"},
            ),
            (
                "\n".join([
                    "root = Stack([trend])",
                    'trend = TimeSeries("invoices", "due", [total, again])',
                    'total = Series("Total", "sum", "balance")',
                    'again = Series("Again", "sum", "balance")',
                ]),
                {"due": "2026-01-01", "balance": "23.11"},
            ),
        )
        for lang, expected in charts:
            published, shaped = present_board(lang, {"invoices": _dataset(rows, fields)})
            text = _text(shaped)
            self.assertNotIn("46.22", text)
            self.assertNotIn("8.88", text)
            self.assertNotIn("4.32", text)
            self.assertNotIn("9.91", text)
            data = next(iter(shaped.values()))
            self.assertEqual(data["rows"], [expected])
            self.assertIn('total = Series("Total", "sum", "balance")', published)
            self.assertIn('again = Series("Again", "sum", "balance")', published)
            self.assertNotIn("balance__sum", published)
        mixed = "\n".join([
            "root = Stack([bars])",
            'bars = Bars("invoices", "bucket", [total, again, peak])',
            'total = Series("Total", "sum", "balance")',
            'again = Series("Again", "sum", "balance")',
            'peak = Series("Peak", "max", "balance")',
        ])
        published, shaped = present_board(mixed, {"invoices": _dataset(rows, fields)})
        self.assertEqual(next(iter(shaped.values()))["rows"], [
            {"bucket": "late", "balance": "23.11", "balance__max": "9.91"},
        ])
        self.assertNotIn("46.22", _text(shaped))
        self.assertNotIn("8.88", _text(shaped))
        self.assertNotIn("4.32", _text(shaped))
        self.assertIn('again = Series("Again", "sum", "balance")', published)
        self.assertIn('"balance__max"', published)

    def test_a_shared_max_series_keeps_its_field_on_a_chart_that_folds_once(self):
        rows = [
            {"bucket": "late", "balance": "9.91"},
            {"bucket": "late", "balance": "8.88"},
            {"bucket": "late", "balance": "4.32"},
        ]
        lang = "\n".join([
            "root = Stack([both, peak_only])",
            'both = Bars("invoices", "bucket", [total, peak])',
            'peak_only = Bars("invoices", "bucket", [peak])',
            'total = Series("Total", "sum", "balance")',
            'peak = Series("Peak", "max", "balance")',
        ])
        published, shaped = present_board(lang, {"invoices": _dataset(rows, self._fields())})
        text = _text(shaped)
        self.assertNotIn("8.88", text)
        self.assertNotIn("4.32", text)
        combined = [data["rows"] for data in shaped.values() if any("balance__max" in row for row in data["rows"])]
        alone = [data["rows"] for data in shaped.values() if data["rows"] and "balance__max" not in data["rows"][0]]
        self.assertEqual(combined, [[{"bucket": "late", "balance": "23.11", "balance__max": "9.91"}]])
        self.assertEqual(alone, [[{"bucket": "late", "balance": "9.91"}]])
        self.assertIn('peak = Series("Peak", "max", "balance")', published)

    def test_a_count_beside_sum_and_max_does_not_keep_source_amounts(self):
        rows = [
            {"bucket": "late", "balance": "8.88"},
            {"bucket": "late", "balance": "4.32"},
            {"bucket": "late", "balance": "9.91"},
        ]
        lang = "\n".join([
            "root = Stack([bars])",
            'bars = Bars("invoices", "bucket", [count_series, total, peak])',
            'count_series = Series("Count", "count")',
            'total = Series("Total", "sum", "balance")',
            'peak = Series("Peak", "max", "balance")',
        ])
        shaped = present_datasets(lang, {"invoices": _dataset(rows, self._fields())})
        self.assertNotIn("8.88", _text(shaped))
        self.assertNotIn("4.32", _text(shaped))
        data_rows = shaped["invoices"]["rows"]
        self.assertEqual([row for row in data_rows if "balance" in row], [
            {"bucket": "late", "balance": "23.11", "balance__max": "9.91"},
        ])
        self.assertEqual([row for row in data_rows if "balance" not in row], [{"bucket": "late"}, {"bucket": "late"}])

    def test_one_chart_with_a_count_and_a_sum_does_not_repeat_source_amounts(self):
        lang = "\n".join([
            "root = Stack([bars])",
            'bars = Bars("invoices", "bucket", [count_series, sum_series])',
            'count_series = Series("Count", "count")',
            'sum_series = Series("Balance", "sum", "balance")',
        ])
        shaped = present_datasets(lang, {"invoices": _dataset(self._rows(), self._fields())})
        self.assertEqual(set(shaped), {"invoices"})
        self.assertNotIn("9.91", _text(shaped))
        self.assertNotIn("8.88", _text(shaped))
        rows = shaped["invoices"]["rows"]
        self.assertEqual([row for row in rows if "balance" in row], [
            {"bucket": "late", "balance": "18.79"},
            {"bucket": "current", "balance": "1"},
        ])
        self.assertEqual([row for row in rows if "balance" not in row], [{"bucket": "late"}])

    def _assert_count_and_sum_are_separate(self, published, shaped):
        self.assertNotIn("9.91", _text(shaped))
        self.assertNotIn("8.88", _text(shaped))
        self.assertNotIn(ROW, _text(shaped))
        self.assertNotIn(NOTE, _text(shaped))
        count_rows, sum_rows = self._chart_rows(shaped)
        self.assertEqual(count_rows, [{"bucket": "late"}, {"bucket": "late"}, {"bucket": "current"}])
        self.assertEqual(sum_rows, [
            {"bucket": "late", "balance": "18.79"},
            {"bucket": "current", "balance": "1"},
        ])
        self.assertNotIn('"invoices"', published)
        for key in shaped:
            self.assertIn(f'"{key}"', published)

    def _chart_rows(self, shaped):
        count_rows = [row for data in shaped.values() for row in data["rows"] if "balance" not in row]
        sum_rows = [row for data in shaped.values() for row in data["rows"] if "balance" in row]
        return count_rows, sum_rows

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
