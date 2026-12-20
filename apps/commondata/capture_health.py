"""Capture-mode setting and the staged health snapshot the Health & Events pages read.

The collector writes the count snapshot the way the websites adapter stages its own
health observations: ordinary queries, then a row the application reads. The pages do
not count fact tables and do not use database-admin statistics.

``capture_mode`` is stored and displayed. Collector dispatch does not read it. A manual
mode choice pins the row (``capture_pinned``). Automatic, with the mode left unchanged,
clears the pin. #198's promotion worker is the writer that will set ``capture_set_kind``
to ``worker``; this module only records manual choices. Dedup counters stay null and
``dedup_active`` stays false until that engine fills them.
"""
import logging
import re

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections, transaction

from apps.core.services import utcnow

logger = logging.getLogger(__name__)

MODES = ("off", "shadow", "on")
HOLDS = ("pinned", "automatic")
PIN_REASON = "Set from Integration health."
RELEASE_REASON = "Handed back to the promotion worker."
CAPTURE_MODE_NOTE = (
    "Capture mode is stored on the collector row for the promotion worker. "
    "It does not change what the collector writes. Choosing Off, Shadow, or On pins the integration. "
    "Automatic applies when the mode is left unchanged, and hands it back to the worker."
)
CAPTURE_TOTALS_NOTE = (
    "Totals of the collector's staged snapshot. Staged-read latency is the latest sample, not a sum. "
    "Dedup counters stay not active until the capture engine is running. Nothing here changes capture."
)
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")

_REFRESH = """
    INSERT INTO public.collector_capture_stat AS stat (
        integration_key, measured_at, captures, changes, records, history_rows
    )
    SELECT i.integration_key, %s,
           COALESCE(runs.captures, 0),
           COALESCE(facts.changes, 0),
           COALESCE(pointers.records, 0),
           COALESCE(facts.history_rows, 0)
    FROM public.collector_integration AS i
    LEFT JOIN (
        SELECT integration_key, count(*) AS captures
        FROM public.collector_run
        WHERE outcome = 'settled'
        GROUP BY integration_key
    ) AS runs ON runs.integration_key = i.integration_key
    LEFT JOIN (
        SELECT endpoint.integration_key,
               count(*) FILTER (WHERE fact.state = 'settled') AS changes,
               count(*) AS history_rows
        FROM public.facts_fact AS fact
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = fact.endpoint_id
        GROUP BY endpoint.integration_key
    ) AS facts ON facts.integration_key = i.integration_key
    LEFT JOIN (
        SELECT endpoint.integration_key, count(*) AS records
        FROM public.facts_record_current AS current
        JOIN public.facts_endpoint AS endpoint ON endpoint.id = current.endpoint_id
        GROUP BY endpoint.integration_key
    ) AS pointers ON pointers.integration_key = i.integration_key
    ON CONFLICT (integration_key) DO UPDATE SET
        measured_at = EXCLUDED.measured_at,
        captures = EXCLUDED.captures,
        changes = EXCLUDED.changes,
        records = EXCLUDED.records,
        history_rows = EXCLUDED.history_rows
"""


class CaptureModeError(Exception):
    """The posted capture mode could not be stored. ``message`` is safe to show."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def refresh_capture_stats(connection, now):
    """Upsert count snapshots. Leaves latency and dedup columns alone."""
    with transaction.atomic(using=connection.alias):
        with connection.cursor() as cursor:
            cursor.execute(_REFRESH, (now,))


def note_staged_read(integration, latency_ms, when=None):
    """Record one staged-read sample. A failure here does not fail the read."""
    if not isinstance(integration, str) or not _KEY.fullmatch(integration):
        return
    latency = max(0, int(latency_ms))
    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return
    try:
        with connections[alias].cursor() as cursor:
            cursor.execute("""
                INSERT INTO public.collector_capture_stat
                    (integration_key, read_latency_ms, read_measured_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (integration_key) DO UPDATE SET
                    read_latency_ms = EXCLUDED.read_latency_ms,
                    read_measured_at = EXCLUDED.read_measured_at
            """, (integration, latency, when or utcnow()))
    except Exception as exc:
        logger.warning("capture stat latency was not recorded: %s", type(exc).__name__)


def list_capture_health():
    """One display row per integration, from the staged snapshot."""
    from apps.moab.services import INTEGRATION_NAMES

    alias = settings.AGORA_DB_ALIAS
    if alias not in connections:
        return []
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT i.integration_key, i.enabled, i.capture_mode, i.capture_pinned,
                   i.capture_set_by, i.capture_set_kind, i.capture_set_at, i.capture_reason,
                   s.measured_at, s.captures, s.changes, s.records, s.history_rows,
                   s.read_latency_ms, s.read_measured_at, s.dedup_active, s.dittos, s.volatile_fields
            FROM public.collector_integration AS i
            LEFT JOIN public.collector_capture_stat AS s ON s.integration_key = i.integration_key
            ORDER BY i.integration_key
        """)
        stored = cursor.fetchall()
    return [_present(row, INTEGRATION_NAMES) for row in stored]


def capture_totals(rows):
    """The same figures, summed. Latency is the latest sample. Dedup stays not-active until any row is active."""
    staged = [row for row in rows if row["measured"]]
    measured = bool(staged)
    records = sum(row["records_n"] or 0 for row in staged)
    history = sum(row["history_n"] or 0 for row in staged)
    active = [row for row in rows if row["dedup_active"]]
    latest = _latest_latency(rows)
    return {
        "integrations": len(rows),
        "staged": len(staged),
        "figures": [
            _figure("captures", "Captures", _sum(staged, "captures_n") if measured else "Not staged", not measured),
            _figure("changes", "Full-append changes", _sum(staged, "changes_n") if measured else "Not staged", not measured),
            _figure("records", "Records", _sum(staged, "records_n") if measured else "Not staged", not measured),
            _figure("history", "History rows", _sum(staged, "history_n") if measured else "Not staged", not measured),
            _figure("ratio", "History per record", _ratio(measured, records, history), not measured or not records),
            _figure("latency", "Staged-read latency", latest[0], latest[1]),
            _figure("dittos", "Dittos", _dedup_total(active, "dittos_n"), not active),
            _figure("volatile", "Volatile fields", _dedup_total(active, "volatile_n"), not active),
        ],
    }


def set_capture_mode(*, actor, integration_key, mode, hold, reason):
    """Store a manual choice. A changed mode pins. Automatic with the same mode releases the pin.

    Returns ``updated`` or ``unchanged``. Raises ``CaptureModeError`` for a bad post and
    ``PermissionDenied`` when the actor is not an operator.
    """
    _operator(actor)
    if not isinstance(integration_key, str) or not _KEY.fullmatch(integration_key):
        raise CaptureModeError("Unknown integration.")
    if mode not in MODES:
        raise CaptureModeError("Capture mode must be off, shadow, or on.")
    if hold not in HOLDS:
        raise CaptureModeError("Stewardship must be pinned or automatic.")
    text = (reason or "").strip()
    if len(text) > 200:
        raise CaptureModeError("Reason must be 200 characters or fewer.")
    who = (getattr(actor, "email", "") or "").strip() or str(actor.pk)
    if len(who) > 320:
        raise CaptureModeError("The actor identity is too long to store.")

    alias = settings.AGORA_DB_ALIAS
    with connections[alias].cursor() as cursor:
        cursor.execute("""
            SELECT capture_mode, capture_pinned, capture_set_by, capture_set_kind, capture_reason,
                   capture_set_at IS NULL
            FROM public.collector_integration
            WHERE integration_key = %s
        """, (integration_key,))
        current = cursor.fetchone()
        if current is None:
            raise CaptureModeError("Unknown integration.")
        stored_mode, stored_pinned, stored_by, stored_kind, stored_reason, never = current
        if mode != stored_mode:
            pinned, chosen, why = True, mode, text or PIN_REASON
        elif hold == "pinned":
            pinned, chosen, why = True, stored_mode, text or PIN_REASON
        else:
            if never and not text:
                return "unchanged"
            pinned, chosen, why = False, stored_mode, text or RELEASE_REASON
        if (chosen, pinned, who, "manual", why) == (stored_mode, stored_pinned, stored_by, stored_kind, stored_reason):
            return "unchanged"
        cursor.execute("""
            UPDATE public.collector_integration
            SET capture_mode = %s, capture_pinned = %s, capture_set_by = %s,
                capture_set_kind = 'manual', capture_set_at = %s, capture_reason = %s
            WHERE integration_key = %s
        """, (chosen, pinned, who, utcnow(), why, integration_key))
    return "updated"


def _operator(actor):
    from apps.access import services as access

    if not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
        raise PermissionDenied
    tier, _ = access.access_resolver().access_for(actor.pk)
    if tier not in {"tenant_owner", "tenant_admin"}:
        raise PermissionDenied


def _present(row, names):
    (key, enabled, mode, pinned, set_by, set_kind, set_at, reason,
     measured_at, captures, changes, records, history, latency_ms, latency_at,
     dedup_active, dittos, volatile) = row
    measured = measured_at is not None
    dedup_active = bool(dedup_active)
    return {
        "key": key,
        "name": names.get(key, key),
        "enabled": bool(enabled),
        "enabled_label": "Enabled" if enabled else "Disabled",
        "mode": mode,
        "hold": "pinned" if pinned else "automatic",
        "reason": reason,
        "provenance": _provenance(set_kind, pinned, set_by, set_at),
        "set_at": set_at,
        "measured": measured,
        "captures_n": captures,
        "changes_n": changes,
        "records_n": records,
        "history_n": history,
        "read_latency_ms": latency_ms,
        "read_measured_at": latency_at,
        "dedup_active": dedup_active,
        "dittos_n": dittos,
        "volatile_n": volatile,
        "figures": [
            _figure("captures", "Captures", _count(measured, captures), not measured),
            _figure("changes", "Full-append changes", _count(measured, changes), not measured),
            _figure("records", "Records", _count(measured, records), not measured),
            _figure("history", "History rows", _count(measured, history), not measured),
            _figure("ratio", "History per record", _ratio(measured, records, history), not measured or not records),
            _figure("latency", "Staged-read latency", _latency(latency_ms), latency_ms is None),
            _figure("dittos", "Dittos", _dedup(dedup_active, dittos), not dedup_active or dittos is None),
            _figure("volatile", "Volatile fields", _dedup(dedup_active, volatile), not dedup_active or volatile is None),
        ],
    }


def _provenance(kind, pinned, set_by, set_at):
    if set_at is None:
        return "Automatic. No switch recorded yet."
    if kind == "worker":
        who = set_by or "the promotion worker"
        return f"Set by the promotion worker ({who})."
    if pinned:
        return f"Pinned by {set_by}."
    return f"Automatic. Handed back by {set_by}."


def _figure(slug, label, value, quiet):
    return {"slug": slug, "label": label, "value": value, "quiet": quiet}


def _count(measured, value):
    if not measured:
        return "Not staged"
    return f"{int(value or 0):,}"


def _latency(value):
    if value is None:
        return "Not measured"
    return f"{int(value):,} ms"


def _ratio(measured, records, history):
    if not measured:
        return "Not staged"
    if not records:
        return "—"
    return f"{(history or 0) / records:.1f}"


def _dedup(active, value):
    if not active or value is None:
        return "Not active"
    return f"{int(value):,}"


def _dedup_total(active_rows, field):
    if not active_rows:
        return "Not active"
    if all(row[field] is None for row in active_rows):
        return "Not active"
    return f"{sum(row[field] or 0 for row in active_rows):,}"


def _sum(rows, field):
    return f"{sum(row[field] or 0 for row in rows):,}"


def _latest_latency(rows):
    samples = [row for row in rows if row["read_measured_at"] is not None and row["read_latency_ms"] is not None]
    if not samples:
        return "Not measured", True
    sample = max(samples, key=lambda row: (row["read_measured_at"], row["key"]))
    return f"{int(sample['read_latency_ms']):,} ms · {sample['name']}", False
