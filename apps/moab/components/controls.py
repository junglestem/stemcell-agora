"""Interactive controls (#238): parameter changes on a saved view's bound query.

A control (RangeSelector, SeriesToggle, TableFilter, GroupBySwitch) is a descriptor-declared component that holds NO query of its own. The saved-view reproduction binding (#229: the
question, the sources and the query/render path a view is reproduced from) stays the one copy of the query; a control's state is a PARAMETER of it. `apply` takes the binding's Lang and
the parameters the viewer chose and returns the Lang to re-run (and, for a table filter, the conditions to add to a bound query). It changes only what a control of that Lang offers
(the control's `control` declaration says which parameter and which views); a parameter no control in the view offers is refused, never ignored. Nothing here reads data or checks scope:
the caller re-validates the rewritten Lang exactly as a fresh answer is (the validator and the viewer's scope stay in the loop), and the integration path re-checks every added condition
against the schema, so a re-run is a fresh composed answer, not an edit of rendered output.

Parameters, each a JSON value the browser sends:
    window    "<window id>"                       re-windows the SeriesCharts a RangeSelector names
    hidden    ["<series endpoint>", ...]          drops the SeriesCharts a SeriesToggle names, so their series are not read
    filters   {"<query id>": {"<field>": "value"}}   one equality condition per field a TableFilter offers, added to that query's `where`
    group_by  {"<query id>": "<field>"}           the category a BarChart over that query groups by, from a GroupBySwitch's candidates
    period    {"<query id>": "<period>"}          a trailing period (week, month, quarter, year) on the date field a board's PeriodPicker names for that query (#362): one `gte` condition on it
    range     {"<query id>": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}}   either end optional: the date field a board's DateRangeFilter names, narrowed to those days (inclusive): a `gte` and/or `lte` condition (#362, WS9)
    select    {"<query id>": {"<field>": "value"}}   a value picked IN a widget (a bar, a slice, a ranking row) of a board: one equality condition on that widget's category field, which cross-filters the other widgets (#362, WS9)
"""
from __future__ import annotations

from dataclasses import dataclass, field

import re
from datetime import date, timedelta

from . import descriptors, lang

MAX_VALUE = 200
PERIOD_DAYS = {"week": 7, "month": 30, "quarter": 90, "year": 365}  # a PeriodPicker's presets, as trailing days counted back from today; "" (all) is no condition


def period_start(period: str, today: date) -> date:
    """The first day of a trailing period ending `today` (the day itself counts, so a week is the last seven days)."""
    return today - timedelta(days=PERIOD_DAYS[period] - 1)

MAX_HIDDEN = 12  # as many series as a control may name (the validator's per-prop cap)


@dataclass
class Applied:
    lang: str = ""
    filters: list[tuple[str, str, str]] = field(default_factory=list)  # (query id, field, value), to be added to that query's `where`
    periods: list[tuple[str, str, str]] = field(default_factory=list)  # (query id, date field, period), a `gte` condition on that query's `where` from the period's first day (#362)
    ranges: list[tuple[str, str, str, str]] = field(default_factory=list)  # (query id, date field, from or "", to or ""): a `gte` and/or `lte` condition on that query's `where` (#362, WS9)
    selects: list[tuple[str, str, str]] = field(default_factory=list)  # (query id, category field, value): a value picked in a widget, one equality condition (#362, WS9)
    params: dict = field(default_factory=dict)  # the parameters as accepted (empty choices dropped): what the browser shows the controls in
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _iso_day(text: str) -> bool:
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", text)) and bool(date.fromisoformat(text))
    except ValueError:
        return False


def _descriptors() -> dict[str, dict]:
    return {c["name"]: c for c in descriptors.load()["components"]}


def _arg(call: lang.Call, desc: dict, prop: str):
    names = [p["name"] for p in desc["props"]]
    at = names.index(prop)
    return call.args[at] if at < len(call.args) else None


def _text(node) -> str | None:
    return node.value if isinstance(node, lang.Str) else None


def _texts(node) -> list[str]:
    return [i.value for i in node.items if isinstance(i, lang.Str)] if isinstance(node, lang.Arr) else []


def _set_arg(call: lang.Call, desc: dict, prop: str, value: str) -> None:
    at = [p["name"] for p in desc["props"]].index(prop)
    while len(call.args) <= at:
        call.args.append(lang.Lit(None, call.line))  # an omitted optional argument is `null`, so the ones after it keep their place
    call.args[at] = lang.Str(value, call.line)


def _calls(program: lang.Program):
    """Every component call of a program, written as a statement or inline (a board nests its parts), as (the statement it is in, the call): in source order."""
    for st in program.statements:
        for node in lang.walk(st.expr):
            if isinstance(node, lang.Call):
                yield st.name, node


def controls_in(program: lang.Program) -> list[tuple[str, lang.Call, dict]]:
    """The control calls of a program: (statement name, call, descriptor), in source order."""
    known = {n: d for n, d in _descriptors().items() if d.get("control")}
    return [(name, call, known[call.name]) for name, call in _calls(program) if call.name in known]


def bound_value(call: lang.Call, desc: dict) -> str | None:
    """What a view call is bound to: the endpoint of its fact prop, or the query id of its dataset prop."""
    for p in desc["props"]:
        if p["type"] in ("fact_ref", "dataset_ref"):
            return _text(_arg(call, desc, p["name"]))
    return None


def views_of(program: lang.Program, control_desc: dict, value: str) -> list[tuple[str, lang.Call, dict]]:
    """The view calls (of the component names the control declares) bound to `value`."""
    comps = _descriptors()
    out = []
    for name, call in _calls(program):
        if call.name in control_desc["control"]["views"]:
            desc = comps.get(call.name)
            if desc is not None and bound_value(call, desc) == value:
                out.append((name, call, desc))
    return out


def selectable(program: lang.Program) -> set[tuple[str, str]]:
    """(query id, field) of every widget of a board a viewer can pick a value in: the component's descriptor says which of its field props that is (`selects`), and the widget's own dataset
    is the query the pick narrows. A pick is offered by the widget itself: there is no separate control to place (#362, WS9)."""
    comps = _descriptors()
    out = set()
    for _name, call in _calls(program):
        desc = comps.get(call.name)
        if desc is not None and desc.get("selects"):
            alias, fld = _text(_arg(call, desc, "dataset")), _text(_arg(call, desc, desc["selects"]))
            if alias and fld:
                out.add((alias, fld))
    return out


def filter_fields(source: str) -> list[tuple[str, str]]:
    """(query id, field) of each equality filter that lists its own choices (a SelectFilter: its descriptor says `lists_choices`), in source order: what the server reads the values of, from the
    same snapshot the widgets read (#362, WS9). A filter that takes typed input (a TableFilter) has none to list."""
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError:
        return []
    out = []
    for _n, call, desc in offered(program, "filters"):
        if not desc.get("lists_choices"):
            continue
        pair = (_text(_arg(call, desc, "dataset")), _text(_arg(call, desc, "field")))
        if pair[0] and pair[1] and pair not in out:
            out.append(pair)
    return out


def offerings(source: str) -> dict:
    """What a board's controls offer, as the conversation reads it (#362, WS10): {filters, periods, ranges, picks}, each a list of {dataset, field, label?}, in source order. `filters` are the
    equality filters (a SelectFilter), `periods` the PeriodPickers (a trailing week, month, quarter or year), `ranges` the DateRangeFilters, `picks` the (dataset, field) a viewer can pick a value
    in by clicking a widget. Empty lists for Lang that does not parse."""
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError:
        return {"filters": [], "periods": [], "ranges": [], "picks": []}

    def listed(param: str) -> list[dict]:
        out = []
        for _n, call, desc in offered(program, param):
            item = {"dataset": _text(_arg(call, desc, "dataset")) or "", "field": _text(_arg(call, desc, "field")) or ""}
            label = _text(_arg(call, desc, "label")) if any(p["name"] == "label" for p in desc["props"]) else None
            if label:
                item["label"] = label
            if item["dataset"] and item["field"] and item not in out:
                out.append(item)
        return out

    return {"filters": listed("filters"), "periods": listed("period"), "ranges": listed("range"), "picks": [{"dataset": a, "field": f} for a, f in sorted(selectable(program))]}


def without_gone_picks(source: str, params) -> dict:
    """`params` without the values picked in a widget the board no longer has (the viewer's layout removed it): a pick nothing on the board offers any more is not a choice that can be
    cleared, so it is dropped rather than refused. Everything else is returned as it was."""
    if not isinstance(params, dict) or not isinstance(params.get("select"), dict):
        return params
    try:
        have = selectable(lang.parse(source))
    except lang.LangSyntaxError:
        return params
    kept = {a: {f: v for f, v in fields.items() if (a, f) in have} for a, fields in params["select"].items() if isinstance(fields, dict)}
    kept = {a: fields for a, fields in kept.items() if fields}
    rest = {k: v for k, v in params.items() if k != "select"}
    return {**rest, **({"select": kept} if kept else {})}


def offered(program: lang.Program, param: str) -> list[tuple[str, lang.Call, dict]]:
    return [c for c in controls_in(program) if c[2]["control"]["param"] == param]


def apply(source: str, params) -> Applied:
    out = Applied()
    if not isinstance(params, dict):
        out.problems.append("parameters must be an object")
        return out
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError as exc:
        out.problems.append(f"the saved view's Lang does not parse ({exc})")
        return out
    unknown = sorted(set(params) - descriptors.CONTROL_PARAMS)
    if unknown:
        out.problems.append(f"unknown parameters {unknown}; a control changes one of {sorted(descriptors.CONTROL_PARAMS)}")
        return out
    bad = out.problems.append

    window = params.get("window")
    if window not in (None, ""):
        selectors = offered(program, "window")
        if not isinstance(window, str) or len(window) > MAX_VALUE:
            bad("window must be a window id")
        elif not selectors:
            bad("this view has no range selector, so its window is not a parameter")
        else:
            for _name, call, desc in selectors:
                for value in _texts(_arg(call, desc, "series")):
                    for _vn, view, vdesc in views_of(program, desc, value):
                        _set_arg(view, vdesc, "window", window)
            out.params["window"] = window

    hidden = params.get("hidden")
    if hidden not in (None, []):
        toggles = offered(program, "hidden")
        offered_keys = {k for _n, call, desc in toggles for k in _texts(_arg(call, desc, "series"))}
        if not isinstance(hidden, list) or not all(isinstance(h, str) for h in hidden) or len(hidden) > MAX_HIDDEN:
            bad("hidden must be a list of series endpoints")
        elif not toggles:
            bad("this view has no series toggle, so no series can be hidden")
        elif set(hidden) - offered_keys:
            bad(f"{sorted(set(hidden) - offered_keys)} cannot be hidden: no series toggle of this view offers them")
        else:
            doomed = {name for _n, call, desc in toggles for key in hidden for name, _c, _d in views_of(program, desc, key)}
            lang.without(program, doomed)
            out.params["hidden"] = sorted(set(hidden))

    group_by = params.get("group_by")
    if group_by not in (None, {}):
        switches = offered(program, "group_by")
        if not isinstance(group_by, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in group_by.items()):
            bad("group_by must map a query id to a field")
        else:
            chosen = {}
            for alias, fld in group_by.items():
                match = [(c, d) for _n, c, d in switches if _text(_arg(c, d, "dataset")) == alias and fld in _texts(_arg(c, d, "fields"))]
                if not match:
                    bad(f"`{fld}` is not a grouping any control of this view offers for `{alias}`")
                    continue
                for _vn, view, vdesc in views_of(program, match[0][1], alias):
                    _set_arg(view, vdesc, "category", fld)
                chosen[alias] = fld
            out.params["group_by"] = chosen

    filters = params.get("filters")
    if filters not in (None, {}):
        offered_filters = {(_text(_arg(c, d, "dataset")), _text(_arg(c, d, "field"))) for _n, c, d in offered(program, "filters")}
        if not isinstance(filters, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in filters.items()):
            bad("filters must map a query id to {field: value}")
        else:
            chosen: dict[str, dict[str, str]] = {}
            for alias, fields in filters.items():
                for fld, value in fields.items():
                    if (alias, fld) not in offered_filters:
                        bad(f"`{fld}` of `{alias}` is not a filter any control of this view offers")
                    elif not isinstance(value, str) or len(value) > MAX_VALUE:
                        bad(f"the filter on `{fld}` needs a value of at most {MAX_VALUE} characters")
                    elif value:  # an empty value is "all": no condition
                        out.filters.append((alias, fld, value))
                        chosen.setdefault(alias, {})[fld] = value
            out.params["filters"] = chosen

    period = params.get("period")
    if period not in (None, {}):
        pickers = offered(program, "period")
        if not isinstance(period, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in period.items()):
            bad("period must map a query id to a period")
        else:
            chosen = {}
            for alias, value in period.items():
                match = [(c, d) for _n, c, d in pickers if _text(_arg(c, d, "dataset")) == alias]
                if not match:
                    bad(f"`{alias}` has no period picker in this view")
                elif value and value not in PERIOD_DAYS:
                    bad(f"`{value}` is not a period a picker offers ({', '.join(PERIOD_DAYS)}, or all)")
                elif value:  # empty is "all": no condition
                    out.periods.append((alias, _text(_arg(match[0][0], match[0][1], "field")) or "", value))
                    chosen[alias] = value
            out.params["period"] = chosen

    ranges = params.get("range")
    if ranges not in (None, {}):
        pickers = offered(program, "range")
        if not isinstance(ranges, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in ranges.items()):
            bad("range must map a query id to {from, to}")
        else:
            chosen = {}
            for alias, ends in ranges.items():
                match = [(c, d) for _n, c, d in pickers if _text(_arg(c, d, "dataset")) == alias]
                first, last = ends.get("from") or "", ends.get("to") or ""
                if not match:
                    bad(f"`{alias}` has no date range filter in this view")
                elif set(ends) - {"from", "to"} or not all(isinstance(v, str) for v in (first, last)):
                    bad("a date range is {from, to}, each an ISO date")
                elif not all(_iso_day(v) for v in (first, last) if v):
                    bad("a date range's ends are ISO dates (YYYY-MM-DD)")
                elif first and last and first > last:
                    bad(f"the range starts ({first}) after it ends ({last})")
                elif first or last:  # both empty is "all": no condition
                    out.ranges.append((alias, _text(_arg(match[0][0], match[0][1], "field")) or "", first, last))
                    chosen[alias] = {k: v for k, v in (("from", first), ("to", last)) if v}
            out.params["range"] = chosen

    select = params.get("select")
    if select not in (None, {}):
        picks = selectable(program)
        if not isinstance(select, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in select.items()):
            bad("select must map a query id to {field: value}")
        else:
            chosen = {}
            for alias, fields in select.items():
                for fld, value in fields.items():
                    if (alias, fld) not in picks:
                        bad(f"`{fld}` of `{alias}` is not something a widget of this view lets a viewer pick")
                    elif not isinstance(value, str) or len(value) > MAX_VALUE:
                        bad(f"a pick on `{fld}` needs a value of at most {MAX_VALUE} characters")
                    elif value:  # empty is "nothing picked": no condition
                        out.selects.append((alias, fld, value))
                        chosen.setdefault(alias, {})[fld] = value
            out.params["select"] = chosen

    out.params = {k: v for k, v in out.params.items() if v}
    out.lang = lang.unparse(program)
    return out
