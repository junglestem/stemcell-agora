"""One Huey tick asks the database which integrations are due.

The tick is once a minute. Each row's own ``cadence_seconds`` (default 300) decides whether that
tick polls it. Overlap is only a session advisory lock held for the whole tick, including the
network read. A second tick that arrives while this one is still running does not start another
poll. The lock ends when the database session ends, so a killed worker does not leave it held.
"""
import os
from datetime import datetime, timedelta, timezone

from apps.commondata.collector.pollers import REGISTRY
from apps.commondata.collector.schedule import cycle

# Stable key for pg_try_advisory_lock. One collector dispatch at a time.
LOCK_KEY = 118102

# ``tasks.dispatch_due_polls`` is ``crontab(minute="*")``. Huey enqueues that
# periodic task once a minute, so a row due just after a wake waits for the next
# one. Dataset health keeps this gap in the freshness window. The web role
# imports this module and does not import ``tasks``, which is what loads Huey.
DISPATCH_INTERVAL = timedelta(minutes=1)


def dispatch_due(connection, *, now=None, environ=None, registry=None, log=None, transport=None, sleep=None, prober=None, clock=None, completed=None):
    """Poll due integrations unless another dispatch already holds the overlap lock.

    ``now`` is the start of this tick. A throttle's deadline is measured when the attempt
    finishes (``completed``, or the wall clock), so a 429 late in the poll keeps the full
    server wait.
    """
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
            completed=completed,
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
