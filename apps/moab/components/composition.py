"""The composition rule set (#253): HOW an answer is composed from the component catalog, stated once.

This module is the one canonical place. Everything else derives from it, and a test fails when they drift (the help guide's single-source discipline, #239):

  * `docs/composition.md` carries `rules_markdown()` and `tiers_markdown()` verbatim between its markers (`test_composition.DocSyncTests`);
  * the composer prompt and a literal integration prompt carry `prompt_block()` (the same statements, `test_composition.PromptSyncTests`); an assisted
    integration prompt carries `prompt_block(assisted=True)`, the same rules with the reading order the assisted validator enforces;
  * the validator enforces what is mechanical (`violations`): hero count, table caps, reading order. A violating composition is rejected with a repair, as an invalid
    component is. A judgment rule (a chart earns its place) is the prompt's instruction alone.

The reading order and the caps are not written here a second time: each component descriptor declares its `composition` (`tier`, `hero`, `caps`), and this module reads them, so the
catalog stays the one declaration of what a component is. Bump `VERSION` whenever a rule's meaning changes; the doc and the prompt both say which version they state.

Theme parity is a rule about what the model is asked to do and about what the renderer does: composition never reads the viewer's theme choice (the theme tests in `apps/shell` hold the
composer, the registry and the renderers to that), and the golden gallery (`apps/shell/gallery/`) renders every recorded composition under all four themes and holds the structure equal."""
from __future__ import annotations

from dataclasses import dataclass

from . import descriptors, lang

VERSION = 1
BOARD_VERSION = 2  # the board rules (#362) are their own set beside the five: they govern a Dashboard-rooted answer, the five a Stack-rooted one
TIERS = descriptors.TIERS  # the fixed reading order: a composition lists its components in this order
FREE = descriptors.FREE_TIER  # a title or a control: it sits with what it labels or governs, so it has no place in the order
BOARD = descriptors.BOARD_TIER  # a board component: the board's grid places it (the board rules), not the reading order
SPANS = {"quarter": 3, "third": 4, "half": 6, "two-thirds": 8, "three-quarters": 9, "full": 12}  # a card's width on the board's twelve-column grid; the renderer's grid and the row rule share it
ROW_COLUMNS = 12
DEFAULT_WIDTH = "half"
MAX_SECTIONS, MAX_KPIS, MAX_ROW_CARDS, MAX_CARDS = 4, 6, 4, 8  # what one board holds
PAGE_ROWS = 3  # the canonical page the composer plans (#202). The screen may show more rows on a larger canvas; frontend/src/stage.js keeps the same budget.
PIE_MAX_PARTS = 5  # a pie or donut shows parts of a whole only while there are few of them (the renderer's own cut is eight; the instruction is stricter)
TIER_MEANING = {
    "headline": "the answer in one number: the hero",
    "evidence": "what shows the shape of it: charts, gauges, sparklines",
    "detail": "the records and statuses behind it: tables and lists",
    "notes": "caveats, limits and questions, last",
    FREE: "a title or a control: placed beside what it labels or governs, never reorders anything",
    BOARD: "a board component: placed by the board's grid (the board rules), never by the reading order; a Stack refuses it",
}


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    statement: str  # may carry {columns}, {rows} and {pie_parts}, filled from the catalog by `rules()`
    enforced_by: str  # who holds it: "validator" (mechanical, rejected with a repair), "prompt" (judgment), or both


RULE_SET = (
    Rule(
        "one-hero", "One hero per answer",
        "At most one headline metric (a StatTile or a MetricTile) leads an answer. Supporting numbers follow as evidence (a Sparkline, a Gauge, a chart, a table row), never as a second headline.",
        "validator",
    ),
    Rule(
        "charts-earn-their-place", "Charts earn their place",
        "A chart is used only when the data has the shape the chart shows: a series for a trend, bars for a comparison across categories, a pie or donut only for the parts of a whole and only "
        "when there are few ({pie_parts} or fewer), a scatter only for two measures of each row. Otherwise a table or a stat answers better.",
        "prompt",
    ),
    Rule(
        "tables-stay-readable", "Tables stay readable",
        "A table has at most {columns} columns and shows at most {rows} rows (a query behind a table sets its limit to {rows} or fewer, unless a chart or a stat reads the same rows). "
        "The decision column, the one the answer turns on, comes first. A table never repeats what a stat in the same answer already said.",
        "validator and prompt",
    ),
    Rule(
        "fixed-reading-order", "Fixed reading order",
        "Every answer reads in one order: headline, then evidence (charts), then detail (tables and lists), then notes. A title may head any part and a control sits beside the chart or table it "
        "governs; neither changes the order. It is the same skeleton for every answer and every integration.",
        "validator",
    ),
    Rule(
        "theme-parity", "Theme parity",
        "Composition does not depend on the display theme. The same component tree is composed whichever theme the viewer chose (Standard, Showcase, Editorial or Compact), and no rule here, "
        "and no answer, may rely on a theme's decoration: a theme restyles an answer, it never changes what the answer shows.",
        "prompt and the golden gallery",
    ),
)


BOARD_RULE_SET = (
    Rule(
        "board-grid", "A board is a grid",
        "A board's root is a Dashboard: an optional FilterBar first, then at most {sections} Sections. A Section holds at most one Kpis strip of at most {kpis} tiles, then Rows; a Row holds at most "
        "{row_cards} Cards whose widths add up to a full row (twelve columns: quarter is 3, third 4, half 6, two-thirds 8, three-quarters 9, full 12); a board has at most {cards} Cards. Every chart, "
        "ranking and table sits in a Card; every headline number is a Kpi.",
        "validator",
    ),
    Rule(
        "board-reading-order", "A section reads Kpis, charts, tables",
        "Within a section the Kpis strip comes first, then the Rows of charts and rankings, then the Rows with a table. A table never sits above the chart that summarises it.",
        "validator",
    ),
    Rule(
        "board-one-snapshot", "One snapshot",
        "Every widget of a board reads the queries of the one answer, read once from one staged snapshot, so two widgets reading the same query show the same figures. A widget states no number "
        "in text, and a figure the board shows once is not shown again as a second headline.",
        "construction (the answer's datasets) and the golden gallery",
    ),
    Rule(
        "board-widgets-earn-their-place", "Each widget earns its place",
        "Each widget tells the reader something the others on the board do not: the Kpis give the totals, a chart the shape, a table the records. A Donut only for the parts of a whole and only "
        "when there are few ({pie_parts} or fewer), a TimeSeries only over a date field with several dates, Bars for a comparison across categories, and a Leaderboard for a ranking.",
        "prompt",
    ),
    Rule(
        "board-pages", "Pages have a row budget",
        "Plan every board against a canonical grid that is the same for every viewer: at most {page_rows} rows on a page. A Kpis strip counts as a row. A FilterBar does not. "
        "Rows past that budget are the next page, laid out on purpose, never a taller scrolling page. The screen scales a page to the pane it is in. A larger canvas, such as fullscreen, "
        "may show more than one of these planned pages at once.",
        "prompt",
    ),
)


def _descriptors() -> list[dict]:
    registry = descriptors.load()
    return registry["components"]


def declared(desc: dict) -> dict:
    return desc.get("composition") or {}


def caps() -> dict[str, int]:
    """The table caps the catalog declares: the strictest `caps` over the components that declare them, per cap name (columns, rows)."""
    out: dict[str, int] = {}
    for desc in _descriptors():
        for name, value in (declared(desc).get("caps") or {}).items():
            out[name] = min(value, out.get(name, value))
    return out


# The assisted ask (#310) keeps every other rule and replaces only the reading order, so it matches `violations(..., allow_trailing_evidence=True)`:
# the records the question asked for come first, an expansion chart may follow them, and that chart is not rejected. A headline after those records still is.
ASSISTED_READING_ORDER = (
    "An assisted answer paints the records the user asked for first. Those records are detail (tables and lists). "
    "An evidence chart the expansion adds follows them. The system accepts a chart after those records and does not reject it for coming after detail or notes; "
    "do not move that chart in front of the records. A headline after the records is rejected, and detail after notes is rejected. "
    "A title may head any part and a control sits beside the chart or table it governs; neither changes this order."
)


def rules(*, assisted: bool = False) -> list[Rule]:
    """The rule set with the catalog's numbers filled in. `assisted` replaces the fixed reading order with the trailing-evidence rule."""
    fill = {**caps(), "pie_parts": PIE_MAX_PARTS}
    out = []
    for rule in RULE_SET:
        statement = ASSISTED_READING_ORDER if assisted and rule.id == "fixed-reading-order" else rule.statement.format(**fill)
        out.append(Rule(rule.id, rule.title, statement, rule.enforced_by))
    return out


def board_rules() -> list[Rule]:
    """The board rule set with the numbers filled in."""
    fill = {"sections": MAX_SECTIONS, "kpis": MAX_KPIS, "row_cards": MAX_ROW_CARDS, "cards": MAX_CARDS, "pie_parts": PIE_MAX_PARTS, "page_rows": PAGE_ROWS}
    return [Rule(r.id, r.title, r.statement.format(**fill), r.enforced_by) for r in BOARD_RULE_SET]


def board_rules_text() -> str:
    return "\n".join(f"{i}. {r.title}. {r.statement}" for i, r in enumerate(board_rules(), 1))


def board_prompt_block() -> str:
    """The board rules for the integration prompt (the composer's facts surface composes no boards, so its prompt does not carry them)."""
    return (
        f"## Board rules (version {BOARD_VERSION})\n"
        "A board is one Dashboard on a canonical grid: the same layout for every viewer, scaled to the pane it is shown in. "
        "The system rejects a board that breaks the first two and asks you to write it again; the others are yours to keep.\n"
        f"{board_rules_text()}"
    )


def board_rules_markdown() -> str:
    """The board rules as `docs/composition.md` states them."""
    return "\n".join(f"{i}. **{r.title}** (`{r.id}`; held by {r.enforced_by}). {r.statement}" for i, r in enumerate(board_rules(), 1))


def tier_members() -> dict[str, list[str]]:
    """Components by tier, in catalog order."""
    out: dict[str, list[str]] = {t: [] for t in (*TIERS, FREE, BOARD)}
    for desc in _descriptors():
        out[declared(desc)["tier"]].append(desc["name"])
    return out


def rules_text(*, assisted: bool = False) -> str:
    """The rule statements as the composer's prompt carries them. `assisted` is the integration prompt for one assisted ask."""
    return "\n".join(f"{i}. {r.title}. {r.statement}" for i, r in enumerate(rules(assisted=assisted), 1))


def prompt_block(*, assisted: bool = False) -> str:
    """The rules for the prompt. It names no component: each component's own entry says its tier (`tier_line`), so a viewer is told only of the components they are offered.

    `assisted` qualifies the fourth rule for an assisted ask. The unconditional order (headline, then evidence, then detail, then notes) stays the literal and composer
    prompt. An assisted prompt must not tell the model that a chart after the requested records will be rejected, and must not direct that chart in front of them."""
    if assisted:
        return (
            f"## Composition rules (version {VERSION})\n"
            "These rules decide how an answer is put together from the components below, on top of the rules above. The system rejects a composition that breaks the first and the third (columns and rows), "
            "and asks you to write it again. The fourth rule is the assisted reading order: the records the user asked for come first, and an expansion chart may follow them. The system accepts that chart after the records. "
            "It rejects a headline after those records. The other rules are yours to keep. Each component below names its tier: "
            f"{', '.join(TIERS)} (or {FREE}: a title or a control, which sits beside what it labels or governs).\n"
            f"{rules_text(assisted=True)}"
        )
    return (
        f"## Composition rules (version {VERSION})\n"
        "These rules decide how an answer is put together from the components below, on top of the rules above. The system rejects a composition that breaks the first, third (columns and rows) "
        "and fourth, and asks you to write it again; the others are yours to keep. Each component below names its tier in the reading order: "
        f"{', '.join(TIERS)} (or {FREE}: a title or a control, which sits beside what it labels or governs).\n"
        f"{rules_text()}"
    )


def tier_line(desc: dict) -> str:
    """The line a component's prompt entry carries about where it sits in an answer."""
    tier = declared(desc).get("tier")
    if tier is None:  # the Stack: the root, not a component placed in the order
        return ""
    return f"Tier: {tier}" + (" (the hero: at most one in an answer)" if declared(desc).get("hero") else "")


def rules_markdown() -> str:
    """The rules as `docs/composition.md` states them."""
    return "\n".join(f"{i}. **{r.title}** (`{r.id}`; held by {r.enforced_by}). {r.statement}" for i, r in enumerate(rules(), 1))


def tiers_markdown() -> str:
    lines = ["| Tier | What it is | Components |", "|---|---|---|"]
    for tier, names in tier_members().items():
        lines.append(f"| `{tier}` | {TIER_MEANING[tier]} | {', '.join(f'`{n}`' for n in names)} |")
    return "\n".join(lines)


# --- the mechanical rules, as the validator applies them ----------------------------------------------------------------------------


def _arg(call: lang.Call, props: list[dict], name: str):
    at = next((i for i, p in enumerate(props) if p["name"] == name), None)
    return call.args[at] if at is not None and at < len(call.args) else None


def violations(program: lang.Program, components: dict[str, dict], root_name: str, row_limits: dict[str, int] | None = None, *, allow_trailing_evidence: bool = False) -> list[str]:
    """The mechanical composition problems of one parsed program, worded as a repair for the model: one hero, the fixed reading order, the table caps.
    `components` maps a component name to its descriptor; `row_limits` maps a query alias to the limit of its query (the integration surface), when known.

    `allow_trailing_evidence` is the assisted ask (#310). Expansion may append a chart after the records the question asked for. The repair must not
    move that chart in front of those records: the divider forbids crowding the ask out. A headline still may not follow them. Literal asks leave this off."""
    statements = program.by_name()
    root = statements["root"].expr if "root" in statements else None
    if isinstance(root, lang.Call) and root.name == "Dashboard" and "Dashboard" in components:  # a board (#362): the grid's own rules, and the table caps as for any table
        return [*board_violations(program, components), *cap_violations(program, components, row_limits)]
    if not (isinstance(root, lang.Call) and root.name == root_name and root.args and isinstance(root.args[0], lang.Arr)):
        return []  # nothing to order: the structural checks already say what is wrong
    items: list[tuple[str, lang.Call]] = []
    for item in root.args[0].items:
        call = statements[item.name].expr if isinstance(item, lang.Ref) and item.name in statements else item
        if isinstance(call, lang.Call) and call.name in components:
            items.append((item.name if isinstance(item, lang.Ref) else call.name, call))

    problems: list[str] = []
    heroes = [label for label, call in items if declared(components[call.name]).get("hero")]
    if len(heroes) > 1:
        problems.append(
            f"composition rule one-hero: {len(heroes)} headline metrics ({', '.join(heroes)}); an answer has at most one hero. Keep the one the question asks for as the headline and "
            "show the others as evidence (a Sparkline, a Gauge, a chart) or as rows of a table"
        )

    furthest: tuple[int, str, str] | None = None  # (rank, label, tier) of the lowest-in-order component seen so far
    for label, call in items:
        tier = declared(components[call.name]).get("tier")
        if tier not in TIERS:
            continue
        rank = TIERS.index(tier)
        if furthest is not None and rank < furthest[0]:
            if not (allow_trailing_evidence and tier == "evidence"):
                problems.append(
                    f"composition rule fixed-reading-order: `{label}` ({call.name}, {tier}) comes after `{furthest[1]}` ({furthest[2]}); an answer reads headline, evidence, detail, notes, "
                    f"so move it before the {furthest[2]} components"
                )
        elif furthest is None or rank > furthest[0]:
            furthest = (rank, label, tier)

    return [*problems, *cap_violations(program, components, row_limits)]


def cap_violations(program: lang.Program, components: dict[str, dict], row_limits: dict[str, int] | None = None) -> list[str]:
    """The table caps (columns, and rows through the query's limit) wherever a capped component sits, in a Stack or on a board."""
    problems: list[str] = []
    readers: dict[str, set[str]] = {}  # query alias -> the names of the non-control components reading it
    for statement in program.statements:
        for node in lang.walk(statement.expr):
            if isinstance(node, lang.Call) and node.name in components and not components[node.name].get("control"):
                alias = _arg(node, components[node.name]["props"], "dataset")
                if isinstance(alias, lang.Str):
                    readers.setdefault(alias.value, set()).add(node.name)
    for statement in program.statements:
        for node in lang.walk(statement.expr):
            if not (isinstance(node, lang.Call) and node.name in components):
                continue
            limits = declared(components[node.name]).get("caps")
            if not limits:
                continue
            props = components[node.name]["props"]
            if "columns" in limits:
                columns = _arg(node, props, "columns")
                if isinstance(columns, lang.Arr) and len(columns.items) > limits["columns"]:
                    problems.append(
                        f"line {node.line}: composition rule tables-stay-readable: {node.name} lists {len(columns.items)} columns; the cap is {limits['columns']}. Keep the decision column first and drop "
                        "the rest, or split the answer"
                    )
            alias = _arg(node, props, "dataset")
            if "rows" in limits and isinstance(alias, lang.Str) and row_limits and alias.value in row_limits:
                tables_only = readers.get(alias.value, set()) <= {n for n, d in components.items() if declared(d).get("caps")}
                if tables_only and row_limits[alias.value] > limits["rows"]:
                    problems.append(
                        f"line {node.line}: composition rule tables-stay-readable: {node.name} shows query `{alias.value}`, whose limit is {row_limits[alias.value]}; a table shows at most {limits['rows']} rows, "
                        f"so set that query's limit to {limits['rows']} or fewer (or read the rows in a chart or stat as well)"
                    )
    return problems


# --- the board rules (#362) ---------------------------------------------------------------------------------------------------------


def _held(arr, statements: dict) -> list[tuple[str, lang.Call]]:
    """The components an array holds, as (the name they were listed by, the call): names resolved to their statements, inline calls as they are."""
    out = []
    for item in arr.items if isinstance(arr, lang.Arr) else []:
        call = statements[item.name].expr if isinstance(item, lang.Ref) and item.name in statements else item
        if isinstance(call, lang.Call):
            out.append((item.name if isinstance(item, lang.Ref) else call.name, call))
    return out


def board_violations(program: lang.Program, components: dict[str, dict]) -> list[str]:
    """The mechanical board rules of one parsed Dashboard program, worded as a repair for the model: the grid (`board-grid`) and the reading order of a section (`board-reading-order`)."""
    statements = program.by_name()
    root = statements["root"].expr
    props = lambda call: components[call.name]["props"]  # noqa: E731
    problems: list[str] = []
    grid = lambda text: problems.append(f"composition rule board-grid: {text}")  # noqa: E731
    order = lambda text: problems.append(f"composition rule board-reading-order: {text}")  # noqa: E731

    children = _held(root.args[0] if root.args else None, statements)
    sections = [(n, c) for n, c in children if c.name == "Section"]
    bar_at = next((i for i, (_, c) in enumerate(children) if c.name == "FilterBar"), None)
    if bar_at is not None and any(c.name == "Section" for _, c in children[:bar_at]):
        grid("the FilterBar comes first in the Dashboard, before the Sections")
    if len(sections) > MAX_SECTIONS:
        grid(f"{len(sections)} Sections; a board has at most {MAX_SECTIONS}. Keep the ones the question turns on")
    cards = 0
    for sname, section in sections:
        rows = _held(_arg(section, props(section), "rows"), statements)
        strips = [(n, c) for n, c in rows if c.name == "Kpis"]
        if len(strips) > 1:
            grid(f"Section `{sname}` has {len(strips)} Kpis strips; a section has at most one, so put the tiles in one strip")
        for n, strip in strips:
            tiles = len(_held(_arg(strip, props(strip), "items"), statements))
            if tiles > MAX_KPIS:
                grid(f"Kpis `{n}` has {tiles} tiles; a strip has at most {MAX_KPIS}")
        first_row = next((i for i, (_, c) in enumerate(rows) if c.name == "Row"), None)
        if first_row is not None and any(c.name == "Kpis" for _, c in rows[first_row:]):
            order(f"in Section `{sname}` the Kpis strip comes after a Row; a section opens with its Kpis, then its rows")
        shown = "evidence"  # the tier of the furthest row so far: a row with a table is detail, any other row is evidence
        for rname, row in ((n, c) for n, c in rows if c.name == "Row"):
            row_cards = _held(_arg(row, props(row), "items"), statements)
            cards += len(row_cards)
            if len(row_cards) > MAX_ROW_CARDS:
                grid(f"Row `{rname}` has {len(row_cards)} Cards; a row has at most {MAX_ROW_CARDS}")
            columns = 0
            has_table = False
            for _, card in row_cards:
                width = _arg(card, props(card), "width")
                columns += SPANS.get(width.value if isinstance(width, lang.Str) else DEFAULT_WIDTH, 0)
                content = _held(_arg(card, props(card), "content"), statements)
                has_table = has_table or any(c.name == "Table" for _, c in content)
            if row_cards and columns != ROW_COLUMNS:
                grid(f"Row `{rname}`'s cards add up to {columns} of {ROW_COLUMNS} columns; the widths of a row's cards must add up to a full row (a Card with no width is a half), e.g. half and half, or full alone")
            if has_table:
                shown = "detail"
            elif shown == "detail":
                order(f"Row `{rname}` (charts) comes after a Row with a table in Section `{sname}`; charts and rankings come before tables")
    if cards > MAX_CARDS:
        grid(f"{cards} Cards on the board; a board has at most {MAX_CARDS}")
    return problems
