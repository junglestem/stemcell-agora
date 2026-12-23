"""Periodic collector dispatch. Loaded only by the collector worker's Huey consumer.

The web role does not import this module. Row cadence stays on ``collector_integration``
(default 300 seconds). Huey enqueues this task once a minute (``DISPATCH_INTERVAL``).
``dispatch_due`` waits inside that minute. Its first wait is five seconds, then
it asks the keeper and sleeps the seconds that answer returns. A yes is five
seconds either side of the mark. An automatic poll's clock is that mark, including
when several integrations share it, so a 90 second cadence is kept. A wake
that sleeps until its last second still takes a beat there when the sleep returns a
little late. Dataset health keeps the minute, and the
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
ANSWERS = {}


@periodic_task(crontab(minute="*"))
def dispatch_due_polls():
    connection = connections["agora_collector"]
    try:
        dispatch_due(
            connection, now=datetime.now(timezone.utc), environ=os.environ, log=LOGGER.info, answers=ANSWERS,
        )
    finally:
        connection.close()
