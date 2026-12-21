"""Periodic collector dispatch. Loaded only by the collector worker's Huey consumer.

The web role does not import this module. Row cadence stays on ``collector_integration``
(default 300 seconds). This task wakes once a minute, which is Huey's crontab resolution
(``DISPATCH_INTERVAL`` in ``collector.dispatch``). Dataset health keeps that wake, and the
row's poll timeout, in the freshness window.
Overlap is the Postgres session advisory lock inside ``dispatch_due``. Huey's ``lock_task``
is not used: it does not expire, so a killed worker would leave every later tick skipped.
"""
import logging
import os
from datetime import datetime, timezone

from django.db import connections
from huey import crontab
from huey.contrib.djhuey import periodic_task

from apps.commondata.collector.dispatch import dispatch_due

LOGGER = logging.getLogger("collector")


@periodic_task(crontab(minute="*"))
def dispatch_due_polls():
    connection = connections["agora_collector"]
    try:
        dispatch_due(connection, now=datetime.now(timezone.utc), environ=os.environ, log=LOGGER.info)
    finally:
        connection.close()
