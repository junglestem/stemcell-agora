"""Reconcile the integration health events shown in the business-events panel."""
from datetime import datetime, timezone

# Display bound for legacy retry counts until those fields are removed.
PARTIAL_RETRY_BOUND = 3


def reconcile_integration_health(connection, now):
    """Record integration health without moving the poll deadline."""
    from apps.commondata.capture_health import dataset_health
    from apps.moab.services import INTEGRATION_NAMES
    from apps.notifications.services import sync_integration_status

    with connection.cursor() as cursor:
        cursor.execute("SELECT integration_key FROM public.collector_integration WHERE enabled")
        enabled = [row[0] for row in cursor.fetchall()]
        coverage = dataset_health(cursor, enabled, now=now)
        cursor.execute("""
            SELECT i.integration_key, i.enabled, i.org_node_id::text, n.tenant_id::text,
                   COALESCE(s.last_error_class, ''), s.backoff_until
            FROM public.collector_integration AS i
            JOIN public.tenancy_orgnode AS n ON n.id = i.org_node_id
            LEFT JOIN public.collector_state AS s ON s.integration_key = i.integration_key
        """)
        stored = cursor.fetchall()
        for key, is_enabled, node_id, tenant_id, error_class, backoff_until in stored:
            if not is_enabled:
                status, detail = None, []
            elif _backoff_pending(backoff_until, now):
                # An upstream wait is represented by the existing backoff state.
                status, detail = "Backing off", ["Backing off until the next attempt"]
            elif key not in coverage:
                continue
            else:
                badge, issues, _latest, _seconds = coverage[key]
                status = badge["value"]
                detail = list(issues)
                if status == "Broken" and error_class:
                    detail = [error_class, *detail]
            name = INTEGRATION_NAMES.get(key, key)
            sync_integration_status(
                tenant_id, node_id, key, name, status, detail, at=now, using=connection.alias,
            )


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
