"""Periodic collector dispatch. Loaded only by the collector worker's Huey consumer.

The web role does not import this module. Row cadence stays on ``collector_integration``
(default 300 seconds). This task wakes once a minute, which is Huey's crontab resolution.
A tick that overlaps a running tick is skipped.
"""
import logging
import os
from datetime import datetime, timezone

from django.db import connections
from huey import crontab
from huey.contrib.djhuey import HUEY, periodic_task
from huey.exceptions import TaskLockedException

from apps.commondata.collector.dispatch import LOCK_NAME, dispatch_due

LOGGER = logging.getLogger("collector")


def acquire_dispatch_lock(huey, name=LOCK_NAME):
    """The Huey lock for one dispatch. ``None`` means a dispatch is already running."""
    lock = huey.lock_task(name)
    if lock.is_locked():
        return None
    try:
        lock.acquire()
    except TaskLockedException:
        return None
    return lock


@periodic_task(crontab(minute="*"))
def dispatch_due_polls():
    lock = acquire_dispatch_lock(HUEY)
    if lock is None:
        LOGGER.info("collector dispatch overlapped")
        return
    try:
        connection = connections["agora_collector"]
        try:
            dispatch_due(connection, now=datetime.now(timezone.utc), environ=os.environ, log=LOGGER.info)
        finally:
            connection.close()
    finally:
        lock.release()
