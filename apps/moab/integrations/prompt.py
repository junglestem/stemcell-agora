"""The prompt for one generation: the chosen integration's schema, the dashboard vocabulary (the integration surface of the registry) and the output contract. It carries
no fact value, only shapes: what is in the books never goes to the model. (The one example row per entity is the adapter's canonical sample, #362: invented values in the staged shape.)"""
from __future__ import annotations

import json
from datetime import date

from ..components import services as registry

from . import query
from .schema import Schema

RULES = """You build a read-only view from one question over ONE integration's data. The user has already chosen the integration ({label}); you never choose another and you never combine integrations.

You reply with a single JSON object and nothing else:
{{"interpretation": "<one plain sentence: what you understood the question to ask and which entities and fields you used>",
  "queries": [<one to {max_queries} queries>],
  "lang": "<the dashboard, as OpenUI Lang>"}}
If the schema cannot answer the question, reply {{"cannot_answer": "<why, in plain words>"}} instead. Never invent data, entities or fields.

QUERIES are read-only and declarative. Each is exactly {{"id", "entity", "select", "where", "order_by", "limit"}}:
- id: lowercase letters and underscores (you refer to it from the dashboard); entity: one entity of the schema; select: fields of that entity (the only fields the dashboard may show from this query);
- where: a list of {{"field", "op", "value"}} with op one of {ops}; a value must fit the field's type (a named calendar date is YYYY-MM-DD, a bound counted from today is {{"days_before_today": N}}, amounts are numbers, an enum takes one of its listed values); contains takes a word or phrase and matches a string field that holds it, in any capitals (how an uploaded document's text is searched); is_null and not_null take no value;
- order_by: a list of {{"field", "direction": "asc" or "desc"}}; limit: an optional whole number, at most {max_limit}, for returned detail rows. Tiles, charts and table totals aggregate the full population matching where. Omit limit when only aggregates are requested.
There are no joins, no functions, no writes and no other clauses. Every entity, field and value you use must exist in the schema below; the schema's notes say what the data does and does not hold. An entity's `example_row` is the shape of one staged row with invented values: read it to see what a field holds, never as data and never copy its values. For a window counted from today (last 7 days, yesterday, today), write {{"days_before_today": N}} — N whole days before the day the view runs, 0 for that day, negative for days after it — and do not turn it into a calendar date. A day the question names stays YYYY-MM-DD. Today is {today}.

VIEW (`lang`) is OpenUI Lang. For a Stack, write one `root = Stack([...])` line, then one component per line, each listed in the Stack. Arguments are positional, strings are quoted. Components, in the order of their arguments:
{components}
A component names a query by its id and its fields by their schema names; every field it names must be one that query selects. The dashboard carries no numbers or digits anywhere (the figures are computed from the rows when it is shown), statement names use letters and underscores only, and text is short. A Stack starts with a SectionTitle and holds at most six components. A query a table shows takes a limit of {table_rows} or fewer unless a chart or a stat reads the same rows.

{composition}
{board}
SCHEMA of {label}:
{schema}"""


MULTI_RULES = """You build a read-only view from one question over SEVERAL integrations' data. The user has selected exactly these integrations: {labels}. Answer from them together: any of their schemas may be read, and the one dashboard may combine them. You never read an integration that is not in the list.

You reply with a single JSON object and nothing else:
{{"interpretation": "<one plain sentence: what you understood the question to ask, which integrations, entities and fields you used, and how the sources relate>",
  "queries": [<one to {max_queries} queries>],
  "lang": "<the dashboard, as OpenUI Lang>"}}
If the selected schemas cannot answer the question, reply {{"cannot_answer": "<why, in plain words>"}} instead. Never invent data, entities or fields.
If the question points at an integration that is NOT selected (the ones below that are not selected), do not answer it and do not use it: reply {{"needs_selection": ["<key>", ...]}} naming the keys of the integrations the person would have to select. The selection is theirs to change; you never widen it.

QUERIES are read-only and declarative. Each is exactly {{"id", "integration", "entity", "select", "where", "order_by", "limit"}}:
- id: lowercase letters and underscores, unique across ALL queries (you refer to it from the dashboard); integration: the key of one SELECTED integration; entity: one entity of THAT integration's schema (two integrations may use the same entity name: the integration says which); select: fields of that entity (the only fields the dashboard may show from this query);
- where: a list of {{"field", "op", "value"}} with op one of {ops}; a value must fit the field's type (a named calendar date is YYYY-MM-DD, a bound counted from today is {{"days_before_today": N}}, amounts are numbers, an enum takes one of its listed values); contains takes a word or phrase and matches a string field that holds it, in any capitals (how an uploaded document's text is searched); is_null and not_null take no value;
- order_by: a list of {{"field", "direction": "asc" or "desc"}}; limit: an optional whole number, at most {max_limit}, for returned detail rows. Tiles, charts and table totals aggregate the full population matching where. Omit limit when only aggregates are requested.
There are no joins, no functions, no writes and no other clauses. Every integration, entity, field and value you use must exist in the schema below; the schema's notes say what the data does and does not hold. An entity's `example_row` is the shape of one staged row with invented values: read it to see what a field holds, never as data and never copy its values. For a window counted from today (last 7 days, yesterday, today), write {{"days_before_today": N}} — N whole days before the day the view runs, 0 for that day, negative for days after it — and do not turn it into a calendar date. A day the question names stays YYYY-MM-DD. Today is {today}.

COMBINING SOURCES. A combined answer is one query (or more) per source, drawn together in one dashboard, each part showing the data of its own source (the screen labels each part with its source and how old that source's data is). Relate items across sources only through what the schemas declare: a field in one source that names the same thing as a field in another (a domain, a site, a customer, a repository). Narrow each source's query by the same condition when the question names one thing. You cannot join rows, so never claim a link the schemas do not carry; say in the interpretation how the sources relate, and when they do not, show them side by side. Never merge or add figures that come from different sources or currencies.

VIEW (`lang`) is OpenUI Lang. For a Stack, write one `root = Stack([...])` line, then one component per line, each listed in the Stack. Arguments are positional, strings are quoted. Components, in the order of their arguments:
{components}
A component names a query by its id and its fields by their schema names; every field it names must be one that query selects. The dashboard carries no numbers or digits anywhere (the figures are computed from the rows when it is shown), statement names use letters and underscores only, and text is short. A Stack starts with a SectionTitle and holds at most six components. A query a table shows takes a limit of {table_rows} or fewer unless a chart or a stat reads the same rows.

{composition}
{board}
SELECTED INTEGRATIONS:
{schemas}

INTEGRATIONS YOU CAN SEE BUT THAT ARE NOT SELECTED (never read them; name them only in a needs_selection reply):
{others}"""


LITERAL_POLICY = "Follow the user's query literally. Use a dashboard only if requested. Add controls only when requested."

# Platform text for every assisted ask. Not tenant policy and not the user's words.
ASSIST_DIVIDER = (
    "The user request above is the primary response and is required — it is the minimum that must be painted. "
    "Everything that follows is nice-to-have, best-effort expansion. "
    "It may add views around the user request; it must not supersede, replace, restate, move, or crowd out the user request. "
    "Where anything that follows conflicts with the user request, the user request wins."
)


def assisted(question: str, policy: str) -> str:
    """One assisted prompt: the ask, the fixed divider, then the Smart Board policy."""
    return f"## Required\n{question.strip()}\n\n{ASSIST_DIVIDER}\n\n## Expansion\n{policy.strip()}\n"

KPI_PLACEMENT = (
    "Put Kpis directly in the Section children list, before the Rows. "
    "Keep charts, rankings and tables inside Cards. "
    "Example: section = Section(\"Transactions\", [strip, row]), where strip is Kpis and row is Row."
)


BOARD = """OpenUI Lang also supports `root = Dashboard([...])`. Its component signatures and nesting rules follow.
BOARD COMPONENTS, in the order of their arguments:
{components}

{rules}
{placement}
"""


def board_block(manifest: dict) -> str:
    """The board's part of the prompt, generated from the board library's descriptors (the components and their signatures) and the board rules; empty when the viewer is offered no board components."""
    board = [c for c in manifest["components"] if c.get("layer") == "board"]
    if not board:
        return ""
    return "\n" + BOARD.format(components=component_block({"components": board}), rules=registry.composition.board_prompt_block(), placement=KPI_PLACEMENT) + "\n"


def component_block(manifest: dict) -> str:
    lines = []
    for c in manifest["components"]:
        args = []
        for p in c["props"]:
            kind = {"text": "text", "enum": "one of " + "|".join(p.get("values", [])), "dataset_ref": "query id", "field_ref": "a field", "field_ref_list": "[fields]"}.get(p["type"], p["type"])
            if p["type"] in ("children", "part") and p.get("holds"):
                held = "|".join(p["holds"])
                kind = f"[{held}]" if p["type"] == "children" else held
            args.append(f"{p['name']}{'' if p['required'] else '?'}: {kind}")
        control = f" A control: it changes the saved view's query, so the dashboard must also hold a {' or '.join(c['control']['views'])} over the same query." if c.get("control") else ""
        tier = registry.composition.tier_line(c)
        lines.append(f"- {c['name']}({', '.join(args)}): {c['summary']}{control}{(' ' + tier + '.') if tier else ''}\n  e.g. {c['examples'][0].splitlines()[-1]}")
    return "\n".join(lines)


def _stack(manifest: dict) -> dict:
    """The manifest without the board library: what a Stack answer may use. The board's components are the prompt's own section (`board_block`)."""
    return {**manifest, "components": [c for c in manifest["components"] if c.get("layer") != "board"]}


def system(label: str, schema: Schema, manifest: dict, *, today: date, sample: dict | None = None, assisted: bool = False) -> str:
    """One integration's prompt. `assisted` uses the trailing-evidence composition rules; a literal ask keeps the unconditional reading order."""
    return RULES.format(
        label=label, max_queries=query.MAX_QUERIES, ops=", ".join(query.OPS), max_limit=query.MAX_LIMIT, today=today.isoformat(),
        table_rows=registry.composition.caps()["rows"], composition=registry.composition.prompt_block(assisted=assisted), components=component_block(_stack(manifest)), board=board_block(manifest), schema=json.dumps(schema.describe(sample), indent=1),
    )


def system_multi(selected: list, others: list, manifest: dict, *, today: date, max_queries: int, assisted: bool = False) -> str:
    """The prompt for a question over several selected integrations (#285). `selected` are the Integration objects in play; `others` the readable ones that are not selected, offered by name
    and one-line description only so the model can say a question points outside the selection (it is never given their schemas). Every selected schema travels under its key.
    `assisted` uses the same trailing-evidence composition rules as `system`."""
    schemas = "\n\n".join(f"{i.display_name} (key: {i.key}):\n{json.dumps(i.schema.describe(i.sample), indent=1)}" for i in selected)
    named = "\n".join(f"- {i.key}: {i.display_name}: {i.description}" for i in others) or "(none)"
    return MULTI_RULES.format(
        labels=", ".join(f"{i.display_name} ({i.key})" for i in selected), max_queries=max_queries, ops=", ".join(query.OPS), max_limit=query.MAX_LIMIT, today=today.isoformat(),
        table_rows=registry.composition.caps()["rows"], composition=registry.composition.prompt_block(assisted=assisted), components=component_block(_stack(manifest)), board=board_block(manifest), schemas=schemas, others=named,
    )


def user(question: str, *, correction: str = "", previous: str = "") -> str:
    if not correction:
        return question
    return f"{question}\n\nYour earlier reading was: {previous or '(not given)'}\nThe user corrects it: {correction}\nBuild the view again with that correction."


def repair(problems: list[str]) -> str:
    placement = ""
    if any("Card's `content` holds " in problem and problem.endswith(", not Kpis") for problem in problems):
        placement = (
            "\nMove the Kpis strip out of Card.content. " + KPI_PLACEMENT
            + " Remove any Card or Row left empty and adjust the remaining Card widths to fill the Row."
            + " If the Section already has a Kpis strip, combine the tiles there within the board limits."
            + " Keep the query filters and requested records."
        )
    return "That reply could not be used:\n- " + "\n- ".join(problems[:12]) + placement + "\nReply again with the whole corrected JSON object, using only fields and values the schema declares."
