"""The prompt for one generation: the chosen integration's schema, the dashboard vocabulary (the integration surface of the registry) and the output contract. It carries
no fact value, only shapes: what is in the books never goes to the model. (The one example row per entity is the adapter's canonical sample, #362: invented values in the staged shape.)"""
from __future__ import annotations

import json
from datetime import date

from ..components import services as registry

from . import query
from .schema import Schema

RULES = """You build a read-only dashboard from one question over ONE integration's data. The user has already chosen the integration ({label}); you never choose another and you never combine integrations.

You reply with a single JSON object and nothing else:
{{"interpretation": "<one plain sentence: what you understood the question to ask and which entities and fields you used>",
  "queries": [<one to {max_queries} queries>],
  "lang": "<the dashboard, as OpenUI Lang>"}}
If the schema cannot answer the question, reply {{"cannot_answer": "<why, in plain words>"}} instead. Never invent data, entities or fields.

QUERIES are read-only and declarative. Each is exactly {{"id", "entity", "select", "where", "order_by", "limit"}}:
- id: lowercase letters and underscores (you refer to it from the dashboard); entity: one entity of the schema; select: fields of that entity (the only fields the dashboard may show from this query);
- where: a list of {{"field", "op", "value"}} with op one of {ops}; a value must fit the field's type (dates are YYYY-MM-DD, amounts are numbers, an enum takes one of its listed values); contains takes a word or phrase and matches a string field that holds it, in any capitals (how an uploaded document's text is searched); is_null and not_null take no value;
- order_by: a list of {{"field", "direction": "asc" or "desc"}}; limit: a whole number, at most {max_limit}.
There are no joins, no functions, no writes and no other clauses. Every entity, field and value you use must exist in the schema below; the schema's notes say what the data does and does not hold. An entity's `example_row` is the shape of one staged row with invented values: read it to see what a field holds, never as data and never copy its values. Today is {today}.

DASHBOARD (`lang`) is OpenUI Lang: one `root = Stack([...])` line, then one component per line, each listed in the Stack. Arguments are positional, strings are quoted. Components, in the order of their arguments:
{components}
A component names a query by its id and its fields by their schema names; every field it names must be one that query selects. The dashboard carries no numbers or digits anywhere (the figures are computed from the rows when it is shown), statement names use letters and underscores only, and text is short. Start with a SectionTitle; use at most six components; prefer the simplest dashboard that answers the question. A query a table shows takes a limit of {table_rows} or fewer unless a chart or a stat reads the same rows.

{composition}
{board}
SCHEMA of {label}:
{schema}"""


MULTI_RULES = """You build a read-only dashboard from one question over SEVERAL integrations' data. The user has selected exactly these integrations: {labels}. Answer from them together: any of their schemas may be read, and the one dashboard may combine them. You never read an integration that is not in the list.

You reply with a single JSON object and nothing else:
{{"interpretation": "<one plain sentence: what you understood the question to ask, which integrations, entities and fields you used, and how the sources relate>",
  "queries": [<one to {max_queries} queries>],
  "lang": "<the dashboard, as OpenUI Lang>"}}
If the selected schemas cannot answer the question, reply {{"cannot_answer": "<why, in plain words>"}} instead. Never invent data, entities or fields.
If the question points at an integration that is NOT selected (the ones below that are not selected), do not answer it and do not use it: reply {{"needs_selection": ["<key>", ...]}} naming the keys of the integrations the person would have to select. The selection is theirs to change; you never widen it.

QUERIES are read-only and declarative. Each is exactly {{"id", "integration", "entity", "select", "where", "order_by", "limit"}}:
- id: lowercase letters and underscores, unique across ALL queries (you refer to it from the dashboard); integration: the key of one SELECTED integration; entity: one entity of THAT integration's schema (two integrations may use the same entity name: the integration says which); select: fields of that entity (the only fields the dashboard may show from this query);
- where: a list of {{"field", "op", "value"}} with op one of {ops}; a value must fit the field's type (dates are YYYY-MM-DD, amounts are numbers, an enum takes one of its listed values); contains takes a word or phrase and matches a string field that holds it, in any capitals (how an uploaded document's text is searched); is_null and not_null take no value;
- order_by: a list of {{"field", "direction": "asc" or "desc"}}; limit: a whole number, at most {max_limit}.
There are no joins, no functions, no writes and no other clauses. Every integration, entity, field and value you use must exist in the schema below; the schema's notes say what the data does and does not hold. An entity's `example_row` is the shape of one staged row with invented values: read it to see what a field holds, never as data and never copy its values. Today is {today}.

COMBINING SOURCES. A combined answer is one query (or more) per source, drawn together in one dashboard, each part showing the data of its own source (the screen labels each part with its source and how old that source's data is). Relate items across sources only through what the schemas declare: a field in one source that names the same thing as a field in another (a domain, a site, a customer, a repository). Narrow each source's query by the same condition when the question names one thing. You cannot join rows, so never claim a link the schemas do not carry; say in the interpretation how the sources relate, and when they do not, show them side by side. Never merge or add figures that come from different sources or currencies.

DASHBOARD (`lang`) is OpenUI Lang: one `root = Stack([...])` line, then one component per line, each listed in the Stack. Arguments are positional, strings are quoted. Components, in the order of their arguments:
{components}
A component names a query by its id and its fields by their schema names; every field it names must be one that query selects. The dashboard carries no numbers or digits anywhere (the figures are computed from the rows when it is shown), statement names use letters and underscores only, and text is short. Start with a SectionTitle; use at most six components; prefer the simplest dashboard that answers the question. A query a table shows takes a limit of {table_rows} or fewer unless a chart or a stat reads the same rows.

{composition}
{board}
SELECTED INTEGRATIONS:
{schemas}

INTEGRATIONS YOU CAN SEE BUT THAT ARE NOT SELECTED (never read them; name them only in a needs_selection reply):
{others}"""


BOARD = """ANSWER SHAPE. A question with one part (a number, a chart or a list) is a Stack, as above. A question with several parts (headline numbers, how they move or divide, and the records behind them) is answered as a BOARD: one Dashboard, a grid of widgets, instead of a sentence and a visual. `root = Dashboard([...])` holds an optional FilterBar, then Sections; a Section holds a Kpis strip, then Rows; a Row holds Cards; a Card holds one chart, ranking, donut or table. The root is a Stack or a Dashboard, never both, and a board never uses a Stack component beside it (no SectionTitle or NoteCard: a Section's title and description say it). Give each distinct set of rows one query and let the widgets share it: widgets that read the same query agree by construction. A Card with no width is a half. Define each component on its own line and list its name in its parent; a Table lists its Columns, a chart its Series, a Kpi its Trend, all as names. The FilterBar holds the controls the data supports: a PeriodPicker or DateRangeFilter over a date field, a SelectFilter over a dimension the viewer will slice by (a client, a status); each re-renders every widget over the same entity with no new question. A viewer can also click a bar, a slice or a ranking row to filter the rest of the board, so give a board a Bars, Donut or Leaderboard over each dimension worth slicing by.
BOARD COMPONENTS, in the order of their arguments:
{components}

{rules}
"""


def board_block(manifest: dict) -> str:
    """The board's part of the prompt, generated from the board library's descriptors (the components and their signatures) and the board rules; empty when the viewer is offered no board components."""
    board = [c for c in manifest["components"] if c.get("layer") == "board"]
    if not board:
        return ""
    return "\n" + BOARD.format(components=component_block({"components": board}), rules=registry.composition.board_prompt_block()) + "\n"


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


def system(label: str, schema: Schema, manifest: dict, *, today: date, sample: dict | None = None) -> str:
    return RULES.format(
        label=label, max_queries=query.MAX_QUERIES, ops=", ".join(query.OPS), max_limit=query.MAX_LIMIT, today=today.isoformat(),
        table_rows=registry.composition.caps()["rows"], composition=registry.composition.prompt_block(), components=component_block(_stack(manifest)), board=board_block(manifest), schema=json.dumps(schema.describe(sample), indent=1),
    )


def system_multi(selected: list, others: list, manifest: dict, *, today: date, max_queries: int) -> str:
    """The prompt for a question over several selected integrations (#285). `selected` are the Integration objects in play; `others` the readable ones that are not selected, offered by name
    and one-line description only so the model can say a question points outside the selection (it is never given their schemas). Every selected schema travels under its key."""
    schemas = "\n\n".join(f"{i.display_name} (key: {i.key}):\n{json.dumps(i.schema.describe(i.sample), indent=1)}" for i in selected)
    named = "\n".join(f"- {i.key}: {i.display_name}: {i.description}" for i in others) or "(none)"
    return MULTI_RULES.format(
        labels=", ".join(f"{i.display_name} ({i.key})" for i in selected), max_queries=max_queries, ops=", ".join(query.OPS), max_limit=query.MAX_LIMIT, today=today.isoformat(),
        table_rows=registry.composition.caps()["rows"], composition=registry.composition.prompt_block(), components=component_block(_stack(manifest)), board=board_block(manifest), schemas=schemas, others=named,
    )


def user(question: str, *, correction: str = "", previous: str = "") -> str:
    if not correction:
        return question
    return f"{question}\n\nYour earlier reading was: {previous or '(not given)'}\nThe user corrects it: {correction}\nBuild the dashboard again with that correction."


def repair(problems: list[str]) -> str:
    return "That reply could not be used:\n- " + "\n- ".join(problems[:12]) + "\nReply again with the whole corrected JSON object, using only fields and values the schema declares."
