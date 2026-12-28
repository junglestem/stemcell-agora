"""Periodic collector dispatch. Loaded only by the collector worker's Huey consumer.

The web role does not import this module. An automatic row follows the system
heartbeat. A manual row keeps the cadence stored on ``collector_integration``.
Huey enqueues this task once a minute (``DISPATCH_INTERVAL``).
``dispatch_due`` waits inside that minute. Its first wait is five seconds, then
it asks the keeper and sleeps the seconds that answer returns. A yes is five
seconds either side of the mark. An automatic poll's clock is that mark, including
when several integrations share it, so a 90 second cadence is kept. A wake
that sleeps until its last second still takes a beat there when the sleep returns a
little late. Dataset health uses twice the effective polling cadence.
Postgres serializes keeper decisions and guards each in-flight integration.
Other Huey ticks can plan while an integration is on the network.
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
