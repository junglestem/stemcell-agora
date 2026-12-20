"""The anonymous share payload: only what the pinned board shows.

The renderer stages one row per record so the canvas can fold figures in the browser.
A public response that embeds those rows publishes records a count-only tile never draws.
Figure-only tiles (a Kpi or a StatTile) are folded here and the rows are left out. A chart
or a table keeps the fields it draws, and a sum, max, or min with no per-record widget is
folded to one row per visible group.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .components import descriptors
from .components.lang import Arr, Call, LangSyntaxError, Ref, Str, parse

SCALE = 6
TEN = 10 ** SCALE

FIGURES = {"StatTile", "Kpi"}
RECORDS = {"DataTable", "Table", "ScatterPlot"}
CHARTS = {"BarChart", "PieChart", "StackedBarChart", "Bars", "Donut", "Leaderboard", "TimeSeries"}
CHOICES = {"TableFilter", "SelectFilter"}
NO_ROWS = {"PeriodPicker", "DateRangeFilter", "GroupBySwitch"}
_DESCRIPTORS = None


def _descriptors() -> dict:
    global _DESCRIPTORS
    if _DESCRIPTORS is None:
        _DESCRIPTORS = {item["name"]: item for item in descriptors.load()["components"]}
    return _DESCRIPTORS


@dataclass
class Demand:
    unknown: bool = False
    record_fields: set = field(default_factory=set)
    groups: set = field(default_factory=set)
    measures: list = field(default_factory=list)  # (kind, field) a chart folds
    choices: set = field(default_factory=set)
    figures: list = field(default_factory=list)  # (kind, field, trend date) a tile folds


def present_datasets(lang: str, datasets: dict) -> dict:
    """Return datasets shaped to `lang`. A dataset no visible widget reads is omitted."""
    try:
        program = parse(lang or "")
    except LangSyntaxError:
        return {}
    statements = program.by_name()
    root = statements.get("root")
    if root is None:
        return {}
    demands: dict[str, Demand] = {}
    _walk(root.expr, "", statements, demands)
    shaped = {}
    for key, data in datasets.items():
        alias, _, extra = key.partition("|")
        demand = demands.get(alias)
        if demand is None:
            continue
        shaped[key] = _shape(data, demand, extra)
    return shaped


def _resolve(node, statements):
    seen = set()
    while isinstance(node, Ref):
        if node.name in seen:
            return None
        seen.add(node.name)
        statement = statements.get(node.name)
        if statement is None:
            return None
        node = statement.expr
    return node


def _text(node, statements) -> str:
    node = _resolve(node, statements) if isinstance(node, Ref) else node
    return node.value if isinstance(node, Str) and node.value else ""


def _texts(node, statements) -> list[str]:
    node = _resolve(node, statements) if isinstance(node, Ref) else node
    if isinstance(node, Str):
        return [node.value] if node.value else []
    if isinstance(node, Arr):
        found = []
        for item in node.items:
            found.extend(_texts(item, statements))
        return found
    return []


def _arg(call: Call, desc: dict, name: str):
    names = [prop["name"] for prop in desc["props"]]
    if name not in names:
        return None
    at = names.index(name)
    return call.args[at] if at < len(call.args) else None


def _calls(node, statements):
    node = _resolve(node, statements) if isinstance(node, Ref) else node
    if isinstance(node, Call):
        yield node
    elif isinstance(node, Arr):
        for item in node.items:
            yield from _calls(item, statements)


def _dataset(call: Call, desc: dict, statements) -> str:
    for prop in desc["props"]:
        if prop["type"] == "dataset_ref":
            return _text(_arg(call, desc, prop["name"]), statements)
    return ""


def _fields_under(call: Call, statements) -> list[str]:
    desc = _descriptors().get(call.name)
    if desc is None:
        return []
    found = []
    for prop in desc["props"]:
        arg = _arg(call, desc, prop["name"])
        if prop["type"] == "field_ref":
            value = _text(arg, statements)
            if value:
                found.append(value)
        elif prop["type"] == "field_ref_list":
            found.extend(_texts(arg, statements))
        elif prop["type"] in ("children", "part"):
            for child in _calls(arg, statements):
                found.extend(_fields_under(child, statements))
    return found


def _add_series(call: Call, demand: Demand, statements) -> None:
    desc = _descriptors().get("Series")
    if desc is None:
        return
    kind = _text(_arg(call, desc, "aggregate"), statements)
    if kind:
        demand.measures.append((kind, _text(_arg(call, desc, "field"), statements)))


def _add_chart(call: Call, demand: Demand, statements) -> None:
    desc = _descriptors()[call.name]
    kind = ""
    measure = ""
    for prop in desc["props"]:
        arg = _arg(call, desc, prop["name"])
        if prop["name"] == "aggregate" and prop["type"] == "enum":
            kind = _text(arg, statements)
        elif prop["type"] == "field_ref" and prop["name"] in {"category", "stack", "by"}:
            value = _text(arg, statements)
            if value:
                demand.groups.add(value)
        elif prop["type"] == "field_ref" and prop["name"] in {"field", "value"}:
            measure = _text(arg, statements) or measure
        elif prop["type"] in ("children", "part"):
            for child in _calls(arg, statements):
                if child.name == "Series":
                    _add_series(child, demand, statements)
    if kind:
        demand.measures.append((kind, measure))


def _trend_of(call: Call, desc: dict, statements) -> str:
    if call.name == "StatTile":
        return _text(_arg(call, desc, "trend"), statements)
    for child in _calls(_arg(call, desc, "chart"), statements):
        child_desc = _descriptors().get(child.name)
        if child.name == "Trend" and child_desc is not None:
            return _text(_arg(child, child_desc, "by"), statements)
    return ""


def _walk(node, alias: str, statements, demands: dict[str, Demand]) -> None:
    node = _resolve(node, statements) if isinstance(node, Ref) else node
    if isinstance(node, Arr):
        for item in node.items:
            _walk(item, alias, statements, demands)
        return
    if not isinstance(node, Call):
        return
    desc = _descriptors().get(node.name)
    if desc is None:
        for arg in node.args:
            _walk(arg, alias, statements, demands)
        return
    own = _dataset(node, desc, statements)
    if own:
        alias = own
    demand = demands.setdefault(alias, Demand()) if alias else None
    if demand is not None:
        if node.name in FIGURES:
            demand.figures.append((
                _text(_arg(node, desc, "aggregate"), statements) or "count",
                _text(_arg(node, desc, "field"), statements),
                _trend_of(node, desc, statements),
            ))
        elif node.name in RECORDS:
            demand.record_fields.update(_fields_under(node, statements))
        elif node.name in CHARTS:
            _add_chart(node, demand, statements)
        elif node.name in CHOICES:
            value = _text(_arg(node, desc, "field"), statements)
            if value:
                demand.choices.add(value)
        elif node.name not in NO_ROWS and any(prop["type"] == "dataset_ref" for prop in desc["props"]):
            demand.unknown = True
    for prop in desc["props"]:
        if prop["type"] in ("children", "part"):
            _walk(_arg(node, desc, prop["name"]), alias, statements, demands)


def _specs(dataset: dict, names: set[str]) -> tuple[set[str], list]:
    specs = dataset.get("fields") or []
    currency = dataset.get("currency_field") or ""
    if currency and any(spec.get("name") in names and spec.get("type") == "decimal" for spec in specs):
        names = set(names) | {currency}
    return names, [spec for spec in specs if spec.get("name") in names]


def _project(rows: list, names: set[str]) -> list:
    return [{key: row[key] for key in names if key in row} for row in rows]


def _distinct(rows: list, names: set[str]) -> list:
    seen = set()
    out = []
    ordered = [name for name in names]
    for row in rows:
        projected = {key: row[key] for key in ordered if key in row}
        if not any(value not in (None, "") for value in projected.values()):
            continue
        marker = tuple(projected.get(name) for name in ordered)
        if marker in seen:
            continue
        seen.add(marker)
        out.append(projected)
    return out


def _shape(dataset: dict, demand: Demand, extra: str) -> dict:
    if demand.unknown:
        return dataset
    rows = list(dataset.get("rows") or [])
    shaped = {key: value for key, value in dataset.items() if key not in {"figures", "trends"}}
    if demand.figures:
        shaped["figures"] = {}
        trends = {}
        for kind, fname, trend_by in demand.figures:
            shaped["figures"][f"{kind}|{fname}"] = aggregate_rows(dataset, kind, fname)
            if trend_by:
                trends[f"{kind}|{fname}|{trend_by}"] = trend_rows(dataset, kind, fname, trend_by)
        if trends:
            shaped["trends"] = trends
    needs_rows = bool(demand.record_fields or demand.groups or demand.measures)
    if needs_rows:
        measure_fields = {fname for _, fname in demand.measures if fname}
        identity = set(demand.groups) | set(demand.choices)
        if extra:
            identity.add(extra)
        kinds = {}
        for kind, fname in demand.measures:
            kinds.setdefault(fname, set()).add(kind)
        foldable = (
            not demand.record_fields and demand.measures
            and all(len(seen) == 1 and fname and kind in {"sum", "max", "min"} for fname, seen in kinds.items() for kind in seen)
        )
        if foldable:
            wanted, specs = _specs(dataset, identity | measure_fields)
            shaped["rows"] = _collapse(dataset, identity, demand.measures, wanted)
            shaped["fields"] = specs
            shaped["truncated"] = False
            shaped["total"] = 0  # the group totals are the rows; the record count is not on the chart
            return shaped
        wanted, specs = _specs(dataset, set(demand.record_fields) | identity | measure_fields)
        shaped["rows"] = _project(rows, wanted)
        shaped["fields"] = specs
        return shaped
    choice_names = set(demand.choices)
    if choice_names:
        wanted, specs = _specs(dataset, choice_names)
        shaped["rows"] = _distinct(rows, wanted)
        shaped["fields"] = specs
    else:
        keep = {fname for _, fname, _ in demand.figures if fname} | {trend for *_, trend in demand.figures if trend}
        _, specs = _specs(dataset, keep)
        shaped["rows"] = []
        shaped["fields"] = specs
    shaped["truncated"] = False
    shaped["total"] = len(rows) if any(kind == "count" for kind, _, _ in demand.figures) else 0
    return shaped


def _to_scaled(value) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    if text.startswith("-"):
        sign, text = -1, text[1:]
    else:
        sign = 1
    whole, dot, frac = text.partition(".")
    if not whole.isdigit() or (dot and not frac.isdigit()):
        return None
    frac = frac[:SCALE].ljust(SCALE, "0")
    return sign * (int(whole) * TEN + int(frac or 0))


def _trunc_div(value: int, divisor: int) -> int:
    if value < 0:
        return -((-value) // divisor)
    return value // divisor


def _wire_decimal(scaled: int) -> str:
    """A decimal string `toScaled` reads back, without grouping commas."""
    sign = "-" if scaled < 0 else ""
    absolute = -scaled if scaled < 0 else scaled
    whole, frac = absolute // TEN, f"{absolute % TEN:0{SCALE}d}".rstrip("0")
    return sign + whole.__str__() if not frac else f"{sign}{whole}.{frac}"


def _format_decimal(scaled: int) -> str:
    """The tile's figure text: grouped whole part, at least two fraction digits. Matches datasets.js `fromScaled`."""
    sign = "-" if scaled < 0 else ""
    absolute = -scaled if scaled < 0 else scaled
    whole = f"{absolute // TEN:,}"
    frac = f"{absolute % TEN:0{SCALE}d}".rstrip("0").ljust(2, "0")
    return f"{sign}{whole}.{frac}"


def _format_integer(scaled: int) -> str:
    return f"{_trunc_div(scaled, TEN):,}"


def aggregate_rows(dataset: dict, kind: str, field_name: str) -> list:
    """The same figures `aggregate()` in datasets.js draws, so a tile can render without the records."""
    rows = dataset.get("rows") or []
    if kind == "count":
        count = len(rows)
        return [{"currency": "", "value": f"{count:,}", "rows": count}]
    specs = {spec["name"]: spec for spec in dataset.get("fields") or []}
    spec = specs.get(field_name or "")
    if spec is None or spec.get("type") not in ("decimal", "integer"):
        return []
    currency_name = dataset.get("currency_field") or ""
    split = spec["type"] == "decimal" and bool(currency_name)
    groups = {}
    for row in rows:
        raw = row.get(field_name)
        if raw is None or raw == "":
            continue
        scaled = _to_scaled(raw)
        if scaled is None:
            continue
        key = (row.get(currency_name) or "") if split else ""
        group = groups.get(key)
        if group is None:
            group = {"currency": key, "sum": 0, "max": None, "min": None, "rows": 0}
            groups[key] = group
        group["sum"] += scaled
        group["max"] = scaled if group["max"] is None or scaled > group["max"] else group["max"]
        group["min"] = scaled if group["min"] is None or scaled < group["min"] else group["min"]
        group["rows"] += 1
    out = []
    for key in sorted(groups):
        group = groups[key]
        chosen = group[kind]
        text = _format_integer(chosen) if spec["type"] == "integer" else _format_decimal(chosen)
        # `rows` is the count a count tile shows. A sum, max, or min tile shows `value`; the number of
        # records behind it is not on the board, so it is not in the public figure.
        out.append({"currency": group["currency"], "value": text, "rows": 0, "scaled": str(chosen)})
    return out


def trend_rows(dataset: dict, kind: str, field_name: str, date_name: str) -> list:
    """The sparkline `trend()` draws: the tile's figure per date, with no row behind each point."""
    specs = {spec["name"]: spec for spec in dataset.get("fields") or []}
    date_field = specs.get(date_name)
    if date_field is None or date_field.get("type") != "date":
        return []
    value_field = None if kind == "count" else specs.get(field_name or "")
    if kind != "count" and (value_field is None or value_field.get("type") not in ("decimal", "integer")):
        return []
    currency_name = dataset.get("currency_field") or ""
    split = bool(value_field and value_field.get("type") == "decimal" and currency_name)
    runs = {}
    for row in dataset.get("rows") or []:
        day = row.get(date_name)
        if day in (None, ""):
            continue
        amount = TEN
        if value_field is not None:
            raw = row.get(field_name)
            if raw is None or raw == "":
                continue
            amount = _to_scaled(raw)
            if amount is None:
                continue
        key = (row.get(currency_name) or "") if split else ""
        days = runs.setdefault(key, {})
        previous = days.get(day)
        if previous is None:
            days[day] = amount
        elif kind == "max":
            days[day] = amount if amount > previous else previous
        elif kind == "min":
            days[day] = amount if amount < previous else previous
        else:
            days[day] = previous + amount
    out = []
    for key in sorted(runs):
        ordered = [runs[key][day] for day in sorted(runs[key])]
        if len(ordered) >= 2:
            out.append({"currency": key, "values": [value / TEN for value in ordered]})
    return out


def _collapse(dataset: dict, identity: set[str], measures: list, wanted: set[str]) -> list:
    """One row per visible group, holding the folded measure. The canvas sums that one value back to the same bar."""
    specs = {spec["name"]: spec for spec in dataset.get("fields") or []}
    currency = dataset.get("currency_field") or ""
    use_currency = currency if currency in wanted else ""
    keys = [name for name in identity if name in wanted and name != use_currency]
    buckets = {}
    order = []
    for row in dataset.get("rows") or []:
        marker = (tuple(row.get(name) for name in keys), row.get(use_currency) if use_currency else None)
        if marker not in buckets:
            kept = {name: row[name] for name in keys if name in row}
            if use_currency and use_currency in row:
                kept[use_currency] = row[use_currency]
            buckets[marker] = {"row": kept, "folded": {}}
            order.append(marker)
        folded = buckets[marker]["folded"]
        for kind, fname in measures:
            raw = row.get(fname)
            if raw is None or raw == "":
                continue
            scaled = _to_scaled(raw)
            if scaled is None:
                continue
            state = folded.get(fname)
            if state is None:
                folded[fname] = {"kind": kind, "scaled": scaled}
            elif kind == "max":
                state["scaled"] = max(state["scaled"], scaled)
            elif kind == "min":
                state["scaled"] = min(state["scaled"], scaled)
            else:
                state["scaled"] += scaled
    out = []
    for marker in order:
        bucket = buckets[marker]
        if not bucket["folded"]:
            continue
        row = dict(bucket["row"])
        for fname, state in bucket["folded"].items():
            if specs.get(fname, {}).get("type") == "integer":
                row[fname] = _trunc_div(state["scaled"], TEN)
            else:
                row[fname] = _wire_decimal(state["scaled"])
        out.append(row)
    return out
