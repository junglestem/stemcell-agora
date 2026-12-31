"""Calendar window shared by source admission, capture retention, and query routing.

``cutoff`` is the only month arithmetic. The collector gate and the purge compare
against that instant. ``barrier_date`` is its calendar day, the oldest day the
shed holds. Query routing calls ``barrier_date`` and does not repeat the arithmetic.
"""

from calendar import monthrange
from datetime import date, datetime, timezone


def cutoff(now):
    now = now.astimezone(timezone.utc)
    year = now.year - 1
    return now.replace(year=year, day=min(now.day, monthrange(year, now.month)[1]))


def barrier_date(now):
    """Oldest shed day B. This is the calendar day of ``cutoff(now)``."""
    return cutoff(now).date()


def record_in_window(payload, paths, threshold, *, observed=None, allow_unknown=False):
    if not paths:
        return observed is None or observed >= threshold
    for path in paths:
        value = payload
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is None or value == "":
            continue
        try:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                seconds = value / 1000 if abs(value) >= 100_000_000_000 else value
                return datetime.fromtimestamp(seconds, timezone.utc) >= threshold
            if isinstance(value, str) and (len(value) == 10 or len(value) == 8 and value.isdigit()):
                return date.fromisoformat(value) >= threshold.date()
            stamp = datetime.fromisoformat(value)
            return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)) >= threshold
        except (ValueError, TypeError, OverflowError, OSError):
            return allow_unknown
    return allow_unknown
