"""Refresh count snapshots on the web service even when collector housekeeping is busy."""

import logging
import os
import sys
import threading
import time
from pathlib import Path

from django.db import connections, transaction

from apps.commondata.capture_health import refresh_capture_stats
from apps.commondata.collector.heartbeat import read_beat
from apps.core.services import utcnow

logger = logging.getLogger(__name__)
# Independent of the collector housekeeping lock, which can be starved by polls.
REFRESH_LOCK = 0x4361707475726553
RECHECK_SECONDS = 5


def refresh_if_due(connection):
    """Refresh once per deployment beat across web workers when the snapshot is stale."""
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", (REFRESH_LOCK,))
        if not cursor.fetchone()[0]:
            return False
        beat = read_beat(cursor)
        cursor.execute("""
            SELECT min(stat.measured_at),
                   count(*) FILTER (WHERE stat.measured_at IS NULL)
            FROM public.collector_integration AS integration
            LEFT JOIN public.collector_capture_stat AS stat USING (integration_key)
        """)
        measured_at, missing = cursor.fetchone()
        if measured_at is None and not missing:
            return False
        now = utcnow()
        if not missing and (now - measured_at).total_seconds() < beat:
            return False
        # The full history scan can outlast agora_app's 30s role default.
        # This transaction belongs to the background worker and ends after the upsert.
        cursor.execute("SET LOCAL statement_timeout = '5min'")
        refresh_capture_stats(connection, now)
        return True


def _loop(alias):
    connection = connections[alias]
    while True:
        try:
            refresh_if_due(connection)
        except Exception:
            logger.exception("Capture health snapshot refresh failed")
        finally:
            connection.close()
        time.sleep(RECHECK_SECONDS)


def start(alias):
    """Start once per deployed Gunicorn worker when WSGI loads."""
    if os.environ.get("AGORA_PROCESS_ROLE", "web") != "web" or alias != "agora_app":
        return
    if any(Path(arg).name == "gunicorn" for arg in sys.argv):
        threading.Thread(target=_loop, args=(alias,), name="agora-capture-health", daemon=True).start()
