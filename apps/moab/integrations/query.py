"""The query language the model writes, and the engine that runs it over an adapter's rows.

It is a closed, declarative shape (one entity, a field list, typed conditions, an ordering, a limit), never a string in any query dialect: there is no verb to write with, no
clause to smuggle SQL or the vendor's own query language through, and nothing that names a table, a join or a function. Every name in it is checked against the integration's
schema and every value against its field's type before anything runs. What it runs over is whatever the adapter's `read` hands back (staged facts), so the language cannot
reach beyond that either. A spec that is not exactly this shape is refused whole; nothing is repaired or guessed."""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from apps.core.services import utcnow

from .schema import NAME, NUMERIC, Entity, Schema

MAX_QUERIES = 3
MULTI_MAX_QUERIES = 6  # a question over several selected integrations (#285) may read each of a few sources
MAX_SELECT = 12
MAX_WHERE = 8
MAX_ORDER = 2
MAX_LIMIT = 200
DEFAULT_LIMIT = 100
OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "contains", "is_null", "not_null")  # `contains` (#321): a case-insensitive substring of a text field, so a text document can be searched
ORDERED = ("gt", "gte", "lt", "lte")
QUERY_KEYS = {"id", "entity", "select", "where", "order_by", "limit"}
MULTI_QUERY_KEYS = QUERY_KEYS | {"integration"}  # a question over several selected integrations names, per query, the one it reads
CONDITION_KEYS = {"field", "op", "value"}
ORDER_KEYS = {"field", "direction"}
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A US numeric day the question may write: month, day, four-digit year (``12/25/2026``).
_US_NUMERIC_DAY = re.compile(r"\b(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(\d{4})\b")
MAX_RELATIVE_DAYS = 366  # a bound counted from today, near enough to be that window and not a named calendar day
# English names a question may use for one fixed day. A short name may take a period (``Dec.``).
_MONTH_NAMES = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
_MONTH_ABBRS = (
    "jan", "feb", "mar", "apr", "may", "jun",
    "jul", "aug", "sep", "oct", "nov", "dec",
)
# Words that make a date literal the composer wrote against "today" a window, not a day the question named.
_RELATIVE_ASK = re.compile(
    r"\b(?:today|yesterday|tomorrow|last|past|recent|ago|this\s+(?:week|month|year|quarter)|current\s+(?:week|month|year|quarter))\b",
    re.IGNORECASE,
)


class QueryError(Exception):
    """A spec that is not a valid read of this schema. `problems` say what, in words the model can act on."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class RelativeDay:
    """A date bound counted from the day the query runs. ``0`` is that day; positive is earlier."""

    days_before_today: int

    def on(self, today: date) -> str:
        return (today - timedelta(days=self.days_before_today)).isoformat()


@dataclass(frozen=True)
class Condition:
    field: str
    op: str
    value: object = None


@dataclass(frozen=True)
class Query:
    id: str
    entity: str
    select: tuple[str, ...]
    where: tuple[Condition, ...] = ()
    order_by: tuple[tuple[str, str], ...] = ()
    limit: int | None = DEFAULT_LIMIT
    integration: str = ""  # the integration it reads, set only when a question spans several (a single-integration question has one, implied)

    def describe(self) -> dict:
        """The query as the person sees it (the interpretation): what was read and how it was narrowed, in the schema's own names.

        A relative date is the day it resolves to on this run, so the bound on screen moves with the clock."""
        return self._public(resolve=True)

    def compiled(self) -> dict:
        """The query as a snapshot stores it. A relative date stays a day count, so a later run moves the bound."""
        return self._public(resolve=False)

    def _public(self, *, resolve: bool) -> dict:
        today = utcnow().date() if resolve and _clock_bound(self.where) else None
        return {
            "id": self.id, **({"integration": self.integration} if self.integration else {}), "entity": self.entity, "select": list(self.select),
            "where": [_public_condition(c, today) for c in self.where],
            "order_by": [{"field": f, "direction": d} for f, d in self.order_by], "limit": self.limit,
        }


def _public_condition(cond: Condition, today: date | None) -> dict:
    shown = _resolve(cond.value, today) if today is not None else cond.value
    return {"field": cond.field, "op": cond.op, **({"value": _plain(shown)} if cond.op not in ("is_null", "not_null") else {})}


def _plain(value):
    """A condition value as JSON the person reads: a Decimal (how numbers are held for exact comparison) is a plain number, a list is its items'."""
    if isinstance(value, RelativeDay):
        return {"days_before_today": value.days_before_today}
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return [_plain(v) for v in value] if isinstance(value, list) else value


def _resolve(value, today: date):
    """A relative date as the calendar day ``today`` makes it. Every other value is unchanged."""
    if isinstance(value, RelativeDay):
        return value.on(today)
    if isinstance(value, list):
        return [_resolve(item, today) for item in value]
    return value


def _clock_bound(conditions) -> bool:
    return any(_needs_clock(cond.value) for cond in conditions)


def _needs_clock(value) -> bool:
    if isinstance(value, RelativeDay):
        return True
    return isinstance(value, list) and any(_needs_clock(item) for item in value)


def _relative_day(item) -> RelativeDay | None:
    if not isinstance(item, dict) or set(item) != {"days_before_today"}:
        return None
    count = item["days_before_today"]
    if isinstance(count, bool) or not isinstance(count, int) or not -MAX_RELATIVE_DAYS <= count <= MAX_RELATIVE_DAYS:
        return None
    return RelativeDay(count)


def _number(value) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _typed(entity: Entity, name: str, op: str, value, problems: list[str]):
    """The condition's value, coerced to its field's type; a value that does not fit is a problem, never coerced into something else."""
    spec = entity.field(name)
    where = f"where {entity.name}.{name}"
    if op in ("is_null", "not_null"):
        if value is not None:
            problems.append(f"{where} {op} takes no value")
        return None
    if op in ORDERED and spec.type in ("string", "boolean", "enum"):
        problems.append(f"{where}: {op} compares numbers and dates, and {name} is {spec.type}")
        return None
    if op == "contains" and spec.type != "string":
        problems.append(f"{where}: contains looks for words inside text, and {name} is {spec.type}")
        return None
    if spec.type == "boolean" and op not in ("eq", "ne"):
        problems.append(f"{where}: a boolean takes eq or ne")
        return None
    items = value if op == "in" else [value]
    if op == "in" and (not isinstance(value, list) or not value or len(value) > 20):
        problems.append(f"{where}: in takes a list of one to twenty values")
        return None
    out = []
    for item in items:
        if spec.type in NUMERIC:
            number = _number(item)
            if number is None or (spec.type == "integer" and number != number.to_integral_value()):
                problems.append(f"{where}: {item!r} is not a {spec.type}")
                return None
            out.append(number)
        elif spec.type == "date":
            relative = _relative_day(item)
            if relative is not None:
                out.append(relative)
                continue
            try:
                if isinstance(item, dict) or not (isinstance(item, str) and ISO_DATE.match(item)):
                    raise ValueError
                date.fromisoformat(item)
            except ValueError:
                problems.append(f"{where}: {item!r} is not an ISO date (YYYY-MM-DD) or a days_before_today bound")
                return None
            out.append(item)
        elif spec.type == "boolean":
            if not isinstance(item, bool):
                problems.append(f"{where}: {item!r} is not true or false")
                return None
            out.append(item)
        else:  # string, enum
            if not isinstance(item, str) or len(item) > 200 or (spec.type == "enum" and item not in spec.values):
                problems.append(f"{where}: {item!r} is not {'one of ' + str(list(spec.values)) if spec.type == 'enum' else 'a string'}")
                return None
            out.append(item)
    return out if op == "in" else out[0]


def parse(raw, schema: Schema | dict[str, Schema], *, max_queries: int = MAX_QUERIES) -> list[Query]:
    """The model's `queries` as validated Query objects, or QueryError naming every problem found.

    `schema` is the one integration's schema, or (a question over several selected integrations) a mapping of integration key to schema: each query then names its `integration`, which
    must be one of the selected keys, and its entity and fields are checked against THAT integration's schema. A query that names no integration, or one not selected, is refused."""
    problems: list[str] = []
    multi = isinstance(schema, dict)
    keys = MULTI_QUERY_KEYS if multi else QUERY_KEYS
    if not isinstance(raw, list) or not raw or len(raw) > max_queries:
        raise QueryError([f"`queries` must be a list of one to {max_queries} queries"])
    queries, seen = [], set()
    for at, spec in enumerate(raw):
        label = f"query {at + 1}"
        if not isinstance(spec, dict):
            problems.append(f"{label} must be an object")
            continue
        extra = sorted(set(spec) - keys)
        if extra:
            problems.append(f"{label}: unknown keys {extra}; a query is exactly {sorted(keys)} (it is read-only and has no other clauses)")
        source = ""
        if multi:
            source = spec.get("integration")
            if not isinstance(source, str) or source not in schema:
                problems.append(f"{label}: `integration` must be one of the selected integrations {sorted(schema)}, not {source!r}")
                continue
        one = schema[source] if multi else schema
        qid, ename = spec.get("id"), spec.get("entity")
        if not isinstance(qid, str) or not NAME.match(qid):
            problems.append(f"{label}: `id` must be lowercase letters and underscores")
        elif qid in seen:
            problems.append(f"{label}: id `{qid}` is used twice")
        else:
            seen.add(qid)
        entity = one.entity(ename) if isinstance(ename, str) else None
        if entity is None:
            problems.append(f"{label}: `entity` {ename!r} is not in the schema{f' of {source}' if multi else ''} (entities: {[e.name for e in one.entities]})")
            continue
        before = len(problems)
        select = spec.get("select")
        if not isinstance(select, list) or not select or len(select) > MAX_SELECT or len(set(map(str, select))) != len(select):
            problems.append(f"{label}: `select` must be a list of one to {MAX_SELECT} distinct fields of {entity.name}")
            select = []
        for name in select:
            if not isinstance(name, str) or entity.field(name) is None:
                problems.append(f"{label}: `{name}` is not a field of {entity.name} (fields: {[f.name for f in entity.fields]})")
        conditions = []
        where = spec.get("where", [])
        if not isinstance(where, list) or len(where) > MAX_WHERE:
            problems.append(f"{label}: `where` must be a list of at most {MAX_WHERE} conditions")
            where = []
        for cond in where:
            if not isinstance(cond, dict) or set(cond) - CONDITION_KEYS or not {"field", "op"} <= set(cond):
                problems.append(f"{label}: a condition is exactly {{field, op, value}}")
            elif entity.field(cond["field"]) is None if isinstance(cond["field"], str) else True:
                problems.append(f"{label}: where `{cond['field']}` is not a field of {entity.name}")
            elif cond["op"] not in OPS:
                problems.append(f"{label}: op {cond['op']!r} is not one of {list(OPS)}")
            else:
                value = _typed(entity, cond["field"], cond["op"], cond.get("value"), problems)
                conditions.append(Condition(cond["field"], cond["op"], value))
        order = []
        order_by = spec.get("order_by", [])
        if not isinstance(order_by, list) or len(order_by) > MAX_ORDER:
            problems.append(f"{label}: `order_by` must be a list of at most {MAX_ORDER}")
            order_by = []
        for item in order_by:
            if not isinstance(item, dict) or set(item) - ORDER_KEYS or "field" not in item:
                problems.append(f"{label}: an ordering is exactly {{field, direction}}")
            elif not isinstance(item["field"], str) or entity.field(item["field"]) is None:
                problems.append(f"{label}: order_by `{item.get('field')}` is not a field of {entity.name}")
            elif item.get("direction", "asc") not in ("asc", "desc"):
                problems.append(f"{label}: direction must be asc or desc")
            else:
                order.append((item["field"], item.get("direction", "asc")))
        # The limit validates detail delivery. Component reductions read the filtered population.
        limit = spec.get("limit", DEFAULT_LIMIT)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            problems.append(f"{label}: `limit` must be a whole number from 1 to {MAX_LIMIT}")
            limit = DEFAULT_LIMIT
        if len(problems) == before and isinstance(qid, str):
            queries.append(Query(qid, entity.name, tuple(select), tuple(conditions), tuple(order), limit, source))
    if problems:
        raise QueryError(problems)
    return queries


def _coerce(spec, value):
    """A staged value as its schema type, for comparing; None stays None (no value)."""
    if value is None:
        return None
    if spec.type in NUMERIC:
        return _number(value)
    return value


def _matches(row: dict, entity: Entity, cond: Condition) -> bool:
    value = _coerce(entity.field(cond.field), row.get(cond.field))
    if cond.op == "is_null":
        return value is None
    if cond.op == "not_null":
        return value is not None
    if value is None:
        return False  # a missing value satisfies no comparison, as in a database
    if cond.op == "eq":
        return value == cond.value
    if cond.op == "ne":
        return value != cond.value
    if cond.op == "in":
        return value in cond.value
    if cond.op == "contains":
        return isinstance(value, str) and cond.value.casefold() in value.casefold()
    return {"gt": value > cond.value, "gte": value >= cond.value, "lt": value < cond.value, "lte": value <= cond.value}[cond.op]


def relativize(queries: list[Query], target, today: date, question: str) -> list[Query]:
    """Turn a relative ask's date literals into execution-time bounds.

    The composer is told today's date and writes ``today`` minus N as a calendar day.
    Stored that way, every replay keeps that same day. On a relative ask, a date
    within a year of ``today`` is kept as days before today and resolved when the
    query runs. A day the question itself writes stays that calendar day, whether
    it is ISO (``2026-12-25``), a month-name spelling (``December 25, 2026``), or
    a US numeric spelling (``12/25/2026``), so a mixed window keeps its fixed end
    while the relative end still moves. When the composer has already encoded that
    relative end as days before today, the literal end stays the calendar day it
    wrote. An ask that names only calendar days, and a date more than a year from
    the compile day, stays that calendar day.
    """
    if not isinstance(question, str) or _RELATIVE_ASK.search(question) is None or not isinstance(today, date):
        return list(queries)
    many = isinstance(target, list)
    owners = {item.key: item for item in target} if many else {}
    rewritten = []
    for item in queries:
        owner = owners.get(item.integration) if many else target
        entity = owner.schema.entity(item.entity) if owner is not None else None
        # The composer already chose which end moves. The other end on that field is fixed.
        fixed = {cond.field for cond in item.where if _needs_clock(cond.value)}
        where = tuple(
            _as_relative(entity, cond, today, question, keep_literal=cond.field in fixed)
            for cond in item.where
        )
        rewritten.append(replace(item, where=where))
    return rewritten


def _as_relative(entity: Entity | None, cond: Condition, today: date, question: str, *, keep_literal: bool = False) -> Condition:
    field = entity.field(cond.field) if entity is not None else None
    if field is None or field.type != "date":
        return cond
    value = _shift_date(cond.value, today, question, keep_literal=keep_literal)
    return cond if value is cond.value else Condition(cond.field, cond.op, value)


def _shift_date(value, today: date, question: str, *, keep_literal: bool = False):
    if isinstance(value, str):
        return _shifted_day(value, today, question, keep_literal=keep_literal)
    if isinstance(value, list):
        shifted = [_shift_date(item, today, question, keep_literal=keep_literal) for item in value]
        return value if all(new is old for new, old in zip(shifted, value)) else shifted
    return value


def _question_names_day(question: str, day: str) -> bool:
    """True when the ask writes this day, so the bound is a fixed endpoint.

    The composer turns a named day into YYYY-MM-DD. The ask may have written that
    ISO day, a month-name spelling (``December 25, 2026``), or a US numeric
    spelling (``12/25/2026``). Either way the day is fixed and must not move
    when the view is replayed.
    """
    if re.search(rf"\b{re.escape(day)}\b", question) is not None:
        return True
    try:
        parsed = date.fromisoformat(day)
    except ValueError:
        return False
    return _question_spells_day(question, parsed) or _question_writes_numeric_day(question, parsed)


def _question_spells_day(question: str, day: date) -> bool:
    """True when the ask writes this calendar day with a month name and its year."""
    text = question.casefold()
    month = _month_pattern(day.month)
    number = rf"{day.day}(?:st|nd|rd|th)?(?!\d)"
    year = str(day.year)
    month_first = rf"\b{month}\s+{number},?\s*{year}\b"
    day_first = rf"\b{number}(?:\s+of)?\s+{month},?\s*{year}\b"
    return re.search(month_first, text) is not None or re.search(day_first, text) is not None


def _question_writes_numeric_day(question: str, day: date) -> bool:
    """True when the ask writes this calendar day as M/D/YYYY (``12/25/2026``)."""
    for month, dom, year in _US_NUMERIC_DAY.findall(question):
        try:
            written = date(int(year), int(month), int(dom))
        except ValueError:
            continue
        if written == day:
            return True
    return False


def _month_pattern(month: int) -> str:
    full = _MONTH_NAMES[month - 1]
    short = _MONTH_ABBRS[month - 1]
    names = [full]
    if month == 9:
        names.append("sept")  # the other ordinary abbreviation of September
    if short != full:
        names.append(short)
    return "(?:" + "|".join(name if name == full else name + r"\.?" for name in names) + ")"


def _shifted_day(value: str, today: date, question: str, *, keep_literal: bool = False):
    # A literal beside a bound the composer already counted from today is the fixed end.
    if keep_literal or not ISO_DATE.match(value) or _question_names_day(question, value):
        return value
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return value
    delta = (today - parsed).days
    if abs(delta) > MAX_RELATIVE_DAYS:
        return value
    return RelativeDay(delta)


def run(query: Query, entity: Entity, rows: list[dict]) -> tuple[list[dict], int]:
    """The rows this query selects: filtered, ordered, cut to its limit and projected to its fields (nothing else leaves). Also the count before the cut.
    Pure: it reads the rows it is given and writes nothing. A relative date is the day it is on this run."""
    if _clock_bound(query.where):
        today = utcnow().date()
        query = replace(query, where=tuple(Condition(c.field, c.op, _resolve(c.value, today)) for c in query.where))
    kept = [r for r in rows if all(_matches(r, entity, c) for c in query.where)]
    for name, direction in reversed(query.order_by):  # stable sorts, last key first
        spec = entity.field(name)
        present = [r for r in kept if r.get(name) is not None]
        absent = [r for r in kept if r.get(name) is None]
        present.sort(key=lambda r: _coerce(spec, r[name]), reverse=direction == "desc")
        kept = present + absent  # a missing value sorts last either way
    total = len(kept)
    return [{name: row.get(name) for name in query.select} for row in kept[: query.limit]], total
