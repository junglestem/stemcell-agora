"""Which read answers one composed query.

The shed is the default. A query routes to the source only when an explicit
end date asks for a day before ``barrier_date``. No end date stays on the
shed. An end on the barrier, with no explicit start before it, stays on the
shed. A bounded range that includes a day before the barrier takes one source
route and is not split. The composed spec decides that. Nothing here asks a
model, and nothing here repeats the month arithmetic: ``barrier_date`` is the
cutoff's calendar day.
"""
from datetime import date, timedelta, timezone

from apps.commondata.services import barrier_date

from .query import RelativeDay

SHED = "shed"
SOURCE = "source"
_DATE_OPS = frozenset({"eq", "in", "gt", "gte", "lt", "lte"})


class AskedDates:
    """The calendar span one query asks for, and whether that span crosses the barrier.

    ``start`` and ``end`` are inclusive. Either is None when that side is open.
    ``crosses`` is true only when an explicit end asks for a day before the
    barrier. An empty or contradictory span does not cross.
    """

    __slots__ = ("start", "end", "crosses")

    def __init__(self, start, end, crosses):
        self.start = start
        self.end = end
        self.crosses = crosses


def choose(query, entity, *, now):
    """``shed`` or ``source``. One query, one route."""
    return SOURCE if asked(query, entity, now=now).crosses else SHED


def asked(query, entity, *, now):
    today = now.astimezone(timezone.utc).date()
    barrier = barrier_date(now)
    grouped = {}
    for condition in query.where:
        spec = entity.field(condition.field) if entity is not None else None
        if spec is None or spec.type != "date" or condition.op not in _DATE_OPS:
            continue
        grouped.setdefault(condition.field, []).append(condition)
    if not grouped:
        return AskedDates(None, None, False)
    spans = [_field_span(conditions, today) for conditions in grouped.values()]
    if any(span.empty for span in spans):
        return AskedDates(None, None, False)
    crosses = any(_crosses(span, barrier) for span in spans)
    start, end = _union(spans)
    return AskedDates(start, end, crosses)


class _Span:
    __slots__ = ("empty", "low", "high", "points")

    def __init__(self, empty=False, low=None, high=None, points=None):
        self.empty = empty
        self.low = low
        self.high = high
        self.points = points


def _field_span(conditions, today):
    """Conditions on one date field are a conjunction over calendar days."""
    span = _Span()
    for condition in conditions:
        span = _intersect(span, condition, today)
        if span.empty:
            return span
    return span


def _intersect(span, condition, today):
    if span.empty:
        return span
    days = _dates(condition.value, today)
    if not days:
        return _Span(empty=True)
    low, high = span.low, span.high
    points = set(span.points) if span.points is not None else None
    op = condition.op
    if op in ("eq", "in"):
        wanted = set(days)
        points = wanted if points is None else points & wanted
    elif op == "gt":
        bound = days[0] + timedelta(days=1)
        low = bound if low is None else max(low, bound)
    elif op == "gte":
        bound = days[0]
        low = bound if low is None else max(low, bound)
    elif op == "lt":
        bound = days[0] - timedelta(days=1)
        high = bound if high is None else min(high, bound)
    else:
        bound = days[0]
        high = bound if high is None else min(high, bound)
    return _clip(_Span(False, low, high, points))


def _dates(value, today):
    if isinstance(value, RelativeDay):
        return [date.fromisoformat(value.on(today))]
    if isinstance(value, list):
        found = []
        for item in value:
            found.extend(_dates(item, today))
        return found
    if isinstance(value, str):
        return [date.fromisoformat(value)]
    return []


def _clip(span):
    if span.empty:
        return span
    if span.points is not None:
        kept = {
            day for day in span.points
            if (span.low is None or day >= span.low) and (span.high is None or day <= span.high)
        }
        if not kept:
            return _Span(empty=True)
        span.points = kept
    elif span.low is not None and span.high is not None and span.low > span.high:
        return _Span(empty=True)
    return span


def _crosses(span, barrier):
    """True when an explicit end asks for a day before ``barrier``.

    An open start is not that ask. An end on the barrier stays in the window
    unless the start is also explicit and before the barrier: that one bounded
    range crosses, and the query takes the source rather than two routes.
    """
    if span.empty:
        return False
    if span.points is not None:
        return any(day < barrier for day in span.points)
    if span.high is None:
        return False
    if span.high < barrier:
        return True
    return span.low is not None and span.low < barrier


def _union(spans):
    """One window wide enough for every constrained date field. The query is not split."""
    start = None
    end = None
    open_low = False
    open_high = False
    for span in spans:
        low, high = _edges(span)
        if low is None:
            open_low = True
        elif start is None or low < start:
            start = low
        if high is None:
            open_high = True
        elif end is None or high > end:
            end = high
    if open_low:
        start = None
    if open_high:
        end = None
    return start, end


def _edges(span):
    if span.points is not None:
        return min(span.points), max(span.points)
    return span.low, span.high
