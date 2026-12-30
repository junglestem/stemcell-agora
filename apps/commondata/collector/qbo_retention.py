"""ExchangeRate retention uses the provider's UTC calendar date."""
from calendar import monthrange
from datetime import timezone

from apps.commondata.collector.capture import retire_current


QBO_KEYS = frozenset({"quickbooks", "quickbooks_demo"})


def rate_cutoff(now):
    today = now.astimezone(timezone.utc).date()
    year = today.year - 1
    return today.replace(year=year, day=min(today.day, monthrange(year, today.month)[1]))


def retire_exchange_rates(cursor, now, keys=QBO_KEYS):
    """Tombstone expired currents, preserving the captured observations."""
    cursor.execute("""
        SELECT id FROM public.facts_endpoint
        WHERE integration_key = ANY(%s) AND dataset = 'exchangerate'
        ORDER BY id
    """, (sorted(keys),))
    cutoff = rate_cutoff(now)
    return sum(
        retire_current(cursor, now, endpoint, (), rate_cutoff=cutoff)
        for (endpoint,) in cursor.fetchall()
    )
