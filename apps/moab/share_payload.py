"""The anonymous share payload: only what the pinned board shows.

The renderer stages one row per record so the canvas can fold figures in the browser.
A public response that embeds those rows publishes records a count-only tile never draws.
Figure-only tiles (a Kpi or a StatTile) are folded here and the rows are left out. Each chart
is prepared on its own grouping: a sum, max, or min becomes one value per group, and a count keeps
one row per record with only the group fields. Two reductions of one field are folded separately,
because one column cannot be both the sum and the max. A second series with the same reduction
shares that column, and the value is folded once. Two charts over one dataset each keep
those rows, so a count beside a sum does not publish the source amounts.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .components import descriptors
from .components.lang import Arr, Call, LangSyntaxError, Lit, Ref, Str, parse, unparse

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
class ChartUse:
    """One chart widget: the call to retarget, and the grouping and measures it alone draws."""

    call: Call
    arg_at: int | None
    groups: tuple
    measures: tuple  # (kind, field)
    series: tuple = ()  # (Call, kind, field) for each Series, in measure order


@dataclass
class Demand:
    unknown: bool = False
    record_fields: set = field(default_factory=set)
    groups: set = field(default_factory=set)
    measures: list = field(default_factory=list)  # (kind, field) a chart folds
    choices: set = field(default_factory=set)
    totals: set = field(default_factory=set)
    figures: list = field(default_factory=list)  # (kind, field, trend date) a tile folds
    charts: list = field(default_factory=list)  # ChartUse, one per chart widget


def aggregate_demands(lang: str) -> dict:
    """Return the aggregate bindings of each query alias."""
    if not lang:
        return {}
    statements = parse(lang).by_name()
    demands = {}
    _walk(statements["root"].expr, "", statements, demands)
    return {alias: demand for alias, demand in demands.items() if demand.figures or demand.charts or demand.totals}


def prepare_aggregates(dataset: dict, demand: Demand) -> dict:
    prepared = prepare_figures(dataset, demand.figures)
    if demand.charts:
        prepared["groups"] = {_chart_key(chart): _grouped_rows(dataset, chart) for chart in demand.charts}
    if demand.totals:
        prepared["column_totals"] = {
            f"{kind}|{name}": aggregate_rows(dataset, kind, name)
            for kind, name in sorted(demand.totals)
        }
    return prepared


def prepare_figures(dataset: dict, figures: list) -> dict:
    return {
        "figures": {f"{kind}|{name}": aggregate_rows(dataset, kind, name) for kind, name, _ in figures},
        "trends": {
            f"{kind}|{name}|{by}": trend_rows(dataset, kind, name, by)
            for kind, name, by in figures if by
        },
    }


def _chart_key(chart: ChartUse) -> str:
    prefix = "stack" if chart.call.name == "StackedBarChart" else "group"
    return "|".join((prefix, *chart.groups, *(f"{kind}:{name}" for kind, name in chart.measures)))


def _grouped_rows(dataset: dict, chart: ChartUse) -> list:
    """Reduce each series by its chart's dimensions, preserving currency panels."""
    currency = dataset.get("currency_field")
    decimals = {field["name"] for field in dataset["fields"] if field["type"] == "decimal"}
    split = currency and any(kind != "count" and name in decimals for kind, name in chart.measures)
    dimensions = list(dict.fromkeys(chart.groups))
    if split and currency not in dimensions:
        dimensions.append(currency)
    stacked = chart.call.name == "StackedBarChart"
    groups = {}
    for row in dataset["rows"]:
        key = tuple(row.get(name) for name in dimensions)
        group = groups.setdefault(key, {"values": [None] * len(chart.measures), "omitted": 0})
        for index, (kind, name) in enumerate(chart.measures):
            amount = TEN if kind == "count" else _to_scaled(row.get(name))
            if amount is None:
                continue
            if stacked and amount <= 0:
                group["omitted"] += 1
                continue
            old = group["values"][index]
            if old is None:
                value = amount
            elif kind == "max":
                value = max(old, amount)
            elif kind == "min":
                value = min(old, amount)
            else:
                value = old + amount
            group["values"][index] = value
    return [
        {**dict(zip(dimensions, key)), "_values": [str(v) if v is not None else None for v in group["values"]],
         **({"_omitted": group["omitted"]} if stacked else {})}
        for key, group in groups.items()
    ]


def present_datasets(lang: str, datasets: dict) -> dict:
    """Return datasets shaped to `lang`. A dataset no visible widget reads is omitted."""
    return present_board(lang, datasets)[1]


def present_board(lang: str, datasets: dict) -> tuple[str, dict]:
    """`(lang, datasets)` for an anonymous board.

    A dataset read by two charts is published once per chart. Each chart's Lang names the rows
    folded for that chart's grouping, and the source rows are not left beside them.
    """
    try:
        program = parse(lang or "")
    except LangSyntaxError:
        return lang, {}
    statements = program.by_name()
    root = statements.get("root")
    if root is None:
        return lang, {}
    demands: dict[str, Demand] = {}
    _walk(root.expr, "", statements, demands)
    shaped = {}
    serial = 0
    changed = False
    for key, data in datasets.items():
        alias, _, extra = key.partition("|")
        demand = demands.get(alias)
        if demand is None:
            continue
        if _split_charts(demand):
            # A pick's copy (`alias|field`) would carry the same source values under another key.
            if extra:
                continue
            for chart in demand.charts:
                serial += 1
                chart_key = _chart_alias(alias, serial)
                shaped[chart_key], chart_changed = _chart_dataset(data, chart, statements)
                changed = _retarget(chart, chart_key) or chart_changed or changed
            if demand.figures or demand.choices:
                shaped[key], _ = _shape(data, _without_charts(demand), statements, "")
            continue
        shaped[key], chart_changed = _shape(data, demand, statements, extra)
        changed = chart_changed or changed
    return (unparse(program) if changed else lang), shaped


def _split_charts(demand: Demand) -> bool:
    """Charts share a row list only when one fold serves every widget. A table's rows are the records it shows."""
    return not demand.unknown and not demand.record_fields and len(demand.charts) > 1


def _without_charts(demand: Demand) -> Demand:
    return Demand(figures=list(demand.figures), choices=set(demand.choices))


def _chart_alias(alias: str, index: int) -> str:
    """A dataset id of letters, so it can sit in Lang beside the query ids."""
    suffix = []
    n = index
    while n:
        n, rem = divmod(n - 1, 26)
        suffix.append(chr(ord("a") + rem))
    return f"{alias}__chart_{''.join(reversed(suffix))}"


def _chart_dataset(dataset: dict, chart: ChartUse, statements) -> tuple[dict, bool]:
    shaped = {key: value for key, value in dataset.items() if key not in {"figures", "trends"}}
    changed = _apply_chart(shaped, dataset, chart, statements)
    return shaped, changed


def _retarget(chart: ChartUse, alias: str) -> bool:
    if chart.arg_at is None or chart.arg_at >= len(chart.call.args):
        return False
    current = chart.call.args[chart.arg_at]
    line = current.line if isinstance(current, (Str, Ref)) else 0
    chart.call.args[chart.arg_at] = Str(alias, line)
    return True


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


def _dataset_at(call: Call, desc: dict) -> int | None:
    names = [prop["name"] for prop in desc["props"]]
    for prop in desc["props"]:
        if prop["type"] == "dataset_ref":
            return names.index(prop["name"])
    return None


def _series_measure(call: Call, statements):
    desc = _descriptors().get("Series")
    if desc is None:
        return None
    kind = _text(_arg(call, desc, "aggregate"), statements)
    if not kind:
        return None
    return (kind, _text(_arg(call, desc, "field"), statements))


def _add_chart(call: Call, demand: Demand, statements) -> None:
    desc = _descriptors()[call.name]
    kind = ""
    measure = ""
    groups = []
    measures = []
    series = []
    for prop in desc["props"]:
        arg = _arg(call, desc, prop["name"])
        if prop["name"] == "aggregate" and prop["type"] == "enum":
            kind = _text(arg, statements)
        elif prop["type"] == "field_ref" and prop["name"] in {"category", "stack", "by"}:
            value = _text(arg, statements)
            if value:
                groups.append(value)
                demand.groups.add(value)
        elif prop["type"] == "field_ref" and prop["name"] in {"field", "value"}:
            measure = _text(arg, statements) or measure
        elif prop["type"] in ("children", "part"):
            for child in _calls(arg, statements):
                if child.name == "Series":
                    pair = _series_measure(child, statements)
                    if pair:
                        measures.append(pair)
                        series.append((child, *pair))
                        demand.measures.append(pair)
    if kind:
        measures.append((kind, measure))
        demand.measures.append((kind, measure))
    demand.charts.append(ChartUse(call, _dataset_at(call, desc), tuple(groups), tuple(measures), tuple(series)))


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
            if node.name == "Table":
                for column in _calls(_arg(node, desc, "columns"), statements):
                    spec = _descriptors()["Column"]
                    name = _text(_arg(column, spec, "field"), statements)
                    kind = _text(_arg(column, spec, "total"), statements)
                    if name and kind:
                        demand.totals.add((kind, name))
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


def _shape(dataset: dict, demand: Demand, statements, extra: str) -> tuple[dict, bool]:
    if demand.unknown:
        return dataset, False
    rows = list(dataset.get("rows") or [])
    shaped = {key: value for key, value in dataset.items() if key not in {"figures", "trends"}}
    if demand.figures:
        prepared = prepare_figures(dataset, demand.figures) if "figures" not in dataset else dataset
        shaped["figures"] = {
            f"{kind}|{name}": prepared["figures"][f"{kind}|{name}"]
            for kind, name, _ in demand.figures
        }
        trends = {
            f"{kind}|{name}|{by}": prepared["trends"][f"{kind}|{name}|{by}"]
            for kind, name, by in demand.figures if by
        }
        if trends:
            shaped["trends"] = trends
    if "groups" in shaped:
        shaped["groups"] = {
            key: shaped["groups"][key] for chart in demand.charts
            if (key := _chart_key(chart)) in shaped["groups"]
        }
    if len(demand.charts) == 1 and not demand.record_fields:
        changed = _apply_chart(shaped, dataset, demand.charts[0], statements, extra)
        return shaped, changed
    needs_rows = bool(demand.record_fields or demand.groups or demand.measures)
    if needs_rows:
        # A table or scatter shows these records. Measure columns travel with them so the chart
        # beside the table still folds the same rows the signed-in board folds.
        measure_fields = {fname for _, fname in demand.measures if fname}
        identity = set(demand.groups) | set(demand.choices)
        if extra:
            identity.add(extra)
        wanted, specs = _specs(dataset, set(demand.record_fields) | identity | measure_fields)
        shaped["rows"] = _project(rows, wanted)
        shaped["fields"] = specs
        return shaped, False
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
    shaped["total"] = shaped.get("figures", {}).get("count|", [{}])[0].get("rows", 0)
    return shaped, False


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
        chosen = _trunc_div(group["sum"], group["rows"]) if kind == "average" else group[kind]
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


def _apply_chart(shaped: dict, dataset: dict, chart: ChartUse, statements, extra: str = "") -> bool:
    """Rows that re-fold to this chart's signed-in bars, and no source amount the chart does not draw.

    Returns whether a series was pointed at its own column.
    """
    key = _chart_key(chart)
    if dataset.get("truncated") and key in dataset.get("groups", {}):
        shaped["groups"] = {key: dataset["groups"][key]}
        shaped["rows"] = []
        shaped["truncated"] = False
        shaped["total"] = 0
        return False
    shaped.pop("groups", None)
    identity = set(chart.groups)
    if extra:
        identity.add(extra)
    measures = list(chart.measures)
    numeric = [(kind, fname) for kind, fname in measures if kind in {"sum", "max", "min"} and fname]
    if numeric:
        columns = _columns(numeric, identity)
        changed = _bind_series(chart, statements, columns)
        wanted, specs = _specs(dataset, identity | {source for _, source, _ in columns})
        shaped["rows"] = _collapse(dataset, identity, columns, wanted)
        if any(kind == "count" for kind, _ in measures):
            shaped["rows"] = _with_count_rows(dataset, identity, wanted, shaped["rows"])
        shaped["fields"] = _cloned_specs(dataset, specs, columns)
        shaped["truncated"] = False
        shaped["total"] = 0  # the group totals are the rows; the record count is not on the chart
        return changed
    wanted, specs = _specs(dataset, identity)
    shaped["fields"] = specs
    if measures and all(kind == "count" for kind, _ in measures):
        shaped["rows"] = _project(list(dataset.get("rows") or []), wanted)
        return False
    shaped["rows"] = []
    shaped["truncated"] = False
    shaped["total"] = 0
    return False


def _columns(measures: list, reserved: set[str]) -> list:
    """`(kind, source field, output column)` aligned with each series.

    One output column per distinct reduction of a field. The first reduction keeps the field's own
    name, so a sum still re-folds from `balance`. A different reduction of that field cannot share
    the column: the canvas would take the max of the sum. Another series with the same reduction
    reuses the column. That repeat is a binding, not a second fold.
    """
    assigned = {}
    seen_field = set()
    used = set(reserved)
    columns = []
    for kind, fname in measures:
        key = (kind, fname)
        output = assigned.get(key)
        if output is None:
            if fname not in seen_field:
                output = fname
                seen_field.add(fname)
            else:
                output = _fresh_column(fname, kind, used)
            used.add(output)
            assigned[key] = output
        columns.append((kind, fname, output))
    return columns


def _fresh_column(fname: str, kind: str, used: set[str]) -> str:
    candidate = f"{fname}__{kind}"
    n = 2
    while candidate in used:
        candidate = f"{fname}__{kind}_{n}"
        n += 1
    return candidate


def _cloned_specs(dataset: dict, specs: list, columns: list) -> list:
    by_name = {spec["name"]: spec for spec in dataset.get("fields") or []}
    have = {spec["name"] for spec in specs}
    extra = []
    for _, source, output in columns:
        if output in have:
            continue
        origin = by_name.get(source)
        if origin is None:
            continue
        extra.append({**origin, "name": output})
        have.add(output)
    return [*specs, *extra]


def _bind_series(chart: ChartUse, statements, columns: list) -> bool:
    """Point a series at the column that holds its own reduction. A shared Series statement is left as it is."""
    binding = {}
    index = 0
    for call, kind, fname in chart.series:
        if kind not in {"sum", "max", "min"} or not fname:
            continue
        source, output = columns[index][1], columns[index][2]
        index += 1
        if output != source:
            binding[id(call)] = output
    if not binding:
        return False
    names = [prop["name"] for prop in _descriptors()[chart.call.name]["props"]]
    if "series" not in names:
        return False
    at = names.index("series")
    if at >= len(chart.call.args):
        return False
    rewritten = _rewrite_series(chart.call.args[at], statements, binding)
    if rewritten is chart.call.args[at]:
        return False
    chart.call.args[at] = rewritten
    return True


def _rewrite_series(node, statements, binding: dict):
    if isinstance(node, Ref):
        resolved = _resolve(node, statements)
        if isinstance(resolved, Call) and resolved.name == "Series" and id(resolved) in binding:
            return _series_with_field(resolved, binding[id(resolved)])
        if isinstance(resolved, Arr):
            items = [_rewrite_series(item, statements, binding) for item in resolved.items]
            if items != list(resolved.items):
                return Arr(items, node.line)
        return node
    if isinstance(node, Arr):
        items = [_rewrite_series(item, statements, binding) for item in node.items]
        if items != node.items:
            return Arr(items, node.line)
        return node
    if isinstance(node, Call) and node.name == "Series" and id(node) in binding:
        return _series_with_field(node, binding[id(node)])
    return node


def _series_with_field(call: Call, field_name: str) -> Call:
    field_at = [prop["name"] for prop in _descriptors()["Series"]["props"]].index("field")
    args = list(call.args)
    while len(args) <= field_at:
        args.append(Lit(None, call.line))
    args[field_at] = Str(field_name, call.line)
    return Call(call.name, args, call.line)


def _with_count_rows(dataset: dict, identity: set[str], wanted: set[str], folded: list) -> list:
    """A count shares this chart with a sum, max, or min.

    The canvas counts every row and skips a missing amount. One row per group carries the folded
    amount; the other rows of the group carry the group only, so the source amounts are not repeated.
    """
    keys, use_currency = _group_keys(dataset, identity, wanted)
    counts = {}
    order = []
    for row in dataset.get("rows") or []:
        marker = _marker(row, keys, use_currency)
        if marker not in counts:
            counts[marker] = 0
            order.append(marker)
        counts[marker] += 1
    folded_at = {_marker(row, keys, use_currency): row for row in folded}
    out = []
    for marker in order:
        held = folded_at.get(marker)
        if held is not None:
            out.append(held)
            extra = counts[marker] - 1
            blank = {name: held[name] for name in (*keys, *([use_currency] if use_currency and use_currency in held else []))}
        else:
            extra = counts[marker]
            values, currency = marker
            blank = {keys[i]: values[i] for i in range(len(keys))}
            if use_currency:
                blank[use_currency] = currency
        out.extend(dict(blank) for _ in range(max(extra, 0)))
    return out


def _group_keys(dataset: dict, identity: set[str], wanted: set[str]) -> tuple[list, str]:
    currency = dataset.get("currency_field") or ""
    use_currency = currency if currency in wanted else ""
    return [name for name in identity if name in wanted and name != use_currency], use_currency


def _marker(row: dict, keys: list, use_currency: str):
    return (tuple(row.get(name) for name in keys), row.get(use_currency) if use_currency else None)


def _folds(columns: list) -> list:
    """One `(kind, source, output)` per output column.

    `_columns` repeats an entry when another series binds to the same reduction. Folding the
    repeat would add the source row into the shared accumulator once per series.
    """
    seen = set()
    folds = []
    for kind, source, output in columns:
        if output in seen:
            continue
        seen.add(output)
        folds.append((kind, source, output))
    return folds


def _collapse(dataset: dict, identity: set[str], columns: list, wanted: set[str]) -> list:
    """One row per visible group. Each output column is one reduction, folded once from its source."""
    specs = {spec["name"]: spec for spec in dataset.get("fields") or []}
    keys, use_currency = _group_keys(dataset, identity, wanted)
    folds = _folds(columns)
    buckets = {}
    order = []
    for row in dataset.get("rows") or []:
        marker = _marker(row, keys, use_currency)
        if marker not in buckets:
            kept = {name: row[name] for name in keys if name in row}
            if use_currency and use_currency in row:
                kept[use_currency] = row[use_currency]
            buckets[marker] = {"row": kept, "folded": {}}
            order.append(marker)
        folded = buckets[marker]["folded"]
        for kind, source, output in folds:
            raw = row.get(source)
            if raw is None or raw == "":
                continue
            scaled = _to_scaled(raw)
            if scaled is None:
                continue
            state = folded.get(output)
            if state is None:
                folded[output] = {"kind": kind, "scaled": scaled, "source": source}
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
        for output, state in bucket["folded"].items():
            if specs.get(state["source"], {}).get("type") == "integer":
                row[output] = _trunc_div(state["scaled"], TEN)
            else:
                row[output] = _wire_decimal(state["scaled"])
        out.append(row)
    return out
