"""Natural-language steering of a board (#362, WS10): what a person says in the conversation, read as an edit to the board in front of them.

A board carries per-user state (the controls' choices, the picks made in widgets, and the layout edits, `registry.layout`). Here an utterance such as "just Georgia", "last quarter instead",
"remove the donut" or "put the table above the chart" is turned into edits of that state, applied to it, and the board re-rendered in place: the conversation steers the board rather than
replacing it, and nothing is rebuilt from scratch.

The model's part is small and closed. It is given the board's own description (its widgets, what its controls offer and the values they list, what is chosen now, today's date, and what an
added widget may read) and answers with a JSON list of edits, or says the message is not about the board (then it is a question and is answered the normal way). The server holds every edit:
a value must be one the board lists, a control must be one the board has, a layout edit goes through the board's gate (the board rules, the queries' fields, the viewer's scope) exactly as
a fresh board does, and a reply that fails is sent back once with the problems named. Nothing the model wrote is drawn unchecked, no query is changed (an added widget reads only queries the
board already reads, so the one snapshot every widget shares stays one), and the words the viewer is told are composed here from the validated edits, never taken from the model. Nothing is written
here: the caller persists the state the steer returns.
"""
from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass, field

from ..query_protection import read_budget
from .. import composer_client as composer
from apps.core.services import utcnow

from ..scope import Scope
from ..services import integration_names
from ..components import services as registry

from . import generation as generate, prompt

logger = logging.getLogger(__name__)

ATTEMPTS = 2  # the first reply, and one repair that names what was wrong
MAX_UTTERANCE = 500
MAX_EDITS = 6
BOARD_PARAMS = ("period", "range", "filters", "select")  # the choices that narrow a board (the browser's `BOARD_KEYS`): window, hidden and group_by belong to other controls
PERIODS = {"week": "the last 7 days", "month": "the last 30 days", "quarter": "the last 90 days", "year": "the last 365 days"}

RULES = """You steer an existing dashboard (a BOARD) for the person looking at it. They said something in the conversation. Decide whether it is an instruction about THIS board (filter it, change the period, pick one value, clear what is chosen, add, remove or move a widget) and, if it is, which edits to make. You never answer a question about the data, never write a figure, and never change what the board's queries read.

A plain request for data such as "Show data" is a new question even when a board is visible. Only treat it as an edit when it asks to change a control or the layout of this board.

If the message names a data source outside this board's sources, reply with {{"not_a_board_instruction": true}}, even if it sounds like a filter or asks for status.

Reply with ONE JSON object, and nothing else, of one of these forms:
  {{"not_a_board_instruction": true}}  the message asks for data (a new question, or a follow-up that needs different rows or fields than the board's queries select) or is anything else that is not an edit to this board; it will be answered the normal way
  {{"show_state": true}}  they ask what is filtered, chosen or changed on the board now
  {{"cannot": "<one short plain sentence>"}}  it is about this board, but nothing the board offers does it (say what is missing, in plain words)
  {{"edits": [ ... ]}}  at most {max_edits} edits, in order

An edit is one of:
  {{"op": "where", "dataset": D, "field": F, "value": V}}  narrow every widget over D to the rows whose F is V. V is one of that field's listed values, spelled exactly as listed; "" clears it. Use it for "just Georgia", "only Example Supply", "show everything again for client"
  {{"op": "period", "dataset": D, "value": "week" | "month" | "quarter" | "year" | "all"}}  a trailing period counted back from today (week 7 days, month 30, quarter 90, year 365); "all" clears it. Only for a dataset that has a period picker
  {{"op": "range", "dataset": D, "from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}}  the days from and to, inclusive; either may be "" (open). Use it for a calendar span ("last quarter" means the quarter before today's, "in November"), working out the dates from today. Only for a dataset that has a date range filter; both "" clears it
  {{"op": "clear_all"}}  clear every filter, period, range and pick
  {{"op": "remove", "widget": ID}}  take a widget off the board
  {{"op": "move", "widget": ID, "before" | "after" | "beside": ID}}  rearrange: above, below or next to another widget
  {{"op": "add", "lang": "<OpenUI Lang>", "section": SECTION_ID, "before" | "after" | "beside": ID}}  add a widget (a Card) that reads a query the board already has; `section` and the place are optional
  {{"op": "reset_layout"}}  undo every layout edit (add, remove, move) and go back to the layout as it was saved

A widget is a Card; D is a query id; ID is a widget id; SECTION_ID is a section id; use them exactly as the board lists them. Filters, periods and ranges are different things: never use "where" for a date, and never use "period" or "range" for a dimension. If a dimension appears neither under "filters" nor under "pickable", the board cannot be narrowed by it: say so with "cannot".

An added widget is OpenUI Lang, one statement per line, whose entry is `widget = Card("<title>", [<visual>], "<width>")`; define the visual and what it uses on their own lines and list them by name, as in the examples. It may read ONLY the queries listed under "queries", and only the fields each selects; it never states a figure, and a title never has digits. It may be a TimeSeries, Bars, Leaderboard, Donut or Table. It is held to the board rules below. A request that needs a field no query selects is "cannot": it needs a new question.

BOARD COMPONENTS, in the order of their arguments:
{components}

{rules}

TODAY: {today}

THE BOARD NOW:
{board}
"""


@dataclass
class Steered:
    status: str  # `steered` (state changed: the generation is the board to draw), `read` (told what is chosen, nothing changed), `not_for_board` (a question: answer it the normal way) or `refused`
    reply: str = ""  # the words for the viewer: composed here from the validated edits
    changes: list[str] = field(default_factory=list)
    generation: generate.Generation | None = None
    accepted: dict = field(default_factory=dict)  # the parameters the board accepted (the state to keep)
    layout: list = field(default_factory=list)  # the layout edits to keep
    usage: dict = field(default_factory=dict)


def _pairs(items: list[dict]) -> set[tuple[str, str]]:
    return {(i["dataset"], i["field"]) for i in items}


def _values(rows: list, name: str) -> list[str]:
    seen = {r.get(name) for r in rows if isinstance(r.get(name), str) and r.get(name)}
    return sorted(seen, key=str.lower)[:generate.MAX_CHOICES]


def describe_board(g: generate.Generation, params: dict, layout_words: list[str], target, manifest: dict) -> tuple[dict, str]:
    """(the board as the model reads it, the component block an added widget is written from). `g` is the board drawn with nothing chosen (but the viewer's layout), so every control's values are all
    the board's, not what the other choices leave."""
    offers = registry.controls.offerings(g.lang)
    options = g.options or {}

    def listed(item: dict) -> list[str]:
        known = options.get(item["dataset"], {}).get(item["field"])
        return known if known is not None else _values(g.datasets.get(item["dataset"], {}).get("rows", []), item["field"])

    def with_values(item: dict) -> dict:
        cut = g.datasets.get(item["dataset"], {}).get("truncated")  # a query cut at its limit cannot list every value its rows could hold
        return {**item, "values": listed(item), **({"complete": False} if cut else {})}

    columns = generate._columns(g.queries, target)
    board = {
        "widgets": registry.layout.widgets(g.lang), "sections": registry.layout.sections(g.lang),
        "filters": [with_values(i) for i in offers["filters"]],
        "pickable": [with_values(i) for i in offers["picks"] if (i["dataset"], i["field"]) not in _pairs(offers["filters"])],
        "periods": offers["periods"], "ranges": offers["ranges"],
        "queries": {alias: cols for alias, cols in columns.items()},
        "chosen now": params or "nothing", "layout edits so far": layout_words or "none",
        **({"layout note": g.layout_note} if g.layout_note else {}),  # a saved layout that no longer fits: the model should know a reset is what clears it
    }
    layer = [c for c in manifest["components"] if c.get("layer") == "board"]
    return board, prompt.component_block({"components": layer})


def _label(offers: dict, dataset: str, name: str) -> str:
    for group in ("filters", "periods", "ranges"):
        for item in offers[group]:
            if item["dataset"] == dataset and item["field"] == name and item.get("label"):
                return item["label"]
    return name.replace("_", " ")


def _canonical(value, values: list[str], more: bool):
    """The listed spelling of a value (matched ignoring case and surrounding space), or None when the board does not list it. A list cut short (`more`) cannot prove a value absent."""
    if not isinstance(value, str):
        return None
    for v in values:
        if v.casefold() == value.strip().casefold():
            return v
    return value.strip() if more and value.strip() else None


def _edit(op, state: dict, base: generate.Generation, offers: dict, problems: list[str], changes: list[str]) -> None:
    """One edit applied to `state` ({params, layout}): the choice or the layout edit it is, or a problem in words. Nothing is trusted: a control must be on the board, a value one it lists."""
    params, name = state["params"], op.get("op") if isinstance(op, dict) else None
    if name == "where":
        alias, fld, value = op.get("dataset"), op.get("field"), op.get("value")
        kind = "filters" if (alias, fld) in _pairs(offers["filters"]) else "select" if (alias, fld) in _pairs(offers["picks"]) else ""
        if not kind:
            problems.append(f"the board has no filter or widget over `{fld}` of `{alias}`, so it cannot be narrowed by it")
            return
        label = _label(offers, alias, fld)
        if value == "":
            for k in ("filters", "select"):
                rest = {f: v for f, v in params.get(k, {}).get(alias, {}).items() if f != fld}
                _set_fields(params, k, alias, rest)
            changes.append(f"Cleared {label}")
            return
        entry = next((i for i in state["lists"] if i["dataset"] == alias and i["field"] == fld), {})
        listed = entry.get("values", [])
        found = _canonical(value, listed, len(listed) >= generate.MAX_CHOICES or entry.get("complete") is False)
        if found is None:
            problems.append(f"`{value}` is not one of the values of `{fld}` of `{alias}`" + (f" (they are: {', '.join(listed[:12])})" if listed else ""))
            return
        other = "select" if kind == "filters" else "filters"
        _set_fields(params, other, alias, {f: v for f, v in params.get(other, {}).get(alias, {}).items() if f != fld})  # a field is chosen one way at a time: the later choice replaces the earlier
        _set_fields(params, kind, alias, {**params.get(kind, {}).get(alias, {}), fld: found})
        changes.append(f"Showing only {label}: {found}")
    elif name == "period":
        alias, value = op.get("dataset"), op.get("value")
        if alias not in {i["dataset"] for i in offers["periods"]}:
            problems.append(f"`{alias}` has no period picker on this board")
        elif value not in (*PERIODS, "all", ""):
            problems.append(f"a period is one of {', '.join(PERIODS)} or all")
        else:
            _set_query(params, "period", alias, value if value in PERIODS else None)
            changes.append(f"Showing {PERIODS[value]}" if value in PERIODS else "Cleared the period")
    elif name == "range":
        alias, first, last = op.get("dataset"), op.get("from") or "", op.get("to") or ""
        if alias not in {i["dataset"] for i in offers["ranges"]}:
            problems.append(f"`{alias}` has no date range filter on this board")
        elif not all(isinstance(v, str) for v in (first, last)):
            problems.append("a range's ends are ISO dates (YYYY-MM-DD), or empty")
        else:
            ends = {k: v for k, v in (("from", first), ("to", last)) if v}
            _set_query(params, "range", alias, ends or None)
            changes.append(("Showing dates " + " ".join(f"{k} {v}" for k, v in ends.items())) if ends else "Cleared the date range")
    elif name == "clear_all":
        for k in BOARD_PARAMS:
            params.pop(k, None)
        changes.append("Cleared every filter")
    elif name == "reset_layout":
        state["layout"] = []
        changes.append("Restored the layout as it was saved")
    elif name in ("remove", "move", "add"):
        state["layout"] = [*state["layout"], op]
        edited = registry.layout.apply(state["saved"], state["layout"])
        if not edited.ok:
            problems.extend(edited.problems)
        else:
            changes.append(registry.layout.describe(op, {w["id"]: w["title"] for w in registry.layout.widgets(state["current"])}))
            state["current"] = edited.lang
    else:
        problems.append(f"an edit is one of where, period, range, clear_all, remove, move, add or reset_layout; got {json.dumps(op)[:100]}")


def _set_fields(params: dict, kind: str, alias: str, fields: dict) -> None:
    """The values chosen on one query under `filters` or `select`: what is empty leaves no key behind, so a cleared choice is the board as it was."""
    merged = {**params.get(kind, {})}
    if fields:
        merged[alias] = fields
    else:
        merged.pop(alias, None)
    if merged:
        params[kind] = merged
    else:
        params.pop(kind, None)


def _set_query(params: dict, kind: str, alias: str, value) -> None:
    """The one choice of a query under `period` or `range` (None clears it)."""
    merged = {**params.get(kind, {})}
    if value:
        merged[alias] = value
    else:
        merged.pop(alias, None)
    if merged:
        params[kind] = merged
    else:
        params.pop(kind, None)


def read_state(params: dict, layout_words: list[str], offers: dict) -> str:
    """What is chosen on the board and what has been changed in it, in words (the answer to "what is filtered right now?"): composed from the state, never by the model."""
    bits = []
    for alias, fields in (params.get("filters") or {}).items():
        bits += [f"{_label(offers, alias, f)}: {v}" for f, v in fields.items()]
    for alias, fields in (params.get("select") or {}).items():
        bits += [f"{_label(offers, alias, f)}: {v} (picked in a widget)" for f, v in fields.items()]
    bits += [f"{PERIODS[p]}" for p in (params.get("period") or {}).values() if p in PERIODS]
    for ends in (params.get("range") or {}).values():
        bits.append("dates " + " ".join(f"{k} {v}" for k, v in ends.items()))
    shown = "Showing " + "; ".join(bits) + "." if bits else "Nothing is filtered: the board shows everything."
    changed = "Layout changes: " + "; ".join(layout_words) + "." if layout_words else "The layout is as it was saved."
    return f"{shown} {changed}"


def steer(utterance: str, key, raw_queries, lang: str, summary: str, params: dict, layout: list, scope: Scope) -> Steered:
    """Read `utterance` as an instruction to the saved board `(raw_queries, lang)` as it stands with the viewer's state (`params`, `layout`), and carry it out. `not_for_board` says the message
    is not one (nothing was changed: answer it the normal way). With a change the returned `generation` is the board to draw, `accepted` and `layout` the state to keep; nothing is written."""
    text = (utterance or "").strip()[:MAX_UTTERANCE]
    if not text:
        return Steered("not_for_board")
    if not composer.configured():
        return Steered("not_for_board")  # no model: the question box answers as it always does
    params = copy.deepcopy(params) if isinstance(params, dict) else {}
    layout = list(layout) if isinstance(layout, list) else []
    # Read each control's available values against the viewer's current layout.
    with read_budget():
        base, _ = generate.rerun(key, raw_queries, lang, summary, {}, scope, layout=layout)
    if not base.ok:
        return Steered("refused", reply=base.refusal)
    selected = base.integrations if len(base.integrations) > 1 else base.integration
    manifest = registry.manifest_for(scope, surface="integration")
    board, components = describe_board(base, params, base.layout_words, selected, manifest)
    offers = registry.controls.offerings(base.lang)
    keys = [key] if isinstance(key, str) else key or []
    board = {"sources": integration_names(keys), **board}
    system = RULES.format(max_edits=MAX_EDITS, components=components, rules=registry.composition.board_prompt_block(), today=utcnow().date().isoformat(), board=json.dumps(board, indent=1))
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    usage = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "model": None}
    problems: list[str] = []
    for attempt in range(ATTEMPTS):
        try:
            completion = composer.complete(messages)
        except composer.ProviderError as exc:
            logger.warning("integrations: the model did not answer a board instruction (%s, %s)", exc.detail, exc.cause)
            return Steered("refused", reply="The model did not answer. Try again shortly.", usage=usage)
        usage.update(calls=usage["calls"] + 1, tokens_in=usage["tokens_in"] + completion.tokens_in, tokens_out=usage["tokens_out"] + completion.tokens_out, model=completion.model)
        reply = generate._object(completion.text)
        if reply is None:
            problems = ["the reply was not a single JSON object"]
        elif reply.get("not_a_board_instruction") is True:
            return Steered("not_for_board", usage=usage)
        elif reply.get("show_state") is True:
            return Steered("read", reply=read_state(params, base.layout_words, offers), usage=usage)
        elif isinstance(reply.get("cannot"), str) and reply["cannot"].strip():
            return Steered("refused", reply=reply["cannot"].strip()[:300], usage=usage)
        elif not isinstance(reply.get("edits"), list) or not reply["edits"] or len(reply["edits"]) > MAX_EDITS:
            problems = [f"`edits` is a list of one to {MAX_EDITS} edits"]
        else:
            problems = []
            state = {"params": copy.deepcopy(params), "layout": list(layout), "saved": lang, "current": base.lang, "lists": [*board["filters"], *board["pickable"]]}
            changes: list[str] = []
            for op in reply["edits"]:
                _edit(op, state, base, offers, problems, changes)
                if problems:
                    break
            if not problems:
                with read_budget():
                    made, accepted = generate.rerun(key, raw_queries, lang, summary, state["params"], scope, layout=state["layout"], strict=True)
                if not made.ok:
                    problems = [made.refusal]
                elif any(accepted.get(k) != state["params"].get(k) for k in BOARD_PARAMS):
                    problems = ["a pick was made in a widget that the same reply removed"]
                else:
                    made.usage = usage
                    return Steered("steered", reply=_sentence(changes), changes=changes, generation=made, accepted=accepted, layout=state["layout"], usage=usage)
        messages += [{"role": "assistant", "content": completion.text}, {"role": "user", "content": _repair(problems)}]
    logger.info("integrations: no usable board edit for %r after %d tries: %s", text[:80], ATTEMPTS, problems[:3])
    return Steered("refused", reply="I could not make that change to the board: " + (problems[0] if problems else "it was not clear what to change") + ".", usage=usage)


def _sentence(changes: list[str]) -> str:
    return "; ".join(changes) + "."


def _repair(problems: list[str]) -> str:
    return "That reply could not be used:\n- " + "\n- ".join(problems[:8]) + "\nReply again with the whole corrected JSON object. If the board cannot do it, reply with a `cannot`."
