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
    return record_date_refusal(payload, paths, threshold, observed=observed, allow_unknown=allow_unknown) is None


def record_date_refusal(payload, paths, threshold, *, observed=None, allow_unknown=False):
    """Report why the existing gate would refuse an observation."""
    if not paths:
        return "policy" if observed is not None and observed < threshold else None
    for path in paths:
        value = payload
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if value is None or value == "":
            continue
        try:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                seconds = value / 1000 if abs(value) >= 100_000_000_000 else value
                stamp = datetime.fromtimestamp(seconds, timezone.utc)
            elif isinstance(value, str) and (len(value) == 10 or len(value) == 8 and value.isdigit()):
                return "policy" if date.fromisoformat(value) < threshold.date() else None
            else:
                stamp = datetime.fromisoformat(value)
            stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
            return "policy" if stamp < threshold else None
        except (ValueError, TypeError, OverflowError, OSError):
            return None if allow_unknown else "invalid-clock"
    return None if allow_unknown else "declaration"
