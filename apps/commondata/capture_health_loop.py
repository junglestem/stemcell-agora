"""Refresh count snapshots on the web service even when collector housekeeping is busy."""

import logging
import os
import sys
import threading
import time
from pathlib import Path

from django.db import connections, transaction

from apps.commondata.capture_health import REFRESH_LOCK, refresh_capture_stats
from apps.commondata.snapshot_schedule import read_snapshot_schedule
from apps.core.services import utcnow

logger = logging.getLogger(__name__)
RECHECK_SECONDS = 5


def refresh_if_due(connection, *, startup=False):
    """Run the scheduled snapshot under the shared worker lock."""
    with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", (REFRESH_LOCK,))
        if not cursor.fetchone()[0]:
            return None if startup else False
        schedule = read_snapshot_schedule(cursor)
        now = utcnow()
        due = schedule.next_due is not None and schedule.next_due <= now
        if startup or schedule.next_due is None:
            cursor.execute("""
                SELECT min(stat.measured_at),
                       count(*) FILTER (WHERE stat.measured_at IS NULL)
                FROM public.collector_integration AS integration
                LEFT JOIN public.collector_capture_stat AS stat USING (integration_key)
            """)
            measured_at, missing = cursor.fetchone()
            if measured_at is None and not missing:
                return False
            due = due or bool(missing) or schedule.stale_at_startup(measured_at, now)
        if due:
            # Recent fact writes and concurrent activity can delay the aggregate.
            cursor.execute("SET LOCAL statement_timeout = '5min'")
            refresh_capture_stats(connection, now)
        if due or schedule.next_due is None:
            cursor.execute("""
                UPDATE public.collector_snapshot_schedule
                SET next_due = %s, anchor_utc = COALESCE(anchor_utc, %s),
                    zone_name = COALESCE(zone_name, %s)
                WHERE revision = %s
            """, (schedule.next_after(utcnow()), schedule.utc_anchor, schedule.zone.key, schedule.revision))
        return due


def _loop(alias):
    connection = connections[alias]
    startup = True
    while True:
        delay = RECHECK_SECONDS
        try:
            if refresh_if_due(connection, startup=startup) is not None:
                startup = False
        except Exception:
            logger.exception("Capture health snapshot refresh failed")
            delay = 60
        finally:
            connection.close()
        time.sleep(delay)


def start(alias):
    """Start once per deployed Gunicorn worker when WSGI loads."""
    if os.environ.get("AGORA_PROCESS_ROLE", "web") != "web" or alias != "agora_app":
        return
    if any(Path(arg).name == "gunicorn" for arg in sys.argv):
        threading.Thread(target=_loop, args=(alias,), name="agora-capture-health", daemon=True).start()
