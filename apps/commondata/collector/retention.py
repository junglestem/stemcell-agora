"""Scheduled retention for collector history and the operational log."""

import json
import logging
from datetime import timedelta
from time import monotonic
from types import SimpleNamespace

from django.db import OperationalError, transaction
from psycopg.errors import LockNotAvailable

from apps.commondata.collector.catalog import RECORD_DATES, record_date_expired
from apps.commondata.collector.compression import retain_compression_window
from apps.commondata.collector.pollers import websites
from apps.commondata.collector.window import cutoff
from apps.logs.services import record, sweep_entries

LOGGER = logging.getLogger("collector.retention")
SWEEP_LOCK = 602_001
BATCH_SIZE = 1000

# An anchor is required when a kept Ditto resolves to it, even when older
# Dittos between the two are simultaneously removed. Tombstones are change-run
# boundaries and must survive while any earlier settled history survives.
# Retire sources using the annual capture clock or catalog date. An in-window
# Ditto can keep an older payload current when only its capture clock expired.
FACT_CANDIDATES = """
    WITH policy AS (
        SELECT %s::text AS key, %s::boolean AS probe_clock, %s::timestamptz AS cutoff,
               %s::timestamptz AS source_cutoff
    ), record_expiry AS (
        SELECT unnest(%s::bigint[]) AS id
    ), retiring AS MATERIALIZED (
        SELECT current.endpoint_id, current.source_record,
               COALESCE(current.last_seen, fact.observed_at) AS last_seen
        FROM public.facts_record_current current
        JOIN public.facts_fact fact ON fact.id = current.fact_id
        JOIN public.facts_endpoint endpoint ON endpoint.id = current.endpoint_id
        JOIN policy ON endpoint.integration_key = policy.key
        LEFT JOIN record_expiry ON record_expiry.id = fact.id
        WHERE endpoint.category = 'source'
          AND (record_expiry.id IS NOT NULL OR (
              COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) < policy.source_cutoff
              AND NOT EXISTS (
                  SELECT FROM public.facts_fact ditto
                  WHERE ditto.endpoint_id = current.endpoint_id AND ditto.source_record = current.source_record
                    AND ditto.observed_at = current.last_seen AND ditto.observed_at > fact.observed_at
                    AND ditto.state = 'settled' AND ditto.marker = 'ditto'
                    AND COALESCE(ditto.captured_at, LEAST(ditto.staged_at, ditto.observed_at)) >= policy.source_cutoff
              )
          ))
    ), expired AS MATERIALIZED (
        SELECT fact.id, fact.endpoint_id, fact.source_record, fact.observed_at, fact.state, fact.marker,
               CASE WHEN retiring.endpoint_id IS NULL THEN endpoint.latest_settled_fact_id END AS latest_settled_fact_id,
               CASE WHEN retiring.endpoint_id IS NULL THEN current.fact_id END AS current_id,
               record_expiry.id IS NOT NULL AS record_expired, policy.probe_clock, policy.cutoff
        FROM public.facts_fact fact
        JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
        JOIN policy ON endpoint.integration_key = policy.key
        LEFT JOIN record_expiry ON record_expiry.id = fact.id
        LEFT JOIN public.facts_record_current current
          ON current.endpoint_id = fact.endpoint_id AND current.source_record = fact.source_record
        LEFT JOIN retiring ON retiring.endpoint_id = fact.endpoint_id AND retiring.source_record = fact.source_record
        WHERE (CASE WHEN policy.probe_clock THEN fact.observed_at
                    ELSE COALESCE(fact.captured_at, LEAST(fact.staged_at, fact.observed_at)) END < policy.cutoff
               OR record_expiry.id IS NOT NULL)
          AND (retiring.endpoint_id IS NOT NULL OR (
              fact.id IS DISTINCT FROM endpoint.latest_settled_fact_id
              AND fact.id IS DISTINCT FROM current.fact_id
          ))
    ), anchors AS MATERIALIZED (
        SELECT DISTINCT base.id
        FROM expired base
        JOIN LATERAL (
            SELECT following.marker
            FROM public.facts_fact following
            WHERE following.endpoint_id = base.endpoint_id AND following.source_record = base.source_record
              AND following.state = 'settled'
              AND (following.observed_at, following.id) > (base.observed_at, base.id)
              AND (following.marker <> 'ditto'
                   OR following.id IN (base.latest_settled_fact_id, base.current_id)
                   OR (NOT base.record_expired
                       AND CASE WHEN base.probe_clock THEN following.observed_at
                                ELSE COALESCE(following.captured_at, LEAST(following.staged_at, following.observed_at))
                           END >= base.cutoff))
            ORDER BY following.observed_at, following.id LIMIT 1
        ) next ON next.marker = 'ditto'
        WHERE base.state = 'settled' AND base.marker = ''
    ), doomed AS (
        SELECT expired.id FROM expired
        WHERE NOT EXISTS (SELECT FROM anchors WHERE anchors.id = expired.id)
          AND (expired.marker <> 'tombstone' OR (
              EXISTS (
                  SELECT FROM public.facts_fact later
                  WHERE later.endpoint_id = expired.endpoint_id AND later.source_record = expired.source_record
                    AND later.state = 'settled' AND later.marker <> 'ditto'
                    AND (later.observed_at, later.id) > (expired.observed_at, expired.id)
              ) AND NOT EXISTS (
                  SELECT FROM public.facts_fact earlier
                  WHERE earlier.endpoint_id = expired.endpoint_id AND earlier.source_record = expired.source_record
                    AND earlier.state = 'settled'
                    AND (earlier.observed_at, earlier.id) < (expired.observed_at, expired.id)
                    AND (NOT EXISTS (SELECT FROM expired old WHERE old.id = earlier.id)
                         OR EXISTS (SELECT FROM anchors WHERE anchors.id = earlier.id))
              )
          ))
    )
"""

RUN_FILTER = """
    integration_key = %s AND COALESCE(finished_at, started_at) < %s
    AND id NOT IN (
        SELECT DISTINCT ON (outcome) id FROM public.collector_run
        WHERE integration_key = %s AND finished_at IS NOT NULL
        ORDER BY outcome, finished_at DESC, id DESC
    )
"""


# The last revision before the cutoff still governs the start of the window.
REVISION_FILTER = """
    integration_key = %s AND effective_at < %s AND id <> (
        SELECT id FROM public.collector_schedule_revision
        WHERE integration_key = %s AND effective_at < %s
        ORDER BY effective_at DESC, id DESC LIMIT 1
    )
"""


def sweep(connection, now, *, apply=False):
    """Report or trim using the same candidate sets. Skip busy integrations."""
    threshold = cutoff(now)
    counts = dict(logs=0, capture_history_snapshots=0, staged_fact_history=0,
                  source_records_retired=0, compression_credits=0, schedule_revisions=0)
    skipped = []
    longest_lock_window = 0.0
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", (SWEEP_LOCK,))
        if not cursor.fetchone()[0]:
            return None
    try:
        counts["logs"] = sweep_entries(now, using=connection.alias, apply=apply)
        with connection.cursor() as cursor:
            cursor.execute("SELECT integration_key FROM public.collector_integration ORDER BY integration_key")
            keys = [key for key, in cursor.fetchall()]
        for key in keys:
            trimmed, held = _sweep_integration(connection, key, now, threshold, apply)
            longest_lock_window = max(longest_lock_window, held)
            if trimmed is None:
                skipped.append(key)
                continue
            for name, count in trimmed.items():
                counts[name] += count
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", (SWEEP_LOCK,))
    LOGGER.info(
        "Retention %s: %s; skipped integrations=%s; longest commit lock window=%.3fs",
        "trimmed" if apply else "would trim", counts, skipped, longest_lock_window,
    )
    return counts


def _sweep_integration(connection, key, now, threshold, apply):
    """Trim one integration. The integration table stays unlocked through the scan and writes."""
    from apps.commondata.collector.schedule import _poll_lock

    # Exclude polls across the autocommit generation read and the sweep.
    # Commit that read before starting the history scan.
    if not _poll_lock(connection, key):
        return None, 0.0
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT capture_generation FROM public.collector_capture_state
                WHERE integration_key = %s
            """, (key,))
            generation = cursor.fetchone()
        try:
            with transaction.atomic(using=connection.alias), connection.cursor() as cursor:
                trimmed = _trim_integration(cursor, key, now, threshold, apply)
                # Validate after the writes. Give way to queued DDL or a
                # binding reset that may itself be waiting for those writes.
                lock_started = monotonic()
                cursor.execute("LOCK TABLE public.collector_capture_state IN ROW SHARE MODE NOWAIT")
                cursor.execute("""
                    SELECT state.capture_generation, node.tenant_id
                    FROM public.collector_capture_state state
                    JOIN public.collector_integration integration USING (integration_key)
                    JOIN public.tenancy_orgnode node ON node.id = integration.org_node_id
                    WHERE state.integration_key = %s FOR UPDATE OF state NOWAIT
                """, (key,))
                binding = cursor.fetchone()
                held = monotonic() - lock_started
                if binding is None or generation is None or binding[:1] != generation:
                    transaction.set_rollback(True, using=connection.alias)
                    return None, held
                if apply and any(trimmed.values()):
                    summary = ", ".join(f"{name.replace('_', ' ')}: {count}" for name, count in trimmed.items())
                    record(SimpleNamespace(pk=binding[1]), "system", f"Retention trimmed {summary}",
                           subject=key, detail=trimmed, at=now, using=connection.alias)
                else:
                    # Release locks even when a caller wraps the sweep in a transaction.
                    transaction.set_rollback(True, using=connection.alias)
                return trimmed, held
        except OperationalError as exc:
            if not isinstance(exc.__cause__, LockNotAvailable):
                raise
            LOGGER.info("Retention sweep deferred for %s due to lock contention", key)
            return None, 0.0
    finally:
        _poll_lock(connection, key, release=True)


def _trim_integration(cursor, key, now, threshold, apply):
    """Delete or count expired rows. Does not lock collector_integration."""
    expired_ids = _record_expired_ids(cursor, key, threshold)
    shorter = key == "websites"
    fact_cutoff = now - timedelta(days=websites.RETENTION_DAYS) if shorter else threshold
    params = key, shorter, fact_cutoff, threshold, expired_ids
    if apply:
        cursor.execute(FACT_CANDIDATES + """, retired AS (
            INSERT INTO public.facts_fact (endpoint_id, source_record, observed_at, captured_at, state, marker)
            SELECT endpoint_id, source_record, GREATEST(%s, last_seen + interval '1 microsecond'),
                   %s, 'settled', 'tombstone'
            FROM retiring
            RETURNING id
        ), repointed AS (
            UPDATE public.facts_endpoint endpoint
            SET latest_settled_fact_id = (
                SELECT keeper.id FROM public.facts_fact keeper
                WHERE keeper.endpoint_id = endpoint.id
                  AND keeper.state = 'settled' AND keeper.marker <> 'tombstone'
                  AND NOT EXISTS (SELECT FROM doomed WHERE id = keeper.id)
                ORDER BY keeper.observed_at DESC, keeper.id DESC LIMIT 1
            )
            WHERE endpoint.latest_settled_fact_id IN (SELECT id FROM doomed)
        )
        SELECT ARRAY(SELECT id FROM doomed), (SELECT count(*) FROM retired)
        """, (*params, now, now))
        doomed, retired = cursor.fetchone()
        # Let the tombstone trigger clear current pointers before deleting
        # facts referenced by them.
        facts = 0
        for start in range(0, len(doomed), BATCH_SIZE):
            cursor.execute("DELETE FROM public.facts_fact WHERE id = ANY(%s)", (doomed[start:start + BATCH_SIZE],))
            facts += cursor.rowcount
        credits = retain_compression_window(cursor, key)
    else:
        cursor.execute(FACT_CANDIDATES + "SELECT (SELECT count(*) FROM doomed), (SELECT count(*) FROM retiring)", params)
        facts, retired = cursor.fetchone()
        credits = retain_compression_window(cursor, key, apply=False, candidates=(FACT_CANDIDATES, params))
    return {
        "capture_history_snapshots": _trim(cursor, "collector_run", RUN_FILTER, (key, threshold, key), apply),
        "staged_fact_history": facts,
        "source_records_retired": retired,
        "compression_credits": credits,
        "schedule_revisions": _trim(cursor, "collector_schedule_revision", REVISION_FILTER,
                                    (key, threshold, key, threshold), apply),
    }


def _trim(cursor, table, condition, params, apply):
    operation = "DELETE" if apply else "SELECT count(*)"
    cursor.execute(f"{operation} FROM public.{table} WHERE {condition}", params)
    return cursor.rowcount if apply else cursor.fetchone()[0]


def _record_expired_ids(cursor, key, threshold):
    datasets = [dataset for dataset, paths in RECORD_DATES.get(key, {}).items() if paths]
    if not datasets:
        return []

    # Stream in change-run order. Each ditto inherits its anchor's date.
    cursor.execute("""
        DECLARE collector_record_age NO SCROLL CURSOR FOR
        SELECT fact.id, fact.endpoint_id, fact.source_record, endpoint.dataset, fact.marker, fact.payload::text
        FROM public.facts_fact fact JOIN public.facts_endpoint endpoint ON endpoint.id = fact.endpoint_id
        WHERE endpoint.integration_key = %s AND endpoint.category = 'source'
          AND endpoint.dataset = ANY(%s) AND fact.state = 'settled'
        ORDER BY fact.endpoint_id, fact.source_record, fact.observed_at, fact.id
    """, (key, datasets))
    previous = None
    expired = False
    ids = []
    while True:
        cursor.execute("FETCH FORWARD %s FROM collector_record_age", (BATCH_SIZE,))
        rows = cursor.fetchall()
        if not rows:
            break
        for fact_id, endpoint, source, dataset, marker, payload in rows:
            identity = endpoint, source
            if identity != previous or marker != "ditto":
                expired = marker == "" and payload is not None and record_date_expired(
                    key, dataset, json.loads(payload), threshold,
                )
            previous = identity
            if expired:
                ids.append(fact_id)
    cursor.execute("CLOSE collector_record_age")
    return ids
