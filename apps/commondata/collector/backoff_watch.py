"""Measure collector failure streaks and reconcile their GitHub issues."""

import logging
import os

from .conformance_issues import CREDENTIAL_ENV, IssueSink
from .errors import BudgetExhausted, PollError

LOGGER = logging.getLogger(__name__)
MARKER_PREFIX = "<!-- agora-backoff:v1:"


def _measure(cursor, now):
    # Successful settlement clears both the deadline and failure streak.
    # Skipped runs can carry the failure count forward, so check the last
    # two completed outcomes before filing for re-entry.
    cursor.execute("""
        INSERT INTO public.collector_backoff_incident
            (integration_key, observed_at, previous_success_run, last_success_at,
             failure_count, error_class, backoff_until)
        SELECT i.integration_key, %s, COALESCE((
                   SELECT max(r.id) FROM public.collector_run AS r
                   WHERE r.integration_key = i.integration_key AND r.outcome = 'settled'
               ), 0), s.last_success_at, s.consecutive_failures, s.last_error_class, s.backoff_until
        FROM public.collector_integration AS i
        JOIN public.collector_state AS s USING (integration_key)
        WHERE i.enabled AND s.backoff_until IS NOT NULL
          AND (
              s.backoff_until <= %s
              OR (s.consecutive_failures >= 2 AND ARRAY(
                  SELECT r.outcome::text FROM public.collector_run AS r
                  WHERE r.integration_key = i.integration_key AND r.finished_at IS NOT NULL
                  ORDER BY r.id DESC LIMIT 2
              ) = ARRAY['failed', 'failed'])
          )
          AND NOT EXISTS (
              SELECT 1 FROM public.collector_backoff_incident AS incident
              WHERE incident.integration_key = i.integration_key
          )
        ON CONFLICT (integration_key) DO NOTHING
    """, (now, now))


def _sync(cursor, sink):
    from apps.moab.services import INTEGRATION_NAMES

    cursor.execute("""
        SELECT incident.id, incident.integration_key, incident.observed_at,
               incident.last_success_at, incident.failure_count, incident.error_class,
               incident.backoff_until, incident.issue_number, i.enabled,
               recovery.id, recovery.finished_at
        FROM public.collector_backoff_incident AS incident
        JOIN public.collector_integration AS i USING (integration_key)
        LEFT JOIN LATERAL (
            SELECT r.id, r.finished_at
            FROM public.collector_run AS r
            WHERE r.integration_key = incident.integration_key
              AND r.outcome = 'settled' AND r.id > incident.previous_success_run
            ORDER BY r.id LIMIT 1
        ) AS recovery ON true
        WHERE incident.issue_number IS NULL OR recovery.id IS NOT NULL
        ORDER BY incident.id
    """)
    existing = None
    retired = False
    for row in cursor.fetchall():
        incident, key, observed, success, failures, error, expiry, number, enabled, run, recovered = row
        marker = f"{MARKER_PREFIX}{key}/{observed.isoformat()}/{incident} -->"
        body = (
            f"{marker}\n\n"
            f"Integration: {INTEGRATION_NAMES.get(key, key)} (`{key}`)\n"
            f"- Error class: {error or 'Unknown'}\n"
            f"- Consecutive failures: {failures}\n"
            f"- Last successful run: {success.isoformat() if success else 'None recorded'}\n"
            f"- Backoff expires: {expiry.isoformat() if expiry else 'No backoff recorded'}\n"
        )
        if number is None:
            # A POST can succeed while its response is lost. Adopt that issue
            # before trying another POST, including if recovery already arrived.
            if existing is None:
                existing = {}
                for issue in sink.list_issues(state="all"):
                    first_line = (issue.get("body") or "").partition("\n")[0]
                    if first_line.startswith(MARKER_PREFIX):
                        existing.setdefault(first_line, issue["number"])
            number = existing.get(marker)
            if number is None and enabled:
                number = sink.create({
                    "title": f"Collector backoff watch: {INTEGRATION_NAMES.get(key, key)}",
                    "body": body,
                })
            if number is not None:
                cursor.execute("""
                    UPDATE public.collector_backoff_incident SET issue_number = %s WHERE id = %s
                """, (number, incident))
        if run is not None:
            if number is not None:
                sink.update(number, {
                    "state": "closed",
                    "body": f"{body}\nRecovered at {recovered.isoformat()} (successful collector run #{run}).",
                })
            cursor.execute("DELETE FROM public.collector_backoff_incident WHERE id = %s", (incident,))
            retired = True
    return retired


def run(connection, now):
    """Called in the collector under its housekeeping lock."""
    credential = os.environ.get(CREDENTIAL_ENV)
    if not credential:
        return
    with connection.cursor() as cursor:
        # Commit the marker before contacting GitHub so retries use the same identity.
        _measure(cursor, now)
        try:
            sink = IssueSink(credential)
            if _sync(cursor, sink):
                # A new streak may already have started after the recovery.
                _measure(cursor, now)
                _sync(cursor, sink)
        except (PollError, BudgetExhausted):
            LOGGER.warning("Collector backoff issue synchronization deferred")
