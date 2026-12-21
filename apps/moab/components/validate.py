"""Validate composer-produced Lang against the registry and the viewer's scope.

The gate every composition passes before it is rendered or stored:
  * parses as Lang; one `root = Stack([...])`; every statement is a registry component call;
  * only components in the viewer's role subset (component domains intersect the role's read domains);
  * fact props hold endpoint keys (strings) that exist, are in the viewer's scope, and are of an accepted kind;
  * the digit-free contract (U3): no numeric literal (X2), no digits in free text, no digits in statement names; the only
    digits Lang may contain are inside endpoint keys that exist in the catalog. Values come from facts at render time;
  * a series-bound component (SeriesChart, AreaChart, MultiSeriesChart, Sparkline, a MetricTile's trend) binds only endpoints that return a series, and one composition carries at most
    `MAX_SERIES` of them (the committee's render cap: eight); a log-bound one (OutageHistory, StatusRoster) binds only an endpoint of the
    kind it accepts, at most `MAX_LOGS` (four) per composition;
  * everything is reachable from root; a board's root is a Dashboard, whose children, rows, cards and parts each hold only what their descriptor's `holds` names (#362);
  * when the caller composes (`compose=True`: a model's answer, never a stored or hand-authored one), the composition rules (#253, `composition.py`): one hero, the fixed reading order, the table caps.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from ..scope import DOMAINS, Scope

from . import composition, descriptors, lang

MAX_CHARS = 12000  # a board (#362) is a grid of nested calls: room for four sections of cards and their parts
MAX_STATEMENTS = 90
MAX_TEXT = 200
MAX_REFS_PER_PROP = 12
MAX_SERIES = 8  # render cap (committee, issue #7): series bound in one composition
MAX_LOGS = 4    # render cap, S6: log components (outage history, status roster, problems rollup) in one composition; each carries up to a window of records
LOG_WINDOW = "week"  # the window of a log-bound component that takes none (the status roster is current, not windowed): the log seam's default, which the pack declares (a contract test holds them equal)
IDENTIFIER = re.compile(r"^[A-Za-z_]+$")  # statement names: letters and underscores only, so Lang carries no digits
KEY_SHAPE = re.compile(r"^[a-z]+\.[a-z0-9-]+\.[a-z0-9-]+\.[a-z0-9_*-]+$")


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    series: list[tuple[str, str, str]] = field(default_factory=list)  # (endpoint key, window name, bucket or "") per series-bound component, in Lang order
    datasets: list[str] = field(default_factory=list)  # the query aliases the composition reads (integration surface), in first-use order
    dataset_fields: dict[str, list[str]] = field(default_factory=dict)
    logs: list[tuple[str, str, dict]] = field(default_factory=list)  # (endpoint key, window name, options) per log-bound component (OutageHistory)
    program: lang.Program | None = None

    @property
    def ok(self) -> bool:
        return not self.errors


def log_options(call: lang.Call, props: list[dict]) -> dict:
    """The filters a log-bound component carries beside its window: every other enum or text prop except the label, as written or by
    default (the reader applies them before it cuts the list)."""
    out = {}
    for i, prop in enumerate(props):
        if prop["type"] in ("enum", "text") and prop["name"] not in ("window", "label"):
            arg = call.args[i] if i < len(call.args) else None
            out[prop["name"]] = arg.value if isinstance(arg, lang.Str) else prop.get("default", "")
    return out


def window_of(call: lang.Call, props: list[dict], fallback: str) -> str:
    """The window a series- or log-bound call draws: its `window` argument as written, else that prop's default, else `fallback`."""
    prop = next((q for q in props if q["name"] == "window"), None)
    at = props.index(prop) if prop else None
    arg = call.args[at] if at is not None and at < len(call.args) else None
    return arg.value if isinstance(arg, lang.Str) else (prop or {}).get("default", fallback)


def bucket_of(call: lang.Call, props: list[dict]) -> str:
    """The `bucket` a series-bound call asks for, as written ("" when it names none, which leaves the points as recorded)."""
    prop = next((q for q in props if q["name"] == "bucket"), None)
    at = props.index(prop) if prop else None
    arg = call.args[at] if at is not None and at < len(call.args) else None
    return arg.value if isinstance(arg, lang.Str) else ""


def _required_by(call: lang.Call, props: list[dict], prop: dict) -> bool:
    """A prop may be required only when another prop holds one of some values (`required_when`: a StatTile's field is needed to sum, not to count)."""
    for other, values in (prop.get("required_when") or {}).items():
        at = next((i for i, p in enumerate(props) if p["name"] == other), None)
        arg = call.args[at] if at is not None and at < len(call.args) else None
        if isinstance(arg, lang.Str) and arg.value in values:
            return True
    return False


def manifest_for(scope: Scope | None, surface: str = "composer") -> dict:
    """The registry subset for a role: components whose domains intersect the role's read domains. `surface` is the generator the vocabulary is for: the composer's
    (the default, unchanged) or the integration-schema surface (#204); a component declares `surfaces` and is the composer's alone when it declares none."""
    registry = descriptors.load()
    components = [c for c in registry["components"] if surface in c.get("surfaces", ["composer"])]
    if scope is not None:
        components = [c for c in components if set(c["domains"]) & set(scope.read_domains)]
    return {"version": registry["version"], "structure": registry["structure"], "components": components}


def catalog_for(scope: Scope | None) -> dict:
    """Every registered component across every surface (the composer's and the integration-schema's), for the help guide: the same descriptors `manifest_for` filters, in
    registry order, each with the `surfaces` it declares. With a scope, only components whose domains intersect the role's read domains."""
    registry = descriptors.load()
    components = registry["components"]
    if scope is not None:
        components = [c for c in components if set(c["domains"]) & set(scope.read_domains)]
    return {"version": registry["version"], "structure": registry["structure"], "components": components}


def validate(
    source: str, *, scope: Scope | None, endpoint: Callable[[str], object | None] | None = None, check_kinds: bool = True,
    surface: str = "composer", datasets: dict[str, dict[str, str]] | None = None, hidden: frozenset = frozenset(), compose: bool = False,
    row_limits: dict[str, int] | None = None, dataset_columns: dict[str, str] | None = None, allow_trailing_evidence: bool = False,
) -> Validation:
    """`endpoint(key)` returns an object with .domain .public .kind .active .is_family, or None. With endpoint=None
    (descriptor examples) only the key shape and domain are checked.

    The integration surface (#204) binds no endpoint: `datasets` maps each query alias of one generation to {column: field type} (the columns its query selects, all
    declared by the integration's schema). A dataset prop must name an alias, and a field prop must name a column of the dataset its `of` prop names, of an accepted type:
    a field the schema (or the query) does not have is an error, never rendered.

    `hidden` is the set of series endpoints a viewer has switched off with a SeriesToggle (#238): the re-run drops their charts, so a control that still names one is not a control with no
    view to change (the viewer can bring it back).

    `compose` holds the composition to the rules of `composition.py` (#253), a violation being an error like any other, so the generator's repair loop sends it back. It is on where a model writes
    the Lang (the composer, the explorer, an integration's generation) and off for Lang that is only being re-checked (a pin, a saved view, a hand-authored template), which a rule added
    later must not turn into an error. `allow_trailing_evidence` is that repair for an assisted ask: a chart may follow the records the question asked for, and is not sent back to be moved
    in front of them. `row_limits` is each query alias's limit (the integration surface), for the table row cap."""
    result = Validation()
    err = result.errors.append
    if len(source) > MAX_CHARS:
        err(f"program is longer than {MAX_CHARS} characters")
        return result
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError as exc:
        err(f"syntax error, {exc}")
        return result
    result.program = program
    if len(program.statements) > MAX_STATEMENTS:
        err(f"more than {MAX_STATEMENTS} statements")
        return result

    manifest = manifest_for(scope, surface)
    components = {c["name"]: c for c in manifest["components"]}
    structure = manifest["structure"]
    statements: dict[str, lang.Statement] = {}
    for st in program.statements:
        if st.name in statements:
            err(f"line {st.line}: `{st.name}` is defined twice")
        statements[st.name] = st
    if "root" not in statements:
        err("no `root = Stack([...])` statement")
        return result
    root = statements["root"].expr
    roots = (structure["name"], *(n for n in ("Dashboard",) if n in components))  # a board's root is a Dashboard (#362), where the surface offers the board library
    if not (isinstance(root, lang.Call) and root.name in roots):
        err(f"line {statements['root'].line}: root must be a {' or '.join(f'{n}(...)' for n in roots)} call")
        return result

    for st in program.statements:
        if not IDENTIFIER.match(st.name):
            err(f"line {st.line}: statement name `{st.name}` must use letters and underscores only (no digits)")
        for node in lang.walk(st.expr):
            if isinstance(node, lang.Num):
                err(f"line {node.line}: numeric literal {node.value:g} is not allowed; every number must come from a fact reference")
            elif isinstance(node, lang.Lit) and node.value is not None:
                err(f"line {node.line}: boolean literals are not part of this dialect")

    def check_ref(key: object, prop: dict, line: int) -> None:
        if not isinstance(key, str):
            err(f"line {line}: `{prop['name']}` needs endpoint key strings")
            return
        if not KEY_SHAPE.match(key):
            err(f"line {line}: `{key}` is not a fact endpoint key (domain.system.level.signal)")
            return
        if endpoint is None:
            if key.split(".")[0] not in DOMAINS:
                err(f"line {line}: `{key}` has an unknown domain")
            return
        info = endpoint(key)
        visible = info is not None and scope is not None and scope.can_read(info.domain)
        if not visible or not info.active and not info.is_family:
            err(f"line {line}: unknown fact endpoint `{key}` (not in the catalog, or outside this role's scope)")
            return
        if info.is_family and not prop.get("allow_family"):
            err(f"line {line}: `{prop['name']}` takes a single endpoint, not the family `{key}`")
        if prop.get("series") and not info.series:
            err(f"line {line}: `{key}` has no series (it holds only its latest value); `{prop['name']}` takes series endpoints")
        if check_kinds and info.kind not in prop["accepts"]:
            err(f"line {line}: `{prop['name']}` accepts kinds {prop['accepts']} but `{key}` is {info.kind}")
        if key not in result.refs:
            result.refs.append(key)

    def check_text(node: object, prop: dict, line: int) -> None:
        if not isinstance(node, lang.Str):
            err(f"line {line}: `{prop['name']}` needs a quoted string")
            return
        if len(node.value) > MAX_TEXT:
            err(f"line {line}: `{prop['name']}` is longer than {MAX_TEXT} characters")
        if not prop.get("allow_digits") and re.search(r"\d", node.value):
            err(f"line {line}: `{prop['name']}` contains digits; measured values must come from facts, not text")

    referenced: set[str] = set()
    checked: set[str] = set()  # statements already checked in the context of the component that holds them (a board's nested parts read their parent's dataset)

    def held(item, prop: dict, parent: str, named: dict) -> None:
        """One component a board container holds (`holds`): written inline or named by a statement, of a kind the prop holds, checked in the context of its holder (its `dataset`)."""
        target = None
        if isinstance(item, lang.Ref):
            referenced.add(item.name)
            target = statements.get(item.name)
            if target is None:
                err(f"line {item.line}: `{item.name}` is used but never defined")
                return
            if item.name in checked:
                err(f"line {item.line}: `{item.name}` is used more than once; a board component belongs to one place")
                return
            call = target.expr
        elif isinstance(item, lang.Call):
            call = item
        else:
            err(f"line {item.line}: {parent} holds components: names or calls")
            return
        if not isinstance(call, lang.Call):
            err(f"line {item.line}: `{item.name}` must be defined as a component call")
            return
        if call.name not in prop["holds"]:
            err(f"line {call.line}: {parent}'s `{prop['name']}` holds {' or '.join(prop['holds'])}, not {call.name}")
            return
        if target is not None:
            checked.add(target.name)
        check_call(call, top=False, inherit=named)

    def check_call(call: lang.Call, *, top: bool, inherit: dict | None = None) -> None:
        desc = structure if call.name == structure["name"] else components.get(call.name)
        if desc is None:
            err(f"line {call.line}: component `{call.name}` is not available (unknown, or outside this role's registry subset)")
            return
        if call.name == structure["name"] and not top:
            err(f"line {call.line}: Stack cannot be nested")
        if call.name not in result.components:
            result.components.append(call.name)
        props = desc["props"]
        if len(call.args) > len(props):
            err(f"line {call.line}: {call.name} takes at most {len(props)} arguments, got {len(call.args)}")
        named: dict[str, str] = {}  # dataset prop name -> the alias this call bound it to
        for i, prop in enumerate(props):
            arg = call.args[i] if i < len(call.args) else None
            required = prop["required"] or _required_by(call, props, prop)
            if arg is None or (isinstance(arg, lang.Lit) and arg.value is None):
                if required:
                    err(f"line {call.line}: {call.name} is missing required argument `{prop['name']}` (position {i + 1})")
                continue
            kind = prop["type"]
            if kind == "text":
                check_text(arg, prop, call.line)
            elif kind == "enum":
                matched = isinstance(arg, lang.Str) and arg.value in prop.get("values", [])
                pattern = prop.get("pattern")
                if not matched and pattern and isinstance(arg, lang.Str) and re.fullmatch(pattern, arg.value):
                    matched = True
                if not matched:
                    err(f"line {call.line}: `{prop['name']}` must be one of {prop.get('values', [])}")
            elif kind == "fact_ref":
                check_ref(arg.value if isinstance(arg, lang.Str) else None, prop, call.line)
                if (prop.get("series") or prop.get("log")) and isinstance(arg, lang.Str):
                    window = window_of(call, props, LOG_WINDOW if prop.get("log") else "")
                    if prop.get("series"):
                        result.series.append((arg.value, window, bucket_of(call, props)))
                    else:
                        result.logs.append((arg.value, window, log_options(call, props)))
            elif kind == "dataset_ref":
                alias = arg.value if isinstance(arg, lang.Str) else None
                if alias is None or (dataset_columns is None and alias not in (datasets or {})):
                    err(f"line {call.line}: `{prop['name']}` must name one of this generation's queries ({sorted(datasets or {})}), got {alias!r}")
                else:
                    named[prop["name"]] = alias
                    if alias not in result.datasets:
                        result.datasets.append(alias)
            elif kind in ("field_ref", "field_ref_list"):
                alias = named.get(prop["of"]) or (inherit or {}).get(prop["of"])  # a part (a Column, a Series, a Trend) reads the dataset of the component that holds it
                items = arg.items if isinstance(arg, lang.Arr) else [arg]
                if kind == "field_ref_list" and (not isinstance(arg, lang.Arr) or not arg.items):
                    err(f"line {call.line}: `{prop['name']}` needs a non-empty array of field names")
                    continue
                if len(items) > MAX_REFS_PER_PROP:
                    err(f"line {call.line}: `{prop['name']}` lists more than {MAX_REFS_PER_PROP} fields")
                for item in items:
                    column = item.value if isinstance(item, lang.Str) else None
                    columns = dataset_columns if dataset_columns is not None else (datasets or {}).get(alias, {})
                    if alias is None:
                        err(f"line {call.line}: `{prop['name']}` needs a valid `{prop['of']}` first")
                    elif column not in columns:
                        err(f"line {call.line}: `{column}` is not a field of dataset `{alias}` (its fields: {sorted(columns)}); a field the integration's schema does not declare is never rendered")
                    elif prop.get("field_types") and columns[column] not in prop["field_types"]:
                        err(f"line {call.line}: `{prop['name']}` takes a field of type {prop['field_types']}; `{column}` is {columns[column]}")
                    elif dataset_columns is not None:
                        fields = result.dataset_fields.setdefault(alias, [])
                        if column not in fields:
                            fields.append(column)
            elif kind == "fact_ref_list":
                if not isinstance(arg, lang.Arr):
                    err(f"line {call.line}: `{prop['name']}` needs an array of endpoint keys")
                else:
                    if len(arg.items) > MAX_REFS_PER_PROP:
                        err(f"line {call.line}: `{prop['name']}` lists more than {MAX_REFS_PER_PROP} endpoints")
                    for item in arg.items:
                        check_ref(item.value if isinstance(item, lang.Str) else None, prop, call.line)
                        if prop.get("series") and not desc.get("control") and isinstance(item, lang.Str):  # a series list (MultiSeriesChart): each member is one series of the composition, drawn in the one window; a control's list (#238) only names the series of the charts it governs, which draw them, so it adds none
                            result.series.append((item.value, window_of(call, props, ""), bucket_of(call, props)))
            elif kind == "part":
                if isinstance(arg, lang.Arr):
                    err(f"line {call.line}: `{prop['name']}` takes one component, not a list")
                else:
                    held(arg, prop, call.name, named)
            elif kind == "children":
                if not isinstance(arg, lang.Arr) or not arg.items:
                    err(f"line {call.line}: `{prop['name']}` needs a non-empty array of component names")
                    continue
                if prop.get("holds"):  # the board library (#362): a container names what it may hold
                    for item in arg.items:
                        held(item, prop, call.name, named)
                    continue
                for item in arg.items:
                    held_kind = (statements[item.name].expr if isinstance(item, lang.Ref) and item.name in statements else item)
                    if isinstance(held_kind, lang.Call) and (components.get(held_kind.name) or {}).get("layer") == "board":
                        err(f"line {item.line}: {held_kind.name} is a board component: a board's root is a Dashboard, and a Stack never holds one")
                    if isinstance(item, lang.Ref):
                        referenced.add(item.name)
                        target = statements.get(item.name)
                        if target is None:
                            err(f"line {item.line}: `{item.name}` is used but never defined")
                        elif not isinstance(target.expr, lang.Call) or target.expr.name == structure["name"]:
                            err(f"line {item.line}: `{item.name}` must be defined as a component call")
                    elif isinstance(item, lang.Call):
                        check_call(item, top=False)
                    else:
                        err(f"line {item.line}: Stack children must be component names or component calls")

    check_call(root, top=True)
    _check_controls(program, err, hidden)
    for st in program.statements:
        if st.name == "root":
            continue
        if not isinstance(st.expr, lang.Call) or st.expr.name == structure["name"]:
            err(f"line {st.line}: `{st.name}` must be a component call")
            continue
        if st.name not in checked:  # a board's nested parts were checked where they sit, with their holder's dataset
            check_call(st.expr, top=False)
        if st.name not in referenced:
            err(f"line {st.line}: `{st.name}` is defined but not reachable from root (list it in the Stack)")
    if len(result.series) > MAX_SERIES:
        err(f"{len(result.series)} series in one composition; the render cap is {MAX_SERIES}")
    if len(result.logs) > MAX_LOGS:
        err(f"{len(result.logs)} logs (outage histories, status rosters or problems rollups) in one composition; the render cap is {MAX_LOGS}")
    _digit_contract(source, result)
    if compose and not result.errors:  # the order of a composition that is not even valid would be noise on top of what is wrong
        result.errors.extend(composition.violations(
            program, components, structure["name"], row_limits, allow_trailing_evidence=allow_trailing_evidence,
        ))
    return result


def _check_controls(program: lang.Program, err, hidden: frozenset = frozenset()) -> None:
    """A control is offered only when the view it attaches to is in the composition (#238): each series endpoint or query a control names must be drawn by one of the view components the
    control declares, or it would offer a parameter that changes nothing. (That the endpoint or query itself exists, is in scope and has the right type is the prop checks above.)"""
    from . import controls

    for name, call, desc in controls.controls_in(program):
        bind = desc["control"]["bind"]
        values = [p for p in desc["props"] if p["type"] == ("fact_ref_list" if bind == "fact" else "dataset_ref")]
        for prop in values:
            arg = controls._arg(call, desc, prop["name"])
            for value in (controls._texts(arg) if bind == "fact" else [controls._text(arg)]):
                if value is not None and value not in hidden and not controls.views_of(program, desc, value):
                    err(f"line {call.line}: `{name}` ({call.name}) offers a change to `{value}`, but no {' or '.join(desc['control']['views'])} in this composition shows it")


def _digit_contract(source: str, result: Validation) -> None:
    """Belt and braces for U3: remove the validated endpoint keys (the only strings allowed to carry digits); any digit
    left anywhere in the source (names, text, stray tokens) violates the contract."""
    def strip_ref(match: re.Match) -> str:
        return '""' if match.group(0)[1:-1] in result.refs else match.group(0)

    residual = re.sub(r'"(?:[^"\\]|\\.)*"', strip_ref, source)
    if re.search(r"\d", residual) and not any("digit" in e or "numeric" in e for e in result.errors):
        result.errors.append("digits appear outside fact references; Lang carries references only, never numbers")
