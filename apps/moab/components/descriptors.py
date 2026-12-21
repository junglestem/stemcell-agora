"""Loading and contract-checking the versioned component descriptors (apps/registry/descriptors/*.json).

The descriptors are the source of truth for the composer's vocabulary: the Python validator, the composer prompt
and the browser renderer are all built from them. `check()` is the contract; it runs at load time and in the
`contracts` CI check, so a descriptor missing domains, semantics or an example fails the build (X6).
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from ..scope import DOMAINS

DESCRIPTOR_DIR = Path(__file__).resolve().parent / "descriptors"
PROP_TYPES = {"text", "enum", "fact_ref", "fact_ref_list", "children", "part", "dataset_ref", "field_ref", "field_ref_list"}
CHILD_PROP_TYPES = {"children", "part"}  # a prop that holds components: a list (`children`) or one (`part`); on the board library it names what it may hold (`holds`, #362)
DATASET_PROP_TYPES = {"dataset_ref", "field_ref", "field_ref_list"}  # the integration surface (#204): a query's alias, and fields of the dataset it names
SURFACES = ("composer", "integration")  # which generator may use a component; absent means the composer only (the established surface)
FIELD_TYPES = ("string", "decimal", "integer", "date", "boolean", "enum")
VOCABULARIES = {"window"}  # an enum prop may take its values from a declared vocabulary instead of listing them; today the time domain's windows (#167)
FACT_PROP_TYPES = {"fact_ref", "fact_ref_list"}
COMPONENTS = (
    "SectionTitle", "AttentionItem", "HealthItem", "MetricTile", "GateStepper", "CostBars", "MergeItem", "NoteCard", "SeriesChart", "OutageHistory", "StatusRoster", "ProblemsRollup",
    "MultiSeriesChart", "AreaChart", "Gauge", "Sparkline",  # the display visualization set, wave 1 (#237): series, metric and gauge forms over endpoints
    "RangeSelector", "SeriesToggle",  # interactive controls (#238): they re-run the saved view they sit in
)
INTEGRATION_COMPONENTS = ("DataTable", "StatTile", "BarChart", "PieChart", "StackedBarChart", "ScatterPlot", "TableFilter", "GroupBySwitch")  # the integration-schema surface only (#204, #237, #238); SectionTitle and NoteCard above are shared with it
CONTROL_PARAMS = {"window", "hidden", "filters", "group_by", "period", "range", "select"}  # the parameters of a saved view's bound query a control may change (#238); `controls.py` applies each
CONTROL_BINDS = {"fact", "dataset"}  # what the views a control governs are bound to: a series endpoint, or a query's alias
TIERS = ("headline", "evidence", "detail", "notes")  # the fixed reading order of a composition (#253; `composition.py` states the rules)
FREE_TIER = "free"  # a title or a control: placed beside what it labels or governs, so it has no place in the order
CAP_NAMES = ("columns", "rows")  # what a component may cap: the columns it lists, the rows it shows
BOARD_COMPONENTS = (
    "Dashboard", "Section", "Row", "Card",  # structure: the grid a board is laid out on
    "FilterBar", "PeriodPicker", "DateRangeFilter", "SelectFilter",  # filters: the bar and its controls (#362: the period picker in phase 1, the date range and the dimension picker in WS9)
    "Kpis", "Kpi", "Trend",  # metrics: a strip of tiles, each optionally with a trend
    "Table", "Column",  # tables
    "TimeSeries", "Series",  # trends
    "Bars", "Leaderboard",  # comparison
    "Donut",  # composition
)  # the board library (#362, phase 1): Moab-native renderers for the @openuidev/dashboard-library catalog's names; docs/board-library.md is the inventory and its status
BOARD_TIER = "board"  # where a board component sits in the reading order: nowhere. The board's own grid (Dashboard, Section, Row, Card) places it, and a Stack refuses it
LAYERS = ("board",)  # `layer` on a descriptor: the library a component belongs to besides the answer vocabulary
STRUCTURE = "Stack"
NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")


class RegistryContractError(Exception):
    pass


def check(d: dict) -> list[str]:
    """Contract problems for one descriptor (empty list = conformant)."""
    name = d.get("name", "<unnamed>")
    problems: list[str] = []

    def bad(msg: str) -> None:
        problems.append(f"{name}: {msg}")

    if not isinstance(d.get("name"), str) or not NAME_RE.match(d["name"]):
        bad("name must be a CamelCase string")
    if not isinstance(d.get("version"), int) or d["version"] < 1:
        bad("version must be a positive integer")
    kind = d.get("kind")
    if kind not in ("component", "structure"):
        bad("kind must be 'component' or 'structure'")
    if not isinstance(d.get("summary"), str) or not d["summary"].strip():
        bad("summary is required")
    sem = d.get("semantics")
    if not isinstance(sem, dict) or not str(sem.get("purpose", "")).strip():
        bad("semantics.purpose is required")
    else:
        for field in ("use_when", "avoid_when"):
            if not isinstance(sem.get(field), list) or not sem[field] or not all(isinstance(x, str) and x.strip() for x in sem[field]):
                bad(f"semantics.{field} must be a non-empty list of strings")
    surfaces = d.get("surfaces", ["composer"])
    if not isinstance(surfaces, list) or not surfaces or not set(surfaces) <= set(SURFACES):
        bad(f"surfaces must be a non-empty list within {list(SURFACES)}")
    if kind == "component":
        domains = d.get("domains")
        if not isinstance(domains, list) or not domains:
            bad("domains is required and must be non-empty")
        elif not set(domains) <= set(DOMAINS):
            bad(f"domains must be within {list(DOMAINS)}")
    layer = d.get("layer")
    if layer is not None and layer not in LAYERS:
        bad(f"layer must be one of {list(LAYERS)}")
    part_of = d.get("part_of")
    if part_of is not None and not (layer == "board" and isinstance(part_of, list) and part_of and all(isinstance(n, str) for n in part_of)):
        bad("part_of is a non-empty list of component names, on a board component: the parents whose dataset a part's fields read")
    if d.get("lists_choices") is not None and not (d["lists_choices"] is True and isinstance(d.get("control"), dict) and d["control"].get("param") == "filters" and d["control"].get("bind") == "dataset"):
        bad("lists_choices marks an equality filter control (param filters, bound to a dataset) whose choices the server reads from the snapshot")
    selects = d.get("selects")
    if selects is not None:  # a widget a viewer can pick a value in (#362, WS9): which of its field props the pick is on. The pick becomes a condition on the widget's own query (and its peers'), so it needs a dataset
        by_name = {p.get("name"): p for p in d.get("props") or [] if isinstance(p, dict)}
        if not (layer == "board" and isinstance(selects, str) and by_name.get(selects, {}).get("type") == "field_ref" and "dataset" in by_name):
            bad("selects names the widget's own field_ref prop whose value a viewer can pick, on a board component that has a dataset")
    examples = d.get("examples")
    if not isinstance(examples, list) or not examples or not all(isinstance(x, str) and x.strip() for x in examples):
        bad("at least one example is required")
    control = d.get("control")
    if control is not None:  # an interactive control (#238): it manipulates the saved-view reproduction binding, so it declares which parameter and which views
        if not (isinstance(control, dict) and control.get("param") in CONTROL_PARAMS and control.get("bind") in CONTROL_BINDS and control.get("binding") == "saved_view"
                and isinstance(control.get("views"), list) and control["views"] and all(isinstance(v, str) for v in control["views"])):
            bad(f"control must be {{param (one of {sorted(CONTROL_PARAMS)}), bind (one of {sorted(CONTROL_BINDS)}), views (component names), binding: saved_view}}")
        if d.get("requires_saved_view") is not True:
            bad("a control must declare requires_saved_view: true (it has nothing to re-run without a saved-view binding)")
    elif d.get("requires_saved_view") is not None and not (layer == "board" and d["requires_saved_view"] is True):
        bad("requires_saved_view belongs to controls only (and the board's FilterBar, which holds only controls)")
    composition = d.get("composition")
    if kind == "component":
        if not (isinstance(composition, dict) and composition.get("tier") in (*TIERS, FREE_TIER, BOARD_TIER)):
            bad(f"composition.tier is required and must be one of {[*TIERS, FREE_TIER, BOARD_TIER]} (where the component sits in an answer's reading order)")
        elif (composition["tier"] == BOARD_TIER) != (layer == "board"):
            bad("the board tier and the board layer go together: a board component declares both, no other component declares either")
        else:
            if composition.get("hero") is not None and not (composition["hero"] is True and composition["tier"] == "headline"):
                bad("composition.hero marks a headline component: it is true and the tier is headline")
            caps = composition.get("caps")
            if caps is not None and not (isinstance(caps, dict) and caps and set(caps) <= set(CAP_NAMES) and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in caps.values())):
                bad(f"composition.caps must be positive whole numbers for {list(CAP_NAMES)}")
            if set(composition) - {"tier", "hero", "caps"}:
                bad("composition holds only tier, hero and caps")
    elif composition is not None:
        bad("composition belongs to components, not the structure")
    props = d.get("props")
    if not isinstance(props, list) or not props:
        bad("props must be a non-empty list")
        props = []
    seen = set()
    has_fact_prop = False
    has_dataset_prop = False
    for p in props:
        pname = p.get("name")
        if not pname or pname in seen:
            bad(f"prop name missing or duplicated: {pname!r}")
        seen.add(pname)
        ptype = p.get("type")
        if ptype not in PROP_TYPES:
            bad(f"prop {pname}: type must be one of {sorted(PROP_TYPES)} (a numeric type is not allowed: values come from facts)")
            continue
        if not isinstance(p.get("required"), bool) or not str(p.get("description", "")).strip():
            bad(f"prop {pname}: required (bool) and description are mandatory")
        if p.get("series") and ptype not in FACT_PROP_TYPES:
            bad(f"prop {pname}: `series` marks a fact_ref (or a list of them) that takes only series endpoints")
        if p.get("log") and ptype != "fact_ref":
            bad(f"prop {pname}: `log` marks a fact_ref that takes only log endpoints")
        if ptype in DATASET_PROP_TYPES:
            has_dataset_prop = True
            if ptype != "dataset_ref" and p.get("of") not in seen - {pname} and not (part_of and p.get("of") == "dataset"):  # a part (a Column, a Series) reads the dataset of the component that holds it
                bad(f"prop {pname}: a field prop names the dataset prop it reads (`of`), declared before it")
            if p.get("field_types") is not None and not (isinstance(p["field_types"], list) and set(p["field_types"]) <= set(FIELD_TYPES)):
                bad(f"prop {pname}: field_types must be within {list(FIELD_TYPES)}")
        if p.get("holds") is not None and not (ptype in CHILD_PROP_TYPES and layer == "board" and isinstance(p["holds"], list) and p["holds"] and all(isinstance(n, str) for n in p["holds"])):
            bad(f"prop {pname}: `holds` names the board components a children or part prop may hold, on a board component")
        if ptype in CHILD_PROP_TYPES and layer == "board" and not p.get("holds"):
            bad(f"prop {pname}: a board component's children or part prop must say what it holds (`holds`)")
        if ptype in FACT_PROP_TYPES:
            has_fact_prop = True
            if not p.get("accepts") or not all(isinstance(k, str) for k in p["accepts"]):
                bad(f"prop {pname}: fact props must declare `accepts` (the endpoint kinds they take)")
        if ptype == "enum":
            if "vocabulary" in p:
                if p["vocabulary"] not in VOCABULARIES:
                    bad(f"prop {pname}: vocabulary must be one of {sorted(VOCABULARIES)}")
            pattern = p.get("pattern")
            if pattern is not None:
                if not isinstance(pattern, str) or not pattern.strip():
                    bad(f"prop {pname}: pattern must be a non-empty string")
                else:
                    try:
                        re.compile(pattern)
                    except re.error as exc:
                        bad(f"prop {pname}: pattern does not compile ({exc})")
            if not p.get("values") and not pattern and "vocabulary" not in p:
                bad(f"prop {pname}: enum needs values")
    if kind == "component":
        rendering = d.get("fact_rendering")
        has_fact_prop = has_fact_prop or has_dataset_prop  # a dataset is staged facts too: it shows its age and mode like any fact
        if has_fact_prop and set(rendering or []) != {"age", "mode"}:
            bad("fact-bound components must declare fact_rendering ['age', 'mode'] (every rendered fact shows its age and mode)")
        if not has_fact_prop and rendering:
            bad("components without fact props must not declare fact_rendering")
        for field in ("empty_behavior", "stale_behavior"):
            if not str(d.get(field, "")).strip():
                bad(f"{field} is required")
    return problems


def _check_holds(components: list[dict]) -> list[str]:
    """The board library's wiring across descriptors: what a prop holds is a board component, and a part's declared parents hold it back (so a part cannot be orphaned or claimed by a stranger)."""
    by_name = {d["name"]: d for d in components}
    problems = []
    for d in components:
        for p in d["props"]:
            for held in p.get("holds") or []:
                if by_name.get(held, {}).get("layer") != "board":
                    problems.append(f"{d['name']}: prop {p['name']} holds `{held}`, which is not a board component")
        for parent in d.get("part_of") or []:
            holders = {h for q in by_name.get(parent, {}).get("props", []) for h in q.get("holds") or []}
            if d["name"] not in holders and by_name.get(parent, {}).get("layer") == "board":
                problems.append(f"{d['name']}: part_of {parent}, but {parent} does not hold a {d['name']}")
    return problems


def _derive(components: list[dict]) -> list[str]:
    """Fill each prop that names a vocabulary from that vocabulary's one declaration, so the validator, the composer's prompt block and the browser's schema agree (RE-7).
    Returns the problems (a default that the vocabulary does not hold)."""
    from ..semantics import windows as semantics  # the time domain owns the window vocabulary; the registry reads it, never copies it

    problems = []
    for d in components:
        for p in d.get("props", []):
            if p.get("vocabulary") and (p.get("values") or p.get("pattern")):
                problems.append(f"{d.get('name')}: prop {p.get('name')}: a prop with a vocabulary takes its values from it; it must not list `values` or a `pattern` of its own (one declaration)")
            if p.get("vocabulary") == "window":
                p["values"] = semantics.window_values()
                p["pattern"] = semantics.window_pattern()
                default = p.get("default")
                if default is not None and default not in p["values"] and not re.fullmatch(p["pattern"], default):
                    problems.append(f"{d.get('name')}: prop {p.get('name')}: default {default!r} is not a window the time domain declares")
    return problems


@lru_cache(maxsize=1)
def load() -> dict:
    """Return the process-cached registry used by the composer."""
    return read_registry()


def read_registry() -> dict:
    """All descriptors: {'version', 'structure', 'components': [..] in file order}. Raises on any contract problem."""
    meta = json.loads((DESCRIPTOR_DIR / "_registry.json").read_text())
    structure = json.loads((DESCRIPTOR_DIR / "_structure.json").read_text())
    names = (*COMPONENTS, *INTEGRATION_COMPONENTS, *BOARD_COMPONENTS)
    components = [json.loads((DESCRIPTOR_DIR / f"{n}.json").read_text()) for n in names]
    problems = [p for d in [structure, *components] for p in check(d)]  # the authored files, as written: a prop with a vocabulary lists no values of its own
    problems += _derive(components)
    problems += _check_holds(components)
    extra = sorted(f.stem for f in DESCRIPTOR_DIR.glob("*.json") if not f.stem.startswith("_") and f.stem not in names)
    if extra:
        problems.append(f"descriptor files not in the registry's component list: {extra}")
    if problems:
        raise RegistryContractError("\n".join(problems))
    return {"version": meta["registry_version"], "structure": structure, "components": components}
