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
from functools import cache

from django.db import connections
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder
from huey import crontab
from huey.contrib.djhuey import periodic_task

from apps.commondata.collector.dispatch import dispatch_due

LOGGER = logging.getLogger("collector")
ANSWERS = {}


@cache
def build_migrations():
    return frozenset(MigrationLoader(None).disk_migrations)


@periodic_task(crontab(minute="*"))
def dispatch_due_polls():
    connection = connections["agora_collector"]
    lock_connection = connection.copy()
    try:
        lock_connection.ensure_connection()
        # A transaction pool pins one backend until this transaction ends.
        # Keep it separate so dispatch can commit its own work during the tick.
        with lock_connection.connection.transaction(), lock_connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock_shared(118, 1)")
            if not cursor.fetchone()[0]:
                LOGGER.info("collector wake deferred while database maintenance holds the migration lock")
                return
            if MigrationRecorder(connection).applied_migrations().keys() != build_migrations():
                LOGGER.info("collector wake deferred until the worker build matches applied migrations")
                return
            dispatch_due(
                connection, now=datetime.now(timezone.utc), environ=os.environ, log=LOGGER.info, answers=ANSWERS,
            )
    finally:
        try:
            lock_connection.close()
        finally:
            connection.close()


@periodic_task(crontab(minute="17", hour="3"))
def sweep_retention():
    from apps.commondata.collector.retention import sweep

    connection = connections["agora_collector"]
    try:
        sweep(connection, datetime.now(timezone.utc), apply=os.environ.get("AGORA_RETENTION_MODE") == "apply")
    finally:
        connection.close()
