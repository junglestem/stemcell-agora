"""A board's layout as the viewer's own state (#362, WS10): edits to the saved board's Lang that the conversation makes ("remove the donut", "put the table above the chart", "add a chart of
balance by client"), kept as a short list of ops and replayed over the saved board every time it renders.

The saved view's Lang is never edited. An op list is a per-user overlay: `apply(source, ops)` returns the Lang to render and the caller runs it through the same gate a fresh board
passes (the validator, the board rules, the queries' fields, the viewer's scope), so a layout that breaks a board rule or names a field the queries do not select is refused in words, never
drawn. Replay is deterministic: the same base and the same ops give the same Lang, so nothing but the ops need be stored.

A widget is a Card a Row lists by name; its id is that name (what the board's description tells the model). Ops, each a JSON object:

    {"op": "remove", "widget": id}                                    the card goes, its row refills evenly (an empty row goes too)
    {"op": "move", "widget": id, "before"|"after": id}                the card takes a row of its own just above / below the other card's row (inside one row: its place in it)
    {"op": "move", "widget": id, "beside": id}                        the card joins the other card's row, the row's cards sharing it evenly
    {"op": "add", "lang": "<statements>", ...}                        a new card, over queries the board already reads, placed as a move is (`before`, `after`, `beside`) or at the
                                                                      end of `section` (a Section's name; default the last), as a row of its own. The statements are OpenUI Lang whose
                                                                      entry is `widget = Card(...)`; their names are made unique here, so they cannot collide with the board's

Adding a Kpi or a control is not an op: a board's headline numbers and its filter bar are what the question was built on.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import lang

MAX_OPS = 30  # a layout is a handful of edits; a longer list is not one a person made by talking
MAX_SNIPPET = 4000  # characters of Lang a single added widget may take
MAX_SNIPPET_STATEMENTS = 40
WIDTH_BY_COUNT = {1: "full", 2: "half", 3: "third", 4: "quarter"}  # a row's cards share its twelve columns evenly
PLACES = ("before", "after", "beside")
OP_KEYS = {"remove": {"op", "widget"}, "move": {"op", "widget", *PLACES}, "add": {"op", "lang", "section", *PLACES}}


@dataclass
class Edited:
    lang: str = ""
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class _Place:
    """Where a card sits: its Section's list of rows, the Row, the Row's list of cards, and the card's place in each."""
    id: str
    card: lang.Call
    items: lang.Arr
    index: int
    row: lang.Call
    rows: lang.Arr
    row_index: int
    section: lang.Call
    section_name: str


def _call(statements: dict, item):
    """The component an array entry is: a name resolves to its statement, an inline call is itself."""
    if isinstance(item, lang.Ref):
        found = statements.get(item.name)
        return found.expr if found is not None and isinstance(found.expr, lang.Call) else None
    return item if isinstance(item, lang.Call) else None


def _text(node) -> str:
    return node.value if isinstance(node, lang.Str) else ""


def _arg(call: lang.Call, at: int):
    return call.args[at] if at < len(call.args) else None


def _dashboard(program: lang.Program):
    root = program.by_name().get("root")
    return root.expr if root is not None and isinstance(root.expr, lang.Call) and root.expr.name == "Dashboard" else None


def _sections(program: lang.Program) -> list[tuple[str, lang.Call, int]]:
    """(name, Section call, its place in the Dashboard's list) in reading order; a Section written inline has no name."""
    statements, board = program.by_name(), _dashboard(program)
    arr = _arg(board, 0) if board is not None else None
    out = []
    for at, item in enumerate(arr.items if isinstance(arr, lang.Arr) else []):
        call = _call(statements, item)
        if call is not None and call.name == "Section":
            out.append((item.name if isinstance(item, lang.Ref) else "", call, at))
    return out


def _places(program: lang.Program) -> list[_Place]:
    """Every card a Row lists by name, in reading order. A card written inline in a Row has no name a person could refer to, so it is not a widget."""
    statements = program.by_name()
    out = []
    for sname, section, _at in _sections(program):
        rows = _arg(section, 1)
        for row_index, item in enumerate(rows.items if isinstance(rows, lang.Arr) else []):
            row = _call(statements, item)
            items = _arg(row, 0) if row is not None and row.name == "Row" else None
            for index, entry in enumerate(items.items if isinstance(items, lang.Arr) else []):
                card = _call(statements, entry)
                if isinstance(entry, lang.Ref) and card is not None and card.name == "Card":
                    out.append(_Place(entry.name, card, items, index, row, rows, row_index, section, sname))
    return out


def widgets(source: str) -> list[dict]:
    """The board's widgets as the conversation names them: {id, title, shows (the visual's component and its dataset), section, width}, in reading order. Empty when the Lang is not a board."""
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError:
        return []
    statements, out = program.by_name(), []
    for place in _places(program):
        held = _arg(place.card, 1)
        visual = next((c for c in (_call(statements, i) for i in (held.items if isinstance(held, lang.Arr) else [])) if c is not None), None)
        out.append({
            "id": place.id, "title": _text(_arg(place.card, 0)), "shows": visual.name if visual else "", "dataset": _text(_arg(visual, 0)) if visual else "",
            "section": _text(_arg(place.section, 0)) or place.section_name, "width": _text(_arg(place.card, 2)) or "half",
        })
    return out


def sections(source: str) -> list[dict]:
    """The board's Sections, as the `section` of an add names them: {id, title}."""
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError:
        return []
    return [{"id": name, "title": _text(_arg(call, 0))} for name, call, _at in _sections(program) if name]


def _set_width(card: lang.Call, width: str) -> None:
    while len(card.args) <= 2:
        card.args.append(lang.Lit(None, card.line))  # an omitted optional argument is `null`, so the ones after it keep their place
    card.args[2] = lang.Str(width, card.line)


def _reflow(place_items: lang.Arr, statements: dict) -> None:
    """The cards of a row share its twelve columns evenly (full, halves, thirds, quarters): a row that lost or gained a card still fills its grid."""
    cards = [c for c in (_call(statements, i) for i in place_items.items) if c is not None]
    width = WIDTH_BY_COUNT.get(len(cards))
    if width:
        for card in cards:
            _set_width(card, width)


def _fresh(program: lang.Program, name: str) -> str:
    taken = {s.name for s in program.statements}
    candidate, n = name, 0
    while candidate in taken:
        n += 1
        candidate = f"{name}_{_letters(n)}"
    return candidate


def _letters(n: int) -> str:
    """A number as letters (a, b, ... z, aa, ...): a name in Lang may hold digits, but the board's text never does."""
    out = ""
    while True:
        out = chr(ord("a") + n % 26) + out
        n = n // 26 - 1
        if n < 0:
            return out


def _drop_if_empty(program: lang.Program, place: _Place) -> None:
    """A row that lost its last card goes, and a Section that lost its last row (with no Kpis strip left) goes with it."""
    if place.items.items:
        return
    place.rows.items.pop(place.row_index)
    if place.rows.items:
        return
    board = _dashboard(program)
    arr = _arg(board, 0)
    arr.items = [i for i in arr.items if _call(program.by_name(), i) is not place.section]


def _prune_unreachable(program: lang.Program) -> None:
    """Statements nothing reaches from `root` any more (a removed card and what only it used) are dropped, so the Lang a viewer's layout leaves is the Lang of what they see."""
    statements = program.by_name()
    reached, queue = set(), ["root"]
    while queue:
        name = queue.pop()
        if name in reached or name not in statements:
            continue
        reached.add(name)
        queue.extend(n.name for n in lang.walk(statements[name].expr) if isinstance(n, lang.Ref))
    program.statements = [s for s in program.statements if s.name in reached]


def _take(program: lang.Program, place: _Place) -> None:
    place.items.items.pop(place.index)
    _drop_if_empty(program, place)


def _own_row(program: lang.Program, card_name: str, where: _Place, side: str) -> None:
    """A card in a row of its own, directly before or after `where`'s row."""
    row_name = _fresh(program, "added_row")
    card = program.by_name()[card_name].expr
    _set_width(card, "full")
    program.statements.append(lang.Statement(row_name, lang.Call("Row", [lang.Arr([lang.Ref(card_name, 0)], 0)], 0), 0))
    at = next(i for i, item in enumerate(where.rows.items) if _call(program.by_name(), item) is where.row)
    where.rows.items.insert(at + (1 if side == "after" else 0), lang.Ref(row_name, 0))


def _find(places: list[_Place], widget, problems: list[str], what: str = "widget") -> _Place | None:
    found = next((p for p in places if p.id == widget), None) if isinstance(widget, str) else None
    if found is None:
        problems.append(f"`{widget}` is not a {what} of this board" + (f" (its widgets are: {', '.join(p.id for p in places)})" if places else ""))
    return found


def _shape(op, problems: list[str]) -> bool:
    if not isinstance(op, dict) or op.get("op") not in OP_KEYS:
        problems.append(f"a layout edit is one of {', '.join(OP_KEYS)}; got {op!r}"[:200])
        return False
    extra = set(op) - OP_KEYS[op["op"]]
    given = [p for p in PLACES if p in op]
    if extra:
        problems.append(f"`{op['op']}` does not take {sorted(extra)}")
    elif len(given) > 1 or (op["op"] == "move" and len(given) != 1):
        problems.append(f"`{op['op']}` takes " + ("exactly one of before, after or beside" if op["op"] == "move" else "at most one of before, after or beside"))
    elif op["op"] != "add" and not isinstance(op.get("widget"), str):
        problems.append(f"`{op['op']}` names the widget by its id")
    elif any(not isinstance(op[p], str) for p in given):
        problems.append(f"`{given[0]}` names another widget by its id")
    elif op["op"] == "add" and (not isinstance(op.get("lang"), str) or not op["lang"].strip()):
        problems.append("`add` carries the new widget as OpenUI Lang in `lang`")
    else:
        return True
    return False


def _snippet(text: str, prefix: str, problems: list[str]) -> list[lang.Statement] | None:
    """The added widget's statements, renamed so they cannot collide with the board's: the entry (`widget`, a Card) and what it uses, as new statements."""
    if len(text) > MAX_SNIPPET:
        problems.append(f"an added widget is at most {MAX_SNIPPET} characters of Lang")
        return None
    try:
        parsed = lang.parse(text.strip() + "\n")
    except lang.LangSyntaxError as exc:
        problems.append(f"the added widget's Lang does not parse ({exc})")
        return None
    names = {s.name for s in parsed.statements}
    entry = next((s for s in parsed.statements if s.name == "widget"), None)
    if len(parsed.statements) > MAX_SNIPPET_STATEMENTS or len(names) != len(parsed.statements):
        problems.append(f"an added widget is at most {MAX_SNIPPET_STATEMENTS} statements, each named once")
    elif entry is None or not isinstance(entry.expr, lang.Call) or entry.expr.name != "Card":
        problems.append("the added widget's entry is `widget = Card(...)`")
    else:
        for st in parsed.statements:
            st.name = prefix + st.name
            for node in lang.walk(st.expr):
                if isinstance(node, lang.Ref) and node.name in names:
                    node.name = prefix + node.name
        return parsed.statements
    return None


def apply(source: str, ops) -> Edited:
    """The saved board's Lang with `ops` applied in order, or the problems that stop an op (a widget that is not there, an edit that is not one). Pure: nothing is read or written, and the Lang that
    comes back has not been checked against the board rules; the caller's gate does that."""
    out = Edited()
    if not isinstance(ops, list) or len(ops) > MAX_OPS:
        out.problems.append(f"a layout is a list of at most {MAX_OPS} edits")
        return out
    try:
        program = lang.parse(source)
    except lang.LangSyntaxError as exc:
        out.problems.append(f"the saved board's Lang does not parse ({exc})")
        return out
    if _dashboard(program) is None:
        out.problems.append("only a board's layout can be edited")
        return out
    for n, op in enumerate(ops):
        if not _shape(op, out.problems):
            return out
        statements, places = program.by_name(), _places(program)
        if op["op"] == "remove":
            place = _find(places, op["widget"], out.problems)
            if place is None:
                return out
            _take(program, place)
            if place.items.items:
                _reflow(place.items, statements)
        elif op["op"] == "move":
            place = _find(places, op["widget"], out.problems)
            side = next(p for p in PLACES if p in op)
            other = _find(places, op[side], out.problems)
            if place is None or other is None:
                return out
            if place is other:
                out.problems.append(f"`{place.id}` cannot be moved relative to itself")
                return out
            if place.items is other.items:  # inside one row: only the order changes
                if side == "beside":
                    out.problems.append(f"`{place.id}` is already in the same row as `{other.id}`")
                    return out
                place.items.items.pop(place.index)
                at = next(i for i, e in enumerate(place.items.items) if isinstance(e, lang.Ref) and e.name == other.id)
                place.items.items.insert(at + (1 if side == "after" else 0), lang.Ref(place.id, 0))
                continue
            _take(program, place)
            if place.items.items:
                _reflow(place.items, statements)
            other = _find(_places(program), other.id, out.problems)  # a row that emptied is gone: where the other card sits is read again
            if other is None:
                return out
            if side == "beside":
                other.items.items.append(lang.Ref(place.id, 0))
                _reflow(other.items, program.by_name())
            else:
                _own_row(program, place.id, other, side)
        else:
            made = _snippet(op["lang"], f"added_{_letters(n)}_", out.problems)
            if made is None:
                return out
            program.statements.extend(made)
            entry = f"added_{_letters(n)}_widget"
            side = next((p for p in PLACES if p in op), "")
            if side:
                other = _find(places, op[side], out.problems)
                if other is None:
                    return out
                if side == "beside":
                    other.items.items.append(lang.Ref(entry, 0))
                    _reflow(other.items, program.by_name())
                else:
                    _own_row(program, entry, other, side)
            else:
                named = _sections(program)
                chosen = next((s for s in named if s[0] == op.get("section")), None) if op.get("section") else (named[-1] if named else None)
                if chosen is None:
                    out.problems.append(f"`{op.get('section')}` is not a section of this board" if op.get("section") else "this board has no section to add a widget to")
                    return out
                rows = _arg(chosen[1], 1)
                row_name = _fresh(program, "added_row")
                _set_width(program.by_name()[entry].expr, "full")
                program.statements.append(lang.Statement(row_name, lang.Call("Row", [lang.Arr([lang.Ref(entry, 0)], 0)], 0), 0))
                rows.items.append(lang.Ref(row_name, 0))
    _prune_unreachable(program)
    out.lang = lang.unparse(program)
    return out


def describe(op: dict, titles: dict[str, str] | None = None) -> str:
    """One edit in the words a person reads back: what was done, by the widgets' titles (`titles`: id -> title, as the board had them when the edit was made)."""
    name = lambda i: "“" + (titles or {}).get(i, i) + "”"  # noqa: E731
    if op.get("op") == "remove":
        return f"Removed {name(op.get('widget'))}"
    if op.get("op") == "move":
        side = next((p for p in PLACES if p in op), "before")
        return f"Moved {name(op.get('widget'))} " + {"before": "above", "after": "below", "beside": "beside"}[side] + f" {name(op.get(side))}"
    if op.get("op") == "add":
        card = next((s for s in _snippet_statements(op.get("lang")) if s.name == "widget"), None)
        return "Added " + ("“" + _text(_arg(card.expr, 0)) + "”" if card is not None and isinstance(card.expr, lang.Call) else "a widget")
    return "Changed the layout"


def _snippet_statements(text) -> list[lang.Statement]:
    try:
        return lang.parse(str(text).strip() + "\n").statements
    except lang.LangSyntaxError:
        return []


def describe_all(source: str, ops: list[dict]) -> list[str]:
    """Every edit of a layout in the words a person reads back, each by the titles its widgets had just before it (a card an edit removed is still named by its title)."""
    words, before = [], source
    for n, op in enumerate(ops):
        words.append(describe(op, {w["id"]: w["title"] for w in widgets(before)}))
        edited = apply(source, ops[:n + 1])
        before = edited.lang if edited.ok else before
    return words
