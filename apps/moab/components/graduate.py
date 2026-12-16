"""Answer-to-board graduation (#362, WS11): the board form of a Stack answer.

A pinned view is a saved question, and a pin becomes a board by default: opening it draws the view as a `Dashboard` (a filter bar, then Sections of a Kpis strip and Rows of Cards on the twelve-column
grid) rather than as the column of components it was asked as. Nothing is stored: the pin keeps the Lang it was saved with and the board form is derived from it each time it is opened or re-run,
so the same pin graduates again as the board library grows.

`graduate` is a deterministic translation of the integration surface's Stack vocabulary into the board library's (`docs/board-library.md`), one component for one component:

    SectionTitle(text, subtitle?)                 a Section(title, rows, description)
    StatTile(label, ds, aggregate, field?, trend?)  a Kpi in the section's Kpis strip (the trend field is a `Trend`)
    BarChart(title, ds, category, aggregate, value?)  a Card holding Bars with one Series
    PieChart(title, ds, category, aggregate, value?)  a Card holding a Donut
    DataTable(title, ds, columns)                 a full-width Card holding a Table of Columns
    TableFilter(label, ds, field)                 a SelectFilter in the board's FilterBar
    NoteCard(text, tone)                          the words of the section's description (a caveat is how to read it)

Anything that has no counterpart (a GroupBySwitch, a ScatterPlot, a StackedBarChart, a facts component, a refusal) makes the answer ungraduable: `graduate` says None and the view keeps the
shape it was saved with. It never drops a part of the view to make it fit. Where the answer's data carries a day (a `date` field of a dataset a widget reads) the filter bar also offers the
period picker and the date range over it, the standard furniture of a board (WS9); `columns` ({query id: {field: type}}) is what says so.

The result is only a candidate: the caller checks it against the same schema and board rules a fresh board passes (`integrations.generate._as_board`) and keeps the original when it does not pass."""
from __future__ import annotations

from . import composition, descriptors, lang

__all__ = ["graduate"]


def _text(node) -> str | None:
    return node.value if isinstance(node, lang.Str) else None


def _str(value: str | None) -> lang.Str | lang.Lit:
    return lang.Str(value, 0) if value is not None else lang.Lit(None, 0)


def _call(name: str, *args) -> lang.Call:
    given = list(args)
    while given and isinstance(given[-1], lang.Lit):
        given.pop()  # an omitted optional argument at the end is simply left off
    return lang.Call(name, given, 0)


def _sentences(*parts: str) -> str:
    """Words joined as sentences: each part ends in a stop, so a subtitle and a caveat read as two."""
    spoken = [p.strip() for p in parts if p and p.strip()]
    return " ".join(p if p[-1] in ".!?" else p + "." for p in spoken)


def _arr(items) -> lang.Arr:
    return lang.Arr(list(items), 0)


def _arg(call: lang.Call, at: int):
    return call.args[at] if at < len(call.args) else None


def _words(name: str) -> str:
    """A field name as the words a series or a filter is labelled with."""
    return name.replace("_", " ").strip().capitalize()


def _series(aggregate: str, field: str | None) -> lang.Call:
    return _call("Series", _str(_words(field) if aggregate != "count" and field else "Count"), _str(aggregate), _str(field))


class _Section:
    def __init__(self, title: str = "", description: str = ""):
        self.title, self.description = title, description
        self.kpis: list[lang.Call] = []
        self.rows: list[lang.Call] = []
        self.charts: list[lang.Call] = []  # cards waiting to be laid out two to a row

    def flush(self) -> None:
        """Lay the waiting chart cards out: two to a row, half and half; a lone one has the row to itself."""
        for at in range(0, len(self.charts), 2):
            pair = self.charts[at:at + 2]
            width = "half" if len(pair) == 2 else "full"
            self.rows.append(_call("Row", _arr(_call("Card", _arg(c, 0), _arg(c, 1), _str(width)) for c in pair)))
        self.charts = []

    def empty(self) -> bool:
        return not (self.kpis or self.rows or self.charts)

    def build(self) -> lang.Call:
        self.flush()
        rows = ([_call("Kpis", _arr(self.kpis))] if self.kpis else []) + self.rows
        return _call("Section", _str(self.title), _arr(rows), _str(self.description or None))


def graduate(source: str, columns: dict[str, dict[str, str]] | None = None) -> str | None:
    """The board form of a Stack answer's Lang, or None when it is not a Stack, has no board counterpart for some part of it, or would not fit a board."""
    try:
        program = lang.parse(source or "")
    except lang.LangSyntaxError:
        return None
    statements = program.by_name()
    root = statements.get("root")
    if root is None or not isinstance(root.expr, lang.Call) or root.expr.name != "Stack" or not root.expr.args or not isinstance(root.expr.args[0], lang.Arr):
        return None
    parts = []
    for item in root.expr.args[0].items:
        node = statements[item.name].expr if isinstance(item, lang.Ref) and item.name in statements else item
        if not isinstance(node, lang.Call):
            return None
        parts.append(node)

    sections: list[_Section] = []
    filters: list[lang.Call] = []
    seen_filters: set[tuple[str, str]] = set()
    used: list[str] = []  # the datasets the widgets read, in the order they are first read

    def here() -> _Section:
        if not sections:
            sections.append(_Section())
        return sections[-1]

    def reads(dataset: str | None) -> bool:
        if not dataset:
            return False
        if dataset not in used:
            used.append(dataset)
        return True

    for call in parts:
        name = call.name
        if name == "SectionTitle":
            title = _text(_arg(call, 0))
            if title is None:
                return None
            if sections and sections[-1].empty() and not sections[-1].title:
                sections[-1].title = title  # a lead section that holds nothing yet (only a note) takes this title
                sections[-1].description = _sentences(_text(_arg(call, 1)) or "", sections[-1].description)
            else:
                sections.append(_Section(title, _text(_arg(call, 1)) or ""))
        elif name == "StatTile":
            label, dataset, aggregate, field = (_text(_arg(call, i)) for i in range(4))
            section = here()
            if not (label and reads(dataset) and aggregate) or section.rows or section.charts:
                return None  # a headline number comes first in its section: a stat after a chart would not be in the board's reading order
            trend = _text(_arg(call, 4))
            section.kpis.append(_call("Kpi", _str(label), _str(dataset), _str(aggregate), _str(field), _str(None), _str(None), *([_call("Trend", _str(trend))] if trend else [])))
        elif name in ("BarChart", "PieChart"):
            title, dataset, category, aggregate, value = (_text(_arg(call, i)) for i in range(5))
            if not (title and reads(dataset) and category and aggregate):
                return None
            if name == "PieChart":
                visual = _call("Donut", _str(dataset), _str(category), _str(aggregate), _str(value))
            else:
                visual = _call("Bars", _str(dataset), _str(category), _arr([_series(aggregate, value)]))
            here().charts.append(_call("Card", _str(title), _arr([visual])))
        elif name == "DataTable":
            title, dataset = _text(_arg(call, 0)), _text(_arg(call, 1))
            cols = _arg(call, 2)
            trend = _arg(call, 3)
            if not (title and reads(dataset)) or not isinstance(cols, lang.Arr) or not cols.items or not all(isinstance(c, lang.Str) for c in cols.items):
                return None
            if isinstance(trend, lang.Arr) and trend.items:
                return None  # a table's trend column has no counterpart in the board's Table yet
            section = here()
            section.flush()
            table = _call("Table", _str(dataset), _arr(_call("Column", _str(c.value)) for c in cols.items))
            section.rows.append(_call("Row", _arr([_call("Card", _str(title), _arr([table]), _str("full"))])))
        elif name == "TableFilter":
            label, dataset, field = (_text(_arg(call, i)) for i in range(3))
            if not (label and dataset and field):
                return None
            if (dataset, field) not in seen_filters:
                seen_filters.add((dataset, field))
                filters.append(_call("SelectFilter", _str(dataset), _str(field), _str(label)))
        elif name == "NoteCard":
            text, tone = _text(_arg(call, 0)), _text(_arg(call, 1))
            if not text or tone == "refusal":
                return None  # a refusal is not a view to lay out
            section = here()
            section.description = _sentences(section.description, text)
        else:
            return None

    sections = [s for s in sections if not s.empty()]
    if not sections:
        return None

    furniture: list[lang.Call] = []
    for dataset in used:  # the standard furniture: the period and the date range over the first dataset that has a day to filter on
        day = next((f for f, kind in (columns or {}).get(dataset, {}).items() if kind == "date"), None)
        if day and not any(isinstance(f, lang.Call) and f.name == "DateRangeFilter" for f in furniture):
            furniture += [_call("PeriodPicker", _str(dataset), _str(day)), _call("DateRangeFilter", _str(dataset), _str(day), _str(_words(day)))]
            break
    bar = [*furniture, *filters]
    children = ([_call("FilterBar", _arr(bar))] if bar else []) + [s.build() for s in sections]
    board = lang.Program([lang.Statement("root", _call("Dashboard", _arr(children)), 0)])
    text = lang.unparse(board)
    components = {d["name"]: d for d in descriptors.load()["components"]}
    return text if not composition.board_violations(lang.parse(text), components) else None
