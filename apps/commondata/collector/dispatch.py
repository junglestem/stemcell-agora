"""One Huey tick asks the database which integrations are due.

The tick is once a minute. Each row's own ``cadence_seconds`` (default 300) decides whether that
tick polls it. Overlap is only a session advisory lock held for the whole tick, including the
network read. A second tick that arrives while this one is still running does not start another
poll. The lock ends when the database session ends, so a killed worker does not leave it held.
"""
import os
from datetime import datetime, timezone

from apps.commondata.collector.pollers import REGISTRY
from apps.commondata.collector.schedule import cycle

# Stable key for pg_try_advisory_lock. One collector dispatch at a time.
LOCK_KEY = 118102


def dispatch_due(connection, *, now=None, environ=None, registry=None, log=None, transport=None, sleep=None, prober=None, clock=None):
    """Poll due integrations unless another dispatch already holds the overlap lock."""
    now = now or datetime.now(timezone.utc)
    if not _try_lock(connection):
        if log:
            log("collector dispatch overlapped")
        return False
    try:
        return cycle(
            connection,
            now=now,
            environ=os.environ if environ is None else environ,
            registry=REGISTRY if registry is None else registry,
            log=log,
            transport=transport,
            sleep=sleep,
            prober=prober,
            clock=clock,
        )
    finally:
        _unlock(connection)


def _try_lock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
        return bool(cursor.fetchone()[0])


def _unlock(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
