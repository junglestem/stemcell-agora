"""Partial-coverage retry, and the integration-health event the collector records.

A settled run that leaves only some configured datasets fresh is Partial. The next
poll is pulled forward to one collector wake (``PARTIAL_RETRY_SECONDS``), which is
sooner than the usual 300-second cadence and is not a 429 wait. The poll stays the
integration's own poll: this module never hands the poller a shorter dataset list.
After ``PARTIAL_RETRY_BOUND`` of those early polls have been scheduled, the row
returns to its cadence and the open event stays open.

Partial and Broken are written to the business-events panel through
``apps.notifications.services``. The row is cleared, not deleted, when coverage
earns Connected again or the integration is disabled. Committed marks keep their scheduled ``due_at``.
"""
from datetime import datetime, timedelta, timezone

# Not the beat. Partial coverage is retried after one minute, or sooner when the
# row's own cadence is shorter. That early due is not snapped onto the beat.
PARTIAL_RETRY_SECONDS = 60
PARTIAL_RETRY_BOUND = 3


def reconcile_integration_health(connection, now, *, running=()):
    """Record earned Partial or Broken coverage, and schedule a bounded early poll when it is Partial."""
    from apps.commondata.capture_health import dataset_health
    from apps.moab.services import INTEGRATION_NAMES
    from apps.notifications.services import sync_integration_status

    with connection.cursor() as cursor:
        cursor.execute("SELECT integration_key FROM public.collector_integration WHERE enabled")
        enabled = [row[0] for row in cursor.fetchall()]
        coverage = dataset_health(cursor, enabled, now=now)
        cursor.execute("""
            SELECT i.integration_key, i.enabled, i.org_node_id::text, n.tenant_id::text,
                   i.cadence_seconds, (s.integration_key IS NOT NULL),
                   s.due_at, COALESCE(s.partial_retries, 0), s.cadence_anchor,
                   COALESCE(s.last_error_class, ''), s.backoff_until
            FROM public.collector_integration AS i
            JOIN public.tenancy_orgnode AS n ON n.id = i.org_node_id
            LEFT JOIN public.collector_state AS s ON s.integration_key = i.integration_key
        """)
        stored = cursor.fetchall()
        for key, is_enabled, node_id, tenant_id, cadence, has_state, due_at, retries, anchor, error_class, backoff_until in stored:
            retries = int(retries or 0)
            if not is_enabled:
                status, detail = None, []
                new_retries, new_due = retries, None
            elif _backoff_pending(backoff_until, now):
                # Waiting out our own backoff is not another failure, and it is not
                # pulled forward by the partial-coverage retry.
                status, detail = "Backing off", ["Backing off until the next attempt"]
                new_retries, new_due = retries, None
            elif key not in coverage:
                continue
            else:
                badge, issues, _latest, _seconds = coverage[key]
                status = badge["value"]
                detail = list(issues)
                if status == "Broken" and error_class:
                    detail = [error_class, *detail]
                new_retries, new_due = _retry_update(
                    status, retries, due_at, anchor is not None, int(cadence), now,
                )
            if has_state and key not in running and (new_due is not None or new_retries != retries):
                _store_retry(cursor, key, new_retries, new_due, due_at, anchor, retries)
            name = INTEGRATION_NAMES.get(key, key)
            sync_integration_status(
                tenant_id, node_id, key, name, status, detail, at=now, using=connection.alias,
            )


def clear_settled_retry(cursor, key, now):
    """Clear recovered coverage while settlement still owns the state row."""
    from apps.commondata.capture_health import dataset_health

    coverage = dataset_health(cursor, [key], now=now)
    if key in coverage and coverage[key][0]["value"] == "Connected":
        cursor.execute("""
            UPDATE public.collector_state SET partial_retries = 0 WHERE integration_key = %s
        """, (key,))


def _backoff_pending(moment, now):
    if moment is None:
        return False
    if not isinstance(moment, datetime):
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return moment > now


def _retry_update(status, retries, due_at, cadence_managed, cadence, now):
    """The next partial-retry count and due time. ``None`` due means leave the row's clock alone."""
    if status == "Connected":
        return (0, None) if retries else (retries, None)
    if status != "Partial" or not cadence_managed:
        return retries, None
    wait = min(PARTIAL_RETRY_SECONDS, max(int(cadence), 0))
    # One collector wake, on a whole second. Elapsed microseconds are not part of the pull-forward.
    target = now.replace(microsecond=0) + timedelta(seconds=wait)
    # Already due, or due sooner than this retry: do not spend a bounded attempt, and do not delay the row.
    if retries >= PARTIAL_RETRY_BOUND or due_at is None or due_at <= target:
        return retries, None
    return retries + 1, target


def _store_retry(cursor, key, retries, due_at, previous_due, anchor, previous_retries):
    cursor.execute("""
        UPDATE public.collector_state
        SET partial_retries = %s, due_at = COALESCE(%s, due_at)
        WHERE integration_key = %s AND due_at IS NOT DISTINCT FROM %s
          AND cadence_anchor IS NOT DISTINCT FROM %s AND partial_retries = %s
    """, (retries, due_at, key, previous_due, anchor, previous_retries))
